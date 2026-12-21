"""
RC90 WP-11 — a tool or a machine bought on a receipt becomes a DRAFT asset (Р197).

One path, continued from WP-07: ``services/receipts.py`` already keeps the line as company
property (``line_kind`` tool / machine, allocation ``company_asset``, ``holder_user_id``).
When the office approves the receipt, every such line gives one draft per piece in
``asset_intake_pending`` — the queue of „Чакащи за одобрение“. Approving the draft
(``routes/assets_intake_pending.py``) creates the asset with its QR; the person on the line
gets a handover and is responsible only after his „Прието“ (FLOW-011).

``source_key`` (unique) = invoice line + piece number, so a retry, a second approval or the
„Вземи от боновете“ button never makes the same tool twice.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from app.services.assets.custody import now, user_name

SOURCE_RECEIPT = "receipt"
#: more pieces than this on one line is a quantity mistake or a consumable
MAX_PIECES = 50


def _pieces(qty: Any) -> int:
    q = float(qty or 0)
    return int(q) if q >= 1 and q == int(q) else 1


def _eur(amount: Any, currency: Optional[str]) -> Optional[float]:
    if not isinstance(amount, (int, float)) or isinstance(amount, bool):
        return None
    from app.services.ai_proposal import BGN_PER_EUR
    return round(amount / BGN_PER_EUR if currency == "BGN" else amount, 2)


async def drafts_from_invoices(tenant, invoice_ids: Optional[List[str]] = None) -> List[str]:
    """Drafts for the tool / machine lines of officially entered receipts that have none yet.
    ``None`` = every such receipt of the firm (the catch-up for receipts approved earlier)."""
    from app.services.invoice_number_uniqueness import is_duplicate_key_error
    from app.services.official_invoice import official_invoice_ids
    from app.services.receipts import ASSET_LINE_KINDS, FLOW
    flt: Dict[str, Any] = {"line_kind": {"$in": list(ASSET_LINE_KINDS)}, "source_intake_id": {"$type": "string"}}
    if invoice_ids is not None:
        flt["invoice_id"] = {"$in": list(invoice_ids)}
    lines = await tenant.invoice_lines.find(flt, {"_id": 0}).to_list(5000)
    if not lines:
        return []
    official = await official_invoice_ids(tenant, tenant.org_id, sorted({l["invoice_id"] for l in lines}))
    invoices = await tenant.invoices.get_many(official, {"_id": 0})
    lines = [l for l in lines if (invoices.get(l["invoice_id"]) or {}).get("rc90_flow") == FLOW]
    have = {r["source_key"] async for r in tenant.asset_intake_pending.find(
        {"source_line_id": {"$in": [l["id"] for l in lines]}}, {"_id": 0, "source_key": 1})}
    receipts = await tenant.ocr_invoice_intake.get_many([l["source_intake_id"] for l in lines],
                                                        {"_id": 0, "media_id": 1, "receipt_date": 1,
                                                         "supplier_name": 1, "buyer_user_id": 1})
    people = await tenant.users.get_many(
        [l.get("holder_user_id") for l in lines] + [r.get("buyer_user_id") for r in receipts.values()],
        {"_id": 0, "id": 1, "name": 1, "first_name": 1, "last_name": 1, "email": 1})
    made = []
    for ln in lines:
        inv, rcp = invoices[ln["invoice_id"]], receipts.get(ln["source_intake_id"]) or {}
        pieces = _pieces(ln.get("qty"))
        whole = pieces == float(ln.get("qty") or 0) and pieces <= MAX_PIECES
        pieces = pieces if whole else 1
        price = float(ln.get("unit_price") or 0) * (1 if whole else float(ln.get("qty") or 1))
        holder, buyer = ln.get("holder_user_id"), rcp.get("buyer_user_id") or inv.get("buyer_user_id")
        for n in range(1, pieces + 1):
            key = "invoice_line:%s:%d" % (ln["id"], n)
            if key in have:
                continue
            draft = {
                "id": str(uuid.uuid4()), "org_id": tenant.org_id, "status": "pending",
                "source": SOURCE_RECEIPT, "source_key": key, "source_line_id": ln["id"],
                "source_invoice_id": inv["id"], "source_receipt_id": ln["source_intake_id"],
                "holder_user_id": holder, "supplier_name": inv.get("counterparty_name"),
                "document_no": inv.get("invoice_no"), "media_id": rcp.get("media_id"),
                "location_type": "employee" if holder else None, "location_id": holder,
                "location_name": user_name(people.get(holder)) or None,
                "suggestion": {"name": ln.get("description"), "type_key": ln["line_kind"],
                               "estimated_price_eur": _eur(price, inv.get("currency")),
                               "purchase_date": rcp.get("receipt_date") or inv.get("issue_date"),
                               "line_qty": ln.get("qty"), "line_unit": ln.get("unit")},
                "matched_item_id": None, "photo_b64": None,
                "submitted_by": buyer, "submitted_by_name": user_name(people.get(buyer)) or buyer,
                "submitted_at": now(), "reviewed_by": None, "reviewed_at": None}
            try:
                await tenant.asset_intake_pending.insert_one(dict(draft))
            except Exception as exc:
                if not is_duplicate_key_error(exc):
                    raise
                continue                                  # a parallel approval made it
            made.append(draft["id"])
    return made
