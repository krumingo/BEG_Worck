"""
RC90 WP-01 — roles, rights, the test firm (docs/ops/MASTER_PLAN_90.md, block WP-01).

Rows (positive and forbidden), every API row in ``off``, ``shadow`` and ``enforce``:

1.  "Worker" is a role everywhere roles are checked: ROLES (both copies), the legacy →
    canonical map (``worker``), the frontend mirror of the field roles;
2.  the RC90 test firm (``mark_test_firm``): an Owner creates the 8 role users (Admin,
    SiteManager, Technician, Worker, Accountant, Warehousekeeper, Driver, Viewer) — no user
    limit; a firm WITHOUT the mark keeps the old limit of 3 (LIMIT_USERS_EXCEEDED);
    in shadow/enforce the new Worker gets the company assignment ``worker``;
3.  an unknown role is refused (400), nothing written;
4.  Р182: /my-pay-summary refuses Worker / Technician / Driver (FIELD_ROLE_NO_PAY) even with
    "workers see pay" on; a non-field role still gets it; /settings/workers-see-pay says
    ``enabled: false`` to a field role;
5.  "Часове" (/my-hours-summary): own lines only (not another worker's, not another firm's),
    both report formats, no money key anywhere in the answer, period validation;
6.  "Права" (/users/{id}/permissions): Owner/Admin read assignments + project teams;
    a field role → 403; a user of another firm → 404; nothing is written;
7.  FLOW-048: only Owner/Admin appoint a SiteManager on a project team
    (``can_assign_team_role`` / ``require_team_role_assignable``);
8.  limits: ``limits_override`` (None = unlimited, bad values ignored) in
    ``deps.modules.enforce_limit`` and ``billing.check_limit``;
9.  ``mark_test_firm`` is idempotent and refuses an unknown firm;
10. mobile defaults: Worker without attendance (Р189), Driver records trips (create);
11. the shadow report (scripts/rc90_wp01_shadow_report.py) counts and groups the log lines;
12. the canonical ``worker`` / ``driver`` roles hold no money action.

Runs on ``mongomock_motor`` and, when ``W0_03_REAL_MONGO_URL`` names a disposable LOCAL
MongoDB, again against it. Authentication is real (a JWT the route verifies).

    PYTHONPATH=. pytest tests/test_wp01_01_roles_rights.py -v --noconftest
"""
import asyncio
import importlib.util
import re
import sys
import uuid
from pathlib import Path

import pytest

from tests.test_r0_05_pay_run_selected_only import _real_refusal, _token

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent

ORG_T, ORG_P, ORG_X = "ORG-WP01-TEST", "ORG-WP01-PLAIN", "ORG-WP01-OTHER"
PASSWORD = "Wp01-test-only-Pass1!"
USERS = {   # id -> (org, role)
    "owner-t": (ORG_T, "Owner"), "admin-t": (ORG_T, "Admin"), "sm-t": (ORG_T, "SiteManager"),
    "tech-t": (ORG_T, "Technician"), "worker-t": (ORG_T, "Worker"), "worker2-t": (ORG_T, "Worker"),
    "driver-t": (ORG_T, "Driver"), "wh-t": (ORG_T, "Warehousekeeper"),
    "owner-p": (ORG_P, "Owner"),
    "owner-x": (ORG_X, "Owner"), "worker-x": (ORG_X, "Worker"),
}
EIGHT_ROLES = ["Admin", "SiteManager", "Technician", "Worker", "Accountant", "Warehousekeeper",
               "Driver", "Viewer"]
MODES = ["off", "shadow", "enforce"]


@pytest.fixture(params=["mongomock", pytest.param("real", marks=pytest.mark.skipif(
    bool(_real_refusal()), reason=_real_refusal() or "ok"))])
def backend(request):
    return request.param


@pytest.fixture(params=MODES)
def mode(request):
    return request.param


def hdr(uid):
    org, role = USERS[uid]
    return _token(uid, org, role)


_HASH = {}


def _hash():
    if "h" not in _HASH:
        from app.deps.auth import hash_password
        _HASH["h"] = hash_password(PASSWORD)
    return _HASH["h"]


