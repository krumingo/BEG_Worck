"""
5C-C20 — one read path for project material cost and the project material
trail over the CANONICAL warehouse ledger.

Package: ``docs/architecture/tasks/5C-C20_FINANCE_READS_CANONICAL.md``
(F-9, F-10, F-11). CLAUDE.md §7: material cost is recognised ONCE.

Source of truth (no second one is created here; everything is computed at
read time, nothing is stored):

  * COST — the canonical ``material_entries`` projection rows
    (``projection_source=canonical_warehouse_service``) whose
    ``movement_kind`` is a cost kind (``consume`` — 5C-C19 F-7). The
    command service writes that row inside the consume transaction
    (``projections._project_consumption``), so every reader sees the cost
    the moment the consumption commits — no ``POST /material-entries/sync``
    and no ``POST /execution-packages/recompute-material`` is needed.
  * PACKAGE ATTRIBUTION — the row's own ``execution_package_id`` when the
    deterministic rebuild has set it, else the SAME mapping rule the
    rebuild uses (active ``planned_materials`` by ``item_id``, then by
    name), applied at read time. The stored ``execution_packages.
    actual_material_cost`` cache is no longer read by the package reports.
  * QUANTITY TRAIL — the canonical ``warehouse_transactions`` ledger rows
    themselves (``action`` set), tenant-scoped, by location: material
    arriving at the project (acceptance / direct delivery), material
    leaving it (consume / write-off / transfer / quarantine / return).

Legacy rule — 5C-C22 / Р13 (Крум, 06.11.2026), replaces the C20 "any
canonical row → drop all legacy" rule: legacy ``warehouse_transactions``
issue rows (``type`` + ``lines``, no ``action``; their writers are retired,
410) count when they are dated BEFORE the tenant cutover (the first
canonical ledger row, see ``tenant_cutover``); at/after it only canonical
rows count and the legacy amount is reported as ``legacy_excluded_cost``.
Example: 100 legacy before + 30 canonical after = 130, everywhere.
``project_material_cost`` is the ONE helper every finance report uses for
project, package and period material cost.

5C-C21 F-12 (Р10, Крум 06.11.2026): a write-off (брак / загуба) FROM A
PROJECT bucket is project cost — recognised once, by the projector row the
command service writes inside the write-off transaction — and is reported as
its own line, „фира" (``waste_cost``). Readers keep ``material`` = consumption
and add ``waste`` beside it; every total includes both exactly once. A
write-off from a warehouse is not project cost (no row is written).

5C-C25 (Р17, Крум 06.11.2026 — replaces "cost at consumption" of 5C-C18…C24):
project material cost is recognised when the material is ACCEPTED on the
project — the whole accepted quantity, at the exact FIFO layers of 5C-C24
(and on a direct supplier delivery to the project). A return to a warehouse
(or a transfer to another project) reduces it when the lot is accepted at
its destination (Р18). CONSUME_TO_SMR is NOT cost: it only ALLOCATES the
project's cost to SMR / execution packages for reports and budgets. A
write-off from the project („фира", Р10) is already part of the accepted
cost; it stays its own line by reclassifying that value out of „material".

FG-17 (5C-C25, made exact by 5C-C26 per FLOW-043 D-04 / FLOW-009): Path B —
the quantity of a supplier invoice line allocated straight to the project —
is part of THIS helper too, summed with Path A as separate lots. A quantity
allocated to a warehouse is Path A (cost at ACCEPT). A canonical supplier
receipt of the same line (``invoice_line_id``) is the same lot: the canon
wins for the quantity it covers (``invoice_linked_excluded_cost``); an
overlap the data cannot prove is warned, never silently changed. Full rule:
``path_b_split``. The P&L no longer takes ``max(invoice, warehouse)``.

FIX-WH-02 — Р128 (Крум 29.11.2026, „на обект каквото и да дойде — НЕ СЕ ПИШЕ
ЗА РАЗХОД — сигнализира се към офиса, че е дошло количество, към което трябва
да се закачи от документ цена"): a SITE receipt (``receive_from_supplier_to_
project``, direct delivery on the object) records QUANTITY ONLY. Its value —
and every part of a later movement whose FIFO layers come from it (a transfer,
a return, a consumption, a write-off) — is 0 in project cost at the
receipt's own price, linked or not, new or legacy (``site_receipt_origin_parts``);
PR 3 — Р133: a part that moves carries its DOCUMENT's price from site to site
(``_SiteDocumentValuer``, exact cents). Project material cost comes
only from a document: an invoice line allocated to the project (Path B) or a
warehouse issue valued by the documented warehouse acceptance (FIFO, Р17,
Р32 unchanged). A site receipt therefore never „covers" an invoice line. The
office signal „дошло е количество, закачи цена от документ" is
``site_receipt_match``. Р130: our goods always get a price from a document;
the only zero-cost decision is „материал на възложителя" (client-supplied).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.services.official_invoice import OFFICIAL_INVOICE_STATUSES, official_invoice_ids  # noqa: F401  (Р99)

CANONICAL_SOURCE = "canonical_warehouse_service"

# 5C-C25 (Р17) — the `material_entries` kinds that ARE project cost
# (signed `total_value`): acceptance / direct delivery (+), a lot accepted
# away from the project (−).
COST_KINDS: Tuple[str, ...] = ("accept", "return", "transfer_out")
# Allocation-only kinds (value in `movement_value`): consumption per SMR and
# the „фира" line (Р10). Never added to the cost a second time.
ALLOCATION_KINDS: Tuple[str, ...] = ("consume", "write_off")
WASTE_KINDS: Tuple[str, ...] = ("write_off",)
WASTE_LABEL = "фира"

PROJECT_LOCATION_TYPES = ("project", "subproject")

# FIX-WH-02 — Р128: a site receipt is quantity only.
SITE_RECEIPT_ACTION = "receive_from_supplier_to_project"
R128_RULE = "R128_site_receipt_quantity_only"
SITE_RECEIPT_PENDING_LABEL = "чака цена от документ"


def _f(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ───────────────────────── package attribution ─────────────────────────

async def load_planned_mapping(tenant, org_id: str, project_id: str):
    """Active planned materials of the project → (by_item, by_name).

    Same rule as ``material_smr.sync_material_entries`` (first by item_id,
    then by lower-cased name) so read-time and rebuild attribution agree.
    """
    by_item: Dict[str, dict] = {}
    by_name: Dict[str, dict] = {}
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    rows = await org_batch.find_eq(
        tenant, "planned_materials", {"org_id": org_id, "project_id": project_id, "status": "active"},
        {"_id": 0, "id": 1, "item_id": 1, "material_name": 1,
         "execution_package_id": 1, "offer_line_id": 1},
        base={"org_id": org_id, "status": "active"}, path="project_id", value=project_id)
    for pm in rows:
        if pm.get("item_id"):
            by_item[pm["item_id"]] = pm
        name = (pm.get("material_name") or "").lower().strip()
        if name:
            by_name.setdefault(name, pm)
    return by_item, by_name


def resolve_planned(item_id: Optional[str], by_item: dict, by_name: dict) -> Optional[dict]:
    return by_item.get(item_id) or by_name.get((item_id or "").lower().strip())


def resolve_execution_package(entry: dict, by_item: dict, by_name: dict) -> Optional[str]:
    if entry.get("execution_package_id"):
        return entry["execution_package_id"]
    pm = resolve_planned(entry.get("item_id"), by_item, by_name)
    return pm.get("execution_package_id") if pm else None


# ─────────────────────── cutover (5C-C22, Р13) ───────────────────────
#
# Р13 (Крум, 06.11.2026): with a mixed history the project material cost is
# split by the moment the tenant moved to the canonical warehouse. Legacy
# rows BEFORE that moment count; after it only the canonical rows count.
#
# HOW THE CUTOVER MOMENT IS DETERMINED (one rule, read time, nothing stored):
#   cutover_at = ``recorded_at`` of the tenant's FIRST canonical warehouse
#   ledger row (``warehouse_transactions`` with ``action`` set), any action,
#   any location, tenant-scoped.
# Why this source (and not a new stored setting):
#   * the canonical ledger is append-only and ``recorded_at`` is stamped by
#     the server (envelope ``_now_iso``), never by the client — the moment
#     cannot be edited, back-dated or diverge between readers;
#   * it is per tenant (CLAUDE.md §3, database-per-tenant): the legacy
#     writers are retired (410, v6 §12.1) for the whole tenant, so from the
#     first canonical movement on, material can reach a project only through
#     the canon (Rule B accept / direct delivery) — a canonical consumption
#     can never re-cost a legacy issue, so the split is disjoint by time;
#   * no migration, no backfill, no second source of truth: an explicit,
#     hand-set date would be a new consequential write (permission +
#     Approval + AuditEvent) and is NOT introduced here.
# A tenant with no canonical row has no cutover: all its legacy rows count.

CUTOVER_SOURCE = "first_canonical_ledger_row"


def _moment(value: Any) -> Optional[datetime]:
    """ISO string / date string / datetime → aware UTC datetime (or None)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        try:
            if len(text) == 10:          # YYYY-MM-DD (legacy issue_date)
                dt = datetime.strptime(text, "%Y-%m-%d")
            else:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def tenant_cutover(tenant, org_id: str) -> Dict[str, Any]:
    """Р13 cutover of one tenant: its first canonical ledger row (fix-r4: once per org batch)."""
    from app.services import org_batch
    return await org_batch.memo(org_id, ("tenant_cutover", org_id), lambda: _tenant_cutover(tenant, org_id))


async def _tenant_cutover(tenant, org_id: str) -> Dict[str, Any]:
    cursor = tenant.warehouse_transactions.find(
        {"org_id": org_id, "action": {"$exists": True},
         "recorded_at": {"$exists": True}},
        {"_id": 0, "recorded_at": 1, "movement_id": 1, "action": 1},
    ).sort([("recorded_at", 1), ("ledger_sequence", 1), ("movement_id", 1)]).limit(1)
    rows = [row async for row in cursor]
    if not rows:
        return {"cutover_at": None, "cutover_source": CUTOVER_SOURCE,
                "cutover_movement_id": None}
    return {"cutover_at": rows[0].get("recorded_at"),
            "cutover_source": CUTOVER_SOURCE,
            "cutover_movement_id": rows[0].get("movement_id")}


# ───────────────────────────── cost (F-9/F-10, C22) ─────────────────────────────

async def project_cost_rows(tenant, org_id: str, project_id: str) -> List[dict]:
    """Canonical rows of a project, tenant-scoped: the R17 cost rows
    (accept / return / transfer_out) and the allocation rows (consume /
    write_off)."""
    from app.services import org_batch
    base = {"org_id": org_id, "projection_source": CANONICAL_SOURCE,
            "movement_kind": {"$in": list(COST_KINDS) + list(ALLOCATION_KINDS)}}
    return await org_batch.find_eq(tenant, "material_entries", {**base, "project_id": project_id},
                                   {"_id": 0}, base=base, path="project_id", value=project_id)


