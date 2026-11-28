"""
BOARD-01 — the object (project) cash board and the all-projects reconciliation with the
cash register. READ-ONLY projection (CLAUDE.md §2.12): nothing is stored, nothing is
written, every number carries the ids of the official records it is summed from
(FLOW-008 "drill-down до официалния source record").

Decisions: Р102 (labor states: платено = графит, одобрено неплатено = синьо, отчетено
неодобрено = зелено/прогноза), Р103 (every flow by state, not one mixed number), Р105 (the
result is three numbers: налични / предстои да се плати / остава след всичко; the sum over
all projects is compared with Каса + Банка), Р106 (approved mockup v3: „Парични потоци"
on top, then client invoices, labor by SMR, materials, all projects vs the register).

No new calculation of a cost or of money — every figure comes from the ONE existing reader:

  * contract       — accepted offers of the project (``status == "Accepted"``,
                     ``subtotal`` else ``total``) — the R1 "contracted" rule of
                     ``routes/revenue_expense.get_project_profit_summary``.
  * received       — the Payment ledger (FLOW-006): active ``payment_allocations`` (PAY-01:
                     not cancelled) of active ``finance_payments`` (not a reversed pair) on the
                     project's Issued invoices, signed by the payment direction (Р86/Р89:
                     „приход = получените пари"); a paid proforma is the advance (Р90);
                     an active project-tagged Inflow without an allocation is shown as
                     "постъпление без документ".
  * client invoices— Issued, officially entered (not Draft / Cancelled — the Р99 status set,
                     same as every other reader), split by status Paid / PartiallyPaid /
                     Sent+Overdue, the paid part from the ledger allocations above.
  * labor          — ``labor_cost_reader.project_labor`` (Р100): ``paid`` = state paid,
                     approved-unpaid = ``approved_unpaid`` + ``batched``, forecast =
                     ``reported``; the old clock component (Р101) is shown apart, not counted.
                     Per SMR: the lines' ``activity_key`` against ``activity_budgets``
                     (``norm_activity(subtype or type)`` — the rule of
                     ``routes/activity_budgets.get_budget_summary``).
  * materials      — ``canonical_material_cost.project_material_cost`` (Р17, Р13, FG-17,
                     FIX-MAT-01/02/03, Р99): the delivered (= cost) lines, each lot once
                     (CLAUDE.md §7). Paid / unpaid = the line value × the paid share of its
                     supplier invoice in the ledger (active allocations ÷ invoice total).
                     BOARD-01b (Р105, FIXES 16.11 „Въпросите на BOARD-01" т.1): „Налични"
                     is the reconciliation with Каса + Банка, so it is in MONEY — the paid /
                     unpaid part of a line that enters the flows is WITH VAT (the line's own
                     VAT rate; the ledger allocations are real money). The materials cost
                     view (delivered, budget, remaining, and the materials breakdown's
                     paid / unpaid split) stays WITHOUT VAT.
                     A line that the data does not link to a supplier invoice (a lot moved
                     from the company warehouse, a pre-cutover legacy issue, the „фира"
                     reclassification pair) is "без връзка с фактура" — never paid, never
                     unpaid, shown apart.
  * other paid     — active project-tagged Outflow rows of the ledger without an allocation
                     (``Други`` expense, contract tranche FIX-PAY-01, subcontractor payment).
  * other due      — unpaid tranches of the project's contract payments (FLOW-028: an
                     obligation, not a payment).
  * contract VAT   — BOARD-01c (Р114): „Остава по договор" and „фактури за издаване" are TWO
                     numbers, с ДДС and без ДДС. The VAT rate of an offer / a client invoice
                     is read the BOARD-01b way (``_doc_vat_rate``): ``vat_amount`` ÷
                     ``subtotal``, else ``vat_percent``, else ``total`` ÷ ``subtotal`` − 1.
                     с ДДС  = contract × (1 + its rate) − received (ledger money) /
                              − issued invoices' ``total``;
                     без ДДС = contract − received ÷ (1 + the rate of the invoice the money
                              was allocated to; a documentless receipt: the contract's rate) /
                              − issued invoices' ``subtotal``.
                     An offer with NO VAT information gives ``None`` („няма данни за ДДС")
                     for the с ДДС side — the rate is never guessed.
  * ordered, not delivered — NO SOURCE in the data (material requests carry no order /
                     price / supplier state): returned as ``None`` = "няма данни".

Tenant: every read goes through ``TenantData.for_resolved_org`` with the session user's org.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional

import app.db as _appdb   # read at call time (tests point app.db.db at a scratch database)
from app.services.labor_report_service import norm_activity
from app.services.official_invoice import OFFICIAL_INVOICE_STATUSES
from app.services.payment_state import active_allocations, active_payments
from app.tenancy.data_access import TenantData

SALARY_CATEGORY = "Заплата"
NO_DATA = None          # "няма данни" — no source record exists for the figure


def _r(v: float) -> float:
    return round(float(v or 0) + 0.0, 2)


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _fig(amount: Optional[float], sources: Optional[List[dict]] = None, **extra) -> dict:
    """One board number: the amount and the official records it is summed from."""
    out = {"amount": None if amount is None else _r(amount), "sources": sources or []}
    out.update(extra)
    return out


# ═══════════════════════════════════════════════════════════════════ the ledger
class Ledger:
    """The active rows of the Payment ledger (FLOW-006) and their active allocations,
    read once per request."""

    def __init__(self, payments: List[dict], allocations: List[dict], accounts: List[dict]):
        self.payments = {p["id"]: p for p in payments if p.get("id")}
        self.allocations = [a for a in allocations if a.get("payment_id") in self.payments]
        self.by_invoice: Dict[str, List[dict]] = defaultdict(list)
        self.by_payment: Dict[str, List[dict]] = defaultdict(list)
        for a in self.allocations:
            self.by_invoice[a.get("invoice_id")].append(a)
            self.by_payment[a.get("payment_id")].append(a)
        self.accounts = accounts

    def sign(self, payment: dict) -> float:
        return 1.0 if payment.get("direction") == "Inflow" else -1.0

    def invoice_paid(self, invoice_id: str) -> float:
        """Signed money the ledger put on an invoice, from the invoice's point of view:
        Inflow on an Issued / Outflow on a Received invoice is positive."""
        return sum(_num(a.get("amount_allocated")) for a in self.by_invoice.get(invoice_id, []))

    def unallocated(self, payment_id: str) -> float:
        p = self.payments[payment_id]
        return _num(p.get("amount")) - sum(_num(a.get("amount_allocated"))
                                           for a in self.by_payment.get(payment_id, []))


async def load_ledger(tenant: TenantData, org_id: str) -> Ledger:
    payments = await tenant.finance_payments.find(
        active_payments({"org_id": org_id}), {"_id": 0}).to_list(100000)
    ids = [p["id"] for p in payments if p.get("id")]
    allocations = await tenant.payment_allocations.find(
        active_allocations({"org_id": org_id, "payment_id": {"$in": ids}}),
        {"_id": 0}).to_list(100000) if ids else []
    accounts = await tenant.financial_accounts.find({"org_id": org_id}, {"_id": 0}).to_list(1000)
    return Ledger(payments, allocations, accounts)


def _pay_src(p: dict, amount: float, **extra) -> dict:
    d = {"type": "finance_payment", "id": p.get("id"), "amount": _r(amount),
         "date": p.get("date"), "direction": p.get("direction"),
         "category": p.get("category"), "counterparty": p.get("counterparty_name") or "",
         "note": p.get("note") or "", "account_id": p.get("account_id")}
    d.update(extra)
    return d


# ═══════════════════════════════════════════════════════════════════ client money
def _doc_vat_rate(d: dict) -> Optional[float]:
    """BOARD-01c — the VAT rate of an offer / an invoice, the BOARD-01b order:
    ``vat_amount`` ÷ ``subtotal``, else ``vat_percent``, else ``total`` ÷ ``subtotal`` − 1;
    ``None`` when the document carries no VAT information (never guessed)."""
    sub = _num(d.get("subtotal"))
    if d.get("vat_amount") is not None and sub > 0:
        return max(_num(d.get("vat_amount")) / sub, 0.0)
    if d.get("vat_percent") is not None:
        return max(_num(d.get("vat_percent")) / 100, 0.0)
    if sub > 0 and _num(d.get("total")) > 0:
        return max(_num(d.get("total")) / sub - 1.0, 0.0)
    return None


def _minus(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None else a - b


async def _contract(tenant, org_id, project_id) -> dict:
    offers = await tenant.offers.find(
        {"org_id": org_id, "project_id": project_id, "status": "Accepted"},
        {"_id": 0, "id": 1, "offer_no": 1, "subtotal": 1, "total": 1, "vat_percent": 1,
         "vat_amount": 1}).to_list(500)
    if not offers:
        return _fig(NO_DATA, [], rule="R1_accepted_offers", amount_with_vat=None,
                    vat_rate=None, vat_unknown=[])
    src = []
    for o in offers:
        ex = _r(o.get("subtotal") or o.get("total") or 0)
        rate = _doc_vat_rate(o)
        src.append({"type": "offer", "id": o.get("id"), "number": o.get("offer_no"),
                    "amount": ex, "vat_rate": None if rate is None else round(rate, 4),
                    "amount_with_vat": None if rate is None else _r(ex * (1.0 + rate))})
    ex_total = sum(x["amount"] for x in src)
    unknown = [x["id"] for x in src if x["vat_rate"] is None]
    gross = None if unknown else sum(x["amount_with_vat"] for x in src)
    eff = None if gross is None else (gross / ex_total - 1.0 if ex_total > 0 else
                                      src[0]["vat_rate"])
    return _fig(ex_total, src, rule="R1_accepted_offers",
                amount_with_vat=None if gross is None else _r(gross),
                vat_rate=None if eff is None else round(eff, 6), vat_unknown=unknown)


def _ex_vat(amount: float, rate: Optional[float]) -> Optional[float]:
    return None if rate is None else _r(amount / (1.0 + rate))


async def _client(tenant, org_id, project_id, ledger: Ledger, contract: dict) -> dict:
    contract_amount = contract["amount"]
    contract_gross = contract.get("amount_with_vat")
    contract_rate = contract.get("vat_rate")          # None: no contract / no VAT info
    invoices = await tenant.invoices.find(
        {"org_id": org_id, "project_id": project_id, "direction": "Issued"},
        {"_id": 0, "id": 1, "invoice_no": 1, "kind": 1, "status": 1, "total": 1,
         "subtotal": 1, "vat_percent": 1, "vat_amount": 1,
         "issue_date": 1, "due_date": 1, "counterparty_name": 1}).to_list(5000)
    by_invoice, by_proforma = [], []
    paid_full, partial, waiting, credit = [], [], [], []
    not_counted = []
    for inv in invoices:
        kind = inv.get("kind") or "Invoice"
        paid = ledger.invoice_paid(inv.get("id"))
        # BOARD-01c: the invoice's own VAT rate, else the contract's
        own_rate = _doc_vat_rate(inv)
        rate = own_rate if own_rate is not None else contract_rate
        total = _r(inv.get("total"))
        sub = (_r(inv.get("subtotal")) if inv.get("subtotal") is not None
               else _ex_vat(total, rate))
        row = {"type": "invoice", "id": inv.get("id"), "number": inv.get("invoice_no"),
               "kind": kind, "status": inv.get("status"), "total": total,
               "subtotal": sub, "paid": _r(paid), "issue_date": inv.get("issue_date"),
               "due_date": inv.get("due_date")}
        if paid:
            for a in ledger.by_invoice.get(inv.get("id"), []):
                p = ledger.payments[a["payment_id"]]
                money = ledger.sign(p) * _num(a.get("amount_allocated"))
                src = _pay_src(p, money,
                               allocation_id=a.get("id"), invoice_id=inv.get("id"),
                               invoice_no=inv.get("invoice_no"),
                               vat_rate=None if rate is None else round(rate, 6),
                               amount_without_vat=_ex_vat(money, rate))
                (by_proforma if kind == "Proforma" else by_invoice).append(src)
        if inv.get("status") not in OFFICIAL_INVOICE_STATUSES:
            not_counted.append(row)                   # Draft / Cancelled: no document yet / void
            continue
        if kind == "Proforma":
            continue                                  # Р86: a proforma is not an issued invoice
        if kind == "CreditNote":
            credit.append(row)
            continue
        st = inv.get("status")
        if st == "Paid":
            paid_full.append(row)
        elif st == "PartiallyPaid":
            partial.append(row)
        else:                                          # Sent / Overdue
            waiting.append(row)

    other_in = []
    for pid, p in ledger.payments.items():
        if p.get("project_id") == project_id and p.get("direction") == "Inflow" \
                and not ledger.by_payment.get(pid) and p.get("category") != SALARY_CATEGORY:
            amt = _num(p.get("amount"))
            other_in.append(_pay_src(p, amt, vat_rate=contract_rate,
                                     amount_without_vat=_ex_vat(amt, contract_rate)))

    s = lambda rows, k="amount": sum(r[k] for r in rows)

    def s_opt(rows, k):           # None when any row's без ДДС value is unknown
        vals = [r[k] for r in rows]
        return None if any(v is None for v in vals) else sum(vals)

    received_total = s(by_invoice) + s(by_proforma) + s(other_in)
    issued = s(paid_full, "total") + s(partial, "total") + s(waiting, "total") - s(credit, "total")
    received_ex = s_opt(by_invoice + by_proforma + other_in, "amount_without_vat")
    issued_ex = _minus(s_opt(paid_full + partial + waiting, "subtotal"), s_opt(credit, "subtotal"))
    # BOARD-01c (Р114): прогнозни приходи in two numbers; the headline amount is с ДДС
    to_issue_with = None if contract_gross is None else max(contract_gross - issued, 0.0)
    to_issue_ex = (None if contract_amount is None or issued_ex is None
                   else max(contract_amount - issued_ex, 0.0))
    return {
        "received": _fig(received_total, by_invoice + by_proforma + other_in,
                         amount_without_vat=None if received_ex is None else _r(received_ex),
                         by_invoice=_fig(s(by_invoice), by_invoice),
                         advance=_fig(s(by_proforma), by_proforma),
                         without_document=_fig(s(other_in), other_in),
                         rule="ledger_allocations_on_issued_invoices (Р86/Р89/Р90)"),
        "invoices": {
            "issued_total": _r(issued),
            "issued_total_without_vat": None if issued_ex is None else _r(issued_ex),
            "paid_full": _fig(s(paid_full, "total"), paid_full),
            "partially_paid": _fig(s(partial, "paid"), partial, invoiced=_r(s(partial, "total"))),
            "waiting": _fig(s(waiting, "total") - s(waiting, "paid"), waiting,
                            invoiced=_r(s(waiting, "total"))),
            "credit_notes": _fig(s(credit, "total"), credit),
            "to_issue": _fig(to_issue_with, [],
                             rule="contract − issued (прогнозни приходи), с ДДС / без ДДС",
                             with_vat=None if to_issue_with is None else _r(to_issue_with),
                             without_vat=None if to_issue_ex is None else _r(to_issue_ex),
                             vat_unknown=contract.get("vat_unknown") or []),
            "not_counted": not_counted,              # Draft / Cancelled — listed, never summed
        },
    }


# ═══════════════════════════════════════════════════════════════════ labor
async def _labor(tenant, org_id, project_id) -> dict:
    from app.services.labor_cost_reader import (STATE_APPROVED, STATE_BATCHED, STATE_PAID,
                                                STATE_REPORTED, project_labor)
    lab = await project_labor(org_id, project_id)
    t = lab["totals"]
    budgets = await tenant.activity_budgets.find(
        {"org_id": org_id, "project_id": project_id}, {"_id": 0}).to_list(1000)

    rows: Dict[str, dict] = {}
    order: List[str] = []

    def row(key, name):
        if key not in rows:
            rows[key] = {"activity": name, "activity_key": key, "budget": None,
                         "budget_ids": [], "paid": 0.0, "approved_unpaid": 0.0,
                         "reported": 0.0, "lines": {"paid": [], "approved_unpaid": [],
                                                    "reported": []}}
            order.append(key)
        return rows[key]

    for b in budgets:
        name = b.get("subtype") or b.get("type") or ""
        r = row(norm_activity(name), name)
        r["budget"] = (r["budget"] or 0.0) + _num(b.get("labor_budget"))
        r["budget_ids"].append(b.get("id"))

    def bucket(state):
        return ("paid" if state == STATE_PAID else
                "approved_unpaid" if state in (STATE_APPROVED, STATE_BATCHED) else
                "reported" if state == STATE_REPORTED else None)

    src = {"paid": [], "approved_unpaid": [], "reported": []}
    for ln in lab["lines"]:
        b = bucket(ln["state"])
        if b is None:
            continue
        key = ln["activity_key"]
        if key not in rows and key.split(" / ")[0] in rows:
            key = key.split(" / ")[0]
        r = row(key, ln["activity"] or "Общо")
        r[b] += ln["cost"]
        s = {"type": "labor_line", "id": ln["line_id"], "amount": _r(ln["cost"]),
             "state": ln["state"], "worker_id": ln["worker_id"],
             "worker_name": ln["worker_name"], "date": ln["date"], "hours": ln["hours"],
             "activity": ln["activity"], "pay_run_id": ln.get("pay_run_id")}
        r["lines"][b].append(s)
        src[b].append(s)

    out_rows = []
    for key in order:
        r = rows[key]
        for k in ("paid", "approved_unpaid", "reported"):
            r[k] = _r(r[k])
        r["remaining"] = (None if r["budget"] is None else
                          _r(r["budget"] - r["paid"] - r["approved_unpaid"] - r["reported"]))
        out_rows.append(r)

    budget = sum(_num(b.get("labor_budget")) for b in budgets) if budgets else None
    by_state = t["by_state"]
    paid = by_state[STATE_PAID]["cost"]
    unpaid = t["unpaid_cost"]
    reported = t["forecast_cost"]
    return {
        "budget": _fig(budget, [{"type": "activity_budget", "id": b.get("id"),
                                 "amount": _r(b.get("labor_budget"))} for b in budgets]),
        "paid": _fig(paid, src["paid"]),
        "approved_unpaid": _fig(unpaid, src["approved_unpaid"],
                                in_pay_run=_r(by_state[STATE_BATCHED]["cost"])),
        "reported": _fig(reported, src["reported"]),
        "remaining": _fig(None if budget is None else budget - paid - unpaid - reported),
        "clock_legacy": dict(t["clock"], counted=False,
                             sources=[{"type": "work_session", "id": c["session_id"],
                                       "amount": _r(c["cost"])} for c in lab["clock"]]),
        "by_smr": out_rows,
        "source": "labor_cost_reader",
    }


# ═══════════════════════════════════════════════════════════════════ materials
async def _invoice_of_lines(tenant, org_id, line_ids: Iterable[str]) -> Dict[str, str]:
    """invoice line id → its supplier invoice id (``invoice_lines`` documents, else the
    embedded lines of ``invoices.lines[]`` — FIX-MAT-03)."""
    ids = sorted({i for i in line_ids if i})
    out: Dict[str, str] = {}
    if not ids:
        return out
    async for d in tenant.invoice_lines.find({"org_id": org_id, "id": {"$in": ids}},
                                             {"_id": 0, "id": 1, "invoice_id": 1}):
        out[d["id"]] = d.get("invoice_id")
    rest = [i for i in ids if i not in out]
    if rest:
        async for inv in tenant.invoices.find({"org_id": org_id, "lines.id": {"$in": rest}},
                                              {"_id": 0, "id": 1, "lines.id": 1}):
            for el in inv.get("lines") or []:
                if isinstance(el, dict) and el.get("id") in rest:
                    out[el["id"]] = inv.get("id")
    for i in rest:
        if i not in out and ":embedded-" in i:
            out[i] = i.split(":embedded-")[0]
    return out


async def _line_vat_rates(tenant, org_id, line_ids: Iterable[str],
                          invoices: Dict[str, dict], inv_of: Dict[str, str]) -> Dict[str, float]:
    """BOARD-01b — the VAT rate of each supplier invoice line (read only):
    an ``invoice_lines`` document: its ``vat_amount`` ÷ ``line_total_ex_vat``, else its
    ``vat_percent``; an embedded line (FIX-MAT-03, ``embedded_line_doc``): the invoice's
    ``vat_percent``; an invoice with neither: its ``total`` ÷ ``subtotal`` − 1; else 0."""
    ids = sorted({i for i in line_ids if i})
    out: Dict[str, float] = {}
    if ids:
        async for d in tenant.invoice_lines.find(
                {"org_id": org_id, "id": {"$in": ids}},
                {"_id": 0, "id": 1, "line_total_ex_vat": 1, "vat_amount": 1, "vat_percent": 1}):
            ex = _num(d.get("line_total_ex_vat"))
            if d.get("vat_amount") is not None and ex > 0:
                out[d["id"]] = _num(d.get("vat_amount")) / ex
            elif d.get("vat_percent") is not None:
                out[d["id"]] = _num(d.get("vat_percent")) / 100
    for i in ids:
        if i in out:
            continue
        inv = invoices.get(inv_of.get(i)) or {}
        if inv.get("vat_percent") is not None:
            out[i] = _num(inv.get("vat_percent")) / 100
        elif _num(inv.get("subtotal")) > 0 and _num(inv.get("total")) > 0:
            out[i] = max(_num(inv.get("total")) / _num(inv.get("subtotal")) - 1.0, 0.0)
        else:
            out[i] = 0.0
    return out


async def _materials(tenant, org_id, project_id, ledger: Ledger) -> dict:
    from app.services.canonical_material_cost import project_invoice_lines, project_material_cost
    mat = await project_material_cost(tenant, org_id, project_id)
    budgets = await tenant.activity_budgets.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "id": 1, "materials_budget": 1}).to_list(1000)

    # invoice line → invoice: the Path B lines (the reader's own selection) …
    inv_of = {r.get("id"): r.get("invoice_id")
              for r in await project_invoice_lines(tenant, org_id, project_id)}
    # … and a canonical direct delivery's own invoice line (its ledger row, 5C-C26)
    moves = [ln.get("movement_id") for ln in mat["lines"]
             if ln["source"] == "canonical" and ln.get("direct_delivery") and ln.get("movement_id")]
    line_of_move: Dict[str, str] = {}
    if moves:
        async for w in tenant.warehouse_transactions.find(
                {"org_id": org_id, "movement_id": {"$in": moves}, "action": {"$exists": True},
                 "invoice_line_id": {"$nin": [None, ""]}},
                {"_id": 0, "movement_id": 1, "invoice_line_id": 1}):
            line_of_move[w["movement_id"]] = w["invoice_line_id"]
    inv_of.update(await _invoice_of_lines(
        tenant, org_id, [v for v in line_of_move.values() if v not in inv_of]))

    inv_ids = {v for v in inv_of.values() if v}
    invoices = {i["id"]: i for i in await tenant.invoices.find(
        {"org_id": org_id, "id": {"$in": sorted(inv_ids)}},
        {"_id": 0, "id": 1, "invoice_no": 1, "total": 1, "subtotal": 1, "vat_percent": 1,
         "status": 1, "counterparty_name": 1}).to_list(5000)} if inv_ids else {}
    vat_rate = await _line_vat_rates(tenant, org_id, inv_of.keys(), invoices, inv_of)

    def share(invoice_id):
        inv = invoices.get(invoice_id)
        total = _num((inv or {}).get("total"))
        if not inv or total <= 0:
            return 0.0
        return max(0.0, min(ledger.invoice_paid(invoice_id) / total, 1.0))

    paid_src, unpaid_src, untraced_src, lines_out = [], [], [], []
    paid_vat_src, unpaid_vat_src = [], []           # BOARD-01b: the same, in money (с ДДС)
    partial = False
    for ln in mat["lines"]:
        value = ln.get("value")
        if value is None:
            partial = True
            continue
        line_id = None
        if ln["source"] == "invoice":
            line_id = ln.get("ref")
        elif ln["source"] == "canonical" and ln.get("direct_delivery"):
            line_id = line_of_move.get(ln.get("movement_id"))
        invoice_id = inv_of.get(line_id) if line_id else None
        base = {"type": "material_line", "id": ln.get("ref"), "source": ln["source"],
                "kind": ln["kind"], "material_name": ln.get("material_name") or "",
                "movement_id": ln.get("movement_id"), "invoice_line_id": line_id,
                "invoice_id": invoice_id,
                "invoice_no": (invoices.get(invoice_id) or {}).get("invoice_no"),
                "value": _r(value)}
        if invoice_id:
            sh = share(invoice_id)
            p, u = _r(value * sh), _r(value - _r(value * sh))
            rate = vat_rate.get(line_id, 0.0)
            gross = _r(value * (1.0 + rate))
            pg = _r(gross * sh)
            ug = _r(gross - pg)
            base.update(paid=p, unpaid=u, untraced=0.0, paid_share=round(sh, 4),
                        vat_rate=round(rate, 4), value_with_vat=gross,
                        paid_with_vat=pg, unpaid_with_vat=ug)
            if p:
                paid_src.append(dict(base, amount=p))
            if u:
                unpaid_src.append(dict(base, amount=u))
            if pg:
                paid_vat_src.append(dict(base, amount=pg))
            if ug:
                unpaid_vat_src.append(dict(base, amount=ug))
        else:
            base.update(paid=0.0, unpaid=0.0, untraced=_r(value), paid_share=None,
                        vat_rate=None, value_with_vat=None, paid_with_vat=0.0,
                        unpaid_with_vat=0.0)
            if value:
                untraced_src.append(dict(base, amount=_r(value)))
        lines_out.append(base)

    s = lambda rows: sum(r["amount"] for r in rows)
    delivered = mat["total_cost"]
    budget = sum(_num(b.get("materials_budget")) for b in budgets) if budgets else None
    return {
        "budget": _fig(budget, [{"type": "activity_budget", "id": b.get("id"),
                                 "amount": _r(b.get("materials_budget"))} for b in budgets]),
        "ordered_not_delivered": _fig(NO_DATA, [], missing="no order records in the data"),
        "delivered_total": _fig(delivered, [dict(x, amount=x["value"]) for x in lines_out]),
        "delivered_paid": _fig(s(paid_src), paid_src),
        "delivered_unpaid": _fig(s(unpaid_src), unpaid_src),
        "delivered_untraced": _fig(s(untraced_src), untraced_src),
        # BOARD-01b — the money side of the same lines, for „Налични" (с ДДС)
        "paid_with_vat": _fig(s(paid_vat_src), paid_vat_src, basis="with_vat"),
        "unpaid_with_vat": _fig(s(unpaid_vat_src), unpaid_vat_src, basis="with_vat"),
        "cost_basis": "ex_vat",
        "remaining": _fig(None if budget is None else budget - delivered),
        "lines": lines_out,
        "partial_cost_data": partial or bool(mat.get("partial_cost_data")),
        "waste_cost": mat.get("waste_cost", 0.0),
        "path_b_warnings": mat.get("path_b_warnings", []),
        "cost_rule": mat.get("cost_rule"),
        "source": "canonical_material_cost.project_material_cost",
    }


# ═══════════════════════════════════════════════════════════════════ other
async def _other(tenant, org_id, project_id, ledger: Ledger) -> dict:
    paid = [_pay_src(p, _num(p.get("amount")))
            for pid, p in ledger.payments.items()
            if p.get("project_id") == project_id and p.get("direction") == "Outflow"
            and not ledger.by_payment.get(pid) and p.get("category") != SALARY_CATEGORY]
    due = []
    async for doc in tenant.contract_payments.find({"org_id": org_id, "site_id": project_id},
                                                   {"_id": 0, "id": 1, "worker_name": 1,
                                                    "tranches": 1}):
        for i, tr in enumerate(doc.get("tranches") or []):
            if tr.get("status") != "paid" and _num(tr.get("amount")) > 0:
                due.append({"type": "contract_tranche", "id": doc.get("id"), "tranche_index": i,
                            "amount": _r(tr.get("amount")), "worker_name": doc.get("worker_name"),
                            "due_date": tr.get("due_date")})
    return {"paid": _fig(sum(x["amount"] for x in paid), paid),
            "due": _fig(sum(x["amount"] for x in due), due)}


# ═══════════════════════════════════════════════════════════════════ the board
async def project_cash_board(org_id: str, project_id: str, *, ledger: Optional[Ledger] = None,
                             project: Optional[dict] = None) -> Optional[dict]:
    """The object board (Р105 / Р106). ``None`` when the project is not in this tenant."""
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    if project is None:
        project = await tenant.projects.find_one({"org_id": org_id, "id": project_id},
                                                 {"_id": 0, "id": 1, "code": 1, "name": 1,
                                                  "status": 1})
    if not project:
        return None
    ledger = ledger or await load_ledger(tenant, org_id)

    contract = await _contract(tenant, org_id, project_id)
    client = await _client(tenant, org_id, project_id, ledger, contract)
    labor = await _labor(tenant, org_id, project_id)
    materials = await _materials(tenant, org_id, project_id, ledger)
    other = await _other(tenant, org_id, project_id, ledger)

    received = client["received"]["amount"]
    remaining_with = _minus(contract.get("amount_with_vat"), received)
    remaining_ex = _minus(contract["amount"], client["received"].get("amount_without_vat"))
    # BOARD-01b (Р105): (б) and (в) are money — received = ledger money (с ДДС), paid
    # materials = the ledger money on their supplier invoices (с ДДС), unpaid materials = the
    # rest of those invoices (с ДДС); labor and contract tranches carry no VAT.
    available = received - labor["paid"]["amount"] - materials["paid_with_vat"]["amount"] \
        - other["paid"]["amount"]
    due = labor["approved_unpaid"]["amount"] + materials["unpaid_with_vat"]["amount"] \
        + other["due"]["amount"]
    budget_known = labor["budget"]["amount"] is not None or materials["budget"]["amount"] is not None
    forecast = (None if contract["amount"] is None or not budget_known else
                contract["amount"] - (labor["budget"]["amount"] or 0)
                - (materials["budget"]["amount"] or 0))
    return {
        "project": {"id": project.get("id"), "code": project.get("code"),
                    "name": project.get("name"), "status": project.get("status")},
        "flows": {
            # (а) Договор → платено от клиента → остава по договор
            "contract": contract,
            "received": client["received"],
            # BOARD-01c (Р114): two numbers — с ДДС (the headline amount) and без ДДС
            "contract_remaining": _fig(
                remaining_with, [], with_vat=None if remaining_with is None else _r(remaining_with),
                without_vat=None if remaining_ex is None else _r(remaining_ex),
                vat_unknown=contract.get("vat_unknown") or [],
                rule="с ДДС: contract × (1 + VAT) − received; "
                     "без ДДС: contract − received ÷ (1 + VAT)"),
            # (б) получено − платен труд − платени материали (− други платени) = налични
            "paid_labor": labor["paid"],
            "paid_materials": materials["paid_with_vat"],
            "paid_other": other["paid"],
            "available": _fig(available),
            # (в) налични − има да се плаща = остава след плащане на всичко
            "due_labor": labor["approved_unpaid"],
            "due_materials": materials["unpaid_with_vat"],
            "due_other": other["due"],
            "due_total": _fig(due),
            "after_all": _fig(available - due),
            # следват — още не са дължими
            "upcoming_materials_ordered": materials["ordered_not_delivered"],
            "upcoming_labor_reported": labor["reported"],
            "forecast_to_completion": _fig(forecast, [], rule="contract − (labor + materials budget)"),
        },
        # BOARD-01b: (б) налични and (в) има да се плаща / остава are money, с ДДС;
        # the cost views (labor / materials budget, delivered) stay без ДДС
        "money_basis": {"available": "with_vat", "due": "with_vat", "cost_views": "ex_vat"},
        "client_invoices": client["invoices"],
        "labor": labor,
        "materials": materials,
        "read_only": True,
    }


async def all_projects_cash_board(org_id: str) -> dict:
    """Р105: the three numbers per project and in total, against Каса + Банка of the
    Payment ledger; the difference explained by the ledger rows outside the projects."""
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    ledger = await load_ledger(tenant, org_id)
    projects = await tenant.projects.find({"org_id": org_id},
                                          {"_id": 0, "id": 1, "code": 1, "name": 1,
                                           "status": 1}).sort("code", 1).to_list(5000)
    rows = []
    tot = {"available": 0.0, "due": 0.0, "after_all": 0.0, "paid_labor": 0.0,
           "paid_materials": 0.0}
    for pr in projects:
        b = await project_cash_board(org_id, pr["id"], ledger=ledger, project=pr)
        f = b["flows"]
        r = {"project_id": pr["id"], "code": pr.get("code"), "name": pr.get("name"),
             "status": pr.get("status"), "available": f["available"]["amount"],
             "due": f["due_total"]["amount"], "after_all": f["after_all"]["amount"],
             "received": f["received"]["amount"], "paid_labor": f["paid_labor"]["amount"],
             "paid_materials": f["paid_materials"]["amount"],
             "paid_other": f["paid_other"]["amount"]}
        if any(r[k] for k in ("available", "due", "received", "paid_labor", "paid_materials")):
            rows.append(r)
        for k in tot:
            tot[k] += r[k] if k in r else 0.0

    # Каса + Банка — the rule of GET /finance/accounts (opening + active in − active out)
    account_ids = {a.get("id") for a in ledger.accounts}
    opening = sum(_num(a.get("opening_balance", a.get("balance", 0))) for a in ledger.accounts)
    in_cash = {pid: p for pid, p in ledger.payments.items() if p.get("account_id") in account_ids}
    cash = opening + sum(ledger.sign(p) * _num(p.get("amount")) for p in in_cash.values())

    # every active row: whose is it?
    project_ids = {p["id"] for p in projects}
    issued_project, received_inv = {}, set()
    alloc_invoice_ids = sorted({a.get("invoice_id") for a in ledger.allocations if a.get("invoice_id")})
    if alloc_invoice_ids:
        async for inv in tenant.invoices.find({"org_id": org_id, "id": {"$in": alloc_invoice_ids}},
                                              {"_id": 0, "id": 1, "direction": 1, "project_id": 1}):
            if inv.get("direction") == "Issued" and inv.get("project_id") in project_ids:
                issued_project[inv["id"]] = inv["project_id"]
            elif inv.get("direction") == "Received":
                received_inv.add(inv["id"])
    outside, salary, supplier = [], [], []
    for pid, p in in_cash.items():
        sg = ledger.sign(p)
        rest = _num(p.get("amount"))
        for a in ledger.by_payment.get(pid, []):
            amt = _num(a.get("amount_allocated"))
            if a.get("invoice_id") in issued_project:
                rest -= amt                                   # in a project's "получено"
            elif a.get("invoice_id") in received_inv:
                rest -= amt
                supplier.append(_pay_src(p, sg * amt, invoice_id=a.get("invoice_id"),
                                         allocation_id=a.get("id")))
        if ledger.by_payment.get(pid):
            if abs(rest) > 0.005:
                outside.append(_pay_src(p, sg * rest, part="unallocated_or_no_project"))
            continue
        if p.get("category") == SALARY_CATEGORY:
            salary.append(_pay_src(p, sg * _num(p.get("amount"))))
        elif p.get("project_id") in project_ids:
            continue                                          # in a project's "други" / "получено"
        else:
            outside.append(_pay_src(p, sg * _num(p.get("amount"))))

    s = lambda xs: sum(x["amount"] for x in xs)
    total_available = tot["available"]
    difference = cash - total_available
    salary_gap = s(salary) + tot["paid_labor"]          # ledger salary (−) vs paid labor on projects
    supplier_gap = s(supplier) + tot["paid_materials"]  # ledger supplier payments (−) vs paid materials
    explained = opening + s(outside) + salary_gap + supplier_gap
    return {
        "projects": rows,
        "totals": {"available": _r(total_available), "due": _r(tot["due"]),
                   "after_all": _r(tot["after_all"])},
        "cash": _fig(cash, [{"type": "financial_account", "id": a.get("id"),
                             "name": a.get("name"), "account_type": a.get("type")}
                            for a in ledger.accounts], rule="GET /finance/accounts balance"),
        "difference": _fig(difference),
        "difference_breakdown": {
            "opening_balances": _fig(opening, [{"type": "financial_account", "id": a.get("id"),
                                                "amount": _r(a.get("opening_balance",
                                                                   a.get("balance", 0)))}
                                               for a in ledger.accounts]),
            "outside_projects": _fig(s(outside), sorted(outside, key=lambda x: x.get("date") or "")),
            "salary_vs_paid_labor": _fig(salary_gap, salary,
                                         ledger_salary=_r(s(salary)),
                                         paid_labor_on_projects=_r(tot["paid_labor"])),
            "supplier_payments_vs_paid_materials": _fig(
                supplier_gap, supplier, ledger_supplier=_r(s(supplier)),
                paid_materials_on_projects=_r(tot["paid_materials"])),
            "unexplained": _fig(difference - explained),
        },
        "read_only": True,
    }