class _Dbs:
    def __init__(self, backend):
        tag = uuid.uuid4().hex[:10]
        self.backend, self.client, self.names = backend, None, ("wp01_op_" + tag, "wp01_sys_" + tag)

    async def __aenter__(self):
        if self.backend == "real":
            from motor.motor_asyncio import AsyncIOMotorClient
            from tests.test_w0_03c_real_mongo import REAL_URL
            self.client = AsyncIOMotorClient(REAL_URL, serverSelectionTimeoutMS=5000)
        else:
            from mongomock_motor import AsyncMongoMockClient
            self.client = AsyncMongoMockClient()
        return self.client[self.names[0]], self.client[self.names[1]]

    async def __aexit__(self, *exc):
        if self.backend == "real":
            for name in self.names:
                await self.client.drop_database(name)
            self.client.close()


async def _seed(op, sysdb):
    from app.permissions.catalog import LEGACY_ROLE_MAP
    for org in (ORG_T, ORG_P, ORG_X):
        await op.organizations.insert_one({"id": org, "name": "Org " + org})
        await sysdb.tenant_registry.insert_one({"id": org, "legacy_org_id": org, "status": "active",
                                                "database_name": op.name})
    # ORG_X has an ordinary enterprise subscription; ORG_P has none (old free limits: 3 users);
    # ORG_T becomes the test firm through the real script function.
    await op.subscriptions.insert_one({"id": "sub-x", "org_id": ORG_X, "plan_id": "enterprise",
                                       "status": "active"})
    for uid, (org, role) in USERS.items():
        await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": True,
                                   "email": uid + "@wp01.example", "password_hash": _hash(),
                                   "first_name": uid, "last_name": "Тест", "phone": "000"})
        await sysdb.tenant_memberships.insert_one({"id": "tm_" + uid, "user_id": uid,
                                                   "tenant_id": org, "status": "active"})
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra_" + uid, "user_id": uid, "tenant_id": org, "role_id": LEGACY_ROLE_MAP[role],
            "scope_type": "company", "scope_id": None, "module": None, "permissions": [],
            "status": "active", "sync_source": "users.role", "created_by": "owner-t",
            "created_at": "2026-12-01T08:00:00+00:00"})
    from scripts.create_company import mark_test_firm
    await mark_test_firm(op, ORG_T, actor_id="owner-t")
    # projects + a team row for the "Права" view and the hours
    for pid, org, code in (("prj-a", ORG_T, "A-01"), ("prj-b", ORG_T, "B-02"), ("prj-x", ORG_X, "X-09")):
        await op.projects.insert_one({"id": pid, "org_id": org, "code": code, "name": "Обект " + code,
                                      "status": "Active"})
    await op.project_team.insert_one({"id": "pt-1", "org_id": ORG_T, "tenant_id": ORG_T,
                                      "project_id": "prj-a", "user_id": "worker-t",
                                      "role_in_project": "Technician", "active": True,
                                      "from_date": "2026-12-01", "to_date": None})


def _app(monkeypatch, op, sysdb, mode):
    from fastapi import FastAPI
    import app.db as appdb
    from app.deps import auth as deps_auth, modules as deps_modules
    from app.master_data.deps import ENV_MODE
    from app.routes import auth as r_auth, settings as r_settings, billing as r_billing
    from app.tenancy import guard, registry, resolver
    from app.utils import audit as u_audit

    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", mode)
    monkeypatch.setenv("AUTH_EVENT_HMAC_KEY", "wp01-test-only-hmac-key")
    # test_w0_02_permission_core replaces routes.auth.enforce_limit with a no-op for good
    # (no restore); the limit is what this file tests, so bind the real one back.
    monkeypatch.setattr(r_auth, "enforce_limit", deps_modules.enforce_limit)
    for module in (appdb, deps_auth, deps_modules, r_auth, r_settings, r_billing, u_audit):
        monkeypatch.setattr(module, "db", op)
    monkeypatch.setattr(registry, "system_db", sysdb)
    for coll in ("tenant_registry", "tenant_memberships", "tenant_role_assignments"):
        monkeypatch.setattr(registry, coll, sysdb[coll])

    async def _get_db(tenant_id, require_operational=False):
        t = await registry.get_tenant(tenant_id)
        if not t:
            raise resolver.TenantNotFound(tenant_id)
        return op
    monkeypatch.setattr(resolver, "get_tenant_db", _get_db)
    monkeypatch.setattr(guard, "get_tenant_db", _get_db)
    app = FastAPI()
    for router in (r_auth.router, r_settings.router):
        app.include_router(router, prefix="/api")
    return app


