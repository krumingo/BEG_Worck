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


# ═══════════ 3. AUDIT-2 blocker: a link to a line whose invoice is no longer official ═══════════
# Р130 „the signal stays open until a document is attached" + Р99 „Draft / Cancelled are
# no cost" + CLAUDE §7: a receipt linked to an invoice line whose invoice is later cancelled
# (or a Draft that is deleted) is OPEN again — „нужно е ново решение" — and is re-resolved
# through a correction. Invoice cancel / delete are NOT blocked.
NEW_LINE = "il-wh02-new"


def _owner():
    from tests.test_fix_wh_02_receipt_invoice_match import OWNER
    return OWNER


async def _finance(monkeypatch, db):
    from app.routes import finance
    from app.utils import audit as legacy_audit
    monkeypatch.setattr(finance, "db", db)
    monkeypatch.setattr(legacy_audit, "db", db)
    # the invoice the WH-02 helper made carries only the fields the cost reads
    await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {
        "invoice_no": "R-WH02", "total": 613.44, "subtotal": 511.20, "kind": "Invoice"}})
    return finance


async def _new_official_line(db, value=511.20):
    from tests.test_fix_wh_02_receipt_invoice_match import T
    from tests.test_fix_wh_02_receipt_invoice_match import PROJECT
    await db.invoices.insert_one({"id": "inv-wh02-new", "org_id": T, "direction": "Received",
                                  "kind": "Invoice", "status": "Sent", "lines": []})
    await db.invoice_lines.insert_one({
        "id": NEW_LINE, "org_id": T, "invoice_id": "inv-wh02-new", "line_no": 1,
        "description": "Лепило", "unit": "bag", "qty": 40, "unit_price": value / 40,
        "line_total_ex_vat": value, "vat_amount": round(value * 0.2, 2),
        "cost_category": "Materials", "created_at": "2026-11-21T10:00:00+00:00",
        "allocations": [{"type": "project", "ref_id": PROJECT, "qty": 40}]})


def _state(cost):
    [s] = cost["site_receipts"]
    return s


async def _assert_reopened(run_, rec, stale_line):
    from app.services.site_receipt_match import RE_RESOLVE_NOT_OFFICIAL_LABEL
    cost = await run_.cost()
    assert cost["total_cost"] == 0                            # Р99: no cost from it
    s = _state(cost)
    assert s["status"] == "pending" and s["needs_re_resolution"] is True
    assert s["status_label"] == RE_RESOLVE_NOT_OFFICIAL_LABEL
    assert s["stale_invoice_line_id"] == stale_line
    inbox = await _r126().office_inbox(run_.tenant_data, run_.tenant_data.org_id)
    assert [e["movement_id"] for e in inbox["receipts"]] == [rec.movement_id]


async def test_resolution_link_then_invoice_cancelled_reopens_then_correction_counts_once(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run_ = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run_)
    await _line(db)
    first = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                          {"kind": "invoice_line", "invoice_line_id": LINE})
    assert (await run_.cost())["total_cost"] == pytest.approx(511.20)
    assert _state(await run_.cost())["status"] == "resolved_invoice_line"

    finance = await _finance(monkeypatch, db)
    await finance.cancel_invoice("inv-wh02", user=_owner())      # not blocked
    assert (await db.invoices.find_one({"id": "inv-wh02"}))["status"] == "Cancelled"
    await _assert_reopened(run_, rec, LINE)

    # forbidden: a new decision without a correction / a correction without reason
    await _new_official_line(db)
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                      {"kind": "invoice_line", "invoice_line_id": NEW_LINE})
    assert exc.value.status_code == 409
    assert exc.value.detail["error_code"] == "RECEIPT_ALREADY_RESOLVED"
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
            "kind": "invoice_line", "invoice_line_id": NEW_LINE,
            "corrects_resolution_id": first["resolution"]["id"]})
    assert exc.value.status_code == 400
    # a re-link to the cancelled line is refused
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
            "kind": "invoice_line", "invoice_line_id": LINE, "reason": "отново",
            "corrects_resolution_id": first["resolution"]["id"]})
    assert exc.value.detail["error_code"] == "INVOICE_CANCELLED"

    # the correction to the new official line: the cost is that line, once
    cost = await run_.cost()
    assert cost["total_cost"] == pytest.approx(511.20)            # the new line itself
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
        "kind": "invoice_line", "invoice_line_id": NEW_LINE, "reason": "фактурата е анулирана",
        "corrects_resolution_id": first["resolution"]["id"]})
    cost = await run_.cost()
    assert cost["total_cost"] == pytest.approx(511.20)            # once, not 1 022,40
    assert _state(cost)["status"] == "resolved_invoice_line"
    assert (await _r126().office_inbox(run_.tenant_data, run_.tenant_data.org_id))["receipts"] == []
    assert await db.audit_events.count_documents({"action": "material.site_receipt.resolve"}) == 2


