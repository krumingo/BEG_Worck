"""
Settings routes — per-organization configuration.

P0-2A: Adds payroll_week setting (first day of payroll week).
For construction companies that pay on Friday, work from previous Sat/Sun
must enter the current Friday payment cycle, so default first_day=6 (Saturday).
Other companies may prefer first_day=1 (Monday).
"""
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.deps.auth import get_current_user
from app.constants import FIELD_ROLES
from app.db import db
from app.services.slip_payment_state import effective_slips
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter()

ERROR_FIELD_ROLE_NO_PAY = "FIELD_ROLE_NO_PAY"


def is_field_role(user: dict) -> bool:
    """RC90 WP-01 (Р182): Worker / Technician / Driver — the portal roles without money."""
    return (user or {}).get("role") in FIELD_ROLES


# ── AuditEvent (FIX-AUD-02) ────────────────────────────────────────
# CLAUDE.md §2.8 / §14 and FLOW-040: an organization setting change records one canonical
# W0-04 AuditEvent (hash-chained ``audit_events``) through ``record_event``, written only
# AFTER the write — a refused or invalid request leaves no event. Payroll settings belong
# to FLOW-028 and who-may-act settings to FLOW-002; both are R1 (payroll / permissions).
async def _audit(user: dict, action: str, flow: str, before, after) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action=action, source_flow=flow, retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type="organization", entity_id=user["org_id"],
        scope_type="company", scope_id=user["org_id"],
        structured_diff={"before": before, "after": after},
        effective_role_assignments=[user.get("role") or ""], source_channel="api"))


class PayrollWeekSettings(BaseModel):
    """
    first_day: 0=Sunday, 1=Monday, 2=Tuesday, ..., 6=Saturday
    Matches JavaScript Date.getDay() convention.
    Default for BEG_Work: 6 (Saturday).
    """
    first_day: int = Field(ge=0, le=6)


# ── GET payroll-week settings ─────────────────────────────────────
@router.get("/settings/payroll-week")
async def get_payroll_week(user: dict = Depends(get_current_user)):
    """Return current organization's payroll week first_day. Default: 6 (Saturday)."""
    org = await _tenant(user).own_organization({"_id": 0, "payroll_week": 1})
    # FIX-UI-01: an organization that never saved the setting projects to {} (falsy) —
    # that is "not set" (→ the default below), not "not found". Only a missing
    # organization document (None) is 404.
    if org is None:
        raise HTTPException(status_code=404, detail="Organization not found")

    payroll_week = org.get("payroll_week") or {}
    return {
        "first_day": payroll_week.get("first_day", 6),  # default Saturday
        "updated_at": payroll_week.get("updated_at"),
    }


# ── PUT payroll-week settings ─────────────────────────────────────
@router.put("/settings/payroll-week")
async def update_payroll_week(
    data: PayrollWeekSettings,
    user: dict = Depends(get_current_user),
):
    """
    Update organization's payroll week first_day. Admin/Owner only.
    Stored in organizations.payroll_week.first_day.
    """
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner can change payroll week")

    before = await _tenant(user).own_organization({"_id": 0, "payroll_week": 1}) or {}
    payroll_week = {
        "first_day": data.first_day,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "updated_by": user["id"],
    }

    result = await _tenant(user).update_own_organization(
        {"$set": {"payroll_week": payroll_week}})

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Organization not found")
    await _audit(user, "settings.payroll_week.updated", "FLOW-028",
                 {"first_day": (before.get("payroll_week") or {}).get("first_day", 6)},
                 {"first_day": data.first_day})

    return {
        "first_day": payroll_week["first_day"],
        "updated_at": payroll_week["updated_at"],
    }


# ── Asset intake roles (кой може да заскладява) ───────────────────
class AssetIntakeRoles(BaseModel):
    technician: bool = False
    site_manager: bool = False


@router.get("/settings/asset-intake-roles")
async def get_asset_intake_roles(user: dict = Depends(get_current_user)):
    org = await _tenant(user).own_organization({"_id": 0, "asset_intake_roles": 1})
    roles = (org or {}).get("asset_intake_roles") or {}
    return {"technician": bool(roles.get("technician")), "site_manager": bool(roles.get("site_manager"))}