def run(monkeypatch, backend, mode, scenario):
    import httpx

    async def go():
        async with _Dbs(backend) as (op, sysdb):
            await _seed(op, sysdb)
            app = _app(monkeypatch, op, sysdb, mode)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://wp01") as c:
                return await scenario(c, op, sysdb)
    return asyncio.run(go())


async def snap(op, *colls):
    import bson
    out = {}
    for coll in colls:
        docs = await op[coll].find({}, {"_id": 0}).to_list(None)
        out[coll] = sorted(bson.BSON.encode({k: d[k] for k in sorted(d)}) for d in docs)
    return out


def code_of(r):
    d = r.json().get("detail")
    return d.get("error_code") if isinstance(d, dict) else None


def _new_user(role, tag=""):
    return {"email": f"{role.lower()}{tag}@wp01-new.example", "password": PASSWORD,
            "first_name": "Нов", "last_name": role, "role": role, "phone": "000"}


# ═══════════════════════════════════════════════════════════════ 1. the role exists
def test_01_worker_is_a_role_everywhere():
    from app import constants
    from app.core import config
    from app.permissions.catalog import LEGACY_ROLE_MAP, CANONICAL_ROLES, is_canonical_role
    assert constants.ROLES == config.ROLES
    assert "Worker" in constants.ROLES and len(constants.ROLES) == len(set(constants.ROLES)) == 9
    assert LEGACY_ROLE_MAP["Worker"] == "worker" and is_canonical_role("worker")
    assert CANONICAL_ROLES["worker"]["label_bg"] == "Работник"
    assert set(LEGACY_ROLE_MAP) == set(constants.ROLES)     # every legacy role is mapped
    assert constants.FIELD_ROLES == config.FIELD_ROLES == ("Worker", "Technician", "Driver")


def test_01b_frontend_field_roles_mirror_the_backend():
    from app.constants import FIELD_ROLES
    src = (REPO / "frontend" / "src" / "lib" / "financeAccess.js").read_text(encoding="utf-8")
    m = re.search(r"export const FIELD_ROLES = \[([^\]]*)\]", src)
    assert m, "FIELD_ROLES missing in financeAccess.js"
    assert tuple(re.findall(r'"([^"]+)"', m.group(1))) == FIELD_ROLES


def test_01c_frontend_knows_the_worker_label_and_option():
    import json
    for lang, label in (("bg", "Работник"), ("en", "Worker")):
        part = json.loads((REPO / "frontend" / "src" / "i18n" / "parts" / f"wp-01.{lang}.json")
                          .read_text(encoding="utf-8"))
        assert part["users"]["roles"]["worker"] == label
    emp = (REPO / "frontend" / "src" / "pages" / "EmployeesPage.js").read_text(encoding="utf-8")
    assert '<SelectItem value="Worker">' in emp


# ═══════════════════════════════════════════════════════════════ 2. the test firm
def test_02_test_firm_owner_creates_the_eight_role_users(monkeypatch, backend, mode):
    async def scenario(c, op, sysdb):
        created = {}
        for role in EIGHT_ROLES:
            r = await c.post("/api/users", json=_new_user(role), headers=hdr("owner-t"))
            assert r.status_code == 201, (role, r.text)
            assert r.json()["role"] == role and "password_hash" not in r.json()
            created[role] = r.json()["id"]
        # 8 seeded + 8 new: far above the old free limit of 3 — no limit for the test firm
        assert await op.users.count_documents({"org_id": ORG_T}) == 16
        sub = await op.subscriptions.find_one({"org_id": ORG_T}, {"_id": 0})
        assert sub["test_firm"] is True and sub["limits_override"] == {"users": None}
        if mode != "off":   # the new Worker mirrors to the canonical company role
            a = await sysdb.tenant_role_assignments.find_one(
                {"user_id": created["Worker"], "tenant_id": ORG_T, "status": "active"}, {"_id": 0})
            assert a and a["role_id"] == "worker" and a["scope_type"] == "company"
            d = await sysdb.tenant_role_assignments.find_one(
                {"user_id": created["Driver"], "tenant_id": ORG_T, "status": "active"}, {"_id": 0})
            assert d and d["role_id"] == "driver"
    run(monkeypatch, backend, mode, scenario)