async def test_legacy_link_to_draft_then_draft_deleted_reopens(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A link written before PR 3 to a line of a Draft invoice; the Draft is deleted
    (not blocked) → the receipt is open again; the new official line closes it."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run_ = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run_)
    await _line(db)
    first = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                          {"kind": "invoice_line", "invoice_line_id": LINE})
    await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {"status": "Draft"}})  # legacy
    await _assert_reopened(run_, rec, LINE)                    # a Draft is no document yet
    finance = await _finance(monkeypatch, db)
    await finance.delete_invoice("inv-wh02", user=_owner())      # not blocked
    assert await db.invoices.count_documents({"id": "inv-wh02"}) == 0
    await _assert_reopened(run_, rec, LINE)
    await _new_official_line(db)
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
        "kind": "invoice_line", "invoice_line_id": NEW_LINE, "reason": "черновата е изтрита",
        "corrects_resolution_id": first["resolution"]["id"]})
    cost = await run_.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert _state(cost)["status"] == "resolved_invoice_line"


async def test_ledger_linked_receipt_then_invoice_cancelled_reopens_then_resolved(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A site receipt that named the line at entry (the ledger link); the invoice is
    cancelled → open again (it was never in the inbox before); the office decides on
    it (no earlier decision → a first decision), the cost is the new line once."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run_ = _Run(client, allow_always_gate, db)
    await _line(db)
    rec = await _site_receipt(run_, invoice_line_id=LINE)
    cost = await run_.cost()
    assert cost["total_cost"] == pytest.approx(511.20) and cost["site_receipts"] == []
    finance = await _finance(monkeypatch, db)
    await finance.cancel_invoice("inv-wh02", user=_owner())
    await _assert_reopened(run_, rec, LINE)
    await _new_official_line(db)
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                  {"kind": "invoice_line", "invoice_line_id": NEW_LINE})
    cost = await run_.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert _state(cost)["status"] == "resolved_invoice_line"
    # the ledger row itself is unchanged (append-only)
    row = await db.warehouse_transactions.find_one({"movement_id": rec.movement_id})
    assert row["invoice_line_id"] == LINE


@pytest.mark.parametrize("status", ["Draft", "Cancelled", None])
async def test_forbidden_ledger_link_to_a_line_of_a_not_official_invoice(
        canonical_mongo_db, allow_always_gate, monkeypatch, status):
    """receive_from_supplier_to_project naming a line of a Draft / Cancelled / missing
    invoice → 422 INVOICE_NOT_OFFICIAL, nothing written (consistent with 9f60b516)."""
    from app.routes.warehouse_canonical import _render_error
    from app.services.warehouse_movements.errors import InvoiceNotOfficialError
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run_ = _Run(client, allow_always_gate, db)
    await _line(db)
    if status:
        await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {"status": status}})
    else:
        await db.invoices.delete_one({"id": "inv-wh02"})
    before = await db.warehouse_transactions.count_documents({})
    with pytest.raises(InvoiceNotOfficialError) as exc:
        await _site_receipt(run_, invoice_line_id=LINE)
    assert exc.value.error_code == "INVOICE_NOT_OFFICIAL"
    assert _render_error(exc.value).status_code == 422
    assert await db.warehouse_transactions.count_documents({}) == before
    assert (await run_.cost())["total_cost"] == 0


async def test_forbidden_other_tenant_never_sees_or_resolves_the_reopened_receipt(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    from tests.test_fix_wh_02_receipt_invoice_match import OFFICE_B, T2
    from app.tenancy.data_access import TenantData
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run_ = _Run(client, allow_always_gate, db)
    await _line(db)
    rec = await _site_receipt(run_, invoice_line_id=LINE)
    finance = await _finance(monkeypatch, db)
    await finance.cancel_invoice("inv-wh02", user=_owner())
    other = TenantData.for_resolved_org(db, T2)
    assert (await _r126().office_inbox(other, T2))["receipts"] == []
    assert await _r126().site_receipts(other, T2) == []
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE_B, _key(), rec.movement_id,
                                      {"kind": "client_supplied"})
    assert exc.value.status_code == 404
    assert await db.site_receipt_resolutions.count_documents({}) == 0


# ═══════════ 4. AUDIT-2 #2 / #3: a subcontractor's invoice line on every screen ═══════════
def _user(role="Owner"):
    return {"id": "owner-a", "org_id": ORG_A, "role": role, "email": "o@a"}


