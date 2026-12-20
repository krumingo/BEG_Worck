"""
Routes - Site Pulse (daily automated snapshots).
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from typing import Optional
from datetime import datetime, timezone

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import (strip_money_for_non_finance, strip_pulse_for_non_finance,
                                         require_project_budget_read, require_finance_read)
from app.services.pulse_generator import (generate_pulse, generate_all_pulses,
                                          active_pulse_project_ids)
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Site Pulse"])


@router.get("/sites/{site_id}/pulse")
@strip_pulse_for_non_finance   # SEC-02-C (R20-5B, R31; B-D2)
async def get_site_pulse(site_id: str, date: Optional[str] = None, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    d = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    pulse = await tenant.site_pulses.find_one(
        {"org_id": user["org_id"], "site_id": site_id, "date": d}, {"_id": 0}
    )
    if not pulse:
        # Generate on-demand
        pulse = await generate_pulse(user["org_id"], site_id, d)
    return pulse


@router.get("/sites/{site_id}/pulse/range")
@strip_pulse_for_non_finance   # SEC-02-C (R20-5B, R31; B-D2)
async def get_pulse_range(site_id: str, date_from: str = "", date_to: str = "", user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    query = {"org_id": user["org_id"], "site_id": site_id}
    if date_from or date_to:
        query["date"] = {}
        if date_from: query["date"]["$gte"] = date_from
        if date_to: query["date"]["$lte"] = date_to
    items = await tenant.site_pulses.find(query, {"_id": 0}).sort("date", -1).to_list(60)
    return {"items": items, "total": len(items)}


@router.post("/sites/{site_id}/pulse/generate")
@strip_pulse_for_non_finance   # SEC-02-E (audit SEC02D-1): the answer is a pulse too
async def generate_site_pulse(
    site_id: str,
    # SEC-02-E (R20, R31): finance roles; the Technical Manager on his current member site.
    _sec02: dict = Depends(require_project_budget_read(
        "finance.site_pulse_generate.execute", module=None, resource_type="site_pulse",
        project_from="site")),
    date: Optional[str] = None, user: dict = Depends(get_current_user)):
    d = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    pulse = await generate_pulse(user["org_id"], site_id, d)
    return pulse


# Р169 / Етап А №11 (FLOW-015): today's pulse is regenerated when it is older
# than this, so the dashboard follows the day instead of freezing at the first
# visit.
PULSE_STALE_MINUTES = 30


def _pulse_is_stale(pulse: dict, now: datetime) -> bool:
    """A pulse without a readable ``generated_at`` counts as stale."""
    raw = pulse.get("generated_at")
    try:
        at = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return (now - at).total_seconds() > PULSE_STALE_MINUTES * 60


def _one_per_site(items: list) -> list:
    """One pulse per site — the most recently generated (see pulse_generator)."""
    best = {}
    for p in items:
        key = p.get("site_id")
        if key not in best or str(p.get("generated_at") or "") > str(best[key].get("generated_at") or ""):
            best[key] = p
    return list(best.values())


@router.get("/pulse/today")
@strip_pulse_for_non_finance   # SEC-02-C (R20-5B, R31; B-D2)
async def get_today_pulses(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    items = _one_per_site(await tenant.site_pulses.find(
        {"org_id": org_id, "date": today}, {"_id": 0}
    ).to_list(200))
    # Р169 / Етап А №11 (FLOW-015): generate the pulse of every active project
    # that has none yet today (a project created today) and regenerate those
    # older than PULSE_STALE_MINUTES. A fresh pulse is left as it is.
    by_site = {p.get("site_id"): p for p in items}
    regenerate = [pid for pid in await active_pulse_project_ids(org_id)
                  if pid not in by_site or _pulse_is_stale(by_site[pid], now)]
    for pid in regenerate:
        by_site[pid] = await generate_pulse(org_id, pid, today)
    items = list(by_site.values())
    return {"items": items, "total": len(items), "date": today}


@router.post("/pulse/generate-all")
async def generate_all(
    # SEC-02-E (R20): regenerates every site's stored pulse (money) — finance roles only.
    _sec02: dict = Depends(require_finance_read(
        "finance.pulse_generate_all.execute", module=None, resource_type="site_pulse")),
    date: Optional[str] = None, user: dict = Depends(get_current_user)):
    d = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    results = await generate_all_pulses(user["org_id"], d)
    return {"ok": True, "generated": len(results), "date": d}


@router.get("/pulse/summary")
@strip_money_for_non_finance   # SEC-02-B (R20-5M)
async def get_pulse_summary(request: Request, date: Optional[str] = None,
                            user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    d = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    items = await tenant.site_pulses.find(
        {"org_id": user["org_id"], "date": d}, {"_id": 0}
    ).to_list(100)

    total_workers = sum(p.get("total_workers", 0) for p in items)
    total_hours = round(sum(p.get("total_hours", 0) for p in items), 2)
    total_labor = round(sum(p.get("total_labor_cost", 0) for p in items), 2)
    total_material = round(sum(p.get("total_material_cost", 0) for p in items), 2)
    # SEC-02-G (audit SEC71-04; R31): no budget band of a single-paid-worker site for a
    # caller without the finance right — its money alerts are left out (count included).
    from app.permissions.money_write import (money_values_visible, single_paid_sites,
                                             drop_band_alerts)
    single = set()
    if not await money_values_visible(request, user):
        single = await single_paid_sites(user, [p.get("site_id") for p in items])
    all_alerts = []
    for p in items:
        alerts = p.get("alerts", [])
        if p.get("site_id") in single:
            alerts = drop_band_alerts(alerts)
        for a in alerts:
            all_alerts.append({**a, "site_name": p.get("site_name", ""), "site_id": p.get("site_id")})

    return {
        "date": d, "sites_count": len(items),
        "total_workers": total_workers, "total_hours": total_hours,
        "total_labor_cost": total_labor, "total_material_cost": total_material,
        "alerts_count": len(all_alerts),
        "alerts": all_alerts[:20],
    }
