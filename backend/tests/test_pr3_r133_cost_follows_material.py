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
reopening (Р99) re-splits. Cents: the document amount of a receipt is handed down its
FIFO layers with running totals in ledger order, so the sites (plus any stock) add up to
the document amount exactly; which site gets a rounding cent follows the order of the
takes from the layer (e.g. 3 for 100,00 €: 1 moved → P2 33,33 / P1 66,67; 1 consumed and
then 1 moved → P2 33,34 / P1 66,66).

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


#: how the 40 bags get their document: named at entry (the ledger link — FG-191 forces
#: the line's price), or by the office afterwards with the receiver's price 99,99 € or
#: the DEFAULT price 0 (AUDIT-2 blocker: a 0 price made the outgoing rows −0.0).
LINKS = ["ledger", "office", "office0"]
PRICES = [RECEIPT_PRICE, "0"]


async def _linked_receipt(run, link, qty="40"):
    if link == "ledger":
        return await _site_receipt(run, qty=qty, invoice_line_id=LINE)   # FG-191: line price
    rec = await _site_receipt(run, qty=qty, price="0" if link == "office0" else RECEIPT_PRICE)
    await _resolve_line(rec)
    return rec


# ═══════════════════════════════════ the example of Р133 ═══════════════════════════════════
@pytest.mark.parametrize("link", LINKS)
async def test_r133_40_bags_10_moved_cost_follows(canonical_mongo_db, allow_always_gate,
                                                  monkeypatch, link):
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)                                               # 40 bags, 511,20 €
    await _linked_receipt(run, link)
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


@pytest.mark.parametrize("price", PRICES)
async def test_r133_move_before_resolution_is_0_then_splits(canonical_mongo_db,
                                                           allow_always_gate, monkeypatch, price):
    """Unresolved: the moved part is 0 € on both sites, P2 sees the quantity, the office
    signal stays on the original receipt. Resolved → 383,40 / 127,80."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    rec = await _site_receipt(run, price=price)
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


@pytest.mark.parametrize("price", PRICES)
async def test_r133_reopened_then_corrected_to_another_line_price_resplits(
        canonical_mongo_db, allow_always_gate, monkeypatch, price):
    """Linked to L (12,78 €/bag), 10 moved; L's invoice cancelled → reopened: 0 € on both
    sites (Р99); corrected to L2 (15 €/bag, 600 €) → P1 450, P2 150."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    rec = await _site_receipt(run, price=price)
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


@pytest.mark.parametrize("price", PRICES)
async def test_r133_client_supplied_is_0_everywhere(canonical_mongo_db, allow_always_gate,
                                                     monkeypatch, price):
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    rec = await _site_receipt(run, price=price)
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {"kind": "client_supplied"})
    await _move(run, "10")
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 0.0})


@pytest.mark.parametrize("link", LINKS)
async def test_r133_whole_quantity_moved(canonical_mongo_db, allow_always_gate, monkeypatch,
                                         link):
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await _linked_receipt(run, link)
    await _move(run, "40")
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 511.20})


@pytest.mark.parametrize("link", LINKS)
async def test_r133_chain_p1_p2_p3(canonical_mongo_db, allow_always_gate, monkeypatch, link):
    """10 to P2, 4 of them on to P3 → 383,40 / 76,68 / 51,12 = 511,20."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await _linked_receipt(run, link)
    await _move(run, "10")
    await _move(run, "4", src=PRJ_B, src_project=PROJECT_B, dest=PRJ_C, dest_project=PROJECT_C)
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 76.68, PROJECT_C: 51.12})


@pytest.mark.parametrize("price", PRICES)
async def test_r133_rounding_sums_to_the_document(canonical_mongo_db, allow_always_gate,
                                                  monkeypatch, price):
    """3 bags for 100,00 € (33,333…/bag), 1 moved: P2 33,33, P1 66,67 — the running total
    of the receipt's layer gives the first take round(33,333…) = 33,33."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db, qty=3, value=100.0)
    rec = await _site_receipt(run, qty="3", price=price)
    await _resolve_line(rec)
    await _move(run, "1")
    await _assert_sites({PROJECT: 66.67, PROJECT_B: 33.33})