async def _three_readers(op):
    from app.routes import projects
    from tests.test_fix_pnl_01_double_count import _central, _pnl
    pnl = await _pnl()
    central = await _central()
    agg = await projects.get_project_aggregate(PRJ, user=_user())
    # the handler itself (the SEC-02 money strip needs the HTTP request; it is not under test)
    dash = await projects.get_project_dashboard.__wrapped__(PRJ, user=_user())
    return pnl, central, agg, dash


@pytest.mark.parametrize("with_package", [False, True])
def test_subcontract_invoice_line_same_on_pnl_aggregate_and_dashboard(
        monkeypatch, backend, mode, with_package):
    """An official supplier line of 1 000 € ex VAT, cost_category Subcontract, 20 % VAT,
    allocated to the project. Without a package the project P&L counts it as the
    subcontract cost (FIX-PNL-01 fallback); centralized reports, the parent aggregate and
    the dashboard card (no subcontract bucket) keep it in their total as its own figure.
    Before: aggregate 0, card 200 € VAT with no base. With a package (paid 1 000 €) the P&L
    counts the package once and the package-blind screens the invoice once."""
    from tests.test_fix_pnl_01_double_count import _package_and_payment, _supplier_invoice

    async def scenario(c, op):
        await op.projects.insert_one({"id": PRJ + "-child", "org_id": ORG_A, "code": "CH",
                                      "name": "child", "status": "Active",
                                      "parent_project_id": PRJ})
        await _supplier_invoice(op, value=1000.0, category="Subcontract", vat_pct=20)
        if with_package:
            await _package_and_payment(op, 1000.0)
        pnl, central, agg, dash = await _three_readers(op)
        assert pnl["expense"]["total_expense"] == pytest.approx(1000.0)
        assert pnl["expense"]["subcontractor_cost"] == pytest.approx(1000.0)
        assert central["total_expense"] == pytest.approx(1000.0)
        assert agg["pnl"]["expenses"] == pytest.approx(1000.0)            # was 0
        assert agg["materials"]["own"]["subcontract_invoice_ex_vat"] == pytest.approx(1000.0)
        card = dash["materials"]
        assert card["total_ex_vat"] == pytest.approx(1000.0)              # was 0 (VAT 200)
        assert card["total_vat"] == pytest.approx(200.0)
        assert card["total_inc_vat"] == pytest.approx(1200.0)
        assert card["materials_ex_vat"] == 0.0
        assert card["subcontract_invoice_ex_vat"] == pytest.approx(1000.0)
        assert dash["balance"]["expenses"] == pytest.approx(1200.0)
    run(monkeypatch, backend, mode, scenario)


def test_forbidden_other_tenant_line_and_draft_line_reach_no_screen(monkeypatch, backend, mode):
    from tests.test_fix_pnl_01_double_count import _supplier_invoice

    async def scenario(c, op):
        await op.projects.insert_one({"id": PRJ + "-child", "org_id": ORG_A, "code": "CH",
                                      "name": "child", "status": "Active",
                                      "parent_project_id": PRJ})
        await _supplier_invoice(op, value=1000.0, category="Subcontract", vat_pct=20,
                                org=ORG_B)
        await _supplier_invoice(op, value=700.0, category="Subcontract", vat_pct=20,
                                status="Draft")
        pnl, central, agg, dash = await _three_readers(op)
        assert pnl["expense"]["total_expense"] == 0.0
        assert central["total_expense"] == 0.0
        assert agg["pnl"]["expenses"] == 0.0
        assert dash["materials"]["total_ex_vat"] == 0.0
        assert dash["materials"]["total_vat"] == 0.0
    run(monkeypatch, backend, mode, scenario)


def test_paid_to_subcontractors_is_one_figure_on_both_screens(monkeypatch, backend, mode):
    """AUDIT-2 #3: financial results' "paid to subcontractors" = the money that left
    (= /cash-vs-earned costs_paid_cash); a subcontractor's invoice line without a package
    is its own cash-view figure, so cash_out is unchanged."""
    from tests.test_fix_pnl_01_double_count import _supplier_invoice

    async def scenario(c, op):
        await _supplier_invoice(op, value=1000.0, category="Subcontract")
        await _sub_payment(op, amount=500.0, status="completed", kind="payment")
        cve = await _get(c, f"/api/cash-vs-earned/{PRJ}")
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        br = fin["cash"]["breakdown"]
        assert cve["costs_paid_cash"] == 500.0
        assert br["paid_subcontractors"] == 500.0                    # was 1 500
        assert br["subcontract_invoice_cost"] == 1000.0
        assert fin["cash"]["cash_out"] == pytest.approx(
            br["paid_labor"] + br["paid_materials"] + 500.0 + 1000.0 + br["paid_contracts"])
    run(monkeypatch, backend, mode, scenario)
