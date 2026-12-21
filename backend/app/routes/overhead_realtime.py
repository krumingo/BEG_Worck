"""
Routes - Real-time Overhead (Worker Calendar + Fixed Expenses + Overhead Calc).
"""
from fastapi import APIRouter, Depends, HTTPException
from typing import Optional, List
from datetime import datetime, timezone
from pydantic import BaseModel
import math
import uuid

from app.db import db
from app.deps.auth import get_current_user
from app.deps.modules import require_m4
from app.services.overhead_realtime import compute_realtime_overhead
from app.tenancy.data_access import TenantData
from app.permissions.money_write import require_money_write, require_finance_read
from app.services.money_amount import is_number
from app.services import leave_vocabulary                    # RC90 WP-04: one leave/sick dictionary


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Overhead Realtime"])

VALID_STATUSES = list(leave_vocabulary.CODES)   # RC90 WP-04: the codes come from the one dictionary


class CalendarEntry(BaseModel):
    worker_id: str
    date: str
    status: str
    site_id: Optional[str] = None
    hours: Optional[float] = 8
    notes: Optional[str] = None


class CalendarBulk(BaseModel):
    entries: List[CalendarEntry]


class FixedExpensesUpdate(BaseModel):
    month: str
    categories: list


# ── Worker Calendar ────────────────────────────────────────────────

@router.get("/leave-types")
async def get_leave_types(user: dict = Depends(get_current_user)):
    """RC90 WP-04: the one leave / sick / absence dictionary (codes, bg/en labels, aliases).
    Reference data only — no worker or money data, so any signed-in user may read it."""
    return leave_vocabulary.dictionary()