# ─────────────── Path B (FG-17, 5C-C26 — FLOW-043 D-04, FLOW-009) ───────────────
#
# FLOW-009 „Разход по обект — без двойно броене": Path A (supplier →
# warehouse → project, cost at ACCEPT, Р17) and Path B (supplier invoice
# line allocated straight to the project). ONE lot can never become cost
# along both paths.
#
# 5C-C26 rule, applied per invoice line L and project P (read time,
# nothing stored):
#   1. Only the quantity of L allocated DIRECTLY to P is Path B
#      (``allocations[]`` entries ``type=project, ref_id=P``; a line without
#      ``allocations[]`` keeps its deprecated single allocation
#      ``allocation_type/allocation_ref_id`` for its whole qty). A quantity
#      allocated to a warehouse is Path A — cost only at ACCEPT (Р17). A
#      stale deprecated ``allocation_type=project`` on a line whose
#      ``allocations[]`` says otherwise is NOT Path B (``/allocate`` replaces
#      ``allocations[]`` only).
#   2. PROVEN LINK — a canonical supplier receipt into a WAREHOUSE
#      (``receive_from_supplier``) whose ``invoice_line_id`` is L. That
#      receipt is the lot of L; the warehouse (canonical) side wins and L
#      counts only for the quantity no receipt covers. FIX-WH-02 / Р128: a
#      SITE receipt (``receive_from_supplier_to_project``) is quantity only
#      and never covers — L is the cost of that lot, linked or not:
#        covered(P) = receipts of L into a warehouse beyond L's own
#                     warehouse allocation (goods L allocated to projects but
#                     that physically went through the warehouse) — only
#                     when P is L's ONLY project allocation;
#        Path B(P)  = (allocated(P) − covered(P), ≥ 0) × L's own unit price
#                     (line_total_ex_vat / qty — no averaging across lots).
#      Other canonical rows that reference L (no receipt does) prove the
#      link but not the quantity: the whole P part goes through the canon.
#      Quantities are compared only when L's unit equals the receipts'
#      unit; otherwise (or when L has no qty) the link wins for the whole P
#      part. No link → L counts; a site receipt adds nothing (Р128).
#   3. NO PROVABLE LINK where an overlap is possible — the line stays
#      counted (no silent change of the sum) and an integrity warning is
#      raised (``path_b_warnings``; shown by GET
#      /warehouse/canonical/integrity-warnings):
#        PATH_B_LEGACY_OVERLAP_UNPROVEN — a counted Path B line and a counted
#          pre-cutover legacy issue (Р13) of the same project with the same
#          material name: legacy issues carry no invoice-line / lot
#          reference, so the data cannot prove or refute the overlap;
#        PATH_B_LINK_QTY_UNVERIFIED — a link exists but the quantity cannot
#          be compared (unit differs / no qty / non-receipt reference): the
#          canon won for the whole P part, a remainder may be missing;
#        PATH_B_LINK_AMBIGUOUS — warehouse receipts of L exceed its warehouse
#          allocation but L is split over several projects: which project's
#          part went through the warehouse is not in the data.
#        PATH_B_LINK_PROJECT_CONFLICT (5C-C26l, Codex F-55-C26-02) — L was
#          delivered directly into ANOTHER project than it is allocated to
#          (legacy data; new ones are refused 422): the lot counts once, on
#          the canonical destination; raised on both projects.
#        PATH_B_LINK_OVER_LINE (5C-C26l Addendum L, FG-108) — the linked
#          supplier receipts of L (warehouse + direct) exceed L's quantity
#          (legacy data; new ones are refused 422 INVOICE_LINE_QTY_EXCEEDED):
#          the excess is the same lot a second time. It is taken off the
#          direct deliveries of L, newest first (the warehouse lot is stock
#          with FIFO layers, accepted / issued through the canon), as a
#          negative ``over_link_exclusion`` line at the delivery's moment —
#          the lot counts once. Warehouse-only excess changes no project
#          cost (stock) and is warned on the integrity screen.

PATH_B_RECEIPT_ACTIONS: Tuple[str, ...] = (
    "receive_from_supplier", "receive_from_supplier_to_project")
PATH_B_RULE = "C26_one_path_per_lot"


def _norm_unit(unit: Any) -> str:
    return " ".join(str(unit or "").lower().split())


def _norm_name(name: Any) -> str:
    return " ".join(str(name or "").casefold().split())


def effective_allocations(line: dict) -> List[dict]:
    """``allocations[]`` of an invoice line; a line without it keeps its
    deprecated single allocation for the whole qty (``qty`` None = whole
    line, quantity unknown) — the same reading as
    ``routes.invoice_lines.normalize_allocations``."""
    allocs = line.get("allocations") or []
    if allocs:
        out = []
        for a in allocs:
            out.append({"type": a.get("type"),
                        "ref_id": a.get("ref_id") or a.get("refId"),
                        "qty": _f(a.get("qty"))})
        return out
    if line.get("allocation_type") and line.get("allocation_ref_id"):
        return [{"type": line["allocation_type"],
                 "ref_id": line["allocation_ref_id"],
                 "qty": _f(line.get("qty"))}]
    return []


def _line_project_refs(line: dict) -> List[Any]:
    """fix-r4 — the project ids ``project_allocated_invoice_lines`` matches ``line`` for:
    ``allocations`` $elemMatch {type project, ref_id P}, or allocation_type project +
    allocation_ref_id P (the same ``$or``, read on the stored document)."""
    from app.services.org_batch import elem_match_values, path_values
    refs = elem_match_values(line, "allocations", {"type": "project"}, "ref_id")
    if "project" in path_values(line, "allocation_type"):
        refs += path_values(line, "allocation_ref_id")
    return refs


def _embedded_project_refs(inv: dict) -> List[Any]:
    """fix-r4 — the project ids ``project_embedded_invoice_lines`` matches ``inv`` for."""
    from app.services.org_batch import elem_match_values, path_values
    return (path_values(inv, "lines.project_id")
            + elem_match_values(inv, "lines.allocations", {"type": "project"}, "ref_id")
            + elem_match_values(inv, "lines.allocations", {"type": "project"}, "refId"))


# FIX-MAT-01 / FIX-MAT-02 (Р99, Крум 16.11.2026): a supplier invoice line is
# project material cost (Path B) and project input VAT only while its invoice
# is OFFICIALLY ENTERED — the one rule of ``app.services.official_invoice``
# (status not Draft, not Cancelled; a line whose invoice is missing in the
# tenant does not count either). Its lines stay untouched (no hard delete, no
# migration); the readers skip them.


async def project_allocated_invoice_lines(tenant, org_id: str, project_id: str,
                                          projection: Dict[str, int]) -> List[dict]:
    """THE selection of supplier invoice lines that may become project
    material cost (Path B) or project input VAT: ANY allocation to the
    project (``allocations[]`` or the deprecated single allocation), and the
    parent invoice is officially entered (Р99 — FIX-MAT-02; FIX-MAT-01 for
    Cancelled). Every such reader goes through here so the cost and the VAT
    cannot diverge."""
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    rows = await org_batch.find_indexed(
        tenant, "invoice_lines",
        {"org_id": org_id,
         "$or": [
             {"allocations": {"$elemMatch": {"type": "project", "ref_id": project_id}}},
             {"allocation_type": "project", "allocation_ref_id": project_id},
         ]},
        {**projection, "_id": 0, "invoice_id": 1},
        base={"org_id": org_id}, index_name="line_projects", index=_line_project_refs,
        need=("allocations", "allocation_type", "allocation_ref_id"), values=[project_id])
    official = await official_invoice_ids(tenant, org_id, (r.get("invoice_id") for r in rows))
    rows = [r for r in rows if r.get("invoice_id") in official]
    rows = rows + await project_embedded_invoice_lines(tenant, org_id, project_id)
    # Р168 (CLAUDE.md §7, cost once): a supplier's advance invoice counts only for what is
    # not yet deducted by a final invoice (``advance_offsets``); the final counts in full.
    # Read time only — the lines are not changed.
    from app.services.advance_offset import received_cost_share, scale_line_amounts
    share = await received_cost_share(tenant, org_id, (r.get("invoice_id") for r in rows))
    if share:
        rows = [scale_line_amounts(dict(r), share[r["invoice_id"]])
                if r.get("invoice_id") in share else r for r in rows]
    return rows


async def project_embedded_invoice_lines(tenant, org_id: str, project_id: str) -> List[dict]:
    """FIX-MAT-03 (F1-3) — the lines of a supplier invoice made in the finance
    UI live EMBEDDED in ``invoices.lines[]`` (``POST /finance/invoices``,
    ``PUT /finance/invoices/{id}/lines``); they are the same invoice lines and
    are selected by the SAME rule as the ``invoice_lines`` documents above:
    a supplier (Received) invoice, officially entered (Р99), the line
    allocated to the project (its ``allocations[]``, else its ``project_id``
    — ``invoice_allocation.embedded_as_line``; the Р45 header destination is
    already written on the line by the writers, no header fallback here).

    ONE representation per invoice (FG-200 precedence,
    ``invoice_allocation.invoices_with_line_docs``): an invoice that has any
    ``invoice_lines`` document is read from those only, so a line is never
    counted from both — the same precedence ``received_line_allocations``
    (dashboards / company reports) uses, so every screen shows one number.
    Read time only; nothing is stored, no migration."""
    from app.services.invoice_allocation import embedded_line_doc, invoices_with_line_docs
    from app.services.official_invoice import official_status_query
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    base = {"org_id": org_id, "direction": "Received", "status": official_status_query()}
    invoices = await org_batch.find_indexed(
        tenant, "invoices",
        {**base,
         "$or": [{"lines.project_id": project_id},
                 {"lines.allocations": {"$elemMatch": {"type": "project", "ref_id": project_id}}},
                 {"lines.allocations": {"$elemMatch": {"type": "project", "refId": project_id}}}]},
        {"_id": 0, "id": 1, "lines": 1, "vat_percent": 1, "created_at": 1, "issue_date": 1},
        base=base, index_name="embedded_line_projects", index=_embedded_project_refs,
        need=("lines",), values=[project_id])
    if not invoices:
        return []
    with_docs = await invoices_with_line_docs(tenant, org_id, (i.get("id") for i in invoices))
    out: List[dict] = []
    for inv in invoices:
        if not inv.get("id") or inv["id"] in with_docs:
            continue
        for i, el in enumerate(inv.get("lines") or []):
            if not isinstance(el, dict):
                continue
            doc = embedded_line_doc(inv, el, i)
            if any(a["type"] == "project" and a["ref_id"] == project_id
                   for a in effective_allocations(doc)):
                out.append(doc)
    return out