def test_02b_a_firm_without_the_mark_keeps_the_old_limit(monkeypatch, backend, mode):
    async def scenario(c, op, sysdb):
        # ORG_P has no subscription → free limits (3 users); the owner is #1.
        for i in range(2):
            r = await c.post("/api/users", json=_new_user("Worker", f"p{i}"), headers=hdr("owner-p"))
            assert r.status_code == 201, r.text
        before = await snap(op, "users")
        r = await c.post("/api/users", json=_new_user("Worker", "p9"), headers=hdr("owner-p"))
        assert r.status_code == 403, r.text
        assert r.json()["detail"]["code"] == "LIMIT_USERS_EXCEEDED"
        assert await snap(op, "users") == before
    run(monkeypatch, backend, mode, scenario)


def test_03_unknown_role_is_refused(monkeypatch, backend, mode):
    async def scenario(c, op, sysdb):
        before = await snap(op, "users")
        r = await c.post("/api/users", json=_new_user("Foreman"), headers=hdr("owner-t"))
        assert r.status_code == 400 and "Worker" in r.text, r.text
        assert await snap(op, "users") == before
    run(monkeypatch, backend, mode, scenario)


def test_03b_a_worker_cannot_create_users(monkeypatch, backend, mode):
    async def scenario(c, op, sysdb):
        before = await snap(op, "users")
        r = await c.post("/api/users", json=_new_user("Viewer"), headers=hdr("worker-t"))
        assert r.status_code == 403, r.text
        assert await snap(op, "users") == before
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════ 4. Р182 — no money
@pytest.mark.parametrize("who", ["worker-t", "tech-t", "driver-t"])
def test_04_field_roles_never_get_the_pay_summary(monkeypatch, backend, mode, who):
    async def scenario(c, op, sysdb):
        await op.organizations.update_one({"id": ORG_T}, {"$set": {"workers_see_pay": True}})
        await op.payment_slips.insert_one({"id": "slip-" + who, "org_id": ORG_T, "employee_id": who,
                                           "earned_amount": 900, "status": "confirmed",
                                           "created_at": "2026-12-05"})
        r = await c.get("/api/my-pay-summary", headers=hdr(who))
        assert r.status_code == 403 and code_of(r) == "FIELD_ROLE_NO_PAY", r.text
        assert "900" not in r.text
        s = (await c.get("/api/settings/workers-see-pay", headers=hdr(who))).json()
        assert s["enabled"] is False and s["company_enabled"] is True
    run(monkeypatch, backend, mode, scenario)


