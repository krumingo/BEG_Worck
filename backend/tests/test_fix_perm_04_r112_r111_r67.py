"""
FIX-PERM-04 — Krum's rules on the remaining routes (R112, R111, R20; R67 on the screen).

* R112 (``docs/ops/DECISIONS.md``: clients and counterparties are created only by the
  office - Admin, Owner, Accountant): also ``POST /clients/find-or-create``,
  ``POST /clients/company``, ``POST /clients/person``, ``POST /persons`` and
  ``POST /companies`` (the project-owner persons / companies; no worker or employee is
  written there - workers are ``users`` / ``employee_profiles``). Any other role -> 403 and
  no record.
* R111 (objects are created only by Admin/Owner): also
  ``POST /projects/{id}/create-sub-project``, ``/wrap-in-group`` and
  ``/projects/{group}/add-subproject``. The SiteManager is refused even as the SiteManager
  member of the project.
* R20 (company finance = Owner/Admin/Accountant, read): ``GET /offers?project_id=`` answers
  the Accountant like the list without ``project_id`` - every project of his own tenant;
  another tenant's project stays refused. The other reads of ProjectDetailPage are
  recorded for the Accountant (a non-member) and must not answer 403.
* R67 is a screen change (OfferVersionsPanel save / restore follow ``require_money_write``);
  the server rule is unchanged and asserted DB-free in test_fix_perm_02_screen_access.py.

Real Mongo (a disposable LOCAL replica set; the ST-01 synthetic tenants A and B; real JWT
from ``/api/auth/login``; the whole ``server.app``; off / shadow / enforce):

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27291/?replicaSet=rs0&directConnection=true' \\
        PYTHONPATH=. pytest tests/test_fix_perm_04_r112_r111_r67.py -v --noconftest

Without ``W0_03_REAL_MONGO_URL`` only the DB-free tests run.
"""
from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:1")
os.environ.setdefault("DB_NAME", "fp04_unit_never_connected")

BACKEND = Path(__file__).resolve().parent.parent
MODES = ("off", "shadow", "enforce")
DB_PREFIX_OP, DB_PREFIX_SYS = "fp04_op_", "fp04_sys_"
ROLE_KEYS = ("owner", "admin", "requester", "accountant", "technician", "viewer")
OFFICE = ("owner", "admin", "accountant")
NOT_OFFICE = ("requester", "technician", "viewer")
NOW = "2026-11-20T08:00:00+00:00"

# R112: (name, url, collection the record lands in)
CLIENT_CREATES = (
    ("find_or_create", "/api/clients/find-or-create", "clients"),
    ("client_company", "/api/clients/company", "companies"),
    ("client_person", "/api/clients/person", "persons"),
    ("persons", "/api/persons", "persons"),
    ("companies", "/api/companies", "companies"),
)
SUB_CREATES = ("create_sub_project", "wrap_in_group", "add_subproject")


# ═════════════════════════════════════════════════════════════════ DB-free
def _roles_in_source(fn) -> List[str]:
    src = inspect.getsource(inspect.unwrap(fn))
    m = re.search(r'\["role"\]\s+(?:not\s+)?in\s+[\[\(]([^\]\)]*)[\]\)]', src)
    assert m, fn.__name__
    return sorted(re.findall(r'"([^"]+)"', m.group(1)))


def test_r111_sub_object_routes_are_admin_owner_only():
    from app.routes import projects
    for fn in (projects.create_project, projects.create_sub_project, projects.wrap_in_group,
               projects.add_subproject_to_group):
        assert _roles_in_source(fn) == ["Admin", "Owner"], fn.__name__


def test_r112_every_client_create_route_is_the_office():
    from app.routes import clients, projects
    for fn in (projects.create_person, projects.create_company):
        assert _roles_in_source(fn) == ["Accountant", "Admin", "Owner"], fn.__name__
    for fn in (clients.create_client, clients.find_or_create_client,
               clients.create_company_client, clients.create_person_client):
        src = inspect.getsource(inspect.unwrap(fn))
        # the check comes before the first database access
        assert src.index("if not finance_permission(user):") < src.index("await "), fn.__name__


def test_r20_offer_list_by_project_uses_the_read_helper():
    from app.routes import offers
    src = inspect.getsource(inspect.unwrap(offers.list_offers))
    assert "can_read_project(user, project_id)" in src and "can_access_project" not in src


