"""
Work Logs & Change Orders Routes - "Дневник + Промени (СМР)"
Mobile-first module for daily work logs and change orders.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone, date
import uuid

from app.db import db
from app.deps.auth import get_current_user, require_admin, can_access_project, get_user_project_ids
from app.tenancy import project_team
from app.services import labor_report_service as labor


def _team(user: dict):
    """W0-03E-A2 — the session user's tenant view of the authorization relation."""
    return project_team.tenant_for(db, user)
from app.utils.audit import log_audit
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["work-logs"])

# Constants
CHANGE_ORDER_KINDS = ["new", "modify", "cancel"]
CHANGE_ORDER_STATUSES = ["draft", "pending_approval", "approved", "rejected", "invoiced", "paid"]

# ─────────────────────────────────────────────────────────────────────────────
# WORK TYPES - Admin CRUD
# ─────────────────────────────────────────────────────────────────────────────

class WorkTypeCreate(BaseModel):
    name: str
    default_hourly_rate: Optional[float] = None
    is_active: bool = True

class WorkTypeUpdate(BaseModel):
    name: Optional[str] = None
    default_hourly_rate: Optional[float] = None
    is_active: Optional[bool] = None

@router.get("/work-types")
async def list_work_types(
    include_inactive: bool = False,
    user: dict = Depends(get_current_user)
):
    """List all work types for the organization."""
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    if not include_inactive:
        query["is_active"] = True
    
    items = await tenant.work_types.find(query, {"_id": 0}).sort("name", 1).to_list(100)
    return {"items": items, "total": len(items)}

@router.post("/work-types", status_code=201)
async def create_work_type(data: WorkTypeCreate, user: dict = Depends(require_admin)):
    """Create a new work type (admin only)."""
    tenant = _tenant(user)
    # Check for duplicates
    existing = await tenant.work_types.find_one({
        "org_id": user["org_id"],
        "name": {"$regex": f"^{data.name}$", "$options": "i"}
    })
    if existing:
        raise HTTPException(status_code=400, detail="Work type with this name already exists")
    
    work_type = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "name": data.name,
        "default_hourly_rate": data.default_hourly_rate,
        "is_active": data.is_active,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": user["id"],
    }
    await tenant.work_types.insert_one(work_type)
    await log_audit(user["org_id"], user["id"], user["email"], "created", "work_type", work_type["id"], {"name": data.name})
    return {k: v for k, v in work_type.items() if k != "_id"}

@router.patch("/work-types/{work_type_id}")
async def update_work_type(work_type_id: str, data: WorkTypeUpdate, user: dict = Depends(require_admin)):
    """Update a work type (admin only)."""
    tenant = _tenant(user)
    work_type = await tenant.work_types.find_one({"id": work_type_id, "org_id": user["org_id"]})
    if not work_type:
        raise HTTPException(status_code=404, detail="Work type not found")
    
    update = {k: v for k, v in data.model_dump().items() if v is not None}
    if not update:
        return {k: v for k, v in work_type.items() if k != "_id"}
    
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await tenant.work_types.update_one({"id": work_type_id}, {"$set": update})
    await log_audit(user["org_id"], user["id"], user["email"], "updated", "work_type", work_type_id, update)
    
    updated = await tenant.work_types.find_one({"id": work_type_id}, {"_id": 0})
    return updated

@router.delete("/work-types/{work_type_id}")
async def delete_work_type(work_type_id: str, user: dict = Depends(require_admin)):
    """Soft delete a work type (admin only)."""
    tenant = _tenant(user)
    work_type = await tenant.work_types.find_one({"id": work_type_id, "org_id": user["org_id"]})
    if not work_type:
        raise HTTPException(status_code=404, detail="Work type not found")
    
    await tenant.work_types.update_one({"id": work_type_id}, {"$set": {"is_active": False}})
    await log_audit(user["org_id"], user["id"], user["email"], "deactivated", "work_type", work_type_id, {})
    return {"ok": True}

# ─────────────────────────────────────────────────────────────────────────────
# DAILY WORK LOGS
# ─────────────────────────────────────────────────────────────────────────────

