"""
PR 3 — Р133 (Крум, 01.12.2026; AUDIT-2 PR 3 finding 6): the cost of a material is on the
site where it is. A site receipt gets its price from a document (Р128 / Р130 — an invoice
line, or a warehouse issue valued by its delivery document). When part of it moves to
another project, the cost of that part moves with it, at the price of the SAME document,
counted once (CLAUDE §7).

    40 bags, invoice line 511,20 €, received on P1; 10 moved to P2
    → P1 = 383,40 €, P2 = 127,80 €, total 511,20 €.

Before: ``site_receipt_origin_values`` zeroed the transfer and the acceptance, so the whole
511,20 € stayed on P1 and P2 showed 0 € for the 10 bags it holds.

Read-time rule only (``canonical_material_cost``): no ledger row is written or rewritten.
No document yet / „материал на възложителя" → 0 € on every site; a correction or a
reopening (Р99) re-splits. Each moved part is rounded to the cent; the origin keeps the
rest, so the sites add up to the document amount exactly.

Harness: the FIX-WH-02 canonical warehouse fixture (real replica set with
W0_03_REAL_MONGO_URL / WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO).
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.services.warehouse_movements import CanonicalAction, LocationKey, LocationType
from tests.test_fix_wh_02_receipt_invoice_match import (
    LINE, OFFICE, OFFICE_B, PROJECT, T, T2, _key, _line, _prepare, _r126, _site_receipt,
)
from tests.test_warehouse_canonical_c22_all_reports_cutover import PRJ, _user
from tests.test_warehouse_canonical_c25_cost_at_accept_transit import (
    PROJECT_B, PRJ_B, SUP, _Run,
)

pytest_plugins = ["tests.warehouse_canonical_conftest"]

PROJECT_C = "p-r133-c"
PRJ_C = LocationKey(LocationType.PROJECT, PROJECT_C)
RECEIPT_PRICE = "99.99"          # the receiver's price — never cost (Р128)


async def _setup(monkeypatch, db, client, gate):
    await _prepare(monkeypatch, db)
    from app.routes import projects
    monkeypatch.setattr(projects, "db", db)
    for pid, parent in ((PROJECT_B, None), (PROJECT_C, None)):
        await db.projects.insert_one({"id": pid, "org_id": T, "code": pid, "name": pid,
                                      "status": "Active", "parent_project_id": parent})
    return _Run(client, gate, db)


async def _move(run, qty, *, src=PRJ, src_project=PROJECT, dest=PRJ_B, dest_project=PROJECT_B):
    tr = await run(CanonicalAction.TRANSFER_PROJECT_TO_PROJECT, source=src, transfer_target=dest,
                   quantity=Decimal(qty), project_id=src_project)
    return await run.accept(tr, qty, dest=dest, project=dest_project)


async def _readers(pid, tenant=T):
    """Every project-level material figure (helper, P&L, financial results, centralized
    reports, project profit, net profit, dashboard card)."""
    from app.routes import full_cost, project_pnl, projects, revenue_expense
    from app.services import centralized_reports, project_financial_results
    from app.services.canonical_material_cost import project_material_cost
    from app.tenancy.data_access import TenantData
    from app.db import db as appdb
    u = _user(tenant)
    out = {"helper": (await project_material_cost(TenantData.for_resolved_org(appdb, tenant),
                                                  tenant, pid))["total_cost"]}
    pnl = await project_pnl.get_project_pnl(pid, user=u)
    out["pnl"] = pnl["expense"]["material_cost"] + pnl["expense"]["material_waste_cost"]
    fr = await project_financial_results.compute_financial_results(tenant, pid)
    out["financial_results"] = fr["cash"]["breakdown"]["paid_materials"]
    cr = await centralized_reports.build_centralized_reports(tenant, pid)
    out["centralized_reports"] = cr["finance"]["total_materials"]
    pp = await revenue_expense.get_project_profit_summary(pid, user=u)
    out["project_profit"] = pp["expenses"]["material"] + pp["expenses"]["waste"]
    npf = await full_cost.get_project_net_profit(pid, user=u)
    out["net_profit"] = npf["costs"]["material"] + npf["costs"]["waste"]
    dash = await projects.get_project_dashboard.__wrapped__(pid, user=u)
    out["dashboard"] = dash["materials"]["materials_ex_vat"]
    return {k: round(float(v), 2) for k, v in out.items()}


async def _assert_sites(want: dict, tenant=T):
    """Each project's figure on every reader; the sum is the document amount."""
    for pid, total in want.items():
        got = await _readers(pid, tenant)
        assert got == {k: pytest.approx(total) for k in got}, (pid, got)


