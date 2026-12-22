"""
RC90 WP-13 ("PR 5") — the object dashboard: Р102, Р103, Р105, Р106 and FLOW-008.

Canon
-----
* Р106 (approved mock-up v3) „Парични потоци“, 3 rows:
    (а) договор → платено от клиента (аванс / по фактура) → остава по договор;
    (б) получено − платен труд − платени материали (− други) = НАЛИЧНИ;
    (в) налични − изработен неплатен труд − доставени неплатени материали (− други
        задължения) = ОСТАВА след плащане на всичко.
  Р204: a crew tranche due later is on its own row („бъдещи вноски по договор“), in no sum.
  Under it: invoices to the client, labor (summary + per СМР), materials.
* Р105 — three numbers for three questions; „налични“ over all objects is compared with the
  cash and the bank (``objects_cash``).
* Р102 — labor: reported (forecast) / approved, unpaid / paid.
* Р180 — „докарано“ comes from an acceptance, never from an invoice.
* FLOW-008 — the advance block with „оперативно покритие“, the reasons of an object „на
  минус“, the pending positions; cash and profit are never mixed; read-only; every card has a
  drill-down to its source records.

How it is built
---------------
Every figure IS the sum of its records: ``{"amount", "count", "records"}`` — a number without
the records under it cannot be produced here. A derived figure carries its ``formula`` (which
figures, with which sign) and its records are theirs, signed.

Basis: the cash block is money, WITH VAT (it is compared with cash and bank). The profit
(``result``) is the P&L's own, WITHOUT VAT, and is shown apart. Labor has no VAT.

No second source of truth: received money = ``revenue_documents.received_revenue`` (Р86–Р90),
labor = ``labor_cost_reader`` (Р100), supplier lines = ``canonical_material_cost`` selection
(Р99, Р168), subcontractor cash = the rule of ``subcontract_cost``. Read time only: nothing is
stored, no migration.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date as date_type, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.services.advance_offset import active as active_offsets
from app.services.payment_state import active_allocations, active_payments, source_module
from app.services.project_status_flow import FIN_CLOSED

EPS = 0.005
CASH_BASIS = "gross"      # с ДДС

#: derived figures: key → [(sign, figure key), …]
FORMULAS: Dict[str, List[Tuple[int, str]]] = {
    "contract_left": [(1, "contract"), (-1, "client_paid")],
    "available": [(1, "client_paid"), (-1, "labor_paid"), (-1, "materials_paid"), (-1, "other_paid")],
    "to_pay": [(1, "labor_unpaid"), (1, "materials_delivered_unpaid"), (1, "other_unpaid")],
    "left_after_all": [(1, "available"), (-1, "to_pay")],
    "to_invoice": [(1, "contract"), (-1, "invoiced")],
    "advance_left": [(1, "advance_received"), (-1, "advance_offset")],
    # FLOW-008: получен аванс − платени обектови разходи − одобрени, но неплатени задължения
    "advance_coverage": [(1, "advance_received"), (-1, "labor_paid"), (-1, "materials_paid"),
                         (-1, "other_paid"), (-1, "to_pay")],
}


def _f(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _r(v: Any) -> float:
    return round(_f(v), 2)


def record(type_: str, id_: Any, label: str, amount: Any, link: Optional[str], *,
           date: Optional[str] = None, **extra) -> Dict[str, Any]:
    return {"type": type_, "id": id_, "label": label, "amount": _r(amount), "date": (date or "")[:10] or None,
            "link": link, **{k: v for k, v in extra.items() if v is not None}}


def figure(records: List[Dict[str, Any]], **extra) -> Dict[str, Any]:
    """A figure = Σ of its records (the only way a number gets on the dashboard)."""
    recs = [r for r in records if abs(r["amount"]) >= EPS or r.get("keep")]
    return {"amount": round(sum(r["amount"] for r in recs), 2), "count": len(recs),
            "records": recs, **extra}


def _derive(figs: Dict[str, Dict[str, Any]]) -> None:
    for key, parts in FORMULAS.items():
        figs[key] = {"amount": round(sum(s * figs[k]["amount"] for s, k in parts), 2),
                     "count": sum(figs[k]["count"] for _s, k in parts),
                     "formula": [{"figure": k, "sign": s, "amount": figs[k]["amount"]}
                                 for s, k in parts]}


def figure_records(figs: Dict[str, Dict[str, Any]], key: str, sign: int = 1) -> List[Dict[str, Any]]:
    """The records under a figure; for a derived one — the records of its parts, signed."""
    fig = figs[key]
    if "formula" not in fig:
        return [{**r, "amount": round(sign * r["amount"], 2), "figure": key} for r in fig["records"]]
    out: List[Dict[str, Any]] = []
    for part in fig["formula"]:
        out.extend(figure_records(figs, part["figure"], sign * part["sign"]))
    return out


# ═══════════════════════════════════════════════════════════════════ the client side
def _offer_gross(offer: Dict[str, Any]) -> float:
    sub = _f(offer.get("subtotal"))
    if not sub and offer.get("lines"):
        sub = sum(_f(ln.get("line_total")) for ln in offer["lines"])
    if offer.get("total") is not None and _f(offer.get("total")) >= sub > 0:
        return _f(offer["total"])
    return sub * (1 + _f(offer.get("vat_percent")) / 100) if sub else _f(offer.get("total"))


async def _client_side(tenant, org_id: str, pid: str, offers: List[dict]) -> Dict[str, Any]:
    from app.services.project_pnl import ACT_CONFIRMED, act_net
    from app.services.revenue_documents import received_revenue
    detail: Dict[str, Any] = {}
    rec = await received_revenue(tenant, org_id, [pid], detail=detail)
    docs = detail.get("documents") or []
    pays = detail.get("payments") or []
    from app.services import org_batch       # fix-r4-02: company-wide reads in an org batch
    inv = await org_batch.get_many(tenant, "invoices", [d["invoice_id"] for d in docs],
                                   {"_id": 0, "id": 1, "invoice_no": 1, "counterparty_name": 1})

    def no(iid):
        return (inv.get(iid) or {}).get("invoice_no") or iid

    def ilink(iid):
        return "/finance/invoices/%s" % iid

    figs: Dict[str, Any] = {}
    figs["contract"] = figure([record(
        "offer", o["id"], "%s v%s — %s" % (o.get("offer_no") or "", o.get("version") or 1,
                                          o.get("title") or ""),
        _offer_gross(o), "/offers/%s" % o["id"], date=o.get("accepted_at"), net=_r(o.get("subtotal")),
        offer_type=o.get("offer_type") or "main") for o in offers],
        net=round(sum(_f(o.get("subtotal")) for o in offers), 2))

    def pay_rec(p):
        return record("payment", p["payment_id"],
                      ("Върнато по %s" if p["refund"] else "Аванс по %s" if p["advance"]
                       else "Плащане по %s") % no(p["invoice_id"]),
                      p["gross"], "/finance/payments?invoice_id=%s" % p["invoice_id"], date=p["date"],
                      invoice_id=p["invoice_id"], net=_r(p["net"]))
    figs["client_paid"] = figure([pay_rec(p) for p in pays])
    figs["client_paid_advance"] = figure([pay_rec(p) for p in pays if p["advance"]])
    figs["client_paid_invoices"] = figure([pay_rec(p) for p in pays if not p["advance"]])

    finals = [d for d in docs if d["kind"] != "Proforma"]
    proformas = [d for d in docs if d["kind"] == "Proforma"]

    def doc_rec(d, amount):
        return record("invoice", d["invoice_id"], no(d["invoice_id"]), amount, ilink(d["invoice_id"]),
                      date=d.get("issue_date"), total=_r(d["total"]), paid=_r(d["paid"]),
                      offset=_r(d["offset"]), left=_r(d["left"]), due_date=d.get("due_date"),
                      kind=d["kind"])
    sign = {d["invoice_id"]: (-1 if d["kind"] == "CreditNote" else 1) for d in finals}
    figs["invoiced"] = figure([doc_rec(d, sign[d["invoice_id"]] * d["total"]) for d in finals],
                              net=rec["invoiced_net"])
    ordinary = [d for d in finals if d["kind"] != "CreditNote"]
    settled = lambda d: d["paid"] + d["offset"]                                    # noqa: E731
    figs["invoices_paid"] = figure([doc_rec(d, d["total"]) for d in ordinary
                                    if settled(d) > EPS and d["left"] <= EPS])
    part = [d for d in ordinary if settled(d) > EPS and d["left"] > EPS]
    figs["invoices_partial"] = figure([doc_rec(d, d["total"]) for d in part],
                                      paid=round(sum(settled(d) for d in part), 2),
                                      left=round(sum(d["left"] for d in part), 2))
    figs["invoices_waiting"] = figure([doc_rec(d, d["total"]) for d in ordinary
                                       if settled(d) <= EPS and d["total"] > EPS])
    # фактурирано, чака плащане: per final document (a credit note lowers it)
    figs["client_awaiting"] = figure([doc_rec(d, d["left"]) for d in finals])
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    figs["client_overdue"] = figure([doc_rec(d, d["left"]) for d in ordinary
                                     if d["left"] > EPS and (d.get("due_date") or "9999") < today])

    # FLOW-008 §Аванси
    figs["advance_received"] = figs["client_paid_advance"]
    figs["advance_offset"] = figure([doc_rec(d, d["offset_used"]) for d in proformas])
    figs["advance_unpaid"] = figure([doc_rec(d, max(0.0, d["total"] - d["paid"])) for d in proformas])

    # актувано (без ДДС): acts accepted by the client (FLOW-004); a reversal pair sums to 0
    acts = await org_batch.find_eq(tenant, "client_acts", {"project_id": pid, "status": {"$in": list(ACT_CONFIRMED)}},
                                   {"_id": 0}, base={"status": {"$in": list(ACT_CONFIRMED)}},
                                   path="project_id", value=pid)

    def act_rec(a, amount, **x):
        return record("client_act", a["id"], a.get("act_number") or "Акт", amount,
                      "/projects/%s/operations" % pid, date=a.get("act_date"), **x)
    figs["acted"] = figure([act_rec(a, act_net(a)) for a in acts], basis="net")
    live = [a for a in acts if not a.get("reversed_by_act_id") and a.get("kind") != "reversal"]
    figs["acts_not_invoiced"] = figure([act_rec(a, act_net(a)) for a in live if not a.get("invoice_id")],
                                       basis="net")
    held = [a for a in live if _f(a.get("retention_amount")) > EPS and not a.get("retention_released_at")]
    figs["retention_due"] = figure([act_rec(a, a["retention_amount"], due_date=a.get("retention_due_date"))
                                    for a in held if (a.get("retention_due_date") or "9999") <= today],
                                   basis="net")
    figs["retention_future"] = figure([act_rec(a, a["retention_amount"], due_date=a.get("retention_due_date"))
                                       for a in held if (a.get("retention_due_date") or "9999") > today],
                                      basis="net")
    figs["advance_planned_on_acts"] = figure([act_rec(a, a.get("advance_offset_amount")) for a in live],
                                             basis="net")
    attrib = defaultdict(float)
    for p in pays:
        attrib[("client", p["invoice_id"])] += p["gross"]
    return {"figs": figs, "attrib": attrib, "last_act_date": max(
        [(a.get("act_date") or "")[:10] for a in live], default="")}


# ═══════════════════════════════════════════════════════════════════ labor (Р102)
async def _labor(org_id: str, pid: str) -> Dict[str, Any]:
    from app.services.labor_cost_reader import project_labor
    data = await project_labor(org_id, pid)

    def rec(ln):
        return record("labor_line", ln["line_id"], ln.get("worker_name") or ln.get("worker_id") or "—",
                      ln["cost"], "/all-reports?project_id=%s&worker_id=%s" % (pid, ln["worker_id"]),
                      date=ln["date"], activity=ln["activity"], hours=ln["hours"], state=ln["state"],
                      report_id=ln["report_id"], pay_run_id=ln.get("pay_run_id"), keep=True)
    by = defaultdict(list)
    for ln in data["lines"]:
        by[ln["state"]].append(ln)
    unpaid = by["approved_unpaid"] + by["batched"]
    figs = {
        "labor_paid": figure([rec(x) for x in by["paid"]]),
        "labor_unpaid": figure([rec(x) for x in unpaid]),
        "labor_reported": figure([rec(x) for x in by["reported"]]),       # forecast, not a debt
        # Р101: the old clock records — in the P&L cost, no proof of payment → information only
        "labor_clock": figure([record(
            "work_session", c.get("session_id"), c.get("worker_name") or c.get("worker_id") or "—",
            c["cost"], "/projects/%s" % pid, date=c["date"], activity=c["activity"], hours=c["hours"])
            for c in data["clock"]]),
    }
    for k in ("labor_paid", "labor_unpaid", "labor_reported"):
        figs[k]["hours"] = round(sum(_f(r.get("hours")) for r in figs[k]["records"]), 2)
    attrib = defaultdict(float)
    for ln in by["paid"]:
        attrib[("salary", ln.get("pay_run_id") or ln["line_id"])] -= ln["cost"]
    return {"figs": figs, "attrib": attrib, "lines": data["lines"]}


def _budgets(budgets: List[dict], offers: List[dict]) -> Dict[str, Any]:
    """Labor / material budget per СМР: the activity budgets of the project, else the labor
    and material part of the accepted offers' lines (then „budget_source“ says so)."""
    from app.services.labor_report_service import norm_activity
    rows: Dict[str, Dict[str, Any]] = {}

    def add(name, labor, material, link, rid, type_):
        key = norm_activity(name)
        row = rows.setdefault(key, {"activity": name or "—", "labor": 0.0, "materials": 0.0, "records": []})
        row["labor"] += labor
        row["materials"] += material
        row["records"].append({"type": type_, "id": rid, "link": link, "name": name or "—",
                               "labor": _r(labor), "materials": _r(material)})
    if budgets:
        for b in budgets:
            add(b.get("type"), _f(b.get("labor_budget")), _f(b.get("materials_budget")),
                "/projects/%s" % b.get("project_id"), b.get("id"), "activity_budget")
        return {"rows": rows, "source": "activity_budgets"}
    for o in offers:
        for ln in o.get("lines") or []:
            qty = _f(ln.get("qty"))
            labor = ln.get("line_labor_cost")
            mat = ln.get("line_material_cost")
            add(ln.get("activity_name") or ln.get("activity_type"),
                _f(labor) if labor is not None else qty * _f(ln.get("labor_unit_cost")),
                _f(mat) if mat is not None else qty * _f(ln.get("material_unit_cost")),
                "/offers/%s" % o["id"], ln.get("id"), "offer_line")
    return {"rows": rows, "source": "offer" if rows else "none"}


