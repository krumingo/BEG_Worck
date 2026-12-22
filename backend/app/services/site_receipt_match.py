"""
FIX-WH-02 — Р126 / Р127 / Р128 / Р130 (Крум, 29.11.2026; SKLAD-02): goods received on
the site and the documents in the office confirm each other; the cost comes
ONLY from a document, once.

Р128 (Крум: „на обект каквото и да дойде — НЕ СЕ ПИШЕ ЗА РАЗХОД — сигнализира
се към офиса, че е дошло количество, към което трябва да се закачи от документ
цена"): a site receipt (``receive_from_supplier_to_project``) records QUANTITY
ONLY — 0 in project cost, linked or not (``canonical_material_cost``). Cost
comes from an invoice line allocated to the project, or from a warehouse issue
valued by the documented warehouse acceptance (FIFO, Р17; Р32 unchanged).

(а) A site receipt WITHOUT an invoice line is a signal for the office:
    „дошло е количество, закачи цена от документ" (quantity, item, project —
    no price from the receipt), status „чака цена от документ"; with a
    matching invoice line of the project the office is asked „това ли е?".
    The office closes it with ONE of:
      * ``invoice_line``    — the invoice line allocated to the same project
                              is the cost, once (it counts by itself; the
                              FG-109 lock applies to the line);
      * ``warehouse_issue`` — Р127 „само сочи": name the EXISTING canonical
                              acceptance of a warehouse issue on the project;
                              its documented FIFO value is the cost. Without
                              one → 422 „първо запиши изписването"; nothing is
                              written to the warehouse from here;
      * ``client_supplied`` — Р130 „материал на възложителя": the client
                              delivered the material itself, it is not ours,
                              the cost is 0 €. Records who marked it and when
                              (optional note), audited.
    Р130 (Крум: „няма как нещо на обекта, което е мое или е купено от мен, да
    е без цена"): the former ``other`` („друго обяснение") is REMOVED — a new
    decision with it is refused (422 ``RESOLUTION_REMOVED``). Until the office
    attaches a document or marks the material client-supplied, the signal
    stays open.
    Legacy: a receipt whose CURRENT resolution is still ``other`` (written
    before Р130) is shown OPEN again, „нужно е ново решение" — the old record
    is not deleted or rewritten; the office re-resolves it through the
    ordinary correction path (``corrects_resolution_id`` + ``reason``), a new
    record ``seq + 1`` with its own AuditEvent, the history kept.

(б) An office invoice line allocated to a project with NO site receipt for it
    is a task for the project's technician (a SiteManager / Technician member
    of the project): confirm the materials are for this object. „Не са за този
    обект" raises a visible flag for the office. A check moves no money.

Source of truth (nothing is duplicated):
  * the receipts are the canonical ledger rows; the invoice lines are
    ``invoice_lines``;
  * a resolution / a check is a NEW append-only record (``site_receipt_
    resolutions`` / ``invoice_line_site_checks``). A correction is a new record
    with ``seq + 1`` that names the one it corrects — never an edit, never a
    delete. The deterministic ``_id`` (``<subject>:<seq>``) makes two parallel
    decisions on the same subject collide (one wins, the other 409);
  * the inbox and the task list are COMPUTED from those records at read time;
    the ``notifications`` rows are only the push of the existing notification
    mechanism (``/notifications/my``), never read for a decision.
Every decision is one MongoDB transaction with its canonical AuditEvent and an
``Idempotency-Key`` (``project_lifecycle.keyed_transaction``).
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.db import db

RULE = "R130_site_receipt_document_price"
PENDING_LABEL = "чака цена от документ"
QUESTION_LABEL = "това ли е?"

RESOLUTIONS = "site_receipt_resolutions"
CHECKS = "invoice_line_site_checks"

KIND_INVOICE_LINE = "invoice_line"
KIND_WAREHOUSE_ISSUE = "warehouse_issue"
KIND_CLIENT_SUPPLIED = "client_supplied"
#: The decisions the office may write (Р130).
KINDS = (KIND_INVOICE_LINE, KIND_WAREHOUSE_ISSUE, KIND_CLIENT_SUPPLIED)
#: Р130 — removed; only READ, on records written before Р130 (never written now).
KIND_OTHER_REMOVED = "other"
RE_RESOLVE_LABEL = "нужно е ново решение (друго обяснение отпада, Р130)"
#: PR 3 (Р99 + Р130): the receipt's invoice line is no longer a document of an
#: officially entered invoice (cancelled, deleted, Draft, missing) — open again.
RE_RESOLVE_NOT_OFFICIAL_LABEL = "нужно е ново решение (фактурата не е официална, Р99)"
REOPEN_NOT_OFFICIAL = "invoice_not_official"
STATUS_LABELS = {KIND_INVOICE_LINE: "цена от фактура",
                 KIND_WAREHOUSE_ISSUE: "изписване от склада",
                 KIND_CLIENT_SUPPLIED: "материал на възложителя — 0 €"}

DECISION_CONFIRMED = "confirmed"
DECISION_NOT_HERE = "not_for_this_project"
# RC90 WP-07 (Р196(3), Р198, В5) — the new outcomes of a line check:
#   partial          ⚠ only part of it is on the site (``qty_present`` < the allocated qty;
#                      Р198 „липса при приемане = ⚠“) — the technician;
#   office_confirmed ✓ the office checked it (a project without a technician, company
#                      property, the car — Р196(3); or the office accepts a line — Р198);
#   self_confirmed   ✓ bought by the project's own technician = confirmed (Р196(3), В5) —
#                      written by the system when the receipt is sent.
DECISION_PARTIAL = "partial"
DECISION_OFFICE = "office_confirmed"
DECISION_SELF = "self_confirmed"
#: What the project technician may answer (the original two + ⚠ part).
DECISIONS = (DECISION_CONFIRMED, DECISION_NOT_HERE, DECISION_PARTIAL)
#: Every outcome a check record may carry.
ALL_DECISIONS = DECISIONS + (DECISION_OFFICE, DECISION_SELF)
#: ✓ — the line may go on (the others block the office approval: ⏳ open, ⚠, ✗).
OK_DECISIONS = (DECISION_CONFIRMED, DECISION_OFFICE, DECISION_SELF)

DIRECT_RECEIPT = "receive_from_supplier_to_project"
ACCEPT = "accept_project_delivery"
WAREHOUSE_DISPATCH = "dispatch_warehouse_to_project"

RESOLVE_ACTION = "material.site_receipt_resolve.execute"
CHECK_ACTION = "material.invoice_line_site_check.execute"

OFFICE_ROLES = ("Owner", "Admin", "Accountant")
TECHNICIAN_ROLES = ("SiteManager", "Technician")

NOTIFY_RECEIPT = "material_receipt_needs_invoice"
NOTIFY_QUESTION = "material_receipt_invoice_question"
NOTIFY_LINE_CHECK = "material_invoice_line_check"
NOTIFY_LINE_FLAG = "material_invoice_line_wrong_project"

_EPS = 1e-9


def _f(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _norm(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())


def names_match(a: Any, b: Any) -> bool:
    """Same material by name: equal, or one contains the other (normalised)."""
    na, nb = _norm(a), _norm(b)
    return bool(na and nb) and (na == nb or na in nb or nb in na)


def units_match(a: Any, b: Any) -> bool:
    ua, ub = _norm(a), _norm(b)
    return ua == ub or not ua or not ub


def _kw(session):
    return {} if session is None else {"session": session}


# ═════════════════════════════════════════════ reads (no writes)

async def unofficial_line_ids(tenant, org_id: str, line_ids: Iterable[str],
                              session=None) -> set:
    """PR 3 (Р99 + Р130): the ids among ``line_ids`` that are NOT a document of
    an officially entered supplier invoice — the line is missing in the tenant,
    or its invoice is missing / Draft / Cancelled (``official_invoice``)."""
    from app.services.official_invoice import official_invoice_ids
    ids = sorted({i for i in line_ids if i})
    if not ids:
        return set()
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    lines = {ln["id"]: ln.get("invoice_id") for ln in await org_batch.find_many(
        tenant, "invoice_lines", {"id": {"$in": ids}}, {"_id": 0, "id": 1, "invoice_id": 1},
        base={}, path="id", values=ids, session=session)}
    official = await official_invoice_ids(tenant, org_id, lines.values(), session=session)
    return {i for i in ids if lines.get(i) not in official}


async def site_receipts(tenant, org_id: str, *, project_id: Optional[str] = None,
                        movement_id: Optional[str] = None, session=None) -> List[dict]:
    """Canonical site receipts WITHOUT a valid invoice line, tenant-scoped:
    no ``invoice_line_id`` at entry, or (PR 3, Р99 + Р130) one whose line is no
    longer a document of an officially entered invoice — such a receipt is
    open again (``reopened`` = ``invoice_not_official``, the line it named in
    ``ledger_invoice_line_id``); the ledger row itself is never changed."""
    flt: Dict[str, Any] = {"org_id": org_id, "action": DIRECT_RECEIPT}
    if project_id:
        flt["project_id"] = project_id
    if movement_id:
        flt["movement_id"] = movement_id
    proj = {"_id": 0, "movement_id": 1, "project_id": 1, "item_id": 1, "unit": 1,
            "quantity": 1, "recorded_at": 1, "invoice_line_id": 1,
            "ledger_sequence": 1, "notes": 1, "actor_id": 1, "confirmed_by": 1}
    if project_id and not movement_id:            # fix-r4: one company-wide read in an org batch
        from app.services import org_batch
        found = await org_batch.find_eq(
            tenant, "warehouse_transactions", flt, proj, base={"org_id": org_id, "action": DIRECT_RECEIPT},
            path="project_id", value=project_id, session=session)
    else:
        found = [r async for r in tenant.warehouse_transactions.find(flt, proj, **_kw(session))]
    bad = await unofficial_line_ids(tenant, org_id,
                                    (r.get("invoice_line_id") for r in found), session=session)
    rows = []
    for r in found:
        line_id = r.pop("invoice_line_id", None)
        if line_id:
            if line_id not in bad:
                continue                       # a valid document: not a signal
            r.update(reopened=REOPEN_NOT_OFFICIAL, ledger_invoice_line_id=line_id)
        rows.append(r)
    rows.sort(key=lambda r: (r.get("recorded_at") or "", r.get("ledger_sequence") or 0,
                             r.get("movement_id") or ""))
    return rows


def _current(docs: Iterable[dict], key: str) -> Dict[str, dict]:
    """The head (highest ``seq``) per subject — a correction supersedes."""
    out: Dict[str, dict] = {}
    for d in docs:
        k = d.get(key)
        if k is None:
            continue
        if k not in out or int(d.get("seq") or 0) > int(out[k].get("seq") or 0):
            out[k] = d
    return out


async def current_resolutions(tenant, org_id: str, movement_ids: Iterable[str],
                              session=None) -> Dict[str, dict]:
    ids = sorted({m for m in movement_ids if m})
    if not ids:
        return {}
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    return _current(await org_batch.find_many(
        tenant, RESOLUTIONS, {"org_id": org_id, "movement_id": {"$in": ids}}, {"_id": 0},
        base={"org_id": org_id}, path="movement_id", values=ids, session=session), "movement_id")


async def resolution_links(tenant, org_id: str, line_ids: Optional[Iterable[str]] = None,
                           session=None) -> Dict[str, List[dict]]:
    """CURRENT ``invoice_line`` resolutions per invoice line id."""
    flt: Dict[str, Any] = {"org_id": org_id, "kind": KIND_INVOICE_LINE}
    if line_ids is not None:
        ids = sorted({i for i in line_ids if i})
        if not ids:
            return {}
        flt["invoice_line_id"] = {"$in": ids}
    if line_ids is not None:                    # fix-r4: one company-wide read in an org batch
        from app.services import org_batch
        movement_ids = await org_batch.distinct_many(
            tenant, RESOLUTIONS, "movement_id", flt, base={"org_id": org_id, "kind": KIND_INVOICE_LINE},
            path="invoice_line_id", values=flt["invoice_line_id"]["$in"], session=session)
    else:
        movement_ids = await tenant.collection(RESOLUTIONS).distinct(
            "movement_id", flt, **_kw(session))
    heads = await current_resolutions(tenant, org_id, movement_ids, session=session)
    out: Dict[str, List[dict]] = {}
    for head in heads.values():
        if head.get("kind") == KIND_INVOICE_LINE and head.get("invoice_line_id"):
            if line_ids is None or head["invoice_line_id"] in flt["invoice_line_id"]["$in"]:
                out.setdefault(head["invoice_line_id"], []).append(head)
    return out


async def first_resolution_link(tenant, line_id: str, *, session=None) -> Optional[str]:
    """The movement id of a CURRENT resolution that links the line, or None
    (the FG-109 allocation lock treats it like a canonical link)."""
    links = await resolution_links(tenant, tenant.org_id, [line_id], session=session)
    heads = links.get(line_id) or []
    return heads[0]["movement_id"] if heads else None


async def resolution_linked_qty(tenant, line_id: str, *, session=None) -> float:
    links = await resolution_links(tenant, tenant.org_id, [line_id], session=session)
    return sum(_f(h.get("quantity")) or 0.0 for h in links.get(line_id) or [])


async def receipt_names(tenant, org_id: str, item_ids: Iterable[str],
                        project_id: Optional[str] = None) -> Dict[str, List[str]]:
    """Names a receipt's material is known by: the Master item's display
    name, the project's planned material of the item, the item id."""
    ids = sorted({i for i in item_ids if i})
    out: Dict[str, List[str]] = {i: [] for i in ids}
    if not ids:
        return out
    raw = tenant._db                                   # pylint: disable=protected-access
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    for coll in ("md_item", "md_pending_mapping"):
        for doc in await org_batch.find_many(
                tenant, coll, {"tenant_id": org_id, "id": {"$in": ids}},
                {"_id": 0, "id": 1, "display_name": 1, "name": 1},
                base={"tenant_id": org_id}, path="id", values=ids, source=raw[coll]):
            for key in ("display_name", "name"):
                if doc.get(key):
                    out[doc["id"]].append(doc[key])
    pm_flt: Dict[str, Any] = {"org_id": org_id, "item_id": {"$in": ids}, "status": "active"}
    pm_proj = {"_id": 0, "item_id": 1, "material_name": 1}
    pm_base = {"org_id": org_id, "status": "active"}
    if project_id:
        pm_flt["project_id"] = project_id
        planned = await org_batch.find_indexed(
            tenant, "planned_materials", pm_flt, pm_proj, base=pm_base, index_name="project_item",
            index=lambda d: [(p, i) for p in org_batch.path_values(d, "project_id")
                             for i in org_batch.path_values(d, "item_id")],
            need=("project_id", "item_id"), values=[(project_id, i) for i in ids])
    else:
        planned = await org_batch.find_many(tenant, "planned_materials", pm_flt, pm_proj,
                                            base=pm_base, path="item_id", values=ids)
    for pm in planned:
        if pm.get("material_name"):
            out[pm["item_id"]].append(pm["material_name"])
    for i in ids:
        out[i].append(i)
    return out


