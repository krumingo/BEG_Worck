"""
PR 3 (Р129) — the two places where FIX-PNL / FIX-MAT / FIX-WH-02 meet PR 2 or each other.

1. „Пари срещу заработено" (``/cash-vs-earned``, FIX-PNL-02 cash position) reads the
   subcontractor cash out through the ONE reader ``subcontract_cost.subcontractor_cash_out``
   — the reader PR 2 (AUDIT-2, Р131) fixed: a partly reversed advance counts its
   ``kept_amount`` (1000 given, 600 back → 400), a full reversal counts 0. Before PR 3 the
   route read ``status == "completed"`` only, so the 400 € really paid disappeared and
   the two screens showed two numbers.

2. A site receipt is linked only to a line of an OFFICIALLY entered supplier invoice
   (Р99 / FIX-MAT-02 with Р128 / Р130 / FIX-WH-02). A Draft invoice is not cost yet: a link
   to it would close „чака цена от документ" at 0 €. Refused 422 INVOICE_NOT_OFFICIAL,
   nothing written, the signal stays open; once the invoice is entered the link works.

Harnesses: FIX-PNL-01 / PAY-01 (HTTP, PERMISSION_SERVICE_MODE off / shadow / enforce) and
the FIX-WH-02 canonical warehouse fixture (real replica set with
W0_03_REAL_MONGO_URL / WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO).
"""
import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    ORG_A, ORG_B, backend, mode,
)
from tests.test_fix_pnl_01_double_count import DAY, PRJ, _get, run
from tests.test_fix_wh_02_receipt_invoice_match import (
    LINE, OFFICE, _key, _line, _prepare, _r126, _site_receipt,
)
from tests.test_warehouse_canonical_c25_cost_at_accept_transit import _Run

pytest_plugins = ["tests.warehouse_canonical_conftest"]


async def _sub_payment(op, *, amount, status, kept=None, kind="advance", org=ORG_A,
                       project=PRJ, sid=None):
    row = {"id": sid or "sp-%s-%s-%s" % (org, status, amount), "org_id": org,
           "project_id": project, "package_id": "pkg-pr3", "kind": kind,
           "status": status, "amount": amount, "date": DAY}
    if kept is not None:
        row.update(reversed_amount=round(amount - kept, 2), kept_amount=kept)
    await op.subcontractor_payments.insert_one(row)


# ═══════════════════════ 1. cash-vs-earned reads PR 2's partial reversal ═══════════════════════
def test_cash_vs_earned_counts_kept_part_of_partly_reversed_advance(monkeypatch, backend, mode):
    """Ordinary payment 500 € (completed); advance 1 000 €, 400 € deducted, 600 € reversed
    (Р131: reversed, kept 400); advance 300 € fully reversed (kept 0); a legacy reversed
    row without ``kept_amount``; another tenant's 9 999 €. Paid out = 500 + 400 = 900 €,
    the same on /cash-vs-earned and /financial-results."""
    async def scenario(c, op):
        await _sub_payment(op, amount=500.0, status="completed", kind="payment")
        await _sub_payment(op, amount=1000.0, status="reversed", kept=400.0)
        await _sub_payment(op, amount=300.0, status="reversed", kept=0.0)
        await _sub_payment(op, amount=250.0, status="reversed", sid="sp-legacy")
        await _sub_payment(op, amount=9999.0, status="completed", org=ORG_B)
        await _sub_payment(op, amount=777.0, status="completed", project="prj-other")

        cve = await _get(c, f"/api/cash-vs-earned/{PRJ}")
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        assert cve["costs_paid_cash"] == 900.0           # was 500 (the kept 400 € lost)
        assert cve["cash_position"] == -900.0            # nothing received yet
        assert fin["cash"]["breakdown"]["paid_subcontractors"] == 900.0
    run(monkeypatch, backend, mode, scenario)


def test_forbidden_cash_vs_earned_other_tenant_and_full_reversal_count_zero(
        monkeypatch, backend, mode):
    """Only rows that are not money of this project: 0 €."""
    async def scenario(c, op):
        await _sub_payment(op, amount=300.0, status="reversed", kept=0.0)
        await _sub_payment(op, amount=9999.0, status="completed", org=ORG_B)
        await _sub_payment(op, amount=1000.0, status="reversed", kept=400.0, org=ORG_B)
        cve = await _get(c, f"/api/cash-vs-earned/{PRJ}")
        assert cve["costs_paid_cash"] == 0.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════ 2. Р99 × Р130: no link to a Draft invoice line ═══════════════════════
async def test_site_receipt_link_to_draft_invoice_line_is_refused_then_allowed_when_official(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run_ = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run_)
    await _line(db)
    await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {"status": "Draft"}})

    cost = await run_.cost()
    assert cost["total_cost"] == 0                        # Р99: a Draft is no cost
    assert cost["site_receipts"][0]["status"] == "pending"

    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                      {"kind": "invoice_line", "invoice_line_id": LINE})
    assert exc.value.status_code == 422
    assert exc.value.detail["error_code"] == "INVOICE_NOT_OFFICIAL"
    assert await db.site_receipt_resolutions.count_documents({}) == 0
    assert await db.audit_events.count_documents(
        {"action": "material.site_receipt.resolve"}) == 0
    cost = await run_.cost()
    assert cost["total_cost"] == 0
    assert cost["site_receipts"][0]["status"] == "pending"   # Р130: the signal stays open

    # entered officially → the link is allowed, the cost is the invoice, once
    await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {"status": "Sent"}})
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                  {"kind": "invoice_line", "invoice_line_id": LINE})
    cost = await run_.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["site_receipts"][0]["status"] == "resolved_invoice_line"


async def test_forbidden_site_receipt_link_to_line_without_invoice_is_refused(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A line whose invoice is missing in the tenant (a deleted Draft's leftover) is not
    officially entered either (Р99's positive set)."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run_ = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run_)
    await _line(db)
    await db.invoices.delete_one({"id": "inv-wh02"})
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                      {"kind": "invoice_line", "invoice_line_id": LINE})
    assert exc.value.status_code == 422
    assert exc.value.detail["error_code"] == "INVOICE_NOT_OFFICIAL"
    assert await db.site_receipt_resolutions.count_documents({}) == 0