@router.put("/settings/asset-intake-roles")
async def update_asset_intake_roles(data: AssetIntakeRoles, user: dict = Depends(get_current_user)):
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner can change this")
    before = await _tenant(user).own_organization({"_id": 0, "asset_intake_roles": 1}) or {}
    await _tenant(user).update_own_organization(
        {"$set": {"asset_intake_roles": {"technician": data.technician,
                                          "site_manager": data.site_manager}}})
    old = before.get("asset_intake_roles") or {}
    await _audit(user, "settings.asset_intake_roles.updated", "FLOW-002",
                 {"technician": bool(old.get("technician")),
                  "site_manager": bool(old.get("site_manager"))},
                 {"technician": data.technician, "site_manager": data.site_manager})
    return {"technician": data.technician, "site_manager": data.site_manager}


# ── Workers see own pay (self-view toggle) ─────────────────────────
class WorkersSeePay(BaseModel):
    enabled: bool = False


@router.get("/settings/workers-see-pay")
async def get_workers_see_pay(user: dict = Depends(get_current_user)):
    org = await _tenant(user).own_organization({"_id": 0, "workers_see_pay": 1})
    stored = bool((org or {}).get("workers_see_pay"))
    # RC90 WP-01 (Р182): the switch never applies to the field roles. ``enabled`` is what
    # THIS caller may use — always False for a field role, so every screen that reads it
    # (the "Моите пари" button of /tech) hides the money for them. ``company_enabled`` is the
    # stored company value, which the Owner/Admin settings screen edits (same as ``enabled``
    # for them: they are not field roles).
    return {"enabled": stored and not is_field_role(user), "company_enabled": stored,
            "field_roles": list(FIELD_ROLES)}


@router.put("/settings/workers-see-pay")
async def update_workers_see_pay(data: WorkersSeePay, user: dict = Depends(get_current_user)):
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner can change this")
    before = await _tenant(user).own_organization({"_id": 0, "workers_see_pay": 1}) or {}
    await _tenant(user).update_own_organization(
        {"$set": {"workers_see_pay": data.enabled}})
    await _audit(user, "settings.workers_see_pay.updated", "FLOW-028",
                 {"enabled": bool(before.get("workers_see_pay"))}, {"enabled": data.enabled})
    return {"enabled": data.enabled}


@router.get("/my-pay-summary")
async def my_pay_summary(user: dict = Depends(get_current_user)):
    """Worker self-view: owed (unpaid slips' period net) + payment history.
    Gated by the org 'workers_see_pay' setting; always own-scoped."""
    # RC90 WP-01 (Р182, К5): a field role never sees money here, whatever the switch says.
    if is_field_role(user):
        raise HTTPException(status_code=403, detail={
            "error_code": ERROR_FIELD_ROLE_NO_PAY,
            "message": "Теренните роли не виждат пари — виж „Часове“ (/my-hours-summary)"})
    tenant = _tenant(user)
    org = await tenant.own_organization({"_id": 0, "workers_see_pay": 1})
    if not bool((org or {}).get("workers_see_pay")):
        raise HTTPException(status_code=403, detail="Disabled")
    slips = await tenant.payment_slips.find(
        {"org_id": user["org_id"], "employee_id": user["id"], "archived": {"$ne": True}},
        {"_id": 0},
    ).sort("created_at", -1).to_list(200)
    # R0-06-C02: a slip is paid only when its Pay Run completed the payment.
    slips = await effective_slips(tenant, slips)
    owed = 0.0
    out = []
    for s in slips:
        net_period = round(
            float(s.get("earned_amount") or 0)
            + float(s.get("bonuses_amount") or 0)
            - float(s.get("deductions_amount") or 0), 2
        )
        s["net_period"] = net_period
        if (s.get("status") or "") != "paid":
            owed += net_period
        out.append(s)
    return {"enabled": True, "currency": "EUR", "owed": round(owed, 2), "slips": out}


