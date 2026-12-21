"""
BOT-3 «Пари» (RC90) — обща хранилка за сценариите test_rc90_bot3_*.py.

Само mongomock (никакъв истински mongod). Ползва PAY-01 хранилката (HTTP през ASGI,
режими на правата off / shadow / enforce) и добавя:
  * измислени потребители за всяка роля (Owner, Admin, Accountant, SiteManager, Technician,
    Worker, Viewer + втори Technician и втори Owner);
  * трима работници с одобрени отчети за една седмица (за ведомостта);
  * обекти БЕЗ техник (prj-x, prj-y), защото проверката на техника на ред е една транзакция
    на MongoDB (mongomock няма транзакции) — виж BOT-3.md «Не е проверено»;
  * сметки: каса, банка, фирмена карта;
  * всички рутери на парите в едно приложение: pay-runs, hr (аванси), payment-approvals,
    finance, receipts, accountable, invoice_lines, overhead / fixed-expenses.

Всичко е измислено. Нищо не се записва извън паметта.
"""
import asyncio
import sys
import uuid

import tests.test_pay_01_payment_reversal as h
import pytest
from tests.test_pay_01_payment_reversal import (  # noqa: F401
    BANK_A, CASH_A, ORG_A, ORG_B, mode,
)
from tests.test_r0_05_pay_run_selected_only import _token

PRJ1, PRJA, PRJX, PRJY = "prj-1", "prj-a", "prj-x", "prj-y"   # prj-1 има техник tech-a
CAR = "car-1"
CARD_A = "acc-card-a"
P_START, P_END = "2026-10-05", "2026-10-11"
DAYS = ["2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08", "2026-10-09"]
WORKERS = {"w1": 100, "w2": 100, "w3": 100}                 # дневна ставка -> 5 дни = 500 €
BIG = {"wb": 400}                                           # 5 дни = 2 000 € (за плащания над лимита)

USERS = {**h.USERS,
         "worker-a": (ORG_A, "Worker"), "tech2-a": (ORG_A, "Technician"),
         "owner2-a": (ORG_A, "Owner"),
         **{w: (ORG_A, "Worker") for w in {**WORKERS, **BIG}}}
ROLE_IDS = {"Worker": "worker"}


@pytest.fixture(params=["mongomock"])
def backend(request):
    """BOT-3: само mongomock (без истински mongod — компютърът е с малко памет)."""
    return request.param


def hdr(uid, key=None):
    """Заглавки за потребителя. key=None → нов Idempotency-Key, key=False → без ключ."""
    org, role = USERS[uid]
    out = _token(uid, org, role)
    if key is None:
        key = "k-" + uuid.uuid4().hex
    if key:
        out["Idempotency-Key"] = key
    return out


async def seed_more(op, sysdb):
    from app.permissions.catalog import LEGACY_ROLE_MAP
    for uid, (org, role) in USERS.items():
        if uid in h.USERS:
            continue
        await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": True,
                                   "email": uid + "@bot3.example", "first_name": uid,
                                   "last_name": "Тест"})
        await sysdb.tenant_memberships.insert_one({"id": "tm_" + uid, "user_id": uid,
                                                   "tenant_id": org, "status": "active"})
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra_" + uid, "user_id": uid, "tenant_id": org,
            "role_id": LEGACY_ROLE_MAP.get(role) or ROLE_IDS[role], "scope_type": "company",
            "scope_id": None, "module": None, "permissions": [], "status": "active",
            "sync_source": "users.role"})
    for pid in (PRJX, PRJY):
        await op.projects.insert_one({"id": pid, "org_id": ORG_A, "code": pid, "name": pid,
                                      "status": "Active"})
    await op.project_team.insert_one({"id": "pt-bot3", "org_id": ORG_A, "project_id": PRJ1,
                                      "user_id": "tech-a", "role_in_project": "Technician",
                                      "active": True, "from_date": None, "to_date": None})
    await op.asset_units.insert_one({"id": CAR, "org_id": ORG_A, "name": "Кола 1"})
    await op.financial_accounts.insert_one({
        "id": CARD_A, "org_id": ORG_A, "name": "Фирмена карта", "type": "Bank", "currency": "EUR",
        "opening_balance": 3000.0, "active": True, "is_default": False})
    for mid in ("media-1", "media-2", "media-3"):
        await op.media_files.insert_one({"id": mid, "org_id": ORG_A, "url": "/api/media/file/" + mid,
                                         "context_type": "ocr_invoice", "owner_user_id": "owner-a",
                                         # a shared photo: every scenario may use it
                                         "also_uploaded_by": await op.users.distinct("id")})
    # трима работници с одобрени отчети (ведомост)
    for w, rate in {**WORKERS, **BIG}.items():
        await op.employee_profiles.insert_one({"id": "prof-" + w, "org_id": ORG_A, "user_id": w, "pay_type": "Daily",
                                               "daily_rate": rate})
        for d in DAYS:
            await op.employee_daily_reports.insert_one({
                "id": "rep-%s-%s" % (w, d[-2:]), "org_id": ORG_A, "worker_id": w, "date": d,
                "hours": 8, "project_id": PRJ1, "status": "APPROVED", "payroll_status": "none",
                "created_at": d + "T17:00:00"})


