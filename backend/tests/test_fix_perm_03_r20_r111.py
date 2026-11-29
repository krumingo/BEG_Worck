"""
FIX-PERM-03 — server permission changes decided by Krum (R111, R20, R112).

* R111: only Admin or Owner create an object (``POST /api/projects``); SiteManager -> 403
  and no record. Warehouses unchanged.
* R20 (Krum 06.11.2026, ``docs/architecture/RECOVERY_EXECUTION_PROPOSAL_2026-10-17.md``:
  company finance = Owner/Admin/Accountant): the Accountant READS, company-wide and only in
  his own tenant, ``GET /projects/{id}``, ``GET /projects/{id}/team``, ``GET /offers/{id}``,
  ``GET /activity-catalog?project_id=``, the offer version history
  (``GET /offers/{id}/versions`` and ``/versions/{n}``) and the pay-run preview
  ``GET /pay-runs/generate``. Every write keeps its rule (403 for the Accountant where it was
  403, no change in the database).
* R112: clients / counterparties are created only by Admin, Owner, Accountant — the forbidden
  test for SiteManager on ``POST /clients`` and ``POST /counterparties``.

Real Mongo (a disposable LOCAL replica set; the ST-01 synthetic tenants A and B; real JWT
from ``/api/auth/login``; the whole ``server.app``; off / shadow / enforce):

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27251/?replicaSet=rs0&directConnection=true' \\
        PYTHONPATH=. pytest tests/test_fix_perm_03_r20_r111.py -v --noconftest

Without ``W0_03_REAL_MONGO_URL`` only the DB-free tests run.
"""
from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:1")
os.environ.setdefault("DB_NAME", "fp03_unit_never_connected")

BACKEND = Path(__file__).resolve().parent.parent
MODES = ("off", "shadow", "enforce")
DB_PREFIX_OP, DB_PREFIX_SYS = "fp03_op_", "fp03_sys_"
ROLE_KEYS = ("owner", "admin", "requester", "accountant", "technician", "viewer")
P_START, P_END = "2026-11-02", "2026-11-08"
NOW = "2026-11-20T08:00:00+00:00"


# ═════════════════════════════════════════════════════════════════ DB-free
def _roles_in_source(fn) -> List[str]:
    import re
    src = inspect.getsource(inspect.unwrap(fn))
    m = re.search(r'\["role"\]\s+(?:not\s+)?in\s+[\[\(]([^\]\)]*)[\]\)]', src)
    assert m, fn.__name__
    return sorted(re.findall(r'"([^"]+)"', m.group(1)))


def test_r111_create_project_is_admin_owner_only():
    from app.routes import projects
    assert _roles_in_source(projects.create_project) == ["Admin", "Owner"]


def test_r20_writes_keep_their_rules():
    """The pay-run create/update stay Admin/Owner; the project / team / activity writes
    still ask can_manage_project (not the new read helper)."""
    from app.routes import offers, pay_runs, projects
    for fn in (pay_runs.create_pay_run, pay_runs.update_pay_run):
        assert _roles_in_source(fn) == ["Admin", "Owner"], fn.__name__
    for fn in (projects.update_project, projects.add_team_member, projects.remove_team_member,
               offers.update_activity, offers.delete_activity, offers.create_activity):
        src = inspect.getsource(inspect.unwrap(fn))
        assert "can_manage_project(user" in src and "can_read_project" not in src, fn.__name__


# ═════════════════════════════════════════════════════════════════ real Mongo
def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _pm01():
    return _load("fp03_pm01_helpers", "test_pm_01_permission_matrix.py")


