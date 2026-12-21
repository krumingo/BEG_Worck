"""
RC90 fix-07, BOT4-17 (FLOW-004 → FLOW-006): the invoice made from an accepted client act.

„Фактурирай акта“ (``client_acts.invoice_act``) writes an invoice whose lines and sums are
exactly the act's, linked both ways (``invoices.act_id`` / ``client_acts.invoice_id``). While
that link stands:

  * the lines, the VAT rate and the discount of the invoice do not change (409
    ``INVOICE_FROM_ACT_LOCKED``) — in any status; the other fields stay editable;
  * cancelling the invoice, or deleting its draft, releases the act in the same transaction:
    ``client_acts.invoice_id`` / ``invoiced_at`` / ``invoiced_by`` are cleared, the past stays
    in ``invoice_history`` — the act is „не е фактуриран“ again and can be invoiced or
    reversed by the existing routes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

LOCKED = "INVOICE_FROM_ACT_LOCKED"
_LINE_FIELDS = ("description", "unit", "qty", "unit_price", "discount_percent", "discount_amount")
_TEXT_FIELDS = ("description", "unit")


def _norm(line: Dict[str, Any]) -> List[Any]:
    out: List[Any] = []
    for f in _LINE_FIELDS:
        v = line.get(f)
        out.append((v or "") if f in _TEXT_FIELDS else round(float(v or 0), 6))
    return out


def same_lines(a: Optional[List[dict]], b: Optional[List[dict]]) -> bool:
    """The same rows with the same inputs (ids, order numbers and derived totals ignored)."""
    return [_norm(x) for x in a or []] == [_norm(x) for x in b or []]


async def linked_act(tenant, invoice: Optional[dict], *, session=None) -> Optional[dict]:
    """The act this invoice was made from, while the two still point at each other."""
    if not invoice or not invoice.get("act_id"):
        return None
    act = await tenant.client_acts.find_one({"id": invoice["act_id"]},
                                            {"_id": 0, "id": 1, "act_number": 1, "invoice_id": 1},
                                            session=session)
    return act if act and act.get("invoice_id") == invoice["id"] else None


async def refuse_if_from_act(tenant, invoice: Optional[dict], *, session=None) -> None:
    """409 when the lines / sums of an invoice tied to its act would change."""
    act = await linked_act(tenant, invoice, session=session)
    if act:
        raise HTTPException(status_code=409, detail={
            "error_code": LOCKED, "invoice_id": invoice["id"], "act_id": act["id"],
            "act_number": act.get("act_number"),
            "message": "Фактурата е по акт %s — редовете и сумите ѝ са същите като в акта и не се "
                       "сменят тук. Ако актът е грешен: анулирайте фактурата (или изтрийте черновата) и сторнирайте акта."
                       % (act.get("act_number") or "")})


async def release_act(tenant, user: dict, invoice: dict, event: str, *, session=None) -> Optional[str]:
    """The invoice is cancelled / its draft deleted: the act is not invoiced any more.
    Returns the id of the released act (None: the invoice is not tied to an act)."""
    act = await linked_act(tenant, invoice, session=session)
    if not act:
        return None
    now = datetime.now(timezone.utc).isoformat()
    await tenant.client_acts.update_one(
        {"id": act["id"], "invoice_id": invoice["id"]},
        {"$set": {"invoice_id": None, "invoiced_at": None, "invoiced_by": None, "updated_at": now},
         "$push": {"invoice_history": {"invoice_id": invoice["id"], "at": now, "by": user["id"],
                                       "event": event}}}, session=session)
    return act["id"]