def _mine(line: dict, project_id: str) -> Tuple[float, bool]:
    """(qty of the line allocated to the project, quantity known)."""
    from app.services.canonical_material_cost import effective_allocations
    mine = [a for a in effective_allocations(line)
            if a["type"] == "project" and a["ref_id"] == project_id]
    if not mine:
        return 0.0, False
    if any(a["qty"] is None for a in mine):
        return _f(line.get("qty")) or 0.0, _f(line.get("qty")) is not None
    return sum(a["qty"] for a in mine), True


async def receipts_state(tenant, org_id: str, project_id: str, inv_rows: List[dict],
                         splits: Dict[str, dict]) -> Dict[str, Any]:
    """Р128 — the office signal state of every unlinked site receipt of the
    project (pure read, NO money: quantity, item, project, candidates)."""
    from app.services.canonical_material_cost import is_subcontract_line
    receipts = await site_receipts(tenant, org_id, project_id=project_id)
    heads = await current_resolutions(tenant, org_id, [r["movement_id"] for r in receipts])
    names = await receipt_names(tenant, org_id, [r.get("item_id") for r in receipts],
                                project_id)
    links = await resolution_links(tenant, org_id, [r.get("id") for r in inv_rows])
    # PR 3 (Р99 + Р130): a current invoice-line decision whose line is no longer
    # a document of an officially entered invoice does not close the signal.
    bad_lines = await unofficial_line_ids(
        tenant, org_id, (h.get("invoice_line_id") for h in heads.values()
                         if h.get("kind") == KIND_INVOICE_LINE))
    # Quantity of each material invoice line of THIS project not yet linked
    # by a resolution: what a pending receipt may be the document of.
    free: Dict[str, float] = {}
    line_by_id: Dict[str, dict] = {}
    for il in inv_rows:
        lid = il.get("id")
        split = splits.get(lid) or {}
        if not lid or is_subcontract_line(il) or (split.get("counted_value") or 0) <= 0:
            continue
        linked = sum(_f(h.get("quantity")) or 0.0 for h in links.get(lid) or []
                     if h.get("project_id") == project_id)
        qty = (split.get("counted_qty") or 0.0) - linked
        if qty > _EPS:
            free[lid] = qty
            line_by_id[lid] = il
    state: List[dict] = []
    for r in receipts:
        mid = r["movement_id"]
        qty = _f(r.get("quantity")) or 0.0
        head = heads.get(mid)
        row_names = names.get(r.get("item_id")) or [r.get("item_id")]
        entry = {"movement_id": mid, "project_id": project_id, "item_id": r.get("item_id"),
                 "material_name": row_names[0], "qty": qty, "unit": r.get("unit"),
                 "recorded_at": r.get("recorded_at"), "resolution": head,
                 "candidate_line_ids": []}
        stale_line = bool(head and head.get("kind") == KIND_INVOICE_LINE
                          and head.get("invoice_line_id") in bad_lines)
        if head and head.get("kind") in KINDS and not stale_line:
            entry.update(status="resolved_" + head["kind"],
                         status_label=STATUS_LABELS[head["kind"]])
        else:
            # No decision, or a legacy one Р130 removed („друго обяснение"):
            # open. The legacy head stays the record to correct.
            cands = [lid for lid, il in line_by_id.items()
                     if free.get(lid, 0) > _EPS and units_match(il.get("unit"), r.get("unit"))
                     and any(names_match(n, il.get("description")) for n in row_names)]
            left = qty
            for lid in cands:
                take = min(free[lid], left)
                free[lid] -= take
                left -= take
                if left <= _EPS:
                    break
            entry["candidate_line_ids"] = cands
            entry.update(status="pending",
                         status_label=QUESTION_LABEL if cands else PENDING_LABEL)
            if stale_line or r.get("reopened") == REOPEN_NOT_OFFICIAL:
                entry.update(needs_re_resolution=True, reopened=REOPEN_NOT_OFFICIAL,
                             status_label=RE_RESOLVE_NOT_OFFICIAL_LABEL,
                             stale_invoice_line_id=(head or {}).get("invoice_line_id")
                             or r.get("ledger_invoice_line_id"))
            elif head:
                entry.update(needs_re_resolution=True, status_label=RE_RESOLVE_LABEL)
        state.append(entry)
    return {"receipts": state,
            "pending_movement_ids": sorted(e["movement_id"] for e in state
                                           if e["status"] == "pending")}


