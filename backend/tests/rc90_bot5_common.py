"""
BOT-5 (RC90, "Данни и права") — shared world for the code-level scenarios.

One invented firm with 8 users (one per role: Admin, SiteManager, Technician, Worker,
Accountant, Warehousekeeper, Driver, Viewer) + an Owner, a second firm (isolation),
the WHOLE ``server.app`` on ``mongomock_motor`` (no real mongod, ~1 GB RAM machine).
Every name, e-mail and number below is invented. Authentication is the real JWT the routes
verify (``create_token``); no password is typed anywhere — the hash stored in mongomock is of an
invented test string.

This file only builds the world; the scenarios are in ``test_rc90_bot5_*.py``.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:1")      # never connected
os.environ.setdefault("DB_NAME", "bot5_never_connected")

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FRONTEND_SRC = REPO / "frontend" / "src"

ORG = "ORG-BOT5-TEST"
ORG_OTHER = "ORG-BOT5-OTHER"
PASSWORD = "Bot5-test-only-Pass1!"          # invented, lives only in mongomock

ROLES8 = ["Admin", "SiteManager", "Technician", "Worker", "Accountant", "Warehousekeeper",
          "Driver", "Viewer"]
FIELD = ("Worker", "Technician", "Driver")
UID = {"Owner": "u-owner", "Admin": "u-admin", "SiteManager": "u-sm", "Technician": "u-tech",
       "Worker": "u-worker", "Accountant": "u-acct", "Warehousekeeper": "u-wh",
       "Driver": "u-driver", "Viewer": "u-viewer"}
ROLE_OF = {v: k for k, v in UID.items()}
UID_OTHER_OWNER = "u-other-owner"

# invented money figures planted in the data; the scenarios search the answers for them
SECRET_RATE = 31.77
SECRET_SALARY = 4321.55
SECRET_PRICE = 987.65
MONEY_MARKS = ("31.77", "4321.55", "987.65", "4321", "31,77")


def deep_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from deep_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from deep_keys(v)


def deep_values(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from deep_values(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from deep_values(v)
    else:
        yield obj


_COUNTS = {"total", "total_projects", "total_sessions", "total_sites", "total_count"}


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def money_leaks(body) -> list:
    """What shows an amount to the reader: a money key (the product's own ``is_money_key``) with a
    non-zero number in it, or one of the planted secret amounts anywhere. Counters such as
    ``total`` / ``total_projects`` are not money. Empty list = nothing leaks."""
    from app.permissions.finance_read import is_money_key
    secrets = {SECRET_RATE, SECRET_SALARY, SECRET_PRICE, round(SECRET_RATE * 8, 2)}
    out = set()
    for k, v in _walk(body):
        num = isinstance(v, (int, float)) and not isinstance(v, bool)
        if num and round(float(v), 2) in secrets:
            out.add("value:%s(%s)" % (v, k))
        elif num and v != 0 and isinstance(k, str) and k not in _COUNTS and is_money_key(k):
            out.add("key:" + k)
    return sorted(out)


def hdr(role_or_uid: str) -> Dict[str, str]:
    from app.deps.auth import create_token
    uid = UID.get(role_or_uid, role_or_uid)
    org = ORG_OTHER if uid == UID_OTHER_OWNER else ORG
    role = "Owner" if uid == UID_OTHER_OWNER else ROLE_OF[uid]
    return {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org, "role": role})}


class World:
    def __init__(self, client, op, sysdb, mode):
        self.c, self.op, self.sysdb, self.mode = client, op, sysdb, mode

    def run(self, coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    def get(self, role, path, **kw):
        return self.c.get(path, headers=hdr(role), **kw)

    def post(self, role, path, json=None, **kw):
        return self.c.post(path, headers=hdr(role), json=json, **kw)

    def put(self, role, path, json=None, **kw):
        return self.c.put(path, headers=hdr(role), json=json, **kw)

    def patch(self, role, path, json=None, **kw):
        return self.c.patch(path, headers=hdr(role), json=json, **kw)


def _patch_db(monkeypatch, op, sysdb):
    import app.db as appdb
    from app.tenancy import guard, registry, resolver
    orig = appdb.db
    for name, mod in list(sys.modules.items()):
        if not (name == "server" or name.startswith("app.")):
            continue
        for attr in ("db",):
            if getattr(mod, attr, None) is orig:
                monkeypatch.setattr(mod, attr, op)
    monkeypatch.setattr(appdb, "db", op)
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


async def _seed(op, sysdb):
    from app.deps.auth import hash_password
    from app.permissions.catalog import LEGACY_ROLE_MAP
    pw = hash_password(PASSWORD)
    for org in (ORG, ORG_OTHER):
        await op.organizations.insert_one({"id": org, "name": "Фирма " + org, "workers_see_pay": False,
                                                "asset_intake_roles": {"technician": True, "site_manager": True}})
        await sysdb.tenant_registry.insert_one({"id": org, "legacy_org_id": org, "status": "active",
                                                "database_name": op.name})
    await op.subscriptions.insert_one({"id": "sub-o", "org_id": ORG_OTHER, "plan_id": "enterprise",
                                       "status": "active"})
    people = dict(UID)
    people_rows = []
    for role, uid in people.items():
        people_rows.append((uid, ORG, role))
    people_rows.append((UID_OTHER_OWNER, ORG_OTHER, "Owner"))
    for uid, org, role in people_rows:
        await op.users.insert_one({
            "id": uid, "org_id": org, "role": role, "is_active": True,
            "email": f"{uid}@bot5.example", "password_hash": pw,
            "first_name": uid, "last_name": "Тест", "phone": "000",
            "created_at": "2026-12-01T08:00:00+00:00"})
        await op.employee_profiles.insert_one({
            "id": "ep_" + uid, "org_id": org, "user_id": uid, "pay_type": "Monthly", "active": True,
            "hourly_rate": SECRET_RATE, "daily_rate": SECRET_RATE * 8, "monthly_salary": SECRET_SALARY,
            "standard_hours_per_day": 8, "working_days_per_month": 22,
            "created_at": "2026-12-01T08:00:00+00:00", "updated_at": "2026-12-01T08:00:00+00:00"})
        await op.payment_slips.insert_one({
            "id": "slip_" + uid, "org_id": org, "employee_id": uid, "earned_amount": SECRET_SALARY,
            "net_amount": SECRET_SALARY, "status": "confirmed", "created_at": "2026-12-05"})
        await op.advances.insert_one({
            "id": "adv_" + uid, "org_id": org, "user_id": uid, "amount": SECRET_PRICE,
            "remaining_amount": SECRET_PRICE, "status": "Open", "issued_date": "2026-12-02"})
        await sysdb.tenant_memberships.insert_one({"id": "tm_" + uid, "user_id": uid, "tenant_id": org,
                                                   "status": "active"})
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra_" + uid, "user_id": uid, "tenant_id": org, "role_id": LEGACY_ROLE_MAP[role],
            "scope_type": "company", "scope_id": None, "module": None, "permissions": [],
            "status": "active", "sync_source": "users.role", "created_by": UID["Owner"],
            "created_at": "2026-12-01T08:00:00+00:00"})
    # test firm: no user limit (WP-01) — through the package's own script function
    from scripts.create_company import mark_test_firm
    await mark_test_firm(op, ORG, actor_id=UID["Owner"])
    # today's clock sessions and approved report lines of the three field roles, with money
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for uid in ("u-worker", "u-tech", "u-driver"):
        await op.work_sessions.insert_one({
            "id": "ws_" + uid, "org_id": ORG, "worker_id": uid, "site_id": "prj-a", "site_name": "Обект A-01",
            "started_at": today + "T07:00:00", "ended_at": today + "T15:00:00", "duration_hours": 8,
            "labor_cost": SECRET_PRICE, "hourly_rate": SECRET_RATE})
        await op.employee_daily_reports.insert_one({
            "id": "edr_" + uid, "org_id": ORG, "worker_id": uid, "date": "2026-12-03", "hours": 6,
            "project_id": "prj-a", "smr_type": "Шпакловка", "status": "APPROVED",
            "hourly_rate": SECRET_RATE, "labor_cost": SECRET_PRICE, "payroll_status": "paid"})
    # one edited calibration event (mongomock answers an empty $group differently from MongoDB)
    await op.ai_calibration_events.insert_one({
        "id": "ace-1", "org_id": ORG, "was_manually_edited": True, "edit_delta_percent": 5.0,
        "normalized_activity_type": "Шпакловка", "created_at": "2026-12-01T08:00:00+00:00"})
    # two projects; the technician and the worker sit in the team of the first only
    for pid, code in (("prj-a", "A-01"), ("prj-b", "B-02")):
        await op.projects.insert_one({
            "id": pid, "org_id": ORG, "code": code, "name": "Обект " + code, "status": "Active",
            "budget_planned": SECRET_PRICE, "contract_value": SECRET_PRICE,
            "owner_data": {"name": "Иван Измислен", "phone": "0000 000 000"},
            "created_at": "2026-12-01T08:00:00+00:00"})
    for i, (uid, rip) in enumerate((("u-tech", "Technician"), ("u-worker", "Worker"),
                                    ("u-sm", "SiteManager"), ("u-driver", "Driver"))):
        await op.project_team.insert_one({
            "id": f"pt-{i}", "org_id": ORG, "tenant_id": ORG, "project_id": "prj-a", "user_id": uid,
            "role_in_project": rip, "active": True, "from_date": "2026-12-01", "to_date": None})


def build_world(monkeypatch, mode: str = "off", field_flag: bool = False) -> World:
    from mongomock_motor import AsyncMongoMockClient
    from fastapi.testclient import TestClient

    tag = uuid.uuid4().hex[:8]
    mclient = AsyncMongoMockClient()
    op, sysdb = mclient["bot5_op_" + tag], mclient["bot5_sys_" + tag]
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", mode)
    monkeypatch.setenv("AUTH_EVENT_HMAC_KEY", "bot5-test-only-hmac-key")
    monkeypatch.setenv("JWT_SECRET", os.environ.get("JWT_SECRET", "bot5-test-only-jwt"))
    if field_flag:
        monkeypatch.setenv("RC90_FIELD_WAREHOUSE_RIGHTS", "1")
    else:
        monkeypatch.delenv("RC90_FIELD_WAREHOUSE_RIGHTS", raising=False)
    from app.master_data.deps import ENV_MODE
    monkeypatch.setenv(ENV_MODE, "off")
    import server  # noqa: F401  (imports every router)
    _patch_db(monkeypatch, op, sysdb)
    asyncio.new_event_loop().run_until_complete(_seed(op, sysdb))
    return World(TestClient(server.app, raise_server_exceptions=False), op, sysdb, mode)