# ═════════════════════════════════════════════════════════════════ real Mongo
def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _pm01():
    return _load("fp04_pm01_helpers", "test_pm_01_permission_matrix.py")


def _client_body(name: str, tag: int) -> Dict[str, Any]:
    """A unique, valid body for the R112 route ``name`` (``tag`` makes it unique)."""
    phone = "+359887%06d" % tag
    eik = "%09d" % (200000000 + tag)
    if name == "find_or_create":
        return {"first_name": "FP04", "last_name": "c%d" % tag, "phone": phone}
    if name == "client_company":
        return {"company_name": "FP04 company %d" % tag, "eik": eik}
    if name == "client_person":
        return {"full_name": "FP04 person %d" % tag, "phone": phone}
    if name == "persons":
        return {"phone": phone, "first_name": "FP04", "last_name": "p%d" % tag}
    return {"eik": eik, "name": "FP04 company %d" % tag}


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
        org_a, org_b, p1 = a["tenant_id"], b["tenant_id"], a["project_id"]
        ua = {u["key"]: u for u in a["users"]}
        ub = {u["key"]: u for u in b["users"]}
        tokens = {}
        for key in ROLE_KEYS:
            r = tc.post("/api/auth/login", json={"email": ua[key]["email"],
                                                 "password": pm.SYNTH_PASSWORD})
            assert r.status_code == 200, (key, r.text[:200])
            tokens[key] = r.json()["token"]
        for key in ("accountant", "admin"):
            r = tc.post("/api/auth/login", json={"email": ub[key]["email"],
                                                 "password": pm.SYNTH_PASSWORD})
            assert r.status_code == 200, r.text[:200]
            tokens["b_" + key] = r.json()["token"]

        def call(key, method, url, **kw):
            kw.setdefault("headers", {})["Authorization"] = "Bearer " + tokens[key]
            resp = tc.request(method, url, **kw)
            try:
                body = resp.json()
            except Exception:                               # noqa: BLE001
                body = None
            return resp.status_code, body

        async def count(coll, org):
            return await op[coll].count_documents({"org_id": org})

        def counts():
            return {(c, o): tc.portal.call(lambda c=c, o=o: count(c, o))
                    for c in ("clients", "companies", "persons", "projects")
                    for o in (org_a, org_b)}

        # ── fixtures on P1 of tenant A: an offer (the tenant's own org_id); the Technician
        # is a member of P1 (the R20 membership control)
        st, _ = call("owner", "POST", "/api/projects/%s/team" % p1,
                     json={"user_id": ua["technician"]["id"], "role_in_project": "Technician"})
        assert st == 201, st

        async def _offer():
            await op.offers.insert_one({
                "id": "fp04-offer-1", "org_id": org_a, "project_id": p1, "offer_no": "OFF-0001",
                "title": "FP04 offer", "status": "Draft", "version": 1, "currency": "EUR",
                "vat_percent": 20, "lines": [], "subtotal": 0, "vat_amount": 0, "total": 0,
                "notes": "", "created_at": NOW, "updated_at": NOW})
        tc.portal.call(_offer)

        def new_project(code):
            """A fresh, top-level project of tenant A (Owner) whose SiteManager member is the
            ST-01 SiteManager ("requester") - so his refusal is the role, not membership."""
            st, body = call("owner", "POST", "/api/projects", json={"code": code, "name": code})
            assert st == 201, (st, body)
            st, _ = call("owner", "POST", "/api/projects/%s/team" % body["id"],
                         json={"user_id": ua["requester"]["id"], "role_in_project": "SiteManager"})
            assert st == 201, st
            return body["id"]

        def sub_call(key, name, pid, mode):
            if name == "create_sub_project":
                return call(key, "POST", "/api/projects/%s/create-sub-project" % pid,
                            json={"name": "FP04 sub %s %s" % (key, mode)})
            if name == "wrap_in_group":
                return call(key, "POST", "/api/projects/%s/wrap-in-group" % pid,
                            json={"new_subproject_name": "FP04 wrap %s %s" % (key, mode)})
            return call(key, "POST", "/api/projects/%s/add-subproject" % pid,
                        json={"name": "FP04 add %s %s" % (key, mode)})

        tag = 0
        for mode in MODES:
            os.environ["PERMISSION_SERVICE_MODE"] = mode
            # ── R112: every role of A, and the Accountant of tenant B
            for name, url, coll in CLIENT_CREATES:
                for key in ROLE_KEYS + ("b_accountant",):
                    tag += 1
                    body = _client_body(name, tag)
                    before = counts()
                    st, resp = call(key, "POST", url, json=body)
                    after = counts()
                    rows.append({
                        "mode": mode, "role": key, "call": "r112:" + name, "status": st,
                        "delta_a": after[(coll, org_a)] - before[(coll, org_a)],
                        "delta_b": after[(coll, org_b)] - before[(coll, org_b)],
                        "other_deltas": sorted(k[0] + "/" + ("A" if k[1] == org_a else "B")
                                               for k in after
                                               if k[0] != coll and after[k] != before[k])})
                # find-or-create of an EXISTING phone: the SiteManager learns nothing either
                tag += 1
                if name == "find_or_create":
                    body = _client_body(name, tag)
                    st, _ = call("owner", "POST", url, json=body)
                    assert st == 200, st
                    st, resp = call("requester", "POST", url, json=body)
                    rows.append({"mode": mode, "role": "requester", "call": "r112:find_existing",
                                 "status": st, "body": resp})

            # ── R111: sub-objects. One fresh project per attempt that may succeed.
            for name in SUB_CREATES:
                for key in ("requester", "accountant", "technician", "viewer", "owner", "admin",
                            "b_admin"):
                    pid = new_project("FP04-%s-%s-%s" % (name[:4], key, mode))
                    target = pid
                    if name == "add_subproject":
                        st, grp = sub_call("owner", "wrap_in_group", pid, mode + "-pre")
                        assert st == 201, (st, grp)
                        target = grp["group_id"]
                    before = counts()
                    st, resp = sub_call(key, name, target, mode)
                    after = counts()
                    rows.append({
                        "mode": mode, "role": key, "call": "r111:" + name, "status": st,
                        "projects_delta_a": after[("projects", org_a)] - before[("projects", org_a)],
                        "projects_delta_b": after[("projects", org_b)] - before[("projects", org_b)],
                        "parent_after": tc.portal.call(lambda: op.projects.find_one(
                            {"id": target}, {"_id": 0, "parent_project_id": 1, "is_group": 1}))})

            # ── R20: the offer list of a project
            for key in ROLE_KEYS + ("b_accountant",):
                st, body = call(key, "GET", "/api/offers?project_id=%s" % p1)
                rows.append({"mode": mode, "role": key, "call": "r20:offers_by_project",
                             "status": st, "body": body})
                st, body = call(key, "GET", "/api/offers")
                rows.append({"mode": mode, "role": key, "call": "r20:offers_all",
                             "status": st, "body": body})
            # ── R20: the other reads of ProjectDetailPage, the Accountant (no member of P1)
            for url in DETAIL_READS:
                st, body = call("accountant", "GET", url % {"p": p1})
                rows.append({"mode": mode, "role": "accountant", "call": "detail:" + url,
                             "status": st})
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
    data = {"rows": rows}
    out_json.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    return data