async def office_inbox(tenant, org_id: str) -> Dict[str, Any]:
    """The office's open items: site receipts waiting for a price from a
    document (with the candidate lines — „това ли е?") and invoice lines a technician
    marked „не са за този обект" (the current check, same allocation)."""
    from app.services.canonical_material_cost import project_material_cost
    # PR 3: every project with a site receipt — a linked one is open again when
    # its line's invoice is no longer official (``site_receipts``).
    project_ids = sorted({p for p in await tenant.warehouse_transactions.distinct(
        "project_id", {"org_id": org_id, "action": DIRECT_RECEIPT}) if p})
    receipts: List[dict] = []
    for pid in project_ids:
        cost = await project_material_cost(tenant, org_id, pid)
        for e in cost.get("site_receipts") or []:
            if e["status"] == "pending":
                receipts.append(e)
    line_ids = sorted({c for e in receipts for c in e["candidate_line_ids"]})
    lines = {}
    if line_ids:
        async for il in tenant.invoice_lines.find(
                {"org_id": org_id, "id": {"$in": line_ids}},
                {"_id": 0, "id": 1, "invoice_id": 1, "description": 1, "unit": 1, "qty": 1,
                 "unit_price": 1, "line_total_ex_vat": 1}):
            lines[il["id"]] = il
    for e in receipts:
        e["candidates"] = [lines[c] for c in e["candidate_line_ids"] if c in lines]
    flags = [t for t in await line_checks_state(tenant, org_id)
             if t["status"] == DECISION_NOT_HERE]
    return {"receipts": receipts, "wrong_project_flags": flags, "rule": RULE}