def test_04b_non_field_role_keeps_the_switch(monkeypatch, backend, mode):
    async def scenario(c, op, sysdb):
        r = await c.get("/api/my-pay-summary", headers=hdr("wh-t"))
        assert r.status_code == 403 and r.json()["detail"] == "Disabled"    # switch off
        await op.organizations.update_one({"id": ORG_T}, {"$set": {"workers_see_pay": True}})
        r = await c.get("/api/my-pay-summary", headers=hdr("wh-t"))
        assert r.status_code == 200 and r.json()["enabled"] is True, r.text
        s = (await c.get("/api/settings/workers-see-pay", headers=hdr("owner-t"))).json()
        assert s["enabled"] is True and s["company_enabled"] is True
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════ 5. "Часове"
async def _seed_hours(op):
    rows = [  # new-style lines
        {"id": "l1", "org_id": ORG_T, "worker_id": "worker-t", "date": "2026-12-03", "hours": 6,
         "project_id": "prj-a", "smr_type": "Шпакловка", "status": "APPROVED", "hourly_rate": 15,
         "labor_cost": 90, "payroll_status": "paid"},
        {"id": "l2", "org_id": ORG_T, "worker_id": "worker-t", "date": "2026-12-03", "hours": 3,
         "project_id": "prj-b", "smr_type": "Боя", "status": "SUBMITTED"},
        {"id": "l3", "org_id": ORG_T, "worker_id": "worker-t", "date": "2026-12-04", "hours": 2,
         "project_id": "prj-a", "status": "REJECTED"},
        {"id": "l4", "org_id": ORG_T, "worker_id": "worker2-t", "date": "2026-12-03", "hours": 8,
         "project_id": "prj-a", "status": "APPROVED"},                       # another worker
        {"id": "l5", "org_id": ORG_X, "worker_id": "worker-t", "date": "2026-12-03", "hours": 7,
         "project_id": "prj-x", "status": "APPROVED"},                       # another firm
        {"id": "l6", "org_id": ORG_T, "worker_id": "worker-t", "date": "2026-11-28", "hours": 5,
         "project_id": "prj-a", "status": "APPROVED"},                       # outside the period
    ]
    await op.employee_daily_reports.insert_many(rows)
    await op.employee_daily_reports.insert_one({   # old format, one entry
        "id": "old-1", "org_id": ORG_T, "employee_id": "worker-t", "report_date": "2026-12-05",
        "approval_status": "APPROVED", "day_status": "WORKING",
        "day_entries": [{"id": "e1", "project_id": "prj-b", "hours_worked": 4, "smr_type": "Зидария"}]})


def _keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _keys(v)


def test_05_hours_are_own_lines_without_money(monkeypatch, backend, mode):
    async def scenario(c, op, sysdb):
        from app.permissions.finance_read import is_money_key
        await _seed_hours(op)
        before = await snap(op, "employee_daily_reports")
        r = await c.get("/api/my-hours-summary", params={"date_from": "2026-12-01",
                                                         "date_to": "2026-12-31"},
                        headers=hdr("worker-t"))
        assert r.status_code == 200, r.text
        body = r.json()
        money = sorted({k for k in _keys(body) if is_money_key(k)})
        assert money == [], money
        for k in ("hourly_rate", "labor_cost", "payroll_status", "rate_snapshot"):
            assert k not in r.text
        assert body["approved_hours"] == 10 and body["pending_hours"] == 3
        assert body["rejected_hours"] == 2 and body["total_hours"] == 13
        assert body["days_worked"] == 2
        days = {d["date"]: d for d in body["days"]}
        assert sorted(days) == ["2026-12-03", "2026-12-04", "2026-12-05"]
        assert days["2026-12-03"]["total_hours"] == 9 and days["2026-12-04"]["total_hours"] == 0
        codes = {(ln["project_code"], ln["hours"], ln["status"]) for ln in days["2026-12-03"]["lines"]}
        assert codes == {("A-01", 6, "approved"), ("B-02", 3, "pending")}
        assert [d["date"] for d in body["days"]] == ["2026-12-05", "2026-12-04", "2026-12-03"]
        assert await snap(op, "employee_daily_reports") == before
    run(monkeypatch, backend, mode, scenario)


def test_05b_another_worker_sees_only_own_and_default_is_this_month(monkeypatch, backend, mode):
    async def scenario(c, op, sysdb):
        await _seed_hours(op)
        r = await c.get("/api/my-hours-summary", params={"date_from": "2026-12-01",
                                                         "date_to": "2026-12-31"},
                        headers=hdr("worker2-t"))
        assert r.status_code == 200 and r.json()["total_hours"] == 8, r.text
        r = await c.get("/api/my-hours-summary", headers=hdr("worker-x"))   # default period
        assert r.status_code == 200, r.text
        assert r.json()["date_from"].endswith("-01") and r.json()["days"] == []
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("params", [{"date_from": "2026-12-01"}, {"date_from": "12/01/2026", "date_to": "2026-12-31"},
                                    {"date_from": "2026-12-31", "date_to": "2026-12-01"},
                                    {"date_from": "2026-01-01", "date_to": "2026-12-31"}])
def test_05c_hours_period_is_validated(monkeypatch, backend, params):
    async def scenario(c, op, sysdb):
        r = await c.get("/api/my-hours-summary", params=params, headers=hdr("worker-t"))
        assert r.status_code == 400, r.text
    run(monkeypatch, backend, "off", scenario)