async def project_invoice_lines(tenant, org_id: str, project_id: str) -> List[dict]:
    """Path B candidates: supplier invoice lines with ANY allocation to the
    project (``allocations[]`` or the deprecated single allocation), from an
    officially entered invoice (Р99)."""
    return await project_allocated_invoice_lines(
        tenant, org_id, project_id,
        {"id": 1, "line_total_ex_vat": 1, "description": 1, "unit": 1,
         "qty": 1, "created_at": 1, "invoice_id": 1, "allocations": 1,
         "allocation_type": 1, "allocation_ref_id": 1,
         # FIX-PNL-01 (PARI-03 / SKLAD-03): the line's kind decides whether
         # it is material (Path B) or a subcontractor's invoice line.
         "cost_category": 1})


# FIX-PNL-01 (PARI-03 / SKLAD-03; CLAUDE.md §7 „a cost is recognised once",
# FLOW-020 „only direct materials … are compared with the material budget",
# FLOW-021 the subcontractor cost is the package / act): a supplier invoice
# line whose ``cost_category`` is ``Subcontract`` is the invoice of a
# subcontractor. It is NOT project material cost. It is kept apart
# (``subcontract_invoice_cost`` / ``subcontract_invoice_lines``) and the
# subcontract readers decide, by ONE rule
# (``subcontract_cost.subcontract_invoice_fallback``), whether it is the
# project's subcontract cost (only when the project has no subcontractor
# package — then the invoice is the only record of that cost) or already
# inside the package / act / payment figure. Every other category (Materials,
# Labor, Other, none) is read exactly as before (Р107 debt unchanged).
SUBCONTRACT_COST_CATEGORY = "Subcontract"


def is_subcontract_line(line: dict) -> bool:
    return (line or {}).get("cost_category") == SUBCONTRACT_COST_CATEGORY


async def project_input_vat(tenant, org_id: str, project_id: str) -> float:
    """5C-C26 Addendum B — input VAT of the supplier invoice lines allocated
    to the project, selected by the SAME rule as Path B (``allocations[]``,
    or the deprecated single allocation for a line without it): the line's
    ``vat_amount`` × the share of its qty allocated to the project. A stale
    deprecated ``allocation_type=project`` on a line re-allocated elsewhere
    adds nothing. VAT is a tax fact of the allocation, not a cost lot, so a
    canonical receipt of the line does not change it. A line of an invoice
    that is not officially entered (Draft / Cancelled, Р99) adds nothing
    (same selection)."""
    rows = await project_allocated_invoice_lines(
        tenant, org_id, project_id,
        {"qty": 1, "vat_amount": 1, "allocations": 1,
         "allocation_type": 1, "allocation_ref_id": 1})
    total = 0.0
    for line in rows:
        vat = float(line.get("vat_amount", 0) or 0)
        mine = [a for a in effective_allocations(line)
                if a["type"] == "project" and a["ref_id"] == project_id]
        if not mine:
            continue
        qty = _f(line.get("qty"))
        if qty and qty > 0 and all(a["qty"] is not None for a in mine):
            total += vat * min(sum(a["qty"] for a in mine), qty) / qty
        else:
            total += vat
    return round(total, 2)


async def ledger_invoice_line_links(tenant, org_id: str, ids: List[str]) -> Dict[str, List[dict]]:
    """Canonical ledger rows that reference each invoice line
    (``invoice_line_id``), tenant-scoped."""
    out: Dict[str, List[dict]] = {}
    if not ids:
        return out
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    base = {"org_id": org_id, "action": {"$exists": True}}
    rows = await org_batch.find_many(
        tenant, "warehouse_transactions", {**base, "invoice_line_id": {"$in": ids}},
        {"_id": 0, "invoice_line_id": 1, "action": 1, "quantity": 1, "unit": 1,
         "destination": 1, "movement_id": 1,
         # 5C-C26l Addendum L (FG-108): order + value of an over-linked lot.
         "ledger_sequence": 1, "unit_value": 1, "total_value": 1, "recorded_at": 1,
         # 5C-C26k (F-55-C26-01): the server-bound project of the movement —
         # for a subproject destination, its DB-resolved parent (FG-38).
         "project_id": 1},
        base=base, path="invoice_line_id", values=ids)
    for row in rows:
        out.setdefault(row["invoice_line_id"], []).append(row)
    return out


async def ledger_invoice_line_ids(tenant, org_id: str, ids: List[str]) -> set:
    """Invoice line ids that a canonical ledger row references."""
    return set((await ledger_invoice_line_links(tenant, org_id, ids)).keys())


def path_b_split(line: dict, project_id: str, links: List[dict]) -> Dict[str, Any]:
    """5C-C26 — the Path B part of one invoice line for one project.

    Returns ``counted_value`` / ``covered_value`` (linked, through the
    canon) / ``path_a_value`` (allocated elsewhere, e.g. a warehouse) and
    ``warning`` (code or None). Pure function of the line and its links."""
    total_value = float(line.get("line_total_ex_vat", 0) or 0)
    line_qty = _f(line.get("qty"))
    allocs = effective_allocations(line)
    proj_allocs = [a for a in allocs if a["type"] == "project"]
    mine = [a for a in proj_allocs if a["ref_id"] == project_id]
    wh_alloc = sum(a["qty"] or 0.0 for a in allocs if a["type"] == "warehouse")
    path_a_value = (total_value / line_qty * wh_alloc
                    if line_qty is not None and line_qty > 0 else 0.0)
    if not mine:
        return {"counted_value": 0.0, "covered_value": 0.0,
                "path_a_value": path_a_value, "allocated_qty": 0.0,
                "counted_qty": 0.0, "warning": None, "link": "none"}
    unit_known = line_qty is not None and line_qty > 0 \
        and all(a["qty"] is not None for a in mine)
    if unit_known:
        unit_price = total_value / line_qty
        alloc_qty = sum(a["qty"] for a in mine)
        alloc_value = unit_price * alloc_qty
    else:
        unit_price = None
        alloc_qty = line_qty or 0.0
        alloc_value = total_value

    def _out(counted_value, warning=None, link="none", counted_qty=None):
        counted_value = max(min(counted_value, alloc_value), 0.0)
        return {"counted_value": counted_value,
                "covered_value": alloc_value - counted_value,
                "path_a_value": path_a_value, "allocated_qty": alloc_qty,
                "counted_qty": alloc_qty if counted_qty is None else counted_qty,
                "warning": warning, "link": link}

    def _is_to(row, pid):
        dst = row.get("destination") or {}
        if dst.get("location_type") == "project":
            return dst.get("location_id") == pid
        if dst.get("location_type") == "subproject":
            # 5C-C26k (Codex F-55-C26-01): a subproject's id is not its
            # project's id — the movement carries the server-bound parent
            # (CommandService._bind_subproject_parent, FG-38).
            return row.get("project_id") == pid
        return False

    # FIX-WH-02 — Р128: a site receipt (direct delivery) is quantity only, so
    # it never covers the line — the document (this line) is the cost. A
    # delivery of L into ANOTHER project beyond that project's allocation of L
    # is still warned (5C-C26l, PATH_B_LINK_PROJECT_CONFLICT); the lot is
    # costed where the line is allocated.
    site = [r for r in links if r.get("action") == SITE_RECEIPT_ACTION]
    links = [r for r in links if r.get("action") != SITE_RECEIPT_ACTION]
    to_other: Dict[Any, float] = {}
    for r in site:
        if not _is_to(r, project_id):
            q = r.get("project_id") or (r.get("destination") or {}).get("location_id")
            to_other[q] = to_other.get(q, 0.0) + (_f(r.get("quantity")) or 0.0)
    conflict = any(
        qty - sum(a["qty"] or 0.0 for a in proj_allocs if a["ref_id"] == q) > 1e-9
        for q, qty in to_other.items())
    conflict_code = "PATH_B_LINK_PROJECT_CONFLICT" if conflict else None
    if not links:
        return _out(alloc_value, conflict_code,
                    "site_receipt" if site else "none")   # the document counts
    receipts = [r for r in links if r.get("action") in PATH_B_RECEIPT_ACTIONS]
    line_unit = _norm_unit(line.get("unit"))
    comparable = (unit_known and receipts
                  and all(_norm_unit(r.get("unit")) == line_unit for r in receipts))
    if not comparable:
        # Proven link, quantity not comparable: the canon wins the whole part.
        return _out(0.0, "PATH_B_LINK_QTY_UNVERIFIED", "proven", 0.0)

    to_warehouse = sum(_f(r.get("quantity")) or 0.0 for r in receipts
                       if r.get("action") == "receive_from_supplier")
    excess = max(to_warehouse - wh_alloc, 0.0)
    covered = 0.0
    warning = None
    only_me = all(a["ref_id"] == project_id for a in proj_allocs)
    if excess > 0:
        if only_me:
            covered += excess
        else:
            warning = "PATH_B_LINK_AMBIGUOUS"
    warning = conflict_code or warning
    covered = min(covered, alloc_qty)
    uncovered = alloc_qty - covered
    return _out(uncovered * unit_price, warning,
                "proven" if covered > 0 else "none", uncovered)


async def project_link_conflicts(tenant, org_id: str, project_id: str) -> List[dict]:
    """5C-C26l (Codex F-55-C26-02) — the destination side: canonical direct
    deliveries into THIS project that carry an invoice line allocated to it
    for less than was delivered (or not at all). The lot is counted here (the
    canon); the warning makes the conflicting allocation visible."""
    delivered: Dict[str, float] = {}
    units: Dict[str, set] = {}
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    _base = {"org_id": org_id, "action": "receive_from_supplier_to_project",
             "invoice_line_id": {"$nin": [None, ""]}}
    for row in await org_batch.find_eq(
            tenant, "warehouse_transactions", {**_base, "project_id": project_id},
            {"_id": 0, "invoice_line_id": 1, "quantity": 1, "unit": 1},
            base=_base, path="project_id", value=project_id):
        lid = row["invoice_line_id"]
        delivered[lid] = delivered.get(lid, 0.0) + (_f(row.get("quantity")) or 0.0)
        units.setdefault(lid, set()).add(_norm_unit(row.get("unit")))
    if not delivered:
        return []
    out = []
    for line in await org_batch.find_many(
            tenant, "invoice_lines", {"org_id": org_id, "id": {"$in": sorted(delivered)}}, {"_id": 0},
            base={"org_id": org_id}, path="id", values=sorted(delivered)):
        lid = line.get("id")
        mine = [a for a in effective_allocations(line)
                if a["type"] == "project" and a["ref_id"] == project_id]
        if mine and any(a["qty"] is None for a in mine):
            continue                       # whole-line allocation: not comparable
        allocated = sum(a["qty"] or 0.0 for a in mine)
        comparable = units.get(lid, set()) <= {_norm_unit(line.get("unit")), ""}
        if allocated == 0 or (comparable and delivered[lid] > allocated):
            out.append({"code": "PATH_B_LINK_PROJECT_CONFLICT", "project_id": project_id,
                        "invoice_line_id": lid, "invoice_id": line.get("invoice_id"),
                        "description": line.get("description"),
                        "delivered_qty": delivered[lid], "allocated_qty": allocated,
                        "rule": PATH_B_RULE})
    missing = set(delivered) - {w["invoice_line_id"] for w in out} - {
        ln_id async for ln_id in _existing_line_ids(tenant, org_id, delivered)}
    for lid in sorted(missing):            # line unknown in this tenant
        out.append({"code": "PATH_B_LINK_PROJECT_CONFLICT", "project_id": project_id,
                    "invoice_line_id": lid, "delivered_qty": delivered[lid],
                    "allocated_qty": 0.0, "rule": PATH_B_RULE})
    return out