async def line_checks_state(tenant, org_id: str,
                            project_ids: Optional[List[str]] = None) -> List[dict]:
    """(б) — every (material invoice line, project) allocation that has no site
    receipt for it, with its current technician check (or ``open``). A check
    counts only for the allocation it was given on (same allocated qty)."""
    from app.services.canonical_material_cost import effective_allocations, is_subcontract_line
    flt: Dict[str, Any] = {"org_id": org_id, "$or": [{"allocations.type": "project"},
                                                     {"allocation_type": "project"}]}
    rows = [r async for r in tenant.invoice_lines.find(
        flt, {"_id": 0, "id": 1, "invoice_id": 1, "description": 1, "unit": 1, "qty": 1,
              "allocations": 1, "allocation_type": 1, "allocation_ref_id": 1,
              "cost_category": 1, "created_at": 1})]
    rows = [r for r in rows if r.get("id") and not is_subcontract_line(r)]
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    linked = set(await tenant.warehouse_transactions.distinct(
        "invoice_line_id", {"org_id": org_id, "action": {"$exists": True},
                            "invoice_line_id": {"$in": ids}}))
    res_links = await resolution_links(tenant, org_id, ids)
    checks = _current([d async for d in tenant.collection(CHECKS).find(
        {"org_id": org_id, "invoice_line_id": {"$in": ids}}, {"_id": 0})], "subject")
    pending_cands: Dict[Tuple[str, str], bool] = {}
    out: List[dict] = []
    for r in rows:
        for a in effective_allocations(r):
            pid = a["ref_id"]
            if a["type"] != "project" or not pid:
                continue
            if project_ids is not None and pid not in project_ids:
                continue
            if r["id"] in linked or any(h.get("project_id") == pid
                                        for h in res_links.get(r["id"]) or []):
                continue                      # a site receipt exists for it
            key = (r["id"], pid)
            if key not in pending_cands:
                pending_cands[key] = await _pending_candidate(tenant, org_id, r, pid)
            if pending_cands[key]:
                continue                      # the office question „това ли е?" covers it
            qty, _known = _mine(r, pid)
            head = checks.get(f"{r['id']}:{pid}")
            valid = head is not None and abs((_f(head.get("allocated_qty")) or 0) - qty) <= 1e-6
            out.append({"invoice_line_id": r["id"], "invoice_id": r.get("invoice_id"),
                        "project_id": pid, "description": r.get("description"),
                        "unit": r.get("unit"), "allocated_qty": qty,
                        "status": head["decision"] if valid else "open",
                        "check": head if valid else None,
                        "previous_check": head if (head and not valid) else None})
    return out


async def _pending_candidate(tenant, org_id: str, line: dict, project_id: str) -> bool:
    receipts = await site_receipts(tenant, org_id, project_id=project_id)
    if not receipts:
        return False
    heads = await current_resolutions(tenant, org_id, [r["movement_id"] for r in receipts])
    names = await receipt_names(tenant, org_id, [r.get("item_id") for r in receipts], project_id)
    for r in receipts:
        if (heads.get(r["movement_id"]) or {}).get("kind") in KINDS:
            continue                          # decided (a legacy „other" is open again)
        if units_match(line.get("unit"), r.get("unit")) and any(
                names_match(n, line.get("description")) for n in names.get(r.get("item_id")) or []):
            return True
    return False


async def technician_project_ids(tenant, user: dict) -> List[str]:
    """Projects on which the user is the project's technician: a current
    member whose company role is SiteManager / Technician."""
    if user.get("role") not in TECHNICIAN_ROLES:
        return []
    from app.tenancy import project_team
    out = []
    for pid in await project_team.assigned_project_ids(tenant, user["id"]):
        if await project_team.is_member(tenant, user["id"], pid):
            out.append(pid)
    return out


async def technician_tasks(tenant, user: dict) -> Dict[str, Any]:
    pids = await technician_project_ids(tenant, user)
    tasks = await line_checks_state(tenant, tenant.org_id, pids) if pids else []
    names = {}
    if pids:
        async for p in tenant.projects.find({"id": {"$in": pids}},
                                            {"_id": 0, "id": 1, "code": 1, "name": 1}):
            names[p["id"]] = p
    for t in tasks:
        t["project"] = names.get(t["project_id"])
    # R20: no money on the technician's list (description, unit, qty only).
    return {"tasks": [t for t in tasks if t["status"] == "open"],
            "done": [t for t in tasks if t["status"] != "open"], "rule": RULE}


