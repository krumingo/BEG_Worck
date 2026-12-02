"""
FIX-WH-02 — Р126 / Р127 / Р128 / Р130 (Крум 29.11.2026; SKLAD-02): goods received on
the site and the documents in the office confirm each other; the cost comes only
from a document, once.

Р128: „на обект каквото и да дойде — НЕ СЕ ПИШЕ ЗА РАЗХОД — сигнализира се към
офиса, че е дошло количество, към което трябва да се закачи от документ цена".

Before (6b04b568, 5C-C26 „no link = two lots, summed"): a site receipt of 40
bags × 12,78 € without the invoice line + the invoice line of the same 40 bags
allocated to the project = 1 022,40 €. After: the receipt alone 0 € (a signal
to the office), with the invoice 511,20 € (the invoice, once).

Real Mongo replica set (canonical warehouse fixture):

    MONGO_URL=... WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO=1 PYTHONPATH=. \
        pytest tests/test_fix_wh_02_receipt_invoice_match.py -q
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from app.services.warehouse_movements import CanonicalAction
from tests.test_warehouse_canonical_c22_all_reports_cutover import (
    PRJ, PROJECT, T, T2, WH, _all_reports, _patch_dbs, _seed,
)
from tests.test_warehouse_canonical_c25_cost_at_accept_transit import (
    PROJECT_B, PRJ_B, SUP, WH_Q, _Run,
)

pytest_plugins = ["tests.warehouse_canonical_conftest"]

LINE = "il-wh02"
OFFICE = {"id": "acct-wh02", "org_id": T, "role": "Accountant", "email": "a@x"}
OFFICE_B = {"id": "acct-wh02-b", "org_id": T2, "role": "Accountant", "email": "b@x"}
TECH = {"id": "tech-wh02", "org_id": T, "role": "Technician", "email": "t@x"}
TECH_OTHER = {"id": "tech-wh02-x", "org_id": T, "role": "Technician", "email": "tx@x"}
OWNER = {"id": "owner-wh02", "org_id": T, "role": "Owner", "email": "o@x"}


def _r126():
    from app.services import site_receipt_match
    return site_receipt_match


async def _prepare(monkeypatch, db):
    _patch_dbs(monkeypatch, db)
    from app.services import project_lifecycle, site_receipt_match
    import app.db as appdb
    for mod in (project_lifecycle, site_receipt_match, appdb):
        monkeypatch.setattr(mod, "db", db)
    from scripts.w0_04_bootstrap_audit_indexes import PLANNED_INDEXES
    from pymongo.errors import OperationFailure
    for coll, keys, opts in PLANNED_INDEXES:
        try:
            await db[coll].create_index(keys, **opts)
        except OperationFailure:           # the canonical fixture already made it
            pass
    await _seed(db)
    for u in (OFFICE, TECH, TECH_OTHER, OWNER):
        await db.users.insert_one(dict(u, is_active=True))
    await db.project_team.insert_one({"id": "pt-wh02", "org_id": T, "project_id": PROJECT,
                                      "user_id": TECH["id"], "role_in_project": "Technician",
                                      "active": True, "from_date": None, "to_date": None})


async def _site_receipt(run, qty="40", price="12.78", **kw):
    return await run(CanonicalAction.RECEIVE_FROM_SUPPLIER_TO_PROJECT, source=SUP,
                     destination=PRJ, project_id=PROJECT, quantity=Decimal(qty),
                     unit_value=Decimal(price), **kw)


async def _line(db, *, line_id=LINE, qty=40, value=511.20, description="Лепило",
                unit="bag", project=PROJECT, category="Materials"):
    await db.invoices.update_one(
        {"id": "inv-wh02"}, {"$setOnInsert": {"id": "inv-wh02", "org_id": T,
                                              "direction": "Received", "status": "Sent"}},
        upsert=True)
    await db.invoice_lines.insert_one({
        "id": line_id, "org_id": T, "invoice_id": "inv-wh02", "line_no": 1,
        "description": description, "unit": unit, "qty": qty, "unit_price": value / qty,
        "line_total_ex_vat": value, "vat_amount": round(value * 0.2, 2),
        "cost_category": category, "created_at": "2026-11-20T10:00:00+00:00",
        "allocations": [{"type": "project", "ref_id": project, "qty": qty}]})


def _key():
    return "k-" + uuid.uuid4().hex


def _project_totals(reports):
    from tests.test_warehouse_canonical_c22_all_reports_cutover import PACKAGE_LEVEL
    return {k: v[0] for k, v in reports.items() if k not in PACKAGE_LEVEL}


def _everywhere(reports, total):
    level = _project_totals(reports)
    assert level == {k: pytest.approx(total) for k in level}, level


async def _events(db, action):
    return await db.audit_events.count_documents({"action": action})


# ═══════════════════════════════ Р128: a site receipt is quantity only ═══════════════════════════════

async def test_40_bags_site_receipt_is_zero_cost_and_a_signal_then_invoice_511(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """40 × 12,78 € received on site without a document → 0 € on every project
    report and a signal to the office („чака цена от документ", quantity, item,
    project, no price). Then the invoice line of the 40 bags → 511,20 €, once
    (6b04b568: 1 022,40 €); the office is asked „това ли е?"."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)

    cost = await run.cost()
    assert cost["total_cost"] == 0
    assert cost["site_receipt_qty"] == pytest.approx(40)
    [line] = [ln for ln in cost["lines"] if ln.get("movement_id") == rec.movement_id]
    assert line["value"] == 0 and line["quantity_only"] is True
    assert line["status_label"] == "чака цена от документ"
    [state] = cost["site_receipts"]
    assert state["status_label"] == "чака цена от документ"
    assert state["qty"] == 40 and state["unit"] == "bag" and state["project_id"] == PROJECT
    assert not {"value", "unit_value", "total_value", "held_value"} & set(state)
    _everywhere(await _all_reports(), 0.0)

    await _line(db)
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["invoice_cost"] == pytest.approx(511.20)
    [state] = cost["site_receipts"]
    assert state["status_label"] == "това ли е?"
    assert state["candidate_line_ids"] == [LINE]
    _everywhere(await _all_reports(), 511.20)

    inbox = await _r126().office_inbox(run.tenant_data, T)
    [item] = inbox["receipts"]
    assert item["movement_id"] == rec.movement_id
    assert [c["id"] for c in item["candidates"]] == [LINE]
    # no price from the receipt (the candidates are documents: their price is fine)
    receipt_part = repr({k: v for k, v in item.items() if k != "candidates"})
    assert "12.78" not in receipt_part and "511.2" not in receipt_part