async def _resolve_line(rec, line_id=LINE, **kw):
    return await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                         dict(kind="invoice_line", invoice_line_id=line_id, **kw))


# ═══════════════════════════════════ the example of Р133 ═══════════════════════════════════
@pytest.mark.parametrize("link", ["ledger", "office"])
async def test_r133_40_bags_10_moved_cost_follows(canonical_mongo_db, allow_always_gate,
                                                  monkeypatch, link):
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)                                               # 40 bags, 511,20 €
    if link == "ledger":
        await _site_receipt(run, invoice_line_id=LINE)   # FG-191: the line's price
    else:
        rec = await _site_receipt(run, price=RECEIPT_PRICE)
        await _resolve_line(rec)
    await _assert_sites({PROJECT: 511.20, PROJECT_B: 0.0})
    await _move(run, "10")
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 127.80})    # was 511,20 / 0
    b = await run.cost(PROJECT_B)
    assert b["site_receipt_moved_in_value"] == pytest.approx(127.80)
    # the parent aggregate (P2 read as P1's child): own 383,40 + child 127,80 = 511,20, once
    from app.routes import projects
    await db.projects.update_one({"id": PROJECT_B}, {"$set": {"parent_project_id": PROJECT}})
    agg = await projects.get_project_aggregate(PROJECT, user=_user(T))
    assert agg["materials"]["own"]["ex_vat"] == pytest.approx(383.40)
    assert agg["materials"]["children"]["ex_vat"] == pytest.approx(127.80)
    assert agg["pnl"]["expenses"] == pytest.approx(511.20)
    await db.projects.update_one({"id": PROJECT_B}, {"$set": {"parent_project_id": None}})
    assert (await run.cost(PROJECT))["site_receipt_moved_out_value"] == pytest.approx(127.80)
    # the ledger rows are not rewritten (append-only; the reader prices them)
    assert await db.warehouse_transactions.count_documents({"invoice_line_id": LINE,
                                                            "unit_value": {"$ne": None}}) <= 1


