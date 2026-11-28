"""
Service - Project Financial Results.
Three distinct results: Cash, Operating, Fully Loaded.

Cash = money in - money out (liquidity)
Operating = earned revenue - direct costs (no overhead)
Fully Loaded = operating - allocated overhead - insurance burden (real profit)
"""
from app.db import db
from app.services.paid_labor import paid_labor_allocations_v3
from datetime import datetime as _dt, timezone as _tz
from app.services.resource_model import (
    get_resource_config, classify_worker, compute_subcontractor_burden,
    DEFAULT_INSURANCE_RATE, DEFAULT_BURDEN_WEIGHTS,
)
from app.services.resolve_hourly_rate import resolve_worker_hourly_rate
from app.tenancy.data_access import TenantData


async def compute_financial_results(org_id: str, project_id: str) -> dict:
    tenant = TenantData.for_resolved_org(db, org_id)
    config = await get_resource_config(org_id)
    insurance_rate = config.get("insurance_rate", DEFAULT_INSURANCE_RATE)
    warnings = []

    # ══════════════════════════════════════════════════════════════
    # A) CASH RESULT
    # ══════════════════════════════════════════════════════════════

    # Cash in: actual payments received
    invoices = await tenant.invoices.find(
        {"org_id": org_id, "project_id": project_id, "direction": "Issued"},  # WH81-03: revenue = Issued only (a supplier invoice is a cost, not revenue)
        {"_id": 0, "total": 1, "subtotal": 1, "paid_amount": 1, "status": 1, "kind": 1,
         "due_date": 1},
    ).to_list(500)
    cash_in = round(sum(i.get("paid_amount") or 0 for i in invoices), 2)
    # FIX-PNL-01 (PARI-05, FLOW-008 „Авансът не е печалба“, Р86): a proforma is not
    # invoiced — its final invoice is. Money received on it stays in cash_in (cash).
    from app.services.revenue_documents import invoiced_documents, received_net
    invoiced_docs = invoiced_documents(invoices)

    # Invoice breakdown: invoiced vs paid vs unpaid vs overdue
    today_str = _dt.now(_tz.utc).strftime("%Y-%m-%d")
    total_invoiced = round(sum(i.get("total", 0) for i in invoiced_docs if i.get("status") not in ["Draft", "Cancelled"]), 2)
    total_paid = cash_in
    total_unpaid = round(total_invoiced - total_paid, 2)
    total_overdue = round(sum(
        (i.get("total", 0) - (i.get("paid_amount") or 0))
        for i in invoiced_docs
        if i.get("status") not in ["Draft", "Cancelled", "Paid"]
        and (i.get("due_date") or "9999") < today_str
    ), 2)

    # Cash out: actual payments made (payroll paid + supplier paid + contract paid)
    # Payroll: sum labor_cost from approved work_sessions (reported/operational)
    sessions = await tenant.work_sessions.find(
        {"org_id": org_id, "site_id": project_id, "ended_at": {"$ne": None}, "is_flagged": {"$ne": True}},
        {"_id": 0, "labor_cost": 1, "duration_hours": 1, "hourly_rate_at_date": 1, "worker_id": 1},
    ).to_list(5000)
    reported_labor = round(sum(s.get("labor_cost", 0) for s in sessions), 2)

    # ── PAID LABOR LAYER (from v3 paid pay_runs) ──
    # Per-project paid labor, reproduced from paid pay_runs (status == "paid").
    # Only paid runs count as real paid labor (matches the old "active" filter).
    paid_allocs = await paid_labor_allocations_v3(org_id, project_id)
    paid_labor_expense = round(sum(a.get("allocated_gross_labor", 0) for a in paid_allocs), 2)
    paid_labor_hours = round(sum(a.get("allocated_hours", 0) for a in paid_allocs), 1)

    # Determine labor_expense_basis
    if paid_labor_expense > 0 and reported_labor > 0:
        labor_expense_basis = "mixed"
    elif paid_labor_expense > 0:
        labor_expense_basis = "paid"
    else:
        labor_expense_basis = "reported"

    # Cash result uses ONLY paid labor — no fallback to reported
    # reported labor is operational value, NOT cash out
    effective_cash_labor = paid_labor_expense

    # Material cost — 5C-C22: the ONE shared helper (canonical consumption
    # + „фира" + legacy issues dated before the tenant cutover, Р13). Same
    # number as the P&L warehouse figure and every other finance report.
    from app.services.canonical_material_cost import project_material_cost, cost_basis
    _mat = await project_material_cost(tenant, org_id, project_id)
    paid_materials = _mat["total_cost"]
    material_cost_basis = cost_basis(_mat)

    # Subcontractor payments
    # SUB-ADV-01-A (FG-115, FLOW-006: cash and result are not mixed): the CASH result counts
    # every subcontractor payment, advances included; the operating / fully loaded results
    # count the recognised cost (ordinary payments + advance deducted on acts).
    from app.services.subcontract_cost import (subcontractor_cash_out,
                                               subcontractor_cost_recognized)
    paid_subcontractors = await subcontractor_cash_out(tenant, org_id, project_id)
    subcontractor_cost = await subcontractor_cost_recognized(tenant, org_id, project_id)
    # FIX-PNL-01 (PARI-03 / SKLAD-03): a subcontractor's invoice line left the material
    # figure; without a subcontractor package it is the subcontract cost (one rule). In the
    # cash view it stays where it was read before (beside the material figure, which is
    # itself not a payment — PARI-07 remainder, open).
    from app.services.subcontract_cost import subcontract_invoice_fallback
    _sub_inv = await subcontract_invoice_fallback(tenant, org_id, project_id, mat=_mat)
    subcontractor_cost = round(subcontractor_cost + _sub_inv["counted"], 2)
    paid_subcontractors = round(paid_subcontractors + _sub_inv["counted"], 2)

    # Contract payments (external workers)
    contract_docs = await tenant.contract_payments.find(
        {"org_id": org_id, "site_id": project_id}, {"_id": 0, "tranches": 1}
    ).to_list(200)
    paid_contracts = 0
    for cd in contract_docs:
        for tr in cd.get("tranches", []):
            if tr.get("status") == "paid":
                paid_contracts += tr.get("amount", 0)
    paid_contracts = round(paid_contracts, 2)

    cash_out = round(effective_cash_labor + paid_materials + paid_subcontractors + paid_contracts, 2)

    # Unpaid approved labor
    unpaid_approved = round(max(0, reported_labor - paid_labor_expense), 2) if reported_labor > paid_labor_expense else 0

    cash_result = {
        "cash_in": cash_in,
        "cash_out": cash_out,
        "cash_balance": round(cash_in - cash_out, 2),
        "invoices": {
            "invoiced": total_invoiced,
            "paid": total_paid,
            "unpaid": total_unpaid,
            "overdue": total_overdue,
        },
        "breakdown": {
            "paid_labor": effective_cash_labor,
            "paid_materials": paid_materials,
            "paid_subcontractors": paid_subcontractors,
            "paid_contracts": paid_contracts,
        },
        "material_cost_basis": material_cost_basis,
    }

    # ── LABOR SUMMARY ──
    labor_summary = {
        "reported_labor_value": reported_labor,
        "paid_labor_expense": paid_labor_expense,
        "paid_labor_hours": paid_labor_hours,
        "unpaid_approved_labor": unpaid_approved,
        "labor_expense_basis": labor_expense_basis,
        "allocation_count": len(paid_allocs),
    }
    if unpaid_approved > 0:
        warnings.append(f"Одобрен, но неплатен труд: {unpaid_approved} EUR")
    if paid_labor_expense > 0 and reported_labor == 0:
        warnings.append("Има платен труд, но няма отчетен труд от work_sessions")
    if reported_labor > 0 and paid_labor_expense == 0:
        warnings.append(f"Има отчетен труд ({reported_labor} EUR), който още не е платен — не е включен в cash out")

    # ══════════════════════════════════════════════════════════════
    # B) OPERATING RESULT
    # ══════════════════════════════════════════════════════════════

    # Invoiced revenue (accrual): total of all non-draft/cancelled invoices
    invoiced_revenue = round(sum(
        (i.get("subtotal") if i.get("subtotal") is not None else i.get("total", 0)) for i in invoiced_docs
        if i.get("status") in ["Sent", "Paid", "PartiallyPaid"]
    ), 2)

    # Earned revenue (cash basis): only actual paid amounts.
    # FIX-PNL-01 (PARI-07, FLOW-006 „не смесва нетна стойност, ДДС и брутна сума“): the
    # costs of this result are without VAT, so the revenue is too — the received amount
    # without its VAT share (paid × subtotal / total of each invoice, as Р114).
    earned_revenue = round(sum(
        received_net(i) for i in invoices
        if i.get("status") in ["Sent", "Paid", "PartiallyPaid"]
    ), 2)
    earned_revenue_gross = round(sum(
        (i.get("paid_amount") or 0) for i in invoices
        if i.get("status") in ["Sent", "Paid", "PartiallyPaid"]
    ), 2)
    revenue_mode = "cash"
    if earned_revenue == 0 and invoiced_revenue > 0:
        warnings.append("Има фактурирани суми, но няма реални плащания — оперативен приход = 0")

    # Direct labor: clean labor (hours × rate) from approved sessions
    # Resolve rates for workers with 0 stored rate
    rate_cache = {}
    direct_labor = 0
    direct_labor_insurance = 0
    missing_rate_workers = []

    for s in sessions:
        wid = s.get("worker_id", "")
        hours = s.get("duration_hours", 0)
        rate = s.get("hourly_rate_at_date", 0)

        if rate == 0 and wid:
            if wid not in rate_cache:
                rate_cache[wid] = await resolve_worker_hourly_rate(wid, org_id)
            resolved = rate_cache[wid]
            rate = resolved["rate"]
            if resolved["missing_rate"]:
                missing_rate_workers.append(wid)

        clean = round(hours * rate, 2)
        ins = round(clean * insurance_rate, 2)
        direct_labor += clean
        direct_labor_insurance += ins

    direct_labor = round(direct_labor, 2)
    direct_labor_insurance = round(direct_labor_insurance, 2)

    operating_cost = round(direct_labor + paid_materials + subcontractor_cost + paid_contracts, 2)
    operating_result_val = round(earned_revenue - operating_cost, 2)
    operating_margin = round(operating_result_val / earned_revenue * 100, 1) if earned_revenue > 0 else 0

    operating_result = {
        "earned_revenue": earned_revenue,
        "earned_revenue_gross": earned_revenue_gross,   # FIX-PNL-01: с ДДС, for reference only
        "vat_basis": "net",                              # FIX-PNL-01 (PARI-07): revenue and costs без ДДС
        "invoiced_revenue": invoiced_revenue,
        "revenue_mode": revenue_mode,
        "direct_labor": direct_labor,
        "materials": paid_materials,
        "subcontractor_direct": subcontractor_cost,
        "subcontract_invoice_cost": _sub_inv["counted"],        # FIX-PNL-01 (PARI-03)
        "subcontract_invoice_excluded": _sub_inv["excluded"],
        "contract_direct": paid_contracts,
        "operating_cost": operating_cost,
        "operating_result": operating_result_val,
        "operating_margin_pct": operating_margin,
    }

    # ══════════════════════════════════════════════════════════════
    # C) FULLY LOADED RESULT
    # ══════════════════════════════════════════════════════════════

    # Insurance burden on direct labor
    insurance_burden = direct_labor_insurance

    # Overhead allocation from pools
    # OH74-03: the published (current) version of each period — never 0, never both
    # FG-127: the ONE project-overhead helper every reader uses (same legacy fallback, label)
    from app.services.overhead_lifecycle import project_overhead_current, recalculating_fields
    allocs = (await project_overhead_current(tenant, project_id))["rows"]
    overhead_by_pool = {"administration": 0, "base_warehouse": 0, "transport": 0, "general": 0}
    for a in allocs:
        pool = a.get("pool", "general")
        overhead_by_pool[pool] = overhead_by_pool.get(pool, 0) + a.get("allocated_amount", 0)
    total_overhead_alloc = round(sum(overhead_by_pool.values()), 2)

    # If no formal allocations, estimate from realtime overhead
    if total_overhead_alloc == 0:
        try:
            from app.services.overhead_realtime import compute_realtime_overhead
            from datetime import datetime, timezone
            month = datetime.now(timezone.utc).strftime("%Y-%m")
            oh_data = await compute_realtime_overhead(org_id, month)
            for bp in oh_data.get("by_project", []):
                if bp.get("project_id") == project_id:
                    total_overhead_alloc = bp.get("overhead_loaded", 0)
                    overhead_by_pool["general"] = total_overhead_alloc
                    break
        except Exception:
            pass

    # Subcontractor burden
    weights = config.get("burden_weights", DEFAULT_BURDEN_WEIGHTS)
    # FIX-PNL-01: the burden base stays the subcontract figure it was before (the invoice
    # lines that moved from material to subcontract carried no burden; no rule changed)
    sub_burden = round((subcontractor_cost - _sub_inv["counted"]) * weights.get("subcontractor_company", 0.3), 2)
    contract_burden = round(paid_contracts * weights.get("subcontractor_crew", 0.6), 2)

    fully_loaded_cost = round(
        operating_cost + insurance_burden + total_overhead_alloc + sub_burden + contract_burden, 2
    )
    fully_loaded_result_val = round(earned_revenue - fully_loaded_cost, 2)
    fully_loaded_margin = round(fully_loaded_result_val / earned_revenue * 100, 1) if earned_revenue > 0 else 0

    fully_loaded_result = {
        "operating_result": operating_result_val,
        "insurance_burden": insurance_burden,
        "overhead_allocation": total_overhead_alloc,
        # R38: the old allocation still counts while its period is recomputed
        **recalculating_fields(any(a.get("recalculating") for a in allocs)),  # FG-127
        "overhead_by_pool": {k: round(v, 2) for k, v in overhead_by_pool.items()},
        "subcontractor_burden": sub_burden,
        "contract_burden": contract_burden,
        "fully_loaded_cost": fully_loaded_cost,
        "fully_loaded_result": fully_loaded_result_val,
        "fully_loaded_margin_pct": fully_loaded_margin,
    }

    # Warnings
    if missing_rate_workers:
        unique = set(missing_rate_workers)
        warnings.append(f"{len(unique)} работник(а) без ставка — труд = 0 за тях")
    if total_overhead_alloc == 0:
        warnings.append("Няма формални overhead allocations — fully loaded може да е непълен")

    return {
        "project_id": project_id,
        "cash": cash_result,
        "operating": operating_result,
        "fully_loaded": fully_loaded_result,
        "labor": labor_summary,
        "warnings": warnings,
    }