# ═══════════════════════════════════════════════════════════════ 6. "Права"
@pytest.mark.parametrize("who", ["owner-t", "admin-t"])
def test_06_owner_admin_read_the_permissions(monkeypatch, backend, mode, who):
    async def scenario(c, op, sysdb):
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra-proj", "user_id": "worker-t", "tenant_id": ORG_T, "role_id": "worker",
            "scope_type": "project", "scope_id": "prj-b", "module": None, "status": "revoked",
            "created_by": "owner-t", "approved_by": "admin-t", "revoked_by": "owner-t",
            "valid_from": "2026-11-01", "created_at": "2026-11-01T08:00:00+00:00"})
        before = (await snap(op, "users", "project_team"),
                  await snap(sysdb, "tenant_role_assignments"))
        r = await c.get("/api/users/worker-t/permissions", headers=hdr(who))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["mode"] == mode
        assert body["company_role"] == {"legacy_role": "Worker", "role_id": "worker",
                                        "role_label": "Работник"}
        by_id = {a["id"]: a for a in body["assignments"]}
        assert by_id["ra_worker-t"]["scope_label"] == "Цялата фирма"
        assert by_id["ra_worker-t"]["created_by_name"] == "owner-t Тест"
        proj = by_id["ra-proj"]
        assert (proj["scope_label"], proj["status"], proj["approved_by_name"]) == \
            ("B-02 Обект B-02", "revoked", "admin-t Тест")
        assert [a["id"] for a in body["assignments"]][0] == "ra_worker-t"   # active first
        assert body["project_memberships"] == [{
            "project_id": "prj-a", "project_code": "A-01", "project_name": "Обект A-01",
            "role_in_project": "Technician", "from_date": "2026-12-01", "to_date": None,
            "active": True}]
        assert "password_hash" not in r.text
        assert (await snap(op, "users", "project_team"),
                await snap(sysdb, "tenant_role_assignments")) == before
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("who,target,status", [("worker-t", "worker-t", 403), ("sm-t", "worker-t", 403),
                                               ("tech-t", "worker-t", 403), ("owner-t", "worker-x", 404),
                                               ("owner-t", "nobody", 404)])
def test_06b_permissions_view_is_refused(monkeypatch, backend, mode, who, target, status):
    async def scenario(c, op, sysdb):
        r = await c.get(f"/api/users/{target}/permissions", headers=hdr(who))
        assert r.status_code == status, r.text
        assert "Работник" not in r.text
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════ 7. FLOW-048
@pytest.mark.parametrize("actor,role_in_project,allowed", [
    ("SiteManager", "SiteManager", False), ("SiteManager", "Technician", True),
    ("SiteManager", "Viewer", True), ("Owner", "SiteManager", True), ("Admin", "SiteManager", True),
    ("Technician", "SiteManager", False), ("Accountant", "SiteManager", False),
    ("Worker", "SiteManager", False)])
def test_07_only_owner_admin_appoint_a_site_leader(actor, role_in_project, allowed):
    from fastapi import HTTPException
    from app.deps.auth import can_assign_team_role, require_team_role_assignable, ERROR_LEADER_APPOINT
    u = {"id": "u", "role": actor}
    assert can_assign_team_role(u, role_in_project) is allowed
    if allowed:
        require_team_role_assignable(u, role_in_project)
    else:
        with pytest.raises(HTTPException) as exc:
            require_team_role_assignable(u, role_in_project)
        assert exc.value.status_code == 403 and exc.value.detail["error_code"] == ERROR_LEADER_APPOINT


# ═══════════════════════════════════════════════════════════════ 8. limits
def test_08_effective_limits_and_override():
    from app.deps.modules import effective_limits, SUBSCRIPTION_PLANS
    assert effective_limits(None) == SUBSCRIPTION_PLANS["free"]["limits"]
    assert effective_limits({"plan_id": "pro"})["users"] == 20
    lim = effective_limits({"plan_id": "pro", "limits_override": {
        "users": None, "projects": 7, "monthly_invoices": -1, "storage_mb": True, "bogus": 1}})
    assert lim["users"] is None and lim["projects"] == 7
    assert lim["monthly_invoices"] == 500 and lim["storage_mb"] == 2000 and "bogus" not in lim
    assert effective_limits({"plan_id": "pro", "limits_override": "all"})["users"] == 20


