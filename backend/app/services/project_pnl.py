"""
Service - Project P&L (Profit & Loss) computation.
Aggregates data from ALL sources into a unified financial view.
"""
from app.db import db
from app.tenancy.data_access import TenantData
from app.services.payment_state import active_payments


# FIX-PNL-01 (PARI-04) — Р99: the statuses of an officially entered invoice (not Draft,
# not Cancelled). FIX-MAT-02 adds the shared ``app.services.official_invoice`` module; on
# merge this local list is replaced by ``official_invoice_ids``.
_NOT_OFFICIAL = ("Draft", "Cancelled")


async def _other_paid_on_supplier_invoices(tenant, org_id: str, payment_ids) -> dict:
    """{payment_id: amount allocated (active allocations) to an officially entered
    supplier (Received) invoice of this tenant}."""
    from app.services.payment_state import active_allocations
    payment_ids = [p for p in payment_ids if p]
    if not payment_ids:
        return {}
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    allocs = await org_batch.find_many(
        tenant, "payment_allocations", active_allocations({"org_id": org_id, "payment_id": {"$in": payment_ids}}),
        {"_id": 0, "payment_id": 1, "invoice_id": 1, "amount_allocated": 1},
        base=active_allocations({"org_id": org_id}), path="payment_id", values=payment_ids, limit=5000)
    inv_ids = sorted({a.get("invoice_id") for a in allocs if a.get("invoice_id")})
    official = set()
    if inv_ids:
        _base = {"org_id": org_id, "direction": "Received", "status": {"$nin": list(_NOT_OFFICIAL)}}
        official = {i["id"] for i in await org_batch.find_many(
            tenant, "invoices", {"org_id": org_id, "id": {"$in": inv_ids}, "direction": "Received",
                                 "status": {"$nin": list(_NOT_OFFICIAL)}}, {"_id": 0, "id": 1},
            base=_base, path="id", values=inv_ids, limit=5000)}
    out: dict = {}
    for a in allocs:
        if a.get("invoice_id") in official:
            out[a["payment_id"]] = out.get(a["payment_id"], 0.0) + float(a.get("amount_allocated") or 0)
    return out


async def accepted_offers(tenant, project_id: str) -> list:
    """BOT3-02 (FLOW-003, FLOW-008 „договорени приходи“): the contract of a project = its
    ACCEPTED offers — never Draft / Sent. The versions of one offer are one scope (ACT-01
    addendum A, ``client_acts.offer_family``): only the latest accepted version counts; an
    additional offer (``offer_type`` "extra") is its own scope and is added."""
    from app.services.client_acts import offer_family
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    offers = await org_batch.find_eq(tenant, "offers", {"project_id": project_id, "status": "Accepted"},
                                     {"_id": 0}, base={"status": "Accepted"}, path="project_id",
                                     value=project_id)
    out, seen = [], set()
    for o in sorted(offers, key=lambda x: (str(x.get("offer_no")), int(x.get("version") or 1))):
        if o["id"] in seen:
            continue
        accepted, latest, _ids = await offer_family(tenant, o)
        seen.update(x["id"] for x in accepted)
        seen.add(o["id"])
        out.append(next((x for x in offers if latest and x["id"] == latest["id"]), o))
    return out


#: A client act counts as „актувано“ when the client accepted it. ``confirm_act`` (FLOW-004)
#: writes "Accepted"; "confirmed" is the older spelling of the same state.
ACT_CONFIRMED = ("Accepted", "confirmed")


def act_net(act: dict) -> float:
    """The act's value without VAT (a reversal act is negative, so the pair sums to 0)."""
    v = act.get("subtotal")
    return float((v if v is not None else act.get("total_amount")) or 0)


