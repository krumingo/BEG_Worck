"""
AUDIT-2 PR1 correction — advance money writes record ONE canonical AuditEvent per key, and
the activity-catalog event has no project scope when there is no project.

Findings of the independent review (AUDIT-2) of PR1, CLAUDE.md §2.8 / §14, FLOW-040, FLOW-028:

  PR1-1  ``repay_advance`` (a ``finance_payments`` Inflow + a lower ``remaining_amount``) and
         ``apply_advance_deduction`` (a lower ``remaining_amount``) wrote money without any
         AuditEvent. Now: one W0-04 AuditEvent (``audit_events``, hash chained) inside the
         ``MoneyWrite`` block, in ``mw.step("audit_event", ...)`` with a key-derived
         ``event_id`` — the ``remaining_amount`` before / after and the amount actually
         applied (after the cap at the remaining balance); scope = the advance's project, or
         none.
  PR1-2  ``create_advance`` audited only through the legacy ``log_audit``; it now also emits
         the canonical AuditEvent the same way (the legacy ``audit_logs`` row stays).
  PR1-3  ``offers._activity_audit`` set ``scope_type="project"`` with ``project_id=None``.

Rules under test (real MongoDB replica set, ST-01 tenants A and B, off / shadow / enforce):
  one key x3          -> exactly ONE canonical event (create, repay, deduction) and, for the
                         create, still exactly one legacy ``audit_logs`` row;
  resume              -> calling the audit helper again under the same key adds nothing;
  over-repay          -> RC90 WP-04 / Р122: a repayment above the balance is refused (400),
                         no event; the exact balance closes it (one event, applied = balance);
  deduction           -> RC90 WP-04 / Р121: ``apply-deduction`` is removed (410), no event;
  scope               -> project advance -> scope project/<id>; no project -> None/None;
  tenant B            -> B's chain holds no event of A's advances; B repaying A's advance
                         -> 404, no event in A or B;
  forbidden           -> Viewer / Technician / SiteManager / Driver -> 403, no write, no event.

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27381/?directConnection=true' \\
        PYTHONPATH=. pytest tests/test_audit2_pr1_advance_audit.py -v --noconftest -p no:cacheprovider
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

BACKEND = Path(__file__).resolve().parent.parent
MODES = ("off", "shadow", "enforce")
DB_PREFIX = "fixtest_aud2pr1_"
SYNTH_PASSWORD = "Aud2Pr1-Synthetic-Pass-2026!"   # synthetic users of a scratch database
ROLES = ("owner", "accountant", "admin", "requester", "technician", "viewer", "driver")
FORBIDDEN = ("viewer", "technician", "requester", "driver")
ACTIONS = ("hr.advance.created", "hr.advance.repaid", "hr.advance.deduction_applied")


def _pm01():
    spec = importlib.util.spec_from_file_location(
        "aud2pr1_pm01_helpers", Path(__file__).resolve().parent / "test_pm_01_permission_matrix.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ═══════════════════════════════════════════════════════════════════════ the harness
def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX) and sys_name.startswith(DB_PREFIX)
    pm = _pm01()
    import server
    from fastapi.testclient import TestClient
    from app.permissions.money_input import MoneyWrite
    from app.routes import hr

    app = server.app
    app.router.on_startup.clear()
    app.router.on_shutdown.clear()
    seed_mod = pm._load_seed()

    with TestClient(app, raise_server_exceptions=False) as tc:
        client = tc.portal.call(lambda: pm._make_client(mongo_url))
        op_db = client[op_name]
        report = tc.portal.call(lambda: seed_mod.seed(client[op_name], client[sys_name],
                                                      SYNTH_PASSWORD))
        fx: Dict[str, Any] = {}
        for t in report["tenants"]:
            fx[t["key"]] = {"tenant_id": t["tenant_id"],
                            "users": {u["key"]: u for u in t["users"]}}
        for tk in ("A", "B"):
            doc = {"id": "aud2pr1-%s-cash" % tk, "org_id": fx[tk]["tenant_id"],
                   "name": "Каса %s" % tk, "type": "cash", "account_type": "Cash"}
            tc.portal.call(lambda: op_db.financial_accounts.insert_one(dict(doc)))
        for name in ("audit_idempotency", "audit_logs"):
            if name not in tc.portal.call(lambda: op_db.list_collection_names()):
                tc.portal.call(lambda: op_db.create_collection(name))
        tc.portal.call(lambda: op_db.audit_idempotency.create_index([("id", 1)], unique=True))
        tc.portal.call(lambda: op_db.audit_idempotency.create_index(
            [("tenant_id", 1), ("action", 1), ("key", 1)], unique=True))
        tc.portal.call(lambda: op_db.audit_events.create_index([("event_id", 1)], unique=True))

        tokens: Dict[str, str] = {}
        for tk in ("A", "B"):
            for role in ROLES:
                r = tc.post("/api/auth/login", json={
                    "email": fx[tk]["users"][role]["email"], "password": SYNTH_PASSWORD})
                assert r.status_code == 200, (tk, role, r.status_code, r.text[:200])
                tokens[tk + ":" + role] = r.json()["token"]

        def call(who: str, path: str, key: Optional[str], json_body=None) -> Dict[str, Any]:
            headers = {"Authorization": "Bearer " + tokens[who]}
            if key is not None:
                headers["Idempotency-Key"] = key
            resp = tc.post(path, json=json_body, headers=headers)
            try:
                payload = resp.json()
            except Exception:                                     # noqa: BLE001
                payload = resp.text[:300]
            return {"status": resp.status_code, "body": payload}

        def create(tk: str, key: str, project_id: Optional[str] = None, amount: float = 100):
            body = {"user_id": fx[tk]["users"]["technician"]["id"], "type": "Loan",
                    "amount": amount, "account_id": "aud2pr1-%s-cash" % tk,
                    "issued_date": "2026-11-29", "note": "AUDIT-2 PR1"}
            if project_id:
                body["project_id"] = project_id
            return call(tk + ":accountant", "/api/advances", key, body)

        def events(tk: str, entity_id: Optional[str] = None) -> List[Dict[str, Any]]:
            q: Dict[str, Any] = {"tenant_id": fx[tk]["tenant_id"], "action": {"$in": list(ACTIONS)}}
            if entity_id:
                q["entity_id"] = entity_id
            rows = tc.portal.call(lambda: op_db.audit_events.find(q, {"_id": 0}).to_list(None))
            return [{k: r.get(k) for k in ("event_id", "action", "entity_id", "scope_type",
                                           "scope_id", "structured_diff", "tenant_id",
                                           "source_flow", "retention_class")} for r in rows]

        def legacy_rows(tk: str, entity_id: str) -> int:
            return tc.portal.call(lambda: op_db.audit_logs.count_documents(
                {"org_id": fx[tk]["tenant_id"], "entity_id": entity_id}))

        def advance(adv: str) -> Dict[str, Any]:
            d = tc.portal.call(lambda: op_db.advances.find_one({"id": adv}, {"_id": 0})) or {}
            return {"remaining": d.get("remaining_amount"), "status": d.get("status"),
                    "repayments": len(d.get("repayments") or []),
                    "deductions": len(d.get("manual_deductions") or [])}

        def inflows(tk: str) -> int:
            return tc.portal.call(lambda: op_db.finance_payments.count_documents(
                {"org_id": fx[tk]["tenant_id"], "direction": "Inflow"}))

        out: Dict[str, Any] = {"modes": {}}
        for mode in MODES:
            os.environ["PERMISSION_SERVICE_MODE"] = mode
            m: Dict[str, Any] = {}

            # ── PR1-2: create x3 with one key -> one canonical event + one legacy row
            ckey = "aud2pr1-c-" + uuid.uuid4().hex
            project = "aud2pr1-project-A-" + mode
            cs = [create("A", ckey, project_id=project) for _ in range(3)]
            adv_p = cs[0]["body"]["id"]
            m["create"] = {"statuses": [r["status"] for r in cs], "advance_id": adv_p,
                           "project_id": project, "events": events("A", adv_p),
                           "legacy_rows": legacy_rows("A", adv_p)}

            # ── PR1-1: repay x3 with one key, then over-repay (cap) on a no-project advance
            cn = create("A", "aud2pr1-c-" + uuid.uuid4().hex)
            adv = cn["body"]["id"]
            rkey = "aud2pr1-r-" + uuid.uuid4().hex
            rs = [call("A:accountant", "/api/advances/%s/repay?amount=40" % adv, rkey)
                  for _ in range(3)]
            m["repay"] = {"statuses": [r["status"] for r in rs], "advance_id": adv,
                          "events": [e for e in events("A", adv) if e["action"] == "hr.advance.repaid"],
                          "advance": advance(adv)}
            okey = "aud2pr1-r-" + uuid.uuid4().hex
            refused = [call("A:accountant", "/api/advances/%s/repay?amount=500" % adv,
                            "aud2pr1-r-" + uuid.uuid4().hex) for _ in range(2)]   # Р122
            ov = [call("A:accountant", "/api/advances/%s/repay?amount=60" % adv, okey)
                  for _ in range(2)]
            m["over_repay"] = {"statuses": [r["status"] for r in ov],
                               "refused": [r["status"] for r in refused],
                               "events": [e for e in events("A", adv)
                                          if e["action"] == "hr.advance.repaid"],
                               "advance": advance(adv)}

            # ── resume: the helper again under the same key appends nothing
            user_a = {"id": fx["A"]["users"]["accountant"]["id"],
                      "org_id": fx["A"]["tenant_id"], "role": "Accountant"}
            stub = SimpleNamespace(user=user_a, action=hr.ADVANCE_REPAY_ACTION,
                                   key="%s:%s" % (user_a["id"], rkey))   # as MoneyWrite.begin
            stub.new_id = lambda name: MoneyWrite.new_id(stub, name)
            before = len(events("A", adv))
            adv_doc = tc.portal.call(lambda: op_db.advances.find_one({"id": adv}, {"_id": 0}))
            tc.portal.call(lambda: hr._advance_audit_event(
                stub, user_a, "hr.advance.repaid", adv_doc, {"resume": True}))
            m["resume"] = {"before": before, "after": len(events("A", adv))}

            # ── PR1-1: apply-deduction x3 with one key, on the project advance
            dkey = "aud2pr1-d-" + uuid.uuid4().hex
            ds = [call("A:accountant", "/api/advances/%s/apply-deduction?amount=15" % adv_p, dkey)
                  for _ in range(3)]
            m["deduction"] = {"statuses": [r["status"] for r in ds],
                              "events": [e for e in events("A", adv_p)
                                         if e["action"] == "hr.advance.deduction_applied"],
                              "advance": advance(adv_p)}

            # ── forbidden roles: 403, no write, no event
            fadv = create("A", "aud2pr1-c-" + uuid.uuid4().hex)["body"]["id"]
            m["forbidden"] = {}
            for role in FORBIDDEN:
                b_adv, b_ev, b_in = advance(fadv), len(events("A")), inflows("A")
                r1 = call("A:" + role, "/api/advances/%s/repay?amount=10" % fadv,
                          "aud2pr1-f-" + uuid.uuid4().hex)
                r2 = call("A:" + role, "/api/advances/%s/apply-deduction?amount=10" % fadv,
                          "aud2pr1-f-" + uuid.uuid4().hex)
                m["forbidden"][role] = {
                    "statuses": [r1["status"], r2["status"]],
                    "advance_changed": advance(fadv) != b_adv,
                    "new_events": len(events("A")) - b_ev, "new_inflows": inflows("A") - b_in}

            # ── tenant B: sees none of A's events; B on A's advance -> 404, no event anywhere
            a_ids = {adv, adv_p, fadv}
            bA, bB = len(events("A")), len(events("B"))
            cross = [call("B:owner", "/api/advances/%s/repay?amount=10" % fadv,
                          "aud2pr1-x-" + uuid.uuid4().hex),
                     call("B:owner", "/api/advances/%s/apply-deduction?amount=10" % fadv,
                          "aud2pr1-x-" + uuid.uuid4().hex)]
            m["tenant"] = {"statuses": [r["status"] for r in cross],
                           "new_events_A": len(events("A")) - bA,
                           "new_events_B": len(events("B")) - bB,
                           "b_sees_a": [e for e in events("B") if e["entity_id"] in a_ids]}
            out["modes"][mode] = m
        os.environ["PERMISSION_SERVICE_MODE"] = "off"

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str) + "\n",
                        encoding="utf-8")
    return out


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 1800) -> None:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX + "op_" + suffix, DB_PREFIX + "sys_" + suffix
    env = pm.child_env(mongo_url, op_name, sys_name)
    env["JWT_SECRET"] = "aud2pr1-local-" + uuid.uuid4().hex
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child",
           "--mongo-url", mongo_url, "--out-json", str(out_json)]
    try:
        subprocess.run(cmd, cwd=str(BACKEND), timeout=timeout, check=True, env=env)
    finally:
        import pymongo
        c = pymongo.MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
        for name in (op_name, sys_name):
            assert name.startswith(DB_PREFIX)
            c.drop_database(name)
        c.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AUDIT-2 PR1 advance audit")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--mongo-url", default=os.environ.get("W0_03_REAL_MONGO_URL", ""))
    parser.add_argument("--out-json", required=True)
    args = parser.parse_args(argv)
    if not args.mongo_url:
        print("no --mongo-url and no W0_03_REAL_MONGO_URL", file=sys.stderr)
        return 2
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    _pm01()._check_local(args.mongo_url)
    if args.child:
        run_harness(args.mongo_url, Path(args.out_json))
    else:
        run_in_child(args.mongo_url, Path(args.out_json))
    return 0


# ═══════════════════════════════════════════════════════════════════ rule assertions
def _one(evs: List[Dict[str, Any]], mode: str, what: str) -> Dict[str, Any]:
    assert len(evs) == 1, (mode, what, evs)
    e = evs[0]
    assert e["source_flow"] == "FLOW-028" and e["retention_class"], (mode, what, e)
    return e


def check_result(result: Dict[str, Any]) -> None:
    assert set(result["modes"]) == set(MODES)
    for mode, m in result["modes"].items():
        c = m["create"]
        assert c["statuses"] == [201, 201, 201], (mode, c)
        e = _one(c["events"], mode, "create")                          # PR1-2: was 0
        assert e["action"] == "hr.advance.created", (mode, e)
        assert (e["scope_type"], e["scope_id"]) == ("project", c["project_id"]), (mode, e)
        assert e["structured_diff"]["after"]["amount"] == 100, (mode, e)
        assert c["legacy_rows"] == 1, (mode, c)                         # legacy row kept

        r = m["repay"]
        assert r["statuses"] == [200, 200, 200], (mode, r)
        e = _one(r["events"], mode, "repay")                            # PR1-1: was 0
        assert (e["scope_type"], e["scope_id"]) == (None, None), (mode, e)   # no project
        d = e["structured_diff"]
        assert d["remaining_amount"] == {"before": 100, "after": 60}, (mode, d)
        assert d["applied_amount"] == 40 and d["requested_amount"] == 40, (mode, d)
        assert r["advance"]["remaining"] == 60 and r["advance"]["repayments"] == 1, (mode, r)

        o = m["over_repay"]
        assert o["refused"] == [400, 400], (mode, o)                    # Р122: no silent cap
        assert o["statuses"] == [200, 200], (mode, o)
        assert len(o["events"]) == 2, (mode, o)                         # 40, then the closing 60
        capped = next(x for x in o["events"]
                      if x["structured_diff"]["requested_amount"] == 60)
        assert capped["structured_diff"]["applied_amount"] == 60, (mode, capped)
        assert capped["structured_diff"]["remaining_amount"] == {"before": 60, "after": 0}, (mode, capped)
        assert o["advance"]["status"] == "Closed", (mode, o)

        assert m["resume"]["after"] == m["resume"]["before"], (mode, m["resume"])

        dd = m["deduction"]                                             # RC90 WP-04 / Р121
        assert dd["statuses"] == [410, 410, 410], (mode, dd)
        assert dd["events"] == [], (mode, dd)
        assert dd["advance"]["remaining"] == 100 and dd["advance"]["deductions"] == 0, (mode, dd)

        for role, f in m["forbidden"].items():
            assert f == {"statuses": [403, 403], "advance_changed": False,
                         "new_events": 0, "new_inflows": 0}, (mode, role, f)

        t = m["tenant"]
        # RC90 WP-04 / Р121: apply-deduction answers 410 for every caller with the role
        assert t == {"statuses": [404, 410], "new_events_A": 0, "new_events_B": 0,
                     "b_sees_a": []}, (mode, t)


# ═══════════════════════════════════════════════════════════════════ static / DB-free
@pytest.mark.parametrize("fn, action", [("create_advance", "hr.advance.created"),
                                        ("repay_advance", "hr.advance.repaid")])
def test_each_advance_write_audits_inside_the_money_write_once_per_key(fn, action):
    from app.routes import hr
    src = inspect.getsource(getattr(hr, fn))
    block = src[src.index("async with mw"):]
    assert 'mw.step("audit_event", lambda: _advance_audit_event(' in block
    assert '"%s"' % action in block
    helper = inspect.getsource(hr._advance_audit_event)
    assert 'mw.new_id("audit_event")' in helper and "record_event(" in helper
    if fn == "create_advance":                                      # legacy row stays
        assert "log_audit(" in block and 'mw.step("audit", ' in block


def _capture_activity_event(monkeypatch, project_id):
    import app.audit.store as store
    from app.routes import offers
    seen: List[Dict[str, Any]] = []

    async def fake_record(_db, event, session=None):
        seen.append(event)
        return event
    monkeypatch.setattr(store, "record_event", fake_record)
    user = {"id": "u-1", "org_id": "org-aud2pr1", "role": "Admin"}
    item = {"id": "act-1", "project_id": project_id}
    asyncio.run(offers._activity_audit(user, "activity_catalog.created", item, {"after": {}}))
    assert len(seen) == 1
    return seen[0]


def test_activity_audit_without_a_project_has_no_scope(monkeypatch):          # PR1-3
    e = _capture_activity_event(monkeypatch, None)
    assert (e["scope_type"], e["scope_id"]) == (None, None)


def test_activity_audit_with_a_project_is_scoped_to_it(monkeypatch):           # PR1-3
    e = _capture_activity_event(monkeypatch, "proj-1")
    assert (e["scope_type"], e["scope_id"]) == ("project", "proj-1")


# ═══════════════════════════════════════════════════════════════════ real MongoDB run
def _real_refusal() -> str:
    url = os.environ.get("W0_03_REAL_MONGO_URL", "")
    if not url:
        return "W0_03_REAL_MONGO_URL not set"
    try:
        import pymongo
        c = pymongo.MongoClient(url, serverSelectionTimeoutMS=3000)
        c.admin.command("hello")
        c.close()
    except Exception as exc:                                  # noqa: BLE001
        return "MongoDB not reachable: %s" % exc
    return ""


@pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")
def test_a_fresh_real_mongo_run_audits_each_advance_write_once_in_every_mode(tmp_path):
    out = tmp_path / "results.json"
    run_in_child(os.environ["W0_03_REAL_MONGO_URL"], out)
    check_result(json.loads(out.read_text(encoding="utf-8")))


if __name__ == "__main__":
    sys.exit(main())