def test_08b_enforce_and_check_limit_respect_unlimited(monkeypatch):
    from mongomock_motor import AsyncMongoMockClient
    from app.deps import modules as deps_modules
    from app.routes import billing

    async def go():
        op = AsyncMongoMockClient()["wp01_lim_" + uuid.uuid4().hex[:8]]
        monkeypatch.setattr(deps_modules, "db", op)
        monkeypatch.setattr(billing, "db", op)
        await op.subscriptions.insert_one({"org_id": "T", "plan_id": "free", "status": "active",
                                           "limits_override": {"users": None}})
        await op.subscriptions.insert_one({"org_id": "F", "plan_id": "free", "status": "active"})
        for org in ("T", "F"):
            await op.users.insert_many([{"id": f"{org}{i}", "org_id": org, "is_active": True}
                                        for i in range(5)])
        await deps_modules.enforce_limit("T", "users")                 # 5 users, no limit
        with pytest.raises(Exception) as exc:
            await deps_modules.enforce_limit("F", "users")
        assert exc.value.detail["code"] == "LIMIT_USERS_EXCEEDED"
        t = await billing.check_limit("T", "users")
        assert t["allowed"] is True and t["limit"] is None and t["unlimited"] is True
        assert (await billing.check_limit("F", "users"))["allowed"] is False
        # no subscription at all → the free limits, unchanged (3 users)
        await op.users.insert_many([{"id": f"N{i}", "org_id": "NOSUB"} for i in range(3)])
        with pytest.raises(Exception) as exc:
            await deps_modules.enforce_limit("NOSUB", "users")
        assert exc.value.detail["limit"] == 3
    asyncio.run(go())


# ═══════════════════════════════════════════════════════════════ 9. mark_test_firm
def test_09_mark_test_firm_is_idempotent_and_refuses_unknown():
    from mongomock_motor import AsyncMongoMockClient
    from scripts.create_company import mark_test_firm
    from app.constants import MODULES

    async def go():
        op = AsyncMongoMockClient()["wp01_mark_" + uuid.uuid4().hex[:8]]
        await op.organizations.insert_one({"id": "O1", "name": "Тест ООД"})
        await op.feature_flags.insert_one({"id": "ff", "org_id": "O1", "module_code": "M4",
                                           "enabled": False})
        first = await mark_test_firm(op, "O1", actor_id="tester")
        assert first["subscription_changed"] is True and first["feature_flags_enabled"] == len(MODULES)
        sub = await op.subscriptions.find_one({"org_id": "O1"}, {"_id": 0})
        assert (sub["plan_id"], sub["status"], sub["test_firm"], sub["limits_override"]) == \
            ("enterprise", "active", True, {"users": None})
        flags = await op.feature_flags.find({"org_id": "O1"}, {"_id": 0}).to_list(None)
        assert len(flags) == len(MODULES) and all(f["enabled"] for f in flags)
        audits = await op.audit_logs.count_documents({"action": "test_firm_marked"})
        snapshot = await snap(op, "subscriptions", "feature_flags", "audit_logs")
        second = await mark_test_firm(op, "O1", actor_id="tester")
        assert second == {"org_id": "O1", "subscription_changed": False, "feature_flags_enabled": 0}
        assert await snap(op, "subscriptions", "feature_flags", "audit_logs") == snapshot
        assert audits == 1
        with pytest.raises(ValueError):
            await mark_test_firm(op, "NOPE")
        assert await op.subscriptions.count_documents({"org_id": "NOPE"}) == 0
    asyncio.run(go())


