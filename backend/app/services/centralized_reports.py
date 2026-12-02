"""
Service - Centralized Reports Model.
Single source of truth for project views: Activities, Personnel, Finance.
One report entry → three projections.
"""
from datetime import datetime, timezone
from collections import defaultdict
from app.db import db
from app.services.budget_formula import calculate_budget_formula_sync, DEFAULT_DAILY_WAGE
from app.services.resolve_hourly_rate import resolve_worker_hourly_rate
from app.tenancy.data_access import TenantData


async def get_overhead_rate(org_id: str) -> float:
    """Get current overhead per person per day."""
    try:
        from app.services.overhead_realtime import compute_realtime_overhead
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        oh = await compute_realtime_overhead(org_id, month)
        return oh.get("overhead_per_person_day", 0)
    except Exception:
        return 0


async def build_centralized_reports(org_id: str, project_id: str, *,
                                    with_entries: bool = False) -> dict:
    """
    Build unified reports from:
    - the labor lines of the ONE reader (labor_cost_reader, LAB-R96 step 3b): reported
      (forecast, "draft") and approved lines, costed with the pay run's formula
    - the old clock sessions (Р101), counted as before and shown as their own component
    Returns: unified entries list + three projections.
    """
    tenant = TenantData.for_resolved_org(db, org_id)
    overhead_rate = await get_overhead_rate(org_id)
    overhead_hourly = round(overhead_rate / 8, 2) if overhead_rate > 0 else 0

    # ── Collect all report entries ──────────────────────────────
    # LAB-R96 step 3b (Р100 "едно четене", Р102): the labor lines of the project through the
    # ONE reader (both stored formats, the pay run's formula):
    #   * reported (Submitted, not approved) → approval_status "draft" — the FORECAST (Р102),
    #     shown in draft_* and never in the finance totals (as before);
    #   * approved (approved_unpaid / batched / paid) → approval_status "approved";
    #   * the OLD clock sessions (Р101, not written by an approval, unflagged) → "approved"
    #     as before, flagged ``clock_legacy`` and shown as their own component.
    # The approval work_sessions are the same approved lines — no longer read (no double
    # count). A Draft line (not yet submitted) is not reported labor and is not shown.
    from app.services.labor_cost_reader import CLOCK_LABEL, clock_sessions, labor_lines
    entries = []
    rate_cache = {}

    async def _rate(wid):
        if wid not in rate_cache:
            rate_cache[wid] = await resolve_worker_hourly_rate(wid, org_id)
        return rate_cache[wid]

    for ln in await labor_lines(org_id, project_id=project_id):
        wid = ln["worker_id"]
        hours = ln["hours"]
        resolved = await _rate(wid) if wid else {"missing_rate": True, "source": "none"}
        clean = ln["cost"]
        oh_amount = round(hours * overhead_hourly, 2)
        approved = ln["state"] != "reported"
        entries.append({
            "id": ln["line_id"],
            "worker_id": wid,
            "worker_name": ln["worker_name"],
            "project_id": project_id,
            "report_date": ln["date"],
            "smr_type": ln["activity"],
            "hours": round(hours, 2),
            "hourly_rate": round(clean / hours, 2) if hours > 0 else 0,
            "approval_status": "approved" if approved else "draft",
            "labor_state": ln["state"],                      # Р102
            "amount_clean_labor": clean,
            "amount_overhead": oh_amount,
            "amount_labor_with_overhead": round(clean + oh_amount, 2),
            "slip_number": ln.get("slip_number"),
            "created_by": ln.get("submitted_by"),
            "approved_by": ln.get("approved_by") if approved else None,
            "payroll_ready": ln["state"] in ("approved_unpaid", "batched", "paid"),
            "source": "labor_cost_reader",
            "clock_legacy": False,
            "missing_rate": bool(resolved["missing_rate"]) or (hours > 0 and clean == 0),
            "rate_source": ln.get("cost_basis") or resolved["source"],
        })

    for s in await clock_sessions(org_id, project_id=project_id):
        if s["is_flagged"]:
            continue
        hours, wid = s["hours"], s["worker_id"]
        rate = float(s["hourly_rate_at_date"] or 0)
        missing_rate, rate_source = False, "work_session"
        if rate == 0 and wid:
            resolved = await _rate(wid)
            rate, missing_rate, rate_source = resolved["rate"], resolved["missing_rate"], resolved["source"]
        clean = round(hours * rate, 2) if rate > 0 else s["cost"]
        oh_amount = round(hours * overhead_hourly, 2)
        entries.append({
            "id": s["session_id"],
            "worker_id": wid,
            "worker_name": s["worker_name"],
            "project_id": project_id,
            "report_date": s["date"],
            "smr_type": s["activity"],
            "hours": round(hours, 2),
            "hourly_rate": rate,
            "approval_status": "approved",
            "labor_state": "clock_legacy",
            "amount_clean_labor": round(clean, 2),
            "amount_overhead": oh_amount,
            "amount_labor_with_overhead": round(clean + oh_amount, 2),
            "slip_number": None,
            "created_by": None,
            "approved_by": None,
            "payroll_ready": False,
            "source": "work_sessions",
            "clock_legacy": True,
            "clock_label": CLOCK_LABEL,
            "missing_rate": missing_rate,
            "rate_source": rate_source,
        })

    # ── PROJECTION 1: Activities ────────────────────────────────
    # Test/dev noise filter
    NOISE_PREFIXES = ("test_", "тест_", "dummy", "sample", "tmp_")
    def _is_noise(name):
        return name.lower().strip().startswith(NOISE_PREFIXES) if name else True

    budgets = await tenant.activity_budgets.find(
        {"org_id": org_id, "project_id": project_id}, {"_id": 0}
    ).to_list(200)

    # Extra activities from missing_smr
    extras = await tenant.missing_smr.find(
        {"org_id": org_id, "project_id": project_id,
         "status": {"$nin": ["closed", "rejected_by_client"]}},
        {"_id": 0, "smr_type": 1, "activity_type": 1, "qty": 1, "unit": 1},
    ).to_list(200)

    by_smr = defaultdict(lambda: {
        "draft_hours": 0, "approved_hours": 0,
        "draft_clean": 0, "approved_clean": 0,
        "draft_oh": 0, "approved_oh": 0,
        "has_missing_rate": False,
        "clock_hours": 0, "clock_clean": 0,
    })
    for e in entries:
        key = (e["smr_type"] or "").lower().strip()
        if not key:
            continue
        if e["approval_status"] == "draft":
            by_smr[key]["draft_hours"] += e["hours"]
            by_smr[key]["draft_clean"] += e["amount_clean_labor"]
            by_smr[key]["draft_oh"] += e["amount_overhead"]
        else:
            by_smr[key]["approved_hours"] += e["hours"]
            by_smr[key]["approved_clean"] += e["amount_clean_labor"]
            by_smr[key]["approved_oh"] += e["amount_overhead"]
            if e.get("clock_legacy"):
                by_smr[key]["clock_hours"] += e["hours"]
                by_smr[key]["clock_clean"] += e["amount_clean_labor"]
        if e.get("missing_rate"):
            by_smr[key]["has_missing_rate"] = True

    activities = []
    seen = set()
    for b in budgets:
        name = b.get("subtype") or b.get("type", "")
        if _is_noise(name):
            continue
        key = name.lower().strip()
        seen.add(key)
        lb = b.get("labor_budget", 0)
        mb = b.get("materials_budget", 0)
        planned = b.get("planned_man_hours")
        if planned is None:
            r = calculate_budget_formula_sync(lb, b.get("coefficient", 1), b.get("avg_daily_wage_at_calc") or DEFAULT_DAILY_WAGE)  # FIX-SEC-05: EUR
            planned = r["planned_man_hours"]

        smr = by_smr.get(key, by_smr.get(b.get("type", "").lower().strip(), {}))
        dh = round(smr.get("draft_hours", 0), 1)
        ah = round(smr.get("approved_hours", 0), 1)
        total_h = round(dh + ah, 1)
        burn_approved = round(ah / planned * 100, 1) if planned > 0 else 0
        burn_total = round(total_h / planned * 100, 1) if planned > 0 else 0
        status = "green" if burn_total < 80 else ("yellow" if burn_total <= 100 else "red")

        # Include BOTH draft AND approved costs
        total_clean = round(smr.get("draft_clean", 0) + smr.get("approved_clean", 0), 2)
        total_oh = round(smr.get("draft_oh", 0) + smr.get("approved_oh", 0), 2)

        activities.append({
            "category": b.get("type", ""),
            "activity_name": name,
            "unit": "m2",
            "qty": 0,
            "material_budget": round(mb, 2),
            "labor_budget": round(lb, 2),
            "total_budget": round(mb + lb, 2),
            "planned_hours": round(planned, 1),
            "draft_hours": dh,
            "approved_hours": ah,
            "total_reported_hours": total_h,
            "clean_labor_cost": total_clean,
            "labor_cost_with_overhead": round(total_clean + total_oh, 2),
            "subcontractor_price": None,
            "burn_pct_approved": burn_approved,
            "burn_pct_total": burn_total,
            "risk_status": status,
            "is_extra": False,
            "source": "budget",
            "has_missing_rate": smr.get("has_missing_rate", False),
            # LAB-R96 step 3b: the old clock part of approved_hours / clean_labor_cost (Р101)
            "clock_legacy_hours": round(smr.get("clock_hours", 0), 1),
            "clock_legacy_cost": round(smr.get("clock_clean", 0), 2),
        })

    for ex in extras:
        name = ex.get("smr_type") or ex.get("activity_type", "")
        if _is_noise(name):
            continue
        key = name.lower().strip()
        if key in seen:
            continue
        seen.add(key)
        smr = by_smr.get(key, {})
        dh = round(smr.get("draft_hours", 0), 1)
        ah = round(smr.get("approved_hours", 0), 1)
        total_clean = round(smr.get("draft_clean", 0) + smr.get("approved_clean", 0), 2)
        total_oh = round(smr.get("draft_oh", 0) + smr.get("approved_oh", 0), 2)
        activities.append({
            "category": "Допълнителни",
            "activity_name": name,
            "unit": ex.get("unit", ""),
            "qty": ex.get("qty", 0),
            "material_budget": 0, "labor_budget": 0, "total_budget": 0,
            "planned_hours": 0, "draft_hours": dh, "approved_hours": ah,
            "total_reported_hours": round(dh + ah, 1),
            "clean_labor_cost": total_clean,
            "labor_cost_with_overhead": round(total_clean + total_oh, 2),
            "subcontractor_price": None,
            "burn_pct_approved": 0, "burn_pct_total": 0,
            "risk_status": "yellow" if (dh + ah) > 0 else "green",
            "is_extra": True, "source": "missing_smr",
            "has_missing_rate": smr.get("has_missing_rate", False),
            "clock_legacy_hours": round(smr.get("clock_hours", 0), 1),
            "clock_legacy_cost": round(smr.get("clock_clean", 0), 2),
        })

    # ── PROJECTION 2: Personnel ─────────────────────────────────
    by_worker = defaultdict(lambda: {
        "draft_count": 0, "approved_count": 0,
        "clean_amount": 0, "overhead_amount": 0, "total_hours": 0,
        "missing_rate": False, "rate_source": "", "clock_amount": 0,
    })
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    today_workers = set()

    for e in entries:
        wid = e["worker_id"]
        if not wid:
            continue
        if e["approval_status"] == "draft":
            by_worker[wid]["draft_count"] += 1
        else:
            by_worker[wid]["approved_count"] += 1
        by_worker[wid]["clean_amount"] += e["amount_clean_labor"]
        if e.get("clock_legacy"):
            by_worker[wid]["clock_amount"] += e["amount_clean_labor"]
        by_worker[wid]["overhead_amount"] += e["amount_overhead"]
        by_worker[wid]["total_hours"] += e["hours"]
        by_worker[wid]["name"] = e["worker_name"]
        if e.get("missing_rate"):
            by_worker[wid]["missing_rate"] = True
        if e.get("rate_source"):
            by_worker[wid]["rate_source"] = e["rate_source"]
        if e["report_date"] == today:
            today_workers.add(wid)

    personnel = []
    for wid, w in by_worker.items():
        personnel.append({
            "worker_id": wid,
            "worker_name": w["name"],
            "today_present": wid in today_workers,
            "draft_reports_count": w["draft_count"],
            "approved_reports_count": w["approved_count"],
            "total_hours": round(w["total_hours"], 1),
            "clean_amount": round(w["clean_amount"], 2),
            "overhead_amount": round(w["overhead_amount"], 2),
            "total_amount": round(w["clean_amount"] + w["overhead_amount"], 2),
            "missing_rate": w["missing_rate"],
            "rate_source": w["rate_source"],
            "clock_legacy_amount": round(w["clock_amount"], 2),   # LAB-R96 step 3b (Р101)
        })
    personnel.sort(key=lambda x: x["total_hours"], reverse=True)

    # ── PROJECTION 3: Finance ───────────────────────────────────
    total_clean = round(sum(e["amount_clean_labor"] for e in entries if e["approval_status"] == "approved"), 2)
    total_oh = round(sum(e["amount_overhead"] for e in entries if e["approval_status"] == "approved"), 2)
    total_labor_with_oh = round(total_clean + total_oh, 2)
    # Include draft amounts as separate line for visibility
    draft_clean = round(sum(e["amount_clean_labor"] for e in entries if e["approval_status"] == "draft"), 2)
    draft_oh = round(sum(e["amount_overhead"] for e in entries if e["approval_status"] == "draft"), 2)

    # Materials — 5C-C22: the ONE shared helper (canonical consumption +
    # „фира" + legacy issues dated before the tenant cutover, Р13).
    from app.services.canonical_material_cost import project_material_cost, cost_basis
    _mat = await project_material_cost(tenant, org_id, project_id)
    total_materials = _mat["total_cost"]

    # Revenue — FIX-PNL-02 (Р86, Р89, Р90): the money received (FLOW-006 ledger), NET
    # (без ДДС) so balance/margin sit on the same basis as costs; "фактурирано" apart
    # (finals − credit notes, no proforma).
    from app.services.revenue_documents import received_revenue
    _rec = await received_revenue(tenant, org_id, [project_id])
    total_revenue = _rec["received_net"]

    # FIX-PNL-01 (PARI-03 / SKLAD-03): a subcontractor's invoice line is no longer in
    # total_materials. This projection has no subcontract bucket (it never read packages),
    # so the line stays in its total as its own figure — the total is unchanged.
    subcontract_invoice_cost = round(float(_mat.get("subcontract_invoice_cost") or 0.0), 2)
    total_expense = round(total_labor_with_oh + total_materials + subcontract_invoice_cost, 2)
    balance = round(total_revenue - total_expense, 2)
    margin = round(balance / total_revenue * 100, 1) if total_revenue > 0 else 0

    finance = {
        "total_clean_labor": total_clean,
        "total_overhead": total_oh,
        "total_labor_with_overhead": total_labor_with_oh,
        "draft_clean_labor": draft_clean,
        "draft_overhead": draft_oh,
        "total_materials": total_materials,
        "material_waste": _mat["waste_cost"],         # „фира", part of total_materials
        "subcontract_invoice_cost": subcontract_invoice_cost,  # FIX-PNL-01, not material
        "material_cost_basis": cost_basis(_mat),
        "total_expense": total_expense,
        "total_revenue": total_revenue,
        "invoiced_revenue": _rec["invoiced_net"],              # FIX-PNL-02: фактурирано
        "awaiting_payment": _rec["awaiting_payment_net"],      # фактурирано, чака плащане
        "revenue_basis": _rec["revenue_basis"],
        "balance": balance,
        "margin_pct": margin,
        "missing_rate_count": sum(1 for e in entries if e.get("missing_rate")),
        # LAB-R96 step 3b: the parts of total_clean_labor (approved lines + old clock, Р101)
        "labor_components": {
            "approved_lines": round(sum(e["amount_clean_labor"] for e in entries
                                        if e["approval_status"] == "approved"
                                        and not e.get("clock_legacy")), 2),
            "clock_legacy": {
                "label": "часовник (стар)",
                "sessions": sum(1 for e in entries if e.get("clock_legacy")),
                "hours": round(sum(e["hours"] for e in entries if e.get("clock_legacy")), 2),
                "cost": round(sum(e["amount_clean_labor"] for e in entries
                                  if e.get("clock_legacy")), 2)},
            "forecast_cost": draft_clean,          # reported, not approved — not in the totals
            "source": "labor_cost_reader",
        },
    }

    out = {
        "project_id": project_id,
        "entries_count": len(entries),
        "overhead_hourly_rate": overhead_hourly,
        "activities": activities,
        "personnel": personnel,
        "finance": finance,
    }
    if with_entries:
        # SEC-02-F (FG-74): the per-worker pay behind the "spent" figures, for the R31
        # count of paid workers (app.permissions.money_write.project_labor_workers).
        # Never part of an API response.
        out["entries"] = entries
    return out