# The GET calls of ProjectDetailPage.js and the panels it renders (tabs), P1 of tenant A.
DETAIL_READS = (
    "/api/projects/%(p)s", "/api/projects/%(p)s/dashboard", "/api/projects/%(p)s/team",
    "/api/projects/%(p)s/pending-reports", "/api/projects/%(p)s/aggregate",
    "/api/daily-reports/project-day-status/%(p)s", "/api/projects/%(p)s/smr-aggregated",
    "/api/offers?project_id=%(p)s", "/api/smr-analyses?project_id=%(p)s", "/api/extra-works",
    "/api/project-material-ledger/%(p)s", "/api/project-smr-view/%(p)s",
    "/api/projects/%(p)s/locations", "/api/projects/%(p)s/smr-groups/tree",
    "/api/projects/%(p)s/pnl", "/api/projects/%(p)s/pnl/summary",
    "/api/projects/%(p)s/expected-actual", "/api/projects/%(p)s/material-waste",
    "/api/projects/%(p)s/activities-overview", "/api/projects/%(p)s/centralized-reports",
    "/api/projects/%(p)s/centralized-reports/activities",
    "/api/projects/%(p)s/centralized-reports/personnel",
    "/api/projects/%(p)s/financial-results", "/api/projects/%(p)s/site-workers",
    "/api/projects/%(p)s/client-info", "/api/daily-reports/available-smr/%(p)s",
    "/api/assets/units?location_type=project&location_id=%(p)s&page_size=300",
)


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
    return run_in_child(url, tmp_path_factory.mktemp("fp04") / "result.json")


