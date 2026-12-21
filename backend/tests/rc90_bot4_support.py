"""
BOT-4 „Обекти и продажби“ (RC90) — обща хранилка за tests/test_rc90_bot4_*.py.

Ползва PAY-01 хранилката (HTTP през ASGI, истински JWT, режими на правата off / shadow /
enforce) и добавя измислени потребители за всяка роля, обект с клиент, приета оферта и
пакет на подизпълнител.

Две бази:
  * ``mock`` — mongomock, за сценариите без транзакции;
  * ``real`` — актове, статуси и аванси пишат в MongoDB транзакция, а mongomock няма
    транзакции. Те вървят само на еднократен ЛОКАЛЕН replica set от
    ``W0_03_REAL_MONGO_URL`` (иначе се пропускат).

Всичко е измислено (имена, телефони „+000…“, адрес „гр. Тестово“).
"""
import asyncio
import sys
import uuid

import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401
    ORG_A, ORG_B, _Dbs, _app, _bootstrap_indexes, _seed,
)
from tests.test_r0_05_pay_run_selected_only import _real_refusal, _token

real = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")

PRJ = "prj-1"
PRJ_B = "prj-b"
OFFER = "bot4-offer-1"
L1, L2 = "bot4-ol-1", "bot4-ol-2"       # 100 m2 × 10 € = 1000 €; 50 m2 × 5 € = 250 €
PHONE = "+000 00 000 044"               # измислен
PHONE_SITE = "+000 00 000 055"
CLIENT_NAME = "Клиент Измислен"
SITE_NAME = "Домакин Измислен"

#: всяка роля -> потребител
ROLES = {
    "Owner": "owner-a", "Admin": "admin-a", "Accountant": "acct-a", "SiteManager": "site-a",
    "Technician": "tech-a", "Worker": "worker-a", "Driver": "driver-a",
    "Warehousekeeper": "store-a", "Viewer": "viewer-a",
}
#: Р184: тези никога не виждат името и телефона
NO_CONTACT = ("Worker", "Driver", "Viewer", "Warehousekeeper")
EXTRA_USERS = {"worker-a": (ORG_A, "Worker"), "driver-a": (ORG_A, "Driver"),
               "store-a": (ORG_A, "Warehousekeeper"), "owner-b": (ORG_B, "Owner")}
_BASE_USERS = {"owner-a": (ORG_A, "Owner"), "admin-a": (ORG_A, "Admin"),
               "acct-a": (ORG_A, "Accountant"), "viewer-a": (ORG_A, "Viewer"),
               "site-a": (ORG_A, "SiteManager"), "tech-a": (ORG_A, "Technician"),
               "admin-b": (ORG_B, "Admin")}
USERS = {**_BASE_USERS, **EXTRA_USERS}


def hdr(uid, key=None):
    """Заглавки. key=None → нов Idempotency-Key; key=False → без ключ."""
    org, role = USERS[uid]
    out = _token(uid, org, role)
    if key is None:
        key = "bot4-" + uuid.uuid4().hex
    if key:
        out["Idempotency-Key"] = key
    return out


