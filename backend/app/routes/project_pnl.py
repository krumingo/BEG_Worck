"""
Routes - Project P&L (Profit & Loss).
"""
from fastapi import APIRouter, Depends, HTTPException
from typing import Optional

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import require_finance_read
from app.services.project_pnl import compute_project_pnl, compute_pnl_trend
from app.services.project_status_flow import FIN_CLOSED
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Project P&L"])


@router.get("/projects/{project_id}/pnl")
async def get_project_pnl(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_pnl.read", module=None, resource_type="project_pnl")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    # SEC-02 (R20-2): the finance roles read every project; the former project_team
    # check (can_access_project) only ever let a MEMBER of any role through.
    return await compute_project_pnl(user["org_id"], project_id)


@router.get("/projects/{project_id}/pnl/summary")
async def get_pnl_summary(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_pnl_summary.read", module=None, resource_type="project_pnl_summary")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    # SEC-02 (R20-2): the finance roles read every project; the former project_team
    # check (can_access_project) only ever let a MEMBER of any role through.
    pnl = await compute_project_pnl(user["org_id"], project_id)
    return {
        "project_id": project_id,
        "total_budget": pnl["budget"]["total_budget"],
        "total_revenue": pnl["revenue"]["total_revenue"],
        "total_invoiced": pnl["revenue"]["invoiced_total"],
        "total_invoiced_net": pnl["revenue"]["invoiced_net"],
        "total_received": pnl["revenue"]["paid_total"],
        # FIX-PNL-02 / FIX-INV-01: per final invoice — total − its payments − offset advance
        "awaiting_payment_gross": pnl["revenue"]["awaiting_payment_gross"],
        # FIX-INV-01 (FLOW-008 §Аванси): получен / прихванат / неприхванат аванс (с ДДС)
        "advance_received": pnl["revenue"]["advance_received_gross"],
        "advance_offset": pnl["revenue"]["advance_offset_gross"],
        "advance_unoffset": pnl["revenue"]["advance_unoffset_gross"],
        "output_vat": pnl["vat"]["output_vat"],
        "input_vat": pnl["vat"]["input_vat"],
        "vat_payable": pnl["vat"]["vat_payable"],
        "total_expense": pnl["expense"]["total_expense"],
        "material_cost": pnl["expense"]["material_cost"],
        # 5C-C21 F-12 — project write-off, its own „фира" line (in total_expense once).
        "material_waste_cost": pnl["expense"]["material_waste_cost"],
        "gross_profit": pnl["profit"]["gross_profit"],
        "margin_pct": pnl["profit"]["margin_pct"],
        "status": pnl["profit"]["status"],
    }


@router.get("/projects/{project_id}/pnl/breakdown")
async def get_pnl_breakdown(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_pnl_breakdown.read", module=None, resource_type="project_pnl_breakdown")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    # SEC-02 (R20-2): the finance roles read every project; the former project_team
    # check (can_access_project) only ever let a MEMBER of any role through.
    pnl = await compute_project_pnl(user["org_id"], project_id)
    return {"budget": pnl["budget"], "revenue": pnl["revenue"], "expense": pnl["expense"],
            "profit": pnl["profit"], "warehouse_cost_basis": pnl["warehouse_cost_basis"]}


@router.get("/projects/{project_id}/pnl/trend")
async def get_pnl_trend(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_pnl_trend.read", module=None, resource_type="project_pnl_trend")),  # SEC-02 (R20-2): before any read
    months: int = 6, user: dict = Depends(get_current_user)):
    # SEC-02 (R20-2): see get_project_pnl.
    return {"months": await compute_pnl_trend(user["org_id"], project_id, months)}


@router.get("/org/pnl-overview")
async def get_org_pnl_overview(
    include_closed: bool = False,
    _sec02: dict = Depends(require_finance_read(
        "finance.org_pnl_overview.read", module=None, resource_type="org_pnl_overview")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    """P&L overview of the organization's open projects. RC90 WP-13 (FLOW-001 P-10): the
    closed ones (Completed / FinanciallyClosed) are never dropped silently — ``closed_count``
    says how many are not in the totals and ``include_closed=true`` adds them."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    closed = ["Completed", FIN_CLOSED]
    closed_count = await tenant.projects.count_documents({"org_id": org_id, "status": {"$in": closed}})
    projects = await tenant.projects.find(
        {"org_id": org_id, "status": {"$in": ["Active", "Draft", "Paused"] + (closed if include_closed else [])}},
        {"_id": 0, "id": 1, "name": 1, "code": 1, "status": 1},
    ).to_list(None)

    results = []
    totals = {"budget": 0, "revenue": 0, "expense": 0, "profit": 0}

    from app.services import org_batch       # fix-r4-03: company-wide reads, once per request
    async with org_batch.org_batch(org_id):
        pnls = [await compute_project_pnl(org_id, p["id"]) for p in projects]
    for p, pnl in zip(projects, pnls):
        entry = {
            "id": p["id"],
            "name": p["name"],
            "code": p.get("code", ""),
            "project_status": p.get("status", ""),
            "budget": pnl["budget"]["total_budget"],
            "revenue": pnl["revenue"]["total_revenue"],
            "expense": pnl["expense"]["total_expense"],
            "profit": pnl["profit"]["gross_profit"],
            "margin_pct": pnl["profit"]["margin_pct"],
            "status": pnl["profit"]["status"],
        }
        results.append(entry)
        totals["budget"] += entry["budget"]
        totals["revenue"] += entry["revenue"]
        totals["expense"] += entry["expense"]
        totals["profit"] += entry["profit"]

    totals = {k: round(v, 2) for k, v in totals.items()}
    totals["margin_pct"] = round(totals["profit"] / totals["revenue"] * 100, 1) if totals["revenue"] > 0 else 0

    return {"projects": results, "totals": totals, "include_closed": include_closed,
            "closed_count": closed_count}


# ── Aggregated PnL + Profit Attribution ──

@router.get("/projects/{project_id}/pnl/aggregated")
async def get_aggregated_pnl(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_pnl_aggregated.read", module=None, resource_type="project_pnl_aggregated")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    from app.services.pnl_aggregator import compute_aggregated_pnl
    return await compute_aggregated_pnl(user["org_id"], project_id)


@router.get("/org/pnl-attribution")
async def get_pnl_attribution(user: dict = Depends(get_current_user)):
    if user["role"] not in ["Admin", "Owner", "Accountant"]:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Admin/Owner/Accountant only")
    from app.services.pnl_aggregator import compute_org_profit_attribution
    return await compute_org_profit_attribution(user["org_id"])


# ── RC90 WP-13: the object dashboard (Р102, Р103, Р105, Р106; FLOW-008) ──

async def _project_or_404(tenant: TenantData, project_id: str) -> dict:
    project = await tenant.projects.find_one({"id": project_id}, {"_id": 0})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.get("/projects/{project_id}/object-dashboard")
async def get_object_dashboard(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.object_dashboard.read", module=None, resource_type="object_dashboard")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    """„Парични потоци“ (3 rows), invoices, labor, materials, advance, reasons „на минус“."""
    from app.services.project_dashboard import object_dashboard
    tenant = _tenant(user)
    return await object_dashboard(tenant, user["org_id"], await _project_or_404(tenant, project_id))


@router.get("/projects/{project_id}/object-dashboard/records")
async def get_object_dashboard_records(
    project_id: str,
    figure: str,
    activity: Optional[str] = None,
    _sec02: dict = Depends(require_finance_read(
        "finance.object_dashboard_records.read", module=None, resource_type="object_dashboard")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    """The records under one figure of the dashboard — their sum IS the figure."""
    from app.services.project_dashboard import object_records
    tenant = _tenant(user)
    out = await object_records(tenant, user["org_id"], await _project_or_404(tenant, project_id),
                               figure, activity)
    if out is None:
        raise HTTPException(status_code=404, detail="Няма такова число на таблото")
    return out


@router.get("/org/objects-cash")
async def get_objects_cash(
    _sec02: dict = Depends(require_finance_read(
        "finance.objects_cash.read", module=None, resource_type="objects_cash")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    """Р105: every object's three numbers, „обекти на минус“ and the comparison with the cash."""
    from app.services.project_dashboard import objects_cash
    return await objects_cash(_tenant(user), user["org_id"])


@router.get("/org/objects-cash/records")
async def get_objects_cash_records(
    kind: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.objects_cash_records.read", module=None, resource_type="objects_cash")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    """The money movements without an object, of one kind."""
    from app.services.project_dashboard import objects_cash
    return await objects_cash(_tenant(user), user["org_id"], with_records=kind)