async def test_forbidden_site_receipt_price_never_reaches_project_cost(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A site receipt at 999,99 €/bag; part consumed, part written off („фира"),
    part returned to the warehouse and accepted there, part moved to another
    project and accepted there. Not one cent of the receipt price is project
    cost anywhere — on either project, on any report, in „фира", in the
    package allocation."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    await db.projects.insert_one({"id": PROJECT_B, "org_id": T, "code": "PB", "name": "PB",
                                  "status": "Active"})
    run = _Run(client, allow_always_gate, db)
    await _site_receipt(run, qty="40", price="999.99")
    await run.consume("10")
    await run.write_off("2")
    ret = await run.return_to_warehouse("5")
    await run.accept(ret, "5", dest=WH_Q, project=None)
    tr = await run.transfer_to_project("4")
    await run.accept(tr, "4", dest=PRJ_B, project=PROJECT_B)
    for pid in (PROJECT, PROJECT_B):
        cost = await run.cost(pid)
        assert cost["total_cost"] == 0, (pid, cost["total_cost"])
        assert cost["waste_cost"] == 0 and cost["returned_cost"] == 0
        assert cost["accepted_cost"] == 0 and cost["consumed_value"] == 0
        assert all((ln["value"] or 0) == 0 for ln in cost["lines"]), cost["lines"]
        assert all((ln["value"] or 0) == 0 for ln in cost["package_lines"])
    _everywhere(await _all_reports(), 0.0)