async def seed_bot4(op, sysdb):
    from app.permissions.catalog import LEGACY_ROLE_MAP
    from app.tenancy import project_team
    from app.tenancy.data_access import TenantData
    for uid, (org, role) in EXTRA_USERS.items():
        await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": True,
                                   "email": uid + "@bot4.example", "first_name": uid,
                                   "last_name": "Тест"})
        await sysdb.tenant_memberships.insert_one({"id": "tm_" + uid, "user_id": uid,
                                                   "tenant_id": org, "status": "active"})
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra_" + uid, "user_id": uid, "tenant_id": org,
            "role_id": LEGACY_ROLE_MAP[role], "scope_type": "company", "scope_id": None,
            "module": None, "permissions": [], "status": "active", "sync_source": "users.role"})
    now = "2026-12-01T08:00:00+00:00"
    await op.persons.insert_one({"id": "bot4-person", "org_id": ORG_A, "first_name": "Клиент",
                                 "last_name": "Измислен", "phone": PHONE, "created_at": now})
    await op.projects.update_one({"id": PRJ}, {"$set": {
        "type": "Billable", "owner_type": "person", "owner_id": "bot4-person",
        "address_text": "гр. Тестово, ул. Проба 4",
        "site_location": {"lat": 42.5, "lng": 23.3}, "site_access_notes": "Портал откъм двора",
        "site_contact_name": SITE_NAME, "site_contact_phone": PHONE_SITE,
        "contacts": {"owner": {"name": CLIENT_NAME, "phone": PHONE},
                     "responsible": {"name": SITE_NAME, "phone": PHONE_SITE}},
        "invoice_details": {"company_name": CLIENT_NAME, "mol": CLIENT_NAME},
        "created_at": now, "updated_at": now}})
    await op.offers.insert_one({
        "id": OFFER, "org_id": ORG_A, "project_id": PRJ, "offer_no": "OFF-0904",
        "title": "BOT-4", "status": "Accepted", "offer_type": "main", "version": 1,
        "parent_offer_id": None, "currency": "EUR", "vat_percent": 20, "accepted_at": now,
        "lines": [
            {"id": L1, "activity_code": "L1", "activity_name": "Шпакловка", "unit": "m2",
             "qty": 100.0, "material_unit_cost": 4.0, "labor_unit_cost": 6.0,
             "line_total": 1000.0, "sort_order": 0},
            {"id": L2, "activity_code": "L2", "activity_name": "Боядисване", "unit": "m2",
             "qty": 50.0, "material_unit_cost": 2.0, "labor_unit_cost": 3.0,
             "line_total": 250.0, "sort_order": 1}],
        "subtotal": 1250.0, "vat_amount": 250.0, "total": 1500.0, "created_at": now})
    tenant = TenantData.for_resolved_org(op, ORG_A)
    for n, (uid, role_in) in enumerate((("site-a", "SiteManager"), ("tech-a", "Technician"),
                                        ("viewer-a", "Viewer"), ("worker-a", "Technician"),
                                        ("driver-a", "Viewer"), ("store-a", "Viewer"))):
        await project_team.add_member(tenant, member_id="bot4-m%d" % n, project_id=PRJ,
                                      user_id=uid, role_in_project=role_in, active=True)
    await op.media_files.insert_one({"id": "bot4-media", "org_id": ORG_A, "owner_user_id": "worker-a",
                                     "url": "/api/media/file/bot4-media",
                                     "context_type": "ocr_invoice"})
    await op.subcontractors.insert_one({"id": "bot4-sub", "org_id": ORG_A, "name": "Бригада Проба"})
    for pkg, line, no in (("bot4-pkg", "bot4-pl", "SP-0904"), ("bot4-pkg2", "bot4-pl2", "SP-0905")):
        await op.subcontractor_packages.insert_one({
            "id": pkg, "org_id": ORG_A, "project_id": PRJ, "subcontractor_id": "bot4-sub",
            "package_no": no, "title": "Шпакловка", "currency": "EUR", "status": "confirmed",
            "contract_total": 500.0, "certified_total": 0, "paid_total": 0, "payable_total": 0,
            "remaining_contract_total": 500.0, "created_at": now})
        await op.subcontractor_package_lines.insert_one({
            "id": line, "org_id": ORG_A, "package_id": pkg, "project_id": PRJ,
            "offer_line_id": L1, "activity_name": "Шпакловка", "unit": "m2", "source_qty": 100,
            "assigned_qty": 100.0, "subcontract_unit_price": 5.0, "subcontract_total": 500.0,
            "certified_qty": 0, "certified_total": 0, "remaining_qty": 100.0,
            "remaining_value": 500.0, "created_at": now})