# ═════════════════════════════════════════════ notifications (push only)

def _notif_id(*parts: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "r126:" + ":".join(parts)))


async def _users(tenant, roles, session=None, ids=None) -> List[str]:
    flt: Dict[str, Any] = {"role": {"$in": list(roles)}, "is_active": {"$ne": False}}
    if ids is not None:
        flt["id"] = {"$in": list(ids)}
    rows = await tenant.users.find(flt, {"_id": 0, "id": 1}, **_kw(session)).to_list(500)
    return [r["id"] for r in rows if r.get("id")]


async def notify(tenant, user_ids: Iterable[str], *, ntype: str, subject: str, title: str,
                 message: str, data: Dict[str, Any], session=None) -> int:
    """One row per (type, subject, user) in the existing ``notifications``
    collection (``GET /notifications/my``). Deterministic id: a retry never
    notifies twice."""
    from app.services.project_lifecycle import now_iso
    n = 0
    for uid in user_ids:
        nid = _notif_id(ntype, subject, uid)
        res = await tenant.notifications.update_one(
            {"id": nid},
            {"$setOnInsert": {"id": nid, "org_id": tenant.org_id, "user_id": uid,
                              "type": ntype, "title": title, "message": message,
                              "data": data, "is_read": False, "created_at": now_iso()}},
            upsert=True, **_kw(session))
        n += 1 if getattr(res, "upserted_id", None) is not None else 0
    return n


async def after_site_receipt(tenant, movement_id: str) -> int:
    """(а) push — a site receipt without an invoice line was written."""
    rows = await site_receipts(tenant, tenant.org_id, movement_id=movement_id)
    if not rows:
        return 0
    r = rows[0]
    names = await receipt_names(tenant, tenant.org_id, [r.get("item_id")], r.get("project_id"))
    name = (names.get(r.get("item_id")) or [r.get("item_id")])[0]
    return await notify(
        tenant, await _users(tenant, OFFICE_ROLES), ntype=NOTIFY_RECEIPT, subject=movement_id,
        title="Дошло е количество — закачи цена от документ",
        message="%s: %s %s — приети на обекта без документ за цена (%s)" % (
            r.get("project_id"), r.get("quantity"), r.get("unit"), name),
        data={"movement_id": movement_id, "project_id": r.get("project_id"),
              "link": "/material-matching"})


async def after_line_allocation(tenant, line_id: str) -> Dict[str, int]:
    """(а)/(б) push — an invoice line was allocated: for each project of it,
    ask the office „това ли е?" when a pending site receipt matches, else give
    the project's technicians the check task."""
    from app.services.canonical_material_cost import effective_allocations, is_subcontract_line
    line = await tenant.invoice_lines.find_one({"id": line_id}, {"_id": 0})
    out = {"office": 0, "technician": 0}
    if not line or is_subcontract_line(line):
        return out
    for a in effective_allocations(line):
        pid = a["ref_id"]
        if a["type"] != "project" or not pid:
            continue
        if await _pending_candidate(tenant, tenant.org_id, line, pid):
            out["office"] += await notify(
                tenant, await _users(tenant, OFFICE_ROLES), ntype=NOTIFY_QUESTION,
                subject=f"{line_id}:{pid}", title="Това ли е фактурата за приетата стока?",
                message="%s: ред „%s“ — на обекта има приета стока без фактура" % (
                    pid, line.get("description")),
                data={"invoice_line_id": line_id, "project_id": pid,
                      "link": "/material-matching"})
            continue
        states = await line_checks_state(tenant, tenant.org_id, [pid])
        if not any(s["invoice_line_id"] == line_id and s["status"] == "open" for s in states):
            continue
        from app.tenancy import project_team
        members = await project_team.project_member_ids(tenant, pid)
        techs = await _users(tenant, TECHNICIAN_ROLES, ids=members) if members else []
        qty, _ = _mine(line, pid)
        out["technician"] += await notify(
            tenant, techs, ntype=NOTIFY_LINE_CHECK, subject=f"{line_id}:{pid}:{qty}",
            title="Провери материали по фактура",
            message="„%s“ %s %s — фактурирани към обекта, без приемане на обекта" % (
                line.get("description"), qty, line.get("unit") or ""),
            data={"invoice_line_id": line_id, "project_id": pid,
                  "link": "/material-matching"})
    return out


# ═════════════════════════════════════════════ writes (one transaction each)

def _refuse(status: int, code: str, message: str, **extra):
    from app.services.project_lifecycle import refuse
    return refuse(status, code, message, **extra)


def _text(value: Any, *, required: bool, code: str, message: str) -> Optional[str]:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        if required:
            raise _refuse(400, code, message)
        return None
    from app.services.money_amount import check_reason
    check_reason(text)
    return text


async def _insert_head(coll, doc: dict, session) -> None:
    from pymongo.errors import DuplicateKeyError
    try:
        await coll.insert_one(doc, session=session)
    except DuplicateKeyError:
        raise _refuse(409, "DECISION_CONFLICT",
                      "Някой току-що реши същото — презаредете и проверете")