@router.get("/worker-calendar")
async def get_worker_calendar(
    worker_id: Optional[str] = None,
    month: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    if worker_id:
        query["worker_id"] = worker_id
    if month:
        query["date"] = {"$gte": f"{month}-01", "$lte": f"{month}-31"}
    items = await tenant.worker_calendar.find(query, {"_id": 0}).sort("date", 1).to_list(2000)
    pending = await _pending_days(tenant, user["org_id"], month, worker_id) if month else []
    return {"items": items, "total": len(items), "pending": pending}


# Р174 (07.12.2026): a reported but not yet approved day is shown in the calendar in its own
# colour („чака одобрение“). It is NOT a calendar entry and is never counted: the day, its hours
# and the overhead still come only from approved lines (Р100). No money is read or returned.
PENDING_REPORT_STATUSES = ("DRAFT", "SUBMITTED")


async def _pending_days(tenant: TenantData, org_id: str, month: str,
                        worker_id: Optional[str] = None) -> list:
    import calendar as _cal
    from app.services.report_normalizer import fetch_normalized_report_lines
    try:
        y, m = int(month[:4]), int(month[5:7])
        last = _cal.monthrange(y, m)[1]
    except (ValueError, IndexError):
        return []
    lines = await fetch_normalized_report_lines(
        org_id=org_id, date_from=f"{y}-{m:02d}-01", date_to=f"{y}-{m:02d}-{last:02d}",
        worker_id=worker_id)
    days = {}
    for ln in lines:
        if (ln.get("status") or "").upper() not in PENDING_REPORT_STATUSES:
            continue
        wid, day = ln.get("worker_id"), ln.get("date")
        if not wid or not day:
            continue
        d = days.setdefault((wid, day), {"worker_id": wid, "date": day, "hours": 0.0,
                                         "project_ids": [], "lines": 0})
        d["hours"] += float(ln.get("hours") or 0)
        d["lines"] += 1
        if ln.get("project_id") and ln["project_id"] not in d["project_ids"]:
            d["project_ids"].append(ln["project_id"])
    pids = sorted({p for d in days.values() for p in d["project_ids"]})
    codes = {}
    if pids:
        for p in await tenant.projects.find({"org_id": org_id, "id": {"$in": pids}},
                                            {"_id": 0, "id": 1, "code": 1}).to_list(500):
            codes[p["id"]] = p.get("code") or ""
    out = []
    for _key, d in sorted(days.items()):
        d["hours"] = round(d["hours"], 2)
        d["project_codes"] = [codes.get(p, "") for p in d["project_ids"]]
        out.append(d)
    return out


@router.post("/worker-calendar", status_code=201)
async def create_calendar_entry(
    data: CalendarEntry,
    _sec01: dict = Depends(require_money_write(
        "overhead.worker_calendar.create", module=None,
        resource_type="worker_calendar")),  # SEC-01-C02 (R14, FG-30): before any read
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    data.status = leave_vocabulary.canonical(data.status) or data.status   # aliases → code
    if data.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Valid: {VALID_STATUSES}")

    now = datetime.now(timezone.utc).isoformat()

    # Upsert by worker_id + date
    existing = await tenant.worker_calendar.find_one(
        {"org_id": user["org_id"], "worker_id": data.worker_id, "date": data.date}
    )
    doc = {
        "org_id": user["org_id"],
        "worker_id": data.worker_id,
        "date": data.date,
        "status": data.status,
        "site_id": data.site_id,
        "hours": data.hours or 8,
        "notes": data.notes,
        "source": "manual",
        "updated_at": now,
        "updated_by": user["id"],
    }
    if existing:
        await tenant.worker_calendar.update_one({"id": existing["id"]}, {"$set": doc})
        return await tenant.worker_calendar.find_one({"id": existing["id"]}, {"_id": 0})
    else:
        doc["id"] = str(uuid.uuid4())
        doc["created_at"] = now
        doc["created_by"] = user["id"]
        await tenant.worker_calendar.insert_one(doc)
        return {k: v for k, v in doc.items() if k != "_id"}


@router.put("/worker-calendar/{entry_id}")
async def update_calendar_entry(
    entry_id: str,
    data: CalendarEntry,
    _sec01: dict = Depends(require_money_write(
        "overhead.worker_calendar.update", module=None,
        resource_type="worker_calendar")),  # SEC-01-C02 (R14, FG-30): before any read
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    entry = await tenant.worker_calendar.find_one({"id": entry_id, "org_id": user["org_id"]})
    if not entry:
        raise HTTPException(status_code=404, detail="Entry not found")
    data.status = leave_vocabulary.canonical(data.status) or data.status   # aliases → code
    if data.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")

    now = datetime.now(timezone.utc).isoformat()
    await tenant.worker_calendar.update_one({"id": entry_id}, {"$set": {
        "status": data.status, "site_id": data.site_id, "hours": data.hours or 8,
        "notes": data.notes, "updated_at": now, "updated_by": user["id"],
    }})
    return await tenant.worker_calendar.find_one({"id": entry_id}, {"_id": 0})


@router.post("/worker-calendar/bulk", status_code=201)
async def bulk_calendar(
    data: CalendarBulk,
    _sec01: dict = Depends(require_money_write(
        "overhead.worker_calendar_bulk.execute", module=None,
        resource_type="worker_calendar")),  # SEC-01-C02 (R14, FG-30): before any read
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    now = datetime.now(timezone.utc).isoformat()
    created = 0
    updated = 0
    for e in data.entries:
        e.status = leave_vocabulary.canonical(e.status) or e.status
        if e.status not in VALID_STATUSES:
            continue
        existing = await tenant.worker_calendar.find_one(
            {"org_id": user["org_id"], "worker_id": e.worker_id, "date": e.date}
        )
        doc = {
            "org_id": user["org_id"], "worker_id": e.worker_id, "date": e.date,
            "status": e.status, "site_id": e.site_id, "hours": e.hours or 8,
            "notes": e.notes, "source": "manual", "updated_at": now, "updated_by": user["id"],
        }
        if existing:
            await tenant.worker_calendar.update_one({"id": existing["id"]}, {"$set": doc})
            updated += 1
        else:
            doc["id"] = str(uuid.uuid4())
            doc["created_at"] = now
            doc["created_by"] = user["id"]
            await tenant.worker_calendar.insert_one(doc)
            created += 1
    return {"ok": True, "created": created, "updated": updated}


@router.post("/worker-calendar/sync-from-sessions")
async def sync_from_sessions(
    date: Optional[str] = None,
    _sec01: dict = Depends(require_money_write(
        "overhead.worker_calendar_sync.execute", module=None,
        resource_type="worker_calendar")),  # SEC-01-C02 (R14, FG-30): before any read
    user: dict = Depends(get_current_user),
):
    """Auto-sync calendar from work_sessions for a given date."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    target_date = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()

    # LAB-R96 step 3b (Р100): the worker's day = his APPROVED labor lines of that date (both
    # stored formats) + the old clock sessions as before (Р101). The approval work_sessions
    # are the same approved lines and are not added on top (a 9 h approved day is 9 h, not 18).
    from app.services.labor_cost_reader import clock_sessions, labor_lines
    sessions = [{"worker_id": ln["worker_id"], "site_id": ln["project_id"],
                 "duration_hours": ln["hours"]}
                for ln in await labor_lines(org_id, date_from=target_date, date_to=target_date,
                                            include_reported=False)]
    sessions += [{"worker_id": cs["worker_id"], "site_id": cs["project_id"],
                  "duration_hours": cs["hours"]}
                 for cs in await clock_sessions(
                     org_id, started_from=f"{target_date}T00:00:00",
                     started_before=f"{target_date}T23:59:59.999")]

    from collections import defaultdict
    by_worker = defaultdict(lambda: {"hours": 0, "site_id": None})
    for s in sessions:
        wid = s["worker_id"]
        if not wid:
            continue
        by_worker[wid]["hours"] += s.get("duration_hours", 0)
        if s.get("site_id"):
            by_worker[wid]["site_id"] = s["site_id"]

    synced = 0
    for wid, data in by_worker.items():
        existing = await tenant.worker_calendar.find_one(
            {"org_id": org_id, "worker_id": wid, "date": target_date}
        )
        doc = {
            "org_id": org_id, "worker_id": wid, "date": target_date,
            "status": "working", "site_id": data["site_id"],
            "hours": round(data["hours"], 2), "source": "auto_from_sessions",
            "updated_at": now,
        }
        if existing:
            if existing.get("source") != "manual":
                await tenant.worker_calendar.update_one({"id": existing["id"]}, {"$set": doc})
                synced += 1
        else:
            doc["id"] = str(uuid.uuid4())
            doc["created_at"] = now
            doc["created_by"] = "system"
            await tenant.worker_calendar.insert_one(doc)
            synced += 1

    return {"ok": True, "synced": synced, "date": target_date}


# ── Fixed Expenses ─────────────────────────────────────────────────

@router.get("/fixed-expenses")
async def get_fixed_expenses(
    _sec02: dict = Depends(require_finance_read(
        "finance.fixed_expense.read", module=None, resource_type="fixed_expense")),  # SEC-02 (R20-1): before any read
    month: Optional[str] = None, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    m = month or datetime.now(timezone.utc).strftime("%Y-%m")
    doc = await tenant.fixed_expenses.find_one({"org_id": user["org_id"], "month": m}, {"_id": 0})
    return doc or {"month": m, "categories": [], "total": 0}


def _fixed_expenses_total(categories: list) -> float:
    """The month's total of valid rows, else 422 naming the row — before any write
    (BOT3-03: text / missing amount used to be a 500; CLAUDE.md §14)."""
    total = 0.0
    for n, row in enumerate(categories, 1):
        row = row if isinstance(row, dict) else {}
        name = str(row.get("name") or row.get("category") or "ред %d" % n)
        amount = row.get("amount")
        if amount is None:
            problem = "Въведете сума за „%s“"
        elif not is_number(amount) or not math.isfinite(amount):
            problem = "Сумата за „%s“ трябва да е число"
        elif amount < 0:                               # BOT3-04: an expense is not negative
            problem = "Сумата за „%s“ не може да е отрицателна"
        else:
            total += amount
            continue
        raise HTTPException(status_code=422, detail=problem % name)
    return round(total, 2)


@router.put("/fixed-expenses")
async def update_fixed_expenses(data: FixedExpensesUpdate, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "Accountant"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    total = _fixed_expenses_total(data.categories)
    now = datetime.now(timezone.utc).isoformat()

    await tenant.fixed_expenses.update_one(
        {"org_id": user["org_id"], "month": data.month},
        {"$set": {
            "categories": data.categories, "total": total,
            "updated_at": now, "updated_by": user["id"],
        }, "$setOnInsert": {
            "id": str(uuid.uuid4()), "org_id": user["org_id"], "month": data.month, "created_at": now,
        }},
        upsert=True,
    )
    return await tenant.fixed_expenses.find_one({"org_id": user["org_id"], "month": data.month}, {"_id": 0})


# ── Realtime Overhead ──────────────────────────────────────────────

@router.get("/overhead/realtime")
async def get_realtime_overhead(
    _sec02: dict = Depends(require_finance_read(
        "finance.overhead_realtime.read", module=None, resource_type="overhead_realtime")),  # SEC-02 (R20-1): before any read
    month: Optional[str] = None, user: dict = Depends(get_current_user)):
    return await compute_realtime_overhead(user["org_id"], month)


@router.get("/overhead/realtime/daily")
async def get_daily_breakdown(
    _sec02: dict = Depends(require_finance_read(
        "finance.overhead_realtime_daily.read", module=None, resource_type="overhead_realtime_daily")),  # SEC-02 (R20-1): before any read
    month: Optional[str] = None, user: dict = Depends(get_current_user)):
    result = await compute_realtime_overhead(user["org_id"], month)
    return {"month": result["month"], "daily": result["daily_breakdown"]}


@router.get("/overhead/realtime/by-project")
async def get_by_project(
    _sec02: dict = Depends(require_finance_read(
        "finance.overhead_realtime_by_project.read", module=None, resource_type="overhead_realtime_by_project")),  # SEC-02 (R20-1): before any read
    month: Optional[str] = None, user: dict = Depends(get_current_user)):
    result = await compute_realtime_overhead(user["org_id"], month)
    return {"month": result["month"], "projects": result["by_project"]}


@router.get("/overhead/realtime/trend")
async def get_overhead_trend(
    _sec02: dict = Depends(require_finance_read(
        "finance.overhead_realtime_trend.read", module=None, resource_type="overhead_realtime_trend")),  # SEC-02 (R20-1): before any read
    months: int = 6, user: dict = Depends(get_current_user)):
    org_id = user["org_id"]
    now = datetime.now(timezone.utc)
    trend = []
    for i in range(months - 1, -1, -1):
        dt = now - __import__("datetime").timedelta(days=30 * i)
        m = dt.strftime("%Y-%m")
        result = await compute_realtime_overhead(org_id, m)
        trend.append({
            "month": m,
            "fixed_total": result["fixed_total"],
            "effective_overhead": result["effective_overhead"],
            "overhead_per_person_day": result["overhead_per_person_day"],
            "avg_working": result["avg_working_per_day"],
        })
    return {"trend": trend}