def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    pm = _pm01()
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX_OP) and sys_name.startswith(DB_PREFIX_SYS)
    import server
    from fastapi.testclient import TestClient

    app = server.app
    app.router.on_startup.clear()
    app.router.on_shutdown.clear()
    seed_mod = pm._load_seed()
    rows: List[Dict[str, Any]] = []
    with TestClient(app, raise_server_exceptions=False) as tc:
        client = tc.portal.call(lambda: pm._make_client(mongo_url))
        op = client[op_name]
        report = tc.portal.call(lambda: seed_mod.seed(op, client[sys_name], pm.SYNTH_PASSWORD))
        fx = {t["key"]: t for t in report["tenants"]}
        a, b = fx["A"], fx["B"]
        org_a, p1 = a["tenant_id"], a["project_id"]
        ua = {u["key"]: u for u in a["users"]}
        ub = {u["key"]: u for u in b["users"]}
        tokens = {}
        for key in ROLE_KEYS:
            r = tc.post("/api/auth/login", json={"email": ua[key]["email"],
                                                 "password": pm.SYNTH_PASSWORD})
            assert r.status_code == 200, (key, r.text[:200])
            tokens[key] = r.json()["token"]
        r = tc.post("/api/auth/login", json={"email": ub["accountant"]["email"],
                                             "password": pm.SYNTH_PASSWORD})
        assert r.status_code == 200, r.text[:200]
        tokens["b_accountant"] = r.json()["token"]

        def call(key, method, url, **kw):
            kw.setdefault("headers", {})["Authorization"] = "Bearer " + tokens[key]
            resp = tc.request(method, url, **kw)
            try:
                body = resp.json()
            except Exception:                               # noqa: BLE001
                body = None
            return resp.status_code, body

        # ── fixtures on P1 of tenant A: a team member (through the API, as Owner), an
        # offer, two offer versions and an activity — the tenant's own org_id
        st, member = call("owner", "POST", "/api/projects/%s/team" % p1,
                          json={"user_id": ua["technician"]["id"],
                                "role_in_project": "Technician"})
        assert st == 201, (st, member)
        offer_id, act_id = "fp03-offer-1", "fp03-act-1"

        async def _fixtures():
            await op.offers.insert_one({
                "id": offer_id, "org_id": org_a, "project_id": p1, "offer_no": "OFF-0001",
                "title": "FP03 offer", "status": "Draft", "version": 1, "currency": "EUR",
                "vat_percent": 20, "lines": [], "subtotal": 0, "vat_amount": 0, "total": 0,
                "notes": "", "created_at": NOW, "updated_at": NOW})
            for n in (1, 2):
                await op.offer_versions.insert_one({
                    "id": "fp03-ver-%d" % n, "org_id": org_a, "project_id": p1,
                    "offer_id": offer_id, "version_number": n, "created_at": NOW,
                    "created_by": ua["owner"]["id"], "note": "v%d" % n, "is_auto_backup": False,
                    "snapshot_json": {"title": "FP03 offer", "lines": [], "total": 0}})
            await op.activity_catalog.insert_one({
                "id": act_id, "org_id": org_a, "project_id": p1, "code": "A1",
                "name": "FP03 activity", "default_unit": "m2", "active": True,
                "created_at": NOW, "updated_at": NOW})
        tc.portal.call(_fixtures)

        async def state():
            proj = await op.projects.find_one({"id": p1}, {"_id": 0})
            return {
                "project": proj,
                "projects": await op.projects.count_documents({}),
                "team": await op.project_team.find({"project_id": p1}, {"_id": 0}).sort("id", 1)
                .to_list(100),
                "activity": await op.activity_catalog.find({}, {"_id": 0}).sort("id", 1).to_list(100),
                "pay_runs": await op.pay_runs.count_documents({}),
                "offer": await op.offers.find_one({"id": offer_id}, {"_id": 0}),
                "versions": await op.offer_versions.count_documents({}),
                "clients": await op.clients.count_documents({}),
                "counterparties": await op.counterparties.count_documents({}),
            }

        reads = {
            "project": "/api/projects/%s" % p1,
            "team": "/api/projects/%s/team" % p1,
            "offer": "/api/offers/%s" % offer_id,
            "activity": "/api/activity-catalog?project_id=%s" % p1,
            "versions": "/api/offers/%s/versions" % offer_id,
            "version": "/api/offers/%s/versions/1" % offer_id,
            "pay_preview": "/api/pay-runs/generate?period_start=%s&period_end=%s" % (P_START, P_END),
        }
        for mode in MODES:
            os.environ["PERMISSION_SERVICE_MODE"] = mode
            # R20 reads, every role of A + the Accountant of tenant B on A's records
            for key in ROLE_KEYS + ("b_accountant",):
                for name, url in reads.items():
                    st, body = call(key, "GET", url)
                    rows.append({"mode": mode, "role": key, "call": "read:" + name,
                                 "status": st, "body": body})
            # R20: the Accountant's write attempts on the same resources
            writes = [
                ("put_project", "PUT", "/api/projects/%s" % p1, {"name": "FP03 changed"}),
                ("add_team", "POST", "/api/projects/%s/team" % p1,
                 {"user_id": ua["viewer"]["id"], "role_in_project": "Viewer"}),
                ("remove_team", "DELETE", "/api/projects/%s/team/%s" % (p1, member["id"]), None),
                ("create_activity", "POST", "/api/activity-catalog",
                 {"project_id": p1, "name": "FP03 new activity"}),
                ("update_activity", "PUT", "/api/activity-catalog/%s" % act_id,
                 {"name": "FP03 changed"}),
                ("delete_activity", "DELETE", "/api/activity-catalog/%s" % act_id, None),
                ("create_pay_run", "POST", "/api/pay-runs",
                 {"run_type": "weekly", "period_start": P_START, "period_end": P_END,
                  "rows": [], "status": "draft"}),
                ("create_project", "POST", "/api/projects",
                 {"code": "FP03-ACC-%s" % mode, "name": "FP03 by accountant"}),
            ]
            for name, method, url, body in writes:
                before = tc.portal.call(state)
                kw = {"json": body} if body is not None else {}
                st, resp = call("accountant", method, url, **kw)
                after = tc.portal.call(state)
                rows.append({"mode": mode, "role": "accountant", "call": "write:" + name,
                             "status": st, "body": resp, "unchanged": before == after})
            # R111: create a project
            for key in ("requester", "accountant", "technician", "viewer", "owner", "admin"):
                code = "FP03-%s-%s" % (key, mode)
                before = tc.portal.call(state)
                st, resp = call(key, "POST", "/api/projects",
                                json={"code": code, "name": "FP03 %s" % key})
                found = tc.portal.call(lambda: op.projects.count_documents({"code": code}))
                after = tc.portal.call(state)
                rows.append({"mode": mode, "role": key, "call": "create_project",
                             "status": st, "found": found,
                             "projects_delta": after["projects"] - before["projects"]})
            # R112: SiteManager creates a client / a counterparty
            for name, url, body in (
                    ("client", "/api/clients",
                     {"first_name": "FP03", "last_name": mode, "phone": "+35988800%04d"
                      % MODES.index(mode)}),
                    ("counterparty", "/api/counterparties",
                     {"name": "FP03 counterparty %s" % mode})):
                for key in ("requester", "accountant"):
                    before = tc.portal.call(state)
                    if key == "accountant":
                        body = dict(body, **({"phone": "+35988810%04d" % MODES.index(mode)}
                                             if "phone" in body else
                                             {"name": body["name"] + " acc"}))
                    st, resp = call(key, "POST", url, json=body)
                    after = tc.portal.call(state)
                    coll = "clients" if name == "client" else "counterparties"
                    rows.append({"mode": mode, "role": key, "call": "r112:" + name,
                                 "status": st, "delta": after[coll] - before[coll]})
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
    data = {"rows": rows}
    out_json.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    return data


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 1800) -> Dict[str, Any]:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX_OP + suffix, DB_PREFIX_SYS + suffix
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child", "--mongo-url", mongo_url,
           "--out-json", str(out_json)]
    try:
        subprocess.run(cmd, cwd=str(BACKEND), timeout=timeout, check=True,
                       env=pm.child_env(mongo_url, op_name, sys_name))
    finally:
        import pymongo
        c = pymongo.MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
        for name in (op_name, sys_name):
            assert name.startswith((DB_PREFIX_OP, DB_PREFIX_SYS))
            c.drop_database(name)
        c.close()
    return json.loads(out_json.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    url = os.environ.get("W0_03_REAL_MONGO_URL")
    if not url:
        pytest.skip("W0_03_REAL_MONGO_URL not set (a disposable local replica set)")
    return run_in_child(url, tmp_path_factory.mktemp("fp03") / "result.json")


def _rows(run, **flt):
    out = [r for r in run["rows"] if all(r.get(k) == v for k, v in flt.items())]
    assert out, flt
    return out


def _one(run, **flt):
    out = _rows(run, **flt)
    assert len(out) == 1, flt
    return out[0]


READS = ("project", "team", "offer", "activity", "versions", "version", "pay_preview")


@pytest.mark.parametrize("mode", MODES)
def test_r20_accountant_reads_company_wide(run, mode):
    """The Accountant is no member of P1 and reads every R20 resource (200)."""
    for name in READS:
        r = _one(run, mode=mode, role="accountant", call="read:" + name)
        assert r["status"] == 200, (name, r["status"], r["body"])
    body = lambda n: _one(run, mode=mode, role="accountant", call="read:" + n)["body"]  # noqa: E731
    assert body("project")["id"] and body("project")["name"]
    assert any(m.get("role_in_project") == "Technician" for m in body("team"))
    assert body("offer")["id"] == "fp03-offer-1"
    assert [x["id"] for x in body("activity")] == ["fp03-act-1"]
    assert [v["version_number"] for v in body("versions")["items"]] == [2, 1]
    assert body("version")["version_number"] == 1
    assert "rows" in body("pay_preview")


@pytest.mark.parametrize("mode", MODES)
def test_r20_owner_admin_unchanged_and_non_members_still_refused(run, mode):
    for key in ("owner", "admin"):
        for name in READS:
            assert _one(run, mode=mode, role=key, call="read:" + name)["status"] == 200, (key, name)
    # Viewer and the SiteManager are no members of P1; the Technician is a member, but
    # not a manager (versions) and not a finance role (pay-run preview). Unchanged.
    expect = {
        "viewer": {n: 403 for n in READS},
        "requester": {n: 403 for n in READS},
        "technician": {"project": 200, "team": 200, "offer": 200, "activity": 200,
                       "versions": 403, "version": 403, "pay_preview": 403},
    }
    for key, by_name in expect.items():
        for name, status in by_name.items():
            r = _one(run, mode=mode, role=key, call="read:" + name)
            assert r["status"] == status, (key, name, r["status"], r["body"])


@pytest.mark.parametrize("mode", MODES)
def test_r20_other_tenant_accountant_is_denied(run, mode):
    """Tenant B's Accountant on tenant A's project / offer: nothing is found or read."""
    for name in ("project", "team", "offer", "versions", "version"):
        r = _one(run, mode=mode, role="b_accountant", call="read:" + name)
        assert r["status"] in (403, 404), (name, r["status"], r["body"])
    r = _one(run, mode=mode, role="b_accountant", call="read:activity")
    assert r["status"] == 403, r
    # his own preview reads only his own tenant: no row of tenant A
    r = _one(run, mode=mode, role="b_accountant", call="read:pay_preview")
    assert r["status"] == 200 and "fp03" not in json.dumps(r["body"]), r["status"]


@pytest.mark.parametrize("mode", MODES)
def test_r20_accountant_writes_are_still_refused_and_change_nothing(run, mode):
    for name in ("put_project", "add_team", "remove_team", "create_activity",
                 "update_activity", "delete_activity", "create_pay_run", "create_project"):
        r = _one(run, mode=mode, role="accountant", call="write:" + name)
        assert r["status"] == 403, (name, r["status"], r["body"])
        assert r["unchanged"] is True, name


@pytest.mark.parametrize("mode", MODES)
def test_r111_only_admin_owner_create_a_project(run, mode):
    for key in ("requester", "accountant", "technician", "viewer"):
        r = _one(run, mode=mode, role=key, call="create_project")
        assert r["status"] == 403, (key, r["status"])
        assert r["found"] == 0 and r["projects_delta"] == 0, key
    for key in ("owner", "admin"):
        r = _one(run, mode=mode, role=key, call="create_project")
        assert r["status"] == 201 and r["found"] == 1 and r["projects_delta"] == 1, (key, r)


@pytest.mark.parametrize("mode", MODES)
def test_r112_site_manager_creates_no_client_or_counterparty(run, mode):
    for name in ("client", "counterparty"):
        r = _one(run, mode=mode, role="requester", call="r112:" + name)
        assert r["status"] == 403 and r["delta"] == 0, (name, r)
        r = _one(run, mode=mode, role="accountant", call="r112:" + name)
        assert r["status"] == 201 and r["delta"] == 1, (name, r)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="FIX-PERM-03 harness")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--mongo-url", default=os.environ.get("W0_03_REAL_MONGO_URL", ""))
    parser.add_argument("--out-json", required=True)
    args = parser.parse_args(argv)
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    _pm01()._check_local(args.mongo_url)
    run_harness(args.mongo_url, Path(args.out_json))
    return 0


if __name__ == "__main__":
    sys.exit(main())