async def resolve_receipt(user: dict, key: str, movement_id: str, body: Dict[str, Any]
                          ) -> Dict[str, Any]:
    """(а) — the office's decision on one site receipt without an invoice line."""
    from app.services import project_lifecycle as lifecycle
    from app.tenancy.data_access import TenantData
    kind = body.get("kind")
    if kind == KIND_OTHER_REMOVED or "explanation" in body:
        raise _refuse(422, "RESOLUTION_REMOVED",
                      "„Друго обяснение“ отпада (Р130): закачете документ — ред от фактура "
                      "или изписване от склада — или отбележете „материал на възложителя“")
    if kind not in KINDS:
        raise _refuse(422, "UNKNOWN_RESOLUTION",
                      "Изберете: ред от фактура, изписване от склада или материал на възложителя")
    note = _text(body.get("note"), required=False, code="NOTE_REQUIRED",
                 message="Напишете бележка") if kind == KIND_CLIENT_SUPPLIED else None
    corrects = body.get("corrects_resolution_id") or None
    reason = _text(body.get("reason"), required=bool(corrects), code="REASON_REQUIRED",
                   message="Корекцията изисква причина")
    line_id = body.get("invoice_line_id") if kind == KIND_INVOICE_LINE else None
    wh_mid = body.get("warehouse_movement_id") if kind == KIND_WAREHOUSE_ISSUE else None
    if kind == KIND_INVOICE_LINE and not line_id:
        raise _refuse(422, "INVOICE_LINE_REQUIRED", "Изберете ред от фактура")
    if kind == KIND_WAREHOUSE_ISSUE and not wh_mid:
        raise _refuse(422, "WAREHOUSE_MOVEMENT_REQUIRED",
                      "Изберете приемането на обекта на изписването от склада — "
                      "първо запиши изписването")
    fingerprint = {"movement_id": movement_id, "kind": kind, "invoice_line_id": line_id,
                   "warehouse_movement_id": wh_mid, "note": note,
                   "corrects_resolution_id": corrects, "reason": reason}
    tenant = TenantData.for_user(db, user)
    if line_id:
        from app.services.invoice_line_lock import ensure_line_lock
        await ensure_line_lock(tenant, line_id)

    async def work(session):
        rows = await site_receipts(tenant, tenant.org_id, movement_id=movement_id,
                                   session=session)
        if not rows:
            raise _refuse(404, "RECEIPT_NOT_FOUND",
                          "Няма приемане на обекта без фактура с този номер")
        r = rows[0]
        pid = r.get("project_id")
        qty = _f(r.get("quantity")) or 0.0
        head = (await current_resolutions(tenant, tenant.org_id, [movement_id],
                                          session=session)).get(movement_id)
        if head and not corrects:
            raise _refuse(409, "RECEIPT_ALREADY_RESOLVED",
                          "Приемането вече е решено — използвайте корекция",
                          resolution_id=head.get("id"))
        if corrects and (not head or head.get("id") != corrects):
            raise _refuse(409, "RESOLUTION_STALE",
                          "Коригираното решение не е текущото",
                          current_resolution_id=(head or {}).get("id"))
        doc: Dict[str, Any] = {
            "org_id": tenant.org_id, "movement_id": movement_id, "project_id": pid,
            "item_id": r.get("item_id"), "unit": r.get("unit"), "quantity": qty,
            "kind": kind,
            "note": note, "reason": reason,
            "corrects_resolution_id": corrects, "resolved_by": user["id"],
            "resolved_at": lifecycle.now_iso(), "idempotency_key": key, "rule": RULE}
        if kind == KIND_INVOICE_LINE:
            doc.update(await _check_line_link(tenant, r, line_id, movement_id, session))
        elif kind == KIND_WAREHOUSE_ISSUE:
            doc.update(await _check_warehouse_issue(tenant, r, wh_mid, movement_id, session))
        else:
            # Р130 — „материал на възложителя": not ours, 0 € (the receipt is
            # already 0, Р128; nothing else is created or changed).
            doc.update(client_supplied=True, cost_value=0.0)
        seq = int((head or {}).get("seq") or 0) + 1
        doc.update(_id=f"{tenant.org_id}:{movement_id}:{seq}",
                   id=f"srr_{movement_id}_{seq}", seq=seq)
        await _insert_head(tenant.collection(RESOLUTIONS), doc, session)
        public = {k: v for k, v in doc.items() if k != "_id"}
        await lifecycle.audit(
            session, user, action="material.site_receipt.resolve",
            entity_type="warehouse_movement", entity_id=movement_id,
            reason=reason or note or kind,
            diff={"before": head and {k: head.get(k) for k in
                                      ("id", "kind", "invoice_line_id",
                                       "warehouse_movement_id", "explanation", "note",
                                       "resolved_by", "resolved_at")},
                  "after": {k: public.get(k) for k in
                            ("id", "kind", "invoice_line_id", "warehouse_movement_id",
                             "note", "client_supplied", "cost_value", "seq",
                             "corrects_resolution_id", "resolved_by", "resolved_at")},
                  "re_resolves_removed_kind": bool(
                      head and head.get("kind") == KIND_OTHER_REMOVED),
                  "rule": RULE},
            key=key, source_flow="FLOW-009")
        return {"ok": True, "resolution": public}

    return await lifecycle.keyed_transaction(user, key, "material.site_receipt.resolve",
                                             fingerprint, work)


async def _check_line_link(tenant, receipt: dict, line_id: str, movement_id: str,
                           session) -> Dict[str, Any]:
    from app.services.canonical_material_cost import is_subcontract_line
    from app.services.invoice_line_lock import bump_line_lock
    await bump_line_lock(tenant, line_id, session=session)       # FG-109 / Addendum K
    line = await tenant.invoice_lines.find_one({"id": line_id}, {"_id": 0}, session=session)
    if not line:
        raise _refuse(404, "INVOICE_LINE_NOT_FOUND", "Няма такъв ред от фактура")
    if is_subcontract_line(line):
        raise _refuse(422, "INVOICE_LINE_NOT_MATERIAL",
                      "Редът е на подизпълнител, не е материал")
    inv = await tenant.invoices.find_one({"id": line.get("invoice_id")},
                                         {"_id": 0, "status": 1}, session=session)
    if inv and inv.get("status") == "Cancelled":
        raise _refuse(422, "INVOICE_CANCELLED", "Фактурата е анулирана")
    # PR 3 (Р99 + Р130): only an officially entered supplier invoice is cost
    # (FIX-MAT-02). A line of a Draft (or missing) invoice is no price from a
    # document yet — linking it would close the signal at 0 €. The signal stays
    # open until the invoice is entered officially.
    from app.services.official_invoice import is_officially_entered
    if not is_officially_entered(inv):
        raise _refuse(422, "INVOICE_NOT_OFFICIAL",
                      "Фактурата още не е въведена официално (чернова)",
                      invoice_status=(inv or {}).get("status"))
    pid = receipt.get("project_id")
    allocated, known = _mine(line, pid)
    if allocated <= 0:
        raise _refuse(422, "INVOICE_LINE_PROJECT_MISMATCH",
                      "Редът не е разпределен към обекта на приемането")
    if not units_match(line.get("unit"), receipt.get("unit")):
        raise _refuse(422, "INVOICE_LINE_UNIT_MISMATCH",
                      "Мярката на реда е различна от мярката на приемането")
    qty = _f(receipt.get("quantity")) or 0.0
    taken = 0.0
    async for row in tenant.warehouse_transactions.find(
            {"action": DIRECT_RECEIPT, "invoice_line_id": line_id, "project_id": pid},
            {"_id": 0, "quantity": 1}, session=session):
        taken += _f(row.get("quantity")) or 0.0
    for h in (await resolution_links(tenant, tenant.org_id, [line_id],
                                     session=session)).get(line_id) or []:
        if h.get("movement_id") != movement_id and h.get("project_id") == pid:
            taken += _f(h.get("quantity")) or 0.0
    if known and taken + qty > allocated + 1e-6:
        raise _refuse(422, "INVOICE_LINE_QTY_EXCEEDED",
                      "Приемането е повече от неприетото количество на реда към обекта",
                      allocated=allocated, already_linked=taken, quantity=qty)
    return {"invoice_line_id": line_id, "invoice_id": line.get("invoice_id"),
            "invoice_value": round((_f(line.get("line_total_ex_vat")) or 0.0)
                                   / (_f(line.get("qty")) or 1.0) * qty, 4)}


