"""
FIX-PNL-02 — "приход" = the money received, once, in the month of the payment.

Finding PARI-08 (docs/audit/FULL_CODE_AUDIT_2026-11-14/PARI.md): „Печалба по месеци“
took, for EACH month, the acts of the month or else its invoices — an act of 28 March
and its invoice of 3 April gave 15 000 € in March AND 15 000 € in April.

Rules (Krum, docs/architecture/RECOVERY_EXECUTION_PROPOSAL_2026-10-17.md):
  Р86  „Приход“ = only the payments received on issued documents; issued but unpaid is
       „фактурирано, чака плащане“; a proforma alone is not revenue.
  Р89  everywhere it says „приход“ (project report, „Печалба по обект“, „Пари срещу
       заработено“, „Печалба по месеци“) the revenue is only what was received; the
       columns are „фактурирано“ and „получено“.
  Р90  a paid advance on a proforma is revenue; a credit-note refund reduces revenue.
  FLOW-006 one Payment ledger; amounts without VAT in the P&L (paid × subtotal / total,
  as FIX-PNL-01 / PARI-07).

Harness: FIX-PNL-01 / PAY-01 (HTTP finance router + the P&L routers, PERMISSION_SERVICE_MODE
off / shadow / enforce) on mongomock and, with W0_03_REAL_MONGO_URL (a disposable LOCAL
MongoDB), on a real replica set. Databases are dropped afterwards.

    W0_03_REAL_MONGO_URL=... PYTHONPATH=. pytest \\
        tests/test_fix_pnl_02_revenue_received.py -q --noconftest -p no:cacheprovider
"""
import uuid

from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    ORG_A, ORG_B, backend, hdr, mode,
)
from tests.test_fix_pnl_01_double_count import PRJ, STAMP, _get, run

BANK_A, BANK_B = "acc-bank-a", "acc-bank-b"


# ─────────────────────────────────────────────────────────────── seed helpers
async def _issued(op, *, subtotal, issue_date, kind="Invoice", vat_pct=20, org=ORG_A,
                  project=PRJ):
    """An issued (Sent) document of the project, nothing paid yet."""
    inv_id = "iinv-" + uuid.uuid4().hex[:8]
    vat = round(subtotal * vat_pct / 100, 2)
    await op.invoices.insert_one({
        "id": inv_id, "org_id": org, "invoice_no": "I-" + inv_id, "direction": "Issued",
        "kind": kind, "status": "Sent", "issue_date": issue_date, "due_date": "2099-12-31",
        "currency": "EUR", "lines": [], "subtotal": subtotal, "vat_percent": vat_pct,
        "vat_amount": vat, "total": subtotal + vat, "paid_amount": 0,
        "remaining_amount": subtotal + vat, "counterparty_name": "Клиент",
        "project_id": project, "created_at": STAMP})
    return inv_id


async def _act(op, *, subtotal, act_date, org=ORG_A, project=PRJ):
    """An accepted client act (актувано) — never revenue by itself (Р89)."""
    await op.client_acts.insert_one({
        "id": "act-" + uuid.uuid4().hex[:8], "org_id": org, "project_id": project,
        "status": "Accepted", "act_date": act_date, "subtotal": subtotal,
        "total": subtotal * 1.2, "created_at": STAMP})


async def _quick_pay(c, inv, amount, date, who="acct-a", account=BANK_A):
    """The finance module's own quick-pay (payment + allocation in the ledger)."""
    r = await c.post(f"/api/finance/invoices/{inv}/payments", headers=hdr(who), json={
        "amount": amount, "method": "BankTransfer", "account_id": account, "date": date})
    assert r.status_code == 201, r.text
    return r.json()


def _month(period, pk):
    rows = [p for p in period["periods"] if p["period"] == pk]
    return rows[0] if rows else None


def _revenue_by_month(period):
    """{month: revenue} of /profit-by-period (base 6b04b568 has no ``revenue`` field:
    its revenue was ``earned`` else ``billed`` of the month — PARI-08)."""
    return {p["period"]: p["revenue"] for p in period["periods"]}


