"""
Р168 (Р167(2)) — discounts on an invoice, both directions.

Canon (docs/ops/DECISIONS.md Р167 / Р168, Крум 06.12.2026):
  * Line: an optional discount, % OR amount (never both): net = qty × unit_price − discount.
  * Invoice: an optional discount, % OR amount (never both), on the subtotal AFTER the line
    discounts.
  * VAT and total are computed after both discounts.
  * The invoice discount is spread over the lines in proportion to their net value; the
    last line takes the rounding, so the lines add up to the subtotal exactly.
  * A document without any discount computes EXACTLY as before (the old formula, the
    stored ``line_total`` values untouched) — ``has_discount`` decides the path.
  * Credit notes keep their own rules: no discount on a CreditNote (422).

Stored shape (only on a document that has a discount):
  line:    line_gross_amount (qty × unit_price), discount_percent | discount_amount (the input),
           line_discount (applied), line_net_amount (gross − line_discount), invoice_discount_share,
           line_total = line_net_amount − invoice_discount_share — the ex-VAT value every reader
           already uses (``invoice_allocation.embedded_line_doc``, the P&L views), so the
           project cost of a line is its value after both discounts.
  invoice: discount_percent | discount_amount (the input), subtotal_before_discount,
           lines_discount_total, subtotal_after_line_discounts, invoice_discount,
           subtotal (after both), vat_amount, total.

Pure functions; the routes in ``routes/finance.py`` call them.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

LINE_INPUT_FIELDS = ("discount_percent", "discount_amount")
INVOICE_INPUT_FIELDS = ("discount_percent", "discount_amount")
LINE_DERIVED_FIELDS = ("line_gross_amount", "line_discount", "line_net_amount", "invoice_discount_share")
INVOICE_DERIVED_FIELDS = ("subtotal_before_discount", "lines_discount_total",
                          "subtotal_after_line_discounts", "invoice_discount")

DISCOUNT_INVALID = "INVOICE_DISCOUNT_INVALID"
DISCOUNT_BOTH = "INVOICE_DISCOUNT_PERCENT_AND_AMOUNT"
DISCOUNT_TOO_BIG = "INVOICE_DISCOUNT_EXCEEDS_BASE"
DISCOUNT_ON_CREDIT_NOTE = "INVOICE_DISCOUNT_ON_CREDIT_NOTE"

_EPS = 0.005


def _r2(x: float) -> float:
    return round(float(x) + 0.0, 2)


def _given(v: Any) -> bool:
    """A discount input is 'given' when it is a number other than 0 (0 / None = none)."""
    return v is not None and not (isinstance(v, (int, float)) and float(v) == 0)


def _err(code: str, message: str, status: int = 422, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message, **extra})


def _number(v: Any, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise _err(DISCOUNT_INVALID, "Отстъпката трябва да е число (%s)" % where)
    if float(v) < 0:
        raise _err(DISCOUNT_INVALID, "Отстъпката не може да е отрицателна (%s)" % where)
    return float(v)


def has_discount(invoice: Dict[str, Any]) -> bool:
    """True when the document or any of its lines carries a discount input."""
    if any(_given(invoice.get(f)) for f in INVOICE_INPUT_FIELDS):
        return True
    return any(_given((l or {}).get(f)) for l in invoice.get("lines") or [] for f in LINE_INPUT_FIELDS)


def _line_gross_amount(line: Dict[str, Any]) -> float:
    # the rule of finance.compute_invoice_line (qty 0 / missing reads as 1 there — kept)
    qty = line.get("qty", 1) or 1
    unit_price = line.get("unit_price", 0) or 0
    return _r2(float(qty) * float(unit_price))


def _discount_of(base: float, pct: Any, amt: Any, where: str) -> float:
    if _given(pct) and _given(amt):
        raise _err(DISCOUNT_BOTH, "Отстъпка или в %%, или като сума — не и двете (%s)" % where)
    if _given(pct):
        p = _number(pct, where)
        if p > 100:
            raise _err(DISCOUNT_TOO_BIG, "Отстъпката е над 100%% (%s)" % where)
        d = _r2(base * p / 100.0)
    elif _given(amt):
        d = _r2(_number(amt, where))
    else:
        return 0.0
    if d > max(0.0, base) + _EPS:
        raise _err(DISCOUNT_TOO_BIG, "Отстъпката (%.2f) е по-голяма от сумата (%.2f) (%s)"
                   % (d, base, where), base=_r2(base), discount=d)
    return d


def _clear(doc: Dict[str, Any], fields) -> None:
    for f in fields:
        doc.pop(f, None)


def validate_kind(invoice: Dict[str, Any]) -> None:
    if (invoice.get("kind") or "Invoice") == "CreditNote" and has_discount(invoice):
        raise _err(DISCOUNT_ON_CREDIT_NOTE, "Кредитното известие няма отстъпка — правилата му са отделни")


def compute_discounted(invoice: Dict[str, Any]) -> Dict[str, Any]:
    """Line discounts, the invoice discount spread over the lines, then subtotal / VAT /
    total. Raises 422 on an invalid discount. The caller decides (``has_discount``) whether
    a document takes this path; a document without a discount never does."""
    validate_kind(invoice)
    lines: List[Dict[str, Any]] = invoice.get("lines") or []
    gross_sum = 0.0
    line_disc_sum = 0.0
    for i, line in enumerate(lines):
        gross = _line_gross_amount(line)
        d = _discount_of(gross, line.get("discount_percent"), line.get("discount_amount"),
                         "ред %d" % (i + 1))
        line["line_gross_amount"] = gross
        line["line_discount"] = d
        line["line_net_amount"] = _r2(gross - d)
        gross_sum += gross
        line_disc_sum += d
    after_lines = _r2(sum(l["line_net_amount"] for l in lines))
    inv_disc = _discount_of(after_lines, invoice.get("discount_percent"),
                            invoice.get("discount_amount"), "фактура")
    shares = allocate(inv_disc, [l["line_net_amount"] for l in lines])
    for line, share in zip(lines, shares):
        line["invoice_discount_share"] = share
        line["line_total"] = _r2(line["line_net_amount"] - share)
    subtotal = _r2(after_lines - inv_disc)
    vat_percent = invoice.get("vat_percent", 0) or 0
    vat_amount = round(subtotal * vat_percent / 100, 2)
    invoice["subtotal_before_discount"] = _r2(gross_sum)
    invoice["lines_discount_total"] = _r2(line_disc_sum)
    invoice["subtotal_after_line_discounts"] = after_lines
    invoice["invoice_discount"] = inv_disc
    invoice["subtotal"] = subtotal
    invoice["vat_amount"] = vat_amount
    invoice["total"] = round(subtotal + vat_amount, 2)
    return invoice


def allocate(amount: float, weights: List[float]) -> List[float]:
    """Spread ``amount`` over ``weights`` in proportion; the LAST line with a positive
    weight takes the rounding, so the parts add up to ``amount`` exactly (cents)."""
    n = len(weights)
    out = [0.0] * n
    if amount == 0 or n == 0:
        return out
    pos = [i for i, w in enumerate(weights) if w > 0]
    total = sum(weights[i] for i in pos)
    if not pos or total <= 0:
        return out
    cents = int(round(amount * 100))
    given = 0
    for i in pos[:-1]:
        c = int(round(cents * weights[i] / total))
        out[i] = c / 100.0
        given += c
    out[pos[-1]] = (cents - given) / 100.0
    return out


def strip_discount(invoice: Dict[str, Any]) -> Dict[str, Any]:
    """Remove the derived discount fields (a document whose discount was taken away goes
    back to the old shape)."""
    _clear(invoice, INVOICE_DERIVED_FIELDS)
    for line in invoice.get("lines") or []:
        _clear(line, LINE_DERIVED_FIELDS)
    return invoice
