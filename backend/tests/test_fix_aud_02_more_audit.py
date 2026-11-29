"""
FIX-AUD-02 — more writes found without an AuditEvent by the role UI bots now record one.

Canon: CLAUDE.md §2.8 (one append-only AuditEvent envelope), §14 (AuditEvent for every
consequential write), FLOW-040; FLOW-003 (activity catalog), FLOW-023 (SMR analysis),
FLOW-028 (contract payments, payroll settings), FLOW-011 (asset items / units),
FLOW-006 (invoice settings, financial accounts, draft invoice delete), FLOW-002 (role settings).

Source: docs/audit/BOT_RUN_2026-11-15/INTEGRATION_V2_2026-11-16/data/ui_write_without_audit.csv
(branch claude/bots-lupa-integration-v2) and a scan of every other write in the same files.

Every scenario runs through the WHOLE application (``server.app``) on a disposable LOCAL
MongoDB replica set (two fresh scratch databases ``fixtest_aud2_op_*`` / ``fixtest_aud2_sys_*``,
dropped afterwards), with the ST-01 synthetic tenants A and B, real logins and real JWTs.
The child process writes one JSON of observations; each test below checks one rule.

For each write: one success → exactly one ``audit_events`` row with the tenant, the actor and
the entity; a forbidden role → 403, no business change, no event; an invalid request →
no business row and no event; the tenant hash chain stays valid.

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27221/?directConnection=true&replicaSet=rs0' \\
        PYTHONPATH=. pytest tests/test_fix_aud_02_more_audit.py -q --noconftest -rs
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

BACKEND = Path(__file__).resolve().parent.parent
DB_PREFIX_OP, DB_PREFIX_SYS = "fixtest_aud2_op_", "fixtest_aud2_sys_"
SYNTH_PASSWORD = "FIXAUD02-Synthetic-Pass-2026!"   # synthetic users of a scratch database
ROLE_KEYS = ("owner", "admin", "requester", "technician", "accountant", "viewer")
OUR_PREFIXES = ("activity_catalog.", "contract_payment.", "smr_analysis.", "asset_unit.",
                "asset_item.", "settings.", "finance.invoice_settings.", "finance.account.",
                "finance.invoice.")
BUSINESS = ("activity_catalog", "contract_payments", "smr_analyses", "asset_units",
            "asset_items", "asset_qr_codes", "asset_movements", "invoice_settings",
            "financial_accounts", "invoices", "offers")


def _pm01():
    spec = importlib.util.spec_from_file_location(
        "fixaud02_pm01_helpers", Path(__file__).resolve().parent / "test_pm_01_permission_matrix.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _kss_xlsx() -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["№", "Описание", "Мярка", "Количество", "Материал", "Труд", "Общо"])
    ws.append([1, "Шпакловка", "m2", 10, 2, 3, 50])
    ws.append([2, "Боядисване", "m2", 20, 1, 2, 60])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ═══════════════════════════════════════════════════════════════════ harness (child)
def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX_OP) and sys_name.startswith(DB_PREFIX_SYS)
    pm = _pm01()
    import server
    from fastapi.testclient import TestClient

    app = server.app
    app.router.on_startup.clear()
    app.router.on_shutdown.clear()
    seed_mod = pm._load_seed()
    obs: Dict[str, Any] = {}

    with TestClient(app, raise_server_exceptions=False) as tc:
        client = tc.portal.call(lambda: pm._make_client(mongo_url))
        op_db = client[op_name]
        report = tc.portal.call(lambda: seed_mod.seed(client[op_name], client[sys_name],
                                                      SYNTH_PASSWORD))
        fx: Dict[str, Any] = {}
        for t in report["tenants"]:
            fx[t["key"]] = {"tenant_id": t["tenant_id"], "project_id": t["project_id"],
                            "users": {u["key"]: u for u in t["users"]}}
        tokens: Dict[tuple, str] = {}
        for tkey in ("A", "B"):
            for key in ROLE_KEYS:
                r = tc.post("/api/auth/login", json={
                    "email": fx[tkey]["users"][key]["email"], "password": SYNTH_PASSWORD})
                assert r.status_code == 200, (tkey, key, r.status_code, r.text[:200])
                tokens[(tkey, key)] = r.json()["token"]
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
        A, B = fx["A"], fx["B"]
        obs["fx"] = {k: {"tenant_id": v["tenant_id"], "project_id": v["project_id"],
                         "users": {r: v["users"][r]["id"] for r in ROLE_KEYS}}
                     for k, v in fx.items()}

        def q(fn):
            return tc.portal.call(fn)

        def call(method, url, role="owner", tkey="A", **kw):
            headers = {"Authorization": "Bearer " + tokens[(tkey, role)],
                       "Idempotency-Key": uuid.uuid4().hex}
            resp = tc.request(method, url, headers=headers, **kw)
            try:
                body = resp.json()
            except Exception:                                   # noqa: BLE001
                body = resp.text[:300]
            return {"status": resp.status_code, "body": body}

        def count(coll, flt=None):
            return q(lambda: op_db[coll].count_documents(flt or {}))

        def events(prefix, entity_id=None):
            flt: Dict[str, Any] = {"action": {"$regex": "^" + prefix.replace(".", r"\.")}}
            if entity_id is not None:
                flt["entity_id"] = entity_id
            rows = q(lambda: op_db.audit_events.find(flt, {"_id": 0}).sort("sequence", 1)
                     .to_list(1000))
            return [{k: r.get(k) for k in ("tenant_id", "actor_id", "action", "entity_type",
                                           "entity_id", "scope_type", "scope_id",
                                           "source_flow", "retention_class", "result",
                                           "source_channel", "structured_diff",
                                           "effective_role_assignments")} for r in rows]

        our_rx = "^(" + "|".join(p.replace(".", r"\.") for p in OUR_PREFIXES) + ")"

        def snap():
            s = {c: count(c) for c in BUSINESS}
            s["our_events"] = count("audit_events", {"action": {"$regex": our_rx}})
            s["org_a"] = q(lambda: op_db.organizations.find_one(
                {"id": A["tenant_id"]}, {"_id": 0, "payroll_week": 1, "asset_intake_roles": 1,
                                         "workers_see_pay": 1}))
            return s

        def step(name, method, url, role="owner", tkey="A", entity=None, prefix="", **kw):
            before = snap()
            res = call(method, url, role=role, tkey=tkey, **kw)
            eid = entity(res) if callable(entity) else entity
            obs[name] = {"status": res["status"], "body": res["body"] if res["status"] >= 400
                         else None, "before": before, "after": snap(),
                         "events": events(prefix, eid) if prefix and eid else [],
                         "entity_id": eid}
            return res

        def body_id(res):
            return (res["body"] or {}).get("id") if isinstance(res["body"], dict) else None

        P, PB = A["project_id"], B["project_id"]

        # ── Activity catalog (offers.py) ─────────────────────────────
        act = {"project_id": P, "code": "A-1", "name": "Шпакловка", "default_unit": "m2",
               "default_labor_unit_cost": 4.5}
        r = step("act_create", "POST", "/api/activity-catalog", role="admin", json=act,
                 entity=body_id, prefix="activity_catalog.created")
        act_id = r["body"]["id"]
        step("act_create_forbidden", "POST", "/api/activity-catalog", role="technician", json=act)
        step("act_create_other_tenant", "POST", "/api/activity-catalog", role="admin",
             json={**act, "project_id": PB})
        step("act_create_invalid", "POST", "/api/activity-catalog", role="admin",
             json={"project_id": P})
        step("act_update", "PUT", "/api/activity-catalog/%s" % act_id, role="admin",
             json={"default_labor_unit_cost": 5.0}, entity=act_id,
             prefix="activity_catalog.updated")
        step("act_update_forbidden", "PUT", "/api/activity-catalog/%s" % act_id,
             role="technician", json={"name": "x"})
        step("act_update_other_tenant", "PUT", "/api/activity-catalog/%s" % act_id,
             role="admin", tkey="B", json={"name": "x"})
        step("act_delete_forbidden", "DELETE", "/api/activity-catalog/%s" % act_id,
             role="technician")
        step("act_delete", "DELETE", "/api/activity-catalog/%s" % act_id, role="admin",
             entity=act_id, prefix="activity_catalog.deleted")

        # ── Contract payments (hr.py, create only) ───────────────────
        cp = {"worker_name": "Синтетичен работник", "description": "Шпакловка",
              "total_amount": 1200, "site_id": P}
        step("cp_create", "POST", "/api/contract-payments", role="accountant", json=cp,
             entity=body_id, prefix="contract_payment.created")
        step("cp_create_forbidden", "POST", "/api/contract-payments", role="requester", json=cp)
        step("cp_create_invalid", "POST", "/api/contract-payments", role="accountant",
             json={"worker_name": "x"})

        # ── SMR analysis ─────────────────────────────────────────────
        r = step("sa_create", "POST", "/api/smr-analyses", role="requester",
                 json={"project_id": P, "name": "Анализ 1"}, entity=body_id,
                 prefix="smr_analysis.created")
        sa = r["body"]["id"]
        step("sa_create_forbidden", "POST", "/api/smr-analyses", role="technician",
             json={"project_id": P, "name": "x"})
        step("sa_create_other_tenant", "POST", "/api/smr-analyses", role="requester",
             json={"project_id": PB, "name": "x"})
        step("sa_create_invalid", "POST", "/api/smr-analyses", role="requester",
             json={"project_id": P})
        step("sa_update", "PUT", "/api/smr-analyses/%s" % sa, role="requester",
             json={"name": "Анализ 1б"}, entity=sa, prefix="smr_analysis.updated")
        step("sa_update_other_tenant", "PUT", "/api/smr-analyses/%s" % sa, role="owner",
             tkey="B", json={"name": "x"})
        r = step("sa_line_add", "POST", "/api/smr-analyses/%s/lines" % sa, role="requester",
                 json={"smr_type": "Шпакловка", "qty": 10, "labor_price_per_unit": 3,
                       "materials": [{"name": "Гипс", "unit_price": 2, "qty_per_unit": 1}]},
                 entity=sa, prefix="smr_analysis.line_added")
        line = r["body"]["lines"][-1]["line_id"]
        step("sa_line_add_invalid", "POST", "/api/smr-analyses/%s/lines" % sa,
             role="requester", json={"qty": 1})
        call("POST", "/api/smr-analyses/%s/lines" % sa, role="requester",
             json={"smr_type": "Боядисване", "qty": 5})
        step("sa_line_update", "PUT", "/api/smr-analyses/%s/lines/%s" % (sa, line),
             role="requester", json={"qty": 12}, entity=sa, prefix="smr_analysis.line_updated")
        step("sa_line_update_unknown", "PUT", "/api/smr-analyses/%s/lines/none" % sa,
             role="requester", json={"qty": 12})
        step("sa_line_toggle", "PUT", "/api/smr-analyses/%s/lines/%s/toggle" % (sa, line),
             role="requester", entity=sa, prefix="smr_analysis.line_toggled")
        step("sa_bulk", "PUT", "/api/smr-analyses/%s/bulk-update" % sa, role="requester",
             json={"action": "toggle", "active": True}, entity=sa,
             prefix="smr_analysis.bulk_updated")
        step("sa_recalc", "POST", "/api/smr-analyses/%s/recalculate" % sa, role="owner",
             entity=sa, prefix="smr_analysis.recalculated")
        step("sa_ai_suggest", "POST", "/api/smr-analyses/%s/ai-suggest" % sa,
             role="requester", json={"line_id": line}, entity=sa,
             prefix="smr_analysis.ai_suggestion_applied")
        step("sa_ai_breakdown_nothing", "POST", "/api/smr-analyses/%s/ai-breakdown" % sa,
             role="requester")
        # Only a line carrying a mixed unit_price is broken down; no route in this file sets
        # that field, so the test gives one line a price directly (synthetic setup only).
        q(lambda: op_db.smr_analyses.update_one(
            {"id": sa, "lines.line_id": line}, {"$set": {"lines.$.unit_price": 10.0}}))
        step("sa_ai_breakdown", "POST", "/api/smr-analyses/%s/ai-breakdown" % sa,
             role="requester", entity=sa, prefix="smr_analysis.ai_breakdown_applied")
        doomed = call("POST", "/api/smr-analyses/%s/lines" % sa, role="requester",
                      json={"smr_type": "За триене", "qty": 1})["body"]["lines"][-1]["line_id"]
        step("sa_line_delete", "DELETE", "/api/smr-analyses/%s/lines/%s" % (sa, doomed),
             role="requester", entity=sa, prefix="smr_analysis.line_deleted")
        step("sa_line_delete_unknown", "DELETE", "/api/smr-analyses/%s/lines/none" % sa,
             role="requester")
        step("sa_snapshot", "POST", "/api/smr-analyses/%s/snapshot" % sa, role="requester",
             entity=body_id, prefix="smr_analysis.snapshot_created")
        step("sa_snapshot_other_tenant", "POST", "/api/smr-analyses/%s/snapshot" % sa,
             role="owner", tkey="B")
        step("sa_approve", "POST", "/api/smr-analyses/%s/approve" % sa, role="owner",
             entity=sa, prefix="smr_analysis.approved")
        step("sa_approve_again", "POST", "/api/smr-analyses/%s/approve" % sa, role="owner")
        step("sa_approve_other_tenant", "POST", "/api/smr-analyses/%s/approve" % sa,
             role="owner", tkey="B")
        step("sa_lock", "POST", "/api/smr-analyses/%s/lock" % sa, role="owner", entity=sa,
             prefix="smr_analysis.locked")
        step("sa_lock_again", "POST", "/api/smr-analyses/%s/lock" % sa, role="owner")
        step("sa_line_add_locked", "POST", "/api/smr-analyses/%s/lines" % sa,
             role="requester", json={"smr_type": "x"})
        step("sa_to_offer_forbidden", "POST", "/api/smr-analyses/%s/to-offer" % sa,
             role="requester")
        r = step("sa_to_offer", "POST", "/api/smr-analyses/%s/to-offer" % sa, role="owner",
                 entity=sa, prefix="smr_analysis.offer_created")
        offer_id = (r["body"] or {}).get("offer_id")
        step("sa_from_offer", "POST", "/api/smr-analyses/from-offer/%s" % offer_id,
             role="owner", entity=body_id, prefix="smr_analysis.created_from_offer")
        step("sa_from_offer_unknown", "POST", "/api/smr-analyses/from-offer/none",
             role="owner")
        xlsx = _kss_xlsx()
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        step("sa_import", "POST", "/api/smr-analyses/import-excel", role="requester",
             files={"file": ("kss.xlsx", xlsx, mime)}, data={"project_id": P, "name": "КСС"},
             entity=lambda res: (res["body"] or {}).get("analysis_id"),
             prefix="smr_analysis.imported")
        step("sa_import_forbidden", "POST", "/api/smr-analyses/import-excel", role="technician",
             files={"file": ("kss.xlsx", xlsx, mime)}, data={"project_id": P})
        step("sa_import_other_tenant", "POST", "/api/smr-analyses/import-excel",
             role="requester", files={"file": ("kss.xlsx", xlsx, mime)},
             data={"project_id": PB})

        # ── Asset items / units ──────────────────────────────────────
        r = step("ai_create", "POST", "/api/assets/items", role="admin",
                 json={"name": "Синтетичен перфоратор", "type": "tool", "purchase_price": 120},
                 entity=body_id, prefix="asset_item.created")
        item = r["body"]["id"]
        step("ai_create_forbidden", "POST", "/api/assets/items", role="technician",
             json={"name": "x", "type": "tool"})
        step("ai_create_invalid", "POST", "/api/assets/items", role="admin",
             json={"name": "x", "type": "spaceship"})
        step("ai_update", "PUT", "/api/assets/items/%s" % item, role="admin",
             json={"brand": "Синт"}, entity=item, prefix="asset_item.updated")
        step("ai_update_unknown", "PUT", "/api/assets/items/none", role="admin",
             json={"brand": "x"})
        step("ai_update_forbidden", "PUT", "/api/assets/items/%s" % item, role="technician",
             json={"brand": "x"})
        r = step("au_create", "POST", "/api/assets/units", role="admin",
                 json={"item_id": item, "serial_no": "SN-1"}, entity=body_id,
                 prefix="asset_unit.created")
        unit = r["body"]["id"]
        step("au_create_forbidden", "POST", "/api/assets/units", role="technician",
             json={"item_id": item})
        step("au_create_invalid", "POST", "/api/assets/units", role="admin",
             json={"item_id": item, "status": "lost"})
        step("au_create_unknown_item", "POST", "/api/assets/units", role="admin",
             json={"item_id": "none"})
        step("au_update", "PUT", "/api/assets/units/%s" % unit, role="admin",
             json={"notes": "проверен"}, entity=unit, prefix="asset_unit.updated")
        step("au_update_invalid", "PUT", "/api/assets/units/%s" % unit, role="admin",
             json={"status": "lost"})
        step("au_move", "POST", "/api/assets/units/%s/move" % unit, role="technician",
             json={"action": "take"}, entity=unit, prefix="asset_unit.moved")
        step("au_move_invalid", "POST", "/api/assets/units/%s/move" % unit, role="technician",
             json={"action": "teleport"})
        step("ai_delete_with_units", "DELETE", "/api/assets/items/%s" % item, role="admin")
        step("au_delete_forbidden", "DELETE", "/api/assets/units/%s" % unit, role="technician")
        step("au_delete", "DELETE", "/api/assets/units/%s" % unit, role="admin", entity=unit,
             prefix="asset_unit.deleted")
        step("ai_delete", "DELETE", "/api/assets/items/%s" % item, role="admin", entity=item,
             prefix="asset_item.deleted")

        # ── Settings ─────────────────────────────────────────────────
        org = A["tenant_id"]
        step("set_payroll_week", "PUT", "/api/settings/payroll-week", role="admin",
             json={"first_day": 1}, entity=org, prefix="settings.payroll_week.updated")
        step("set_payroll_week_forbidden", "PUT", "/api/settings/payroll-week",
             role="accountant", json={"first_day": 3})
        step("set_payroll_week_invalid", "PUT", "/api/settings/payroll-week", role="admin",
             json={"first_day": 9})
        step("set_intake_roles", "PUT", "/api/settings/asset-intake-roles", role="owner",
             json={"technician": True}, entity=org,
             prefix="settings.asset_intake_roles.updated")
        step("set_intake_roles_forbidden", "PUT", "/api/settings/asset-intake-roles",
             role="requester", json={"technician": False})
        step("set_workers_see_pay", "PUT", "/api/settings/workers-see-pay", role="owner",
             json={"enabled": True}, entity=org, prefix="settings.workers_see_pay.updated")
        step("set_workers_see_pay_forbidden", "PUT", "/api/settings/workers-see-pay",
             role="technician", json={"enabled": False})

        # ── Finance (invoice settings, accounts, draft invoice delete) ──
        step("fin_inv_settings", "PUT", "/api/finance/invoice-settings", role="admin",
             json={"issued_prefix": "st"}, entity=org,
             prefix="finance.invoice_settings.updated")
        step("fin_inv_settings_forbidden", "PUT", "/api/finance/invoice-settings",
             role="accountant", json={"issued_prefix": "xx"})
        step("fin_inv_settings_invalid", "PUT", "/api/finance/invoice-settings", role="admin",
             json={"issued_next_number": "not-a-number"})
        acc = call("POST", "/api/finance/accounts", role="accountant",
                   json={"name": "Синтетична каса", "type": "Cash"})["body"]["id"]
        step("fin_acc_update", "PUT", "/api/finance/accounts/%s" % acc, role="accountant",
             json={"name": "Каса 2"}, entity=acc, prefix="finance.account.updated")
        step("fin_acc_update_forbidden", "PUT", "/api/finance/accounts/%s" % acc,
             role="requester", json={"name": "x"})
        step("fin_acc_update_other_tenant", "PUT", "/api/finance/accounts/%s" % acc,
             role="accountant", tkey="B", json={"name": "x"})
        step("fin_acc_delete_forbidden", "DELETE", "/api/finance/accounts/%s" % acc,
             role="requester")
        step("fin_acc_delete", "DELETE", "/api/finance/accounts/%s" % acc, role="accountant",
             entity=acc, prefix="finance.account.deleted")
        inv = call("POST", "/api/finance/invoices", role="accountant", json={
            "direction": "Issued", "invoice_no": "ST-AUD2-1", "project_id": P,
            "counterparty_name": "Синтетичен клиент", "issue_date": "2026-11-28",
            "due_date": "2026-12-28",
            "lines": [{"description": "СМР", "qty": 1, "unit_price": 100}]})
        obs["inv_created"] = inv["status"]
        inv_id = body_id(inv)
        step("fin_inv_delete_forbidden", "DELETE", "/api/finance/invoices/%s" % inv_id,
             role="requester")
        step("fin_inv_delete", "DELETE", "/api/finance/invoices/%s" % inv_id,
             role="accountant", entity=inv_id, prefix="finance.invoice.deleted")
        step("fin_inv_delete_again", "DELETE", "/api/finance/invoices/%s" % inv_id,
             role="accountant")

        from app.audit.store import verify_tenant_chain
        obs["chain_ok"] = list(q(lambda: verify_tenant_chain(op_db, A["tenant_id"])))
        obs["chain_ok_b"] = list(q(lambda: verify_tenant_chain(op_db, B["tenant_id"])))
        client.close()

    out_json.write_text(json.dumps(obs, ensure_ascii=False, indent=1, sort_keys=True,
                                   default=str), encoding="utf-8")
    return obs


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 900) -> None:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX_OP + suffix, DB_PREFIX_SYS + suffix
    env = pm.child_env(mongo_url, op_name, sys_name)
    env["JWT_SECRET"] = "fixaud02-local-" + uuid.uuid4().hex
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child",
           "--mongo-url", mongo_url, "--out-json", str(out_json)]
    try:
        subprocess.run(cmd, cwd=str(BACKEND), timeout=timeout, check=True, env=env)
    finally:
        import pymongo
        c = pymongo.MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
        for name in (op_name, sys_name):
            assert name.startswith((DB_PREFIX_OP, DB_PREFIX_SYS))
            c.drop_database(name)
        c.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="FIX-AUD-02 audit harness")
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


# ═══════════════════════════════════════════════════════════════════ real-Mongo tests
def _real_refusal() -> str:
    try:
        return _pm01()._real_refusal()
    except Exception as exc:                                   # noqa: BLE001
        return "refused: %s" % exc


pytestmark = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")


@pytest.fixture(scope="module")
def obs(tmp_path_factory):
    out = tmp_path_factory.mktemp("fixaud02") / "results.json"
    run_in_child(os.environ["W0_03_REAL_MONGO_URL"], out)
    return json.loads(out.read_text(encoding="utf-8"))


def _delta(o, key):
    return o["after"][key] - o["before"][key]


def _one_event(obs, name, actor_role, action, entity_type, flow, retention, scope=None):
    o = obs[name]
    assert o["status"] in (200, 201), (name, o["status"], o["body"])
    assert len(o["events"]) == 1, (name, o["events"])
    assert _delta(o, "our_events") == 1, (name, o["before"]["our_events"],
                                          o["after"]["our_events"])
    e = o["events"][0]
    A = obs["fx"]["A"]
    assert e["action"] == action
    assert e["tenant_id"] == A["tenant_id"]
    assert e["actor_id"] == A["users"][actor_role]
    assert e["entity_type"] == entity_type and e["entity_id"] == o["entity_id"]
    assert e["source_flow"] == flow and e["retention_class"] == retention
    assert e["result"] == "success"
    assert e["effective_role_assignments"] and e["effective_role_assignments"][0]
    if scope == "project":
        assert e["scope_type"] == "project" and e["scope_id"] == A["project_id"]
    return e


def _nothing_written(o, *keys):
    keys = keys or BUSINESS
    for k in tuple(keys) + ("our_events",):
        assert _delta(o, k) == 0, (k, o["before"], o["after"])


# (scenario, actor role, action, entity_type, flow, retention, scope)
POSITIVE = [
    ("act_create", "admin", "activity_catalog.created", "activity_catalog", "FLOW-003", "R2", "project"),
    ("act_update", "admin", "activity_catalog.updated", "activity_catalog", "FLOW-003", "R2", "project"),
    ("act_delete", "admin", "activity_catalog.deleted", "activity_catalog", "FLOW-003", "R2", "project"),
    ("cp_create", "accountant", "contract_payment.created", "contract_payment", "FLOW-028", "R1", "project"),
    ("sa_create", "requester", "smr_analysis.created", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_update", "requester", "smr_analysis.updated", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_line_add", "requester", "smr_analysis.line_added", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_line_update", "requester", "smr_analysis.line_updated", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_line_toggle", "requester", "smr_analysis.line_toggled", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_bulk", "requester", "smr_analysis.bulk_updated", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_recalc", "owner", "smr_analysis.recalculated", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_ai_suggest", "requester", "smr_analysis.ai_suggestion_applied", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_ai_breakdown", "requester", "smr_analysis.ai_breakdown_applied", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_line_delete", "requester", "smr_analysis.line_deleted", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_snapshot", "requester", "smr_analysis.snapshot_created", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_approve", "owner", "smr_analysis.approved", "smr_analysis", "FLOW-023", "R1", "project"),
    ("sa_lock", "owner", "smr_analysis.locked", "smr_analysis", "FLOW-023", "R1", "project"),
    ("sa_to_offer", "owner", "smr_analysis.offer_created", "smr_analysis", "FLOW-023", "R1", "project"),
    ("sa_from_offer", "owner", "smr_analysis.created_from_offer", "smr_analysis", "FLOW-023", "R2", "project"),
    ("sa_import", "requester", "smr_analysis.imported", "smr_analysis", "FLOW-023", "R2", "project"),
    ("ai_create", "admin", "asset_item.created", "asset_item", "FLOW-011", "R2", None),
    ("ai_update", "admin", "asset_item.updated", "asset_item", "FLOW-011", "R2", None),
    ("ai_delete", "admin", "asset_item.deleted", "asset_item", "FLOW-011", "R2", None),
    ("au_create", "admin", "asset_unit.created", "asset_unit", "FLOW-011", "R2", None),
    ("au_update", "admin", "asset_unit.updated", "asset_unit", "FLOW-011", "R2", None),
    ("au_move", "technician", "asset_unit.moved", "asset_unit", "FLOW-011", "R2", None),
    ("au_delete", "admin", "asset_unit.deleted", "asset_unit", "FLOW-011", "R2", None),
    ("set_payroll_week", "admin", "settings.payroll_week.updated", "organization", "FLOW-028", "R1", None),
    ("set_intake_roles", "owner", "settings.asset_intake_roles.updated", "organization", "FLOW-002", "R1", None),
    ("set_workers_see_pay", "owner", "settings.workers_see_pay.updated", "organization", "FLOW-028", "R1", None),
    ("fin_inv_settings", "admin", "finance.invoice_settings.updated", "finance.invoice_settings", "FLOW-006", "R1", None),
    ("fin_acc_update", "accountant", "finance.account.updated", "finance.account", "FLOW-006", "R1", None),
    ("fin_acc_delete", "accountant", "finance.account.deleted", "finance.account", "FLOW-006", "R1", None),
    ("fin_inv_delete", "accountant", "finance.invoice.deleted", "finance.invoice", "FLOW-006", "R1", None),
]


@pytest.mark.parametrize("name,role,action,etype,flow,retention,scope", POSITIVE,
                         ids=[p[0] for p in POSITIVE])
def test_every_write_records_exactly_one_event(obs, name, role, action, etype, flow,
                                               retention, scope):
    _one_event(obs, name, role, action, etype, flow, retention, scope)


@pytest.mark.parametrize("name", [
    "act_create_forbidden", "act_update_forbidden", "act_delete_forbidden",
    "cp_create_forbidden", "sa_create_forbidden", "sa_to_offer_forbidden",
    "sa_import_forbidden", "ai_create_forbidden", "ai_update_forbidden",
    "au_create_forbidden", "au_delete_forbidden", "set_payroll_week_forbidden",
    "set_intake_roles_forbidden", "set_workers_see_pay_forbidden",
    "fin_inv_settings_forbidden", "fin_acc_update_forbidden", "fin_acc_delete_forbidden",
    "fin_inv_delete_forbidden"])
def test_forbidden_role_is_refused_and_writes_nothing(obs, name):
    o = obs[name]
    assert o["status"] == 403, (name, o["status"], o["body"])
    _nothing_written(o)
    assert o["after"]["org_a"] == o["before"]["org_a"]


@pytest.mark.parametrize("name,status", [
    ("act_create_other_tenant", 404), ("act_create_invalid", 422),
    ("act_update_other_tenant", 404),
    ("cp_create_invalid", 422),
    ("sa_create_other_tenant", 404), ("sa_create_invalid", 422),
    ("sa_update_other_tenant", 404), ("sa_line_add_invalid", 422),
    ("sa_line_update_unknown", 404), ("sa_line_delete_unknown", 404),
    ("sa_snapshot_other_tenant", 404),
    ("sa_approve_again", 400), ("sa_approve_other_tenant", 404),
    ("sa_lock_again", 400), ("sa_line_add_locked", 400),
    ("sa_from_offer_unknown", 404), ("sa_import_other_tenant", 404),
    ("ai_create_invalid", 400), ("ai_update_unknown", 404), ("ai_delete_with_units", 400),
    ("au_create_invalid", 400), ("au_create_unknown_item", 404), ("au_update_invalid", 400),
    ("au_move_invalid", 400),
    ("set_payroll_week_invalid", 422),
    ("fin_acc_update_other_tenant", 404), ("fin_inv_delete_again", 404),
])
def test_invalid_request_writes_nothing(obs, name, status):
    o = obs[name]
    assert o["status"] == status, (name, o["status"], o["body"])
    _nothing_written(o)
    assert o["after"]["org_a"] == o["before"]["org_a"]


def test_ai_breakdown_without_priced_lines_writes_and_records_nothing(obs):
    o = obs["sa_ai_breakdown_nothing"]
    assert o["status"] == 200, o
    _nothing_written(o)


def test_invalid_invoice_settings_write_nothing(obs):
    # DEBT: a non-numeric number is an unhandled ValueError (500) on main, not a 422.
    o = obs["fin_inv_settings_invalid"]
    assert o["status"] >= 400, o
    _nothing_written(o)


def test_business_rows_are_written_once(obs):
    assert _delta(obs["act_create"], "activity_catalog") == 1
    assert _delta(obs["act_delete"], "activity_catalog") == -1
    assert _delta(obs["cp_create"], "contract_payments") == 1
    assert _delta(obs["sa_create"], "smr_analyses") == 1
    assert _delta(obs["sa_snapshot"], "smr_analyses") == 1
    assert _delta(obs["sa_to_offer"], "offers") == 1
    assert _delta(obs["sa_import"], "smr_analyses") == 1
    assert _delta(obs["ai_create"], "asset_items") == 1
    assert _delta(obs["au_create"], "asset_units") == 1
    assert _delta(obs["au_create"], "asset_qr_codes") == 1
    assert _delta(obs["au_move"], "asset_movements") == 1
    assert _delta(obs["fin_inv_delete"], "invoices") == -1
    assert obs["inv_created"] == 201


def test_diffs_are_minimal_and_carry_no_personal_data(obs):
    cp = obs["cp_create"]["events"][0]["structured_diff"]
    assert cp["after"]["total_amount"] == 1200 and cp["after"]["tranche_count"] == 1
    assert "worker_name" not in json.dumps(cp, ensure_ascii=False)
    assert "Синтетичен работник" not in json.dumps(cp, ensure_ascii=False)
    u = obs["act_update"]["events"][0]["structured_diff"]
    assert u == {"before": {"default_labor_unit_cost": 4.5},
                 "after": {"default_labor_unit_cost": 5.0}}
    pw = obs["set_payroll_week"]["events"][0]["structured_diff"]
    assert pw["before"]["first_day"] == 6 and pw["after"]["first_day"] == 1
    ap = obs["sa_approve"]["events"][0]["structured_diff"]
    assert ap["before"]["status"] == "draft" and ap["after"]["status"] == "approved"
    off = obs["sa_to_offer"]["events"][0]["structured_diff"]
    assert off["after"]["offer_id"] and off["after"]["offer_no"].startswith("OFF-")
    mv = obs["au_move"]["events"][0]["structured_diff"]
    assert mv["after"]["action"] == "take" and mv["after"]["status"] == "in_use"
    acc = obs["fin_acc_update"]["events"][0]["structured_diff"]
    assert acc["after"] == {"name": "Каса 2"}
    inv = obs["fin_inv_settings"]["events"][0]["structured_diff"]
    assert inv["after"]["issued_prefix"] == "ST"


def test_the_tenant_chains_stay_valid(obs):
    assert obs["chain_ok"][0] is True, obs["chain_ok"]
    assert obs["chain_ok_b"][0] is True, obs["chain_ok_b"]


if __name__ == "__main__":
    sys.exit(main())
