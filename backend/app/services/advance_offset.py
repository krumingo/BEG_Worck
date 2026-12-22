"""
FIX-INV-01 — "прихванат аванс": a final invoice names the proforma(s) whose PAID advance
it offsets.

Canon:
  FLOW-008 §Аванси „Авансът не е печалба. Той е получени пари, които се прихващат към
           бъдещи актове/фактури.“ The project shows apart: получен аванс, прихванат аванс,
           неприхванат остатък по аванса.
  Р86 / Р90 a proforma is not revenue by itself; a paid advance on a proforma is revenue
           ONCE, when it is paid (``revenue_documents.received_revenue``, unchanged).
  FLOW-006 one Payment ledger: an offset is NOT a payment — no ``finance_payments`` /
           ``payment_allocations`` row is written, no money moves, no revenue is added.
  CLAUDE.md §2.9 / §7 no edit, no delete: an offset is undone by a reversal record.

The record (collection ``advance_offsets``, tenant scoped through ``TenantData``):
  id, org_id, project_id, final_invoice_id, proforma_id, amount (gross, с ДДС — the money
  of the advance), status ``active`` | ``reversed`` (the original, kept, with
  ``reversed_by_offset_id``) | ``reversal`` (the reversal row, ``reverses_offset_id``),
  created_by / created_at, idempotency_key; reason on the reversal.
Only ``active`` rows count. A reversed original and its reversal row are history.

Effects (read by finance.update_invoice_status, finance._invoice_remaining, received_revenue):
  amount still due of the final invoice = total − active offsets − its own payments;
  available advance of a proforma = paid on it (active Inflow allocations of active
  payments) − active offsets of it.

Pure helpers + reads; the writes are in ``routes/finance.py`` (same locks, idempotency
and AuditEvent as the payment writes).

Р168 (Р167(1) „Аванс — в двете посоки по един и същ ред“) — the SAME record and routes for
supplier (Received) invoices; no second mechanism:
  final document  a Received Invoice (not itself an advance), open, on a project;
  advance doc     a Received document of the same supplier (``supplier_counterparty_id``
                  when both have it, else the ЕИК), project and currency that is either an
                  Invoice marked ``is_advance`` (the Bulgarian „фактура за аванс“ — a tax
                  invoice, ЗДДС чл. 113(4)) or a Proforma (the FIX-INV-01 mirror);
                  ``proforma_id`` on the record names it in both directions;
  paid on it      active allocations of active OUTFLOW payments (FLOW-006);
  project cost    once (CLAUDE.md §7): an advance document counts only for what is not
                  yet deducted — ``received_cost_share`` scales its lines in the two
                  cost chokepoints (canonical_material_cost.project_allocated_invoice_lines,
                  invoice_allocation.received_line_allocations); the final invoice
                  counts in full.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

COLLECTION = "advance_offsets"
OFFSET_ACTIVE = "active"
OFFSET_REVERSED = "reversed"
OFFSET_REVERSAL = "reversal"
SOURCE_FLOW = "FLOW-008"

ACTION_CREATED = "finance.advance_offset.created"
ACTION_REVERSED = "finance.advance_offset.reversed"

# the invoice fields an offset depends on (same client, same project, final vs proforma)
LINK_FIELDS = ("direction", "kind", "project_id", "counterparty_eik", "counterparty_name",
               "vat_percent", "is_advance", "supplier_counterparty_id")

# error codes
NOT_A_FINAL_INVOICE = "ADVANCE_OFFSET_NOT_A_FINAL_INVOICE"
FINAL_NOT_OPEN = "ADVANCE_OFFSET_FINAL_NOT_OPEN"
NEEDS_PROJECT = "ADVANCE_OFFSET_NEEDS_PROJECT"
PROFORMA_INVALID = "ADVANCE_OFFSET_PROFORMA_INVALID"
OTHER_PROJECT = "ADVANCE_OFFSET_OTHER_PROJECT"
OTHER_CLIENT = "ADVANCE_OFFSET_OTHER_CLIENT"
OTHER_SUPPLIER = "ADVANCE_OFFSET_OTHER_SUPPLIER"
EXCEEDS_ADVANCE = "ADVANCE_OFFSET_EXCEEDS_ADVANCE"
EXCEEDS_DUE = "ADVANCE_OFFSET_EXCEEDS_DUE"
ALREADY_REVERSED = "ADVANCE_OFFSET_ALREADY_REVERSED"
OFFSET_EXISTS = "ADVANCE_OFFSET_EXISTS"


def active(flt: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out = dict(flt or {})
    out["status"] = OFFSET_ACTIVE
    return out


def client_key(inv: Optional[dict]) -> tuple:
    """The client of an issued document: its ЕИК, else its name (case / spaces ignored)."""
    inv = inv or {}
    eik = (inv.get("counterparty_eik") or "").strip()
    if eik:
        return ("eik", eik)
    return ("name", " ".join((inv.get("counterparty_name") or "").split()).lower())


def supplier_match(a: Optional[dict], b: Optional[dict]) -> bool:
    """Р168: the same supplier — ``supplier_counterparty_id`` when both documents have it,
    else the ЕИК (both present). A document with neither matches nothing."""
    a, b = a or {}, b or {}
    ca, cb = (a.get("supplier_counterparty_id") or "").strip(), (b.get("supplier_counterparty_id") or "").strip()
    if ca and cb:
        return ca == cb
    ea, eb = (a.get("counterparty_eik") or "").strip(), (b.get("counterparty_eik") or "").strip()
    return bool(ea) and ea == eb


def is_final_invoice(inv: Optional[dict]) -> bool:
    """An invoice that may deduct an advance: Issued Invoice (FIX-INV-01) or Received
    Invoice that is not itself an advance invoice (Р168)."""
    inv = inv or {}
    if (inv.get("kind") or "Invoice") != "Invoice":
        return False
    if inv.get("direction") == "Issued":
        return True
    return inv.get("direction") == "Received" and not inv.get("is_advance")


def is_issued_proforma(inv: Optional[dict]) -> bool:
    inv = inv or {}
    return (inv.get("direction") == "Issued" and inv.get("kind") == "Proforma"
            and inv.get("status") not in ("Draft", "Cancelled"))


def is_received_advance(inv: Optional[dict]) -> bool:
    """Р168: a supplier's advance document — a Received Proforma or a Received Invoice
    marked ``is_advance`` — officially entered (not Draft / Cancelled)."""
    inv = inv or {}
    if inv.get("direction") != "Received" or inv.get("status") in ("Draft", "Cancelled"):
        return False
    kind = inv.get("kind") or "Invoice"
    return kind == "Proforma" or (kind == "Invoice" and bool(inv.get("is_advance")))


def is_advance_document(inv: Optional[dict]) -> bool:
    """Whose paid money an offset uses (any status): an Issued Proforma, a Received
    Proforma, a Received Invoice marked ``is_advance``."""
    inv = inv or {}
    kind = inv.get("kind") or "Invoice"
    if kind == "Proforma":
        return inv.get("direction") in ("Issued", "Received")
    return inv.get("direction") == "Received" and kind == "Invoice" and bool(inv.get("is_advance"))


def advance_fits(final: Optional[dict], adv: Optional[dict]) -> bool:
    """The advance document is of the kind the final invoice's direction takes."""
    if (final or {}).get("direction") == "Received":
        return is_received_advance(adv)
    return is_issued_proforma(adv)