async def test_forbidden_legacy_priced_direct_delivery_is_not_counted(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A legacy direct-delivery receipt on the project carrying unit_price /
    total_value (projection rows written before Р128, with and without the
    ``direct_delivery`` flag) is not counted."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    for mid, flag in (("mv-legacy-dd-1", True), ("mv-legacy-dd-2", None)):
        await db.warehouse_transactions.insert_one({
            "movement_id": mid, "tenant_id": T, "org_id": T,
            "action": "receive_from_supplier_to_project", "project_id": PROJECT,
            "item_id": "item_c22", "unit": "bag", "quantity": "20", "unit_value": "25",
            "unit_price": 25, "total_value": "500", "recorded_at": "2026-11-10T08:00:00+00:00",
            "invoice_line_id": None})
        row = {"id": "me_" + mid, "org_id": T, "tenant_id": T, "project_id": PROJECT,
               "projection_source": "canonical_warehouse_service", "movement_id": mid,
               "movement_kind": "accept", "cost_recognized": True, "item_id": "item_c22",
               "unit": "bag", "quantity": "20", "unit_value": "25", "total_value": "500",
               "movement_value": "500", "recorded_at": "2026-11-10T08:00:00+00:00"}
        if flag:
            row["direct_delivery"] = True
        await db.material_entries.insert_one(row)
    cost = await run.cost()
    assert cost["total_cost"] == 0
    assert {e["movement_id"] for e in cost["site_receipts"]} == {"mv-legacy-dd-1",
                                                                   "mv-legacy-dd-2"}
    _everywhere(await _all_reports(), 0.0)


# ═══════════════════════════════ (а) the three office resolutions (Р130) ═══════════════════════════════

async def test_resolution_link_to_invoice_line_cost_is_the_invoice_once(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Keeper price 13,00 € on site (ignored, Р128); the invoice says 511,20 €.
    The link closes the signal; the cost is the invoice, once. The line is
    then locked like a canonical link (FG-109) and a later canonical receipt
    of the same line is refused (fully linked)."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run, price="13")
    await _line(db)
    assert (await run.cost())["total_cost"] == pytest.approx(511.20)
    out = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                        {"kind": "invoice_line", "invoice_line_id": LINE})
    assert out["resolution"]["kind"] == "invoice_line"
    assert "provisional_value" not in out["resolution"]
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["site_receipts"][0]["status"] == "resolved_invoice_line"
    _everywhere(await _all_reports(), 511.20)
    assert await _events(db, "material.site_receipt.resolve") == 1

    from app.services.invoice_line_lock import first_linked_movement
    assert await first_linked_movement(run.tenant_data, LINE) == rec.movement_id
    from app.services.warehouse_movements.errors import WarehouseMovementError
    with pytest.raises(WarehouseMovementError) as exc:
        await _site_receipt(run, qty="1", price="12.78", invoice_line_id=LINE)
    assert exc.value.error_code in ("INVOICE_LINE_FULLY_LINKED", "INVOICE_LINE_PROJECT_MISMATCH")
    assert (await run.cost())["total_cost"] == pytest.approx(511.20)
    # the office inbox is empty; the technician has no task (a receipt exists)
    assert (await _r126().office_inbox(run.tenant_data, T))["receipts"] == []
    assert (await _r126().technician_tasks(run.tenant_data, TECH))["tasks"] == []


async def test_canonically_linked_site_receipt_counts_the_invoice_once(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A site receipt that names the invoice line at entry: the cost is the
    invoice line, once (5C-C26 counted the receipt and excluded the line;
    Р128 counts the document)."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    await _line(db)
    await _site_receipt(run, invoice_line_id=LINE)
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["invoice_cost"] == pytest.approx(511.20)
    assert cost["invoice_linked_excluded_cost"] == 0
    assert cost["site_receipts"] == []                  # linked: no signal
    _everywhere(await _all_reports(), 511.20)


async def test_resolution_warehouse_issue_cost_is_the_warehouse_once(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """The 40 bags came from the company warehouse (10 € FIFO, Р32 price):
    the canonical acceptance on the project is 400 €; the site also recorded
    them as a supplier receipt → still 400 € (the receipt is 0); the office
    points to the acceptance (Р127) → 400 €, once."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    await run.receive("40", "10")
    disp = await run.dispatch("40")
    acc = await run.accept(disp, "40")
    rec = await _site_receipt(run)
    assert (await run.cost())["total_cost"] == pytest.approx(400.0)
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                  {"kind": "warehouse_issue",
                                   "warehouse_movement_id": acc.movement_id})
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(400.0)
    assert cost["site_receipts"][0]["status"] == "resolved_warehouse_issue"
    _everywhere(await _all_reports(), 400.0)


async def test_resolution_warehouse_issue_only_points_to_an_existing_one(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Р127 „само сочи": without a recorded warehouse issue → 422 „първо запиши
    изписването"; nothing is written — no resolution, no warehouse movement."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    ledger_before = await db.warehouse_transactions.count_documents({})
    for wh_mid in (rec.movement_id, "mv-does-not-exist"):
        with pytest.raises(Exception) as bad:
            await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                          {"kind": "warehouse_issue",
                                           "warehouse_movement_id": wh_mid})
        assert bad.value.status_code == 422
        assert bad.value.detail["error_code"] == "NOT_A_WAREHOUSE_ISSUE"
        assert "първо запиши изписването" in bad.value.detail["message"]
    with pytest.raises(Exception) as bad:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                      {"kind": "warehouse_issue"})
    assert bad.value.detail["error_code"] == "WAREHOUSE_MOVEMENT_REQUIRED"
    assert await db.warehouse_transactions.count_documents({}) == ledger_before
    assert await db.site_receipt_resolutions.count_documents({}) == 0
    assert (await run.cost())["total_cost"] == 0


async def test_r130_other_explanation_is_rejected_and_the_signal_stays_open(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Р130: „друго обяснение" is removed — a new decision with it (or any free
    ``explanation``), and a correction to it, are refused 422
    RESOLUTION_REMOVED; nothing is written; the signal stays open, 0 €."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    for body in ({"kind": "other", "explanation": "Платено в брой от шофьора"},
                 {"kind": "other"},
                 {"kind": "client_supplied", "explanation": "свободен текст"}):
        with pytest.raises(Exception) as exc:
            await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, body)
        assert exc.value.status_code == 422, body
        assert exc.value.detail["error_code"] == "RESOLUTION_REMOVED"
    assert await db.site_receipt_resolutions.count_documents({}) == 0
    assert await _events(db, "material.site_receipt.resolve") == 0
    cost = await run.cost()
    assert cost["total_cost"] == 0
    assert cost["site_receipts"][0]["status"] == "pending"
    assert [e["movement_id"] for e in
            (await _r126().office_inbox(run.tenant_data, T))["receipts"]] == [rec.movement_id]
    # a correction to „other" is refused as well
    first = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                          {"kind": "client_supplied"})
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
            "kind": "other", "explanation": "x", "reason": "r",
            "corrects_resolution_id": first["resolution"]["id"]})
    assert exc.value.status_code == 422
    assert await db.site_receipt_resolutions.count_documents({}) == 1


async def test_r130_client_supplied_is_zero_cost_and_closes_the_signal(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Р130 „материал на възложителя": 40 bags at 12,78 € on site, the client
    delivered them → 0 € on every report, the signal is closed (not in the
    office inbox), who / when recorded, one AuditEvent; no warehouse movement
    and no cost line is created."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    ledger_before = await db.warehouse_transactions.count_documents({})
    out = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                        {"kind": "client_supplied", "note": "Доставено от клиента"})
    res = out["resolution"]
    assert res["kind"] == "client_supplied" and res["client_supplied"] is True
    assert res["cost_value"] == 0
    assert res["resolved_by"] == OFFICE["id"] and res["resolved_at"]
    cost = await run.cost()
    assert cost["total_cost"] == 0 and cost["invoice_cost"] == 0
    [state] = cost["site_receipts"]
    assert state["status"] == "resolved_client_supplied"
    assert state["status_label"] == "материал на възложителя — 0 €"
    assert "needs_re_resolution" not in state
    _everywhere(await _all_reports(), 0.0)
    assert (await _r126().office_inbox(run.tenant_data, T))["receipts"] == []
    assert await db.warehouse_transactions.count_documents({}) == ledger_before
    [ev] = await db.audit_events.find({"action": "material.site_receipt.resolve"}).to_list(5)
    assert ev["entity_id"] == rec.movement_id
    assert ev["reason"] == "Доставено от клиента"
    blob = repr(ev)
    assert "client_supplied" in blob and OFFICE["id"] in blob


async def test_r130_legacy_other_resolution_is_open_again_and_re_resolved_by_correction(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A record written before Р130 (current resolution ``other``) is neither
    deleted nor rewritten: the receipt shows OPEN again („нужно е ново
    решение"), in the office inbox; a plain decision → 409 (correct the
    current one); the correction (corrects_resolution_id + reason) is a new
    record seq 2 with its AuditEvent; the legacy record stays byte-equal."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    legacy_id = f"srr_{rec.movement_id}_1"
    await db.site_receipt_resolutions.insert_one({
        "_id": f"{T}:{rec.movement_id}:1", "id": legacy_id, "seq": 1, "org_id": T,
        "movement_id": rec.movement_id, "project_id": PROJECT, "item_id": "item_c22",
        "unit": "bag", "quantity": 40.0, "kind": "other",
        "explanation": "Платено в брой от шофьора", "reason": None,
        "corrects_resolution_id": None, "resolved_by": OFFICE["id"],
        "resolved_at": "2026-11-29T08:00:00+00:00", "idempotency_key": "k-legacy",
        "rule": "R128_site_receipt_document_price"})
    legacy_before = await db.site_receipt_resolutions.find_one({"id": legacy_id})
    cost = await run.cost()
    assert cost["total_cost"] == 0
    [state] = cost["site_receipts"]
    assert state["status"] == "pending" and state["needs_re_resolution"] is True
    assert state["resolution"]["id"] == legacy_id
    assert "нужно е ново решение" in state["status_label"]
    [line] = [ln for ln in cost["lines"] if ln.get("movement_id") == rec.movement_id]
    assert line["status_label"] == "чака цена от документ"
    [item] = (await _r126().office_inbox(run.tenant_data, T))["receipts"]
    assert item["movement_id"] == rec.movement_id and item["needs_re_resolution"]
    # a matching invoice line of the project is a candidate again („това ли е?")
    await _line(db)
    assert (await run.cost())["site_receipts"][0]["candidate_line_ids"] == [LINE]
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                      {"kind": "invoice_line", "invoice_line_id": LINE})
    assert exc.value.detail["error_code"] == "RECEIPT_ALREADY_RESOLVED"
    out = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
        "kind": "invoice_line", "invoice_line_id": LINE, "reason": "Р130 — намерена фактурата",
        "corrects_resolution_id": legacy_id})
    assert out["resolution"]["seq"] == 2
    assert out["resolution"]["corrects_resolution_id"] == legacy_id
    assert await db.site_receipt_resolutions.count_documents({}) == 2
    assert await db.site_receipt_resolutions.find_one({"id": legacy_id}) == legacy_before
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["site_receipts"][0]["status"] == "resolved_invoice_line"
    ev = await db.audit_events.find_one({"action": "material.site_receipt.resolve"})
    assert ev["structured_diff"]["re_resolves_removed_kind"] is True
    assert ev["structured_diff"]["before"]["kind"] == "other"
    assert ev["structured_diff"]["before"]["explanation"] == "Платено в брой от шофьора"


async def test_resolution_is_corrected_never_edited(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A second decision without naming the current one → 409; a correction
    (reason + corrects_resolution_id) is a NEW record; the first stays. The
    cost is the invoice throughout (511,20 €)."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    await _line(db)
    first = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                          {"kind": "client_supplied"})
    assert (await run.cost())["total_cost"] == pytest.approx(511.20)
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                      {"kind": "invoice_line", "invoice_line_id": LINE})
    assert exc.value.detail["error_code"] == "RECEIPT_ALREADY_RESOLVED"
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
            "kind": "invoice_line", "invoice_line_id": LINE,
            "corrects_resolution_id": first["resolution"]["id"]})
    assert exc.value.detail["error_code"] == "REASON_REQUIRED"
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {
        "kind": "invoice_line", "invoice_line_id": LINE, "reason": "намерена фактурата",
        "corrects_resolution_id": first["resolution"]["id"]})
    assert await db.site_receipt_resolutions.count_documents({}) == 2
    assert (await run.cost())["total_cost"] == pytest.approx(511.20)
    assert (await run.cost())["site_receipts"][0]["status"] == "resolved_invoice_line"


async def test_repeated_request_is_idempotent(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Same Idempotency-Key + same body → the stored answer, one record, one
    AuditEvent; same key, another body → 409."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    await _line(db)
    key = _key()
    body = {"kind": "invoice_line", "invoice_line_id": LINE}
    a = await _r126().resolve_receipt(OFFICE, key, rec.movement_id, body)
    b = await _r126().resolve_receipt(OFFICE, key, rec.movement_id, dict(body))
    assert a == b
    assert await db.site_receipt_resolutions.count_documents({}) == 1
    assert await _events(db, "material.site_receipt.resolve") == 1
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, key, rec.movement_id,
                                      {"kind": "client_supplied"})
    assert exc.value.status_code == 409
    assert (await run.cost())["total_cost"] == pytest.approx(511.20)


async def test_other_tenant_cannot_resolve(canonical_mongo_db, allow_always_gate, monkeypatch):
    """Tenant B's office names tenant A's receipt → 404, nothing written."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE_B, _key(), rec.movement_id,
                                      {"kind": "client_supplied"})
    assert exc.value.status_code == 404
    assert await db.site_receipt_resolutions.count_documents({}) == 0
    assert (await _r126().office_inbox(run.tenant_data.__class__.for_resolved_org(db, T2),
                                       T2))["receipts"] == []


async def test_link_refuses_a_line_of_another_project_or_too_little(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    await db.projects.insert_one({"id": "p-other", "org_id": T, "code": "PO", "name": "PO"})
    await _line(db, line_id="il-elsewhere", project="p-other")
    await _line(db, line_id="il-small", qty=10, value=127.80)
    for line_id, code in (("il-elsewhere", "INVOICE_LINE_PROJECT_MISMATCH"),
                          ("il-small", "INVOICE_LINE_QTY_EXCEEDED")):
        with pytest.raises(Exception) as exc:
            await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                          {"kind": "invoice_line", "invoice_line_id": line_id})
        assert exc.value.detail["error_code"] == code
    assert await db.site_receipt_resolutions.count_documents({}) == 0


# ═══════════════════════════════ (б) the technician's check ═══════════════════════════════

async def test_technician_confirms_invoice_line_without_site_receipt(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """An invoice line allocated to the project with no site receipt → a task
    for the project's technician; „потвърждавам" closes it; no cost moves."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    await _line(db, description="Плочки", unit="m2", qty=20, value=400.0)
    await _r126().after_line_allocation(run.tenant_data, LINE)
    assert await db.notifications.count_documents({"user_id": TECH["id"],
                                                   "type": "material_invoice_line_check"}) == 1
    tasks = await _r126().technician_tasks(run.tenant_data, TECH)
    assert [t["invoice_line_id"] for t in tasks["tasks"]] == [LINE]
    assert "unit_price" not in tasks["tasks"][0]          # R20: no money for the technician
    before = await run.cost()
    key = _key()
    body = {"project_id": PROJECT, "decision": "confirmed"}
    a = await _r126().check_line(TECH, key, LINE, body)
    assert a == await _r126().check_line(TECH, key, LINE, dict(body))   # idempotent
    assert await db.invoice_line_site_checks.count_documents({}) == 1
    assert await _events(db, "material.invoice_line_site.check") == 1
    assert (await _r126().technician_tasks(run.tenant_data, TECH))["tasks"] == []
    after = await run.cost()
    assert after["total_cost"] == before["total_cost"] == pytest.approx(400.0)
    with pytest.raises(Exception) as exc:
        await _r126().check_line(TECH, _key(), LINE, body)
    assert exc.value.detail["error_code"] == "LINE_ALREADY_CHECKED"


async def test_technician_rejects_flag_for_the_office(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """„Не са за този обект" → a visible flag in the office inbox and a
    notification to the office; the cost is unchanged."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    await _line(db, description="Плочки", unit="m2", qty=20, value=400.0)
    out = await _r126().check_line(TECH, _key(), LINE, {
        "project_id": PROJECT, "decision": "not_for_this_project",
        "note": "Плочките са за обект Б"})
    assert out["notified"] == 2                                 # Accountant + Owner
    inbox = await _r126().office_inbox(run.tenant_data, T)
    [flag] = inbox["wrong_project_flags"]
    assert flag["invoice_line_id"] == LINE and flag["check"]["note"] == "Плочките са за обект Б"
    assert (await run.cost())["total_cost"] == pytest.approx(400.0)


async def test_only_the_project_technician_checks(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Owner, Accountant and a Technician who is not a member of the project →
    403, nothing written."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    _Run(client, allow_always_gate, db)
    await _line(db, description="Плочки", unit="m2", qty=20, value=400.0)
    for who in (OWNER, OFFICE, TECH_OTHER, dict(TECH, org_id=T2)):
        with pytest.raises(Exception) as exc:
            await _r126().check_line(who, _key(), LINE,
                                     {"project_id": PROJECT, "decision": "confirmed"})
        assert exc.value.status_code == 403, who
    assert await db.invoice_line_site_checks.count_documents({}) == 0


async def test_pending_receipt_notifies_office_question_not_technician(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A line allocated while a matching site receipt is pending: the office
    gets „това ли е?", the technician no task (the goods are on site)."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    assert await _r126().after_site_receipt(run.tenant_data, rec.movement_id) == 2
    await _line(db)
    out = await _r126().after_line_allocation(run.tenant_data, LINE)
    assert out == {"office": 2, "technician": 0}
    assert (await _r126().technician_tasks(run.tenant_data, TECH))["tasks"] == []
    # a retry notifies nobody twice
    assert await _r126().after_site_receipt(run.tenant_data, rec.movement_id) == 0