async def test_r133_rounding_cent_follows_the_order_of_takes(canonical_mongo_db,
                                                            allow_always_gate, monkeypatch):
    """AUDIT-2 round 3 F5 (the rule as it is): 3 for 100,00 €, 1 consumed on P1 (takes
    33,33), then 1 moved (takes round(66,67) − 33,33 = 33,34) → P2 33,34, P1 66,66; the sum
    is exactly 100,00."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db, qty=3, value=100.0)
    rec = await _site_receipt(run, qty="3", price="0")
    await _resolve_line(rec)
    await run.consume("1")
    await _move(run, "1")
    await _assert_sites({PROJECT: 66.66, PROJECT_B: 33.34})


@pytest.mark.parametrize("price", PRICES)
async def test_r133_warehouse_issue_document(canonical_mongo_db, allow_always_gate,
                                             monkeypatch, price):
    """The 40 bags are a warehouse issue (10 €, Р32); the site also recorded them. 10 moved
    to P2 → P2 100 at the issue's price, P1 300, total 400 (whichever FIFO layer moves)."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await run.receive("40", "10")
    acc = await run.accept(await run.dispatch("40"), "40")
    rec = await _site_receipt(run, price=price)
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


# ═══════════════════ AUDIT-2 on 2216ee6b: price 0, the warehouse path, replay ═══════════════════
async def _return_to_free_stock(run, qty):
    """Back to the warehouse through quality quarantine (Р18), then released to free stock."""
    from tests.test_warehouse_canonical_c22_all_reports_cutover import WH
    from tests.test_warehouse_canonical_c25_cost_at_accept_transit import WH_Q
    ret = await run.return_to_warehouse(qty, target=WH_Q)
    await run.accept(ret, qty, dest=WH_Q, project=None)
    return await run(CanonicalAction.QUARANTINE_RELEASE, source=WH_Q, destination=WH,
                     quantity=Decimal(qty))


@pytest.mark.parametrize("link", LINKS)
async def test_r133_return_to_the_warehouse_and_issue_to_another_site(
        canonical_mongo_db, allow_always_gate, monkeypatch, link):
    """10 of the 40 returned to the warehouse → P1 383,40 (the 10 are stock, not a
    project's cost); issued on to P2 → P2 127,80; 511,20 in all, at price 0 too."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await _linked_receipt(run, link)
    await _return_to_free_stock(run, "10")
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 0.0})          # was 639,00 at price 0
    assert (await run.cost(PROJECT))["site_receipt_moved_out_value"] == pytest.approx(127.80)
    await run.accept(await run.dispatch("10", project=PROJECT_B), "10", dest=PRJ_B,
                     project=PROJECT_B)
    await _assert_sites({PROJECT: 383.40, PROJECT_B: 127.80})


async def test_r133_cents_never_drift_return_then_piecewise_issues(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """AUDIT-2 #2: line 511,00 € for 40 bags (12,775 €/bag), 10 returned, then issued to P2
    one bag at a time: P1 383,25 + P2 127,75 = 511,00 exactly (was 383,25 + 127,80)."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db, value=511.00)
    await _linked_receipt(run, "office0")
    await _return_to_free_stock(run, "10")
    for _ in range(10):
        await run.accept(await run.dispatch("1", project=PROJECT_B), "1", dest=PRJ_B,
                         project=PROJECT_B)
    await _assert_sites({PROJECT: 383.25, PROJECT_B: 127.75})


async def _legacy_issue_link(db, receipt_mid, wh_mid, project=PROJECT):
    """A warehouse-issue decision written BEFORE round 3's refusal (legacy data)."""
    await db.site_receipt_resolutions.insert_one({
        "_id": f"{T}:{receipt_mid}:1", "id": f"srr_{receipt_mid}_1", "seq": 1, "org_id": T,
        "movement_id": receipt_mid, "project_id": project, "kind": "warehouse_issue",
        "warehouse_movement_id": wh_mid, "quantity": 10.0, "resolved_by": "legacy",
        "resolved_at": "2026-11-20T10:00:00+00:00"})