class DailyLogEntry(BaseModel):
    user_id: str
    hours: float
    role: Optional[str] = None

class DailyLogCreate(BaseModel):
    site_id: str  # project_id
    date: str  # YYYY-MM-DD
    work_type_id: str
    entries: List[DailyLogEntry]
    notes: Optional[str] = None
    attachments: List[str] = []
    over_8_confirmed: bool = False              # RC90 WP-03 (Р182): as on the technician's report
    pause_reason: Optional[str] = None          # Р203: why on a paused object

class DailyLogUpdate(BaseModel):
    work_type_id: Optional[str] = None
    entries: Optional[List[DailyLogEntry]] = None
    notes: Optional[str] = None
    attachments: Optional[List[str]] = None
    over_8_confirmed: bool = False
    pause_reason: Optional[str] = None          # Р203: why on a paused object

async def check_site_access(user: dict, site_id: str) -> bool:
    """Check if user has access to site (project)."""
    tenant = _tenant(user)
    # Admin has access to all
    if user["role"] == "Admin":
        project = await tenant.projects.find_one({"id": site_id, "org_id": user["org_id"]})
        return project is not None
    
    # Check team membership
    member = await project_team.member_row(_team(user), user["id"], site_id)
    if member:
        return True
    
    # Check if user is default site manager
    project = await tenant.projects.find_one({
        "id": site_id,
        "org_id": user["org_id"],
        "default_site_manager_id": user["id"]
    })
    return project is not None

async def can_approve_site(user: dict, site_id: str) -> bool:
    """Check if user can approve change orders for site."""
    tenant = _tenant(user)
    if user["role"] == "Admin":
        return True
    
    # Check if SiteManager on this project
    member = await project_team.member_row(_team(user), user["id"], site_id,
                                           project_team.ROLE_SITE_MANAGER)
    if member:
        return True
    
    # Check if default site manager
    project = await tenant.projects.find_one({
        "id": site_id,
        "org_id": user["org_id"],
        "default_site_manager_id": user["id"]
    })
    return project is not None

async def _log_lines(tenant, log: dict) -> list:
    return await tenant.employee_daily_reports.find(
        {"org_id": log["org_id"], "daily_log_id": log["id"]}, {"_id": 0}).sort("created_at", 1).to_list(500)


async def _log_view(tenant, log: dict) -> dict:
    """LAB-R96: a "Дневници" log written through the labor service stores no hours itself —
    its ``entries`` are rebuilt from its labor lines (same shape as before)."""
    if not log.get("labor_lines"):
        return log
    lines = await _log_lines(tenant, log)
    log["entries"] = [{"user_id": ln["worker_id"], "hours": ln.get("hours", 0), "role": ln.get("log_role"),
                       "line_id": ln["id"], "status": ln.get("status")} for ln in lines]
    log["total_hours"] = round(sum(float(ln.get("hours") or 0) for ln in lines), 2)
    return log


def _log_entries(data_entries, activity: str, log_id: str) -> list:
    return [{"worker_id": e.user_id, "activity": activity, "hours": e.hours,
             "extra": {"daily_log_id": log_id, "log_role": e.role}} for e in data_entries]


@router.get("/daily-logs")
async def list_daily_logs(
    site_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user)
):
    """List daily work logs. Non-admins see only their accessible sites."""
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}

    # Filter by site
    if site_id:
        if not await check_site_access(user, site_id):
            raise HTTPException(status_code=403, detail="Access denied to this site")
        query["site_id"] = site_id
    elif user["role"] != "Admin":
        # Non-admin: filter to accessible projects
        accessible_ids = await get_user_project_ids(user)
        query["site_id"] = {"$in": accessible_ids}

    # Date filters
    if date_from:
        query["date"] = {"$gte": date_from}
    if date_to:
        query.setdefault("date", {})["$lte"] = date_to

    total = await tenant.daily_work_logs.count_documents(query)
    skip = (page - 1) * page_size

    items = await tenant.daily_work_logs.find(query, {"_id": 0}).sort("date", -1).skip(skip).limit(page_size).to_list(page_size)

    # Enrich with site/work_type names
    for item in items:
        await _log_view(tenant, item)
        project = await tenant.projects.find_one({"id": item["site_id"]}, {"_id": 0, "name": 1, "code": 1})
        item["site_name"] = project["name"] if project else "Unknown"
        item["site_code"] = project["code"] if project else ""

        wt = await tenant.work_types.find_one({"id": item["work_type_id"]}, {"_id": 0, "name": 1})
        item["work_type_name"] = wt["name"] if wt else "Unknown"

        # Get user names for entries
        for entry in item.get("entries", []):
            u = await tenant.users.find_one({"id": entry["user_id"]}, {"_id": 0, "first_name": 1, "last_name": 1})
            entry["user_name"] = f"{u['first_name']} {u['last_name']}" if u else "Unknown"

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size
    }

