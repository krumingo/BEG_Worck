"""
Routes - Revenue Snapshot / Profit by Period / Procurement Risk.
Phase 1: Revenue snapshot at acceptance
Phase 2: Profit by period
Phase 3: Collected cash vs earned profit
Phase 4: Low stock / delayed procurement alerts
Phase 5: Procurement risk integration
"""
from fastapi import APIRouter, Depends, HTTPException
from typing import Optional
from datetime import datetime, timezone
import uuid

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import require_finance_read
from app.deps.modules import require_m2
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Revenue Snapshot / Profit Period / Procurement"])

DEFAULT_PROCUREMENT_LEAD_DAYS = 14


# ═══════════════════════════════════════════════════════════════════
# PHASE 1 — REVENUE SNAPSHOT AT ACCEPTANCE
# ═══════════════════════════════════════════════════════════════════

@router.post("/revenue-snapshots/from-offer/{offer_id}", status_code=201)
async def create_revenue_snapshot(
    offer_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.revenue_snapshot_from_offer.execute", module="M2", resource_type="revenue_snapshot_from_offer")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(require_m2)):
    """Create a frozen revenue snapshot from an accepted offer"""
    tenant = _tenant(user)
    org_id = user["org_id"]
    offer = await tenant.offers.find_one({"id": offer_id, "org_id": org_id})
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")

    # Prevent duplicate snapshots for same offer version
    existing = await tenant.revenue_snapshots.find_one(
        {"org_id": org_id, "offer_id": offer_id, "version": offer.get("version", 1)})
    if existing:
        raise HTTPException(status_code=400, detail="Snapshot already exists for this offer version")

    now = datetime.now(timezone.utc).isoformat()
    line_snapshot = []
    for ol in offer.get("lines", []):
        mat = ol.get("material_unit_cost", 0)
        lab = ol.get("labor_unit_cost", 0)
        qty = ol.get("qty", 0)
        line_snapshot.append({
            "offer_line_id": ol.get("id"),
            "activity_name": ol.get("activity_name", ""),
            "unit": ol.get("unit", ""),
            "qty": qty,
            "material_unit_cost": mat,
            "labor_unit_cost": lab,
            "sale_unit_price": round(mat + lab, 2),
            "line_total": round(qty * (mat + lab), 2),
        })

    snapshot = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "project_id": offer["project_id"],
        "offer_id": offer_id,
        "offer_no": offer.get("offer_no", ""),
        "offer_type": offer.get("offer_type", "main"),
        "version": offer.get("version", 1),
        "accepted_at": offer.get("accepted_at") or now,
        "currency": offer.get("currency", "EUR"),
        "subtotal": offer.get("subtotal", 0),
        "vat_amount": offer.get("vat_amount", 0),
        "total_contract_value": offer.get("total", 0),
        "lines": line_snapshot,
        "line_count": len(line_snapshot),
        "frozen_at": now,
        "frozen_by": user["id"],
    }
    await tenant.revenue_snapshots.insert_one(snapshot)
    return {k: v for k, v in snapshot.items() if k != "_id"}