def same_party(final: Optional[dict], adv: Optional[dict]) -> bool:
    if (final or {}).get("direction") == "Received":
        return supplier_match(final, adv)
    return client_key(adv) == client_key(final) and bool(client_key(final)[1])


def payment_direction(adv: Optional[dict]) -> str:
    """The money of an advance: Inflow for an issued one, Outflow for a supplier's."""
    return "Outflow" if (adv or {}).get("direction") == "Received" else "Inflow"


def amount_due(inv: Optional[dict]) -> float:
    """What the client still owes on a document: total − its payments − the advance
    offset against it (the stored fields written by finance.update_invoice_status)."""
    inv = inv or {}
    left = (float(inv.get("total") or 0) - float(inv.get("paid_amount") or 0)
            - float(inv.get("advance_offset_amount") or 0))
    return round(max(0.0, left), 2)


async def offset_total(tenant: Any, *, final_invoice_id: Optional[str] = None,
                       proforma_id: Optional[str] = None, session=None) -> float:
    flt: Dict[str, Any] = {}
    if final_invoice_id:
        flt["final_invoice_id"] = final_invoice_id
    if proforma_id:
        flt["proforma_id"] = proforma_id
    rows = await tenant.advance_offsets.find(
        active(flt), {"_id": 0, "amount": 1}, session=session).to_list(1000)
    return round(sum(float(r.get("amount") or 0) for r in rows), 2)


async def has_offset_history(tenant: Any, final_invoice_id: str, session=None) -> bool:
    return await tenant.advance_offsets.count(
        {"final_invoice_id": final_invoice_id}, session=session) > 0