@router.post("/daily-logs", status_code=201)
async def create_daily_log(data: DailyLogCreate, user: dict = Depends(get_current_user)):
    """Create a new daily work log.
    LAB-R96 adapter (Р100 / Р102): each entry is a flat labor line written through the
    "Отчет на труда" service (activity = the work type's name), with every check (who for
    whom, backdate, presence, "Вече има отчет") before anything is written; the log row is
    the header and stores no hours. A duplicate keeps this endpoint's 400 answer."""
    tenant = _tenant(user)
    # Check site access
    if not await check_site_access(user, data.site_id):
        raise HTTPException(status_code=403, detail="Access denied to this site")

    # Validate work type
    work_type = await tenant.work_types.find_one({"id": data.work_type_id, "org_id": user["org_id"], "is_active": True})
    if not work_type:
        raise HTTPException(status_code=400, detail="Invalid or inactive work type")

    # Check for duplicate (same site + date + work_type)
    existing = await tenant.daily_work_logs.find_one({
        "org_id": user["org_id"],
        "site_id": data.site_id,
        "date": data.date,
        "work_type_id": data.work_type_id
    })
    if existing:
        raise HTTPException(status_code=400, detail="A log for this site, date, and work type already exists")

    log_id = str(uuid.uuid4())
    try:
        plans = await labor.plan_lines(user, data.site_id, data.date,
                                       _log_entries(data.entries, work_type["name"], log_id), reason=data.notes,
                                       over_8_confirmed=data.over_8_confirmed, pause_reason=data.pause_reason)
    except labor.LaborLineExists as exc:
        raise labor.as_legacy_400(exc)

    log = {
        "id": log_id,
        "org_id": user["org_id"],
        "site_id": data.site_id,
        "date": data.date,
        "work_type_id": data.work_type_id,
        "entries": [],
        "labor_lines": True,
        "notes": data.notes,
        "attachments": data.attachments,
        "created_by": user["id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await tenant.daily_work_logs.insert_one(log)
    await labor.write_lines(user, plans, data.site_id, data.date, entry_mode="daily_log")
    total_hours = sum(e.hours for e in data.entries)
    await log_audit(user["org_id"], user["id"], user["email"], "created", "daily_work_log", log["id"], {
        "site_id": data.site_id,
        "date": data.date,
        "total_hours": total_hours
    })

    return await _log_view(tenant, {k: v for k, v in log.items() if k != "_id"})

@router.get("/daily-logs/{log_id}")
async def get_daily_log(log_id: str, user: dict = Depends(get_current_user)):
    """Get a single daily log."""
    tenant = _tenant(user)
    log = await tenant.daily_work_logs.find_one({"id": log_id, "org_id": user["org_id"]}, {"_id": 0})
    if not log:
        raise HTTPException(status_code=404, detail="Daily log not found")

    if not await check_site_access(user, log["site_id"]):
        raise HTTPException(status_code=403, detail="Access denied")

    return await _log_view(tenant, log)

@router.patch("/daily-logs/{log_id}")
async def update_daily_log(log_id: str, data: DailyLogUpdate, user: dict = Depends(get_current_user)):
    """Update a daily log. LAB-R96: a log with labor lines changes them through the service
    (same person → update, new person → checked new line, left out → voided with a reason)."""
    tenant = _tenant(user)
    log = await tenant.daily_work_logs.find_one({"id": log_id, "org_id": user["org_id"]})
    if not log:
        raise HTTPException(status_code=404, detail="Daily log not found")

    if not await check_site_access(user, log["site_id"]):
        raise HTTPException(status_code=403, detail="Access denied")

    update = {}
    work_type = None
    if data.work_type_id:
        work_type = await tenant.work_types.find_one({"id": data.work_type_id, "org_id": user["org_id"], "is_active": True})
        if not work_type:
            raise HTTPException(status_code=400, detail="Invalid work type")
        update["work_type_id"] = data.work_type_id

    if log.get("labor_lines") and (data.entries is not None or work_type):
        if work_type is None:
            work_type = await tenant.work_types.find_one({"id": log["work_type_id"], "org_id": user["org_id"]}) or {}
        activity = work_type.get("name", "")
        have = {ln["worker_id"]: ln for ln in await _log_lines(tenant, log)}
        wanted = data.entries if data.entries is not None else [
            DailyLogEntry(user_id=w, hours=ln.get("hours", 0), role=ln.get("log_role")) for w, ln in have.items()]
        keep = [e for e in wanted if e.user_id in have]
        new = [e for e in wanted if e.user_id not in have]
        removed = [ln for w, ln in have.items() if w not in {e.user_id for e in wanted}]
        # every person has one line in the log: a changed one is checked by its own update
        for e in keep:
            await labor.check_person_day(tenant, user["org_id"], e.user_id, "", log["date"], e.hours, data.over_8_confirmed,
                                         ignore_ids=[have[e.user_id]["id"]])
            await labor.check_paused_edit(user, have[e.user_id], e.hours, data.pause_reason)
        plans = await labor.plan_lines(user, log["site_id"], log["date"], _log_entries(new, activity, log_id),
                                       ignore_ids=[ln["id"] for ln in removed],
                                       over_8_confirmed=data.over_8_confirmed,
                                       pause_reason=data.pause_reason) if new else []
        if removed:
            await labor.void_lines(user, removed, "Премахнат от дневника")
        for e in keep:
            ln = have[e.user_id]
            if float(ln.get("hours") or 0) != float(e.hours) or labor.norm_activity(ln.get("smr_type")) != labor.norm_activity(activity):
                await labor.update_line(user, ln, {"hours": e.hours, "smr_type": activity},
                                        over_8_confirmed=data.over_8_confirmed, pause_reason=data.pause_reason)
        if plans:
            await labor.write_lines(user, plans, log["site_id"], log["date"], entry_mode="daily_log")
    elif data.entries is not None:
        update["entries"] = [e.model_dump() for e in data.entries]
        update["total_hours"] = sum(e.hours for e in data.entries)

    if data.notes is not None:
        update["notes"] = data.notes

    if data.attachments is not None:
        update["attachments"] = data.attachments

    if update or (log.get("labor_lines") and data.entries is not None):
        update["updated_at"] = datetime.now(timezone.utc).isoformat()
        await tenant.daily_work_logs.update_one({"id": log_id}, {"$set": update})
        await log_audit(user["org_id"], user["id"], user["email"], "updated", "daily_work_log", log_id, update)

    return await _log_view(tenant, await tenant.daily_work_logs.find_one({"id": log_id}, {"_id": 0}))

@router.delete("/daily-logs/{log_id}")
async def delete_daily_log(log_id: str, user: dict = Depends(get_current_user)):
    """Delete a daily log. LAB-R96: its labor lines are voided with a reason (history kept);
    an approved line is locked and stops the delete."""
    tenant = _tenant(user)
    log = await tenant.daily_work_logs.find_one({"id": log_id, "org_id": user["org_id"]})
    if not log:
        raise HTTPException(status_code=404, detail="Daily log not found")

    if not await check_site_access(user, log["site_id"]):
        raise HTTPException(status_code=403, detail="Access denied")

    if log.get("labor_lines"):
        lines = await _log_lines(tenant, log)
        if lines:
            await labor.void_lines(user, lines, "Изтрит дневник")
    await tenant.daily_work_logs.delete_one({"id": log_id})
    await log_audit(user["org_id"], user["id"], user["email"], "deleted", "daily_work_log", log_id, {})
    return {"ok": True}

# ─────────────────────────────────────────────────────────────────────────────
# CHANGE ORDERS
# ─────────────────────────────────────────────────────────────────────────────

class ChangeOrderCreate(BaseModel):
    site_id: str
    work_type_id: Optional[str] = None
    kind: str  # new, modify, cancel
    target_boq_line_id: Optional[str] = None
    delta_qty: Optional[float] = None
    unit: Optional[str] = None
    labor_delta: float = 0
    material_delta: float = 0
    description: str
    needed_by_date: Optional[str] = None
    attachments: List[str] = []

class ChangeOrderUpdate(BaseModel):
    work_type_id: Optional[str] = None
    kind: Optional[str] = None
    delta_qty: Optional[float] = None
    unit: Optional[str] = None
    labor_delta: Optional[float] = None
    material_delta: Optional[float] = None
    description: Optional[str] = None
    needed_by_date: Optional[str] = None
    attachments: Optional[List[str]] = None

@router.get("/change-orders")
async def list_change_orders(
    site_id: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user)
):
    """List change orders. Non-admins see only their accessible sites."""
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    
    # Filter by site
    if site_id:
        if not await check_site_access(user, site_id):
            raise HTTPException(status_code=403, detail="Access denied to this site")
        query["site_id"] = site_id
    elif user["role"] != "Admin":
        accessible_ids = await get_user_project_ids(user)
        query["site_id"] = {"$in": accessible_ids}
    
    # Status filter
    if status:
        query["status"] = status
    
    # Date filters
    if date_from:
        query["requested_at"] = {"$gte": date_from}
    if date_to:
        query.setdefault("requested_at", {})["$lte"] = date_to
    
    total = await tenant.change_orders.count_documents(query)
    skip = (page - 1) * page_size
    
    items = await tenant.change_orders.find(query, {"_id": 0}).sort("requested_at", -1).skip(skip).limit(page_size).to_list(page_size)
    
    # Enrich
    for item in items:
        project = await tenant.projects.find_one({"id": item["site_id"]}, {"_id": 0, "name": 1, "code": 1})
        item["site_name"] = project["name"] if project else "Unknown"
        item["site_code"] = project["code"] if project else ""
        
        if item.get("work_type_id"):
            wt = await tenant.work_types.find_one({"id": item["work_type_id"]}, {"_id": 0, "name": 1})
            item["work_type_name"] = wt["name"] if wt else ""
        
        creator = await tenant.users.find_one({"id": item["created_by"]}, {"_id": 0, "first_name": 1, "last_name": 1})
        item["created_by_name"] = f"{creator['first_name']} {creator['last_name']}" if creator else "Unknown"
        
        if item.get("approved_by"):
            approver = await tenant.users.find_one({"id": item["approved_by"]}, {"_id": 0, "first_name": 1, "last_name": 1})
            item["approved_by_name"] = f"{approver['first_name']} {approver['last_name']}" if approver else ""
    
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size
    }

