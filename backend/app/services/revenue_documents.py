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
FIX-PNL-02 adds ``received_revenue`` below: the revenue is the money received
(Р86 / Р89 / Р90), from the Payment ledger, in the month of the payment (PARI-08);
a credit note lowers "фактурирано" and its refund lowers the revenue.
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


# ── FIX-PNL-02 (PARI-08; Р86, Р89, Р90) — "приход" = the money received ──────────
# Canon: Р86 „Приход … = само получените плащания (изцяло или на вноски) по издадени
# документи. Издаденото, но неплатено се показва отделно като „фактурирано, чака
# плащане“. Проформа сама по себе си не е приход.“; Р89 „Навсякъде, където пише
# „приход“ …, приходът е само полученото. Отделните колони се казват ясно
# „фактурирано“ и „получено“.“; Р90 „Платеният аванс по проформа е приход. Върнатото
# по кредитно известие намалява прихода.“; FLOW-006 (one Payment ledger); FLOW-008
# („актувано; фактурирано; платено“ are shown apart, never added).
#
# The ONE rule every project P&L reader uses (``received_revenue``):
#   * revenue ("получено") is read from the Payment ledger: an active (not reversed)
#     ``finance_payments`` row, through its active ``payment_allocations`` row, on an
#     issued, officially entered document of the project (not Draft, not Cancelled);
#   * it is recognised ONCE, in the month of the PAYMENT date — never in the month of
#     the act or of the invoice (PARI-08);
#   * Inflow on an invoice / debit note / proforma is revenue (Р90: a paid advance on a
#     proforma too); Outflow on a credit note (money paid back) reduces it (Р90);
#     an allocation whose payment direction does not fit its document is not money
#     received and is reported apart (``ignored_allocations``);
#   * the amount is without VAT: allocated × subtotal / total of the document (as
#     ``received_net`` / PARI-07, Р114);
#   * a payment can be allocated at most once in full (finance.allocate checks the
#     available amount), so money moved from a proforma to its final invoice (the
#     proforma allocation cancelled, the same payment allocated to the invoice) is
#     still counted once, in its own payment month;
#   * "фактурирано" = final documents (invoice, debit note) − credit notes, no
#     proforma, without VAT, by issue month; "фактурирано, чака плащане" = PER final
#     document, what is invoiced and not yet received nor offset by a paid advance
#     (FIX-INV-01: the offset is a recorded action; an advance not offset is
#     "неприхванат аванс" and lowers no invoice), never below 0.
# Read time only: nothing is stored, no document is changed, no migration.
CREDIT_NOTE = "CreditNote"
NOT_OFFICIAL_STATUSES = ("Draft", "Cancelled")
REVENUE_BASIS = "received_payments_net"   # FIX-PNL-02 / Р89
REVENUE_LABEL = "Приход = получено (без ДДС)"
INVOICED_LABEL = "Фактурирано (без ДДС, без проформа)"
RECEIVED_LABEL = "Получено (без ДДС)"
AWAITING_LABEL = "Фактурирано, чака плащане"

_REVENUE_INVOICE_FIELDS = {"_id": 0, "id": 1, "project_id": 1, "kind": 1, "status": 1,
                           "issue_date": 1, "due_date": 1, "subtotal": 1, "total": 1}


def is_credit_note(invoice: Optional[dict]) -> bool:
    return document_kind(invoice) == CREDIT_NOTE


def _ratio(invoice: dict) -> float:
    """net / gross of a document (1 when it has no total)."""
    total = abs(float(invoice.get("total") or 0))
    if not total:
        return 1.0
    return abs(net_of(invoice)) / total