async def _check_warehouse_issue(tenant, receipt: dict, wh_mid: str, movement_id: str,
                                 session) -> Dict[str, Any]:
    acc = await tenant.warehouse_transactions.find_one(
        {"movement_id": wh_mid, "action": ACCEPT}, {"_id": 0}, session=session)
    origin = (acc or {}).get("transit_origin") or {}
    if not acc or origin.get("action") != WAREHOUSE_DISPATCH:
        raise _refuse(422, "NOT_A_WAREHOUSE_ISSUE",
                      "Няма прието изписване от склада с този номер — първо запиши "
                      "изписването")
    if acc.get("project_id") != receipt.get("project_id") or \
            acc.get("item_id") != receipt.get("item_id"):
        raise _refuse(422, "WAREHOUSE_ISSUE_MISMATCH",
                      "Изписването е за друг обект или друг материал")
    # PR 3 (AUDIT-2 round 3 F2, Р128 / Р130 / Р133): an issue that is itself
    # made of material received on a site (returned and issued again) is no
    # document for a price — it would bring back a receiver's price, or close
    # a loop. The office links the original document (the invoice line) instead.
    from app.services.canonical_material_cost import site_receipt_origin_parts
    if (await site_receipt_origin_parts(tenant, tenant.org_id, [wh_mid])).get(wh_mid):
        raise _refuse(422, "WAREHOUSE_ISSUE_FROM_SITE_RECEIPT",
                      "Изписването е от материал, приет на обект — то не е документ за "
                      "цена. Закачете фактурата на този материал")
    acc_qty = _f(acc.get("accepted_quantity")) or _f(acc.get("quantity")) or 0.0
    taken = 0.0
    async for d in tenant.collection(RESOLUTIONS).find(
            {"kind": KIND_WAREHOUSE_ISSUE, "warehouse_movement_id": wh_mid},
            {"_id": 0, "movement_id": 1}, session=session):
        if d["movement_id"] == movement_id:
            continue
        head = (await current_resolutions(tenant, tenant.org_id, [d["movement_id"]],
                                          session=session)).get(d["movement_id"])
        if head and head.get("kind") == KIND_WAREHOUSE_ISSUE and \
                head.get("warehouse_movement_id") == wh_mid:
            taken += _f(head.get("quantity")) or 0.0
    qty = _f(receipt.get("quantity")) or 0.0
    if taken + qty > acc_qty + 1e-6:
        raise _refuse(422, "WAREHOUSE_ISSUE_QTY_EXCEEDED",
                      "Изписването от склада е за по-малко количество",
                      accepted=acc_qty, already_matched=taken, quantity=qty)
    return {"warehouse_movement_id": wh_mid}


async def check_line(user: dict, key: str, line_id: str, body: Dict[str, Any]
                     ) -> Dict[str, Any]:
    """(б) — the project technician's check of an invoice line allocated to
    the project: ``confirmed`` or ``not_for_this_project`` (flag for the
    office). Moves no money and no cost."""
    from app.services import project_lifecycle as lifecycle
    from app.services.canonical_material_cost import is_subcontract_line
    from app.tenancy.data_access import TenantData
    pid = body.get("project_id")
    decision = body.get("decision")
    if not isinstance(pid, str) or not pid:
        raise _refuse(422, "PROJECT_REQUIRED", "Посочете обект")
    if decision not in DECISIONS:
        raise _refuse(422, "UNKNOWN_DECISION", "Изберете: потвърждавам или не са за обекта")
    note = _text(body.get("note"), required=decision == DECISION_NOT_HERE,
                 code="NOTE_REQUIRED", message="Напишете защо не са за този обект")
    qty_present = None
    if decision == DECISION_PARTIAL:     # RC90 WP-07 (Р198): ⚠ only part is here
        qty_present = _f(body.get("qty_present"))
        if qty_present is None or isinstance(body.get("qty_present"), bool) or qty_present < 0:
            raise _refuse(422, "QTY_PRESENT_REQUIRED", "Посочете колко има на обекта")
    corrects = body.get("corrects_check_id") or None
    tenant = TenantData.for_user(db, user)
    # Permission: only the project's technician (Р126 „техникът на обекта").
    if pid not in await technician_project_ids(tenant, user):
        raise _refuse(403, "NOT_PROJECT_TECHNICIAN",
                      "Само техникът на обекта потвърждава материалите")
    fingerprint = {"invoice_line_id": line_id, "project_id": pid, "decision": decision,
                   "note": note, "corrects_check_id": corrects, "qty_present": qty_present}

    async def work(session):
        line = await tenant.invoice_lines.find_one({"id": line_id}, {"_id": 0},
                                                   session=session)
        if not line or is_subcontract_line(line):
            raise _refuse(404, "INVOICE_LINE_NOT_FOUND", "Няма такъв ред от фактура")
        qty, _ = _mine(line, pid)
        if qty <= 0:
            raise _refuse(422, "INVOICE_LINE_PROJECT_MISMATCH",
                          "Редът не е разпределен към този обект")
        subject = f"{line_id}:{pid}"
        heads = _current([d async for d in tenant.collection(CHECKS).find(
            {"subject": subject}, {"_id": 0}, session=session)], "subject")
        head = heads.get(subject)
        same_alloc = head is not None and abs((_f(head.get("allocated_qty")) or 0) - qty) <= 1e-6
        if same_alloc and not corrects:
            raise _refuse(409, "LINE_ALREADY_CHECKED", "Редът вече е проверен",
                          check_id=head.get("id"))
        if corrects and (not head or head.get("id") != corrects):
            raise _refuse(409, "CHECK_STALE", "Коригираната проверка не е текущата")
        if qty_present is not None and qty_present >= qty - 1e-9:
            raise _refuse(422, "QTY_PRESENT_NOT_PARTIAL",
                          "Количеството е цялото — изберете „Има го“")
        seq = int((head or {}).get("seq") or 0) + 1
        doc = {"_id": f"{tenant.org_id}:{subject}:{seq}", "id": f"ilc_{line_id}_{pid}_{seq}",
               "org_id": tenant.org_id, "subject": subject, "seq": seq,
               "invoice_line_id": line_id, "invoice_id": line.get("invoice_id"),
               "project_id": pid, "allocated_qty": qty, "decision": decision, "note": note,
               "corrects_check_id": corrects, "checked_by": user["id"],
               "checked_at": lifecycle.now_iso(), "idempotency_key": key, "rule": RULE}
        if qty_present is not None:
            doc["qty_present"] = qty_present
        await _insert_head(tenant.collection(CHECKS), doc, session)
        public = {k: v for k, v in doc.items() if k != "_id"}
        notified = 0
        if decision in (DECISION_NOT_HERE, DECISION_PARTIAL):
            notified = await notify(
                tenant, await _users(tenant, OFFICE_ROLES, session=session),
                ntype=NOTIFY_LINE_FLAG, subject=public["id"],
                title="Материали по фактура — не са за този обект",
                message="%s: „%s“ — техникът: %s" % (pid, line.get("description"), note),
                data={"invoice_line_id": line_id, "project_id": pid, "check_id": public["id"],
                      "link": "/material-matching"}, session=session)
        await lifecycle.audit(
            session, user, action="material.invoice_line_site.check",
            entity_type="invoice_line", entity_id=line_id, reason=note or decision,
            diff={"before": head and {k: head.get(k) for k in ("id", "decision", "note")},
                  "after": {k: public.get(k) for k in ("id", "decision", "note", "project_id",
                                                       "allocated_qty", "seq")},
                  "notified": notified, "rule": RULE},
            key=key, source_flow="FLOW-009")
        return {"ok": True, "check": public, "notified": notified}

    return await lifecycle.keyed_transaction(user, key, "material.invoice_line_site.check",
                                             fingerprint, work)