def over_linked_lines(line: dict, links: List[dict]) -> Optional[Dict[str, Any]]:
    """5C-C26l Addendum L (FG-108) — for one invoice line and its canonical
    links: None, or {excess_qty, exclusions: [{row, qty}]} when the linked
    supplier receipts exceed the line's quantity (comparable units only).
    The excess is assigned to the direct deliveries, newest first."""
    line_qty = _f(line.get("qty"))
    if line_qty is None or line_qty <= 0:
        return None
    unit = _norm_unit(line.get("unit"))
    receipts = [r for r in links if r.get("action") in PATH_B_RECEIPT_ACTIONS]
    if not receipts or any(_norm_unit(r.get("unit")) not in ("", unit) for r in receipts):
        return None
    excess = sum(_f(r.get("quantity")) or 0.0 for r in receipts) - line_qty
    if excess <= 1e-9:
        return None
    out = {"excess_qty": excess, "exclusions": []}
    directs = sorted((r for r in receipts
                      if r.get("action") == "receive_from_supplier_to_project"),
                     key=lambda r: (r.get("ledger_sequence") or 0, r.get("movement_id") or ""),
                     reverse=True)
    left = excess
    for r in directs:
        if left <= 1e-9:
            break
        take = min(left, _f(r.get("quantity")) or 0.0)
        if take > 0:
            out["exclusions"].append({"row": r, "qty": take})
            left -= take
    return out


def _row_unit_value(row: dict) -> float:
    uv = _f(row.get("unit_value"))
    if uv is not None:
        return uv
    qty, total = _f(row.get("quantity")), _f(row.get("total_value"))
    return (total / qty) if qty and total is not None else 0.0


async def project_over_link_exclusions(tenant, org_id: str, project_id: str):
    """FG-108 legacy data — (exclusion lines, warnings) of THIS project: the
    over-linked quantity of its linked direct deliveries."""
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    _base = {"org_id": org_id, "action": "receive_from_supplier_to_project",
             "invoice_line_id": {"$nin": [None, ""]}}
    ids = sorted({lid for lid in await org_batch.distinct_many(
        tenant, "warehouse_transactions", "invoice_line_id", {**_base, "project_id": project_id},
        base=_base, path="project_id", values=[project_id]) if lid})
    if not ids:
        return [], []
    links = await ledger_invoice_line_links(tenant, org_id, ids)
    exclusions, warnings = [], []
    for line in await org_batch.find_many(
            tenant, "invoice_lines", {"org_id": org_id, "id": {"$in": ids}},
            {"_id": 0, "id": 1, "qty": 1, "unit": 1, "invoice_id": 1, "description": 1},
            base={"org_id": org_id}, path="id", values=ids):
        over = over_linked_lines(line, links.get(line["id"], []))
        if not over:
            continue
        # FIX-WH-02 — Р128: the direct deliveries carry no cost, the line
        # counts once by itself; the over-link stays a warning, no exclusion
        # line is needed (it would make the cost negative).
        mine = [e for e in over["exclusions"] if e["row"].get("project_id") == project_id]
        warnings.append({
            "code": "PATH_B_LINK_OVER_LINE", "project_id": project_id,
            "invoice_line_id": line["id"], "invoice_id": line.get("invoice_id"),
            "description": line.get("description"),
            "line_qty": _f(line.get("qty")), "excess_qty": round(over["excess_qty"], 4),
            "excluded_qty": round(sum(e["qty"] for e in mine), 4),
            "linked_movement_ids": sorted(r.get("movement_id") for r in links.get(line["id"], [])
                                          if r.get("movement_id")),
            "rule": PATH_B_RULE,
        })
    return exclusions, warnings


async def tenant_over_linked_warnings(tenant, org_id: str) -> List[dict]:
    """FG-108 — every over-linked invoice line of the tenant (integrity
    screen), including warehouse-only excess (no project cost changed)."""
    ids = sorted({lid for lid in await tenant.warehouse_transactions.distinct(
        "invoice_line_id", {"org_id": org_id, "action": {"$in": list(PATH_B_RECEIPT_ACTIONS)},
                            "invoice_line_id": {"$nin": [None, ""]}}) if lid})
    if not ids:
        return []
    links = await ledger_invoice_line_links(tenant, org_id, ids)
    out = []
    async for line in tenant.invoice_lines.find(
            {"org_id": org_id, "id": {"$in": ids}},
            {"_id": 0, "id": 1, "qty": 1, "unit": 1, "invoice_id": 1, "description": 1}):
        over = over_linked_lines(line, links.get(line["id"], []))
        if over:
            out.append({"code": "PATH_B_LINK_OVER_LINE", "project_id": None,
                        "invoice_line_id": line["id"], "invoice_id": line.get("invoice_id"),
                        "description": line.get("description"),
                        "line_qty": _f(line.get("qty")),
                        "excess_qty": round(over["excess_qty"], 4),
                        "rule": PATH_B_RULE})
    return out


async def _existing_line_ids(tenant, org_id, ids):
    from app.services import org_batch
    for line in await org_batch.find_many(
            tenant, "invoice_lines", {"org_id": org_id, "id": {"$in": sorted(ids)}}, {"_id": 0, "id": 1},
            base={"org_id": org_id}, path="id", values=sorted(ids)):
        yield line["id"]


async def legacy_issue_rows(tenant, org_id: str, project_id: str) -> List[dict]:
    """Legacy (pre-canon) issue rows of a project: ``type=issue``, no ``action``."""
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    base = {"org_id": org_id, "type": "issue", "action": {"$exists": False}}
    return await org_batch.find_eq(tenant, "warehouse_transactions", {**base, "project_id": project_id},
                                   {"_id": 0, "id": 1, "lines": 1, "created_at": 1, "issue_date": 1},
                                   base=base, path="project_id", value=project_id)


def legacy_line_value(line: dict) -> float:
    """Value of one legacy issue line. The retired writer stored
    ``total_price`` (= qty_issued × unit_price); older rows carry
    ``unit_cost``. One rule for every reader."""
    if line.get("total_price") is not None:
        return float(line.get("total_price") or 0)
    unit = line.get("unit_cost")
    if unit is None:
        unit = line.get("unit_price")
    return float(unit or 0) * float(line.get("qty_issued", 0) or 0)


def legacy_issue_cost(txns: Iterable[dict]) -> float:
    total = 0.0
    for txn in txns:
        for line in txn.get("lines", []) or []:
            total += legacy_line_value(line)
    return round(total, 2)


def legacy_moment(txn: dict) -> Optional[datetime]:
    """When a legacy row happened: server ``created_at``, else ``issue_date``."""
    return _moment(txn.get("created_at")) or _moment(txn.get("issue_date"))


def canonical_moment(row: dict) -> Optional[datetime]:
    return (_moment(row.get("recorded_at")) or _moment(row.get("consumed_at"))
            or _moment(row.get("written_off_at")))


def period_of(moment: Optional[datetime]) -> Optional[str]:
    return moment.strftime("%Y-%m") if moment else None


async def site_receipt_origin_parts(tenant, org_id: str, movement_ids: Iterable[str]
                                    ) -> Dict[str, Dict[str, Tuple[float, float]]]:
    """FIX-WH-02 — Р128 / PR 3 — Р133: per movement, the parts of its FIFO
    layers that come from a SITE receipt (``receive_from_supplier_to_project``),
    followed through every acceptance (an acceptance re-opens the dispatched
    layers, ``fifo.inbound_layer_parts``: part ``n`` = its
    ``layer_allocations[n-1]``), grouped by the site receipt they come from:
    ``{movement_id: {receipt_movement_id: (quantity, value at the receipt's
    own price)}}``. A site receipt itself → its whole quantity / value. The
    receipt's own price is never project cost (Р128, quantity only); the
    document price of each part is applied by ``project_material_cost``
    (Р133). A warehouse lot (Р32 price, Р17 FIFO) is not a part here."""
    ledger: Dict[str, dict] = {}
    asked: set = set()
    todo = {m for m in movement_ids if m}
    while todo:
        asked |= todo
        from app.services import org_batch   # fix-r4: one company-wide read in an org batch
        found = await org_batch.find_many(        # (tenant_id, movement_id) index
            tenant, "warehouse_transactions",
            {"org_id": org_id, "tenant_id": org_id,
             # the partial unique index (tenant_id, movement_id) needs $type in the query
             "movement_id": {"$in": sorted(todo), "$type": "string"}},
            {"_id": 0, "movement_id": 1, "action": 1, "quantity": 1, "unit_value": 1,
             "total_value": 1, "layer_allocations": 1},
            base={"org_id": org_id, "tenant_id": org_id, "movement_id": {"$type": "string"}},
            path="movement_id", values=sorted(todo))
        todo = set()
        for r in found:
            ledger[r["movement_id"]] = r
            for a in r.get("layer_allocations") or []:
                src = a.get("source_movement_id")
                if src and src not in asked:
                    todo.add(src)

    memo: Dict[Tuple[str, int], Optional[str]] = {}

    def site_root(mid: str, part: int, depth: int = 0) -> Optional[str]:
        """The site receipt a layer part comes from, or None (a warehouse lot)."""
        key = (mid, part)
        if key in memo:
            return memo[key]
        memo[key] = None                                    # cycle guard
        row = ledger.get(mid)
        out = None
        if row is not None and depth < 64:
            if row.get("action") == SITE_RECEIPT_ACTION:
                out = mid
            else:
                allocs = row.get("layer_allocations") or []
                if 1 <= part <= len(allocs):
                    a = allocs[part - 1]
                    out = site_root(str(a.get("source_movement_id")),
                                    int(a.get("layer_sequence") or 1), depth + 1)
        memo[key] = out
        return out

    out: Dict[str, Dict[str, Tuple[float, float]]] = {}
    for mid in {m for m in movement_ids if m}:
        row = ledger.get(mid)
        if row is None:
            continue
        allocs = row.get("layer_allocations") or []
        if row.get("action") == SITE_RECEIPT_ACTION:
            total = _f(row.get("total_value"))
            if total is None and allocs:
                total = sum((_f(a.get("quantity")) or 0.0) * (_f(a.get("unit_value")) or 0.0)
                            for a in allocs)
            if total is None:
                total = (_f(row.get("quantity")) or 0.0) * (_f(row.get("unit_value")) or 0.0)
            out[mid] = {mid: (abs(_f(row.get("quantity")) or 0.0), abs(total))}
            continue
        parts: Dict[str, Tuple[float, float]] = {}
        for a in allocs:
            root = site_root(str(a.get("source_movement_id")), int(a.get("layer_sequence") or 1))
            if root is None:
                continue
            q = abs(_f(a.get("quantity")) or 0.0)
            v = q * abs(_f(a.get("unit_value")) or 0.0)
            pq, pv = parts.get(root, (0.0, 0.0))
            parts[root] = (pq + q, pv + v)
        if parts:
            out[mid] = parts
    return out