@router.get("/revenue-snapshots")
async def list_revenue_snapshots(
    _sec02: dict = Depends(require_finance_read(
        "finance.revenue_snapshot.read", module="M2", resource_type="revenue_snapshot")),  # SEC-02 (R20-1): before any read
    project_id: Optional[str] = None, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    q = {"org_id": user["org_id"]}
    if project_id: q["project_id"] = project_id
    return await tenant.revenue_snapshots.find(q, {"_id": 0}).sort("frozen_at", -1).to_list(100)


@router.get("/revenue-snapshots/{snapshot_id}")
async def get_revenue_snapshot(
    snapshot_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.revenue_snapshot_detail.read", module="M2", resource_type="revenue_snapshot_detail")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    s = await tenant.revenue_snapshots.find_one({"id": snapshot_id, "org_id": user["org_id"]}, {"_id": 0})
    if not s:
        raise HTTPException(status_code=404, detail="Snapshot not found")
    return s


# ═══════════════════════════════════════════════════════════════════
# PHASE 2 — PROFIT BY PERIOD
# ═══════════════════════════════════════════════════════════════════

@router.get("/profit-by-period/{project_id}")
async def get_profit_by_period(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_profit_by_period.read", module="M2", resource_type="project_profit_by_period")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(require_m2)):
    """Monthly profit breakdown for a project"""
    tenant = _tenant(user)
    org_id = user["org_id"]

    # Earned revenue by month (from client acts)
    acts = await tenant.client_acts.find(
        {"org_id": org_id, "project_id": project_id, "status": "Accepted"},
        {"_id": 0, "act_date": 1, "subtotal": 1}
    ).to_list(200)

    # FIX-PNL-02 (PARI-08; Р86, Р89, Р90): "фактурирано" by ISSUE month (finals − credit
    # notes, no proforma) and "получено" by PAYMENT month (FLOW-006 ledger, без ДДС) — the
    # one shared rule. The month's revenue is only what was received in it: an act (earned)
    # or an invoice (billed) in another month is shown there, never as that month's revenue.
    from app.services.revenue_documents import (received_revenue, REVENUE_LABEL,
                                                INVOICED_LABEL, RECEIVED_LABEL)
    _rec = await received_revenue(tenant, org_id, [project_id])

    # Labor by month — LAB-R96 step 3b (Р100: the same approved lines as the P&L, the pay run
    # and „Приходи/разходи"; one formula). labor_entries ("ръчни редове", Р96) are no longer
    # labor cost — shown per month in manual_entries_not_counted. Old clock sessions were
    # never counted here and still are not (Р101) — shown as clock_legacy, not counted.
    from app.services.labor_cost_reader import (labor_lines, manual_entries, clock_sessions,
                                                summarize)
    labor = await labor_lines(org_id, project_id=project_id, include_reported=False)
    manual = await manual_entries(org_id, project_id=project_id)
    clock_t = summarize([], await clock_sessions(org_id, project_id=project_id))["clock"]

    # Material by month — 5C-C22: the ONE shared helper (canonical
    # consumption + „фира" + legacy issues dated before the tenant cutover,
    # Р13), split by the month of each counted cost line.
    from app.services.canonical_material_cost import (
        project_material_cost, cost_by_period, cost_basis)
    mat_cost = await project_material_cost(tenant, org_id, project_id)
    mat_by_period = cost_by_period(mat_cost)

    # Subcontract by month (from acts)
    sub_acts = await tenant.subcontractor_acts.find(
        {"org_id": org_id, "project_id": project_id, "status": "confirmed"},
        {"_id": 0, "act_date": 1, "certified_total": 1}
    ).to_list(None)

    # Overhead by month
    # FG-89: the project's current OH-01 allocation; its month is its snapshot's period
    from app.services.overhead_lifecycle import project_overhead_current
    oh_allocs = [{"period": (r.get("period_start") or "")[:7],
                  "allocated_amount": r.get("allocated_amount", 0),
                  "recalculating": bool(r.get("recalculating"))}
                 for r in (await project_overhead_current(tenant, project_id))["rows"]]

    # Aggregate by period
    periods = {}

    def ensure_period(pk):
        if pk not in periods:
            periods[pk] = {"period": pk, "earned": 0, "billed": 0, "collected": 0,
                          "material": 0, "labor": 0, "labor_hours": 0,
                          "subcontract": 0, "overhead": 0,
                          "gross_profit": None, "net_profit": None}

    for a in acts:
        pk = (a.get("act_date") or "")[:7]
        if pk: ensure_period(pk); periods[pk]["earned"] += a.get("subtotal", 0)

    for pk, amount in _rec["invoiced_by_month_net"].items():
        if pk:
            ensure_period(pk)
            periods[pk]["billed"] += amount
    for pk, amount in _rec["received_by_month_net"].items():
        if pk:
            ensure_period(pk)
            periods[pk]["collected"] += amount

    for ln in labor:
        pk = (ln.get("date") or "")[:7]
        if pk:
            ensure_period(pk)
            periods[pk]["labor"] += ln["cost"]
            periods[pk]["labor_hours"] += ln["hours"]
            if ln["state"] == "paid":
                periods[pk]["labor_paid"] = periods[pk].get("labor_paid", 0) + ln["cost"]
            else:
                periods[pk]["labor_unpaid"] = periods[pk].get("labor_unpaid", 0) + ln["cost"]
    for le in manual["rows"]:
        pk = (le.get("date") or "")[:7]
        if pk:
            ensure_period(pk)
            m = periods[pk].setdefault("manual_entries_not_counted",
                                       {"counted": False, "hours": 0.0, "cost": 0.0})
            m["hours"] = round(m["hours"] + float(le.get("hours") or 0), 2)
            m["cost"] = round(m["cost"] + float(le.get("labor_cost") or 0), 2)

    # 5C-C23 F-14: ``material`` = consumption (+ pre-cutover legacy) and
    # ``waste`` = „фира", the same meaning as in every other report; the
    # period cost counts both once (material + waste = material total).
    for pk, mp in mat_by_period.items():
        if pk:
            ensure_period(pk)
            periods[pk]["material"] += mp["material"]
            periods[pk]["waste"] = periods[pk].get("waste", 0) + mp["waste"]

    for sa in sub_acts:
        pk = (sa.get("act_date") or "")[:7]
        if pk:
            ensure_period(pk)
            periods[pk]["subcontract"] += sa.get("certified_total", 0)

    # FIX-PNL-01 (PARI-03 / SKLAD-03): a subcontractor's invoice line left the material
    # periods; without a subcontractor package it is the subcontract cost of its month.
    from app.services.subcontract_cost import subcontract_invoice_fallback
    _sub_inv = await subcontract_invoice_fallback(tenant, org_id, project_id, mat=mat_cost)
    for ln in _sub_inv["lines"]:
        pk = ln.get("period")
        if pk:
            ensure_period(pk)
            periods[pk]["subcontract"] += ln.get("value") or 0

    for oh in oh_allocs:
        pk = oh.get("period", "")
        if pk:
            ensure_period(pk)
            periods[pk]["overhead"] += oh.get("allocated_amount", 0)
            periods[pk]["overhead_recalculating"] = (periods[pk].get("overhead_recalculating")
                                                     or oh["recalculating"])

    # Calculate profits per period
    for pk, p in periods.items():
        p["waste"] = p.get("waste", 0)
        p["labor_paid"] = round(p.get("labor_paid", 0), 2)        # LAB-R96 step 3b (Р102)
        p["labor_unpaid"] = round(p.get("labor_unpaid", 0), 2)
        for k in ["earned", "billed", "collected", "material", "waste", "labor", "subcontract", "overhead", "labor_hours"]:
            p[k] = round(p[k], 2) if k != "labor_hours" else round(p[k], 1)
        p["material_total"] = round(p["material"] + p["waste"], 2)
        gross_cost = p["material"] + p["waste"] + p["labor"] + p["subcontract"]
        p["gross_cost"] = round(gross_cost, 2)
        p["total_cost"] = round(gross_cost + p["overhead"], 2)
        # FG-116 (R38): the same two fields as every other overhead reader, per month
        from app.services.overhead_lifecycle import recalculating_fields
        p.update(recalculating_fields(p.get("overhead_recalculating", False)))
        # FIX-PNL-02 (PARI-08, Р89): the revenue of the month = received in it (once);
        # "earned" (актувано) and "billed" (фактурирано) are their own columns
        rev = p["collected"]
        p["revenue"] = rev
        p["gross_profit"] = round(rev - gross_cost, 2)
        p["net_profit"] = round(rev - p["total_cost"], 2)

    result = sorted(periods.values(), key=lambda x: x["period"], reverse=True)
    undated = mat_by_period.get(None) or {}
    return {"project_id": project_id, "currency": "EUR", "periods": result,
            # FIX-PNL-02 (Р89): what each column means
            "revenue_basis": _rec["revenue_basis"],
            "labels": {"revenue": REVENUE_LABEL, "earned": "Актувано (без ДДС)",
                       "billed": INVOICED_LABEL, "collected": RECEIVED_LABEL},
            "awaiting_payment": _rec["awaiting_payment_net"],
            # 5C-C23 F-14 — Σ periods.material + material_undated ==
            # consumption_cost, Σ periods.waste + waste_undated == waste_cost,
            # and the two together == the project material total every other
            # report shows (material_cost_basis.total_cost).
            "material_undated": undated.get("material", 0.0),
            "waste_undated": undated.get("waste", 0.0),
            "material_cost_basis": cost_basis(mat_cost),
            # LAB-R96 step 3b: labor = the approved labor lines (labor_cost_reader)
            "labor_source": "labor_cost_reader",
            "clock_legacy": dict(clock_t, counted=False),
            "manual_entries_not_counted": ({k: manual[k] for k in ("counted", "entries", "hours", "cost")}
                                           if manual["entries"] else None)}


# ═══════════════════════════════════════════════════════════════════
# PHASE 3 — COLLECTED CASH VS EARNED PROFIT
# ═══════════════════════════════════════════════════════════════════

@router.get("/cash-vs-earned/{project_id}")
async def get_cash_vs_earned(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_cash_vs_earned.read", module="M2", resource_type="project_cash_vs_earned")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(require_m2)):
    """Cash collected vs earned revenue + gap analysis"""
    tenant = _tenant(user)
    org_id = user["org_id"]

    # Earned
    acts = await tenant.client_acts.find(
        {"org_id": org_id, "project_id": project_id, "status": "Accepted"},
        {"_id": 0, "subtotal": 1}
    ).to_list(200)
    earned = sum(a.get("subtotal", 0) for a in acts)

    # FIX-PNL-02 (Р89, Р90): "фактурирано" = finals − credit notes, no proforma; "получено"
    # = the money received (FLOW-006 ledger), без ДДС for the comparison with "заработено"
    # (acts, без ДДС); the cash (с ДДС) stays the cash position.
    from app.services.revenue_documents import received_revenue, INVOICED_LABEL, RECEIVED_LABEL
    _rec = await received_revenue(tenant, org_id, [project_id])
    billed = _rec["invoiced_net"]
    collected = _rec["received_net"]
    collected_cash = _rec["received_gross"]

    # Costs paid (outflows) — PR 3: the ONE subcontractor cash-out reader, so a
    # partly reversed advance (PR 2, Р131) counts its ``kept_amount`` here too, as in
    # /financial-results (1000 given, 600 back → 400 paid; a full reversal → 0).
    from app.services.subcontract_cost import subcontractor_cash_out
    costs_paid = await subcontractor_cash_out(tenant, org_id, project_id)

    collected_vs_earned = round(collected - earned, 2) if earned > 0 else None
    collected_vs_billed = round(collected - billed, 2) if billed > 0 else None
    cash_position = round(collected_cash - costs_paid, 2)

    return {
        "project_id": project_id,
        "currency": "EUR",
        "earned_revenue": round(earned, 2),
        "billed_revenue": round(billed, 2),
        "collected_cash": round(collected_cash, 2),          # с ДДС (money)
        "received_revenue": round(collected, 2),             # без ДДС — приход (Р89)
        "awaiting_payment": _rec["awaiting_payment_net"],    # фактурирано, чака плащане (Р86)
        "costs_paid_cash": round(costs_paid, 2),
        "cash_position": cash_position,
        "gaps": {
            "collected_vs_earned": collected_vs_earned,
            "collected_vs_billed": collected_vs_billed,
            "earned_vs_billed": round(earned - billed, 2) if earned > 0 else None,
        },
        "collection_percent": round(collected / billed * 100, 1) if billed > 0 else None,
        "basis_labels": {
            "earned": "client_acts_accepted",
            "billed": "invoices_issued",
            "collected": "payment_ledger_received_net",
            "billed_label": INVOICED_LABEL,
            "collected_label": RECEIVED_LABEL,
            "costs_paid": "subcontractor_payments",
        },
    }


# ═══════════════════════════════════════════════════════════════════
# PHASE 4 — LOW STOCK / DELAYED PROCUREMENT ALERTS
# ═══════════════════════════════════════════════════════════════════

@router.get("/procurement-alerts/{project_id}")
async def get_procurement_alerts(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_procurement_alert.read", module="M2", resource_type="project_procurement_alert")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(require_m2)):
    """Procurement risk alerts based on planned vs requested vs purchased vs issued"""
    tenant = _tenant(user)
    org_id = user["org_id"]
    alerts = []

    # Load planned materials
    planned = await tenant.planned_materials.find(
        {"org_id": org_id, "project_id": project_id, "status": "active"},
        {"_id": 0}
    ).to_list(500)

    if not planned:
        return {"project_id": project_id, "alerts": [], "total": 0,
                "metrics_available": {"planned_materials": False}}

    # Load request coverage
    requests = await tenant.material_requests.find(
        {"org_id": org_id, "project_id": project_id, "status": {"$ne": "cancelled"}},
        {"_id": 0, "lines": 1}
    ).to_list(100)
    requested_by_name = {}
    for req in requests:
        for rl in req.get("lines", []):
            name = rl.get("material_name", "")
            requested_by_name[name] = requested_by_name.get(name, 0) + float(rl.get("qty_requested", 0))

    # Load purchases
    sinvs = await tenant.supplier_invoices.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "lines": 1, "status": 1}
    ).to_list(100)
    purchased_by_name = {}
    for si in sinvs:
        for sl in si.get("lines", []):
            name = sl.get("material_name", "")
            purchased_by_name[name] = purchased_by_name.get(name, 0) + float(sl.get("qty", 0))

    # Load warehouse issues
    issues = await tenant.warehouse_transactions.find(
        {"org_id": org_id, "project_id": project_id, "type": "issue"},
        {"_id": 0, "lines": 1}
    ).to_list(None)
    issued_by_name = {}
    for wt in issues:
        for wl in wt.get("lines", []):
            name = wl.get("material_name", "")
            issued_by_name[name] = issued_by_name.get(name, 0) + float(wl.get("qty_issued", 0))
    # WH-FIX-01 (FG-190 / FG-202): canonical issues (accepted on / delivered
    # into the project, Р17) joined to each planned row by its ITEM_ID.
    from app.services.canonical_material_cost import canonical_qty, canonical_trail_index
    canon = await canonical_trail_index(tenant, org_id, project_id)

    for pm in planned:
        name = pm.get("material_name", "")
        planned_qty = pm.get("planned_qty_with_waste", pm.get("planned_qty", 0))
        if planned_qty <= 0:
            continue

        req_qty = requested_by_name.get(name, 0)
        pur_qty = purchased_by_name.get(name, 0)
        iss_qty = issued_by_name.get(name, 0) + canonical_qty(
            canon, pm.get("item_id"), name, "issued_to_project")

        # Not requested
        if req_qty == 0:
            alerts.append({
                "type": "not_requested",
                "severity": "warning",
                "material_name": name,
                "planned_qty": planned_qty,
                "message": f"{name}: планирано {planned_qty} {pm.get('unit','')}, не е заявено",
            })
        # Requested but not purchased
        elif pur_qty == 0 and req_qty > 0:
            alerts.append({
                "type": "requested_not_purchased",
                "severity": "warning",
                "material_name": name,
                "requested_qty": round(req_qty, 2),
                "message": f"{name}: заявено {round(req_qty, 2)}, не е закупено",
            })
        # Purchased but not issued
        elif iss_qty == 0 and pur_qty > 0:
            alerts.append({
                "type": "purchased_not_issued",
                "severity": "info",
                "material_name": name,
                "purchased_qty": round(pur_qty, 2),
                "message": f"{name}: закупено {round(pur_qty, 2)}, не е отпуснато към обект",
            })
        # Under-purchased
        elif req_qty > 0 and pur_qty < req_qty * 0.8:
            shortage = round(req_qty - pur_qty, 2)
            alerts.append({
                "type": "under_purchased",
                "severity": "warning",
                "material_name": name,
                "requested_qty": round(req_qty, 2),
                "purchased_qty": round(pur_qty, 2),
                "shortage": shortage,
                "message": f"{name}: заявено {round(req_qty, 2)}, закупено {round(pur_qty, 2)} (недостиг {shortage})",
            })

    alerts.sort(key=lambda a: {"critical": 0, "warning": 1, "info": 2}.get(a["severity"], 3))

    return {
        "project_id": project_id,
        "alerts": alerts,
        "total": len(alerts),
        "summary": {
            "not_requested": sum(1 for a in alerts if a["type"] == "not_requested"),
            "not_purchased": sum(1 for a in alerts if a["type"] == "requested_not_purchased"),
            "not_issued": sum(1 for a in alerts if a["type"] == "purchased_not_issued"),
            "under_purchased": sum(1 for a in alerts if a["type"] == "under_purchased"),
        },
        "metrics_available": {"planned_materials": True},
    }


# ═══════════════════════════════════════════════════════════════════
# PHASE 5 — PROCUREMENT RISK INTEGRATION
# ═══════════════════════════════════════════════════════════════════

async def get_procurement_risk(org_id: str, project_id: str) -> dict:
    """Get procurement risk flags for integration into project risk"""
    tenant = TenantData.for_resolved_org(db, org_id)
    planned_count = await tenant.planned_materials.count_documents(
        {"org_id": org_id, "project_id": project_id, "status": "active"})

    if planned_count == 0:
        return {"available": False, "flags": [], "severity": "unknown"}

    # Count coverage gaps
    planned = await tenant.planned_materials.find(
        {"org_id": org_id, "project_id": project_id, "status": "active"},
        {"_id": 0, "material_name": 1, "planned_qty_with_waste": 1, "planned_qty": 1, "unit": 1}
    ).to_list(500)

    requests = await tenant.material_requests.find(
        {"org_id": org_id, "project_id": project_id, "status": {"$ne": "cancelled"}},
        {"_id": 0, "lines": 1}
    ).to_list(100)
    req_names = set()
    for r in requests:
        for l in r.get("lines", []):
            req_names.add(l.get("material_name", ""))

    not_requested = sum(1 for pm in planned if pm.get("material_name", "") not in req_names and (pm.get("planned_qty_with_waste", 0) or pm.get("planned_qty", 0)) > 0)

    flags = []
    if not_requested > planned_count * 0.5:
        flags.append("high_unrequested_materials")
    elif not_requested > 0:
        flags.append("some_unrequested_materials")

    severity = "warning" if "high_unrequested_materials" in flags else "info" if flags else "ok"

    return {
        "available": True,
        "planned_count": planned_count,
        "not_requested_count": not_requested,
        "flags": flags,
        "severity": severity,
    }
