"""
FIX-WH-02 — Р126 (Крум 29.11.2026; SKLAD-02): goods received on the site and
the invoice in the office confirm each other; the cost counts ONCE.

Before (6b04b568, 5C-C26 „no link = two lots, summed"): a site receipt of 40
bags × 12,78 € without the invoice line + the invoice line of the same 40 bags
allocated to the project = 1 022,40 €. After: 511,20 €.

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
from tests.test_warehouse_canonical_c25_cost_at_accept_transit import SUP, _Run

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


# ═══════════════════════════════ the 40 bags example (Р126) ═══════════════════════════════

async def test_40_bags_site_receipt_plus_invoice_is_511_not_1022(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """40 × 12,78 € received on site without the invoice line, then the
    invoice line of the 40 bags allocated to the project → 511,20 € on every
    project report (6b04b568: 1 022,40 €). The office is asked „това ли е?"."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)

    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["provisional_cost"] == pytest.approx(511.20)
    [state] = cost["provisional_receipts"]
    assert state["status_label"] == "чака фактура"
    assert [ln for ln in cost["lines"] if ln.get("provisional")][0]["status_label"] == "чака фактура"

    await _line(db)
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["invoice_cost"] == pytest.approx(511.20)
    assert cost["provisional_held_cost"] == pytest.approx(511.20)
    assert cost["provisional_cost"] == pytest.approx(0.0)
    [state] = cost["provisional_receipts"]
    assert state["status_label"] == "това ли е?"
    assert state["candidate_line_ids"] == [LINE]
    _everywhere(await _all_reports(), 511.20)

    inbox = await _r126().office_inbox(run.tenant_data, T)
    assert [e["movement_id"] for e in inbox["receipts"]] == [rec.movement_id]
    assert [c["id"] for c in inbox["receipts"][0]["candidates"]] == [LINE]


# ═══════════════════════════════ (а) the three office resolutions ═══════════════════════════════

async def test_resolution_link_to_invoice_line_cost_is_the_invoice_once(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Keeper price 13,00 € (Р32) × 40 = 520 €; the invoice says 511,20 €.
    Linking replaces the provisional cost: 511,20 € (the invoice), once. The
    line is then locked like a canonical link (FG-109) and a later canonical
    receipt of the same line is refused (fully linked)."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run, price="13")
    await _line(db)
    out = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                        {"kind": "invoice_line", "invoice_line_id": LINE})
    assert out["resolution"]["kind"] == "invoice_line"
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["provisional_replaced_cost"] == pytest.approx(520.0)
    assert cost["provisional_receipts"][0]["status"] == "resolved_invoice_line"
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


async def test_resolution_warehouse_issue_cost_is_the_warehouse_once(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """The 40 bags came from the company warehouse (10 € FIFO): the canonical
    acceptance on the project is 400 €; the site also recorded them as a
    supplier receipt (511,20 €) → 911,20 € while pending; marked as the
    warehouse issue → 400 €, once."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    await run.receive("40", "10")
    disp = await run.dispatch("40")
    acc = await run.accept(disp, "40")
    rec = await _site_receipt(run)
    assert (await run.cost())["total_cost"] == pytest.approx(911.20)
    with pytest.raises(Exception) as bad:              # a receipt is not a warehouse issue
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                      {"kind": "warehouse_issue",
                                       "warehouse_movement_id": rec.movement_id})
    assert bad.value.detail["error_code"] == "NOT_A_WAREHOUSE_ISSUE"
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                  {"kind": "warehouse_issue",
                                   "warehouse_movement_id": acc.movement_id})
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(400.0)
    assert cost["provisional_receipts"][0]["status"] == "resolved_warehouse_issue"
    _everywhere(await _all_reports(), 400.0)


async def test_resolution_other_explanation_keeps_the_receipt_audited(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """Other explanation (free text): the receipt stays the cost at the keeper's
    price, no longer „чака фактура"; the text is in the AuditEvent. Without a
    text → 400, nothing written."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    with pytest.raises(Exception) as exc:
        await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id, {"kind": "other"})
    assert exc.value.status_code == 400
    await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                  {"kind": "other", "explanation": "Платено в брой от шофьора"})
    cost = await run.cost()
    assert cost["total_cost"] == pytest.approx(511.20)
    assert cost["provisional_cost"] == 0
    assert cost["provisional_receipts"][0]["status"] == "resolved_other"
    ev = await db.audit_events.find_one({"action": "material.site_receipt.resolve"})
    assert ev["reason"] == "Платено в брой от шофьора"
    assert ev["entity_id"] == rec.movement_id


async def test_resolution_is_corrected_never_edited(
        canonical_mongo_db, allow_always_gate, monkeypatch):
    """A second decision without naming the current one → 409; a correction
    (reason + corrects_resolution_id) is a NEW record; the first stays."""
    client, db = canonical_mongo_db
    await _prepare(monkeypatch, db)
    run = _Run(client, allow_always_gate, db)
    rec = await _site_receipt(run)
    await _line(db)
    first = await _r126().resolve_receipt(OFFICE, _key(), rec.movement_id,
                                          {"kind": "other", "explanation": "грешка"})
    assert (await run.cost())["total_cost"] == pytest.approx(1022.40)  # office: not that line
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
                                      {"kind": "other", "explanation": "x"})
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
                                      {"kind": "other", "explanation": "чуждо"})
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