# ── RC90 WP-01 (Р182, FLOW-037): "Часове" — own hours, never money ──────────────────────
# The field roles' "Пари" becomes "Часове": the caller's OWN report lines of a period,
# grouped by day, with the project and the approval status. No rate, amount, slip, bonus or
# deduction is read or returned — an allow-list of keys (HOURS_LINE_FIELDS). Any role may
# read its own hours; nobody reads another person's here.
HOURS_LINE_FIELDS = ("date", "project_id", "project_code", "project_name", "smr_type",
                     "hours", "status")
_HOURS_STATUS = {"APPROVED": "approved", "SUBMITTED": "pending", "DRAFT": "draft",
                 "REJECTED": "rejected"}
MAX_HOURS_PERIOD_DAYS = 93


def _month_bounds(today: datetime) -> tuple:
    start = today.replace(day=1)
    nxt = (start.replace(year=start.year + 1, month=1) if start.month == 12
           else start.replace(month=start.month + 1))
    from datetime import timedelta
    return start.strftime("%Y-%m-%d"), (nxt - timedelta(days=1)).strftime("%Y-%m-%d")


def _parse_day(value: str, name: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{name} must be YYYY-MM-DD")


@router.get("/my-hours-summary")
async def my_hours_summary(date_from: str = None, date_to: str = None,
                           user: dict = Depends(get_current_user)):
    """Own hours of a period (default: the current month) — no money (Р182)."""
    if not date_from and not date_to:
        date_from, date_to = _month_bounds(datetime.now(timezone.utc))
    if not date_from or not date_to:
        raise HTTPException(status_code=400, detail="date_from and date_to go together")
    d_from, d_to = _parse_day(date_from, "date_from"), _parse_day(date_to, "date_to")
    if d_to < d_from:
        raise HTTPException(status_code=400, detail="date_to is before date_from")
    if (d_to - d_from).days > MAX_HOURS_PERIOD_DAYS:
        raise HTTPException(status_code=400, detail=f"period is longer than {MAX_HOURS_PERIOD_DAYS} days")

    from app.services.report_normalizer import fetch_normalized_report_lines
    raw = await fetch_normalized_report_lines(user["org_id"], date_from=date_from,
                                              date_to=date_to, worker_id=user["id"])
    raw = [r for r in raw if r.get("worker_id") == user["id"]]   # own lines only, always
    project_ids = sorted({r.get("project_id") for r in raw if r.get("project_id")})
    projects = {}
    if project_ids:
        for p in await _tenant(user).projects.find(
                {"org_id": user["org_id"], "id": {"$in": project_ids}},
                {"_id": 0, "id": 1, "code": 1, "name": 1}).to_list(len(project_ids)):
            projects[p["id"]] = p

    days: dict = {}
    totals = {"approved": 0.0, "pending": 0.0, "draft": 0.0, "rejected": 0.0}
    for r in raw:
        status = _HOURS_STATUS.get((r.get("status") or "").upper(), "pending")
        hours = round(float(r.get("hours") or 0), 2)
        p = projects.get(r.get("project_id")) or {}
        line = {"date": r.get("date") or "", "project_id": r.get("project_id") or "",
                "project_code": p.get("code") or "", "project_name": p.get("name") or "",
                "smr_type": r.get("smr_type") or "", "hours": hours, "status": status}
        line = {k: line[k] for k in HOURS_LINE_FIELDS}
        day = days.setdefault(line["date"], {"date": line["date"], "total_hours": 0.0, "lines": []})
        day["lines"].append(line)
        if status != "rejected":
            day["total_hours"] = round(day["total_hours"] + hours, 2)
        totals[status] = round(totals[status] + hours, 2)
    ordered = [days[k] for k in sorted(days, reverse=True)]
    return {"date_from": date_from, "date_to": date_to,
            "total_hours": round(totals["approved"] + totals["pending"] + totals["draft"], 2),
            "approved_hours": totals["approved"], "pending_hours": totals["pending"],
            "draft_hours": totals["draft"], "rejected_hours": totals["rejected"],
            "days_worked": sum(1 for d in ordered if d["total_hours"] > 0),
            "days": ordered}