# ── PR 3 — Р133 (Крум 01.12.2026): the cost of a material is on the site where
# it is. A site receipt gets its price from a document (Р128 / Р130): the
# invoice line it names (at entry, or the office's decision) or the warehouse
# issue the office pointed to. When part of it moves to another project
# (transfer + acceptance, a return to a warehouse and a later issue, any
# chain), the cost of that part moves with it, at the price of the SAME
# document — taken off the origin, added on the destination: counted once
# (CLAUDE §7). The document is still counted where it is (Path B on the
# receipt's project, or the warehouse issue there); only the moved part is
# re-sited, by the movement rows that already move the quantity. No document
# yet (signal open), a document that is no longer official (Р99, reopened) or
# „материал на възложителя" (Р130) → 0 € on every site. Read time only, no
# ledger row is written or rewritten.
#
# Cents (AUDIT-2 #2): the document amount of a receipt (unit price × its
# quantity, rounded once) is handed down its FIFO layers with RUNNING totals:
# every take from a layer gets round(V·(c+q)/Q) − round(V·c/Q), in ledger
# order, and an acceptance opens its layers with exactly the value its
# dispatch took. So no cent is created or lost on any path (a return to a
# warehouse and piecewise issues included): the sites plus the stock always
# add up to the document amount exactly. Which site gets a rounding cent
# follows the running total of the receipt's layer (the order of the takes),
# e.g. 3 for 100,00 €, 1 consumed then 1 moved → the move gets 33,34, the
# origin keeps 66,66.
#
# Cycles (AUDIT-2 round 3): a warehouse issue that is itself made of site
# receipts is no document (new office links to one are refused 422); on old
# data, a part of it that leads back to a receipt already on the path is
# valued 0 € — never the receiver's own price (Р128) — and every value
# depends only on (receipt, path), never on the order of evaluation.
R133_RULE = "R133_cost_follows_the_material"

#: Р133 — a row's sign comes from its KIND, never from its stored value (a
#: site receipt at the default price 0 makes the stored value −0.0).
OUTGOING_COST_KINDS = ("return", "transfer_out")


def _take(layer: list, q: float) -> float:
    """Running-total cents of a take of ``q`` from ``layer`` = [Q, V, taken]."""
    total_q, total_v, cum = layer
    if total_q <= 0:
        return 0.0
    before = round(total_v * cum / total_q, 2)
    after = round(total_v * (cum + q) / total_q, 2)
    layer[2] = cum + q
    return round(after - before, 2)


_TREE_ROW_FIELDS = {"_id": 0, "movement_id": 1, "action": 1, "layer_allocations": 1,
                    "dispatch_movement_id": 1, "ledger_sequence": 1, "recorded_at": 1}


class _SiteDocumentValuer:
    """Р133 — the document value of every movement part that comes from a site
    receipt. ``preload`` reads everything a set of receipts needs in a FEW
    batched, indexed queries (the receipts, their decisions, their invoice
    lines, every ledger row below them — ``wh_movements_layer_source``); the
    trees are then computed in memory, memoised by (receipt, path)."""

    def __init__(self, tenant, org_id: str):
        self.tenant, self.org_id = tenant, org_id
        self._roots: Dict[str, dict] = {}          # receipt → its ledger row
        self._refs: Dict[str, Dict[str, Any]] = {}  # receipt → its document
        self._rows: Dict[str, dict] = {}           # every ledger row below the receipts
        self._issues: Dict[str, dict] = {}         # warehouse issue rows (documents)
        self._issue_parts: Dict[str, Dict[str, Tuple[float, float]]] = {}
        self._ordered: Optional[List[dict]] = None
        self._memo: Dict[Tuple[str, frozenset], Dict[str, float]] = {}

    async def preload(self, roots: Iterable[str]) -> None:
        from app.services import site_receipt_match as srm
        pending = sorted({r for r in roots if r and r not in self._roots})
        while pending:
            async for r in self.tenant.warehouse_transactions.find(
                    {"tenant_id": self.org_id, "movement_id": {"$in": pending, "$type": "string"}},
                    {"_id": 0, "movement_id": 1, "quantity": 1, "item_id": 1,
                     "invoice_line_id": 1}):
                self._roots[r["movement_id"]] = r
            for rid in pending:
                self._roots.setdefault(rid, {"movement_id": rid})
            heads = await srm.current_resolutions(self.tenant, self.org_id, pending)
            cand = set()
            for rid in pending:
                ll = self._roots[rid].get("invoice_line_id")
                if ll:
                    cand.add(ll)
                h = heads.get(rid) or {}
                if h.get("kind") == srm.KIND_INVOICE_LINE and h.get("invoice_line_id"):
                    cand.add(h["invoice_line_id"])
            bad = await srm.unofficial_line_ids(self.tenant, self.org_id, cand)
            prices: Dict[str, float] = {}
            good = sorted(cand - bad)
            if good:
                async for ln in self.tenant.invoice_lines.find(
                        {"id": {"$in": good}}, {"_id": 0, "id": 1, "qty": 1,
                                               "line_total_ex_vat": 1}):
                    qty = _f(ln.get("qty"))
                    prices[ln["id"]] = ((_f(ln.get("line_total_ex_vat")) or 0.0) / qty
                                        if qty else 0.0)
            new_issues = set()
            for rid in pending:
                ll = self._roots[rid].get("invoice_line_id")
                h = heads.get(rid) or {}
                if ll and ll not in bad:
                    ref = {"kind": "invoice_line", "document": ll,
                           "unit_price": prices.get(ll, 0.0)}
                elif h.get("kind") == srm.KIND_INVOICE_LINE and h.get("invoice_line_id") \
                        and h["invoice_line_id"] not in bad:
                    ref = {"kind": "invoice_line", "document": h["invoice_line_id"],
                           "unit_price": prices.get(h["invoice_line_id"], 0.0)}
                elif h.get("kind") == srm.KIND_WAREHOUSE_ISSUE and h.get("warehouse_movement_id"):
                    ref = {"kind": "warehouse_issue", "document": h["warehouse_movement_id"]}
                    new_issues.add(h["warehouse_movement_id"])
                elif h.get("kind") == srm.KIND_CLIENT_SUPPLIED:
                    ref = {"kind": "client_supplied", "document": None, "unit_price": 0.0}
                else:
                    ref = {"kind": None, "document": None, "unit_price": 0.0}
                self._refs[rid] = ref
            # every ledger row below the receipts: one indexed query per LEVEL
            frontier = set(pending)
            while frontier:
                found = set()
                async for r in self.tenant.warehouse_transactions.find(
                        {"tenant_id": self.org_id,
                         "layer_allocations.source_movement_id": {"$in": sorted(frontier)}},
                        _TREE_ROW_FIELDS):
                    mid = r.get("movement_id")
                    if mid and mid not in self._rows:
                        self._rows[mid] = r
                        found.add(mid)
                frontier = found
            self._ordered = None
            # warehouse issues named as documents and the receipts they are made of
            new_issues = sorted(new_issues - set(self._issues))
            more: set = set()
            if new_issues:
                async for r in self.tenant.warehouse_transactions.find(
                        {"tenant_id": self.org_id, "movement_id": {"$in": new_issues, "$type": "string"}},
                        {"_id": 0, "movement_id": 1, "quantity": 1, "accepted_quantity": 1,
                         "unit_value": 1, "total_value": 1, "layer_allocations": 1}):
                    self._issues[r["movement_id"]] = r
                parts = await site_receipt_origin_parts(self.tenant, self.org_id, new_issues)
                for w in new_issues:
                    self._issues.setdefault(w, {})
                    self._issue_parts[w] = parts.get(w) or {}
                    more |= set(self._issue_parts[w])
            pending = sorted(r for r in more if r not in self._roots)

    def info(self, root: str) -> Dict[str, Any]:
        return self._refs.get(root) or {"kind": None, "document": None, "unit_price": 0.0}

    def _unit_price(self, root: str, path: frozenset) -> float:
        ref = self.info(root)
        if ref["kind"] != "warehouse_issue":
            return float(ref.get("unit_price") or 0.0)
        # AUDIT-2 #4 + round 3 F1/F2: W as it carries itself — its parts from
        # site receipts at THEIR document value, a part that leads back to a
        # receipt on the path at 0 € (never the receiver's price), the rest at
        # the ledger FIFO value (Р32).
        w = ref["document"]
        r = self._issues.get(w) or {}
        allocs = r.get("layer_allocations") or []
        if allocs:
            qty = sum(abs(_f(a.get("quantity")) or 0.0) for a in allocs)
            value = sum(abs(_f(a.get("quantity")) or 0.0) * abs(_f(a.get("unit_value")) or 0.0)
                        for a in allocs)
        else:
            qty = abs(_f(r.get("accepted_quantity")) or _f(r.get("quantity")) or 0.0)
            t = _f(r.get("total_value"))
            value = abs(t) if t is not None else qty * abs(_f(r.get("unit_value")) or 0.0)
        if not qty:
            return 0.0
        for src in sorted(self._issue_parts.get(w) or {}):
            _q, raw_v = self._issue_parts[w][src]
            value -= raw_v
            if src not in path:
                value += self.tree(src, path).get(w, 0.0)
        return max(value, 0.0) / qty

    def _rows_in_order(self) -> List[dict]:
        if self._ordered is None:
            self._ordered = sorted(
                (r for r in self._rows.values() if r.get("action") != "transit_discrepancy"),
                key=lambda r: (int(r.get("ledger_sequence") or 0), r.get("recorded_at") or "",
                               r.get("movement_id") or ""))
        return self._ordered

    def tree(self, root: str, path: frozenset = frozenset()) -> Dict[str, float]:
        """{movement_id: document value of its parts from ``root``}: the
        acceptances (the layers they open) and the outbound takes (consume,
        write-off, dispatch) along every path of the receipt's quantity.
        Depends only on (root, path) — deterministic."""
        key = (root, path)
        if key in self._memo:
            return self._memo[key]
        price = self._unit_price(root, path | {root})
        qty_r = abs(_f((self._roots.get(root) or {}).get("quantity")) or 0.0)
        layers: Dict[Tuple[str, int], list] = {(root, 1): [qty_r, round(price * qty_r, 2), 0.0]}
        # what each dispatch took, per source layer: its acceptances (one or
        # several partial ones) are handed exactly that, with running totals
        took: Dict[Tuple[str, Tuple[str, int]], list] = {}
        out: Dict[str, float] = {}
        for r in self._rows_in_order():
            mid, disp = r["movement_id"], r.get("dispatch_movement_id")
            for n, a in enumerate(r.get("layer_allocations") or [], start=1):
                src = (str(a.get("source_movement_id")), int(a.get("layer_sequence") or 1))
                if src not in layers:
                    continue
                q = abs(_f(a.get("quantity")) or 0.0)
                held = took.get((disp, src)) if disp else None
                if held is not None:
                    value = _take(held, q)               # acceptance of its dispatch's take
                else:
                    value = _take(layers[src], q)
                    if not disp:
                        t = took.setdefault((mid, src), [0.0, 0.0, 0.0])
                        t[0] += q
                        t[1] = round(t[1] + value, 2)
                layers[(mid, n)] = [q, value, 0.0]
                out[mid] = round(out.get(mid, 0.0) + value, 2)
        self._memo[key] = out
        return out


