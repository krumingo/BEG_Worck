"""
RC90 WP-07 — бонове от снимка → разход по обекти → подотчетни пари (Р59, Р123, Р194,
Р196, Р197, Р198; В5, В8, В11). Master plan MASTER_PLAN_90 WP-07 „Приемане“:

  * a worker snaps a receipt for 2 projects „Платих със свои“ → the office approves →
    2 project costs + the company owes the worker → „Изплати“ from the cash desk → 0;
  * Крум gives 300 € accountable money → the person presses „Получих“ → 2 receipts →
    the report shows 300 − the sum.

Plus the rules around it: the site check per line (✓ / ⚠ / ✗, ✓ сам, ✓ офис) locks the
approval; four eyes and Р198 (Крум's own receipt is cost at once); В8 (sums only of one's
own receipts); Р59 + Р202 (cash receipt without a counterparty at any amount, with the
file); a card receipt never waits for Р118 (the approver is the second person), „Изплати“
above the limit does;
Р197(3) (tool / machine → company property, never project cost); the unreadable photo;
idempotency; tenant isolation; no ``pending_expenses`` anywhere; finance.py int() fix.

PAY-01 harness (HTTP), PERMISSION_SERVICE_MODE off / shadow / enforce, on mongomock and,
with W0_03_REAL_MONGO_URL (a disposable LOCAL MongoDB), on a real replica set.

    PYTHONPATH=. pytest tests/test_wp07_01_receipts_flow.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import sys
import uuid

import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    BANK_A, CASH_A, ORG_A, ORG_B, backend, mode,
)
import tests.test_pay_01_payment_reversal as h
from tests.test_r0_05_pay_run_selected_only import _token

PRJ1, PRJA = "prj-1", "prj-a"          # prj-1 has technician tech-a; prj-a has none
CAR = "car-1"
USERS = {**h.USERS, "worker-a": (ORG_A, "Worker"), "tech2-a": (ORG_A, "Technician")}
ROLE_IDS = {"Worker": "worker"}


@pytest.fixture(params=[pytest.param("real", marks=pytest.mark.skipif(
    bool(h._real_refusal()), reason=h._real_refusal() or "ok"))])
def real_backend(request):
    """The technician's check (FIX-WH-02 ``check_line``) is one MongoDB transaction —
    a real replica set only (mongomock has no transactions)."""
    return request.param


def hdr(uid, key=None):
    org, role = USERS[uid]
    out = _token(uid, org, role)
    if key is None:
        key = "k-" + uuid.uuid4().hex
    if key:
        out["Idempotency-Key"] = key
    return out


async def _seed_more(op, sysdb):
    from app.permissions.catalog import LEGACY_ROLE_MAP
    for uid in ("worker-a", "tech2-a"):
        org, role = USERS[uid]
        await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": True,
                                   "email": uid + "@wp07.example", "first_name": uid,
                                   "last_name": "T"})
        await sysdb.tenant_memberships.insert_one({"id": "tm_" + uid, "user_id": uid,
                                                   "tenant_id": org, "status": "active"})
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra_" + uid, "user_id": uid, "tenant_id": org,
            "role_id": LEGACY_ROLE_MAP.get(role) or ROLE_IDS[role], "scope_type": "company",
            "scope_id": None, "module": None, "permissions": [], "status": "active",
            "sync_source": "users.role"})
    await op.project_team.insert_one({"id": "pt-wp07", "org_id": ORG_A, "project_id": PRJ1,
                                      "user_id": "tech-a", "role_in_project": "Technician",
                                      "active": True, "from_date": None, "to_date": None})
    await op.asset_units.insert_one({"id": CAR, "org_id": ORG_A, "name": "Кола 1"})
    for mid, org in (("media-1", ORG_A), ("media-2", ORG_A), ("media-3", ORG_A),
                     ("media-b", ORG_B)):
        await op.media_files.insert_one({"id": mid, "org_id": org, "url": "/api/media/file/" + mid,
                                         "context_type": "ocr_invoice", "owner_user_id": "owner-a",
                                         # a shared photo: every scenario may use it
                                         "also_uploaded_by": await op.users.distinct("id")})


def run(monkeypatch, backend, mode, scenario):
    import httpx

    async def go():
        async with h._Dbs(backend) as (op, sysdb):
            await h._bootstrap_indexes(op)
            await h._seed(op, sysdb)
            await _seed_more(op, sysdb)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import receipts, invoice_lines
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            app.include_router(receipts.router, prefix="/api")
            app.include_router(invoice_lines.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://wp07") as c:
                return await scenario(c, op)
    return asyncio.run(go())


# ═══════════════════════════════════════════════════════════════════ helpers
def line(desc="Винтове", qty=10, price=12.0, vat=20, allocations=None, **kw):
    out = {"description": desc, "unit": "бр", "qty": qty, "unit_price": price, "vat_percent": vat}
    if allocations is not None:
        out["allocations"] = allocations
    out.update(kw)
    return out


def proj(ref, qty):
    return {"type": "project", "ref_id": ref, "qty": qty}


async def draft(c, who, **body):
    payload = {"document_type": "cash_receipt", "paid_with": "own", "currency": "EUR",
               "media_id": "media-1", "receipt_date": "2026-12-18",
               "lines": [line(allocations=[proj(PRJ1, 6), proj(PRJA, 4)])]}
    payload.update(body)
    r = await c.post("/api/receipts", json=payload, headers=hdr(who))
    assert r.status_code == 201, r.text
    return r.json()


async def submit(c, who, rid, expect=200):
    r = await c.post(f"/api/receipts/{rid}/submit", headers=hdr(who))
    assert r.status_code == expect, r.text
    return r.json()


async def get(c, who, url, expect=200):
    r = await c.get(url, headers=hdr(who))
    assert r.status_code == expect, (url, r.text)
    return r.json()


async def tech_check(c, rid, line_id, decision="confirmed", who="tech-a", **kw):
    return await c.post(f"/api/receipts/{rid}/lines/{line_id}/check", headers=hdr(who),
                        json={"project_id": PRJ1, "decision": decision, **kw})


async def approve(c, rid, who="acct-a", body=None, key=None):
    return await c.post(f"/api/receipts/{rid}/approve", json=body or {}, headers=hdr(who, key))


async def project_cost(op, project):
    """The official project cost (ex VAT) of all supplier invoices — the readers' rule."""
    from app.services.invoice_allocation import received_result
    from app.tenancy.data_access import TenantData
    tenant = TenantData.for_resolved_org(op, ORG_A)
    invs = await op.invoices.find({"org_id": ORG_A, "direction": "Received"}, {"_id": 0}).to_list(None)
    res = await received_result(tenant, ORG_A, invs, dest_type="project", ref_id=project)
    return round(sum(res.values()), 2)