# ═══════════════════════════════════════════════════════════════ 10. mobile defaults
def test_10_mobile_defaults_for_worker_and_driver():
    from app.core.mobile_constants import DEFAULT_MOBILE_CONFIGS, MOBILE_ACTIONS
    w, d = DEFAULT_MOBILE_CONFIGS["Worker"], DEFAULT_MOBILE_CONFIGS["Driver"]
    assert "attendance" not in w["enabledModules"]                     # Р189: no clock-in
    assert set(w["enabledModules"]) == set(w["configs"]) == {"workReports", "machines", "media", "profile"}
    assert w["configs"]["workReports"]["defaultFilters"] == {"assignedToMe": True}
    assert {"create", "viewHistory"} <= set(d["configs"]["deliveries"]["allowedActions"])
    assert d["configs"]["workReports"]["allowedActions"] == ["view"]
    for cfg in (w, d):
        assert set(cfg["enabledModules"]) == set(cfg["configs"])
        for module, conf in cfg["configs"].items():
            assert set(conf["allowedActions"]) <= set(MOBILE_ACTIONS[module]), module


# ═══════════════════════════════════════════════════════════════ 11. the shadow report
def _report_module():
    spec = importlib.util.spec_from_file_location("rc90_wp01_shadow_report",
                                                  BACKEND / "scripts" / "rc90_wp01_shadow_report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_11_shadow_report_groups_the_log(tmp_path):
    rep = _report_module()
    log = tmp_path / "backend.log"
    log.write_text("\n".join([
        "2026-12-20 WARNING PERMISSION_SHADOW_MISMATCH category=OLD_ALLOW_NEW_DENY action=user.create "
        "route=/api/users legacy_role=Admin reason=NO_ASSIGNMENT scope=company/None",
        "2026-12-20 WARNING PERMISSION_SHADOW_MISMATCH category=OLD_ALLOW_NEW_DENY action=user.create "
        "route=/api/users legacy_role=Admin reason=NO_ASSIGNMENT scope=company/None",
        "x INFO PERMISSION_SHADOW category=OLD_ALLOW_NEW_ALLOW action=budget.read "
        "route=/api/projects/3f2a9c1e-0000-4000-8000-123456789abc/budget",
        "x WARNING PERMISSION_SHADOW category=SHADOW_EVALUATION_FAILED action=budget.read "
        "route=/api/projects/3f2a9c1e-0000-4000-8000-123456789abc/budget (unverified)",
        "unrelated line",
    ]), encoding="utf-8")
    out = tmp_path / "r.md"
    assert rep.main([str(log), "-o", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "| OLD_ALLOW_NEW_DENY | 2 |" in text and "| OLD_ALLOW_NEW_ALLOW | 1 |" in text
    assert "| OLD_ALLOW_NEW_DENY | `user.create` | Admin | `/api/users` | NO_ASSIGNMENT | 2 |" in text
    assert "`/api/projects/{id}/budget`" in text
    assert "Готово за `enforce`: **не**" in text
    clean = rep.render(rep.parse(["PERMISSION_SHADOW category=OLD_ALLOW_NEW_ALLOW action=a route=/api/x"]), "s")
    assert "Готово за `enforce`: **да**" in clean
    assert rep.route_template("/api/users/abc-123/permissions") == "/api/users/{id}/permissions"
    assert rep.route_template("/api/settings/workers-see-pay") == "/api/settings/workers-see-pay"


# ═══════════════════════════════════════════════════════════════ 12. no money for field roles
def test_12_canonical_field_roles_hold_no_money_action():
    from app.permissions.catalog import PERMISSION_MATRIX, MONEY_WRITE_ACTIONS
    from app.permissions.finance_read import FINANCE_READ_ACTIONS, MONEY_VALUES_READ
    money = set(MONEY_WRITE_ACTIONS) | set(FINANCE_READ_ACTIONS) | {MONEY_VALUES_READ}
    for rid in ("worker", "driver", "LEGACY_TECHNICIAN"):
        assert not (PERMISSION_MATRIX[rid] & money), rid
    assert "admin.access" not in PERMISSION_MATRIX["worker"]
    assert "user.create" not in PERMISSION_MATRIX["worker"]


def test_12b_new_reads_are_ruled_not_money():
    from app.permissions.finance_read import NOT_MONEY, by_route
    assert ("GET", "/api/my-hours-summary") in NOT_MONEY
    assert ("GET", "/api/users/{user_id}/permissions") in NOT_MONEY
    reg = by_route()
    assert ("GET", "/api/my-hours-summary") not in reg


if __name__ == "__main__":   # pragma: no cover
    sys.exit(pytest.main([__file__, "-v", "--noconftest"]))
