"""
RC90 WP-13 — the object dashboard (Р102, Р103, Р105, Р106; FLOW-008), „обекти на минус“,
„Статистика“ (Р182), the attention cards (FLOW-015), BOT3-02 and BOT3-05.

Acceptance (master plan WP-13): an object with 1 act, 1 payment, 2 approved reports and 1
receipt — the dashboard equals the calculation written by hand in ``test_01`` and EVERY figure
links to the records under it (Σ records = the figure).

PAY-01 harness (HTTP), PERMISSION_SERVICE_MODE off / shadow / enforce, on mongomock and, with
W0_03_REAL_MONGO_URL (a disposable LOCAL MongoDB), on a real replica set. Fictional people.

    PYTHONPATH=. pytest tests/test_wp13_01_object_dashboard.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import sys
from datetime import date, timedelta

import pytest

import tests.test_pay_01_payment_reversal as h
from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    BANK_A, CASH_A, ORG_A, ORG_B, backend, mode,
)
from tests.test_wp07_01_receipts_flow import _seed_more, hdr, line, proj

PRJ = "prj-a"                       # no technician → the office checks the receipt (Р196(3))
ACT = "Мазилка"
W1, W2 = "worker-a", "tech2-a"
FINANCE = ("owner-a", "admin-a", "acct-a")
NOT_FINANCE = ("viewer-a", "site-a", "tech-a", "worker-a")
READS = (f"/api/projects/{PRJ}/object-dashboard",
         f"/api/projects/{PRJ}/object-dashboard/records?figure=available",
         "/api/org/objects-cash", "/api/org/objects-cash/records?kind=opening",
         "/api/reports/manager-stats", "/api/reports/manager-stats/projects")


def run(monkeypatch, backend, mode, scenario):
    import httpx

    async def go():
        async with h._Dbs(backend) as (op, sysdb):
            await h._bootstrap_indexes(op)
            await h._seed(op, sysdb)
            await _seed_more(op, sysdb)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import dashboard, overhead, project_pnl, receipts
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            for m in (dashboard, overhead, project_pnl, receipts):
                app.include_router(m.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://wp13") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def ok(c, url, who="owner-a", code=200):
    r = await c.get(url, headers=hdr(who))
    assert r.status_code == code, (url, r.status_code, r.text)
    return r.json()


async def records(c, figure, project=PRJ, who="owner-a", **params):
    q = "&".join(["figure=" + figure] + ["%s=%s" % kv for kv in params.items()])
    return await ok(c, f"/api/projects/{project}/object-dashboard/records?{q}", who)


# ═══════════════════════════════════════════════════════════════════ seed
async def offer(op, oid, subtotal, status="Accepted", project=PRJ, no=None, version=1, parent=None,
                org=ORG_A, **kw):
    await op.offers.insert_one({
        "id": oid, "org_id": org, "project_id": project, "offer_no": no or oid, "version": version,
        "parent_offer_id": parent, "status": status, "offer_type": "main", "title": "Оферта",
        "vat_percent": 20, "subtotal": subtotal, "vat_amount": subtotal * .2, "total": subtotal * 1.2,
        "lines": [], "accepted_at": "2026-12-01T08:00:00+00:00", **kw})


async def report(op, rid, worker, hours, day, status="APPROVED", paid=False, project=PRJ, org=ORG_A,
                 activity=ACT, run_id="run-1"):
    await op.employee_daily_reports.insert_one({
        "id": rid, "org_id": org, "worker_id": worker, "worker_name": worker, "date": day,
        "project_id": project, "smr_type": activity, "hours": hours, "status": status,
        "payroll_status": "paid" if paid else "none",
        "payroll_source": "pay_run:" + run_id if paid else None, "created_at": day + "T17:00:00"})


async def rate(op, worker, hourly=10.0, org=ORG_A):
    await op.employee_profiles.insert_one({"id": "ep-" + worker, "org_id": org, "user_id": worker,
                                           "pay_type": "Hourly", "hourly_rate": hourly, "active": True})


async def client_invoice(op, iid, subtotal, project=PRJ, org=ORG_A, **kw):
    await op.invoices.insert_one({
        "id": iid, "org_id": org, "invoice_no": iid, "direction": "Issued", "kind": "Invoice",
        "status": "Sent", "issue_date": "2026-12-05", "due_date": "2099-12-31", "currency": "EUR",
        "lines": [], "subtotal": subtotal, "vat_percent": 20, "vat_amount": subtotal * .2,
        "total": subtotal * 1.2, "paid_amount": 0, "remaining_amount": subtotal * 1.2,
        "counterparty_name": "Клиент Тест", "project_id": project, **kw})


async def act(op, aid, subtotal, project=PRJ, status="Accepted", day="2026-12-10", **kw):
    await op.client_acts.insert_one({
        "id": aid, "org_id": ORG_A, "project_id": project, "act_number": aid, "status": status,
        "act_date": day, "subtotal": subtotal, "vat_amount": subtotal * .2, "total": subtotal * 1.2, **kw})


async def supplier_invoice(op, iid, net, project=PRJ, status="Sent", checked=True, qty=10.0, **kw):
    await op.invoices.insert_one({
        "id": iid, "org_id": ORG_A, "invoice_no": iid, "direction": "Received", "kind": "Invoice",
        "status": status, "issue_date": "2026-12-06", "due_date": "2099-12-31", "currency": "EUR",
        "lines": [], "subtotal": net, "vat_percent": 20, "vat_amount": net * .2, "total": net * 1.2,
        "paid_amount": 0, "remaining_amount": net * 1.2, "counterparty_name": "Доставчик Тест"})
    await op.invoice_lines.insert_one({
        "id": iid + "-l1", "org_id": ORG_A, "invoice_id": iid, "description": "Гипс", "unit": "бр",
        "qty": qty, "unit_price": net / qty, "vat_percent": 20, "line_total_ex_vat": net,
        "vat_amount": net * .2, "allocations": [proj(project, qty)], "created_at": "2026-12-06", **kw})
    if checked:
        await op.invoice_line_site_checks.insert_one({
            "id": iid + "-chk", "org_id": ORG_A, "subject": f"{iid}-l1:{project}", "seq": 1,
            "invoice_line_id": iid + "-l1", "invoice_id": iid, "project_id": project,
            "allocated_qty": qty, "decision": "confirmed"})


async def pay_invoice(c, iid, amount, account=BANK_A, who="acct-a", day="2026-12-12"):
    r = await c.post(f"/api/finance/invoices/{iid}/payments", headers=hdr(who), json={
        "amount": amount, "method": "BankTransfer", "account_id": account, "date": day})
    assert r.status_code == 201, r.text
    return r.json()


async def seed_acceptance(c, op):
    """1 act, 1 payment, 2 approved reports, 1 receipt — through the real routes where the
    package under test does not own them (payment: finance, receipt: WP-07)."""
    await offer(op, "of-1", 10000.0)
    await op.activity_budgets.insert_one({"id": "b-1", "org_id": ORG_A, "project_id": PRJ, "type": ACT,
                                          "subtype": "", "labor_budget": 3000.0, "materials_budget": 2000.0})
    await client_invoice(op, "ci-1", 4000.0)
    await act(op, "act-1", 4000.0, invoice_id="ci-1")
    await pay_invoice(c, "ci-1", 1800.0)
    await rate(op, W1)
    await rate(op, W2)
    await report(op, "r-1", W1, 8, "2026-12-11")
    await report(op, "r-2", W2, 6, "2026-12-11")
    r = await c.post("/api/receipts", headers=hdr("worker-a"), json={
        "document_type": "cash_receipt", "paid_with": "own", "currency": "EUR", "media_id": "media-1",
        "receipt_date": "2026-12-13", "lines": [line(allocations=[proj(PRJ, 10)])]})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    for step in ("submit", "approve"):
        r = await c.post(f"/api/receipts/{rid}/{step}", json={}, headers=hdr(
            "worker-a" if step == "submit" else "acct-a"))
        assert r.status_code in (200, 201), r.text


# ═══════════════════════════════════════════════════════════════════ acceptance
def test_01_dashboard_equals_the_hand_calculation(monkeypatch, backend, mode):
    """By hand (money with VAT, labor without VAT):

      договор                 10 000 + 20 % ДДС                    = 12 000
      платено от клиента      1 плащане                            =  1 800
      остава по договор       12 000 − 1 800                       = 10 200
      платен труд             няма платен отчет                    =      0
      платени материали       бон 10 × 12 = 120 + 20 % ДДС         =    144
      НАЛИЧНИ                 1 800 − 0 − 144                      =  1 656
      изработен, неплатен     (8 + 6) ч × 10 €                     =    140
      доставени, неплатени    бонът е платен                       =      0
      ОСТАВА след всичко      1 656 − 140                          =  1 516
      фактурирано             4 000 + 20 % = 4 800; чака 4 800 − 1 800 = 3 000
      за издаване             12 000 − 4 800                       =  7 200
      актувано (без ДДС)                                           =  4 000
      до завършване (без ДДС) 10 000 − 3 000 труд − 2 000 материали =  5 000
      печалба (без ДДС)       1 800 / 1,2 − 140 − 120              =  1 240
    """
    async def scenario(c, op):
        await seed_acceptance(c, op)
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        f = {k: v["amount"] for k, v in d["figures"].items()}
        want = {"contract": 12000, "client_paid": 1800, "contract_left": 10200, "labor_paid": 0,
                "materials_paid": 144, "other_paid": 0, "available": 1656, "labor_unpaid": 140,
                "materials_delivered_unpaid": 0, "other_unpaid": 0, "to_pay": 140,
                "left_after_all": 1516, "invoiced": 4800, "client_awaiting": 3000, "to_invoice": 7200,
                "invoices_partial": 4800, "invoices_paid": 0, "invoices_waiting": 0, "acted": 4000,
                "labor_reported": 0, "materials_delivered_paid": 144, "materials_waiting_unpaid": 0,
                "advance_received": 0, "acts_not_invoiced": 0}
        assert {k: f[k] for k in want} == want
        assert d["figures"]["invoices_partial"]["paid"] == 1800 and \
            d["figures"]["invoices_partial"]["left"] == 3000
        assert d["to_completion"]["amount"] == 5000
        assert d["result"]["gross_profit"] == 1240 and d["result"]["vat_basis"] == "net"
        assert d["labor"]["by_activity"] == [{
            "key": "мазилка", "activity": ACT, "budget": 3000, "paid": 0, "approved": 140,
            "reported": 0, "hours": 14, "lines": 2, "left": 2860}]
        assert d["materials"]["left"] == 1880                       # 2 000 − 120 (без ДДС)
        assert d["negative"] == {"is_negative": False, "reasons": []}

        # every figure links to the records under it — and they sum to it
        for key, fig in d["figures"].items():
            r = await records(c, key)
            assert r["amount"] == fig["amount"], key
            assert round(sum(x["amount"] for x in r["records"]), 2) == fig["amount"], key
            assert all(x["id"] and x["link"] and x["link"].startswith("/") for x in r["records"]), key
        paid = (await records(c, "client_paid"))["records"]
        assert [(p["type"], p["invoice_id"], p["amount"]) for p in paid] == [("payment", "ci-1", 1800)]
        assert await op.finance_payments.count_documents({"id": paid[0]["id"]}) == 1
        avail = await records(c, "available")
        assert sorted(x["amount"] for x in avail["records"]) == [-144, 1800]
        assert [(p["figure"], p["sign"]) for p in avail["formula"]] == [
            ("client_paid", 1), ("labor_paid", -1), ("materials_paid", -1), ("other_paid", -1)]
        row = await records(c, "labor_activity", activity=ACT)
        assert [(x["id"], x["hours"], x["amount"]) for x in sorted(row["records"], key=lambda x: x["id"])] \
            == [("r-1", 8, 80), ("r-2", 6, 60)]
        budget = await records(c, "budget")
        assert budget["amount"] == 5000
        r = await c.get(f"/api/projects/{PRJ}/object-dashboard/records?figure=nope", headers=hdr("owner-a"))
        assert r.status_code == 404
    run(monkeypatch, backend, mode, scenario)


def test_02_all_objects_reconcile_with_cash_and_bank(monkeypatch, backend, mode):
    """Р105: Σ налични + the money outside the objects = каса + банка, to the cent. By hand:
    opening 1 000 + 5 000; + 1 800 client; − 144 receipt (own money → the buyer's account goes
    below 0 until it is paid back); + 500 without an object = 8 156; objects 1 656."""
    async def scenario(c, op):
        await seed_acceptance(c, op)
        r = await c.post("/api/finance/payments", headers=hdr("acct-a"), json={
            "direction": "Inflow", "amount": 500.0, "account_id": CASH_A, "method": "Cash",
            "date": "2026-12-14", "note": "Внесени"})
        assert r.status_code == 201, r.text
        o = await ok(c, "/api/org/objects-cash")
        assert o["totals"]["available"] == 1656 and o["totals"]["to_pay"] == 140
        assert o["cash"]["balance"] == 8156
        assert o["cash"]["difference"] == 6500
        kinds = {k["kind"]: k["amount"] for k in o["cash"]["outside"]}
        assert kinds == {"opening": 6000, "unallocated": 500}
        accounts = (await c.get("/api/finance/accounts", headers=hdr("acct-a"))).json()
        assert round(sum(a["current_balance"] for a in accounts), 2) == 8156
        rec = await ok(c, "/api/org/objects-cash/records?kind=unallocated")
        assert rec["amount"] == 500 and [x["label"] for x in rec["records"]] == ["Внесени"]
        mine = next(p for p in o["projects"] if p["id"] == PRJ)
        assert (mine["available"], mine["to_pay"], mine["left_after_all"]) == (1656, 140, 1516)
        assert o["negative"] == []
    run(monkeypatch, backend, mode, scenario)


def test_03_negative_object_shows_the_reasons(monkeypatch, backend, mode):
    """FLOW-008 „Обект на минус“: no advance, an unpaid client invoice, material paid before it
    came, labor over the budget, labor after the last act — by hand: 0 − 600 paid = −600;
    − 200 labor = −800."""
    async def scenario(c, op):
        await offer(op, "of-1", 1000.0)
        await op.activity_budgets.insert_one({"id": "b-1", "org_id": ORG_A, "project_id": PRJ,
                                              "type": ACT, "labor_budget": 150.0, "materials_budget": 0})
        await client_invoice(op, "ci-1", 300.0)
        await supplier_invoice(op, "si-1", 500.0, checked=False)
        await pay_invoice(c, "si-1", 600.0)
        await rate(op, W1)
        await report(op, "r-1", W1, 20, "2026-12-11")
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        f = {k: v["amount"] for k, v in d["figures"].items()}
        assert (f["available"], f["left_after_all"]) == (-600, -800)
        # Р180: paid, but nobody accepted it on the site → not „докарано“
        assert (f["materials_waiting_paid"], f["materials_delivered_paid"]) == (600, 0)
        assert {r["code"]: r["amount"] for r in d["negative"]["reasons"]} == {
            "no_advance": 0, "client_unpaid": 360, "materials_prepaid": 600, "labor_high": 50,
            "acting_late": 200}
        for r in d["negative"]["reasons"]:
            await records(c, r["figure"])                     # every reason opens
        o = await ok(c, "/api/org/objects-cash")
        assert [(n["id"], n["left_after_all"]) for n in o["negative"]] == [(PRJ, -800)]
        assert o["negative"][0]["reasons"]
    run(monkeypatch, backend, mode, scenario)


def test_04_material_states_and_paid_labor(monkeypatch, backend, mode):
    """Materials by acceptance × payment (Р103, Р180) and labor by state (Р102)."""
    async def scenario(c, op):
        await supplier_invoice(op, "si-ok", 100.0)                          # accepted, unpaid
        await supplier_invoice(op, "si-wait", 200.0, checked=False)         # invoice ≠ delivered
        await supplier_invoice(op, "si-half", 300.0)                        # accepted, half paid
        await pay_invoice(c, "si-half", 180.0)
        await supplier_invoice(op, "si-draft", 999.0, status="Draft")       # Р99
        await supplier_invoice(op, "si-part", 50.0, checked=False)          # ⚠ 4 of 10
        await op.invoice_line_site_checks.insert_one({
            "id": "chk-p", "org_id": ORG_A, "subject": f"si-part-l1:{PRJ}", "seq": 1,
            "invoice_line_id": "si-part-l1", "project_id": PRJ, "allocated_qty": 10.0,
            "decision": "partial", "qty_present": 4})
        await rate(op, W1)
        await report(op, "r-paid", W1, 8, "2026-12-01", paid=True)
        await report(op, "r-app", W1, 5, "2026-12-02")
        await report(op, "r-rep", W1, 3, "2026-12-03", status="Submitted")
        await op.finance_payments.insert_one({
            "id": "sal-1", "org_id": ORG_A, "direction": "Outflow", "amount": 90.0, "account_id": BANK_A,
            "category": "Заплата", "pay_run_id": "run-1", "reference": "run-1", "date": "2026-12-05",
            "note": "Ведомост"})
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        f = {k: v["amount"] for k, v in d["figures"].items()}
        assert f["materials_delivered_unpaid"] == 120 + 180 + 24
        assert f["materials_waiting_unpaid"] == 240 + 36
        assert f["materials_delivered_paid"] == f["materials_paid"] == 180
        assert (f["labor_paid"], f["labor_unpaid"], f["labor_reported"]) == (80, 50, 30)
        assert f["available"] == -260 and f["to_pay"] == 324 + 50
        # the pay run paid 90, 80 of it is this object's: 10 outside the objects
        rec = await ok(c, "/api/org/objects-cash/records?kind=salary")
        assert [(x["id"], x["amount"], x["in_cash"], x["in_objects"]) for x in rec["records"]] == \
            [("run-1", -10, -90, -80)]
    run(monkeypatch, backend, mode, scenario)


def test_05_advance_block(monkeypatch, backend, mode):
    """FLOW-008 §Аванси: получен / прихванат / неприхванат, оперативно покритие = получен −
    платени разходи − одобрени неплатени. 1 200 − 120 − 50 = 1 030."""
    async def scenario(c, op):
        await offer(op, "of-1", 5000.0)
        await client_invoice(op, "pf-1", 1000.0, kind="Proforma")
        await pay_invoice(c, "pf-1", 1200.0)
        await client_invoice(op, "ci-1", 2000.0)
        await op.advance_offsets.insert_one({
            "id": "ao-1", "org_id": ORG_A, "proforma_id": "pf-1", "final_invoice_id": "ci-1",
            "amount": 480.0, "status": "active"})
        await supplier_invoice(op, "si-1", 100.0)
        await pay_invoice(c, "si-1", 120.0)
        await rate(op, W1)
        await report(op, "r-1", W1, 5, "2026-12-11")
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        f = {k: v["amount"] for k, v in d["figures"].items()}
        assert (f["advance_received"], f["advance_offset"], f["advance_left"]) == (1200, 480, 720)
        assert f["advance_coverage"] == 1030
        assert (f["client_paid"], f["client_paid_advance"], f["client_paid_invoices"]) == (1200, 1200, 0)
        assert f["client_awaiting"] == 2400 - 480
        assert f["invoiced"] == 2400                       # the proforma is not an invoice (Р86)
        assert f["invoices_partial"] == 2400 and d["figures"]["invoices_partial"]["paid"] == 480
    run(monkeypatch, backend, mode, scenario)


def test_06_other_costs_paid_and_owed(monkeypatch, backend, mode):
    """„Други“ (Р105): subcontractor (paid, owed), a crew contract tranche, a documentless cost."""
    async def scenario(c, op):
        await op.subcontractor_packages.insert_one({
            "id": "pkg-1", "org_id": ORG_A, "project_id": PRJ, "status": "confirmed", "package_no": "P1",
            "payable_total": 70.0, "advance_total": 100.0, "advance_deducted_total": 40.0})
        await op.subcontractor_payments.insert_many([
            {"id": "sp-1", "org_id": ORG_A, "project_id": PRJ, "package_id": "pkg-1", "amount": 200.0,
             "status": "confirmed", "payment_date": "2026-12-03"},
            {"id": "sp-2", "org_id": ORG_A, "project_id": PRJ, "package_id": "pkg-1", "amount": 100.0,
             "kind": "advance", "status": "confirmed", "payment_date": "2026-12-01"},
            {"id": "sp-3", "org_id": ORG_A, "project_id": PRJ, "package_id": "pkg-1", "amount": 999.0,
             "status": "reversed"}])
        await op.contract_payments.insert_one({
            "id": "cp-1", "org_id": ORG_A, "site_id": PRJ, "worker_name": "Бригада Тест", "status": "active",
            "tranches": [{"amount": 30.0, "status": "paid", "paid_date": "2026-12-02"},
                         {"amount": 25.0, "status": "pending", "due_date": "2026-12-01"},
                         {"amount": 45.0, "status": "pending", "due_date": "2099-01-01"}]})
        await op.finance_payments.insert_one({
            "id": "oth-1", "org_id": ORG_A, "direction": "Outflow", "amount": 15.0, "account_id": CASH_A,
            "category": "Други", "project_id": PRJ, "date": "2026-12-04"})
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        f = {k: v["amount"] for k, v in d["figures"].items()}
        assert f["other_paid"] == 200 + 100 + 30 + 15
        assert f["other_unpaid"] == 70 + 25                     # a future tranche is not due yet
        assert f["subcontractor_advance_open"] == 60
        codes = {r["code"]: r["amount"] for r in d["negative"]["reasons"]}
        assert codes["subcontractor_advance"] == 60
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ BOT3-02, acts
def test_07_budget_is_only_the_accepted_offers(monkeypatch, backend, mode):
    """BOT3-02: Draft + Sent + Accepted of 1 000 gave 3 000. Now 1 000; two accepted versions of
    one offer are one scope — the latest; an additional accepted offer is added."""
    async def scenario(c, op):
        await offer(op, "of-a", 1000.0)
        await offer(op, "of-s", 1000.0, status="Sent")
        await offer(op, "of-d", 1000.0, status="Draft")
        pnl = await ok(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["budget"]["offer_total"] == 1000 and pnl["budget"]["total_budget"] == 1000
        await offer(op, "of-a2", 1500.0, no="of-a", version=2, parent="of-a")
        await offer(op, "of-x", 200.0, offer_type="extra")
        assert (await ok(c, f"/api/projects/{PRJ}/pnl"))["budget"]["offer_total"] == 1700
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        assert d["figures"]["contract"]["amount"] == 2040 and d["figures"]["contract"]["count"] == 2
    run(monkeypatch, backend, mode, scenario)


def test_08_acts_count_when_the_client_accepted_them(monkeypatch, backend, mode):
    async def scenario(c, op):
        await act(op, "a-1", 400.0)
        await act(op, "a-old", 100.0, status="confirmed")
        await act(op, "a-draft", 999.0, status="Draft")
        await act(op, "a-2", 300.0, reversed_by_act_id="a-2r")
        await act(op, "a-2r", -300.0, kind="reversal")
        await act(op, "a-3", 1000.0, retention_amount=50.0, retention_due_date="2099-01-01")
        pnl = await ok(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["acts_total"] == 1500
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        assert d["figures"]["acted"]["amount"] == 1500
        assert d["figures"]["acts_not_invoiced"]["amount"] == 1500
        assert d["figures"]["retention_future"]["amount"] == 50
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ BOT3-05
@pytest.mark.parametrize("bad", [{"amount": -200.0}, {"amount": 0}, {"amount": "nan"}, {"amount": 10.123},
                                 {"vat_percent": -1}, {"vat_percent": 120}])
def test_09_overhead_refuses_a_bad_amount(monkeypatch, bad):
    async def scenario(c, op):
        body = {"category_id": "x", "name": "Наем", "amount": 200.0, "date_incurred": "2026-12-01"}
        r = await c.post("/api/overhead/costs", json={**body, **bad}, headers=hdr("acct-a"))
        assert r.status_code == 422, r.text
        assert await op.overhead_costs.count_documents({}) == 0
        r = await c.post("/api/overhead/costs", json=body, headers=hdr("acct-a"))
        assert r.status_code in (200, 201), r.text
        r = await c.put("/api/overhead/costs/" + r.json()["id"], json=bad, headers=hdr("acct-a"))
        assert r.status_code == 422, r.text
        assert (await op.overhead_costs.find_one({}))["amount"] == 200.0
    run(monkeypatch, "mongomock", "off", scenario)


def test_10_overhead_asset_values_and_legacy_edit(monkeypatch):
    async def scenario(c, op):
        body = {"name": "Кран", "purchase_cost": 1000.0, "purchase_date": "2026-01-01"}
        for bad in ({"purchase_cost": -1.0}, {"useful_life_months": 0}):
            r = await c.post("/api/overhead/assets", json={**body, **bad}, headers=hdr("acct-a"))
            assert r.status_code == 422, r.text
        r = await c.post("/api/overhead/assets", json=body, headers=hdr("acct-a"))
        assert r.status_code in (200, 201), r.text
        await op.overhead_costs.insert_one({"id": "old", "org_id": ORG_A, "amount": -200.0, "name": "Стар",
                                            "date_incurred": "2026-01-01"})
        r = await c.put("/api/overhead/costs/old", json={"name": "Нов", "amount": -200.0}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text                       # an old value is not a trap
        r = await c.put("/api/overhead/costs/old", json={"amount": 200.0}, headers=hdr("acct-a"))
        assert r.status_code == 200 and r.json()["amount"] == 200.0
    run(monkeypatch, "mongomock", "off", scenario)


# ═══════════════════════════════════════════════════════════════════ rights, tenants, closed
def test_11_only_finance_reads_money(monkeypatch, backend, mode):
    async def scenario(c, op):
        for url in READS:
            for who in FINANCE:
                await ok(c, url, who)
            for who in NOT_FINANCE:
                r = await c.get(url, headers=hdr(who))
                assert r.status_code == 403, (who, url, r.status_code)
        for who, code in (("site-a", 200), ("owner-a", 200), ("tech-a", 403), ("viewer-a", 403)):
            await ok(c, "/api/dashboard/attention", who, code)
        assert (await c.get(READS[0])).status_code in (401, 403)
    run(monkeypatch, backend, mode, scenario)


def test_12_another_firm_is_not_visible(monkeypatch, backend, mode):
    async def scenario(c, op):
        await offer(op, "of-b", 7000.0, project="prj-b", org=ORG_B)
        await client_invoice(op, "ci-b", 500.0, project="prj-b", org=ORG_B)
        r = await c.get("/api/projects/prj-b/object-dashboard", headers=hdr("owner-a"))
        assert r.status_code == 404
        o = await ok(c, "/api/org/objects-cash")
        assert "prj-b" not in {p["id"] for p in o["projects"]} and o["cash"]["balance"] == 6000
        b = await ok(c, "/api/org/objects-cash", "admin-b")
        assert b["cash"]["balance"] == 700 and {p["id"] for p in b["projects"]} == {"prj-b"}
        s = await ok(c, "/api/reports/manager-stats")
        assert s["finance"]["invoices"]["unpaid"]["amount"] == 200     # the two seeded, not ci-b
    run(monkeypatch, backend, mode, scenario)


def test_13_financially_closed_project_stays_in_the_numbers(monkeypatch, backend, mode):
    """FLOW-001 P-10: closed ≠ gone — its money is in the same cash, the P&L list says so."""
    async def scenario(c, op):
        await seed_acceptance(c, op)
        await op.projects.update_one({"id": PRJ}, {"$set": {
            "status": "FinanciallyClosed", "financial_close": {"closed_at": "2026-12-20"}}})
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        assert d["project"]["financially_closed"] and d["project"]["financial_close"]["closed_at"]
        o = await ok(c, "/api/org/objects-cash")
        assert o["totals"]["available"] == 1656
        assert next(p for p in o["projects"] if p["id"] == PRJ)["financially_closed"] is True
        v = await ok(c, "/api/org/pnl-overview")
        assert PRJ not in {p["id"] for p in v["projects"]} and v["closed_count"] == 1
        v = await ok(c, "/api/org/pnl-overview?include_closed=true")
        assert PRJ in {p["id"] for p in v["projects"]}
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ Р182, FLOW-015
def _workdays_back(n):
    from app.services import schedule_calendar as cal
    from app.services.manager_stats import today
    out, d = [], today() - timedelta(days=1)
    while len(out) < n:
        if cal.is_workday(d):
            out.append(d)
        d -= timedelta(days=1)
    return out


def test_14_statistics_people_money_project(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.services.manager_stats import today
        day = date(2026, 12, 11).isoformat()                              # Friday
        await seed_acceptance(c, op)
        await op.worker_calendar.insert_one({"id": "wc", "org_id": ORG_A, "worker_id": "tech-a",
                                             "date": day, "status": "sick_paid"})
        s = await ok(c, f"/api/reports/manager-stats?date={day}")
        p = s["people"]
        assert p["people"] == 3 and p["reported"]["count"] == 2            # worker-a, tech2-a
        assert p["sick"]["count"] == 1 and p["not_reported"]["count"] == 0
        s = await ok(c, "/api/reports/manager-stats?date=2026-12-12")
        t = s["finance"]["turnover"]
        assert t["day"]["received"] == 1800 and t["day"]["invoiced"] == 0
        assert t["week"]["received"] == 1800 and t["month"]["invoiced"] == 4800
        assert s["finance"]["invoices"]["unpaid"]["count"] == 3            # ci-1 + the two seeded
        assert s["finance"]["cash"]["balance"] == 6000 + 1800 - 144
        assert s["finance"]["salaries"]["unpaid"] == 140
        # per project: 14 ч = 1,75 ч.д.; plan 21,75 → 20 left; 10 working days → 2 people
        await op.schedule_tasks.insert_many([
            {"id": "t1", "org_id": ORG_A, "project_id": PRJ, "person_days": 21.75, "active": True},
            {"id": "t2", "org_id": ORG_A, "project_id": PRJ, "person_days": 99, "active": False}])
        from app.services import schedule_calendar as cal
        end, n = today(), 0
        while True:
            n += cal.is_workday(end)
            if n == 10:
                break
            end += timedelta(days=1)
        await op.projects.update_one({"id": PRJ}, {"$set": {"status": "Active", "end_date": end.isoformat()}})
        await op.material_requests.insert_many([
            {"id": "m1", "org_id": ORG_A, "project_id": PRJ, "status": "wait", "flow": "wp05", "lines": []},
            {"id": "m2", "org_id": ORG_A, "project_id": PRJ, "status": "approved", "flow": "wp05",
             "source": {"type": "supplier"}, "lines": [{"id": "l1", "qty_requested": 5, "qty_fulfilled": 0,
                                                        "stage": "pick", "material_name": "Гипс"}]}])
        await op.asset_units.insert_one({"id": "u1", "org_id": ORG_A, "location_type": "project",
                                         "location_id": PRJ})
        x = next(r for r in (await ok(c, "/api/reports/manager-stats/projects"))["projects"] if r["id"] == PRJ)
        assert x["person_days"] == {"reported": 1.75, "hours": 14, "planned": 21.75, "left": 20,
                                    "source": "schedule"}
        assert (x["workdays_left"], x["people_needed"]) == (10, 2)
        assert x["requests"] == {"waiting": 1, "open": 1} and x["orders_open_lines"] == 1
        assert x["machines"] == 1 and x["salaries"]["unpaid"] == 140 and x["materials"]["paid"] == 144
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        assert d["figures"]["materials_ordered"]["count"] == 1 and \
            d["figures"]["materials_ordered"]["amount"] == 0             # no price → never a sum
        r = await c.get("/api/reports/manager-stats?date=11.12.2026", headers=hdr("owner-a"))
        assert r.status_code == 422
    run(monkeypatch, backend, mode, scenario)


def test_15_attention_cards_are_counts_without_money(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.services.deliveries.trips import TRIP_KIND
        d1, d2 = _workdays_back(2)
        await report(op, "r-1", W1, 8, d1.isoformat(), status="Submitted")
        await report(op, "r-2", W2, 8, d1.isoformat(), status="LatePending")
        await op.worker_calendar.insert_one({"id": "wc", "org_id": ORG_A, "worker_id": W2,
                                             "date": d2.isoformat(), "status": "vacation_paid"})
        await op.material_requests.insert_one({"id": "m1", "org_id": ORG_A, "project_id": PRJ,
                                               "status": "wait", "flow": "wp05", "lines": []})
        await op.deliveries.insert_one({
            "id": "trip-1", "org_id": ORG_A, "kind": TRIP_KIND, "trip_number": "К-1",
            "project_ids": ["prj-1"], "departed_at": "2026-12-20",
            "stops": [{"project_id": "prj-1", "unloaded_at": "2026-12-20T10:00"}],
            "lines": [{"id": "l1", "project_id": "prj-1", "stage": "arrived", "qty_requested": 5}]})
        cards = (await ok(c, "/api/dashboard/attention"))["cards"]
        got = {(x["user_id"], x["date"]): x["state"] for x in cards["unreported_days"]["items"]}
        assert (W1, d1.isoformat()) not in got and got[(W1, d2.isoformat())] == "none"
        assert got[(W2, d1.isoformat())] == "late_pending" and (W2, d2.isoformat()) not in got
        assert cards["unreported_days"]["count"] == len(got)
        assert cards["reports_to_approve"]["count"] == 1 and cards["late_reports"]["count"] == 1
        assert cards["requests_waiting"]["count"] == 1 and cards["deliveries_to_accept"]["count"] == 1
        assert cards["tools_without_place"]["count"] == 1                    # car-1 of the seed
        text = str(cards)
        for key in ("amount", "price", "total", "rate"):
            assert "'%s'" % key not in text, key
        # a site manager sees only the projects of their own team (none here)
        mine = (await ok(c, "/api/dashboard/attention", "site-a"))["cards"]
        assert mine["unreported_days"]["count"] == 0 and mine["deliveries_to_accept"]["count"] == 0
        assert mine["receipts_waiting"] is None and mine["late_reports"] is None
        assert (await ok(c, "/api/dashboard/attention", "acct-a"))["cards"]["deliveries_to_accept"] is None
    run(monkeypatch, backend, mode, scenario)


def test_16_personnel_card_reads_the_leave_dictionary(monkeypatch, backend, mode):
    """sick_paid / vacation_paid / absent_unauthorized were shown as „неясни“."""
    async def scenario(c, op):
        from datetime import datetime, timezone
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for who, st in ((W1, "sick_unpaid"), (W2, "vacation_paid"), ("tech-a", "absent_unauthorized")):
            await op.worker_calendar.insert_one({"id": "wc-" + who, "org_id": ORG_A, "worker_id": who,
                                                 "date": day, "status": st})
        p = await ok(c, "/api/dashboard/personnel-today")
        st = {x["id"]: x["day_status"] for x in p["personnel"]}
        assert (st[W1], st[W2], st["tech-a"]) == ("sick", "leave", "absent")
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ fix-13: the five rules
@pytest.mark.parametrize("budget", [True, False])
def test_17_labor_over_the_budget_or_only_an_explanation(monkeypatch, backend, budget):
    """With a labor budget: „над бюджета“ (200 − 150 = 50). Without one nobody says „над
    бюджета“; „над платеното от клиента“ (200 − 120 = 80) only explains a minus."""
    async def scenario(c, op):
        if budget:
            await op.activity_budgets.insert_one({"id": "b-1", "org_id": ORG_A, "project_id": PRJ,
                                                  "type": ACT, "labor_budget": 150.0, "materials_budget": 0})
        await client_invoice(op, "ci-1", 100.0)
        await pay_invoice(c, "ci-1", 120.0)
        await rate(op, W1)
        await report(op, "r-1", W1, 20, "2026-12-11")
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        got = {r["code"]: r["amount"] for r in d["negative"]["reasons"]}
        assert d["negative"]["is_negative"]
        assert {k: v for k, v in got.items() if k.startswith("labor")} == (
            {"labor_high": 50} if budget else {"labor_over_client_paid": 80})
        await client_invoice(op, "ci-2", 1000.0)
        await pay_invoice(c, "ci-2", 1200.0)
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        assert d["negative"] == {"is_negative": False, "reasons": []}       # no minus → nothing to explain
    run(monkeypatch, backend, "enforce", scenario)


def test_18_tranche_without_a_date_is_owed(monkeypatch, backend):
    """Р97 „Траншът сам по себе си е задължение“: no date (missing / null / empty) → in
    „Предстои“; a future date stays out (Р204, test_21); a cancelled contract owes nothing."""
    async def scenario(c, op):
        await op.contract_payments.insert_many([
            {"id": "cp-1", "org_id": ORG_A, "site_id": PRJ, "worker_name": "Бригада Тест", "status": "active",
             "tranches": [{"amount": 10.0, "status": "pending"},
                          {"amount": 20.0, "status": "pending", "due_date": None},
                          {"amount": 30.0, "status": "pending", "due_date": ""},
                          {"amount": 500.0, "status": "pending", "due_date": "2099-01-01"},
                          {"amount": 7.0, "status": "paid", "paid_date": "2026-12-02"}]},
            {"id": "cp-2", "org_id": ORG_A, "site_id": PRJ, "status": "cancelled",
             "tranches": [{"amount": 900.0, "status": "pending"}]}])
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        f = {k: v["amount"] for k, v in d["figures"].items()}
        assert (f["other_unpaid"], f["to_pay"], f["other_paid"], f["left_after_all"]) == (60, 60, 7, -67)
        rec = await records(c, "other_unpaid")
        assert sorted(x["id"] for x in rec["records"]) == ["cp-1:0", "cp-1:1", "cp-1:2"]
    run(monkeypatch, backend, "enforce", scenario)


def test_19_presence_on_a_day_of_rest_without_a_report(monkeypatch, backend):
    """FLOW-014 „присъствие без отчет“: a weekend / day off counts only for who was present."""
    async def scenario(c, op):
        from app.services import schedule_calendar as cal
        from app.services.manager_stats import today
        rest = next(d for d in (today() - timedelta(days=n) for n in range(1, 8)) if not cal.is_workday(d))
        off, iso = _workdays_back(1)[0].isoformat(), rest.isoformat()

        def entry(i, who, day, status="Present", **kw):
            return {"id": i, "org_id": ORG_A, "user_id": who, "project_id": PRJ, "date": day, "status": status, **kw}
        await op.attendance_entries.insert_many([
            entry("a1", W1, iso), entry("a2", W2, iso, "Late"), entry("a3", "tech-a", iso, "Absent"),
            entry("a4", W1, off), {**entry("a5", "tech-a", iso), "org_id": ORG_B},
            entry("a6", "tech-a", iso, "voided", voided_status="Present")])
        await report(op, "r-1", W2, 8, iso)                                    # present and reported
        for who in (W1, W2):                                                   # a marked day off
            await op.worker_calendar.insert_one({"id": "wc-" + who, "org_id": ORG_A, "worker_id": who,
                                                 "date": off, "status": "day_off"})
        items = (await ok(c, "/api/dashboard/attention"))["cards"]["unreported_days"]["items"]
        assert [(x["user_id"], x["state"]) for x in items if x["date"] == iso] == [(W1, "none")]
        got = {(x["user_id"], x["date"]): x["rest_day"] for x in items}
        assert got[(W1, iso)] is True and got[(W1, off)] is True and (W2, off) not in got
        assert got[("tech-a", off)] is False                                   # an ordinary working day
        p = (await ok(c, f"/api/reports/manager-stats?date={iso}"))["people"]
        assert p["workday"] is False
        assert [x["id"] for x in p["not_reported"]["people"]] == [W1]
        assert [x["id"] for x in p["reported"]["people"]] == [W2]
        assert [x["id"] for x in p["rest"]["people"]] == ["tech-a"]
    run(monkeypatch, backend, "enforce", scenario)


def test_20_no_forecast_says_why(monkeypatch, backend):
    async def scenario(c, op):
        async def why():
            return (await ok(c, f"/api/projects/{PRJ}/object-dashboard"))["to_completion"]
        await offer(op, "of-1", 1000.0)
        assert ((await why())["amount"], (await why())["missing"]) == (None, "no_budget")
        await op.activity_budgets.insert_one({"id": "b-1", "org_id": ORG_A, "project_id": PRJ,
                                              "type": ACT, "labor_budget": 300.0, "materials_budget": 100.0})
        assert ((await why())["amount"], (await why())["missing"]) == (600, None)
        await op.offers.update_one({"id": "of-1"}, {"$set": {"status": "Draft"}})
        assert ((await why())["amount"], (await why())["missing"]) == (None, "no_contract")
    run(monkeypatch, backend, "enforce", scenario)


# ═══════════════════════════════════════════════════════════════════ fix-13b: Р204
CONTRACT_KEYS = ("other_paid", "other_unpaid", "tranches_future")


async def crew(op, cid, tranches, status="active", project=PRJ, org=ORG_A):
    await op.contract_payments.insert_one({
        "id": cid, "org_id": org, "site_id": project, "worker_name": "Бригада Тест", "status": status,
        "total_amount": sum(t["amount"] for t in tranches), "tranches": tranches})


def _amounts(d):
    return {k: v["amount"] for k, v in d["figures"].items()}


def test_21_a_future_tranche_is_on_its_own_row(monkeypatch, backend, mode):
    """Р204. Yesterday 10 + today 20 + no date 40 + not a date 80 = 150 owed; tomorrow 5 and
    later 300 = 305 future, in no sum. Every tranche once; the rows make the agreed total."""
    async def scenario(c, op):
        from app.services.manager_stats import today
        def day(n):
            return (today() + timedelta(days=n)).isoformat()
        await crew(op, "cp-1", [
            {"amount": 10.0, "status": "pending", "due_date": day(-1)},
            {"amount": 20.0, "status": "pending", "due_date": day(0)},
            {"amount": 5.0, "status": "pending", "due_date": day(1)},
            {"amount": 40.0, "status": "pending", "due_date": None},
            {"amount": 80.0, "status": "pending", "due_date": "скоро"},
            {"amount": 300.0, "status": "pending", "due_date": day(90)},
            {"amount": 7.0, "status": "paid", "paid_date": day(-3), "due_date": day(30)}])
        await crew(op, "cp-other", [{"amount": 999.0, "status": "pending", "due_date": day(5)}], org=ORG_B)
        d = await ok(c, f"/api/projects/{PRJ}/object-dashboard")
        f = _amounts(d)
        assert (f["other_unpaid"], f["tranches_future"], f["other_paid"]) == (150, 305, 7)
        assert (f["to_pay"], f["available"], f["left_after_all"]) == (150, -7, -157)   # 305 is nowhere
        assert sum(f[k] for k in CONTRACT_KEYS) == 462                                  # the agreed total
        ids = {k: sorted(x["id"] for x in (await records(c, k))["records"]) for k in CONTRACT_KEYS}
        assert ids == {"other_paid": ["cp-1:6"], "other_unpaid": ["cp-1:0", "cp-1:1", "cp-1:3", "cp-1:4"],
                       "tranches_future": ["cp-1:2", "cp-1:5"]}
        # and in no other figure: neither the invoices nor any sum carries a future tranche
        for key in d["figures"]:
            if key != "tranches_future":
                got = [x["id"] for x in (await records(c, key))["records"]]
                assert not {"cp-1:2", "cp-1:5"} & set(got), key
                assert len([i for i in got if str(i).startswith("cp-1")]) == len({i for i in got if str(i).startswith("cp-1")})
        # the same reading in „Всички обекти“
        o = await ok(c, "/api/org/objects-cash")
        mine = next(p for p in o["projects"] if p["id"] == PRJ)
        assert (mine["to_pay"], mine["tranches_future"], mine["left_after_all"]) == (150, 305, -157)
        assert (o["totals"]["to_pay"], o["totals"]["tranches_future"]) == (150, 305)
    run(monkeypatch, backend, mode, scenario)


def test_22_a_future_tranche_becomes_owed_on_its_due_day(monkeypatch, backend):
    """The same record: future the day before, owed on the day (inclusive) and after it."""
    async def scenario(c, op):
        from app.services import manager_stats
        await crew(op, "cp-1", [{"amount": 50.0, "status": "pending", "due_date": "2027-01-15"}])
        for now, want in (((2027, 1, 14), (0, 50)), ((2027, 1, 15), (50, 0)), ((2027, 1, 16), (50, 0))):
            monkeypatch.setattr(manager_stats, "today", lambda now=now: date(*now))
            f = _amounts(await ok(c, f"/api/projects/{PRJ}/object-dashboard"))
            assert (f["other_unpaid"], f["tranches_future"]) == want, now
            assert f["to_pay"] == want[0]
    run(monkeypatch, backend, "enforce", scenario)


def test_23_partly_paid_cancelled_and_reversed(monkeypatch, backend):
    """A partly paid tranche: what the ledger holds is paid, only the rest is owed / future. A
    reversed payment holds nothing. A cancelled / rejected / reversed tranche is in no row."""
    async def scenario(c, op):
        def pay(i, amount, idx, **kw):
            return {"id": i, "org_id": ORG_A, "direction": "Outflow", "amount": amount, "account_id": CASH_A,
                    "date": "2026-12-02", "category": "Договорно плащане", "project_id": PRJ,
                    "contract_payment_id": "cp-1", "tranche_index": idx, **kw}
        await crew(op, "cp-1", [
            {"amount": 100.0, "status": "pending", "due_date": "2026-12-01"},
            {"amount": 200.0, "status": "pending", "due_date": "2099-01-01"},
            {"amount": 30.0, "status": "pending", "due_date": "2026-12-01"},
            {"amount": 60.0, "status": "paid", "paid_date": "2026-12-02"}])
        await crew(op, "cp-2", [{"amount": 1000.0 + n, "status": st, "due_date": due}
                                for n, st in enumerate(("cancelled", "rejected", "reversed"))
                                for due in ("2026-12-01", "2099-01-01", None)])
        await crew(op, "cp-3", [{"amount": 900.0, "status": "pending", "due_date": "2099-01-01"},
                                {"amount": 900.0, "status": "pending"}], status="cancelled")
        await op.finance_payments.insert_many([
            pay("p-1", 40.0, 0), pay("p-2", 50.0, 1), pay("p-3", 30.0, 2, status="reversed"), pay("p-4", 60.0, 3)])
        f = _amounts(await ok(c, f"/api/projects/{PRJ}/object-dashboard"))
        assert (f["other_paid"], f["other_unpaid"], f["tranches_future"]) == (40 + 50 + 60, 60 + 30, 150)
        assert sum(f[k] for k in CONTRACT_KEYS) == 390                                  # the total of cp-1
        o = await ok(c, "/api/org/objects-cash")            # the paid parts agree with the cash
        assert "contract" not in {x["kind"] for x in o["cash"]["outside"]}
    run(monkeypatch, backend, "enforce", scenario)


def test_24_the_future_row_is_only_for_who_sees_the_money(monkeypatch, backend, mode):
    async def scenario(c, op):
        await crew(op, "cp-1", [{"amount": 50.0, "status": "pending", "due_date": "2099-01-01"}])
        for who in FINANCE:
            assert (await records(c, "tranches_future", who=who))["amount"] == 50
        for who in NOT_FINANCE:
            for url in (f"/api/projects/{PRJ}/object-dashboard",
                        f"/api/projects/{PRJ}/object-dashboard/records?figure=tranches_future"):
                assert (await c.get(url, headers=hdr(who))).status_code == 403, (who, url)
    run(monkeypatch, backend, mode, scenario)
