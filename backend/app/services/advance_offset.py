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
               "vat_percent")

# error codes
NOT_A_FINAL_INVOICE = "ADVANCE_OFFSET_NOT_A_FINAL_INVOICE"
FINAL_NOT_OPEN = "ADVANCE_OFFSET_FINAL_NOT_OPEN"
NEEDS_PROJECT = "ADVANCE_OFFSET_NEEDS_PROJECT"
PROFORMA_INVALID = "ADVANCE_OFFSET_PROFORMA_INVALID"
OTHER_PROJECT = "ADVANCE_OFFSET_OTHER_PROJECT"
OTHER_CLIENT = "ADVANCE_OFFSET_OTHER_CLIENT"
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


def is_final_invoice(inv: Optional[dict]) -> bool:
    inv = inv or {}
    return inv.get("direction") == "Issued" and (inv.get("kind") or "Invoice") == "Invoice"


def is_issued_proforma(inv: Optional[dict]) -> bool:
    inv = inv or {}
    return (inv.get("direction") == "Issued" and inv.get("kind") == "Proforma"
            and inv.get("status") not in ("Draft", "Cancelled"))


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
                        session=None) -> float:
    """The money received on a proforma: active allocations of active Inflow payments."""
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
        active_payments({"id": {"$in": pay_ids}, "direction": "Inflow"}), {"_id": 0, "id": 1},
        session=session).to_list(1000)}
    return round(sum(float(a.get("amount_allocated") or 0) for a in allocs
                     if a.get("payment_id") in pays), 2)


async def proforma_advance(tenant: Any, proforma: dict, session=None) -> Dict[str, float]:
    """received / offset / available (gross) of one proforma."""
    received = await proforma_paid(tenant, proforma["id"], session=session)
    offset = await offset_total(tenant, proforma_id=proforma["id"], session=session)
    return {"received": received, "offset": offset,
            "available": round(max(0.0, received - offset), 2)}


async def candidates(tenant: Any, final: dict) -> List[Dict[str, Any]]:
    """The proformas a final invoice may offset: issued proformas of the same project and
    client with a paid, not-yet-offset advance (for the picker)."""
    if not final.get("project_id"):
        return []
    out = []
    rows = await tenant.invoices.find(
        {"project_id": final["project_id"], "direction": "Issued", "kind": "Proforma",
         "status": {"$nin": ["Draft", "Cancelled"]}}, {"_id": 0}).to_list(500)
    for pf in rows:
        if client_key(pf) != client_key(final) or not client_key(pf)[1]:
            continue
        adv = await proforma_advance(tenant, pf)
        if adv["available"] <= 0:
            continue
        out.append({"proforma_id": pf["id"], "invoice_no": pf.get("invoice_no"),
                    "issue_date": pf.get("issue_date"), "total": pf.get("total"), **adv})
    out.sort(key=lambda r: (r.get("issue_date") or "", r.get("invoice_no") or ""))
    return out