async def account_of(op, holder):
    return await op.financial_accounts.find_one({"kind": "accountable", "holder_user_id": holder},
                                                {"_id": 0})


# ═══════════════════════════════════════════════════════════════════ acceptance 1
def test_01_worker_own_money_two_projects_then_paid_back(monkeypatch, real_backend, mode):
    """Работник снима бон за 2 обекта „Платих със свои“ → офисът одобрява → 2 разхода по
    обектите + задължение към работника → „Изплати“ от каса → задължението е 0."""
    async def scenario(c, op):
        d = await draft(c, "worker-a")
        assert d["status"] == "draft" and d["flow"] == "receipt" and d["buyer_user_id"] == "worker-a"
        assert d["totals"] == {"subtotal": 120.0, "vat_amount": 24.0, "total": 144.0}
        s = await submit(c, "worker-a", d["id"])
        assert s["status"] == "submitted" and s["linked_supplier_invoice_id"]
        inv = await op.invoices.find_one({"id": s["linked_supplier_invoice_id"]}, {"_id": 0})
        assert inv["status"] == "Draft" and inv["total"] == 144.0 and inv["paid_with"] == "own"
        assert await project_cost(op, PRJ1) == 0          # a Draft is no cost (Р99)
        lid = d["lines"][0]["id"]
        # ⏳ the technician of prj-1 has not checked yet → locked (Р196(4))
        r = await approve(c, d["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "RECEIPT_NOT_APPROVABLE"
        r = await tech_check(c, d["id"], lid)
        assert r.status_code == 200, r.text
        box = await get(c, "acct-a", "/api/receipts/inbox")
        [row] = box["items"]
        assert row["can_approve"] is True and box["approvable"] == 1
        checkers = {(x["dest_ref_id"], x["checker"], x["status"]) for x in row["checks"]}
        assert checkers == {(PRJ1, "technician", "confirmed"), (PRJA, "office", "open")}
        r = await approve(c, d["id"])
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "approved"
        inv = await op.invoices.find_one({"id": inv["id"]}, {"_id": 0})
        assert inv["status"] == "Paid"
        # cost by project, once, ex VAT (Р123): 6/10 and 4/10 of 120
        assert await project_cost(op, PRJ1) == 72.0
        assert await project_cost(op, PRJA) == 48.0
        acc = await account_of(op, "worker-a")
        rep = await get(c, "worker-a", "/api/accountable/my")
        assert rep["report"]["company_owes"] == 144.0 and rep["report"]["paid_own"] == 144.0
        assert rep["report"]["balance"] == -144.0
        # „Изплати“ from the cash desk (Р123)
        r = await c.post(f"/api/accountable/accounts/{acc['id']}/reimburse", headers=hdr("acct-a"),
                         json={"from_account_id": CASH_A})
        assert r.status_code == 201, r.text
        rep = await get(c, "acct-a", f"/api/accountable/accounts/{acc['id']}/report")
        assert rep["company_owes"] == 0 and rep["balance"] == 0 and rep["reimbursed"] == 144.0
        # the worker confirms „Получих“
        [pending] = rep["pending_handovers"]
        r = await c.post(f"/api/accountable/handovers/{pending['transfer_id']}/received",
                         headers=hdr("worker-a"))
        assert r.status_code == 200 and r.json()["handover"]["status"] == "received"
        rep = await get(c, "acct-a", f"/api/accountable/accounts/{acc['id']}/report")
        assert rep["can_settle"] is True
        # nothing goes to the dead end
        assert await op.pending_expenses.count_documents({}) == 0
        cash = await op.finance_payments.find({"account_id": CASH_A}, {"_id": 0}).to_list(None)
        assert [round(p["amount"], 2) for p in cash] == [144.0]
    run(monkeypatch, real_backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ acceptance 2
def test_02_accountable_300_received_two_receipts_report(monkeypatch, backend, mode):
    """Крум дава 300 € → „Получих“ → 2 бона → отчетът показва 300 − сумата."""
    async def scenario(c, op):
        r = await c.post("/api/accountable/issue", headers=hdr("acct-a"), json={
            "holder_user_id": "tech-a", "amount": 300, "from_account_id": CASH_A})
        assert r.status_code == 201, r.text
        tid = r.json()["transfer_id"]
        mine = await get(c, "tech-a", "/api/accountable/my")
        assert mine["report"]["issued"] == 300 and mine["report"]["returns_to_company"] == 300
        assert mine["report"]["pending_handovers"][0]["status"] == "pending"
        assert mine["report"]["can_settle"] is False
        r = await c.post(f"/api/accountable/handovers/{tid}/received", headers=hdr("worker-a"))
        assert r.status_code == 403                      # only the holder
        r = await c.post(f"/api/accountable/handovers/{tid}/received", headers=hdr("tech-a"))
        assert r.status_code == 200
        ids = []
        for price in (25.0, 15.0):                       # 60 € + 36 € with VAT
            d = await draft(c, "tech-a", paid_with="accountable",
                            lines=[line(qty=2, price=price, allocations=[proj(PRJ1, 2)])])
            s = await submit(c, "tech-a", d["id"])
            # В5: bought by the technician of the project = ✓ by itself
            assert {x["status"] for x in s["checks"]} == {"self_confirmed"}
            ids.append(d["id"])
        # the technician cannot approve, the office approves both at once
        r = await c.post("/api/receipts/approve-batch", headers=hdr("tech-a"), json={"receipt_ids": ids})
        assert r.status_code == 403
        r = await c.post("/api/receipts/approve-batch", headers=hdr("acct-a"), json={"receipt_ids": ids})
        assert r.status_code == 200 and r.json()["approved"] == 2, r.text
        rep = await get(c, "tech-a", "/api/accountable/my")
        assert rep["report"]["spent_accountable"] == 96.0
        assert rep["report"]["returns_to_company"] == 204.0 and rep["report"]["company_owes"] == 0
        assert rep["report"]["by_project"] == {PRJ1: 96.0}
        assert await project_cost(op, PRJ1) == 80.0              # ex VAT in the project result
        acc = await account_of(op, "tech-a")
        r = await c.post(f"/api/accountable/accounts/{acc['id']}/settle", headers=hdr("acct-a"), json={})
        assert r.status_code == 200, r.text
        assert sorted(r.json()["settlement"]["receipt_ids"]) == sorted(ids)
        # „Върна ми“ — the 220 € come back to the cash desk
        r = await c.post(f"/api/accountable/accounts/{acc['id']}/return", headers=hdr("acct-a"),
                         json={"to_account_id": CASH_A})
        assert r.status_code == 201 and r.json()["amount"] == 204.0
        rep = await get(c, "acct-a", f"/api/accountable/accounts/{acc['id']}/report")
        assert rep["balance"] == 0 and rep["returned"] == 204.0
        assert await op.advances.count_documents({}) == 0          # never `advances` (Р121)
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ site check rules
def test_03_flagged_lines_lock_until_office_accepts_with_a_note(monkeypatch, real_backend, mode):
    async def scenario(c, op):
        d = await draft(c, "worker-a", lines=[line(allocations=[proj(PRJ1, 10)])])
        await submit(c, "worker-a", d["id"])
        lid = d["lines"][0]["id"]
        r = await tech_check(c, d["id"], lid, "not_for_this_project")
        assert r.status_code == 400                       # ✗ needs a note (FIX-WH-02 rule)
        r = await tech_check(c, d["id"], lid, "partial", qty_present=10)
        assert r.status_code == 422                       # the whole qty is not „part“
        r = await tech_check(c, d["id"], lid, "partial", qty_present=6, who="tech2-a")
        assert r.status_code == 403                       # not the project's technician
        r = await tech_check(c, d["id"], lid, "partial", qty_present=6)
        assert r.status_code == 200, r.text
        r = await approve(c, d["id"])
        assert r.status_code == 409
        [b] = r.json()["detail"]["blockers"]
        assert b["status"] == "partial" and b["reason"] == "flagged"
        oc = f"/api/receipts/{d['id']}/lines/{lid}/office-check"
        r = await c.post(oc, headers=hdr("acct-a"), json={"dest_type": "project", "dest_ref_id": PRJ1})
        assert r.status_code == 422                       # overriding ⚠ needs a note
        r = await c.post(oc, headers=hdr("worker-a"), json={"dest_type": "project",
                                                            "dest_ref_id": PRJ1, "note": "x"})
        assert r.status_code == 403
        r = await c.post(oc, headers=hdr("acct-a"), json={"dest_type": "project", "dest_ref_id": PRJ1,
                                                          "note": "останалото дойде по-късно"})
        assert r.status_code == 200 and r.json()["check"]["decision"] == "office_confirmed"
        assert r.json()["check"]["seq"] == 2              # a correction, the ⚠ stays in history
        assert (await approve(c, d["id"])).status_code == 201
        assert await op.invoice_line_site_checks.count_documents({"invoice_line_id": lid}) == 2
    run(monkeypatch, real_backend, mode, scenario)


def test_04_four_eyes_and_owner_receipt_is_cost_at_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "acct-a", lines=[line(allocations=[proj(PRJA, 10)])])
        await submit(c, "acct-a", d["id"])
        r = await approve(c, d["id"], who="acct-a")
        assert r.status_code == 403 and r.json()["detail"]["error_code"] == "FOUR_EYES"
        assert (await approve(c, d["id"], who="admin-a")).status_code == 201
        # Р198: Крум's receipt — approved in the same step, no technician wait
        o = await draft(c, "owner-a", lines=[line(allocations=[proj(PRJ1, 10)])])
        s = await submit(c, "owner-a", o["id"])
        assert s["status"] == "approved" and s["approval_rule"] == "R198_owner_receipt_cost_at_once"
        assert await project_cost(op, PRJ1) == 120.0
    run(monkeypatch, backend, mode, scenario)


def test_05_v8_sums_only_on_own_receipts(monkeypatch, backend, mode):
    async def scenario(c, op):
        w = await draft(c, "worker-a", lines=[line(allocations=[proj(PRJ1, 10)])])
        await submit(c, "worker-a", w["id"])
        t = await draft(c, "tech-a", paid_with="accountable", lines=[line(allocations=[proj(PRJ1, 10)])])
        await submit(c, "tech-a", t["id"])
        other = await get(c, "tech-a", f"/api/receipts/{w['id']}")
        assert "unit_price" not in other["lines"][0] and "totals" not in other
        assert other["lines"][0]["qty"] == 10
        own = await get(c, "tech-a", f"/api/receipts/{t['id']}")
        assert own["lines"][0]["unit_price"] == 12.0 and own["totals"]["total"] == 144.0
        checks = await get(c, "tech-a", "/api/receipts/site-checks")
        by_id = {i["id"]: i for i in checks["items"]}
        assert "unit_price" not in by_id[w["id"]]["lines"][0]
        assert by_id[t["id"]]["lines"][0]["unit_price"] == 12.0 and checks["open"] == 1
        # the worker: his own sum, without the VAT split (Р198)
        mine = await get(c, "worker-a", f"/api/receipts/{w['id']}")
        assert mine["totals"] == {"total": 144.0} and "vat_percent" not in mine["lines"][0]
        # a stranger of another project and the other tenant see nothing
        await get(c, "tech2-a", f"/api/receipts/{w['id']}", expect=404)
        await get(c, "admin-b", f"/api/receipts/{w['id']}", expect=404)
        await get(c, "tech-a", "/api/receipts/inbox", expect=403)
    run(monkeypatch, backend, mode, scenario)


def test_06_r59_cash_receipt_rules_and_worker_payment_ways(monkeypatch, backend, mode):
    async def scenario(c, op):
        # Р202 „Без граница“: a shop cash receipt without a counterparty at any amount
        big = await draft(c, "worker-a", lines=[line(qty=1, price=600, allocations=[proj(PRJA, 1)])])
        r = await c.post(f"/api/receipts/{big['id']}/submit", headers=hdr("worker-a"))
        assert r.status_code == 200, r.text
        # ... unless the firm set its own cap (a setting, off by default)
        await op.organizations.update_one({"id": ORG_A}, {"$set": {"small_receipt_limit_eur": 500}})
        capped = await draft(c, "worker-a", lines=[line(qty=1, price=600, allocations=[proj(PRJA, 1)])])
        r = await c.post(f"/api/receipts/{capped['id']}/submit", headers=hdr("worker-a"))
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "RECEIPT_OVER_SMALL_LIMIT"
        await op.organizations.update_one({"id": ORG_A}, {"$unset": {"small_receipt_limit_eur": ""}})
        nofile = await draft(c, "worker-a", media_id=None)
        r = await c.post(f"/api/receipts/{nofile['id']}/submit", headers=hdr("worker-a"))
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "RECEIPT_FILE_REQUIRED"
        r = await c.post("/api/receipts", headers=hdr("worker-a"), json={"paid_with": "card"})
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "PAID_WITH_WORKER"
        noprice = await draft(c, "worker-a", lines=[line(price=None, allocations=[proj(PRJA, 10)])])
        r = await c.post(f"/api/receipts/{noprice['id']}/submit", headers=hdr("worker-a"))
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "LINE_PRICE_REQUIRED"
        half = await draft(c, "worker-a", lines=[line(allocations=[proj(PRJA, 4)])])
        r = await c.post(f"/api/receipts/{half['id']}/submit", headers=hdr("worker-a"))
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "LINE_NOT_ALLOCATED"
        inv = await draft(c, "worker-a", document_type="invoice", supplier_name=None)
        r = await c.post(f"/api/receipts/{inv['id']}/submit", headers=hdr("worker-a"))
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "SUPPLIER_REQUIRED"
        # an invoice with a supplier may be above the small limit
        ok = await draft(c, "worker-a", document_type="invoice", supplier_name="Магазин ООД",
                         receipt_no="0000123", lines=[line(qty=1, price=600, allocations=[proj(PRJA, 1)])])
        assert (await submit(c, "worker-a", ok["id"]))["status"] == "submitted"
        assert await op.invoices.count_documents({"invoice_no": "0000123"}) == 1
    run(monkeypatch, backend, mode, scenario)


def test_07_tool_is_company_property_not_project_cost(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "worker-a", lines=[line(desc="Перфоратор", qty=1, price=100,
                                                   allocations=[proj(PRJA, 1)])])
        r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("worker-a"),
                        json={"lines": [dict(d["lines"][0], line_kind="tool")]})
        assert r.status_code == 403                          # Р197(2): the office decides the kind
        await submit(c, "worker-a", d["id"])
        r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("acct-a"),
                        json={"lines": [dict(d["lines"][0], line_kind="tool")]})
        assert r.status_code == 200, r.text
        office_put = r.json()
        [ln] = office_put["lines"]
        assert ln["allocations"] == [{"type": "company_asset", "ref_id": "company", "qty": 1.0,
                                      "note": None}]
        assert ln["holder_user_id"] == "worker-a"            # Р194(4): on the buyer by default
        # locked for the person (Р197(3)): returned to him, he still cannot move the tool
        # to a project or write it on someone else
        r = await c.post(f"/api/receipts/{d['id']}/return", headers=hdr("acct-a"),
                         json={"reason": "поправи цената"})
        assert r.status_code == 200, r.text
        r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("worker-a"),
                        json={"lines": [dict(ln, allocations=[proj(PRJA, 1)],
                                             holder_user_id="tech-a")]})
        assert r.status_code == 200, r.text
        [locked] = r.json()["lines"]
        assert locked["line_kind"] == "tool" and locked["holder_user_id"] == "worker-a"
        assert locked["allocations"][0]["type"] == "company_asset"
        await submit(c, "worker-a", d["id"])
        # the office may name another holder — only a person of this firm
        r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("acct-a"),
                        json={"lines": [dict(ln, holder_user_id="nobody")]})
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "HOLDER_NOT_FOUND"
        assert {x["checker"] for x in office_put["checks"]} == {"office"}
        assert (await approve(c, d["id"])).status_code == 201   # „Одобри всичко“ checks it
        assert await project_cost(op, PRJA) == 0
        [il] = await op.invoice_lines.find({"source_intake_id": d["id"]}, {"_id": 0}).to_list(None)
        assert il["line_kind"] == "tool" and il["allocations"][0]["type"] == "company_asset"
        assert il["holder_user_id"] == "worker-a"
        # fuel for the car goes to the car, checked by the office
        f = await draft(c, "worker-a", doc_kind="fuel", vehicle_id=CAR,
                        lines=[{"description": "Дизел", "unit": "л", "qty": 40, "unit_price": 1.25,
                                "vat_percent": 20}])
        assert f["lines"][0]["allocations"][0] == {"type": "vehicle", "ref_id": CAR, "qty": 40.0,
                                                   "note": None}
        await submit(c, "worker-a", f["id"])
        assert (await approve(c, f["id"])).status_code == 201
        assert await project_cost(op, PRJA) == 0 and await project_cost(op, PRJ1) == 0
    run(monkeypatch, backend, mode, scenario)