def _with_document_value(value: Optional[float], site_value: float,
                         doc_value: float, sign: float) -> Optional[float]:
    """Р128 + Р133 — the row's value with its site-receipt part valued at the
    document price instead of the receipt's own price. ``sign`` comes from the
    row's KIND (an outgoing row is negative), never from the stored value."""
    if value is None and not doc_value:
        return None
    rest = max(abs(value or 0.0) - site_value, 0.0) + doc_value
    if rest <= 1e-6:
        return 0.0
    return round(sign * rest, 4)


async def project_material_cost(tenant, org_id: str, project_id: str) -> Dict[str, Any]:
    """THE project material cost (5C-C22, 5C-C25/Р17): one helper for every
    finance report — project, package and period.

    ``lines`` — every COUNTED cost line (all totals and the period / day
    splits are sums over it):
      * canonical acceptance / direct delivery (+) and a lot accepted away
        from the project (−) — Р17;
      * „фира" (Р10): a write-off moves its value from „material" to the
        „фира" line — a pair (+V waste, −V material) with total effect 0;
      * legacy issue rows dated BEFORE the tenant cutover (Р13);
      * Path B invoice lines allocated to the project (FG-17).

    ``package_lines`` — the ALLOCATION of the cost to SMR / execution
    packages (consumption per SMR, „фира", pre-cutover legacy issues by
    name). ``by_package`` sums them; ``unallocated_cost`` is the rest of the
    project cost (material on site, not yet consumed, or unmapped).
    """
    rows = await project_cost_rows(tenant, org_id, project_id)
    by_item, by_name = await load_planned_mapping(tenant, org_id, project_id)
    cut = await tenant_cutover(tenant, org_id)
    cutover = _moment(cut["cutover_at"])

    lines: List[dict] = []
    package_lines: List[dict] = []
    accepted_cost = returned_cost = 0.0
    consumed_value = 0.0
    # FIX-WH-02 — Р128: the site-receipt part of every row is not cost at the
    # receipt's price; PR 3 — Р133: a part that MOVED is valued at its
    # document's price (0 without a document / client supplied).
    site_parts = await site_receipt_origin_parts(
        tenant, org_id, [r.get("movement_id") for r in rows])
    valuer = _SiteDocumentValuer(tenant, org_id)
    await valuer.preload({root for m, p in site_parts.items() for root in p if root != m})
    site_values = {m: sum(v for _q, v in p.values()) for m, p in site_parts.items()}
    doc_values: Dict[str, float] = {}
    for m, p in site_parts.items():
        total = 0.0
        for root in sorted(p):
            if root != m:                    # the receipt row itself is quantity only
                total += valuer.tree(root).get(m, 0.0)
        doc_values[m] = round(total, 2)
    moved_in_value = moved_out_value = 0.0
    site_receipt_qty = 0.0
    for row in rows:
        at = canonical_moment(row)
        kind = row.get("movement_kind")
        pm = resolve_planned(row.get("item_id"), by_item, by_name)
        common = {
            "source": "canonical", "kind": kind,
            "qty": _f(row.get("quantity")) or 0.0,
            "item_id": row.get("item_id"), "unit": row.get("unit"),
            "material_name": row.get("material_name") or (pm or {}).get("material_name")
            or row.get("item_id") or "",
            "at": at, "period": period_of(at), "ref": row.get("id"),
            # 5C-C23 F-15 — shown by the „Материални отклонения" card.
            "movement_id": row.get("movement_id"), "reason": row.get("reason"),
        }
        site_value = site_values.get(row.get("movement_id"), 0.0)
        doc_value = doc_values.get(row.get("movement_id"), 0.0)
        if kind in COST_KINDS:
            direct = bool(row.get("direct_delivery"))
            extra = {}
            if direct:
                # Р128: quantity only — the price comes from a document, which
                # is counted where it is (Path B / the warehouse issue).
                extra = {"quantity_only": True, "rule": R128_RULE}
                value = 0.0
                site_receipt_qty += common["qty"]
            elif row.get("movement_id") in site_parts:
                sign = -1.0 if kind in OUTGOING_COST_KINDS else 1.0
                value = _with_document_value(_f(row.get("total_value")), site_value,
                                             doc_value, sign)
                # Р133: the moved part at its document's price (0 € while the
                # receipt has no document or is client-supplied).
                extra = {"site_receipt_part_excluded": True, "rule": R133_RULE,
                         "site_receipt_document_value": round(sign * doc_value, 2)}
                if kind in OUTGOING_COST_KINDS:
                    moved_out_value += doc_value
                else:
                    moved_in_value += doc_value
            else:
                value = _f(row.get("total_value"))
            lines.append(dict(common, waste=False, value=value, package_id=None,
                              direct_delivery=direct, **extra))
            if value is not None:
                if value >= 0:
                    accepted_cost += value
                else:
                    returned_cost += -value
            continue
        value = (_with_document_value(_f(row.get("movement_value")), site_value, doc_value, 1.0)
                 if row.get("movement_id") in site_parts else _f(row.get("movement_value")))
        package_id = resolve_execution_package(row, by_item, by_name)
        if kind in WASTE_KINDS:
            # Р10 „фира": a reclassification inside the accepted cost.
            lines.append(dict(common, waste=True, value=value, package_id=package_id))
            lines.append(dict(common, kind="write_off_reclass", waste=False,
                              value=None if value is None else -value,
                              package_id=None))
            package_lines.append(dict(common, waste=True, value=value,
                                      package_id=package_id))
        else:
            # Consumption: allocation per SMR / package only (Р17).
            package_lines.append(dict(common, waste=False, value=value,
                                      package_id=package_id))
            if value is not None:
                consumed_value += value

    legacy_counted = 0.0
    legacy_excluded = 0.0
    legacy_undated = 0.0
    legacy_qty = 0.0
    legacy_rows = await legacy_issue_rows(tenant, org_id, project_id)
    for txn in legacy_rows:
        at = legacy_moment(txn)
        counted = cutover is None or at is None or at < cutover
        for ln in txn.get("lines", []) or []:
            value = legacy_line_value(ln)
            if not counted:
                legacy_excluded += value
                continue
            legacy_counted += value
            if at is None:
                legacy_undated += value
            qty = float(ln.get("qty_issued", 0) or 0)
            legacy_qty += qty
            name = ln.get("material_name") or ""
            pm = by_name.get(name.lower().strip())
            line = {
                "source": "legacy", "kind": "issue", "waste": False,
                "value": round(value, 4), "qty": qty, "item_id": None,
                "unit": ln.get("unit"), "material_name": name,
                "package_id": (pm or {}).get("execution_package_id"),
                "at": at, "period": period_of(at), "ref": txn.get("id"),
            }
            lines.append(line)
            package_lines.append(line)

    # FG-17 / 5C-C26 — Path B: the quantity of an invoice line allocated
    # directly to the project, minus what a canonical receipt of the same
    # line already brought (Path A wins on a proven link).
    inv_rows = await project_invoice_lines(tenant, org_id, project_id)
    links = await ledger_invoice_line_links(
        tenant, org_id, [r.get("id") for r in inv_rows if r.get("id")])
    invoice_cost = invoice_linked_excluded = invoice_path_a = 0.0
    subcontract_invoice_cost = 0.0
    subcontract_invoice_lines: List[dict] = []
    path_b_warnings: List[dict] = []
    counted_invoice: List[dict] = []
    splits: Dict[str, dict] = {}
    for il in inv_rows:
        split = path_b_split(il, project_id, links.get(il.get("id"), []))
        if il.get("id"):
            splits[il["id"]] = split
        invoice_linked_excluded += split["covered_value"]
        invoice_path_a += split["path_a_value"]
        if split["warning"]:
            path_b_warnings.append({
                "code": split["warning"], "project_id": project_id,
                "invoice_line_id": il.get("id"), "invoice_id": il.get("invoice_id"),
                "description": il.get("description"),
                "counted_value": round(split["counted_value"], 2),
                "linked_movement_ids": sorted(
                    r.get("movement_id") for r in links.get(il.get("id"), [])
                    if r.get("movement_id")),
                "rule": PATH_B_RULE,
            })
        value = split["counted_value"]
        if value <= 0:
            continue
        at = _moment(il.get("created_at"))
        line = {
            "source": "invoice", "kind": "invoice_line", "waste": False,
            "value": round(value, 4), "qty": split["counted_qty"],
            "item_id": None, "unit": il.get("unit"),
            "material_name": il.get("description") or "",
            "package_id": None, "at": at, "period": period_of(at),
            "ref": il.get("id"), "link": split["link"],
        }
        if is_subcontract_line(il):
            # FIX-PNL-01 — not material; the subcontract readers decide.
            subcontract_invoice_cost += value
            subcontract_invoice_lines.append(dict(
                line, kind="subcontract_invoice_line", invoice_id=il.get("invoice_id")))
            continue
        invoice_cost += value
        lines.append(line)
        counted_invoice.append(line)

    # FIX-WH-02 — Р126/Р128: the office signal for every site receipt
    # (quantity, item, project — no price): „чака цена от документ" until the
    # office links a document (invoice line / warehouse issue) or marks it
    # „материал на възложителя" (Р130, 0 €; „друго обяснение" removed — a
    # legacy one is open again).
    # Read-only state, no cost line (the receipt is 0 above).
    from app.services.site_receipt_match import receipts_state
    signal = await receipts_state(tenant, org_id, project_id, inv_rows, splits)
    pending_ids = set(signal["pending_movement_ids"])
    for ln in lines:
        if ln.get("quantity_only") and ln.get("movement_id") in pending_ids:
            ln["status_label"] = SITE_RECEIPT_PENDING_LABEL

    # 5C-C26l (F-55-C26-02) — the destination side of a cross-project link.
    seen_conflicts = {(w["code"], w.get("invoice_line_id")) for w in path_b_warnings}
    for w in await project_link_conflicts(tenant, org_id, project_id):
        if (w["code"], w["invoice_line_id"]) not in seen_conflicts:
            path_b_warnings.append(w)

    # 5C-C26l Addendum L (FG-108) — an over-linked lot counts once.
    over_lines, over_warnings = await project_over_link_exclusions(tenant, org_id, project_id)
    lines.extend(over_lines)
    path_b_warnings.extend(over_warnings)
    over_link_excluded = -sum(ln["value"] for ln in over_lines)

    # 5C-C26 point 3 — legacy issues carry no invoice-line / lot reference:
    # an overlap with a counted Path B line of the same material cannot be
    # proven or refuted from the data. Warn; never change the sum silently.
    legacy_by_name: Dict[str, List[dict]] = {}
    for ln in lines:
        if ln["source"] == "legacy" and _norm_name(ln["material_name"]):
            legacy_by_name.setdefault(_norm_name(ln["material_name"]), []).append(ln)
    for inv in counted_invoice:
        matches = legacy_by_name.get(_norm_name(inv["material_name"]))
        if not matches:
            continue
        path_b_warnings.append({
            "code": "PATH_B_LEGACY_OVERLAP_UNPROVEN", "project_id": project_id,
            "invoice_line_id": inv["ref"], "description": inv["material_name"],
            "counted_value": round(inv["value"], 2),
            "legacy_issue_ids": sorted({m["ref"] for m in matches if m.get("ref")}),
            "legacy_value": round(sum(m["value"] or 0 for m in matches), 2),
            "rule": PATH_B_RULE,
            "note": "Фактурен ред към обекта и старо изписване от склада за същия "
                    "материал — няма връзка в данните; и двата се броят. Проверете.",
        })

    total = waste = 0.0
    canonical_cost = 0.0
    partial = False
    for ln in lines:
        value = ln["value"]
        if value is None:
            partial = True
            continue
        total += value
        if ln["source"] == "canonical":
            canonical_cost += value
        if ln["waste"]:
            waste += value

    qty = waste_qty = 0.0
    by_package: Dict[str, float] = {}
    waste_by_package: Dict[str, float] = {}
    qty_by_package: Dict[str, float] = {}
    for ln in package_lines:
        q = ln["qty"]
        pkg_id = ln["package_id"]
        if ln["waste"]:
            waste_qty += q
        elif ln["source"] == "canonical":
            qty += q
            if pkg_id:
                qty_by_package[pkg_id] = qty_by_package.get(pkg_id, 0.0) + q
        value = ln["value"]
        if value is None:
            partial = True
            continue
        if pkg_id:
            by_package[pkg_id] = by_package.get(pkg_id, 0.0) + value
            if ln["waste"]:
                waste_by_package[pkg_id] = waste_by_package.get(pkg_id, 0.0) + value
    allocated = sum(by_package.values())

    has_canonical = len(rows) > 0
    has_legacy = any(ln["source"] == "legacy" for ln in lines)
    source = ("mixed" if has_canonical and has_legacy else
              "canonical" if has_canonical else
              "legacy" if has_legacy or legacy_rows else "none")
    return {
        # total_cost = accepted − returned (canonical, Р17) + pre-cutover
        # legacy (Р13) + Path B invoice lines (FG-17), each lot once.
        # „фира" is a part of it, never added on top.
        "total_cost": round(total, 2),
        "consumption_cost": round(total - waste, 2),   # „material" (non-фира) part
        "material_cost": round(total - waste, 2),
        "waste_cost": round(waste, 2),
        "waste_qty": round(waste_qty, 4),
        "waste_label": WASTE_LABEL,
        "waste_by_package": {k: round(v, 2) for k, v in waste_by_package.items()},
        "consumed_qty": round(qty, 4),
        "consumed_value": round(consumed_value, 2),     # allocation, not cost
        "accepted_cost": round(accepted_cost, 2),
        "returned_cost": round(returned_cost, 2),
        "invoice_cost": round(invoice_cost, 2),
        "invoice_linked_excluded_cost": round(invoice_linked_excluded, 2),
        # 5C-C26 — selected lines' quantity allocated elsewhere (warehouse →
        # Path A, cost at ACCEPT; client); never project cost here.
        "invoice_path_a_cost": round(invoice_path_a, 2),
        # FIX-PNL-01 (PARI-03 / SKLAD-03) — Subcontract-category lines
        # allocated to the project: NOT in total_cost (not material); the
        # subcontract readers take them through
        # ``subcontract_cost.subcontract_invoice_fallback``.
        "subcontract_invoice_cost": round(subcontract_invoice_cost, 2),
        "subcontract_invoice_lines": subcontract_invoice_lines,
        # 5C-C26l Addendum L (FG-108) — the over-linked part of direct deliveries.
        "over_link_excluded_cost": round(over_link_excluded, 2),
        # FIX-WH-02 (Р128) — site receipts are quantity only (0 here); the
        # office signal per unlinked receipt („чака цена от документ").
        "site_receipt_rule": R128_RULE,
        # PR 3 — Р133: site-receipt parts that moved in / out, at the document price
        "site_receipt_moved_rule": R133_RULE,
        "site_receipt_moved_in_value": round(moved_in_value, 2),
        "site_receipt_moved_out_value": round(moved_out_value, 2),
        "site_receipt_qty": round(site_receipt_qty, 4),
        "site_receipt_pending_label": SITE_RECEIPT_PENDING_LABEL,
        "site_receipts": signal["receipts"],
        "path_b_rule": PATH_B_RULE,
        "path_b_warnings": path_b_warnings,
        "allocated_cost": round(allocated, 2),
        "unallocated_cost": round(total - allocated, 2),
        "mapped_cost": round(allocated, 2),
        "unmapped_cost": round(total - allocated, 2),
        "by_package": {k: round(v, 2) for k, v in by_package.items()},
        "qty_by_package": {k: round(v, 4) for k, v in qty_by_package.items()},
        "partial_cost_data": partial,
        "has_data": len(lines) > 0 or len(package_lines) > 0,
        "cost_rule": COST_RULE,
        # Р13 basis — visible on every report that embeds it.
        "source": source,
        "canonical_cost": round(canonical_cost, 2),
        "legacy_cost": round(legacy_counted, 2),
        "legacy_issued_qty": round(legacy_qty, 4),
        "legacy_excluded_cost": round(legacy_excluded, 2),
        "legacy_undated_cost": round(legacy_undated, 2),
        "cutover_at": cut["cutover_at"],
        "cutover_source": cut["cutover_source"],
        "cutover_movement_id": cut["cutover_movement_id"],
        "lines": lines,
        "package_lines": package_lines,
        "rows": rows,
        "by_item": by_item,
        "by_name": by_name,
    }


