"""
FIX-PNL-01 — which issued documents are revenue, and revenue without VAT.

PARI-05 — a proforma is not revenue.
    Canon: FLOW-008 „Авансът не е печалба. Той е получени пари, които се
    прихващат към бъдещи актове/фактури.“; Р86 „Проформа сама по себе си не е
    приход.“ The project card (``routes/projects.py`` dashboard / aggregate)
    already kept proformas out of the invoiced figure; the P&L readers did
    not, so a proforma 10 000 € + its final invoice 10 000 € showed 20 000 €
    invoiced revenue. Every P&L reader that sums ISSUED documents as
    „фактурирано“ (invoiced revenue, output VAT) now skips ``kind == Proforma``
    through this module. What was RECEIVED on a proforma (``paid_amount``) is
    money and is read as before (cash; Р90 — not changed here).

PARI-07 — revenue and cost on the same basis (без ДДС).
    Canon: FLOW-006 „Net, VAT и Gross се пазят отделно. Системата не смесва
    нетна стойност, ДДС и брутна сума.“ The money received on an invoice is
    with VAT; its part without VAT is ``paid × subtotal / total`` of that
    invoice — the same reading as Р114 („получени 15 000 € с ДДС → … без
    ДДС“ = 15 000 / 1,2 = 12 500 €).

Read time only: nothing is stored, no document is changed, no migration.
Credit notes are not handled here (INV-CN-01, #84).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

PROFORMA = "Proforma"
REVENUE_DOCUMENT_RULE = "FIX_PNL_01_proforma_not_revenue"


def document_kind(invoice: Optional[dict]) -> str:
    return (invoice or {}).get("kind") or "Invoice"


def is_proforma(invoice: Optional[dict]) -> bool:
    return document_kind(invoice) == PROFORMA


def invoiced_documents(invoices: Iterable[dict]) -> List[dict]:
    """The issued documents that may be invoiced revenue (no proforma)."""
    return [i for i in invoices if not is_proforma(i)]


def not_proforma_query() -> Dict[str, Any]:
    """The Mongo condition of the same rule (a missing ``kind`` is an Invoice)."""
    return {"kind": {"$ne": PROFORMA}}


def net_of(invoice: dict) -> float:
    """The invoice amount without VAT (``subtotal``; ``total`` when no subtotal)."""
    sub = invoice.get("subtotal")
    return float((sub if sub is not None else invoice.get("total", 0)) or 0)


def received_net(invoice: dict) -> float:
    """The money received on ``invoice`` (``paid_amount``, with VAT) without VAT:
    paid × subtotal / total. An invoice without a total gives its paid amount."""
    paid = float(invoice.get("paid_amount") or 0)
    total = float(invoice.get("total") or 0)
    if not paid or not total:
        return paid
    return paid * net_of(invoice) / total