def test_08_unreadable_photo_office_enters_then_approves(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "worker-a", unreadable=True, lines=[], media_id="media-2")
        s = await submit(c, "worker-a", d["id"])
        assert s["status"] == "submitted" and s["linked_supplier_invoice_id"] is None
        r = await approve(c, d["id"])
        assert r.status_code == 409
        r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("acct-a"), json={
            "lines": [line(qty=1, price=20, allocations=[proj(PRJA, 1)])]})
        assert r.status_code == 200, r.text
        assert r.json()["linked_supplier_invoice_id"] and r.json()["office_entered"] is True
        assert (await approve(c, d["id"])).status_code == 201
        assert await project_cost(op, PRJA) == 20.0
    run(monkeypatch, backend, mode, scenario)


def test_09_return_reject_idempotency_and_keys(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "worker-a", lines=[line(allocations=[proj(PRJA, 10)])])
        r = await c.post(f"/api/receipts/{d['id']}/submit", headers=hdr("worker-a", key=False))
        assert r.status_code == 428
        await submit(c, "worker-a", d["id"])
        r = await c.post(f"/api/receipts/{d['id']}/return", headers=hdr("acct-a"), json={})
        assert r.status_code == 400
        r = await c.post(f"/api/receipts/{d['id']}/return", headers=hdr("acct-a"),
                         json={"reason": "сумата е грешна"})
        assert r.status_code == 200 and r.json()["status"] == "returned"
        mine = await get(c, "worker-a", f"/api/receipts/{d['id']}")
        assert mine["return_reason"] == "сумата е грешна"
        r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("worker-a"), json={
            "lines": [dict(d["lines"][0], qty=5, allocations=[proj(PRJA, 5)])]})
        assert r.status_code == 200
        s = await submit(c, "worker-a", d["id"])
        inv = await op.invoices.find_one({"id": s["linked_supplier_invoice_id"]}, {"_id": 0})
        assert inv["total"] == 72.0 and await op.invoices.count_documents({"source_intake_id": d["id"]}) == 1
        key = "same-" + uuid.uuid4().hex
        r1 = await approve(c, d["id"], key=key)
        r2 = await approve(c, d["id"], key=key)
        assert r1.status_code == r2.status_code == 201 and r1.json() == r2.json()
        assert await op.finance_payments.count_documents({"receipt_id": d["id"]}) == 1
        # a decided receipt cannot be edited or decided again
        r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("worker-a"), json={"note": "x"})
        assert r.status_code == 409
        x = await draft(c, "worker-a", lines=[line(allocations=[proj(PRJA, 10)])])
        sx = await submit(c, "worker-a", x["id"])
        r = await c.post(f"/api/receipts/{x['id']}/reject", headers=hdr("acct-a"),
                         json={"reason": "двоен бон"})
        assert r.status_code == 200 and r.json()["status"] == "rejected"
        inv = await op.invoices.find_one({"id": sx["linked_supplier_invoice_id"]}, {"_id": 0})
        assert inv["status"] == "Cancelled"                   # kept, never deleted
    run(monkeypatch, backend, mode, scenario)