def run(monkeypatch, backend, mode, scenario, extra_routers=()):
    import httpx

    async def go():
        async with h._Dbs(backend) as (op, sysdb):
            await h._bootstrap_indexes(op)
            await h._seed(op, sysdb)
            await seed_more(op, sysdb)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import (receipts, invoice_lines, pay_runs, hr, payment_approvals,
                                    overhead)
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            for r in (receipts, invoice_lines, pay_runs, hr, payment_approvals, overhead):
                app.include_router(r.router, prefix="/api")
            for r in extra_routers:
                app.include_router(r.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://bot3") as c:
                return await scenario(c, op)
    return asyncio.run(go())


# ───────────────────────────────────────────────────────────── ведомост
def row(eid, paid=None):
    r = {"employee_id": eid}
    if paid is not None:
        r["paid_now_amount"] = paid
    return r


def run_body(rows, status="confirmed"):
    return {"run_type": "weekly", "period_start": P_START, "period_end": P_END,
            "rows": rows, "status": status}


async def create_run(c, rows, who="admin-a", status="confirmed"):
    return await c.post("/api/pay-runs", json=run_body(rows, status), headers=hdr(who))


async def mark_paid(c, run_id, who="admin-a", **extra):
    payload = {"payment_reference": "", "payment_note": ""}
    payload.update(extra)
    return await c.post("/api/pay-runs/%s/mark-paid" % run_id, json=payload, headers=hdr(who))


async def set_limit(op, limit=1000.0):
    from app.services.payment_core import _limit_doc_id
    await op.settings.delete_many({"_id": _limit_doc_id(ORG_A)})
    await op.settings.insert_one({"_id": _limit_doc_id(ORG_A), "org_id": ORG_A, "limit": limit})


# ───────────────────────────────────────────────────────────── бонове
def line(desc="Винтове", qty=10, price=12.0, vat=20, allocations=None, **kw):
    out = {"description": desc, "unit": "бр", "qty": qty, "unit_price": price, "vat_percent": vat}
    if allocations is not None:
        out["allocations"] = allocations
    out.update(kw)
    return out


def proj(ref, qty):
    return {"type": "project", "ref_id": ref, "qty": qty}


async def draft(c, who, expect=201, **body):
    payload = {"document_type": "cash_receipt", "paid_with": "own", "currency": "EUR",
               "media_id": "media-1", "receipt_date": "2026-12-18",
               "lines": [line(allocations=[proj(PRJX, 6), proj(PRJY, 4)])]}
    payload.update(body)
    r = await c.post("/api/receipts", json=payload, headers=hdr(who))
    assert r.status_code == expect, r.text
    return r.json()


async def submit(c, who, rid, expect=200):
    r = await c.post("/api/receipts/%s/submit" % rid, headers=hdr(who))
    assert r.status_code == expect, r.text
    return r.json()


async def approve(c, rid, who="acct-a", body=None):
    return await c.post("/api/receipts/%s/approve" % rid, json=body or {}, headers=hdr(who))


async def get(c, who, url, expect=200):
    r = await c.get(url, headers=hdr(who))
    assert r.status_code == expect, (url, r.status_code, r.text)
    return r.json()


async def account_of(op, holder):
    return await op.financial_accounts.find_one({"kind": "accountable", "holder_user_id": holder},
                                                {"_id": 0})


async def project_cost(op, project):
    """Официалният разход на обекта без ДДС от всички доставни фактури — правилото на четците."""
    from app.services.invoice_allocation import received_result
    from app.tenancy.data_access import TenantData
    tenant = TenantData.for_resolved_org(op, ORG_A)
    invs = await op.invoices.find({"org_id": ORG_A, "direction": "Received"}, {"_id": 0}).to_list(None)
    res = await received_result(tenant, ORG_A, invs, dest_type="project", ref_id=project)
    return round(sum(res.values()), 2)