async def received_revenue(tenant: Any, org_id: str, project_ids: Optional[Iterable[str]], *,
                           date_from: Optional[str] = None,
                           date_to: Optional[str] = None,
                           detail: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The revenue of ``project_ids`` by the FIX-PNL-02 rule (see above). ``None`` — the whole
    company: every issued document, also one without a project (RC90 WP-13, Р182).

    ``detail`` (RC90 WP-13) — a dict filled with the records under the figures, by the same
    rule: ``payments`` (one row per counted allocation, signed: a refund is negative) and
    ``documents`` (every issued document with its total / paid / offset / left).

    ``date_from`` ≤ payment date < ``date_to`` limits the received figures; the
    invoiced / awaiting figures are not limited by it.

    Returns (amounts rounded to 0.01):
      received_net (THE revenue), received_gross (the cash, с ДДС),
      received_by_month_net / _gross ({YYYY-MM: amount}, by PAYMENT date),
      advance_net (received on proformas), refunded_net (paid back on credit notes),
      invoiced_net / _gross (finals − credit notes, no proforma),
      invoiced_by_month_net ({YYYY-MM: amount}, by ISSUE date),
      credit_notes_net, awaiting_payment_net / _gross (per final document, see below),
      overdue_gross (past-due final documents, at most the awaiting amount),
      advance_received / _offset / _unoffset _gross / _net (FIX-INV-01, FLOW-008:
      получен / прихванат / неприхванат аванс — money on proformas, с ДДС / без ДДС),
      ignored_allocations, revenue_basis."""
    from datetime import datetime, timezone
    from app.services.payment_state import active_allocations, active_payments

    whole_company = project_ids is None
    project_ids = [p for p in project_ids or [] if p]
    out: Dict[str, Any] = {
        "received_net": 0.0, "received_gross": 0.0, "received_by_month_net": {},
        "received_by_month_gross": {}, "advance_net": 0.0, "refunded_net": 0.0,
        "invoiced_net": 0.0, "invoiced_gross": 0.0, "invoiced_by_month_net": {},
        "credit_notes_net": 0.0, "awaiting_payment_net": 0.0,
        "awaiting_payment_gross": 0.0, "overdue_gross": 0.0,
        "advance_received_gross": 0.0, "advance_received_net": 0.0,
        "advance_offset_gross": 0.0, "advance_offset_net": 0.0,
        "advance_unoffset_gross": 0.0, "advance_unoffset_net": 0.0,
        "ignored_allocations": 0, "revenue_basis": REVENUE_BASIS}
    if not project_ids and not whole_company:
        return out
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    _base = {"org_id": org_id, "direction": "Issued", "status": {"$nin": list(NOT_OFFICIAL_STATUSES)}}
    if whole_company:
        _found = await tenant.invoices.find(_base, _REVENUE_INVOICE_FIELDS).to_list(20000)
    else:
        _found = await org_batch.find_many(
            tenant, "invoices", {"org_id": org_id, "direction": "Issued", "project_id": {"$in": project_ids},
                                 "status": {"$nin": list(NOT_OFFICIAL_STATUSES)}},
            _REVENUE_INVOICE_FIELDS, base=_base, path="project_id", values=project_ids, limit=20000)
    docs = {i["id"]: i for i in _found if i.get("id")}

    def add(bucket: str, month: str, amount: float) -> None:
        if month:
            out[bucket][month] = out[bucket].get(month, 0.0) + amount

    # фактурирано: finals − credit notes, no proforma, by issue month
    for inv in docs.values():
        if is_proforma(inv):
            continue
        sign = -1.0 if is_credit_note(inv) else 1.0
        gross = abs(float(inv.get("total") or 0)) if sign < 0 else float(inv.get("total") or 0)
        net = abs(net_of(inv)) if sign < 0 else net_of(inv)
        out["invoiced_gross"] += sign * gross
        out["invoiced_net"] += sign * net
        if sign < 0:
            out["credit_notes_net"] += net
        add("invoiced_by_month_net", (inv.get("issue_date") or "")[:7], sign * net)

    # получено: the Payment ledger (FLOW-006), by payment month
    settled = {k: 0.0 for k in docs}      # gross received (or refunded) per document, all dates
    if docs:
        allocs = await org_batch.find_many(
            tenant, "payment_allocations", active_allocations({"invoice_id": {"$in": list(docs)}}),
            {"_id": 0, "payment_id": 1, "invoice_id": 1, "amount_allocated": 1},
            base=active_allocations({}), path="invoice_id", values=list(docs), limit=50000)
        pay_ids = sorted({a.get("payment_id") for a in allocs if a.get("payment_id")})
        pays = {}
        if pay_ids:
            pays = {p["id"]: p for p in await org_batch.find_many(
                tenant, "finance_payments", active_payments({"org_id": org_id, "id": {"$in": pay_ids}}),
                {"_id": 0, "id": 1, "date": 1, "direction": 1},
                base=active_payments({"org_id": org_id}), path="id", values=pay_ids, limit=50000)}
        for a in allocs:
            pay, inv = pays.get(a.get("payment_id")), docs.get(a.get("invoice_id"))
            if not pay or not inv:
                continue                       # reversed payment / other tenant: not money
            refund = is_credit_note(inv)
            if pay.get("direction") != ("Outflow" if refund else "Inflow"):
                out["ignored_allocations"] += 1
                continue
            gross = abs(float(a.get("amount_allocated") or 0))
            settled[inv["id"]] += gross
            d = (pay.get("date") or "")[:10]
            if (date_from and d < date_from) or (date_to and d >= date_to):
                continue
            sign = -1.0 if refund else 1.0
            net = gross * _ratio(inv)
            out["received_gross"] += sign * gross
            out["received_net"] += sign * net
            add("received_by_month_net", d[:7], sign * net)
            add("received_by_month_gross", d[:7], sign * gross)
            if detail is not None:
                detail.setdefault("payments", []).append({
                    "payment_id": pay["id"], "invoice_id": inv["id"],
                    "project_id": inv.get("project_id"), "date": d, "gross": sign * gross,
                    "net": sign * net, "advance": is_proforma(inv), "refund": refund})
            if refund:
                out["refunded_net"] += net
            elif is_proforma(inv):
                out["advance_net"] += net

    # FIX-INV-01 (FLOW-008 §Аванси): получен / прихванат / неприхванат аванс. An offset
    # (``advance_offsets``, status active) is not a payment: it adds no revenue (the advance
    # was revenue when it was paid, above) and only lowers what is due on ITS final invoice.
    offset_on = {k: 0.0 for k in docs}     # gross offset per final invoice
    offset_of = {k: 0.0 for k in docs}     # gross offset per proforma
    if docs:
        from app.services.advance_offset import active as _active_offset
        for o in await org_batch.find_many(
                tenant, "advance_offsets", _active_offset({"org_id": org_id, "final_invoice_id": {"$in": list(docs)}}),
                {"_id": 0, "final_invoice_id": 1, "proforma_id": 1, "amount": 1},
                base=_active_offset({"org_id": org_id}), path="final_invoice_id", values=list(docs),
                limit=20000):
            fin, pf = docs.get(o.get("final_invoice_id")), docs.get(o.get("proforma_id"))
            if not fin or not pf or not is_proforma(pf) or is_proforma(fin) or is_credit_note(fin):
                continue
            amt = abs(float(o.get("amount") or 0))
            offset_on[fin["id"]] += amt
            offset_of[pf["id"]] += amt
    for inv in docs.values():
        if not is_proforma(inv):
            continue
        got, used = settled[inv["id"]], offset_of[inv["id"]]
        r = _ratio(inv)
        out["advance_received_gross"] += got
        out["advance_received_net"] += got * r
        out["advance_offset_gross"] += used
        out["advance_offset_net"] += used * r
        out["advance_unoffset_gross"] += max(0.0, got - used)
        out["advance_unoffset_net"] += max(0.0, got - used) * r

    # фактурирано, чака плащане — PER final document, all payment dates: total − its own
    # payments − the advance offset against it (FIX-INV-01), never below 0 per document; a
    # credit note lowers it (paid back on it adds back); an advance that is NOT offset is
    # shown as "неприхванат аванс", it does not lower another invoice; never below 0.
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    await_g = await_n = overdue = 0.0
    for inv in docs.values():
        paid_g = settled[inv["id"]]
        total = abs(float(inv.get("total") or 0))
        if is_proforma(inv):
            continue
        elif is_credit_note(inv):
            await_g += paid_g - total
            await_n += (paid_g - total) * _ratio(inv)
        else:
            left = max(0.0, total - paid_g - offset_on[inv["id"]])
            await_g += left
            await_n += left * _ratio(inv)
            if left > 0 and (inv.get("due_date") or "9999") < today:
                overdue += left
    if detail is not None:
        for inv in docs.values():
            total = abs(float(inv.get("total") or 0))
            paid_g, off = settled[inv["id"]], offset_on[inv["id"]]
            left = (paid_g - total) if is_credit_note(inv) else max(0.0, total - paid_g - off)
            detail.setdefault("documents", []).append({
                "invoice_id": inv["id"], "project_id": inv.get("project_id"),
                "kind": document_kind(inv), "issue_date": inv.get("issue_date"),
                "due_date": inv.get("due_date"), "total": total, "paid": paid_g,
                "offset": off, "offset_used": offset_of[inv["id"]], "left": left})
    out["awaiting_payment_gross"] = max(0.0, await_g)
    out["awaiting_payment_net"] = max(0.0, await_n)
    out["overdue_gross"] = min(overdue, out["awaiting_payment_gross"])

    for k, v in list(out.items()):
        if isinstance(v, float):
            out[k] = round(v, 2)
        elif isinstance(v, dict):
            out[k] = {m: round(x, 2) for m, x in sorted(v.items())}
    return out