def test_10_card_receipt_never_waits_for_r118_the_approver_is_the_second_person(monkeypatch, backend, mode):
    """Решение на оркестратора 20.12 (Р118, В5): a 💳 company-card receipt is NOT sent to the
    Р118 second-person request at any amount (the money has left already); the second person
    is the office approver, never the buyer. The 1 000 € limit stays for „Изплати“."""
    async def scenario(c, op):
        await op.settings.insert_one({"_id": "payment_approval_limit_" + ORG_A, "org_id": ORG_A,
                                      "limit": 1000.0})
        d = await draft(c, "tech-a", paid_with="card", document_type="invoice",
                        supplier_name="Склад ЕООД", receipt_no="F-77",
                        lines=[line(qty=1, price=1000, allocations=[proj(PRJA, 1)])])
        await submit(c, "tech-a", d["id"])
        r = await approve(c, d["id"])
        assert r.status_code == 422                        # the card's account is required
        r = await approve(c, d["id"], body={"account_id": BANK_A})
        assert r.status_code == 201, r.text                # 1 200 € > limit — still no 202
        assert r.json()["status"] == "approved"
        [p] = await op.finance_payments.find({"receipt_id": d["id"]}, {"_id": 0}).to_list(None)
        assert p["account_id"] == BANK_A and p["amount"] == 1200.0 and p["paid_with"] == "card"
        assert await op.payment_approvals.count_documents({}) == 0
        # the office person who bought with the card does not approve his own receipt (В5)
        own = await draft(c, "acct-a", paid_with="card", document_type="invoice",
                          supplier_name="Склад ЕООД", receipt_no="F-78",
                          lines=[line(qty=1, price=50, allocations=[proj(PRJA, 1)])])
        await submit(c, "acct-a", own["id"])
        r = await approve(c, own["id"], body={"account_id": BANK_A})
        assert r.status_code == 403 and r.json()["detail"]["error_code"] == "FOUR_EYES"
        assert await op.finance_payments.count_documents({"receipt_id": own["id"]}) == 0
        # ... while „Изплати“ (money out of the cash desk to the person) above the limit
        # still waits for the second person (Р118 / В11)
        mine = await draft(c, "tech-a", paid_with="own", document_type="invoice",
                           supplier_name="Склад ЕООД", receipt_no="F-79",
                           lines=[line(qty=1, price=1000, allocations=[proj(PRJA, 1)])])
        await submit(c, "tech-a", mine["id"])
        assert (await approve(c, mine["id"])).status_code == 201
        acc = await account_of(op, "tech-a")
        r = await c.post(f"/api/accountable/accounts/{acc['id']}/reimburse", headers=hdr("acct-a"),
                         json={"from_account_id": BANK_A})
        assert r.status_code == 202 and r.json()["approval_required"] is True, r.text
        assert await op.payment_approvals.count_documents({}) == 1
    run(monkeypatch, backend, mode, scenario)