def _one(run, **flt):
    out = [r for r in run["rows"] if all(r.get(k) == v for k, v in flt.items())]
    assert len(out) == 1, (flt, len(out))
    return out[0]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", [c[0] for c in CLIENT_CREATES])
def test_r112_only_the_office_creates_a_client(run, mode, name):
    for key in NOT_OFFICE:
        r = _one(run, mode=mode, role=key, call="r112:" + name)
        assert r["status"] == 403, (key, r)
        assert r["delta_a"] == 0 and r["delta_b"] == 0 and r["other_deltas"] == [], (key, r)
    ok = 200 if name == "find_or_create" else 201
    for key in OFFICE:
        r = _one(run, mode=mode, role=key, call="r112:" + name)
        assert r["status"] == ok and r["delta_a"] == 1 and r["delta_b"] == 0, (key, r)
    # the Accountant of tenant B writes into tenant B only
    r = _one(run, mode=mode, role="b_accountant", call="r112:" + name)
    assert r["status"] == ok and r["delta_a"] == 0 and r["delta_b"] == 1, r


@pytest.mark.parametrize("mode", MODES)
def test_r112_find_or_create_refuses_before_the_lookup(run, mode):
    r = _one(run, mode=mode, role="requester", call="r112:find_existing")
    assert r["status"] == 403 and "client" not in json.dumps(r["body"]), r


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", SUB_CREATES)
def test_r111_only_admin_owner_create_a_sub_object(run, mode, name):
    for key in ("requester", "accountant", "technician", "viewer"):
        r = _one(run, mode=mode, role=key, call="r111:" + name)
        assert r["status"] == 403, (key, r)
        assert r["projects_delta_a"] == 0 and r["projects_delta_b"] == 0, (key, r)
        if name == "wrap_in_group":
            assert not r["parent_after"].get("parent_project_id"), (key, r)
    for key in ("owner", "admin"):
        r = _one(run, mode=mode, role=key, call="r111:" + name)
        assert r["status"] == 201 and r["projects_delta_a"] >= 1, (key, r)
    # tenant B's Admin on tenant A's project: not found, nothing written anywhere
    r = _one(run, mode=mode, role="b_admin", call="r111:" + name)
    assert r["status"] in (403, 404), r
    assert r["projects_delta_a"] == 0 and r["projects_delta_b"] == 0, r


@pytest.mark.parametrize("mode", MODES)
def test_r20_accountant_lists_the_offers_of_a_project(run, mode):
    r = _one(run, mode=mode, role="accountant", call="r20:offers_by_project")
    assert r["status"] == 200, r
    assert [o["id"] for o in r["body"]] == ["fp04-offer-1"]
    # the same offers as the list without project_id (which he already read)
    full = _one(run, mode=mode, role="accountant", call="r20:offers_all")
    assert full["status"] == 200
    assert [o["id"] for o in full["body"] if o["project_id"] == r["body"][0]["project_id"]] \
        == ["fp04-offer-1"]
    for key in ("owner", "admin", "technician"):          # Technician: member of P1
        assert _one(run, mode=mode, role=key, call="r20:offers_by_project")["status"] == 200, key
    for key in ("requester", "viewer"):                    # no members: unchanged
        assert _one(run, mode=mode, role=key, call="r20:offers_by_project")["status"] == 403, key


@pytest.mark.parametrize("mode", MODES)
def test_r20_other_tenant_accountant_is_denied(run, mode):
    r = _one(run, mode=mode, role="b_accountant", call="r20:offers_by_project")
    assert r["status"] == 403, r
    r = _one(run, mode=mode, role="b_accountant", call="r20:offers_all")
    assert r["status"] == 200 and "fp04-offer-1" not in json.dumps(r["body"]), r


@pytest.mark.parametrize("mode", MODES)
def test_r20_project_detail_reads_do_not_refuse_the_accountant(run, mode):
    refused = [r["call"] for r in run["rows"]
               if r["mode"] == mode and r["call"].startswith("detail:") and r["status"] == 403]
    assert refused == [], refused


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="FIX-PERM-04 harness")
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