def _labor_by_activity(lines: List[dict], budget: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}

    def row(key, name):
        return out.setdefault(key, {"key": key, "activity": name or "—", "budget": None, "paid": 0.0,
                                    "approved": 0.0, "reported": 0.0, "hours": 0.0, "lines": 0})
    for key, b in budget["rows"].items():
        row(key, b["activity"])["budget"] = _r(b["labor"])
    for ln in lines:
        r = row(ln["activity_key"], ln["activity"])
        bucket = {"paid": "paid", "reported": "reported"}.get(ln["state"], "approved")
        r[bucket] += _r(ln["cost"])
        r["hours"] += ln["hours"]
        r["lines"] += 1
    for r in out.values():
        for k in ("paid", "approved", "reported", "hours"):
            r[k] = round(r[k], 2)
        r["left"] = (None if r["budget"] is None else
                     round(r["budget"] - r["paid"] - r["approved"] - r["reported"], 2))
    return sorted(out.values(), key=lambda r: (-(r["budget"] or 0), r["activity"]))


# ═══════════════════════════════════════════════════════════════════ materials
async def _invoice_money(tenant, org_id: str, ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """{supplier invoice id: its number, total, active payments, active advance offsets}."""
    from app.services import org_batch       # fix-r4-02: company-wide reads in an org batch
    invs = await org_batch.get_many(tenant, "invoices", ids, {
        "_id": 0, "id": 1, "invoice_no": 1, "counterparty_name": 1, "issue_date": 1, "due_date": 1,
        "subtotal": 1, "total": 1, "vat_percent": 1})
    out = {i: {**v, "paid": 0.0, "offsets": {}, "used": 0.0} for i, v in invs.items()}
    if not out:
        return out
    allocs = await org_batch.find_many(
        tenant, "payment_allocations", active_allocations({"invoice_id": {"$in": list(out)}}),
        {"_id": 0, "payment_id": 1, "invoice_id": 1, "amount_allocated": 1},
        base=active_allocations({}), path="invoice_id", values=list(out))
    pay_ids = sorted({a["payment_id"] for a in allocs if a.get("payment_id")})
    pays = {p["id"] for p in await org_batch.find_many(
        tenant, "finance_payments", active_payments({"org_id": org_id, "direction": "Outflow",
                                                     "id": {"$in": pay_ids}}),
        {"_id": 0, "id": 1}, base=active_payments({"org_id": org_id, "direction": "Outflow"}),
        path="id", values=pay_ids)}
    for a in allocs:
        if a.get("payment_id") in pays:
            out[a["invoice_id"]]["paid"] += abs(_f(a.get("amount_allocated")))
    for o in await org_batch.find_indexed(
            tenant, "advance_offsets",
            active_offsets({"org_id": org_id, "$or": [{"final_invoice_id": {"$in": list(out)}},
                                                      {"proforma_id": {"$in": list(out)}}]}),
            {"_id": 0, "final_invoice_id": 1, "proforma_id": 1, "amount": 1},
            base=active_offsets({"org_id": org_id}), index_name="offset_invoices",
            index=lambda o: (org_batch.path_values(o, "final_invoice_id")
                             + org_batch.path_values(o, "proforma_id")),
            need=("final_invoice_id", "proforma_id"), values=list(out)):
        amt = abs(_f(o.get("amount")))
        if o.get("final_invoice_id") in out:
            offs = out[o["final_invoice_id"]]["offsets"]
            offs[o.get("proforma_id")] = offs.get(o.get("proforma_id"), 0.0) + amt
        if o.get("proforma_id") in out:
            out[o["proforma_id"]]["used"] += amt
    return out


async def _accepted_share(tenant, org_id: str, pid: str, rows: List[dict],
                          mine_qty: Dict[str, Optional[float]]) -> Dict[str, Tuple[float, str]]:
    """Р180 — {line id: (share 0..1 of the project's quantity really accepted, evidence)}.

    Evidence, never the invoice itself: a canonical receipt of the line, a site receipt the
    office tied to it (Р126), or a person's check of the line on the site / in the office
    (Р196; ⚠ „част“ gives only its ``qty_present``)."""
    from app.services import site_receipt_match as srm
    from app.services.canonical_material_cost import (PATH_B_RECEIPT_ACTIONS, SITE_RECEIPT_ACTION,
                                                      ledger_invoice_line_links)
    ids = [r["id"] for r in rows if r.get("id")]
    links = await ledger_invoice_line_links(tenant, org_id, ids)
    res = await srm.resolution_links(tenant, org_id, ids)
    checks = await srm.current_checks(tenant, ids)
    out: Dict[str, Tuple[float, str]] = {}
    for lid in ids:
        qty = mine_qty.get(lid)
        got, seen = 0.0, False
        for m in links.get(lid) or []:
            to = (m.get("destination") or {})
            here = to.get("location_id") == pid or m.get("project_id") == pid \
                or to.get("location_type") == "warehouse"
            if m.get("action") in (*PATH_B_RECEIPT_ACTIONS, SITE_RECEIPT_ACTION) and here:
                got, seen = got + _f(m.get("quantity")), True
        for h in res.get(lid) or []:
            if h.get("project_id") == pid:
                got, seen = got + _f(h.get("quantity")), True
        share, why = 0.0, "none"
        if seen:
            share, why = (min(1.0, got / qty) if qty else 1.0), "receipt"
        head = checks.get("%s:%s" % (lid, pid))
        if head and (qty is None or abs(_f(head.get("allocated_qty")) - qty) <= 1e-6):
            if head.get("decision") in srm.OK_DECISIONS:
                share, why = 1.0, "check"
            elif head.get("decision") == srm.DECISION_PARTIAL and qty:
                share, why = max(share, min(1.0, _f(head.get("qty_present")) / qty)), "check"
        out[lid] = (share, why)
    return out


async def _materials(tenant, org_id: str, pid: str) -> Dict[str, Any]:
    from app.services.canonical_material_cost import (effective_allocations, is_subcontract_line,
                                                      project_allocated_invoice_lines)
    rows = await project_allocated_invoice_lines(tenant, org_id, pid, {
        "id": 1, "line_total_ex_vat": 1, "vat_amount": 1, "vat_percent": 1, "description": 1, "unit": 1,
        "qty": 1, "allocations": 1, "allocation_type": 1, "allocation_ref_id": 1, "cost_category": 1})
    money = await _invoice_money(tenant, org_id, sorted({r["invoice_id"] for r in rows if r.get("invoice_id")}))
    mine_qty: Dict[str, Optional[float]] = {}
    shares: Dict[int, float] = {}
    for i, ln in enumerate(rows):
        mine = [a for a in effective_allocations(ln) if a["type"] == "project" and a["ref_id"] == pid]
        qty = _f(ln.get("qty"))
        known = bool(mine) and qty > 0 and all(a["qty"] is not None for a in mine)
        part = min(sum(a["qty"] for a in mine), qty) if known else None
        shares[i] = (part / qty) if known else (1.0 if mine else 0.0)
        if ln.get("id"):
            mine_qty[ln["id"]] = part
    accepted = await _accepted_share(tenant, org_id, pid, rows, mine_qty)

    b: Dict[str, List[dict]] = defaultdict(list)
    attrib: Dict[Tuple[str, str], float] = defaultdict(float)
    for i, ln in enumerate(rows):
        inv = money.get(ln.get("invoice_id"))
        if not inv or not shares[i]:
            continue
        ex = _f(ln.get("line_total_ex_vat")) * shares[i]
        vat = ln.get("vat_amount")
        if vat is not None:
            gross = ex + _f(vat) * shares[i]
        else:
            sub = _f(inv.get("subtotal"))
            gross = ex * (_f(inv.get("total")) / sub if sub and inv.get("total") else
                          1 + _f(ln.get("vat_percent") or inv.get("vat_percent")) / 100)
        gross = round(gross, 2)
        # how much of the document is settled; the advance already deducted by a final invoice
        # is settled THERE (Р168: the advance document counts only for its rest)
        total = _f(inv.get("total")) - inv["used"]
        cash = max(0.0, inv["paid"] - inv["used"])
        off = sum(inv["offsets"].values())
        done = min(1.0, (cash + off) / total) if total > EPS else 0.0
        paid = round(gross * done, 2)
        base = record("invoice_line", ln.get("id"), ln.get("description") or "—", 0,
                      "/finance/invoices/%s/lines" % inv["id"], date=inv.get("issue_date"),
                      invoice_id=inv["id"], invoice_no=inv.get("invoice_no"),
                      supplier=inv.get("counterparty_name"), qty=mine_qty.get(ln.get("id")),
                      unit=ln.get("unit"), due_date=inv.get("due_date"))
        if paid and cash + off > 0:
            attrib[("supplier", inv["id"])] -= paid * cash / (cash + off)
            for adv, amt in inv["offsets"].items():
                attrib[("supplier", adv)] -= paid * amt / (cash + off)
        if is_subcontract_line(ln):
            b["sub_paid"].append({**base, "amount": paid})
            b["sub_unpaid"].append({**base, "amount": round(gross - paid, 2)})
            continue
        share, why = accepted.get(ln.get("id"), (0.0, "none"))
        got = round(gross * share, 2)
        got_paid = min(got, paid)                      # the payment covers the accepted part first
        base["accepted_by"] = why
        b["paid"].append({**base, "amount": paid})
        b["delivered_paid"].append({**base, "amount": got_paid})
        b["delivered_unpaid"].append({**base, "amount": round(got - got_paid, 2)})
        b["waiting_paid"].append({**base, "amount": round(paid - got_paid, 2)})
        b["waiting_unpaid"].append({**base, "amount": round(gross - got - (paid - got_paid), 2)})
    figs = {
        "materials_paid": figure(b["paid"]),
        "materials_delivered_paid": figure(b["delivered_paid"]),
        "materials_delivered_unpaid": figure(b["delivered_unpaid"]),
        "materials_waiting_paid": figure(b["waiting_paid"]),       # платени, без приемане
        "materials_waiting_unpaid": figure(b["waiting_unpaid"]),   # за доставка, неплатени (Р106)
    }

    # „от склада“ — a cost of the object, not a payment (FLOW-008: cash ≠ result)
    from app.services.canonical_material_cost import project_material_cost
    mat = await project_material_cost(tenant, org_id, pid)
    figs["materials_from_stock"] = figure([record(
        "warehouse_movement", ln.get("movement_id") or ln.get("transaction_id") or ln.get("ref"),
        ln.get("material_name") or ln.get("item_name") or ln.get("item_id") or "Материал",
        ln.get("value"), "/warehouse/canonical", date=str(ln.get("at") or "")[:10])
        for ln in mat["lines"] if ln.get("source") != "invoice" and ln.get("value") is not None],
        basis="net")
    pending = [r for r in mat.get("site_receipts") or [] if r.get("status") == "pending"]
    figs["receipts_without_price"] = figure([record(
        "site_receipt", r["movement_id"], r.get("material_name") or "—", 0, "/procurement",
        date=str(r.get("recorded_at") or "")[:10], qty=r.get("qty"), unit=r.get("unit"), keep=True)
        for r in pending])
    # поръчани, недоставени — Р180: the remainder of the open requests. A request has no
    # price, so this is a count of lines, never an invented sum.
    from app.services.deliveries.constants import CLOSED, OPEN_STATUSES, RECV, WAIT
    open_lines = []
    from app.services import org_batch       # fix-r4-02: company-wide reads in an org batch
    _open = {"status": {"$in": [s for s in OPEN_STATUSES if s != WAIT]}}
    for rq in await org_batch.find_eq(tenant, "material_requests", {"project_id": pid, **_open}, {"_id": 0},
                                      base=_open, path="project_id", value=pid):
        for ln in rq.get("lines") or []:
            left = _f(ln.get("qty_requested")) - _f(ln.get("qty_fulfilled"))
            if left > 1e-9 and ln.get("stage") not in (RECV, CLOSED):
                open_lines.append(record(
                    "material_request_line", ln.get("id"), ln.get("material_name") or "—", 0,
                    "/procurement", date=rq.get("created_at"), qty=round(left, 4), unit=ln.get("unit"),
                    request_number=rq.get("request_number"), stage=ln.get("stage"), keep=True))
    figs["materials_ordered"] = figure(open_lines, no_price=True)
    return {"figs": figs, "attrib": attrib, "sub_paid": b["sub_paid"], "sub_unpaid": b["sub_unpaid"]}


# ═══════════════════════════════════════════════════════════════════ „други“
#: a tranche (or a whole contract) that is no obligation any more
_DEAD = frozenset({"cancelled", "canceled", "rejected", "reversed", "voided"})


def _due_day(value: Any) -> Optional[str]:
    """The due day as YYYY-MM-DD; no date or not a date → ``None``."""
    try:
        return date_type.fromisoformat(str(value or "")[:10]).isoformat()
    except ValueError:
        return None


async def _tranches(tenant, org_id: str, pid: str) -> Dict[str, List[dict]]:
    """The tranches of the crew contracts of one object, each amount in exactly ONE list (Р204):

    * ``paid``   — a paid tranche, and the part of an open one the ledger already holds
      (``finance_payments`` by contract + tranche index — FLOW-006 is the only payment truth);
    * ``owed``   — the rest of an open tranche whose due day has come (that day included) or
      which has no date (Р97: the tranche itself is the obligation);
    * ``future`` — the rest of an open tranche due later: shown apart, in no sum.

    A cancelled / rejected / reversed one is in no list. A tranche whose PAYMENT was reversed
    is „pending“ again (Р104) → it is owed again."""
    from app.services.manager_stats import today as local_today
    today = local_today().isoformat()
    out: Dict[str, List[dict]] = {"paid": [], "owed": [], "future": []}
    from app.services import org_batch       # fix-r4-02: company-wide reads in an org batch
    contracts = await org_batch.find_eq(tenant, "contract_payments", {"org_id": org_id, "site_id": pid}, {"_id": 0},
                                        base={"org_id": org_id}, path="site_id", value=pid)
    in_ledger: Dict[Tuple[str, Any], float] = defaultdict(float)
    if contracts:
        for p in await org_batch.find_many(
                tenant, "finance_payments",
                active_payments({"org_id": org_id, "direction": "Outflow",
                                 "contract_payment_id": {"$in": [c["id"] for c in contracts]}}), {"_id": 0},
                base=active_payments({"org_id": org_id, "direction": "Outflow"}),
                path="contract_payment_id", values=[c["id"] for c in contracts]):
            in_ledger[(p["contract_payment_id"], p.get("tranche_index"))] += _f(p.get("amount"))
    for c in contracts:
        for i, tr in enumerate(c.get("tranches") or []):
            def rec(amount, day, **kw):
                return record("contract_tranche", "%s:%d" % (c["id"], i),
                              "%s, вноска %d" % (c.get("worker_name") or "Договор", i + 1), amount,
                              "/contract-payments", date=day, group="contract", contract_id=c["id"], **kw)
            if tr.get("status") == "paid":
                out["paid"].append(rec(tr.get("amount"), tr.get("paid_date")))
                continue
            part = in_ledger.get((c["id"], i), 0.0)
            if part > EPS:
                out["paid"].append(rec(part, None, partial=True))
            if tr.get("status") in _DEAD or c.get("status") in _DEAD:
                continue
            due = _due_day(tr.get("due_date"))
            out["future" if due and due > today else "owed"].append(
                rec(max(0.0, _f(tr.get("amount")) - part), due, partial=True if part > EPS else None))
    return out


async def _other(tenant, org_id: str, pid: str, mat: Dict[str, Any]) -> Dict[str, Any]:
    """Подизпълнители, договори с бригади, „Други“ — paid and owed."""
    from app.services.project_pnl import _other_paid_on_supplier_invoices
    from app.services.subcontract_cost import PAID_STATUSES, project_has_subcontract_packages
    paid: List[dict] = []
    owed: List[dict] = []
    attrib: Dict[Tuple[str, str], float] = defaultdict(float)
    ops = "/projects/%s/operations" % pid
    from app.services import org_batch       # fix-r4-02: company-wide reads in an org batch
    _paid = {"org_id": org_id, "$or": [{"status": {"$in": PAID_STATUSES}},
                                       {"status": "reversed", "kept_amount": {"$gt": 0}}]}
    for p in await org_batch.find_eq(tenant, "subcontractor_payments", {**_paid, "project_id": pid}, {"_id": 0},
                                     base=_paid, path="project_id", value=pid):
        amt = _f(p.get("kept_amount") if p.get("status") == "reversed" else p.get("amount"))
        adv = p.get("kind") == "advance"
        paid.append(record("subcontractor_payment", p.get("id"),
                           ("Аванс на подизпълнител %s" if adv else "Подизпълнител %s")
                           % (p.get("payment_no") or ""), amt, ops,
                           date=p.get("payment_date") or p.get("created_at"),
                           group="subcontractor_advance" if adv else "subcontractor"))
        attrib[("subcontractor", p.get("id"))] -= amt
    _live = {"org_id": org_id, "status": {"$ne": "draft"}}
    pkgs = await org_batch.find_eq(tenant, "subcontractor_packages", {**_live, "project_id": pid}, {"_id": 0},
                                   base=_live, path="project_id", value=pid)
    for p in pkgs:
        owed.append(record("subcontractor_package", p.get("id"),
                           "Дължимо по %s %s" % (p.get("package_no") or "", p.get("title") or ""),
                           p.get("payable_total"), ops, group="subcontractor"))
    tranches = await _tranches(tenant, org_id, pid)
    paid += tranches["paid"]
    owed += tranches["owed"]
    for r in tranches["paid"]:
        attrib[("contract", r["contract_id"])] -= r["amount"]
    others = await org_batch.find_eq(
        tenant, "finance_payments",
        active_payments({"org_id": org_id, "project_id": pid, "direction": "Outflow", "category": "Други"}),
        {"_id": 0}, base=active_payments({"org_id": org_id, "direction": "Outflow", "category": "Други"}),
        path="project_id", value=pid)
    on_inv = await _other_paid_on_supplier_invoices(tenant, org_id, [p.get("id") for p in others])
    for p in others:
        amt = max(0.0, _f(p.get("amount")) - on_inv.get(p.get("id"), 0.0))
        paid.append(record("payment", p.get("id"), p.get("note") or p.get("counterparty_name") or "Други",
                           amt, "/finance/payments?accountId=%s" % (p.get("account_id") or ""),
                           date=p.get("date"), group="other"))
        attrib[("other", p.get("id"))] -= amt
    # one rule (subcontract_invoice_fallback): a subcontractor's invoice is the cost only when
    # the project has no package; with a package the package's own payments are the money
    if not await project_has_subcontract_packages(tenant, org_id, pid):
        paid += [{**r, "group": "subcontractor_invoice"} for r in mat["sub_paid"]]
        owed += [{**r, "group": "subcontractor_invoice"} for r in mat["sub_unpaid"]]
    # Р204: the future tranches stand on their own row — no formula above takes them
    figs = {"other_paid": figure(paid), "other_unpaid": figure(owed),
            "tranches_future": figure(tranches["future"])}
    advance_out = figure([record("subcontractor_package", p.get("id"),
                                 "Неприспаднат аванс по %s" % (p.get("package_no") or ""),
                                 max(0.0, _f(p.get("advance_total")) - _f(p.get("advance_deducted_total"))), ops)
                          for p in pkgs])
    figs["subcontractor_advance_open"] = advance_out
    return {"figs": figs, "attrib": attrib}


# ═══════════════════════════════════════════════════════════════════ pending positions
async def _pending(tenant, org_id: str, pid: str,
                   to_allocate: Optional[List[dict]] = None) -> Dict[str, Any]:
    """FLOW-008 „Drill-down на висящи позиции“ that are not a figure above.

    ``to_allocate`` — the company's „фактури за разпределяне“ when the caller already read
    them (fix-r4-02: ``objects_cash`` reads them once, not once per object)."""
    from app.services.invoice_allocation import invoices_to_allocate
    from app.services.official_invoice import is_officially_entered
    figs: Dict[str, Any] = {}
    if to_allocate is None:
        to_allocate = await invoices_to_allocate(tenant, org_id)
    unalloc = [i for i in to_allocate
               if is_officially_entered(i) and (i.get("project_id") == pid or any(
                   d.get("type") == "project" and d.get("ref_id") == pid
                   for d in i.get("header_destinations") or []))]
    figs["invoices_to_allocate"] = figure([record(
        "invoice", i["id"], i.get("invoice_no") or "—", i.get("total"),
        "/finance/invoices/%s/lines" % i["id"], date=i.get("issue_date"),
        supplier=i.get("counterparty_name")) for i in unalloc])
    from app.services import org_batch       # fix-r4-02: company-wide reads in an org batch
    pend = await org_batch.find_eq(tenant, "pending_expenses", {"project_id": pid, "status": "pending_approval"},
                                   {"_id": 0}, base={"status": "pending_approval"}, path="project_id", value=pid)
    figs["expenses_pending"] = figure([record(
        "pending_expense", e.get("id"), e.get("description") or e.get("supplier") or "Разход",
        e.get("amount"), "/ocr-invoices", date=e.get("created_at"), keep=True) for e in pend])
    return figs


# ═══════════════════════════════════════════════════════════════════ „на минус“ (FLOW-008)
def negative_reasons(figs: Dict[str, Any], budget: Dict[str, Any], last_act_date: str) -> List[dict]:
    """FLOW-008 „Обект на минус“ — the reason(s), each with its sum and the figure it opens.

    Only facts from the records; no thresholds. ``labor_high``: more labor (paid + owed) than
    the labor budget of the project. Without a budget nobody can say „над бюджета“ — then
    ``labor_over_client_paid`` only explains the minus: more labor than the client paid.
    ``acting_late``: „има труд без акт“ — approved labor after the last accepted act (or with
    no act at all); the canon sets no deadline for an act, so nothing is called late."""
    a = {k: v["amount"] for k, v in figs.items()}
    out: List[dict] = []

    def add(code, amount, fig):
        out.append({"code": code, "amount": _r(amount), "figure": fig})
    if a["advance_received"] <= EPS:
        add("no_advance", 0, "advance_received")
    if a["client_awaiting"] > EPS:
        add("client_unpaid", a["client_awaiting"], "client_awaiting")
    if a["materials_waiting_paid"] > EPS:
        add("materials_prepaid", a["materials_waiting_paid"], "materials_waiting_paid")
    elif a["materials_paid"] > EPS and a["acted"] <= EPS:
        add("materials_prepaid", a["materials_paid"], "materials_paid")
    labor = a["labor_paid"] + a["labor_unpaid"]
    limit = sum(r["labor"] for r in budget["rows"].values())
    code, limit = ("labor_high", limit) if limit > EPS else ("labor_over_client_paid", a["client_paid"])
    if labor > limit + EPS:
        add(code, labor - limit, "labor_paid" if a["labor_paid"] > a["labor_unpaid"] else "labor_unpaid")
    if a["subcontractor_advance_open"] > EPS:
        add("subcontractor_advance", a["subcontractor_advance_open"], "subcontractor_advance_open")
    late = sum(r["amount"] for k in ("labor_paid", "labor_unpaid") for r in figs[k]["records"]
               if (r.get("date") or "") > last_act_date)
    if late > EPS:
        add("acting_late", late, "acted")
    if a["invoices_to_allocate"] > EPS:
        add("invoices_unallocated", a["invoices_to_allocate"], "invoices_to_allocate")
    return out


# ═══════════════════════════════════════════════════════════════════ one object
async def object_figures(tenant, org_id: str, project: Dict[str, Any], *,
                         to_allocate: Optional[List[dict]] = None) -> Dict[str, Any]:
    from app.services.project_pnl import accepted_offers
    pid = project["id"]
    offers = await accepted_offers(tenant, pid)
    client = await _client_side(tenant, org_id, pid, offers)
    labor = await _labor(org_id, pid)
    mat = await _materials(tenant, org_id, pid)
    other = await _other(tenant, org_id, pid, mat)
    figs = {**client["figs"], **labor["figs"], **mat["figs"], **other["figs"],
            **await _pending(tenant, org_id, pid, to_allocate)}
    _derive(figs)
    from app.services import org_batch       # fix-r4-02: company-wide reads in an org batch
    budgets = await org_batch.find_eq(tenant, "activity_budgets", {"project_id": pid}, {"_id": 0},
                                      base={}, path="project_id", value=pid)
    budget = _budgets(budgets, offers)
    attrib: Dict[Tuple[str, str], float] = defaultdict(float)
    for part in (client, labor, mat, other):
        for k, v in part["attrib"].items():
            attrib[k] += v
    negative = figs["available"]["amount"] < -EPS or figs["left_after_all"]["amount"] < -EPS
    return {"figs": figs, "budget": budget, "labor_lines": labor["lines"], "attrib": attrib,
            "negative": negative,
            "reasons": negative_reasons(figs, budget, client["last_act_date"]) if negative else []}


def _public(fig: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in fig.items() if k != "records"}


PENDING_KEYS = ("client_overdue", "acts_not_invoiced", "labor_reported", "invoices_to_allocate",
                "receipts_without_price", "expenses_pending", "retention_due", "retention_future",
                "subcontractor_advance_open")


async def object_dashboard(tenant, org_id: str, project: Dict[str, Any]) -> Dict[str, Any]:
    """The whole dashboard of one object (figures without their records — see
    ``object_records`` for the drill-down)."""
    from app.services.project_pnl import compute_project_pnl
    data = await object_figures(tenant, org_id, project)
    figs, budget = data["figs"], data["budget"]
    pnl = await compute_project_pnl(org_id, project["id"])
    labor_budget = round(sum(r["labor"] for r in budget["rows"].values()), 2)
    mat_budget = round(sum(r["materials"] for r in budget["rows"].values()), 2)
    a = {k: v["amount"] for k, v in figs.items()}
    known = budget["source"] == "activity_budgets"
    missing = None if known and figs["contract"]["count"] else \
        "no_budget" if not known else "no_contract"        # the screen says WHY there is no forecast
    return {
        "project": {"id": project["id"], "name": project.get("name"), "code": project.get("code"),
                    "status": project.get("status"),
                    "financially_closed": project.get("status") == FIN_CLOSED,
                    "financial_close": project.get("financial_close")},
        "basis": {"cash": CASH_BASIS, "result": "net"},
        "figures": {k: _public(v) for k, v in figs.items()},
        "labor": {"budget": labor_budget, "budget_source": budget["source"],
                  "left": round(labor_budget - a["labor_paid"] - a["labor_unpaid"] - a["labor_reported"], 2)
                  if budget["source"] != "none" else None,
                  "by_activity": _labor_by_activity(data["labor_lines"], budget)},
        "materials": {"budget": mat_budget, "budget_source": budget["source"],
                      # the budget is without VAT → compared with the cost without VAT
                      "cost_net": round(pnl["expense"]["material_cost"] + pnl["expense"]["material_waste_cost"], 2),
                      "left": round(mat_budget - pnl["expense"]["material_cost"]
                                    - pnl["expense"]["material_waste_cost"], 2)
                      if budget["source"] != "none" else None},
        # договор − целият бюджет труд + материали (без ДДС); without own budgets the offer is
        # its own budget and the difference would say nothing → null
        "to_completion": {"amount": round(figs["contract"]["net"] - labor_budget - mat_budget, 2)
                          if missing is None else None, "missing": missing,
                          "contract_net": figs["contract"]["net"], "labor_budget": labor_budget,
                          "materials_budget": mat_budget},
        "result": {**pnl["profit"], "revenue": pnl["revenue"]["total_revenue"],
                   "expense": pnl["expense"]["total_expense"], "vat_basis": "net",
                   "recalculating": pnl["expense"].get("overhead_recalculating")},
        "negative": {"is_negative": data["negative"], "reasons": data["reasons"]},
        "pending": [{"figure": k, "amount": a[k], "count": figs[k]["count"]} for k in PENDING_KEYS
                    if figs[k]["count"]],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


async def object_records(tenant, org_id: str, project: Dict[str, Any], figure_key: str,
                         activity: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Drill-down: the records under one figure (``None`` — no such figure). ``labor_activity``
    + ``activity`` = the reports of one СМР row, person by person, day by day."""
    from app.services.labor_report_service import norm_activity
    data = await object_figures(tenant, org_id, project)
    figs = data["figs"]
    if figure_key == "labor_activity":
        key = norm_activity(activity)
        recs = [r for k in ("labor_paid", "labor_unpaid", "labor_reported")
                for r in figure_records(figs, k) if norm_activity(r.get("activity")) == key]
        recs.sort(key=lambda r: (r["label"], r["date"] or ""))
        return {"figure": figure_key, "activity": activity, "records": recs, "formula": None,
                "amount": round(sum(r["amount"] for r in recs), 2), "count": len(recs)}
    if figure_key == "budget":
        recs = [{"type": x["type"], "id": x["id"], "link": x["link"], "label": x["name"], "date": None,
                 "amount": round(x["labor"] + x["materials"], 2), "labor": x["labor"],
                 "materials": x["materials"]}
                for r in data["budget"]["rows"].values() for x in r["records"]]
        return {"figure": figure_key, "records": recs, "formula": None, "count": len(recs),
                "amount": round(sum(r["amount"] for r in recs), 2)}
    if figure_key not in figs:
        return None
    recs = figure_records(figs, figure_key)
    recs.sort(key=lambda r: r["date"] or "", reverse=True)
    return {"figure": figure_key, "amount": figs[figure_key]["amount"], "count": len(recs),
            "formula": figs[figure_key].get("formula"), "records": recs}


# ═══════════════════════════════════════════════════════════════════ all objects (Р105)
async def _ledger(tenant, org_id: str) -> Tuple[Dict[Tuple[str, str], float], Dict[Tuple[str, str], dict], List[dict]]:
    """The cash + bank side: every active payment of the ledger, split into (kind, key) — the
    same keys the objects' figures are attributed to — plus the accounts with their balance
    (the same formula as GET /finance/accounts)."""
    accounts = await tenant.financial_accounts.find({}, {"_id": 0}).sort("name", 1).to_list(None)
    acc_ids = [a["id"] for a in accounts]
    pays = await tenant.finance_payments.find(
        active_payments({"org_id": org_id, "account_id": {"$in": acc_ids}}), {"_id": 0}).to_list(None)
    allocs: Dict[str, List[dict]] = defaultdict(list)
    ids = [p["id"] for p in pays]
    if ids:
        async for a in tenant.payment_allocations.find(
                active_allocations({"payment_id": {"$in": ids}}),
                {"_id": 0, "payment_id": 1, "invoice_id": 1, "amount_allocated": 1}):
            allocs[a["payment_id"]].append(a)
    invs = await tenant.invoices.get_many(
        {a["invoice_id"] for rows in allocs.values() for a in rows if a.get("invoice_id")},
        {"_id": 0, "id": 1, "invoice_no": 1, "direction": 1, "counterparty_name": 1})
    total: Dict[Tuple[str, str], float] = defaultdict(float)
    info: Dict[Tuple[str, str], dict] = {}
    per_acc: Dict[str, float] = defaultdict(float)

    def put(key, amount, label, link, date):
        total[key] += amount
        info.setdefault(key, {"label": label, "link": link, "date": (date or "")[:10] or None})
    for p in pays:
        sgn = 1.0 if p.get("direction") == "Inflow" else -1.0
        amt = _f(p.get("amount"))
        per_acc[p["account_id"]] += sgn * amt
        date = p.get("date")
        plink = "/finance/payments?accountId=%s" % p["account_id"]
        text = p.get("note") or p.get("counterparty_name") or p.get("category") or "Плащане"
        mod = source_module(p)
        if p.get("subcontractor_payment_id"):
            put(("subcontractor", p["subcontractor_payment_id"]), sgn * amt, text, plink, date)
        elif p.get("contract_payment_id"):
            put(("contract", p["contract_payment_id"]), sgn * amt, text, "/contract-payments", date)
        elif mod == "pay_run":
            put(("salary", p.get("pay_run_id") or p.get("reference") or p["id"]), sgn * amt, text,
                "/pay-runs", date)
        elif mod == "hr_advance":
            put(("advance_loan", p["id"]), sgn * amt, text, "/advances", date)
        elif p.get("transfer_id"):
            put(("transfer", p["transfer_id"]), sgn * amt, text, plink, date)
        else:
            rest = amt
            for al in allocs.get(p["id"], []):
                inv = invs.get(al.get("invoice_id"))
                if not inv:
                    continue
                part = abs(_f(al.get("amount_allocated")))
                rest -= part
                kind = "client" if inv.get("direction") == "Issued" else "supplier"
                put((kind, inv["id"]), sgn * part, "%s %s" % (inv.get("invoice_no") or "", inv.get("counterparty_name") or ""),
                    "/finance/invoices/%s" % inv["id"], date)
            if rest > EPS:
                kind = "other" if p.get("category") == "Други" and p.get("project_id") else "unallocated"
                put((kind, p["id"]), sgn * rest, text, plink, date)
    for a in accounts:
        opening = _f(a.get("opening_balance", a.get("balance", 0)))
        a["current_balance"] = round(opening + per_acc[a["id"]], 2)
        put(("opening", a["id"]), opening, "Начално салдо — %s" % (a.get("name") or ""),
            "/finance/accounts", None)
    return total, info, accounts


async def objects_cash(tenant, org_id: str, *, with_records: Optional[str] = None) -> Dict[str, Any]:
    """Р105 / Р106 — every object with its three numbers, „обекти на минус“ with the reason, and
    the comparison with the cash and the bank.

    The difference is not a mystery number: it is the sum of the money that belongs to no
    object, by kind (``outside``), each opening to its movements. Every project counts, the
    financially closed ones too — their money is in the same cash."""
    projects = await tenant.projects.find(
        {"org_id": org_id},
        {"_id": 0, "id": 1, "name": 1, "code": 1, "status": 1, "parent_project_id": 1}).sort("code", 1).to_list(None)
    rows: List[dict] = []
    attrib: Dict[Tuple[str, str], float] = defaultdict(float)
    from app.services.invoice_allocation import invoices_to_allocate
    to_allocate = await invoices_to_allocate(tenant, org_id)       # fix-r4-02: once, not per object
    from app.services import org_batch
    async with org_batch.org_batch(org_id):     # fix-r4-02: company-wide reads, once per request
        figures = [await object_figures(tenant, org_id, p, to_allocate=to_allocate) for p in projects]
    for p, data in zip(projects, figures):
        a = {k: v["amount"] for k, v in data["figs"].items()}
        for k, v in data["attrib"].items():
            attrib[k] += v
        if not any(abs(a[k]) >= EPS for k in ("contract", "client_paid", "available", "to_pay", "tranches_future")) \
                and p.get("status") not in ("Active", "Paused"):
            continue
        rows.append({"id": p["id"], "name": p.get("name"), "code": p.get("code"),
                     "status": p.get("status"), "financially_closed": p.get("status") == FIN_CLOSED,
                     "parent_project_id": p.get("parent_project_id"),
                     "available": a["available"], "to_pay": a["to_pay"],
                     "left_after_all": a["left_after_all"],
                     "tranches_future": a["tranches_future"], "is_negative": data["negative"],
                     "reasons": data["reasons"], "link": "/projects/%s" % p["id"]})
    ledger, info, accounts = await _ledger(tenant, org_id)
    outside: Dict[str, List[dict]] = defaultdict(list)
    for key in sorted(set(ledger) | set(attrib), key=str):
        diff = round(ledger.get(key, 0.0) - attrib.get(key, 0.0), 2)
        if abs(diff) < EPS:
            continue
        meta = info.get(key) or {"label": key[1], "link": None, "date": None}
        outside[key[0]].append(record(key[0], key[1], meta["label"], diff, meta["link"], date=meta["date"],
                                      in_cash=_r(ledger.get(key, 0.0)), in_objects=_r(attrib.get(key, 0.0))))
    total = {k: round(sum(r[k] for r in rows), 2) for k in ("available", "to_pay", "left_after_all", "tranches_future")}
    balance = round(sum(a["current_balance"] for a in accounts), 2)
    negative = sorted((r for r in rows if r["is_negative"]), key=lambda r: r["left_after_all"])
    out = {"projects": rows, "totals": total, "negative": negative,
           "cash": {"balance": balance,
                    "accounts": [{"id": a["id"], "name": a.get("name"), "type": a.get("type"),
                                  "kind": a.get("kind"), "balance": a["current_balance"]} for a in accounts],
                    "difference": round(balance - total["available"], 2),
                    "outside": [{"kind": k, "amount": round(sum(r["amount"] for r in v), 2), "count": len(v)}
                                for k, v in sorted(outside.items())]},
           "basis": CASH_BASIS, "generated_at": datetime.now(timezone.utc).isoformat()}
    if with_records is not None:
        return {"kind": with_records, "records": outside.get(with_records, []),
                "amount": round(sum(r["amount"] for r in outside.get(with_records, [])), 2)}
    return out