def test_11_finance_transfer_into_accountable_waits_for_received(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await c.post("/api/accountable/accounts", headers=hdr("acct-a"),
                         json={"holder_user_id": "worker-a"})
        assert r.status_code == 201
        acc_id = r.json()["id"]
        r = await c.post("/api/finance/transfers", headers=hdr("acct-a"), json={
            "from_account_id": CASH_A, "to_account_id": acc_id, "amount": 50})
        assert r.status_code == 201, r.text
        mine = await get(c, "worker-a", "/api/accountable/my")
        assert mine["report"]["issued"] == 50 and len(mine["report"]["pending_handovers"]) == 1
        # an ordinary own-account transfer records no handover
        r = await c.post("/api/finance/transfers", headers=hdr("acct-a"), json={
            "from_account_id": BANK_A, "to_account_id": CASH_A, "amount": 10})
        assert r.status_code == 201
        cash = await op.financial_accounts.find_one({"id": CASH_A}, {"_id": 0})
        assert not cash.get("handovers")
        # a second accountable account for the same person → 409
        r = await c.post("/api/finance/accounts", headers=hdr("acct-a"), json={
            "name": "x", "type": "Cash", "kind": "accountable", "holder_user_id": "worker-a"})
        assert r.status_code == 409
        lst = await get(c, "acct-a", "/api/accountable/accounts")
        assert lst["items"][0]["holder_user_id"] == "worker-a"
        await get(c, "worker-a", "/api/accountable/accounts", expect=403)
    run(monkeypatch, backend, mode, scenario)


def test_12_invoice_settings_numbers_are_checked(monkeypatch, backend, mode):
    async def scenario(c, op):
        for bad in ("abc", -1, 0, 1.5, True, None):
            r = await c.put("/api/finance/invoice-settings", headers=hdr("admin-a"),
                            json={"issued_next_number": bad})
            assert r.status_code == 422, (bad, r.text)
        r = await c.put("/api/finance/invoice-settings", headers=hdr("admin-a"),
                        json={"received_next_number": "12"})
        assert r.status_code == 200
    run(monkeypatch, backend, mode, scenario)


def test_13_ocr_intake_taken_into_the_flow_with_read_lines(monkeypatch, backend, mode):
    """One photo → an OCR intake → the receipt draft; lines read from the photo (WP-09's
    ``detected_data.items``) come in as draft lines with their confidence, for a human to
    confirm (Р194(2)); someone else's intake is not reachable."""
    async def scenario(c, op):
        await op.ocr_invoice_intake.insert_one({
            "id": "int-1", "org_id": ORG_A, "media_id": "media-3", "status": "processed",
            "created_by": "worker-a", "created_at": "2026-12-18T08:00:00+00:00",
            "detected_data": {"supplier_name": "Бау ООД", "invoice_number": "77",
                              "currency": "EUR", "items": [
                                  {"description": "Лепило", "qty": 2, "unit_price": 9.5,
                                   "vat_percent": 20, "confidence": 0.82}]}})
        r = await c.post("/api/receipts/from-intake/int-1", headers=hdr("tech-a"), json={})
        assert r.status_code == 404
        r = await c.post("/api/receipts/from-intake/int-1", headers=hdr("worker-a"),
                         json={"paid_with": "accountable", "project_id": PRJA})
        assert r.status_code == 201, r.text
        d = r.json()
        assert d["flow"] == "receipt" and d["supplier_name"] == "Бау ООД" and d["receipt_no"] == "77"
        [ln] = d["lines"]
        assert ln["confidence"] == 0.82 and ln["allocations"] == [proj(PRJA, 2.0) | {"note": None}]
        assert d["document_type"] == "invoice" and d["media_id"] == "media-3"
        assert await op.ocr_invoice_intake.count_documents({"id": "int-1"}) == 1
        r = await c.post("/api/receipts/from-intake/int-1", headers=hdr("worker-a"), json={})
        assert r.status_code == 201 and r.json()["id"] == "int-1"      # already in the flow
    run(monkeypatch, backend, mode, scenario)


def test_14_static_no_dead_end_no_advances():
    """The new flow never writes ``pending_expenses`` (the FLOW-006 dead end) nor
    ``advances`` (Р121 — accountable money is not a salary advance)."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app"
    for rel in ("routes/receipts.py", "services/receipts.py", "services/accountable.py"):
        src = (root / rel).read_text(encoding="utf-8")
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        assert ".pending_expenses" not in code and '"pending_expenses"' not in code, rel
        assert ".advances" not in code and '"advances"' not in code, rel


def test_15_crash_between_official_and_paid_is_resumed_by_the_same_key(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.services import payment_core
        d = await draft(c, "worker-a", lines=[line(allocations=[proj(PRJA, 10)])])
        await submit(c, "worker-a", d["id"])
        real = payment_core.record_payment
        calls = {"n": 0}

        async def boom(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("crash after the invoice became official")
            return await real(*a, **k)
        monkeypatch.setattr(payment_core, "record_payment", boom)
        key = "crash-" + uuid.uuid4().hex
        with pytest.raises(RuntimeError):
            await approve(c, d["id"], key=key)
        inv = await op.invoices.find_one({"source_intake_id": d["id"]}, {"_id": 0})
        assert inv["status"] == "Sent"
        r = await approve(c, d["id"], key="other-" + uuid.uuid4().hex)
        assert r.status_code == 409                      # another key does not take it over
        r = await approve(c, d["id"], key=key)
        assert r.status_code == 201, r.text
        assert await op.finance_payments.count_documents({"receipt_id": d["id"]}) == 1
        inv = await op.invoices.find_one({"source_intake_id": d["id"]}, {"_id": 0})
        assert inv["status"] == "Paid"
    run(monkeypatch, backend, mode, scenario)