async def _all_revenue_views(c):
    pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
    fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
    net = await _get(c, f"/api/project-net-profit/{PRJ}")
    prof = await _get(c, f"/api/project-profit/{PRJ}")
    cve = await _get(c, f"/api/cash-vs-earned/{PRJ}")
    period = await _get(c, f"/api/profit-by-period/{PRJ}")
    return pnl, fin, net, prof, cve, period


# ═══════════════════════════════════════════ PARI-08: the March / April example
def test_01_act_march_invoice_april_paid_april_is_revenue_once_in_april(
        monkeypatch, backend, mode):
    """Act 15 000 € accepted 28.03, invoice 15 000 € + 20 % VAT issued 03.04, paid
    18 000 € on 20.04. 6b04b568: March 15 000 € (act) + April 15 000 € (invoice) =
    30 000 € revenue. Now: 15 000 € in April only; March shows the act as "актувано",
    April the invoice as "фактурирано"."""
    async def scenario(c, op):
        await _act(op, subtotal=15000.0, act_date="2026-03-28")
        inv = await _issued(op, subtotal=15000.0, issue_date="2026-04-03")

        # issued, not paid: no revenue anywhere; 15 000 € "фактурирано, чака плащане"
        pnl, fin, net, prof, cve, period = await _all_revenue_views(c)
        assert pnl["revenue"]["total_revenue"] == 0.0                # was 15 000 (invoiced)
        assert pnl["revenue"]["invoiced_net"] == 15000.0
        assert pnl["revenue"]["awaiting_payment_net"] == 15000.0
        assert prof["revenue"]["billed"] == 15000.0 and prof["revenue"]["collected"] == 0.0
        assert prof["profit"]["revenue_basis"] == "received"         # was "earned"
        assert prof["profit"]["gross_profit"] == 0.0                 # was 15 000
        assert net["revenue"]["basis"] == "received"
        assert net["profit"]["gross_profit"] is None                 # was 15 000 (earned)
        assert fin["operating"]["earned_revenue"] == 0.0
        assert fin["cash"]["invoices"]["unpaid"] == 18000.0
        assert sum(_revenue_by_month(period).values()) == 0.0

        await _quick_pay(c, inv, 18000.0, "2026-04-20")
        pnl, fin, net, prof, cve, period = await _all_revenue_views(c)
        rev = _revenue_by_month(period)
        assert rev == {"2026-03": 0.0, "2026-04": 15000.0}            # was 15 000 + 15 000
        assert sum(p["gross_profit"] for p in period["periods"]) == 15000.0   # was 30 000
        march, april = _month(period, "2026-03"), _month(period, "2026-04")
        assert (march["earned"], march["billed"], march["collected"]) == (15000.0, 0.0, 0.0)
        assert (april["earned"], april["billed"], april["collected"]) == (0.0, 15000.0, 15000.0)
        assert period["revenue_basis"] == "received_payments_net"
        assert period["labels"]["billed"].startswith("Фактурирано")
        assert period["labels"]["collected"].startswith("Получено")
        # one figure in every view that says "приход"
        assert pnl["revenue"]["total_revenue"] == 15000.0
        assert pnl["revenue"]["paid_total"] == 18000.0               # cash, с ДДС
        assert pnl["revenue"]["awaiting_payment_net"] == 0.0
        assert fin["operating"]["earned_revenue"] == 15000.0
        assert fin["cash"]["cash_in"] == 18000.0
        assert fin["cash"]["invoices"]["unpaid"] == 0.0
        assert prof["revenue"]["collected"] == 15000.0
        assert prof["profit"]["gross_profit"] == 15000.0
        assert net["revenue"]["collected"] == 15000.0
        assert net["profit"]["gross_profit"] == 15000.0
        assert cve["received_revenue"] == 15000.0                    # без ДДС
        assert cve["collected_cash"] == 18000.0                      # с ДДС
        assert cve["gaps"]["collected_vs_earned"] == 0.0             # was 3 000 (VAT mixed in)
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ partial payments in two months
def test_02_partial_payments_in_two_months(monkeypatch, backend, mode):
    """Invoice 10 000 € + 20 % (12 000 €) issued 05.05; 6 000 € paid 20.05 and 6 000 €
    on 10.06. 6b04b568: May 10 000 € (billed, issue month), June nothing. Now May 5 000 €,
    June 5 000 € (без ДДС), and between the two payments 5 000 € "чака плащане"."""
    async def scenario(c, op):
        inv = await _issued(op, subtotal=10000.0, issue_date="2026-05-05")
        await _quick_pay(c, inv, 6000.0, "2026-05-20")
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["total_revenue"] == 5000.0             # was 10 000
        assert pnl["revenue"]["awaiting_payment_net"] == 5000.0
        assert pnl["revenue"]["awaiting_payment_gross"] == 6000.0
        june = await _quick_pay(c, inv, 6000.0, "2026-06-10")
        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        assert _revenue_by_month(period) == {"2026-05": 5000.0, "2026-06": 5000.0}
        assert _month(period, "2026-05")["billed"] == 10000.0
        assert _month(period, "2026-06")["billed"] == 0.0
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["total_revenue"] == 10000.0
        assert pnl["revenue"]["awaiting_payment_net"] == 0.0
        # correction: the June allocation is cancelled, its payment reversed (PAY-01, nothing
        # deleted) — a reversed payment is not money received, June goes back to 0
        r = await c.request("DELETE", f"/api/finance/invoices/{inv}/payments/{june['allocation_id']}",
                            json={"reason": "грешно въведено"}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        assert _revenue_by_month(period).get("2026-06", 0.0) == 0.0
        assert (await _get(c, f"/api/projects/{PRJ}/pnl"))["revenue"]["total_revenue"] == 5000.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р90 (a): a paid proforma advance
def test_03_paid_proforma_advance_is_revenue_once(monkeypatch, backend, mode):
    """Proforma 5 000 € + 20 % issued 10.01, paid 6 000 € on 15.01 → January 5 000 €
    (Р90). Final invoice 10 000 € + 20 % issued 02.02 (the whole job); the client pays
    the rest, 6 000 €, on 12.03 against it. Revenue: January 5 000 + March 5 000 =
    10 000 € — the job once. The advance cannot be allocated to the final invoice a
    second time (the ledger refuses), so it is never counted again.
    6b04b568: January nothing, February 10 000 € (billed); /pnl 10 000 € invoiced
    already in February, before any money for it."""
    async def scenario(c, op):
        prof = await _issued(op, subtotal=5000.0, kind="Proforma", issue_date="2026-01-10")
        unpaid = await _issued(op, subtotal=700.0, kind="Proforma", issue_date="2026-01-11")
        paid = await _quick_pay(c, prof, 6000.0, "2026-01-15")
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["total_revenue"] == 5000.0             # was 0
        assert pnl["revenue"]["advance_net"] == 5000.0
        assert pnl["revenue"]["invoiced_net"] == 0.0                 # a proforma is not invoiced
        assert pnl["revenue"]["awaiting_payment_net"] == 0.0         # an unpaid proforma: nothing

        final = await _issued(op, subtotal=10000.0, issue_date="2026-02-02")
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["total_revenue"] == 5000.0             # was 10 000 (invoiced)
        # FIX-INV-01: "чака плащане" is per invoice — the advance lowers the final invoice
        # only once it is offset against it (a recorded action); until then the final
        # invoice is due in full and the advance is "неприхванат" (was: 6 000 / 5 000,
        # the advance netted project-wide)
        assert pnl["revenue"]["awaiting_payment_gross"] == 12000.0
        assert pnl["revenue"]["awaiting_payment_net"] == 10000.0
        assert pnl["revenue"]["advance_unoffset_gross"] == 6000.0
        r = await c.post(f"/api/finance/invoices/{final}/advance-offsets", headers=hdr("acct-a"),
                         json={"proforma_id": prof, "amount": 6000.0})
        assert r.status_code == 201, r.text
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        # what the client still owes: 12 000 − the 6 000 € advance offset against it
        assert pnl["revenue"]["awaiting_payment_gross"] == 6000.0
        assert pnl["revenue"]["awaiting_payment_net"] == 5000.0
        assert pnl["revenue"]["total_revenue"] == 5000.0             # the offset adds nothing

        # "not again": the advance's payment cannot pay the final invoice a second time
        r = await c.post(f"/api/finance/payments/{paid['payment_id']}/allocate",
                         headers=hdr("acct-a"),
                         json={"allocations": [{"invoice_id": final, "amount": 6000.0}]})
        assert r.status_code == 400, r.text
        await _quick_pay(c, final, 6000.0, "2026-03-12")

        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        assert _revenue_by_month(period) == {"2026-01": 5000.0, "2026-02": 0.0,
                                             "2026-03": 5000.0}
        assert _month(period, "2026-02")["billed"] == 10000.0
        pnl, fin, net, prof_v, cve, _ = await _all_revenue_views(c)
        assert pnl["revenue"]["total_revenue"] == 10000.0
        assert pnl["revenue"]["awaiting_payment_net"] == 0.0
        assert fin["operating"]["earned_revenue"] == 10000.0
        assert prof_v["revenue"]["collected"] == 10000.0
        assert net["revenue"]["collected"] == 10000.0
        assert cve["received_revenue"] == 10000.0
        assert unpaid  # the unpaid proforma never became revenue (see the first block)
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р90 (b): a credit-note refund
async def _refund_on_credit_note(c, op, cn, amount, date):
    """Money paid back to the client on a credit note: an Outflow in the ledger allocated
    to the credit note. On 6b04b568 the finance API has no refund path (allocate refuses
    an Outflow on an Issued document; quick-pay writes an Inflow) — INV-CN-01 #84 brings
    one. The payment row is written by the API, the allocation as finance writes it."""
    r = await c.post("/api/finance/payments", headers=hdr("acct-a"), json={
        "direction": "Outflow", "amount": amount, "date": date, "method": "BankTransfer",
        "account_id": BANK_A, "counterparty_name": "Клиент"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    await op.payment_allocations.insert_one({
        "id": "alloc-cn-" + pid, "org_id": ORG_A, "payment_id": pid, "invoice_id": cn,
        "amount_allocated": amount, "allocated_at": STAMP})
    return pid


def test_04_credit_note_refund_reduces_revenue_in_its_month(monkeypatch, backend, mode):
    """Invoice 10 000 € + 20 %, paid 12 000 € on 10.07. Credit note 1 000 € + 20 %
    issued 01.08, 1 200 € paid back on 15.08. Revenue: July 10 000 €, August −1 000 €,
    total 9 000 €; "фактурирано" 10 000 − 1 000 = 9 000 €. 6b04b568: the credit note
    ADDED 1 000 € to the invoiced revenue (11 000 €) and the refund changed nothing."""
    async def scenario(c, op):
        inv = await _issued(op, subtotal=10000.0, issue_date="2026-07-01")
        await _quick_pay(c, inv, 12000.0, "2026-07-10")
        cn = await _issued(op, subtotal=1000.0, kind="CreditNote", issue_date="2026-08-01")
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["invoiced_net"] == 9000.0               # was 11 000
        assert pnl["revenue"]["total_revenue"] == 10000.0             # not yet paid back
        await _refund_on_credit_note(c, op, cn, 1200.0, "2026-08-15")
        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        assert _revenue_by_month(period) == {"2026-07": 10000.0, "2026-08": -1000.0}
        assert _month(period, "2026-08")["billed"] == -1000.0
        pnl, fin, net, prof, cve, _ = await _all_revenue_views(c)
        assert pnl["revenue"]["total_revenue"] == 9000.0              # was 11 000
        assert pnl["revenue"]["refunded_net"] == 1000.0
        assert pnl["revenue"]["paid_total"] == 10800.0                # cash: 12 000 − 1 200
        assert fin["operating"]["earned_revenue"] == 9000.0
        assert fin["cash"]["cash_in"] == 10800.0
        assert prof["revenue"]["collected"] == 9000.0
        assert prof["revenue"]["billed"] == 9000.0
        assert net["revenue"]["collected"] == 9000.0
        assert cve["received_revenue"] == 9000.0
        assert pnl["revenue"]["awaiting_payment_net"] == 0.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ forbidden / isolation
def test_05_tenant_isolation_and_documents_that_are_not_revenue(monkeypatch, backend, mode):
    """ORG_B's invoice and payment on a project with the SAME id are never ORG_A's
    revenue; a Draft or Cancelled document, an unallocated payment and a direction
    that does not fit the document are not money received; nothing is written."""
    async def scenario(c, op):
        inv_a = await _issued(op, subtotal=1000.0, issue_date="2026-09-01")
        inv_b = await _issued(op, subtotal=50000.0, issue_date="2026-09-01", org=ORG_B)
        await _quick_pay(c, inv_a, 1200.0, "2026-09-05")
        await _quick_pay(c, inv_b, 60000.0, "2026-09-05", who="admin-b", account=BANK_B)
        draft = await _issued(op, subtotal=3000.0, issue_date="2026-09-02")
        await op.invoices.update_one({"id": draft}, {"$set": {"status": "Draft"}})
        # an Inflow pushed onto a credit note (the wrong direction) is not revenue
        cn = await _issued(op, subtotal=100.0, kind="CreditNote", issue_date="2026-09-03")
        r = await c.post("/api/finance/payments", headers=hdr("acct-a"), json={
            "direction": "Inflow", "amount": 120.0, "date": "2026-09-06",
            "method": "BankTransfer", "account_id": BANK_A, "counterparty_name": "X"})
        assert r.status_code == 201, r.text
        await op.payment_allocations.insert_one({
            "id": "alloc-wrong", "org_id": ORG_A, "payment_id": r.json()["id"],
            "invoice_id": cn, "amount_allocated": 120.0})
        # an Inflow with no allocation (documentless) is not revenue of the project (Р86)
        r = await c.post("/api/finance/payments", headers=hdr("acct-a"), json={
            "direction": "Inflow", "amount": 999.0, "date": "2026-09-07",
            "method": "BankTransfer", "account_id": BANK_A, "counterparty_name": "Y"})
        assert r.status_code == 201, r.text
        before = await op.invoices.find({}, {"_id": 0}).sort("id", 1).to_list(100)

        pnl, fin, net, prof, cve, period = await _all_revenue_views(c)
        assert pnl["revenue"]["total_revenue"] == 1000.0
        assert pnl["revenue"]["invoiced_net"] == 900.0               # 1 000 − the 100 € note
        assert fin["operating"]["earned_revenue"] == 1000.0
        assert prof["revenue"]["collected"] == 1000.0
        assert net["revenue"]["collected"] == 1000.0
        assert cve["received_revenue"] == 1000.0
        assert _revenue_by_month(period) == {"2026-09": 1000.0}
        from app.services.revenue_documents import received_revenue
        from app.tenancy.data_access import TenantData
        rec_a = await received_revenue(TenantData.for_resolved_org(op, ORG_A), ORG_A, [PRJ])
        rec_b = await received_revenue(TenantData.for_resolved_org(op, ORG_B), ORG_B, [PRJ])
        assert rec_a["ignored_allocations"] == 1
        assert rec_b["received_net"] == 50000.0
        # ORG_B's own view of the same project id sees only its own money
        pnl_b = await _get(c, f"/api/projects/{PRJ}/pnl", who="admin-b")
        assert pnl_b["revenue"]["total_revenue"] == 50000.0
        # read time only: no document changed by the readers
        assert await op.invoices.find({}, {"_id": 0}).sort("id", 1).to_list(100) == before
    run(monkeypatch, backend, mode, scenario)