# ═════════════════════════════════════════════ RC90 WP-07 — checks of receipt lines
#
# Р196(3): every receipt line is checked on the site: by the project's technician
# (✓ / ⚠ / ✗ above, ``check_line``), by the system when the technician bought it himself
# (``self_confirmed``, В5), and by the office for a project without a technician,
# company property and the car (``office_confirmed``). The record is the same
# append-only ``invoice_line_site_checks`` row (seq + 1 corrects, never an edit).
# The subject of a project allocation stays ``<line>:<project>`` (the shape above);
# a non-project destination is ``<line>:<type>:<ref>``.

def check_subject(line_id: str, dest_type: str, ref_id: str) -> str:
    if dest_type == "project":
        return f"{line_id}:{ref_id}"
    return f"{line_id}:{dest_type}:{ref_id}"


async def current_checks(tenant, line_ids: Iterable[str], *, session=None) -> Dict[str, dict]:
    """{subject: the current (highest seq) check} of the given lines."""
    ids = [i for i in line_ids if i]
    if not ids:
        return {}
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    return _current(await org_batch.find_many(
        tenant, CHECKS, {"invoice_line_id": {"$in": ids}}, {"_id": 0},
        base={}, path="invoice_line_id", values=ids, session=session), "subject")


async def project_technician_ids(tenant, project_id: str) -> List[str]:
    """The current SiteManager / Technician members of a project."""
    from app.tenancy import project_team
    members = await project_team.project_member_ids(tenant, project_id)
    return await _users(tenant, TECHNICIAN_ROLES, ids=members) if members else []


async def write_check(tenant, user: dict, *, line: dict, dest_type: str, ref_id: str,
                      qty: float, decision: str, note: Optional[str], key: Optional[str],
                      corrects: Optional[str] = None, session=None,
                      source: str = "office") -> dict:
    """Write ONE check record (``office_confirmed`` / ``self_confirmed``) with its
    AuditEvent. A current check of the same allocation is corrected (seq + 1) only when
    ``corrects`` names it; otherwise 409 ``LINE_ALREADY_CHECKED``."""
    from app.services import project_lifecycle as lifecycle
    if decision not in (DECISION_OFFICE, DECISION_SELF):
        raise _refuse(422, "UNKNOWN_DECISION", "Непознат изход на проверката")
    subject = check_subject(line["id"], dest_type, ref_id)
    kw = {"session": session} if session is not None else {}
    heads = _current([d async for d in tenant.collection(CHECKS).find(
        {"subject": subject}, {"_id": 0}, **kw)], "subject")
    head = heads.get(subject)
    same_alloc = head is not None and abs((_f(head.get("allocated_qty")) or 0) - qty) <= 1e-6
    if same_alloc and corrects != head.get("id"):
        raise _refuse(409, "LINE_ALREADY_CHECKED", "Редът вече е проверен", check_id=head.get("id"))
    seq = int((head or {}).get("seq") or 0) + 1
    doc = {"_id": f"{tenant.org_id}:{subject}:{seq}",
           "id": "ilc_%s_%s" % (subject.replace(":", "_"), seq),
           "org_id": tenant.org_id, "subject": subject, "seq": seq,
           "invoice_line_id": line["id"], "invoice_id": line.get("invoice_id"),
           "project_id": ref_id if dest_type == "project" else None,
           "dest_type": dest_type, "dest_ref_id": ref_id,
           "allocated_qty": qty, "decision": decision, "note": note,
           "corrects_check_id": head.get("id") if (same_alloc and head) else None,
           "checked_by": user["id"], "checked_at": lifecycle.now_iso(),
           "idempotency_key": key, "rule": "RC90_WP07_R196_line_check", "source": source}
    await _insert_head(tenant.collection(CHECKS), doc, session)
    public = {k: v for k, v in doc.items() if k != "_id"}
    await lifecycle.audit(
        session, user, action="material.invoice_line_site.check", entity_type="invoice_line",
        entity_id=line["id"], reason=note or decision,
        diff={"before": head and {k: head.get(k) for k in ("id", "decision", "note")},
              "after": {k: public.get(k) for k in ("id", "decision", "note", "dest_type",
                                                   "dest_ref_id", "allocated_qty", "seq")},
              "rule": doc["rule"]},
        key=key, source_flow="FLOW-020")
    return public