async def test_r133_move_before_resolution_is_0_then_splits(canonical_mongo_db,
                                                           allow_always_gate, monkeypatch):
    """Unresolved: the moved part is 0 € on both sites, P2 sees the quantity, the office
    signal stays on the original receipt. Resolved → 383,40 / 127,80."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    rec = await _site_receipt(run, price=RECEIPT_PRICE)
    acc = await _move(run, "10")
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 0.0})
    b = await run.cost(PROJECT_B)
    [row] = [ln for ln in b["lines"] if ln.get("movement_id") == acc.movement_id
             and ln["kind"] == "accept"]
    assert row["qty"] == pytest.approx(10) and row["value"] == 0      # quantity seen, 0 €
    assert [s["movement_id"] for s in (await run.cost(PROJECT))["site_receipts"]] \
        == [rec.movement_id]                                         # the signal is on P1
    assert (await run.cost(PROJECT_B))["site_receipts"] == []
    await _line(db)
    await _assert_sites({PROJECT: 511.20, PROJECT_B: 0.0})          # no document for the 10 yet
    await _resolve_line(rec)
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 127.80})


async def test_r133_reopened_then_corrected_to_another_line_price_resplits(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Linked to L (12,78 €/bag), 10 moved; L's invoice cancelled → reopened: 0 € on both
    sites (Р99); corrected to L2 (15 €/bag, 600 €) → P1 450, P2 150."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    rec = await _site_receipt(run, price=RECEIPT_PRICE)
    first = await _resolve_line(rec)
    await _move(run, "10")
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 127.80})
    await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {"status": "Cancelled"}})
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 0.0})
    await db.invoices.insert_one({"id": "inv-r133-2", "org_id": T, "direction": "Received",
                                  "kind": "Invoice", "status": "Sent", "lines": []})
    await db.invoice_lines.insert_one({
        "id": "il-r133-2", "org_id": T, "invoice_id": "inv-r133-2", "line_no": 1,
        "description": "Лепило", "unit": "bag", "qty": 40, "unit_price": 15,
        "line_total_ex_vat": 600.0, "vat_amount": 120.0, "cost_category": "Materials",
        "created_at": "2026-11-22T10:00:00+00:00",
        "allocations": [{"type": "project", "ref_id": PROJECT, "qty": 40}]})
    await _resolve_line(rec, "il-r133-2", reason="фактурата е анулирана",
                        corrects_resolution_id=first["resolution"]["id"])
    await _assert_sites({PROJECT: 450.0, PROJECT_B: 150.0})


async def test_r133_client_supplied_is_0_everywhere(canonical_mongo_db, allow_always_gate,
                                                     monkeypatch):
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    rec = await _site_receipt(run, price=RECEIPT_PRICE)
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {"kind": "client_supplied"})
    await _move(run, "10")
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 0.0})


async def test_r133_whole_quantity_moved(canonical_mongo_db, allow_always_gate, monkeypatch):
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await _site_receipt(run, invoice_line_id=LINE)   # FG-191: the line's price
    await _move(run, "40")
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 511.20})


async def test_r133_chain_p1_p2_p3(canonical_mongo_db, allow_always_gate, monkeypatch):
    """10 to P2, 4 of them on to P3 → 383,40 / 76,68 / 51,12 = 511,20."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await _site_receipt(run, invoice_line_id=LINE)   # FG-191: the line's price
    await _move(run, "10")
    await _move(run, "4", src=PRJ_B, src_project=PROJECT_B, dest=PRJ_C, dest_project=PROJECT_C)
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 76.68, PROJECT_C: 51.12})


async def test_r133_rounding_sums_to_the_document(canonical_mongo_db, allow_always_gate,
                                                  monkeypatch):
    """3 bags for 100,00 € (33,333…/bag), 1 moved: P2 33,33, P1 keeps the rest 66,67."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db, qty=3, value=100.0)
    rec = await _site_receipt(run, qty="3", price=RECEIPT_PRICE)
    await _resolve_line(rec)
    await _move(run, "1")
    await _assert_sites({PROJECT: 66.67, PROJECT_B: 33.33})


async def test_r133_warehouse_issue_document(canonical_mongo_db, allow_always_gate,
                                             monkeypatch):
    """The 40 bags are a warehouse issue (10 €, Р32); the site also recorded them. 10 moved
    to P2 → P2 100 at the issue's price, P1 300, total 400 (whichever FIFO layer moves)."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await run.receive("40", "10")
    acc = await run.accept(await run.dispatch("40"), "40")
    rec = await _site_receipt(run, price=RECEIPT_PRICE)
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                  {"kind": "warehouse_issue",
                                   "warehouse_movement_id": acc.movement_id})
    await _move(run, "10")
    await _assert_sites({PROJECT: 300.0, PROJECT_B: 100.0})


async def test_forbidden_r133_other_tenant_sees_nothing(canonical_mongo_db, allow_always_gate,
                                                        monkeypatch):
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    rec = await _site_receipt(run, invoice_line_id=LINE)   # FG-191: the line's price
    await _move(run, "10")
    from app.services.canonical_material_cost import project_material_cost
    from app.tenancy.data_access import TenantData
    other = TenantData.for_resolved_org(db, T2)
    for pid in (PROJECT, PROJECT_B):
        assert (await project_material_cost(other, T2, pid))["total_cost"] == 0
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE_B, _key(), rec.movement_id,
                                      {"kind": "client_supplied"})
    assert exc.value.status_code == 404
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 127.80})
