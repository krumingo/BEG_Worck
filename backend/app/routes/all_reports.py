"""
Routes — All Reports (Central read-only table).
Uses unified report normalizer.
"""
from fastapi import APIRouter, Depends, Query, Request
from typing import Optional
from datetime import datetime, timezone, timedelta

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import money_values_visible, without_keys
from app.permissions.finance_read import REPORT_LINE_MONEY_FIELDS
from app.services.report_photos import mark_missing_photos
from app.services.report_normalizer import fetch_normalized_report_lines, enrich_hours_batch, NORMAL_DAY
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["All Reports"])


@router.get("/all-reports")
async def get_all_reports(
    request: Request,
    user: dict = Depends(get_current_user),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    worker_id: Optional[str] = None,
    project_id: Optional[str] = None,
    smr: Optional[str] = None,
    report_status: Optional[str] = None,
    only_overtime: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    sort_by: str = Query("date"),
    sort_dir: str = Query("desc"),
):
    tenant = _tenant(user)
    org_id = user["org_id"]

    if not date_from:
        date_from = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    if not date_to:
        date_to = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # ── Fetch unified normalized lines ─────────────────────────────
    rows = await fetch_normalized_report_lines(
        org_id=org_id,
        date_from=date_from,
        date_to=date_to,
        worker_id=worker_id,
        project_id=project_id,
        smr_filter=smr,
        status_filter=report_status,
    )

    # Enrich hours by worker+date (not per-line)
    enrich_hours_batch(rows)

    # Filter overtime
    if only_overtime:
        rows = [r for r in rows if r["overtime_hours"] > 0]

    # ── Enrich with names, rates ────────────────────────────────
    worker_ids = list({r["worker_id"] for r in rows if r["worker_id"]})
    project_ids = list({r["project_id"] for r in rows if r["project_id"]})
    all_user_ids = list(set(
        worker_ids
        + [r["submitted_by"] for r in rows if r.get("submitted_by")]
        + [r["approved_by"] for r in rows if r.get("approved_by")]
    ))

    users_docs = await tenant.users.find(
        {"id": {"$in": all_user_ids}},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "avatar_url": 1},
    ).to_list(300)
    user_map = {u["id"]: u for u in users_docs}

    profiles = await tenant.employee_profiles.find(
        {"org_id": org_id, "user_id": {"$in": worker_ids}},
        {"_id": 0, "user_id": 1, "hourly_rate": 1, "daily_rate": 1, "monthly_salary": 1,
         "pay_type": 1, "position": 1, "working_days_per_month": 1, "standard_hours_per_day": 1},
    ).to_list(300)
    prof_map = {p["user_id"]: p for p in profiles}

    projects = await tenant.projects.find(
        {"id": {"$in": project_ids}},
        {"_id": 0, "id": 1, "name": 1, "code": 1},
    ).to_list(200)
    proj_map = {p["id"]: p.get("name") or p.get("code", "") for p in projects}

    def _user_name(uid):
        u = user_map.get(uid)
        return f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() if u else ""

    def _calc_rate(uid):
        p = prof_map.get(uid)
        if not p:
            return 0
        pay = (p.get("pay_type") or "Monthly").strip()
        if pay == "Hourly":
            return float(p.get("hourly_rate") or 0)
        elif pay == "Daily":
            return round(float(p.get("daily_rate") or 0) / 8, 2)
        else:
            ms = float(p.get("monthly_salary") or 0)
            days = int(p.get("working_days_per_month") or 22)
            hrs = int(p.get("standard_hours_per_day") or 8)
            return round(ms / max(days * hrs, 1), 2)

    for r in rows:
        wid = r["worker_id"]
        if not r["worker_name"]:
            r["worker_name"] = _user_name(wid)
        r["worker_avatar"] = user_map.get(wid, {}).get("avatar_url")
        r["site_name"] = proj_map.get(r["project_id"], "")
        prof = prof_map.get(wid, {})
        r["pay_type"] = prof.get("pay_type", "")
        r["position"] = prof.get("position", "")
        rate = _calc_rate(wid)
        r["hourly_rate"] = rate

        # labor_value: regular at base rate + overtime at base rate × coefficient
        reg_h = float(r.get("normal_hours") or 0)
        ot_h = float(r.get("overtime_hours") or 0)
        coef = float(r.get("overtime_coefficient") or 1.0)
        r["overtime_coefficient"] = coef
        r["labor_value"] = round(reg_h * rate + ot_h * rate * coef, 2)

        pay_type = (prof.get("pay_type") or "Monthly").strip()
        ot_part = ""
        if ot_h > 0:
            if coef and coef != 1.0:
                ot_part = f" + {ot_h}ч × {rate} × {coef}"
            else:
                ot_part = f" + {ot_h}ч × {rate}"
        if pay_type == "Hourly":
            r["earned_formula"] = f"{reg_h}ч × {rate} EUR/ч{ot_part}"
        elif pay_type == "Daily":
            dr = float(prof.get("daily_rate") or 0)
            r["earned_formula"] = f"{reg_h}ч × {rate} EUR/ч{ot_part} (дн. {dr})"
        elif pay_type == "Akord":
            r["earned_formula"] = f"{reg_h}ч × {rate} EUR/ч{ot_part} (акорд)"
        else:
            ms = float(prof.get("monthly_salary") or 0)
            wd = int(prof.get("working_days_per_month") or 22)
            r["earned_formula"] = f"{reg_h}ч × {rate} EUR/ч{ot_part} (мес. {ms}/{wd}д)"
        r["submitted_by_name"] = _user_name(r["submitted_by"]) if r["submitted_by"] else ""
        r["approved_by_name"] = _user_name(r["approved_by"]) if r["approved_by"] else ""

    # SEC-02 (R20-5): a shared review screen — rates and money values only for the
    # finance roles; sorting by value would leak the order, so it falls back to date.
    show_money = await money_values_visible(request, user)
    if not show_money and sort_by == "value":
        sort_by = "date"

    # ── Sort ────────────────────────────────────────────────────
    rev = sort_dir == "desc"
    sort_keys = {
        "date": lambda r: r.get("date", ""),
        "worker": lambda r: r.get("worker_name", ""),
        "hours": lambda r: r.get("hours", 0),
        "value": lambda r: r.get("labor_value", 0),
        "status": lambda r: r.get("status", ""),
    }
    rows.sort(key=sort_keys.get(sort_by, sort_keys["date"]), reverse=rev)

    # ── Paginate & summary ──────────────────────────────────────
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start:start + page_size]
    await mark_missing_photos(tenant, page_rows)      # FLOW-014: risky work without a photo (a warning)

    total_hours = sum(r["hours"] for r in rows)
    total_normal = sum(r["normal_hours"] for r in rows)
    total_overtime = sum(r["overtime_hours"] for r in rows)
    total_value = sum(r["labor_value"] for r in rows)
    by_status = {}
    for r in rows:
        s = r["status"] or "UNKNOWN"
        by_status[s] = by_status.get(s, 0) + 1

    result = {
        "items": page_rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
        "summary": {
            "total_hours": round(total_hours, 1),
            "normal_hours": round(total_normal, 1),
            "overtime_hours": round(total_overtime, 1),
            "total_value": round(total_value, 2),
            "by_status": by_status,
        },
    }
    if not show_money:
        result = without_keys(result, REPORT_LINE_MONEY_FIELDS)
        result["money_hidden"] = True
    return result