async def test_r133_issue_made_of_site_goods_is_refused_as_a_document_legacy_is_repriced(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """AUDIT-2 round 3 F2: a warehouse issue W made of RETURNED site goods is no document →
    the office link is refused 422 WAREHOUSE_ISSUE_FROM_SITE_RECEIPT, nothing written.
    AUDIT-2 #4 on old data (such a link written before): W is valued as it carries itself,
    its parts at THEIR document price (12,78 €/bag) — never the worker's price 0."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await _linked_receipt(run, "office0")                            # R1 on P1: 511,20
    await _return_to_free_stock(run, "10")                           # P1 383,40
    w = await run.accept(await run.dispatch("10", project=PROJECT_C), "10", dest=PRJ_C,
                         project=PROJECT_C)                          # W on P3: 127,80
    await run.consume("10", source=PRJ_C, project=PROJECT_C)        # W's bags are used up
    r2 = await run(CanonicalAction.RECEIVE_FROM_SUPPLIER_TO_PROJECT, source=SUP,
                   destination=PRJ_C, project_id=PROJECT_C, quantity=Decimal("10"),
                   unit_value=Decimal("0"))
    before = await db.site_receipt_resolutions.count_documents({})
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), r2.movement_id, {
            "kind": "warehouse_issue", "warehouse_movement_id": w.movement_id})
    assert exc.value.status_code == 422
    assert exc.value.detail["error_code"] == "WAREHOUSE_ISSUE_FROM_SITE_RECEIPT"
    assert await db.site_receipt_resolutions.count_documents({}) == before
    await _legacy_issue_link(db, r2.movement_id, w.movement_id, PROJECT_C)
    await _move(run, "5", src=PRJ_C, src_project=PROJECT_C)
    await _assert_sites({PROJECT: 383.40, PROJECT_C: 63.90, PROJECT_B: 63.90})


async def _two_receipts_returned_and_reissued(run, prices):
    """R1, R2 (10 each) on P1, both returned to free stock and issued back to P1 as W_a,
    W_b (FIFO: W_a from R1, W_b from R2)."""
    recs = []
    for price in prices:
        recs.append(await _site_receipt(run, qty="10", price=price))
    await _return_to_free_stock(run, str(10 * len(prices)))
    ws = []
    for _ in prices:
        ws.append(await run.accept(await run.dispatch("10"), "10"))
    return recs, ws


async def test_r133_cycle_is_deterministic_and_counts_once(canonical_mongo_db,
                                                          allow_always_gate, monkeypatch):
    """AUDIT-2 round 3 F1: R1 (10 @ 50) → W_b and R2 (10 @ 70) → W_a (old links that make a
    loop, no real document). 10 moved P1 → P2. The loop has no document: 0 € on every site
    (never 500 or 700 depending on the evaluation order); both sides of the move carry the
    same value; the valuer gives the same numbers whichever receipt is evaluated first."""
    from app.services.canonical_material_cost import _SiteDocumentValuer
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    (r1, r2), (wa, wb) = await _two_receipts_returned_and_reissued(run, ["50", "70"])
    await _legacy_issue_link(db, r1.movement_id, wb.movement_id)
    await _legacy_issue_link(db, r2.movement_id, wa.movement_id)
    acc = await _move(run, "10")
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 0.0})
    p1, p2 = await run.cost(PROJECT), await run.cost(PROJECT_B)
    [out] = [ln for ln in p1["lines"] if ln.get("movement_id") == acc.movement_id]
    [inn] = [ln for ln in p2["lines"] if ln.get("movement_id") == acc.movement_id]
    assert out["value"] == -inn["value"]
    roots = [r1.movement_id, r2.movement_id]
    seen = []
    for order in (roots, roots[::-1]):
        v = _SiteDocumentValuer(run.tenant_data, T)
        await v.preload(order)
        seen.append({r: v.tree(r) for r in order})
    assert seen[0] == seen[1]


async def test_r133_cycle_never_leaks_the_receivers_price(canonical_mongo_db,
                                                         allow_always_gate, monkeypatch):
    """AUDIT-2 round 3 F2: R1 (10 @ 99,99) on P1 with no document, returned, issued back to
    P1 as W; an old link R1 → W; 10 moved to P2 → P2 0 € (was 999,90 with no document)."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    (r1,), (w,) = await _two_receipts_returned_and_reissued(run, ["99.99"])
    await _legacy_issue_link(db, r1.movement_id, w.movement_id)
    await _move(run, "10")
    await _assert_sites({PROJECT: 0.0, PROJECT_B: 0.0})


@pytest.mark.parametrize("parts", [("7", "8"), ("12", "3")])
async def test_r133_partial_acceptances_of_mixed_layers(canonical_mongo_db,
                                                       allow_always_gate, monkeypatch, parts):
    """AUDIT-2 round 3 F4: two receipts (10 + 10, price 0) with two documents — L1 12,78 €/bag
    and L2 15,00 €/bag. 15 moved to P2 (10 from R1's layer, 5 from R2's) and accepted in two
    parts (7 + 8, or 12 + 3: the second part then holds only L2's bags). Each part carries
    its own layers' document value: P2 = 10 × 12,78 + 5 × 15 = 202,80 €; P1 keeps the rest of
    1 111,20 €."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await db.invoices.insert_one({"id": "inv-r133-l2", "org_id": T, "direction": "Received",
                                  "kind": "Invoice", "status": "Sent", "lines": []})
    await db.invoice_lines.insert_one({
        "id": "il-r133-l2", "org_id": T, "invoice_id": "inv-r133-l2", "line_no": 1,
        "description": "Лепило", "unit": "bag", "qty": 40, "unit_price": 15,
        "line_total_ex_vat": 600.0, "vat_amount": 120.0, "cost_category": "Materials",
        "created_at": "2026-11-22T10:00:00+00:00",
        "allocations": [{"type": "project", "ref_id": PROJECT, "qty": 40}]})
    for line_id in (LINE, "il-r133-l2"):
        rec = await _site_receipt(run, qty="10", price="0")
        await _resolve_line(rec, line_id)
    tr = await run(CanonicalAction.TRANSFER_PROJECT_TO_PROJECT, source=PRJ, transfer_target=PRJ_B,
                   quantity=Decimal("15"), project_id=PROJECT)
    first, second = parts
    await run.accept(tr, first, dest=PRJ_B, project=PROJECT_B)
    q1 = float(first)
    p2_first = round(min(q1, 10) * 12.78 + max(q1 - 10, 0) * 15, 2)
    await _assert_sites({PROJECT: round(1111.20 - p2_first, 2), PROJECT_B: p2_first})
    await run.accept(tr, second, dest=PRJ_B, project=PROJECT_B)
    await _assert_sites({PROJECT: 908.40, PROJECT_B: 202.80})


async def test_r133_replay_of_a_committed_linked_delivery_after_cancel(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """AUDIT-2 #3 (offline-first): a linked delivery committed, its answer lost; the
    invoice is cancelled; the retry with the SAME Idempotency-Key gets the stored result
    (replay), not 422; nothing new is written. A NEW key is refused 422."""
    from app.services.warehouse_movements.errors import InvoiceNotOfficialError
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    first = await _site_receipt(run, invoice_line_id=LINE, idempotency_key="k-r133-replay")
    await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {"status": "Cancelled"}})
    before = await db.warehouse_transactions.count_documents({})
    again = await _site_receipt(run, invoice_line_id=LINE, idempotency_key="k-r133-replay")
    assert again.replay is True and again.movement_id == first.movement_id
    assert await db.warehouse_transactions.count_documents({}) == before
    with pytest.raises(InvoiceNotOfficialError):
        await _site_receipt(run, qty="1", invoice_line_id=LINE, idempotency_key="k-r133-new")
    assert await db.warehouse_transactions.count_documents({}) == before


def _index_names(plan):
    out = []
    if isinstance(plan, dict):
        if plan.get("indexName"):
            out.append((plan.get("stage"), plan["indexName"]))
        for v in plan.values():
            out += _index_names(v)
    elif isinstance(plan, list):
        for v in plan:
            out += _index_names(v)
    return out


async def test_replay_precheck_uses_the_partial_idempotency_index(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """AUDIT-2 round 4 I1: the replay pre-check's filter (idempotency_key with $type) is
    answered by an IXSCAN on wh_movements_idempotency_key; the old filter (a bare key) can
    not use that partial index."""
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    await _site_receipt(run, invoice_line_id=LINE, idempotency_key="k-r133-explain")
    base = {"tenant_id": T, "action": "receive_from_supplier_to_project", "invoice_line_id": LINE}
    new = await db.warehouse_transactions.find(dict(base, idempotency_key={
        "$eq": "k-r133-explain", "$type": "string"})).explain()
    old = await db.warehouse_transactions.find(dict(base, idempotency_key="k-r133-explain")).explain()
    new_ix = _index_names(new["queryPlanner"]["winningPlan"])
    old_ix = _index_names(old["queryPlanner"]["winningPlan"])
    print("EXPLAIN new:", new_ix, "old:", old_ix or "COLLSCAN")
    assert ("IXSCAN", "wh_movements_idempotency_key") in new_ix
    assert "wh_movements_idempotency_key" not in [n for _s, n in old_ix]


async def test_forbidden_invoice_cancelled_between_precheck_and_transaction(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """AUDIT-2 round 4 M1: the official-invoice check also runs INSIDE the transaction.
    The invoice is official at the pre-check and cancelled before the transaction (right
    after the rights check) → 422 INVOICE_NOT_OFFICIAL, nothing written."""
    from app.services.warehouse_movements.errors import InvoiceNotOfficialError
    from app.services.warehouse_movements.service import CommandService
    client, db = canonical_mongo_db
    run = await _setup(monkeypatch, db, client, allow_always_gate)
    await _line(db)
    real = CommandService._decide_rights

    async def rights_then_cancel(self, *a, **kw):
        out = await real(self, *a, **kw)
        await db.invoices.update_one({"id": "inv-wh02"}, {"$set": {"status": "Cancelled"}})
        return out
    monkeypatch.setattr(CommandService, "_decide_rights", rights_then_cancel)
    before = await db.warehouse_transactions.count_documents({})
    with pytest.raises(InvoiceNotOfficialError):
        await _site_receipt(run, invoice_line_id=LINE, idempotency_key="k-r133-race")
    assert await db.warehouse_transactions.count_documents({}) == before