@router.post("/change-orders", status_code=201)
async def create_change_order(data: ChangeOrderCreate, user: dict = Depends(get_current_user)):
    """Create a new change order (starts as draft)."""
    tenant = _tenant(user)
    # Check site access
    if not await check_site_access(user, data.site_id):
        raise HTTPException(status_code=403, detail="Access denied to this site")
    
    if data.kind not in CHANGE_ORDER_KINDS:
        raise HTTPException(status_code=400, detail=f"Invalid kind. Must be: {', '.join(CHANGE_ORDER_KINDS)}")
    
    # Validate work type if provided
    if data.work_type_id:
        work_type = await tenant.work_types.find_one({"id": data.work_type_id, "org_id": user["org_id"]})
        if not work_type:
            raise HTTPException(status_code=400, detail="Invalid work type")
    
    order = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "site_id": data.site_id,
        "created_by": user["id"],
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "needed_by_date": data.needed_by_date,
        "work_type_id": data.work_type_id,
        "kind": data.kind,
        "target_boq_line_id": data.target_boq_line_id,
        "delta_qty": data.delta_qty,
        "unit": data.unit,
        "labor_delta": data.labor_delta,
        "material_delta": data.material_delta,
        "total_delta": data.labor_delta + data.material_delta,
        "description": data.description,
        "status": "draft",
        "attachments": data.attachments,
        "audit_trail": [{
            "action": "created",
            "by": user["id"],
            "at": datetime.now(timezone.utc).isoformat(),
        }],
    }
    await tenant.change_orders.insert_one(order)
    await log_audit(user["org_id"], user["id"], user["email"], "created", "change_order", order["id"], {
        "site_id": data.site_id,
        "kind": data.kind,
        "total_delta": order["total_delta"]
    })
    
    return {k: v for k, v in order.items() if k != "_id"}