COST_RULE = "R17_cost_at_acceptance"


async def path_b_integrity_warnings(tenant, org_id: str) -> List[dict]:
    """5C-C26 point 3 — the Path B warnings of every project of the tenant
    that has a supplier invoice line allocated to it (read-only; the same
    ``project_material_cost`` every report uses, so the screen and the
    reports cannot disagree)."""
    project_ids = set()
    cursor = tenant.invoice_lines.find(
        {"org_id": org_id,
         "$or": [{"allocations.type": "project"}, {"allocation_type": "project"}]},
        {"_id": 0, "allocations": 1, "allocation_type": 1, "allocation_ref_id": 1},
    )
    async for line in cursor:
        for a in effective_allocations(line):
            if a["type"] == "project" and a["ref_id"]:
                project_ids.add(a["ref_id"])
    # FIX-MAT-03 — projects of embedded finance-UI supplier invoice lines too
    # (the same Path B selection; a project not allocated to is a no-op).
    async for inv in tenant.invoices.find(
            {"org_id": org_id, "direction": "Received",
             "$or": [{"lines": {"$elemMatch": {"project_id": {"$type": "string", "$ne": ""}}}},
                     {"lines.allocations.type": "project"}]},
            {"_id": 0, "lines": 1}):
        from app.services.invoice_allocation import embedded_as_line
        for el in inv.get("lines") or []:
            if isinstance(el, dict):
                for a in effective_allocations(embedded_as_line(el)):
                    if a["type"] == "project" and a["ref_id"]:
                        project_ids.add(a["ref_id"])
    # 5C-C26l — destination projects of linked direct deliveries too.
    for pid in await tenant.warehouse_transactions.distinct(
            "project_id", {"org_id": org_id, "action": "receive_from_supplier_to_project",
                           "invoice_line_id": {"$nin": [None, ""]}}):
        if pid:
            project_ids.add(pid)
    out: List[dict] = []
    for pid in sorted(project_ids):
        cost = await project_material_cost(tenant, org_id, pid)
        out.extend(cost["path_b_warnings"])
    # FG-108 — over-linked lines no project shows (warehouse-only excess).
    shown = {w.get("invoice_line_id") for w in out if w["code"] == "PATH_B_LINK_OVER_LINE"}
    out.extend(w for w in await tenant_over_linked_warnings(tenant, org_id)
               if w["invoice_line_id"] not in shown)
    return out


def cost_basis(cost: Dict[str, Any]) -> Dict[str, Any]:
    """The JSON-safe Р13 basis of a cost result (for report payloads)."""
    keys = ("total_cost", "consumption_cost", "waste_cost", "source",
            "canonical_cost", "legacy_cost", "legacy_excluded_cost",
            "legacy_undated_cost", "cutover_at", "cutover_source",
            "partial_cost_data",
            # 5C-C25 (Р17, FG-17)
            "cost_rule", "accepted_cost", "returned_cost", "invoice_cost",
            "invoice_linked_excluded_cost", "allocated_cost",
            # 5C-C26 (FG-17 per D-04)
            "invoice_path_a_cost", "path_b_rule", "path_b_warnings",
            "unallocated_cost", "consumed_value",
            # FIX-PNL-01 — the subcontractor's invoice lines kept out of material
            "subcontract_invoice_cost")
    return {k: cost.get(k) for k in keys}


def cost_by_period(cost: Dict[str, Any]) -> Dict[Optional[str], Dict[str, float]]:
    """{'YYYY-MM' | None: {material, waste, total}} over the counted lines."""
    out: Dict[Optional[str], Dict[str, float]] = {}
    for ln in cost["lines"]:
        if ln["value"] is None:
            continue
        p = out.setdefault(ln["period"], {"material": 0.0, "waste": 0.0, "total": 0.0})
        p["total"] += ln["value"]
        if ln["waste"]:
            p["waste"] += ln["value"]
        else:
            p["material"] += ln["value"]
    for p in out.values():
        for k in p:
            p[k] = round(p[k], 2)
    return out


def waste_lines(cost: Dict[str, Any]) -> List[dict]:
    """5C-C23 F-15 — the counted „фира" lines (canonical write-offs from the
    project) of a ``project_material_cost`` result. Read-only view over the
    same list every finance report sums; no second register."""
    return [ln for ln in cost["lines"] if ln["waste"]]