async def proforma_paid(tenant: Any, proforma_id: str, *, exclude_allocation_ids: Iterable[str] = (),
                        session=None, direction: str = "Inflow") -> float:
    """The money received on a proforma: active allocations of active Inflow payments
    (Р168: for a supplier's advance, ``direction="Outflow"`` — the money paid on it)."""
    from app.services.payment_state import active_allocations, active_payments
    flt: Dict[str, Any] = {"invoice_id": proforma_id}
    excl = [a for a in exclude_allocation_ids if a]
    if excl:
        flt["id"] = {"$nin": excl}
    allocs = await tenant.payment_allocations.find(
        active_allocations(flt), {"_id": 0, "payment_id": 1, "amount_allocated": 1},
        session=session).to_list(1000)
    pay_ids = sorted({a.get("payment_id") for a in allocs if a.get("payment_id")})
    if not pay_ids:
        return 0.0
    pays = {p["id"] for p in await tenant.finance_payments.find(
        active_payments({"id": {"$in": pay_ids}, "direction": direction}), {"_id": 0, "id": 1},
        session=session).to_list(1000)}
    return round(sum(float(a.get("amount_allocated") or 0) for a in allocs
                     if a.get("payment_id") in pays), 2)


async def proforma_advance(tenant: Any, proforma: dict, session=None) -> Dict[str, float]:
    """received / offset / available (gross) of one proforma (Р168: or supplier advance)."""
    received = await proforma_paid(tenant, proforma["id"], session=session,
                                   direction=payment_direction(proforma))
    offset = await offset_total(tenant, proforma_id=proforma["id"], session=session)
    return {"received": received, "offset": offset,
            "available": round(max(0.0, received - offset), 2)}


async def candidates(tenant: Any, final: dict) -> List[Dict[str, Any]]:
    """The proformas a final invoice may offset: issued proformas of the same project and
    client with a paid, not-yet-offset advance (for the picker)."""
    if not final.get("project_id"):
        return []
    out = []
    if final.get("direction") == "Received":
        flt = {"project_id": final["project_id"], "direction": "Received",
               "$or": [{"kind": "Proforma"}, {"kind": "Invoice", "is_advance": True}],
               "status": {"$nin": ["Draft", "Cancelled"]}}
    else:
        flt = {"project_id": final["project_id"], "direction": "Issued", "kind": "Proforma",
               "status": {"$nin": ["Draft", "Cancelled"]}}
    rows = await tenant.invoices.find(flt, {"_id": 0}).to_list(500)
    for pf in rows:
        if pf.get("id") == final.get("id") or not advance_fits(final, pf) \
                or not same_party(final, pf) \
                or (pf.get("currency") or "EUR") != (final.get("currency") or "EUR"):
            continue
        adv = await proforma_advance(tenant, pf)
        if adv["available"] <= 0:
            continue
        out.append({"proforma_id": pf["id"], "invoice_no": pf.get("invoice_no"),
                    "issue_date": pf.get("issue_date"), "total": pf.get("total"), **adv})
    out.sort(key=lambda r: (r.get("issue_date") or "", r.get("invoice_no") or ""))
    return out


async def received_cost_share(tenant: Any, org_id: str, invoice_ids: Iterable[str], *,
                              session=None) -> Dict[str, float]:
    """Р168 — project cost counted once (CLAUDE.md §7). {advance invoice id: the share of
    it still counted as cost} for the supplier advance documents among ``invoice_ids``
    that have ACTIVE deductions: 1 − deducted / total (gross / gross), never below 0. A
    deducted advance is cost no more — the final invoice that deducts it carries the cost
    in full. Ids not in the result count in full (factor 1). Issued documents never take
    part (revenue is not cost)."""
    ids = sorted({i for i in invoice_ids if i})
    if not ids:
        return {}
    kw = {"session": session} if session is not None else {}
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    rows = await org_batch.find_many(
        tenant, "advance_offsets", active({"org_id": org_id, "proforma_id": {"$in": ids}}),
        {"_id": 0, "proforma_id": 1, "amount": 1}, base=active({"org_id": org_id}),
        path="proforma_id", values=ids, limit=20000, session=session)
    if not rows:
        return {}
    used: Dict[str, float] = {}
    for r in rows:
        used[r["proforma_id"]] = used.get(r["proforma_id"], 0.0) + abs(float(r.get("amount") or 0))
    out: Dict[str, float] = {}
    for inv in await org_batch.find_many(
            tenant, "invoices", {"org_id": org_id, "id": {"$in": sorted(used)}, "direction": "Received"},
            {"_id": 0, "id": 1, "total": 1}, base={"org_id": org_id, "direction": "Received"},
            path="id", values=sorted(used), **kw):
        total = float(inv.get("total") or 0)
        if total <= 0:
            continue
        out[inv["id"]] = max(0.0, 1.0 - used[inv["id"]] / total)
    return out


def scale_line_amounts(line: dict, factor: float,
                       fields=("line_total_ex_vat", "vat_amount", "line_total_inc_vat")) -> dict:
    """A supplier line read for cost, its money scaled by ``factor`` (read time only)."""
    for f in fields:
        if line.get(f) is not None:
            line[f] = float(line[f] or 0) * factor
    return line