ROUTERS = ("projects", "revenue_expense", "subcontractors", "extra_works", "offers", "clients",
           "counterparties", "technician", "project_schedule", "attendance", "receipts")
#: imported inside route functions, so only while a scenario runs — same trap as the routes
LAZY_SERVICES = ("attendance_void", "media.registry", "pnl_aggregator", "site_receipt_match")


def run(monkeypatch, scenario, backend="mock", mode="off"):
    import importlib

    import httpx

    # Before any patch: a module imported while app.db.db is patched keeps the test database
    # for good (monkeypatch cannot undo a name it never set) and breaks the next test file.
    mods = [importlib.import_module("app.routes." + n) for n in ROUTERS]
    for n in LAZY_SERVICES:
        importlib.import_module("app.services." + n)

    async def go():
        async with _Dbs("real" if backend == "real" else "mongomock") as (op, sysdb):
            await _bootstrap_indexes(op)
            await _seed(op, sysdb)
            await seed_bot4(op, sysdb)
            app = _app(monkeypatch, op, sysdb, mode)
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            for mod in mods:
                app.include_router(mod.router, prefix="/api")
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://bot4") as c:
                return await scenario(c, op)
    return asyncio.run(go())


# ───────────────────────────────────────────────────────── помощници
def code_of(r):
    try:
        d = r.json().get("detail")
    except Exception:  # noqa: BLE001
        return r.text
    return d.get("error_code") if isinstance(d, dict) else d


def ok(r, status=200):
    assert r.status_code == status, (r.status_code, r.text[:600])
    return r.json()


def refused(r, *statuses):
    """4xx (по подразбиране кой да е), никога успех и никога 500."""
    allowed = statuses or tuple(range(400, 500))
    assert r.status_code in allowed, (r.status_code, r.text[:400])


async def events(op, action):
    return await op.audit_events.count_documents({"action": action})


PAUSE = {"reason": "Чака разрешение", "requested_by": "Клиентът", "responsible_party": "client",
         "scope": "whole", "pause_date": "2026-12-20", "resume_condition": "Ново разрешение"}
CHECKS = {c: True for c in ("conditions", "prices", "materials", "resources", "risk",
                            "schedule", "contract_effect")}


async def set_status(c, who, status, key=None, project=PRJ):
    return await c.put("/api/projects/%s" % project, headers=hdr(who, key),
                       json={"status": status, "status_reason": "проба"})


async def act_from_offer(c, percent=40, who="acct-a", key=None, **extra):
    return await c.post("/api/client-acts/from-offer/%s" % OFFER, headers=hdr(who, key),
                        json={"percent": percent, **extra})


async def confirm(c, act, who="acct-a", key=None):
    return await c.post("/api/client-acts/%s/confirm" % act["id"], headers=hdr(who, key), json={
        "expected_total": act["total"],
        "expected_line_values": {ln["id"]: ln["line_total"] for ln in act["lines"]}})


async def accepted_act(c, percent=40, **extra):
    act = ok(await act_from_offer(c, percent, **extra), 201)
    return ok(await confirm(c, act))


async def invoice_of(c, act, who="acct-a", key=None, **body):
    return await c.post("/api/client-acts/%s/invoice" % act["id"], headers=hdr(who, key), json=body)


async def remaining(c):
    rem = ok(await c.get("/api/client-acts/remaining/%s" % PRJ, headers=hdr("acct-a")))
    return {r["offer_line_id"]: r["remaining_qty"] for r in rem["lines"]}


async def close_check(c, who="acct-a"):
    return ok(await c.get("/api/projects/%s/financial-close-check" % PRJ, headers=hdr(who)))


def sub_body(qty=40, pkg="bot4-pkg", line="bot4-pl", **extra):
    return {"package_id": pkg, "lines": [{"package_line_id": line, "current_certified_qty": qty}],
            **extra}