def cost_lines_between(cost: Dict[str, Any], start: Optional[Any],
                       end: Optional[Any]) -> List[dict]:
    """Counted cost lines whose moment lies in [start, end] (inclusive)."""
    lo, hi = _moment(start), _moment(end)
    out = []
    for ln in cost["lines"]:
        at = ln["at"]
        if at is None:
            continue
        if lo is not None and at < lo:
            continue
        if hi is not None and at > hi:
            continue
        out.append(ln)
    return out


async def package_material_actual(tenant, org_id: str, pkg: dict) -> float:
    """Material actual of one execution package (read time): the project
    cost ALLOCATED to the package — consumption + фира (+ pre-cutover
    legacy) — Р17: allocation, not a second cost."""
    split = await package_material_split(tenant, org_id, pkg)
    return split["total"]


async def package_material_split(tenant, org_id: str, pkg: dict) -> Dict[str, float]:
    """5C-C21 F-12 — {material (consumption), waste (фира), total} of a package."""
    project_id = pkg.get("project_id")
    if not project_id:
        return {"material": 0.0, "waste": 0.0, "total": 0.0}
    cost = await project_material_cost(tenant, org_id, project_id)
    return split_for_package(cost, pkg["id"])


def split_for_package(cost: Dict[str, Any], pkg_id: str) -> Dict[str, float]:
    total = cost["by_package"].get(pkg_id, 0.0)
    waste = cost["waste_by_package"].get(pkg_id, 0.0)
    return {"material": round(total - waste, 2), "waste": round(waste, 2),
            "total": round(total, 2)}


async def project_warehouse_material_cost(tenant, org_id: str, project_id: str) -> Dict[str, Any]:
    """Warehouse-path material cost for the project P&L — a thin view over
    ``project_material_cost`` (5C-C22: the same number every report shows)."""
    cost = await project_material_cost(tenant, org_id, project_id)
    out = cost_basis(cost)
    out.update({
        "material_cost": cost["total_cost"],
        "waste_qty": cost["waste_qty"],
        "invoice_cost": cost["invoice_cost"],
        "consumed_qty": cost["consumed_qty"],
    })
    return out


# ───────────────────────── quantity trail (F-11) ─────────────────────────

def is_project_location(loc: Optional[dict]) -> bool:
    """A ledger location dict that is a project / subproject bucket."""
    return bool(loc) and loc.get("location_type") in PROJECT_LOCATION_TYPES


def _at_project(loc: Optional[dict], project_id: str) -> bool:
    return bool(loc) and loc.get("location_type") in PROJECT_LOCATION_TYPES \
        and loc.get("location_id") == project_id


LEDGER_ROW_ORDER = [("ledger_sequence", 1), ("recorded_at", 1), ("movement_id", 1)]


def _values_at(doc: Any, path: str) -> List[Any]:
    """The values MongoDB compares for ``{path: x}``: a dotted path walks into sub-documents
    and through arrays; an array at the end gives its elements and itself."""
    cur = [doc]
    for part in path.split("."):
        nxt: List[Any] = []
        for v in cur:
            if isinstance(v, dict):
                if part in v:
                    nxt.append(v[part])
            elif isinstance(v, list):
                nxt.extend(el[part] for el in v if isinstance(el, dict) and part in el)
        cur = nxt
    out: List[Any] = []
    for v in cur:
        out.extend(v if isinstance(v, list) else [])
        out.append(v)
    return out


def ledger_row_projects(row: dict) -> set:
    """fix-r4-04 — the project ids ``project_ledger_rows`` selects ``row`` for: its
    ``project_id``, ``source.location_id`` or ``destination.location_id``."""
    return {v for path in ("project_id", "source.location_id", "destination.location_id")
            for v in _values_at(row, path) if isinstance(v, str)}


async def project_ledger_rows(tenant, org_id: str, project_id: str) -> List[dict]:
    """Canonical ledger rows that touch the project, tenant-scoped, ordered."""
    cursor = tenant.warehouse_transactions.find(
        {"org_id": org_id, "action": {"$exists": True},
         "$or": [
             {"project_id": project_id},
             {"source.location_id": project_id},
             {"destination.location_id": project_id},
         ]},
        {"_id": 0, "layer_allocations": 0},
    ).sort(LEDGER_ROW_ORDER)
    return [row async for row in cursor]


def _blank(name: str, unit: str, item_id: Optional[str]) -> dict:
    return {"material_name": name, "unit": unit or "", "item_id": item_id,
            "requested": 0, "purchased": 0, "received_to_warehouse": 0,
            "dispatched_to_project": 0, "issued_to_project": 0, "consumed": 0,
            "returned": 0, "written_off": 0, "source": "canonical"}


async def canonical_project_trail(tenant, org_id: str, project_id: str) -> Dict[str, dict]:
    """Per-item quantity trail of a project from the canonical ledger.

    * dispatched_to_project — dispatched towards the project (in transit;
      Rule B: not on the project yet);
    * issued_to_project — accepted on / delivered directly to the project;
    * consumed — consume_to_smr from the project;
    * written_off — write-off from the project (its cost is the „фира"
      line of project_material_cost, 5C-C21 F-12);
    * returned — any other movement leaving the project (transfer to a
      warehouse / project, quarantine entry, return to supplier).
    """
    rows = await project_ledger_rows(tenant, org_id, project_id)
    by_item, by_name = await load_planned_mapping(tenant, org_id, project_id)
    return trail_from_rows(rows, by_item, by_name, project_id)


def trail_from_rows(rows: List[dict], by_item: dict, by_name: dict, project_id: str) -> Dict[str, dict]:
    """``canonical_project_trail`` from the project's ledger rows (``project_ledger_rows``, in
    that order) and its planned mapping (``load_planned_mapping``) — fix-r4-04: the inventory
    dashboard reads those once for every object."""
    out: Dict[str, dict] = {}
    for row in rows:
        act = row.get("action")
        item_id = row.get("item_id")
        pm = resolve_planned(item_id, by_item, by_name)
        name = (pm or {}).get("material_name") or item_id or ""
        key = item_id or name
        mat = out.setdefault(key, _blank(name, row.get("unit"), item_id))
        qty = _f(row.get("quantity")) or 0.0
        src, dst = row.get("source"), row.get("destination")
        if act == "dispatch_warehouse_to_project" and row.get("project_id") == project_id:
            mat["dispatched_to_project"] += qty
        elif _at_project(dst, project_id):
            accepted = _f(row.get("accepted_quantity"))
            mat["issued_to_project"] += accepted if accepted is not None else qty
        elif _at_project(src, project_id):
            if act == "consume_to_smr":
                mat["consumed"] += qty
            elif act == "write_off":
                mat["written_off"] += qty
            else:
                mat["returned"] += qty
    return out


# ─────────────── WH-FIX-01 (FG-190) — quantity readers, one helper ───────────────

TRAIL_QTY_KEYS = ("dispatched_to_project", "issued_to_project", "consumed",
                  "written_off", "returned")


async def canonical_trail_by_name(tenant, org_id: str, project_id: str) -> Dict[str, dict]:
    """``canonical_project_trail`` keyed by material name (the key the legacy
    quantity reports use), items of one name summed. The canonical rows carry
    ``action`` + item / quantity, never the legacy ``type`` + ``lines``, so a
    report that reads only ``type`` saw none of them (FG-190). The two ledgers
    record different physical movements (legacy writers are retired) — their
    quantities add up without double counting (as compute_project_ledger)."""
    out: Dict[str, dict] = {}
    for c in (await canonical_project_trail(tenant, org_id, project_id)).values():
        name = c.get("material_name") or ""
        row = out.setdefault(name, {"material_name": name, "unit": c.get("unit") or "",
                                    "item_id": c.get("item_id"),
                                    **{k: 0.0 for k in TRAIL_QTY_KEYS}})
        for k in TRAIL_QTY_KEYS:
            row[k] += float(c.get(k) or 0)
    return out


_INTAKE_ACTIONS = ("receive_from_supplier", "receive_from_supplier_to_project")


async def canonical_movement_lines(tenant, org_id: str, *, since_iso: Optional[str] = None) -> List[dict]:
    """Canonical ledger rows of the tenant shaped like the legacy movement
    rows the inventory dashboard counts (FG-190): ``type`` intake (supplier
    receipts), issue (accepted on / delivered into a project, Р17), return
    (project → warehouse), other; one line with ``material_name`` (Master
    display name, else item id) and the quantity."""
    query: Dict[str, Any] = {"org_id": org_id, "action": {"$exists": True}}
    if since_iso:
        query["recorded_at"] = {"$gte": since_iso}
    rows = [r async for r in tenant.warehouse_transactions.find(
        query, {"_id": 0, "action": 1, "item_id": 1, "unit": 1, "quantity": 1,
                "accepted_quantity": 1, "destination": 1, "recorded_at": 1})]
    ids = sorted({r.get("item_id") for r in rows if r.get("item_id")})
    names: Dict[str, str] = {}
    if ids:
        async for it in tenant._db["md_item"].find(            # pylint: disable=protected-access
                {"tenant_id": org_id, "id": {"$in": ids}}, {"_id": 0, "id": 1, "display_name": 1}):
            names[it["id"]] = it.get("display_name")
    out = []
    for r in rows:
        act = r.get("action")
        if act in _INTAKE_ACTIONS:
            kind, field = "intake", "qty_received"
        elif act == "accept_project_delivery" and is_project_location(r.get("destination")):
            kind, field = "issue", "qty_issued"
        elif act == "transfer_project_to_warehouse":
            kind, field = "return", "qty_returned"
        else:
            kind, field = "other", "qty"
        qty = _f(r.get("accepted_quantity")) if act == "accept_project_delivery" else None
        if qty is None:
            qty = _f(r.get("quantity")) or 0.0
        out.append({"type": kind, "created_at": r.get("recorded_at"), "source": "canonical",
                    "lines": [{"material_name": names.get(r.get("item_id")) or r.get("item_id") or "",
                               "unit": r.get("unit") or "", field: qty}]})
    return out


async def canonical_trail_index(tenant, org_id: str, project_id: str) -> Dict[str, Dict[str, dict]]:
    """FG-202 — the canonical trail keyed by ITEM_ID (``by_item``); rows with
    no item id (none from the canonical writer) fall back to the name."""
    by_item: Dict[str, dict] = {}
    by_name: Dict[str, dict] = {}
    for c in (await canonical_project_trail(tenant, org_id, project_id)).values():
        if c.get("item_id"):
            by_item[c["item_id"]] = c
        else:
            by_name[c.get("material_name") or ""] = c
    return {"by_item": by_item, "by_name": by_name}


def canonical_qty(index: Dict[str, Dict[str, dict]], item_id: Optional[str], name: str,
                  key: str) -> float:
    """The canonical quantity of one planned material: joined by its item_id;
    only a planned row WITHOUT an item id is joined by name (FG-202)."""
    if item_id:
        row = index["by_item"].get(item_id)
    else:
        row = index["by_name"].get(name)
    return float((row or {}).get(key) or 0)