async def compute_project_pnl(org_id: str, project_id: str) -> dict:
    """Compute complete P&L for a single project."""
    tenant = TenantData.for_resolved_org(db, org_id)

    # ── a. BUDGET (planned) ────────────────────────────────────────
    # BOT3-02: only the accepted offers are a budget (3 000 -> 1 000 in the bot's case)
    offers = await accepted_offers(tenant, project_id)
    offer_total = sum(o.get("subtotal") or o.get("total") or 0 for o in offers)

    from app.services import org_batch       # fix-r4-03: one company-wide read in an org batch
    budgets = await org_batch.find_eq(
        tenant, "activity_budgets", {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "labor_budget": 1, "materials_budget": 1},
        base={"org_id": org_id}, path="project_id", value=project_id, limit=100)
    labor_budget = sum(b.get("labor_budget", 0) for b in budgets)
    materials_budget = sum(b.get("materials_budget", 0) for b in budgets)
    total_budget = offer_total if offer_total > 0 else (labor_budget + materials_budget)

    # ── b. REVENUE ─────────────────────────────────────────────────
    invoices = await org_batch.find_eq(
        tenant, "invoices",
        {"org_id": org_id, "project_id": project_id, "direction": "Issued"},  # WH81-03: revenue = Issued only (a supplier invoice is a cost, not revenue)
        {"_id": 0, "total": 1, "subtotal": 1, "vat_amount": 1, "status": 1, "paid_amount": 1,
         "kind": 1},
        base={"org_id": org_id, "direction": "Issued"}, path="project_id", value=project_id, limit=200)
    _rev_statuses = ["Sent", "Paid", "PartiallyPaid"]
    # FIX-PNL-01 (PARI-05, FLOW-008 „Авансът не е печалба“, Р86): a proforma is not
    # output VAT — its final invoice is.
    from app.services.revenue_documents import invoiced_documents
    _invoiced = invoiced_documents(invoices)
    # Output VAT collected on sales invoices
    output_vat = sum(i.get("vat_amount", 0) or 0 for i in _invoiced if i.get("status") in _rev_statuses)
    # FIX-PNL-02 (PARI-08; Р86, Р89, Р90): the revenue is the money received (FLOW-006
    # ledger), without VAT; "фактурирано" and "фактурирано, чака плащане" are their own
    # figures (finals − credit notes, no proforma) — one shared rule.
    from app.services.revenue_documents import received_revenue, REVENUE_LABEL
    _rec = await received_revenue(tenant, org_id, [project_id])
    invoiced_total = _rec["invoiced_gross"]
    invoiced_net = _rec["invoiced_net"]
    paid_total = _rec["received_gross"]          # получено, с ДДС (cash)

    # Client acts revenue
    acts = await org_batch.find_eq(
        tenant, "client_acts",
        {"org_id": org_id, "project_id": project_id, "status": {"$in": list(ACT_CONFIRMED)}},
        {"_id": 0, "total_amount": 1, "subtotal": 1},
        base={"org_id": org_id, "status": {"$in": list(ACT_CONFIRMED)}}, path="project_id", value=project_id)
    acts_total = sum(act_net(a) for a in acts)

    # Additional SMR offered
    additional = await org_batch.find_eq(
        tenant, "missing_smr", {"org_id": org_id, "project_id": project_id, "status": "offered"},
        {"_id": 0, "ai_estimated_price": 1},
        base={"org_id": org_id, "status": "offered"}, path="project_id", value=project_id, limit=200)
    additional_offered = sum(m.get("ai_estimated_price") or 0 for m in additional)

    # NET basis (без ДДС) for management P&L / margin — Р89: приход = получено
    total_revenue = round(_rec["received_net"], 2)

    # ── c. LABOR COST — LAB-R96 step 3 (Р100: P&L = ведомост) ──────
    # READS FROM: labor_cost_reader — the APPROVED labor lines of both stored formats, costed
    # with the pay run's formula (calc_earned). work_sessions written by an approval are a
    # derived record and are NOT added (no double count). Old clock sessions (Р101) still
    # count as today, as their own visible component "часовник (стар)" (labor_components).
    from app.services.labor_cost_reader import project_labor
    _lab = await project_labor(org_id, project_id)
    _lt = _lab["totals"]
    labor_cost = round(_lt["cost"] + _lt["clock"]["cost"], 2)
    labor_hours = round(_lt["hours"] + _lt["clock"]["hours"], 2)
    overtime_cost = round(_lt["overtime_cost"] + _lt["clock"]["overtime_cost"], 2)
    labor_components = {
        "approved_lines": {"hours": _lt["hours"], "cost": _lt["cost"],
                           "normal_hours": _lt["normal_hours"], "overtime_hours": _lt["overtime_hours"],
                           "unpaid_cost": _lt["unpaid_cost"], "paid_cost": _lt["paid_cost"]},
        "clock_legacy": _lt["clock"],
        "downtime": _lt["downtime"],            # PR 4 / Р151 (FLOW-019): inside approved_lines
        "by_state": _lt["by_state"],            # Р102: reported (forecast) / approved / batched / paid
        "forecast_cost": _lt["forecast_cost"],  # reported, not approved — NOT in labor_cost
        "source": "labor_cost_reader",
    }

    # ── d. MATERIAL COST ───────────────────────────────────────────
    # 5C-C25 / FG-17 — ONE source: the shared helper
    # (app/services/canonical_material_cost.project_material_cost). It
    # already sums Path A (canonical: cost at acceptance, Р17; pre-cutover
    # legacy issues, Р13) and Path B (invoice lines allocated to the project)
    # as separate lots. The old `max(invoice, warehouse)` is gone: it made
    # the P&L disagree with every other report (FG-17: 100 vs 50).
    from app.services.canonical_material_cost import project_warehouse_material_cost
    wh = await project_warehouse_material_cost(tenant, org_id, project_id)
    material_cost_invoices = wh["invoice_cost"]
    material_total = wh["material_cost"]

    # Input VAT on the supplier invoice lines allocated to the project (VAT
    # only — the cost of those lines is inside the helper's total). 5C-C26
    # Addendum B: selected by the same allocation rule as Path B
    # (allocations[] share; deprecated single allocation as a fallback).
    from app.services.canonical_material_cost import project_input_vat
    input_vat = await project_input_vat(tenant, org_id, project_id)

    # 5C-C21 F-12 (Р10) — „фира" is part of the total and is shown as its own
    # line: material_cost + material_waste_cost == the helper's total.
    material_waste_cost = round(wh.get("waste_cost", 0.0) or 0.0, 2)
    material_cost = round(material_total - material_waste_cost, 2)

    # ── e. SUBCONTRACTOR COST ──────────────────────────────────────
    # SUB-ADV-01-A (FG-115, FLOW-006): an advance is cash, not cost — the cost is recognised
    # when the advance is deducted on an act (ordinary payments + advance deducted).
    from app.services.subcontract_cost import subcontractor_cost_recognized
    subcontractor_cost = await subcontractor_cost_recognized(tenant, org_id, project_id)
    # FIX-PNL-01 (PARI-03 / SKLAD-03): a subcontractor's invoice line (cost_category
    # Subcontract) is no longer material; it is the subcontract cost only when the
    # project has no subcontractor package (one rule, subcontract_invoice_fallback).
    from app.services.subcontract_cost import subcontract_invoice_fallback
    _sub_inv = await subcontract_invoice_fallback(tenant, org_id, project_id, mat=wh)
    subcontractor_cost = round(subcontractor_cost + _sub_inv["counted"], 2)

    # Contract payments (external workers)
    contract_docs = await org_batch.find_eq(
        tenant, "contract_payments", {"org_id": org_id, "site_id": project_id}, {"_id": 0, "tranches": 1},
        base={"org_id": org_id}, path="site_id", value=project_id, limit=200)
    contract_cost = 0
    for cd in contract_docs:
        for tr in cd.get("tranches", []):
            if tr.get("status") == "paid":
                contract_cost += tr.get("amount", 0)
    contract_cost = round(contract_cost, 2)

    # ── f. OVERHEAD ────────────────────────────────────────────────
    # OH74-03: the published (current) version of each period — never 0, never both
    # FG-127: the ONE project-overhead helper every reader uses (same legacy fallback, label)
    from app.services.overhead_lifecycle import project_overhead_current, recalculating_fields
    _oh = await project_overhead_current(tenant, project_id)
    allocs = _oh["rows"]
    overhead = _oh["amount"]
    # R38: the old allocation still counts while its period is recomputed — say so
    overhead_recalculating = any(a.get("recalculating") for a in allocs)

    # ── f2. OTHER — documentless cash expenses booked straight to the project ──
    other_docs = await org_batch.find_eq(  # PAY-01: a reversed pair counts 0
        tenant, "finance_payments",
        active_payments({"org_id": org_id, "project_id": project_id, "direction": "Outflow", "category": "Други"}),
        {"_id": 0, "id": 1, "amount": 1},
        base=active_payments({"org_id": org_id, "direction": "Outflow", "category": "Други"}),
        path="project_id", value=project_id, limit=500)
    # FIX-PNL-01 (PARI-04; CLAUDE.md §7, FLOW-006): „Други" is the DOCUMENTLESS cash
    # expense. The part of it allocated (active allocation) to an officially entered
    # supplier invoice is the payment of that invoice; its cost is the invoice's own
    # (Path B / its allocation, Р99), so it is not counted a second time here.
    other_allocated = await _other_paid_on_supplier_invoices(
        tenant, org_id, [p.get("id") for p in other_docs if p.get("id")])
    other_cost = round(sum(max(0.0, float(p.get("amount", 0) or 0)
                               - other_allocated.get(p.get("id"), 0.0))
                           for p in other_docs), 2)
    other_cost_on_invoices = round(sum(other_allocated.values()), 2)

    # ── g. TOTALS ──────────────────────────────────────────────────
    total_expense = round(labor_cost + material_cost + material_waste_cost + subcontractor_cost + contract_cost + overhead + other_cost, 2)
    gross_profit = round(total_revenue - total_expense, 2)
    margin_pct = round(gross_profit / total_revenue * 100, 1) if total_revenue > 0 else 0
    budget_vs_actual = round(total_budget - total_expense, 2)
    vat_payable = round(output_vat - input_vat, 2)  # ДДС за внасяне = изходящ − входящ

    status = "profitable" if gross_profit > 0 else ("break_even" if gross_profit == 0 else "loss")

    return {
        "project_id": project_id,
        "budget": {
            "offer_total": round(offer_total, 2),
            "labor_budget": round(labor_budget, 2),
            "materials_budget": round(materials_budget, 2),
            "total_budget": round(total_budget, 2),
        },
        "revenue": {
            "invoiced_total": round(invoiced_total, 2),
            "invoiced_net": round(invoiced_net, 2),
            "paid_total": round(paid_total, 2),
            "acts_total": round(acts_total, 2),
            "additional_offered": round(additional_offered, 2),
            "total_revenue": round(total_revenue, 2),
            # FIX-PNL-02 (Р86 / Р89): приход = получено; фактурирано is its own column
            "received_net": _rec["received_net"],
            "received_gross": _rec["received_gross"],
            "awaiting_payment_net": _rec["awaiting_payment_net"],
            "awaiting_payment_gross": _rec["awaiting_payment_gross"],
            "advance_net": _rec["advance_net"],
            # FIX-INV-01 (FLOW-008 §Аванси): получен / прихванат / неприхванат аванс (с ДДС)
            "advance_received_gross": _rec["advance_received_gross"],
            "advance_offset_gross": _rec["advance_offset_gross"],
            "advance_unoffset_gross": _rec["advance_unoffset_gross"],
            "refunded_net": _rec["refunded_net"],
            "revenue_basis": _rec["revenue_basis"],
            "revenue_label": REVENUE_LABEL,
        },
        "vat": {
            "output_vat": round(output_vat, 2),
            "input_vat": round(input_vat, 2),
            "vat_payable": vat_payable,
        },
        "expense": {
            "labor_cost": labor_cost,
            "labor_hours": labor_hours,
            "overtime_cost": overtime_cost,
            "labor_components": labor_components,      # LAB-R96 step 3
            "material_cost": material_cost,
            "material_waste_cost": material_waste_cost,   # „фира" (5C-C21 F-12)
            "subcontractor_cost": subcontractor_cost,
            "contract_cost": contract_cost,
            "overhead": overhead,
            **recalculating_fields(overhead_recalculating),  # FG-127: same fields everywhere
            "other_cost": other_cost,
            # FIX-PNL-01 (PARI-04): „Други" paid on a supplier invoice — counted by the invoice
            "other_cost_on_invoices": other_cost_on_invoices,
            # FIX-PNL-01 (PARI-03): subcontractor invoice lines kept out of material;
            # counted in subcontractor_cost only without a subcontractor package
            "subcontract_invoice_cost": _sub_inv["counted"],
            "subcontract_invoice_excluded": _sub_inv["excluded"],
            "subcontract_invoice_rule": _sub_inv["rule"],
            "total_expense": total_expense,
        },
        # 5C-C20 F-9 — where expense.material_cost came from (read-only provenance).
        "warehouse_cost_basis": {
            "warehouse": wh["source"],
            "warehouse_material_cost": material_total,
            "invoice_cost": material_cost_invoices,
            # 5C-C25 (Р17 / FG-17) — no max(): one helper total.
            "cost_rule": wh["cost_rule"],
            "accepted_cost": wh["accepted_cost"],
            "returned_cost": wh["returned_cost"],
            "invoice_linked_excluded_cost": wh["invoice_linked_excluded_cost"],
            "allocated_cost": wh["allocated_cost"],
            "unallocated_cost": wh["unallocated_cost"],
            "legacy_excluded_cost": wh["legacy_excluded_cost"],
            "consumed_qty": wh["consumed_qty"],
            "waste_cost": material_waste_cost,
            "waste_qty": wh.get("waste_qty", 0.0),
            "partial_cost_data": wh["partial_cost_data"],
            # 5C-C22 / Р13 — the cutover split behind the warehouse figure.
            "canonical_cost": wh["canonical_cost"],
            "legacy_cost": wh["legacy_cost"],
            "legacy_undated_cost": wh["legacy_undated_cost"],
            "cutover_at": wh["cutover_at"],
            "cutover_source": wh["cutover_source"],
        },
        "profit": {
            "gross_profit": gross_profit,
            "margin_pct": margin_pct,
            "budget_vs_actual": budget_vs_actual,
            "status": status,
        },
    }