@router.get("/change-orders/{order_id}")
async def get_change_order(order_id: str, user: dict = Depends(get_current_user)):
    """Get a single change order."""
    tenant = _tenant(user)
    order = await tenant.change_orders.find_one({"id": order_id, "org_id": user["org_id"]}, {"_id": 0})
    if not order:
        raise HTTPException(status_code=404, detail="Change order not found")
    
    if not await check_site_access(user, order["site_id"]):
        raise HTTPException(status_code=403, detail="Access denied")
    
    return order

@router.patch("/change-orders/{order_id}")
async def update_change_order(order_id: str, data: ChangeOrderUpdate, user: dict = Depends(get_current_user)):
    """Update a change order (only if in draft status)."""
    tenant = _tenant(user)
    order = await tenant.change_orders.find_one({"id": order_id, "org_id": user["org_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Change order not found")
    
    if not await check_site_access(user, order["site_id"]):
        raise HTTPException(status_code=403, detail="Access denied")
    
    if order["status"] != "draft":
        raise HTTPException(status_code=400, detail="Can only edit draft change orders")
    
    update = {}
    for field in ["work_type_id", "kind", "delta_qty", "unit", "labor_delta", "material_delta", "description", "needed_by_date", "attachments"]:
        value = getattr(data, field, None)
        if value is not None:
            update[field] = value
    
    if data.kind and data.kind not in CHANGE_ORDER_KINDS:
        raise HTTPException(status_code=400, detail=f"Invalid kind. Must be: {', '.join(CHANGE_ORDER_KINDS)}")
    
    # Recalculate total if needed
    labor = data.labor_delta if data.labor_delta is not None else order["labor_delta"]
    material = data.material_delta if data.material_delta is not None else order["material_delta"]
    update["total_delta"] = labor + material
    
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    
    # Add audit trail
    await tenant.change_orders.update_one(
        {"id": order_id},
        {
            "$set": update,
            "$push": {"audit_trail": {"action": "updated", "by": user["id"], "at": update["updated_at"]}}
        }
    )
    await log_audit(user["org_id"], user["id"], user["email"], "updated", "change_order", order_id, update)
    
    return await tenant.change_orders.find_one({"id": order_id}, {"_id": 0})

@router.post("/change-orders/{order_id}/submit")
async def submit_change_order(order_id: str, user: dict = Depends(get_current_user)):
    """Submit a draft change order for approval."""
    tenant = _tenant(user)
    order = await tenant.change_orders.find_one({"id": order_id, "org_id": user["org_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Change order not found")
    
    if not await check_site_access(user, order["site_id"]):
        raise HTTPException(status_code=403, detail="Access denied")
    
    if order["status"] != "draft":
        raise HTTPException(status_code=400, detail="Only draft orders can be submitted")
    
    now = datetime.now(timezone.utc).isoformat()
    await tenant.change_orders.update_one(
        {"id": order_id},
        {
            "$set": {"status": "pending_approval", "submitted_at": now},
            "$push": {"audit_trail": {"action": "submitted", "by": user["id"], "at": now}}
        }
    )
    await log_audit(user["org_id"], user["id"], user["email"], "submitted", "change_order", order_id, {})
    
    return await tenant.change_orders.find_one({"id": order_id}, {"_id": 0})

@router.post("/change-orders/{order_id}/approve")
async def approve_change_order(order_id: str, user: dict = Depends(get_current_user)):
    """Approve a pending change order (admin or site manager only)."""
    tenant = _tenant(user)
    order = await tenant.change_orders.find_one({"id": order_id, "org_id": user["org_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Change order not found")
    
    if not await can_approve_site(user, order["site_id"]):
        raise HTTPException(status_code=403, detail="Only admin or site manager can approve")
    
    if order["status"] != "pending_approval":
        raise HTTPException(status_code=400, detail="Only pending orders can be approved")
    
    now = datetime.now(timezone.utc).isoformat()
    await tenant.change_orders.update_one(
        {"id": order_id},
        {
            "$set": {"status": "approved", "approved_by": user["id"], "approved_at": now},
            "$push": {"audit_trail": {"action": "approved", "by": user["id"], "at": now}}
        }
    )
    await log_audit(user["org_id"], user["id"], user["email"], "approved", "change_order", order_id, {})
    
    return await tenant.change_orders.find_one({"id": order_id}, {"_id": 0})

@router.post("/change-orders/{order_id}/reject")
async def reject_change_order(
    order_id: str,
    reason: str = "",
    user: dict = Depends(get_current_user)
):
    """Reject a pending change order (admin or site manager only)."""
    tenant = _tenant(user)
    order = await tenant.change_orders.find_one({"id": order_id, "org_id": user["org_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Change order not found")
    
    if not await can_approve_site(user, order["site_id"]):
        raise HTTPException(status_code=403, detail="Only admin or site manager can reject")
    
    if order["status"] != "pending_approval":
        raise HTTPException(status_code=400, detail="Only pending orders can be rejected")
    
    now = datetime.now(timezone.utc).isoformat()
    await tenant.change_orders.update_one(
        {"id": order_id},
        {
            "$set": {"status": "rejected", "rejected_by": user["id"], "rejected_at": now, "rejection_reason": reason},
            "$push": {"audit_trail": {"action": "rejected", "by": user["id"], "at": now, "reason": reason}}
        }
    )
    await log_audit(user["org_id"], user["id"], user["email"], "rejected", "change_order", order_id, {"reason": reason})
    
    return await tenant.change_orders.find_one({"id": order_id}, {"_id": 0})

# ─────────────────────────────────────────────────────────────────────────────
# MY SITES (for mobile dropdown)
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/my-sites")
async def get_my_sites(user: dict = Depends(get_current_user)):
    """Get sites/projects the current user has access to."""
    tenant = _tenant(user)
    if user["role"] == "Admin":
        # Admin sees all active projects
        projects = await tenant.projects.find(
            {"org_id": user["org_id"], "status": {"$in": ["Active", "Draft"]}},
            {"_id": 0, "id": 1, "code": 1, "name": 1, "status": 1}
        ).sort("code", 1).to_list(100)
    else:
        # Get projects where user is team member
        project_ids = await project_team.assigned_project_ids(_team(user), user["id"],
                                                               limit=100)
        
        # Also include projects where user is default manager
        manager_projects = await tenant.projects.find(
            {"org_id": user["org_id"], "default_site_manager_id": user["id"]},
            {"_id": 0, "id": 1}
        ).to_list(100)
        project_ids.extend([p["id"] for p in manager_projects])
        project_ids = list(set(project_ids))
        
        projects = await tenant.projects.find(
            {"id": {"$in": project_ids}, "status": {"$in": ["Active", "Draft"]}},
            {"_id": 0, "id": 1, "code": 1, "name": 1, "status": 1}
        ).sort("code", 1).to_list(100)
    
    return {"items": projects}

@router.get("/my-team/{site_id}")
async def get_site_team(site_id: str, user: dict = Depends(get_current_user)):
    """Get team members for a site (for multi-select in daily logs)."""
    tenant = _tenant(user)
    if not await check_site_access(user, site_id):
        raise HTTPException(status_code=403, detail="Access denied")
    
    # Get team members
    members = await project_team.project_rows(
        _team(user), [site_id], {"_id": 0, "user_id": 1, "role_in_project": 1}, limit=100)
    
    result = []
    for m in members:
        u = await tenant.users.find_one({"id": m["user_id"]}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "role": 1})
        if u:
            result.append({
                "id": u["id"],
                "name": f"{u['first_name']} {u['last_name']}",
                "role": m["role_in_project"],
                "system_role": u["role"]
            })
    
    return {"items": result}
