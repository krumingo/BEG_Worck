"""
FIX-PNL-01 — one cost / one revenue in the project P&L views.

Findings (docs/audit/FULL_CODE_AUDIT_2026-11-14, PARI.md / SKLAD.md):

  PARI-03 / SKLAD-03  a subcontractor's invoice line (``cost_category`` =
      Subcontract) allocated to the project was material cost (Path B) AND
      the package / payment was subcontract cost → 20 000 € for 10 000 €.
      Rule (CLAUDE.md §7, FLOW-020, FLOW-021): such a line is not material;
      it is the subcontract cost only when the project has no subcontractor
      package (``subcontract_cost.subcontract_invoice_fallback``).
  PARI-05  proforma 10 000 € + final invoice 10 000 € = 20 000 € invoiced
      revenue. Rule (FLOW-008 „Авансът не е печалба“, Р86): a proforma is
      not invoiced revenue / output VAT (``revenue_documents``).
  PARI-07  „Оперативен резултат“ = paid WITH VAT − costs WITHOUT VAT.
      Rule (FLOW-006 net / VAT / gross not mixed): received × subtotal/total.
  PARI-04  a „Други“ (documentless) payment allocated to a supplier invoice
      was counted next to the invoice's own line. Rule: the allocated part is
      the payment of that invoice; the cost is the invoice's.

Not fixed here (business question, see the report): PARI-08, SKLAD-02.

PAY-01 harness (HTTP finance router + the P&L routers, PERMISSION_SERVICE_MODE
off / shadow / enforce) on mongomock and, with W0_03_REAL_MONGO_URL (a
disposable LOCAL MongoDB), on a real replica set. Databases ``fixtest_pnl01_*``
are dropped afterwards.

    W0_03_REAL_MONGO_URL=... PYTHONPATH=. pytest \
        tests/test_fix_pnl_01_double_count.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import sys
import uuid
from datetime import datetime, timezone

import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    ORG_A, ORG_B, backend, hdr, mode,
)
import tests.test_pay_01_payment_reversal as h

PRJ = "prj-1"
NOW = datetime.now(timezone.utc)
DAY = NOW.strftime("%Y-%m-%d")
STAMP = NOW.isoformat()


class _Dbs(h._Dbs):
    def __init__(self, backend):
        super().__init__(backend)
        tag = uuid.uuid4().hex[:10]
        self.names = ("fixtest_pnl01_op_" + tag, "fixtest_pnl01_sys_" + tag)


def run(monkeypatch, backend, mode, scenario):
    import httpx

    async def go():
        async with _Dbs(backend) as (op, sysdb):
            await h._bootstrap_indexes(op)
            await h._seed(op, sysdb)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import (revenue_expense, full_cost, financial_results,
                                    project_pnl as r_pnl, revenue_snapshot)
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            for r in (revenue_expense, full_cost, financial_results, r_pnl, revenue_snapshot):
                app.include_router(r.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://fixpnl01") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def _get(c, path, who="acct-a"):
    r = await c.get(path, headers=hdr(who))
    assert r.status_code == 200, (path, r.text)
    return r.json()


# ─────────────────────────────────────────────────────────────── seed helpers
async def _supplier_invoice(op, *, value, category, org=ORG_A, project=PRJ, vat_pct=0,
                            status="Sent", inv_id=None):
    """A supplier (Received) invoice with one ``invoice_lines`` line, qty 1,
    allocated wholly to ``project`` (as routes/invoice_lines stores it)."""
    inv_id = inv_id or "rinv-" + uuid.uuid4().hex[:8]
    vat = round(value * vat_pct / 100, 2)
    await op.invoices.insert_one({
        "id": inv_id, "org_id": org, "invoice_no": "R-" + inv_id, "direction": "Received",
        "kind": "Invoice", "status": status, "issue_date": DAY, "due_date": "2099-12-31",
        "currency": "EUR", "lines": [], "subtotal": value, "vat_percent": vat_pct,
        "vat_amount": vat, "total": value + vat, "paid_amount": 0,
        "remaining_amount": value + vat, "counterparty_name": "Мазачи ООД",
        "created_at": STAMP})
    await op.invoice_lines.insert_one({
        "id": "line-" + inv_id, "org_id": org, "invoice_id": inv_id, "line_no": 1,
        "description": "Мазилка — подизпълнител" if category == "Subcontract" else "Плочки",
        "unit": "бр", "qty": 1, "unit_price": value, "vat_percent": vat_pct,
        "line_total_ex_vat": value, "vat_amount": vat, "line_total_inc_vat": value + vat,
        "cost_category": category, "created_at": STAMP,
        "allocations": [{"type": "project", "ref_id": project, "qty": 1}]})
    return inv_id


async def _package_and_payment(op, amount, org=ORG_A, project=PRJ):
    """A confirmed subcontractor package (certified = amount) and one ordinary
    paid payment of ``amount`` (as the subcontractor module records them)."""
    pkg = "pkg-" + uuid.uuid4().hex[:6]
    await op.subcontractor_packages.insert_one({
        "id": pkg, "org_id": org, "project_id": project, "status": "active",
        "contract_total": amount, "certified_total": amount, "paid_total": amount,
        "payable_total": 0, "remaining_contract_total": 0, "advance_deducted_total": 0})
    await op.subcontractor_payments.insert_one({
        "id": "sp-" + pkg, "org_id": org, "project_id": project, "package_id": pkg,
        "status": "paid", "kind": "payment", "amount": amount, "date": DAY})
    await op.subcontractor_acts.insert_one({
        "id": "sa-" + pkg, "org_id": org, "project_id": project, "package_id": pkg,
        "status": "confirmed", "act_date": DAY, "certified_total": amount})
    return pkg


async def _issued(op, *, subtotal, kind="Invoice", status="Sent", paid=0.0, vat_pct=20,
                  org=ORG_A, project=PRJ, issue_date=DAY):
    inv_id = "iinv-" + uuid.uuid4().hex[:8]
    vat = round(subtotal * vat_pct / 100, 2)
    await op.invoices.insert_one({
        "id": inv_id, "org_id": org, "invoice_no": "I-" + inv_id, "direction": "Issued",
        "kind": kind, "status": status, "issue_date": issue_date, "due_date": "2099-12-31",
        "currency": "EUR", "lines": [], "subtotal": subtotal, "vat_percent": vat_pct,
        "vat_amount": vat, "total": subtotal + vat, "paid_amount": paid,
        "remaining_amount": subtotal + vat - paid, "counterparty_name": "Клиент",
        "project_id": project, "created_at": STAMP})
    if paid:
        # FIX-PNL-02 (Р89, FLOW-006): money received is read from the Payment ledger — the
        # payment and its allocation are written as the finance module writes them
        await op.finance_payments.insert_one({
            "id": "pay-" + inv_id, "org_id": org, "direction": "Inflow", "amount": paid,
            "currency": "EUR", "date": DAY, "method": "BankTransfer", "account_id": "acc-bank-a",
            "counterparty_name": "Клиент", "created_at": STAMP})
        await op.payment_allocations.insert_one({
            "id": "alloc-" + inv_id, "org_id": org, "payment_id": "pay-" + inv_id,
            "invoice_id": inv_id, "amount_allocated": paid, "allocated_at": STAMP})
    return inv_id


async def _pnl(org=ORG_A):
    from app.services.project_pnl import compute_project_pnl
    return await compute_project_pnl(org, PRJ)


async def _central(org=ORG_A):
    from app.services.centralized_reports import build_centralized_reports
    return (await build_centralized_reports(org, PRJ))["finance"]


# ═══════════════════════════════════════════════ PARI-03 / SKLAD-03 (cost once)
def test_01_subcontract_invoice_line_with_package_counts_once(monkeypatch, backend, mode):
    """Мазачи ООД: package + act + payment 10 000 €; their invoice 10 000 €, line
    „Subcontract“ allocated to the project (Р45). de720f94: P&L 20 000 €
    (material 10 000 + subcontract 10 000) → now 10 000 € everywhere."""
    async def scenario(c, op):
        await _package_and_payment(op, 10000.0)
        await _supplier_invoice(op, value=10000.0, category="Subcontract")
        pnl = await _pnl()
        assert pnl["expense"]["material_cost"] == 0.0                 # was 10 000
        assert pnl["expense"]["subcontractor_cost"] == 10000.0
        assert pnl["expense"]["total_expense"] == 10000.0             # was 20 000
        assert pnl["expense"]["subcontract_invoice_excluded"] == 10000.0
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        assert fin["operating"]["materials"] == 0.0
        assert fin["operating"]["operating_cost"] == 10000.0          # was 20 000
        full = await _get(c, f"/api/project-net-profit/{PRJ}")
        assert full["costs"]["material"] == 0.0 and full["costs"]["subcontract"] == 10000.0
        assert full["costs"]["gross_cost"] == 10000.0                 # was 20 000
        profit = await _get(c, f"/api/project-profit/{PRJ}")
        assert profit["expenses"]["material"] == 0.0
        assert profit["expenses"]["subcontract"] == 10000.0
        assert profit["expenses"]["total"] == 10000.0                 # was 20 000
        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        month = [p for p in period["periods"] if p["period"] == DAY[:7]][0]
        assert month["material"] == 0.0 and month["subcontract"] == 10000.0
        assert month["gross_cost"] == 10000.0                         # was 20 000
        # the line itself is untouched (read-time rule, no write)
        line = await op.invoice_lines.find_one({"cost_category": "Subcontract"}, {"_id": 0})
        assert line["allocations"] == [{"type": "project", "ref_id": PRJ, "qty": 1}]
    run(monkeypatch, backend, mode, scenario)


def test_02_subcontract_invoice_line_without_package_moves_bucket_total_same(
        monkeypatch, backend, mode):
    """No package: the invoice (5 000 €) is the only record of the cost. It is
    counted once — as subcontract, not as material; the totals stay 5 000 €."""
    async def scenario(c, op):
        await _supplier_invoice(op, value=5000.0, category="Subcontract")
        pnl = await _pnl()
        assert pnl["expense"]["material_cost"] == 0.0                 # was 5 000
        assert pnl["expense"]["subcontractor_cost"] == 5000.0         # was 0
        assert pnl["expense"]["total_expense"] == 5000.0              # unchanged
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        assert fin["operating"]["operating_cost"] == 5000.0
        assert fin["operating"]["subcontractor_direct"] == 5000.0
        assert fin["fully_loaded"]["subcontractor_burden"] == 0.0     # burden rule unchanged
        full = await _get(c, f"/api/project-net-profit/{PRJ}")
        assert (full["costs"]["material"], full["costs"]["subcontract"]) == (0.0, 5000.0)
        profit = await _get(c, f"/api/project-profit/{PRJ}")
        assert (profit["expenses"]["material"], profit["expenses"]["subcontract"]) == (0.0, 5000.0)
        assert profit["expenses"]["total"] == 5000.0
        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        month = [p for p in period["periods"] if p["period"] == DAY[:7]][0]
        assert (month["material"], month["subcontract"]) == (0.0, 5000.0)
        central = await _central()
        assert central["total_materials"] == 0.0
        assert central["total_expense"] == 5000.0                     # unchanged
    run(monkeypatch, backend, mode, scenario)


def test_03_materials_line_unchanged_and_tenant_isolated(monkeypatch, backend, mode):
    """A „Materials“ line (and one without category) is material exactly as
    before; ORG_B's package does not hide ORG_A's subcontractor invoice."""
    async def scenario(c, op):
        await _supplier_invoice(op, value=1000.0, category="Materials")
        await _supplier_invoice(op, value=300.0, category=None)
        await _supplier_invoice(op, value=700.0, category="Subcontract")
        await _package_and_payment(op, 9999.0, org=ORG_B, project=PRJ)
        pnl = await _pnl()
        assert pnl["expense"]["material_cost"] == 1300.0
        assert pnl["expense"]["subcontractor_cost"] == 700.0          # no ORG_A package
        assert pnl["expense"]["total_expense"] == 2000.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════ PARI-05 (proforma not revenue)
def test_04_proforma_plus_final_invoice_is_revenue_once(monkeypatch, backend, mode):
    """Proforma 10 000 € (+20 % VAT, paid 12 000 €) + final invoice 10 000 €.
    de720f94: invoiced revenue 20 000 €, output VAT 4 000 € → 10 000 € / 2 000 €.
    The money received on the proforma (12 000 €) is still cash."""
    async def scenario(c, op):
        await _issued(op, subtotal=10000.0, kind="Proforma", status="Paid", paid=12000.0)
        await _issued(op, subtotal=10000.0, kind="Invoice", status="Sent")
        pnl = await _pnl()
        assert pnl["revenue"]["total_revenue"] == 10000.0             # was 20 000
        assert pnl["revenue"]["invoiced_net"] == 10000.0
        assert pnl["revenue"]["invoiced_total"] == 12000.0            # was 24 000
        assert pnl["vat"]["output_vat"] == 2000.0                     # was 4 000
        assert pnl["revenue"]["paid_total"] == 12000.0                # cash, unchanged
        trend = await _get(c, f"/api/projects/{PRJ}/pnl/trend")
        assert round(sum(m["revenue"] for m in trend["months"]), 2) == 10000.0   # was 20 000
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        assert fin["operating"]["invoiced_revenue"] == 10000.0        # was 20 000
        assert fin["cash"]["invoices"]["invoiced"] == 12000.0         # was 24 000
        assert fin["cash"]["cash_in"] == 12000.0                      # money, unchanged
        assert (await _central())["total_revenue"] == 10000.0         # was 20 000
        assert (await _get(c, f"/api/project-net-profit/{PRJ}"))["revenue"]["billed"] == 10000.0
        assert (await _get(c, f"/api/project-profit/{PRJ}"))["revenue"]["billed"] == 10000.0
        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        assert sum(p["billed"] for p in period["periods"]) == 10000.0
        cve = await _get(c, f"/api/cash-vs-earned/{PRJ}")
        assert cve["billed_revenue"] == 10000.0
    run(monkeypatch, backend, mode, scenario)


def test_05_proforma_of_other_tenant_and_plain_invoice_unchanged(monkeypatch, backend, mode):
    async def scenario(c, op):
        await _issued(op, subtotal=4000.0, kind="Invoice", status="Sent")
        await _issued(op, subtotal=4000.0, kind="Proforma", status="Sent", org=ORG_B)
        # a pre-kind invoice (no ``kind`` stored) is an Invoice
        inv = await _issued(op, subtotal=1000.0, kind="Invoice", status="Sent")
        await op.invoices.update_one({"id": inv}, {"$unset": {"kind": ""}})
        pnl = await _pnl()
        # FIX-PNL-02 (Р89): nothing was received, so the revenue is 0; the 5 000 € are
        # "фактурирано" (it asserted total_revenue == 5000 when revenue was invoiced)
        assert pnl["revenue"]["invoiced_net"] == 5000.0
        assert pnl["revenue"]["total_revenue"] == 0.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════ PARI-07 (без ДДС on both sides)
def test_06_operating_result_is_without_vat(monkeypatch, backend, mode):
    """Invoice 10 000 € + 2 000 € VAT, paid 12 000 €; direct costs 9 000 €.
    de720f94: operating result 3 000 € (25 %) → 1 000 € (10 %)."""
    async def scenario(c, op):
        await _issued(op, subtotal=10000.0, status="Paid", paid=12000.0)
        await _supplier_invoice(op, value=9000.0, category="Materials")
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        op_r = fin["operating"]
        assert op_r["earned_revenue"] == 10000.0                      # was 12 000
        assert op_r["earned_revenue_gross"] == 12000.0
        assert op_r["operating_cost"] == 9000.0
        assert op_r["operating_result"] == 1000.0                     # was 3 000
        assert op_r["operating_margin_pct"] == 10.0                   # was 25.0
        assert fin["cash"]["cash_in"] == 12000.0                      # cash stays with VAT
    run(monkeypatch, backend, mode, scenario)


def test_07_partial_payment_net_share(monkeypatch, backend, mode):
    """Paid 6 000 € of 12 000 € (10 000 + 20 %) → 5 000 € received without VAT."""
    async def scenario(c, op):
        await _issued(op, subtotal=10000.0, status="PartiallyPaid", paid=6000.0)
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        assert fin["operating"]["earned_revenue"] == 5000.0           # was 6 000
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════ PARI-04 („Други“ on an invoice)
async def _other_expense(c, amount):
    r = await c.post("/api/finance/other-expense", headers=hdr("acct-a"), json={
        "project_id": PRJ, "amount": amount, "method": "Cash"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _allocate(c, pid, inv_id, amount):
    r = await c.post(f"/api/finance/payments/{pid}/allocate", headers=hdr("acct-a"),
                     json={"allocations": [{"invoice_id": inv_id, "amount": amount}]})
    assert r.status_code == 200, r.text
    return r.json()["allocations"][0]["id"]


def test_08_other_payment_allocated_to_supplier_invoice_counts_once(monkeypatch, backend, mode):
    """Иван купува плочки за 500 € в брой („Други“ 500 €); after that the
    invoice for the same tiles is entered and its line allocated to the
    project; the „Други“ payment is allocated to it. de720f94: 1 000 € → 500 €."""
    async def scenario(c, op):
        pid = await _other_expense(c, 500.0)
        assert (await _pnl())["expense"]["other_cost"] == 500.0
        inv = await _supplier_invoice(op, value=500.0, category="Materials")
        before = await _pnl()
        assert before["expense"]["total_expense"] == 1000.0           # both, not yet linked
        await _allocate(c, pid, inv, 500.0)
        pnl = await _pnl()
        assert pnl["expense"]["other_cost"] == 0.0                    # was 500
        assert pnl["expense"]["other_cost_on_invoices"] == 500.0
        assert pnl["expense"]["material_cost"] == 500.0
        assert pnl["expense"]["total_expense"] == 500.0               # was 1 000
        assert (await op.invoices.find_one({"id": inv}))["status"] == "Paid"
    run(monkeypatch, backend, mode, scenario)


def test_09_partial_allocation_and_cancelled_allocation(monkeypatch, backend, mode):
    """Correction path: 300 of the 500 € allocated → 200 € stays „Други“.
    Cancelling the allocation (PAY-01: nothing deleted) → the payment is reversed
    by the existing rule; only the invoice's 500 € remain, never 0, never 1 000."""
    async def scenario(c, op):
        pid = await _other_expense(c, 500.0)
        inv = await _supplier_invoice(op, value=500.0, category="Materials")
        alloc = await _allocate(c, pid, inv, 300.0)
        pnl = await _pnl()
        assert pnl["expense"]["other_cost"] == 200.0
        assert pnl["expense"]["total_expense"] == 700.0
        r = await c.request("DELETE", f"/api/finance/invoices/{inv}/payments/{alloc}",
                            json={"reason": "грешна фактура"}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        assert await op.payment_allocations.count_documents({"id": alloc}) == 1   # kept
        pnl = await _pnl()
        assert pnl["expense"]["total_expense"] == 500.0
    run(monkeypatch, backend, mode, scenario)


def test_10_other_payment_unallocated_and_issued_side_unchanged(monkeypatch, backend, mode):
    """Forbidden / unchanged: a „Други“ payment with no allocation counts in
    full; another tenant's allocation of a same-id payment changes nothing."""
    async def scenario(c, op):
        pid = await _other_expense(c, 250.0)
        await op.payment_allocations.insert_one({
            "id": "foreign", "org_id": ORG_B, "payment_id": pid, "invoice_id": "x",
            "amount_allocated": 250.0})
        await op.invoices.insert_one({"id": "x", "org_id": ORG_B, "direction": "Received",
                                      "status": "Sent", "total": 250.0})
        assert (await _pnl())["expense"]["other_cost"] == 250.0
    run(monkeypatch, backend, mode, scenario)