async def compute_pnl_trend(org_id: str, project_id: str, months: int = 6) -> list:
    """Monthly P&L trend for the last N months."""
    tenant = TenantData.for_resolved_org(db, org_id)
    from datetime import datetime, timezone, timedelta

    now = datetime.now(timezone.utc)
    trend = []
    from app.services.revenue_documents import received_revenue
    rec = await received_revenue(tenant, org_id, [project_id])

    for i in range(months - 1, -1, -1):
        dt = now - timedelta(days=30 * i)
        m_start = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if m_start.month == 12:
            m_end = m_start.replace(year=m_start.year + 1, month=1)
        else:
            m_end = m_start.replace(month=m_start.month + 1)

        ms = m_start.isoformat()
        me = m_end.isoformat()
        label = m_start.strftime("%Y-%m")

        # FIX-PNL-02 (PARI-08; Р89): the month's revenue is the money RECEIVED in it
        # (payment date, FLOW-006 ledger, без ДДС); "фактурирано" by issue month apart
        revenue = round(rec["received_by_month_net"].get(label, 0.0), 2)
        invoiced = round(rec["invoiced_by_month_net"].get(label, 0.0), 2)

        # Expense — labor of this month (LAB-R96 step 3: approved lines by day + the old
        # clock component; approval sessions are not added)
        from app.services.labor_cost_reader import clock_sessions, labor_lines, summarize
        _lines = await labor_lines(org_id, project_id=project_id, date_from=ms[:10],
                                   date_to=(m_end - timedelta(days=1)).strftime("%Y-%m-%d"))
        _clock = await clock_sessions(org_id, project_id=project_id, started_from=ms, started_before=me)
        _t = summarize(_lines, _clock)
        expense = round(_t["cost"] + _t["clock"]["cost"], 2)

        profit = round(revenue - expense, 2)
        trend.append({"month": label, "revenue": revenue, "invoiced": invoiced,
                      "expense": expense, "profit": profit})

    return trend
