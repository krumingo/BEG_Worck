"""
Routes - Technician Mobile View.
Aggregates data from existing modules for mobile-first daily reporting.
"""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Request
from typing import Optional, List
from datetime import datetime, timezone
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError
import uuid

from app.db import db
from app.tenancy import project_team
from app.deps.auth import can_read_project, get_current_user
from app.deps.media_acl import readable_media
from app.tenancy.data_access import TenantData
from app.services import labor_report_service as labor
from app.services import paused_object
from app.services.project_site import sees_site_contact


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Technician"])


# ── Models ─────────────────────────────────────────────────────────

class DailyReportEntry(BaseModel):
    worker_id: Optional[str] = None
    worker_name: Optional[str] = None
    smr_type: str
    smr_subtype: Optional[str] = None
    hours: float
    notes: Optional[str] = None
    location_id: Optional[str] = None


class DailyReportSubmit(BaseModel):
    project_id: str
    date: Optional[str] = None
    entries: List[DailyReportEntry]
    general_notes: Optional[str] = None
    photos: List[str] = []
    # RC90 WP-03: a past day only as „Закъснял — чака офиса" (Р61(3)); over 8 h confirmed (Р182)
    late_request: bool = False
    over_8_confirmed: bool = False
    pause_reason: Optional[str] = None          # Р203: why on a paused object


class QuickSMR(BaseModel):
    project_id: str
    smr_type: str
    description: Optional[str] = None
    qty: float = 1
    unit: str = "m2"
    location_id: Optional[str] = None
    photos: List[str] = []


class MaterialRequestItem(BaseModel):
    item_name: str
    qty: float
    unit: str = "бр"
    notes: Optional[str] = None


class MaterialRequestSubmit(BaseModel):
    project_id: str
    items: List[MaterialRequestItem]
    urgent: bool = False


class EquipmentRequest(BaseModel):
    project_id: str
    item_id: Optional[str] = None
    item_description: Optional[str] = None
    needed_from: str
    needed_to: Optional[str] = None
    notes: Optional[str] = None


# ── Helper: snapshot hourly rate ───────────────────────────────────

async def _get_hourly_rate(org_id: str, worker_id: str) -> float:
    """RC90 WP-03: the resolver takes (worker_id, org_id) and returns a dict — the arguments were
    swapped here and the dict was returned as the rate (MASTER_PLAN_90 WP-03, technician.py:81)."""
    from app.services.resolve_hourly_rate import resolve_worker_hourly_rate
    result = await resolve_worker_hourly_rate(worker_id, org_id)
    if isinstance(result, dict):
        return float(result.get("rate") or 0)
    return float(result or 0)


# ── My Sites ───────────────────────────────────────────────────────

@router.get("/technician/my-sites")
async def my_sites(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    uid = user["id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Get assigned projects
    if user["role"] in ["Admin", "Owner", "SiteManager"]:
        projects = await tenant.projects.find(
            {"org_id": org_id, "status": {"$in": ["Active", "Draft", "Paused"]}},   # Р203: paused — with a reason
            {"_id": 0, "id": 1, "name": 1, "code": 1, "address_text": 1, "owner_id": 1, "parent_project_id": 1},
        ).to_list(50)
    else:
        pids = await project_team.assigned_project_ids(
            project_team.tenant_for(db, user), uid, limit=50)
        projects = await tenant.projects.find(
            {"org_id": org_id, "id": {"$in": pids}},
            {"_id": 0, "id": 1, "name": 1, "code": 1, "address_text": 1, "parent_project_id": 1},
        ).to_list(50)

    # Sub-object (под-обект) indicators for the field portal
    project_ids = [p["id"] for p in projects]
    name_by_id = {p["id"]: p.get("name", "") for p in projects}
    sub_count_map = {}
    if project_ids:
        agg = await tenant.projects.aggregate([
            {"$match": {"org_id": org_id, "parent_project_id": {"$in": project_ids}}},
            {"$group": {"_id": "$parent_project_id", "count": {"$sum": 1}}},
        ]).to_list(500)
        sub_count_map = {row["_id"]: row["count"] for row in agg}
    parent_ids_needed = list({
        p.get("parent_project_id") for p in projects
        if p.get("parent_project_id") and p.get("parent_project_id") not in name_by_id
    })
    if parent_ids_needed:
        parents = await tenant.projects.find(
            {"org_id": org_id, "id": {"$in": parent_ids_needed}},
            {"_id": 0, "id": 1, "name": 1},
        ).to_list(200)
        for pr in parents:
            name_by_id[pr["id"]] = pr.get("name", "")

    result = []
    for p in projects:
        pid = p["id"]

        # Today sessions
        sessions = await tenant.work_sessions.find(
            {"org_id": org_id, "site_id": pid, "started_at": {"$gte": f"{today}T00:00:00", "$lte": f"{today}T23:59:59"}},
            {"_id": 0, "worker_name": 1, "duration_hours": 1, "smr_type_id": 1},
        ).to_list(100)
        today_sessions = [{"worker_name": s.get("worker_name", ""), "hours": round(s.get("duration_hours") or 0, 1), "smr_type": s.get("smr_type_id", "")} for s in sessions]

        # Pending material requests
        pending_reqs = await tenant.material_requests.count_documents(
            {"org_id": org_id, "project_id": pid, "status": {"$in": ["draft", "submitted"]}}
        )

        # Has report today
        report = await tenant.employee_daily_reports.find_one(
            {"org_id": org_id, "project_id": pid, "date": today}
        )
        if not report:
            report = await tenant.work_reports.find_one(
                {"org_id": org_id, "project_id": pid, "date": today}
            )

        # Daily reports for this project today
        drafts_today = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "project_id": pid, "date": today, "worker_id": {"$exists": True}},
            {"_id": 0, "worker_id": 1, "status": 1, "hours": 1},
        ).to_list(100)
        reported_workers = len(set(d.get("worker_id") for d in drafts_today))
        reported_hours = round(sum(d.get("hours", 0) for d in drafts_today), 1)
        submitted_count = sum(1 for d in drafts_today if (d.get("status") or "").upper() == "SUBMITTED")
        approved_count = len(set(d.get("worker_id") for d in drafts_today if (d.get("status") or "").upper() == "APPROVED"))

        # Roster today
        roster = await tenant.site_daily_rosters.find_one(
            {"org_id": org_id, "project_id": pid, "date": today},
            {"_id": 0, "workers": 1},
        )
        roster_count = len(roster.get("workers", [])) if roster else 0

        from app.services.offline_sync_handlers import photo_allowed
        result.append({
            "project_id": pid,
            # FG-639 (additive): the same guard the photo upload applies
            "can_upload_photo": await photo_allowed(user, pid),
            "name": p.get("name", ""),
            "code": p.get("code", ""),
            "address_text": p.get("address_text", ""),
            "parent_project_id": p.get("parent_project_id"),
            "parent_name": name_by_id.get(p.get("parent_project_id"), "") if p.get("parent_project_id") else "",
            "is_subproject": bool(p.get("parent_project_id")),
            "sub_count": sub_count_map.get(pid, 0),
            "today_sessions": today_sessions,
            "today_hours": reported_hours if reported_hours > 0 else round(sum(s.get("duration_hours") or 0 for s in sessions), 1),
            "today_workers": reported_workers if reported_workers > 0 else len(set(s.get("worker_name") for s in sessions)),
            "roster_count": roster_count,
            "reported_workers": reported_workers,
            "reported_hours": reported_hours,
            "submitted_count": submitted_count,
            "approved_count": approved_count,
            "pending_requests": pending_reqs,
            "has_report_today": reported_workers > 0,
            "paused": await paused_object.paused_since(tenant, org_id, pid),        # Р203: {from, message} / null
        })

    return {"sites": result, "total": len(result)}


# ── Object Detail ──────────────────────────────────────────────────

@router.get("/technician/site/{project_id}/detail")
async def get_site_detail(project_id: str, user: dict = Depends(get_current_user)):
    """Rich object detail for technician: info, contacts, counters, photos.

    BOT4-12 (Р184): the owner / the person on site only for the roles that see them; and only
    for a project the user may read — the same objects ``/technician/my-sites`` lists (a
    SiteManager gets every active object there, the others their own)."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    project = await tenant.projects.find_one(
        {"id": project_id, "org_id": org_id},
        {"_id": 0, "id": 1, "name": 1, "code": 1, "address_text": 1,
         "structured_address": 1, "contacts": 1, "object_details": 1,
         "object_type": 1, "notes": 1},
    )
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if user.get("role") != "SiteManager" and not await can_read_project(user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")

    sa = project.get("structured_address") or {}
    contacts = (project.get("contacts") or {}) if sees_site_contact(user) else {}
    od = project.get("object_details") or {}

    # Counters
    # "На обекта" from attendance_entries (source of truth)
    att_today = await tenant.attendance_entries.find(
        {"org_id": org_id, "project_id": project_id, "date": today,
         "status": {"$in": ["Present", "Late"]}},
        {"_id": 0, "user_id": 1},
    ).to_list(200)
    on_site_count = len(att_today)

    # Fallback to roster if no attendance_entries yet
    roster = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": today}, {"_id": 0, "workers": 1}
    )
    roster_count = len(roster.get("workers", [])) if roster else 0
    if on_site_count == 0 and roster_count > 0:
        on_site_count = roster_count

    # Fallback 2: from daily reports if neither attendance nor roster
    if on_site_count == 0:
        report_workers = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": {"$exists": True}},
            {"_id": 0, "worker_id": 1},
        ).to_list(200)
        reported_ids = set(r["worker_id"] for r in report_workers if r.get("worker_id"))
        if reported_ids:
            on_site_count = len(reported_ids)

    drafts_today = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "date": today,
         "status": {"$in": ["Draft", "Submitted", "SUBMITTED", "APPROVED"]}},
        {"_id": 0, "worker_id": 1, "hours": 1},
    ).to_list(200)
    reported_workers = len(set(d.get("worker_id") for d in drafts_today))
    reported_hours = round(sum(d.get("hours", 0) for d in drafts_today), 1)

    # Guidance photos (from media linked to project context)
    # Р200 (В8/R20): only what this user may read — a photo of a receipt / an invoice linked to
    # the object is not shown (nor named) to the crew
    rows = await tenant.media_files.find(
        {"context_type": "project", "context_id": project_id, "status": {"$ne": "archived"}},
        {"_id": 0}).sort("created_at", -1).to_list(50)
    photos = [{k: r.get(k) for k in ("id", "url", "filename")} for r in (await readable_media(user, rows))[:6]]

    return {
        "project_id": project_id,
        "paused": await paused_object.paused_since(tenant, org_id, project_id),     # Р203
        "name": project.get("name", ""),
        "code": project.get("code", ""),
        "address_text": project.get("address_text", ""),
        "address": {
            "city": sa.get("city", ""),
            "district": sa.get("district", ""),
            "street": sa.get("street", ""),
            "block": sa.get("block", ""),
            "entrance": sa.get("entrance", ""),
            "floor": sa.get("floor", ""),
            "apartment": sa.get("apartment", ""),
            "postal_code": sa.get("postal_code", ""),
            "notes": sa.get("notes", ""),
        },
        "contact_owner": contacts.get("owner") or {},
        "contact_responsible": contacts.get("responsible") or {},
        "contact_hidden": not sees_site_contact(user),
        "object_type": project.get("object_type", ""),
        "object_details": {
            "floors_count": od.get("floors_count"),
            "is_inhabited": od.get("is_inhabited", False),
            "parking_available": od.get("parking_available", False),
            "elevator_available": od.get("elevator_available", False),
            "access_notes": od.get("access_notes", ""),
        },
        "counters": {
            "roster_count": on_site_count,
            "reported_workers": reported_workers,
            "reported_hours": reported_hours,
        },
        "guidance_photos": [{"id": p["id"], "url": p["url"], "filename": p.get("filename", "")} for p in photos],
    }


# ── Site Tasks ─────────────────────────────────────────────────────

@router.get("/technician/site/{project_id}/tasks")
async def site_tasks(project_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]

    # Priority order: 1=budget, 2=offer, 3=analysis, 4=missing_smr, 5=history
    SOURCE_PRIORITY = {"budget": 1, "offer_approved": 2, "offer": 3, "analysis": 4, "missing_smr": 5, "extra_draft": 6, "history": 7}

    # Dev/test noise patterns (case-insensitive prefix check)
    NOISE_PREFIXES = ("test_", "тест_", "dummy", "sample", "todo", "tmp_")

    seen = {}  # key(lower) → task dict
    primary_count = 0  # count from sources 1-4

    def _is_noise(name: str) -> bool:
        low = name.lower()
        return any(low.startswith(p) for p in NOISE_PREFIXES)

    def _add(smr_type, smr_subtype="", unit="m2", qty=0, source=""):
        name = (smr_type or "").strip()
        if not name:
            return
        if _is_noise(name):
            return
        key = name.lower()
        existing = seen.get(key)
        if existing:
            # Keep higher-priority source
            if SOURCE_PRIORITY.get(source, 9) < SOURCE_PRIORITY.get(existing["source"], 9):
                existing["smr_type"] = name
                existing["smr_subtype"] = smr_subtype
                existing["source"] = source
                if qty > 0:
                    existing["qty_total"] = qty
                if unit != "m2":
                    existing["unit"] = unit
            return
        seen[key] = {
            "smr_type": name, "smr_subtype": smr_subtype,
            "unit": unit, "qty_total": qty, "qty_completed": 0,
            "status": "active", "source": source,
        }

    # 1. Activity budgets (highest priority)
    budgets = await tenant.activity_budgets.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "type": 1, "subtype": 1},
    ).to_list(100)
    for b in budgets:
        _add(b["type"], b.get("subtype", ""), source="budget")

    # 2. Offer lines — prioritize Accepted, then Sent, then Draft
    offers = await tenant.offers.find(
        {"org_id": org_id, "project_id": project_id, "status": {"$in": ["Accepted", "Sent", "Draft"]}},
        {"_id": 0, "lines": 1, "status": 1, "offer_no": 1},
    ).to_list(50)
    # Sort: Accepted first
    offers.sort(key=lambda o: 0 if o.get("status") == "Accepted" else (1 if o.get("status") == "Sent" else 2))
    for o in offers:
        offer_status = o.get("status", "Draft")
        for ln in o.get("lines", []):
            t = ln.get("activity_type") or ln.get("activity_name") or ln.get("description", "")
            if t:
                source = "offer_approved" if offer_status == "Accepted" else "offer"
                _add(t, ln.get("activity_subtype", ""), ln.get("unit", "m2"), ln.get("qty", 0), source)

    # 3. SMR analysis lines
    analyses = await tenant.smr_analyses.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "lines": 1},
    ).to_list(50)
    for a in analyses:
        for ln in a.get("lines", []):
            if ln.get("smr_type"):
                _add(ln["smr_type"], ln.get("smr_subtype", ""), ln.get("unit", "m2"), ln.get("qty", 0), "analysis")

    # 4. Missing SMR records
    missing = await tenant.missing_smr.find(
        {"org_id": org_id, "project_id": project_id, "status": {"$nin": ["closed", "rejected_by_client"]}},
        {"_id": 0, "smr_type": 1, "activity_type": 1, "unit": 1, "qty": 1},
    ).to_list(100)
    for m in missing:
        t = m.get("smr_type") or m.get("activity_type", "")
        if t:
            _add(t, "", m.get("unit", "m2"), m.get("qty", 0), "missing_smr")

    # 4b. Extra work drafts (user-created SMR entries)
    extra_drafts = await tenant.extra_work_drafts.find(
        {"org_id": org_id, "project_id": project_id, "status": {"$nin": ["in_offer", "closed"]}},
        {"_id": 0, "title": 1, "unit": 1, "qty": 1},
    ).to_list(100)
    for ed in extra_drafts:
        t = ed.get("title", "")
        if t:
            _add(t, "", ed.get("unit", "m2"), ed.get("qty", 0), "extra_draft")

    primary_count = len(seen)

    # 5. History (only if primary sources yielded < 3 tasks)
    if primary_count < 3:
        distinct_types = await tenant.work_sessions.distinct(
            "smr_type_id", {"org_id": org_id, "site_id": project_id, "smr_type_id": {"$ne": None}}
        )
        for t in distinct_types:
            if t:
                _add(t, source="history")

    # Sort: by source priority, then alphabetically
    SOURCE_LABELS = {
        "budget": "Бюджет", "offer_approved": "Одобрена оферта", "offer": "Оферта",
        "analysis": "Анализ", "missing_smr": "Липсващо СМР", "extra_draft": "Допълнително",
        "history": "История",
    }
    tasks = sorted(seen.values(), key=lambda x: (SOURCE_PRIORITY.get(x["source"], 9), x["smr_type"]))
    for t in tasks:
        t["source_label"] = SOURCE_LABELS.get(t["source"], t["source"])

    return {"tasks": tasks, "total": len(tasks)}


# ── Roster (Присъстващи днес) ─────────────────────────────────────

class RosterSubmit(BaseModel):
    date: Optional[str] = None
    workers: list  # [{worker_id, worker_name, status?}]


class AttendanceRosterSubmit(BaseModel):
    date: Optional[str] = None
    workers: list  # [{worker_id, worker_name, status}]
    # FG-650: why workers left out of today's list are removed (their presence is VOIDED)
    removal_reason: Optional[str] = None
    # RC90 WP-03: a past day is corrected only by the office, with a reason
    reason: Optional[str] = None
    pause_reason: Optional[str] = None          # Р203: why on a paused object
    # status: Present, Leave, SickLeave, Absent, Other


@router.get("/technician/site/{project_id}/roster")
async def get_roster(project_id: str, date: Optional[str] = None, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    d = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    doc = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": d}, {"_id": 0}
    )
    if not doc:
        return {"project_id": project_id, "date": d, "workers": [], "id": None}

    # Enrich with attendance status from attendance_entries
    worker_ids = [w.get("worker_id") for w in doc.get("workers", []) if w.get("worker_id")]
    att_entries = {}
    if worker_ids:
        # Р166 / FLOW-013: the status on THIS object — a worker may have another object's
        # entry the same day, which must not show (or overwrite) here
        entries = await tenant.attendance_entries.find(
            {"org_id": org_id, "date": d, "project_id": project_id, "user_id": {"$in": worker_ids}},
            {"_id": 0, "user_id": 1, "status": 1},
        ).to_list(None)
        att_entries = {e["user_id"]: e["status"] for e in entries}

    for w in doc.get("workers", []):
        w["status"] = att_entries.get(w.get("worker_id"), w.get("status", "Present"))

    return doc


SITE_ATTENDANCE_OFFICE = ("Admin", "Owner", "Accountant")


async def guard_site_attendance(tenant, user: dict, project_id: str, d: str, reason: Optional[str]) -> None:
    """RC90 WP-03 (MASTER_PLAN_90: защита на ``/technician/site/{id}/attendance``; FLOW-013
    „Всеки техник отчита хората, които са при него"; Р61(3)):
    * role — office (Admin / Owner / Accountant) or a Technician / SiteManager who is an active
      member of the object (or its ``default_site_manager_id``); anyone else 403;
    * day — today (the tenant's local day or the UTC day); never a future day; a past day only
      by the office, with a reason (the technician never marks backwards)."""
    role = user.get("role")
    if role not in SITE_ATTENDANCE_OFFICE:
        if role not in labor.FIELD_ROLES:
            raise HTTPException(status_code=403, detail={"error_code": "ATTENDANCE_FORBIDDEN",
                                                         "message": "Присъствие на обекта отбелязват техникът и офисът."})
        team = project_team.tenant_for(db, user)
        member = await project_team.is_member(team, user["id"], project_id)
        if not member and not await tenant.projects.find_one(
                {"id": project_id, "org_id": user["org_id"], "default_site_manager_id": user["id"]}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=403, detail={"error_code": "ATTENDANCE_FORBIDDEN",
                                                         "message": "Можете да отбелязвате само хората на обект, в чийто екип сте."})
    first_day, last_day = await labor.today_range(user)    # the local and the UTC day
    if d > last_day:
        raise HTTPException(status_code=400, detail={"error_code": "ATTENDANCE_FUTURE_DATE",
                                                     "message": "Присъствие за бъдещ ден не се отбелязва."})
    if d < first_day:
        if role not in SITE_ATTENDANCE_OFFICE:
            raise HTTPException(status_code=400, detail={
                "error_code": "ATTENDANCE_BACKDATE_FORBIDDEN",
                "message": "Присъствие за минал ден поправя само офисът, с причина."})
        if not (reason or "").strip():
            raise HTTPException(status_code=400, detail={
                "error_code": "ATTENDANCE_BACKDATE_REASON_REQUIRED",
                "message": "Поправка на присъствие за минал ден изисква причина."})


@router.post("/technician/site/{project_id}/attendance", status_code=200)
async def save_site_attendance(project_id: str, data: AttendanceRosterSubmit, user: dict = Depends(get_current_user)):
    """Save daily attendance for workers on a site. Creates attendance_entries (source of truth).
    RC90 WP-03: role + member of the object + today (``guard_site_attendance``)."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    d = data.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()
    await guard_site_attendance(tenant, user, project_id, d, data.reason or data.removal_reason)
    # BOT1-05: as for the report — only people of the company, checked before anything is written
    listed = {w.get("worker_id") or w.get("id", ""): w.get("worker_name") or w.get("name", "") for w in data.workers}
    await labor.check_workers_exist(tenant, user, set(listed) - {""}, names=listed, what="присъствие")

    # FG-650: workers left out of today's list — checked BEFORE anything is written. Their
    # presence on this object is voided (never deleted), with a reason; refused if in use.
    from app.services import attendance_void
    keep_ids = {w.get("worker_id") or w.get("id", "") for w in data.workers} - {""}
    prev_roster = await tenant.site_daily_rosters.find_one({"org_id": org_id, "project_id": project_id, "date": d})
    removed_ids = set(w.get("worker_id") for w in (prev_roster or {}).get("workers", [])) - keep_ids
    to_void = []
    if removed_ids:
        to_void = await tenant.attendance_entries.find(
            {"org_id": org_id, "date": d, "project_id": project_id, "user_id": {"$in": list(removed_ids)}},
            {"_id": 0}).to_list(500)
    reason = (data.removal_reason or "").strip()
    # FG-658: an entry something relies on is kept (and its worker stays on the list) — the
    # rest of the list is saved; the answer says per worker what was refused and why
    refused, kept_ids = [], set()
    for e in list(to_void):
        # FG-659: a closed day first (pay run / approved or submitted report), then in use
        locked = await attendance_void.correction_locked(tenant, e)
        why = None if locked else await attendance_void.attendance_in_use(tenant, e)
        if locked or why:
            refused.append({"worker_id": e.get("user_id"), "status": 409,
                            "error_code": "CORRECTION_OR_REVERSAL_REQUIRED" if locked else "ENTRY_IN_USE",
                            "relies_on": locked or why, "entry_id": e.get("id")})
            kept_ids.add(e.get("user_id"))
            to_void.remove(e)
            continue
        same_day_same_hand = d == datetime.now(timezone.utc).strftime("%Y-%m-%d") \
            and e.get("marked_by_user_id") == user["id"]
        if not reason and not same_day_same_hand:
            raise HTTPException(status_code=422, detail={
                "error_code": "REASON_REQUIRED",
                "message": "Посочете причина за премахването от списъка (присъствието се анулира)"})
    reason = reason or attendance_void.DEFAULT_ROSTER_REASON

    # Р203: a NEW presence on a paused object needs a reason — asked before anything is written;
    # saving a list that already stands asks nothing
    stands = {e.get("user_id"): e.get("status") for e in await tenant.attendance_entries.find(
        {"org_id": org_id, "date": d, "project_id": project_id, "user_id": {"$in": list(keep_ids)}},
        {"_id": 0, "user_id": 1, "status": 1}).to_list(None)}
    marks = {w.get("worker_id") or w.get("id", ""): w.get("status") or "Present" for w in data.workers}
    fresh = [w for w, st in marks.items() if w and st in labor.PRESENT_STATUSES and stands.get(w) != st]
    paused = {}
    if fresh:
        paused = await paused_object.check(tenant, org_id, project_id, d, data.pause_reason or data.reason)

    workers = []
    submitted_ids = set()
    for w in data.workers:
        wid = w.get("worker_id") or w.get("id", "")
        if not wid:
            continue
        wname = w.get("worker_name") or w.get("name", "")
        status = w.get("status") or "Present"
        if not status:
            status = "Present"
        workers.append({"worker_id": wid, "worker_name": wname, "status": status})
        submitted_ids.add(wid)

        # Upsert attendance_entry (source of truth) — FG-640: per worker, OBJECT and day, so
        # saving this site never moves the worker's entry on another object to this one
        existing_att = await tenant.attendance_entries.find_one(
            {"org_id": org_id, "date": d, "user_id": wid, "project_id": project_id}
        )
        from app.routes.attendance import attendance_day_key
        day_key = attendance_day_key(org_id, wid, project_id, d)   # FG-635/640 (PWA-02)
        site_update = {"$inc": {"version": 1}, "$set": {
            "status": status, "project_id": project_id, "updated_at": now, "note": "",
            **(paused if status in labor.PRESENT_STATUSES else {})}}
        if existing_att:
            # FG-663: same status on the same object → nothing to write (a plain save on a
            # closed day is harmless); a CHANGE on a closed day is refused for this worker
            if existing_att.get("status") == status and existing_att.get("project_id") == project_id:
                continue
            locked = await attendance_void.correction_locked(tenant, existing_att)
            if locked:
                refused.append({"worker_id": wid, "status": 409, "error_code": "CORRECTION_OR_REVERSAL_REQUIRED",
                                "relies_on": locked, "entry_id": existing_att.get("id")})
                workers[-1]["status"] = existing_att.get("status")     # the list shows what stands
                continue
            await tenant.attendance_entries.update_one({"id": existing_att["id"]}, site_update)
        else:
            try:
                await tenant.attendance_entries.insert_one({
                    "id": str(uuid.uuid4()),
                    "org_id": org_id,
                    "date": d,
                    "project_id": project_id,
                    "user_id": wid,
                    "status": status,
                    "note": "",
                    "marked_at": now,
                    "marked_by_user_id": user["id"],
                    "source": "TechPortal",
                    "attendance_day_key": day_key,
                    **(paused if status in labor.PRESENT_STATUSES else {}),
                })
            except DuplicateKeyError:
                # a concurrent save marked the same worker and day first: already marked —
                # this save updates it, exactly as when the entry was found above (FG-663 lock)
                won = await tenant.attendance_entries.find_one(
                    {"org_id": org_id, "attendance_day_key": day_key}, {"_id": 0})
                if won and won.get("status") != status:
                    locked = await attendance_void.correction_locked(tenant, won)
                    if locked:
                        refused.append({"worker_id": wid, "status": 409,
                                        "error_code": "CORRECTION_OR_REVERSAL_REQUIRED",
                                        "relies_on": locked, "entry_id": won.get("id")})
                        continue
                    await tenant.attendance_entries.update_one(
                        {"org_id": org_id, "attendance_day_key": day_key}, site_update)

    for wid in set(fresh) - {r.get("worker_id") for r in refused}:
        await paused_object.audit_presence(user, project_id, d, wid, paused, "technician")
    for r in refused:                            # FG-661: each refusal is on record
        await attendance_void.audit_refusal(user, r, project_id, d)
    # Workers who were in the previous roster but not in the new list: VOID (FG-650)
    if to_void:
        await attendance_void.void_attendance(tenant, user, to_void, reason)
    for w in (prev_roster or {}).get("workers", []):
        if w.get("worker_id") in kept_ids:
            workers.append(w)                    # still present (in use) — still on the list

    # Also save/update roster
    existing_roster = await tenant.site_daily_rosters.find_one({"org_id": org_id, "project_id": project_id, "date": d})
    if existing_roster:
        await tenant.site_daily_rosters.update_one({"id": existing_roster["id"]}, {"$set": {
            "workers": workers, "updated_at": now,
        }})
    else:
        await tenant.site_daily_rosters.insert_one({
            "id": str(uuid.uuid4()), "org_id": org_id, "project_id": project_id,
            "date": d, "workers": workers,
            "created_by": user["id"], "created_at": now, "updated_at": now,
        })

    # Count present (Present/Late only)
    present_count = sum(1 for w in workers if w["status"] in ("Present", "Late"))

    return {
        "project_id": project_id,
        "date": d,
        "total": len(workers),
        "present": present_count,
        "workers": workers,
        "refused": refused,
    }


@router.post("/technician/site/{project_id}/roster")
async def save_roster(project_id: str, data: RosterSubmit, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    d = data.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()

    workers = [{"worker_id": w.get("worker_id") or w.get("id", ""), "worker_name": w.get("worker_name") or w.get("name", "")} for w in data.workers if w.get("worker_id") or w.get("id")]

    existing = await tenant.site_daily_rosters.find_one({"org_id": org_id, "project_id": project_id, "date": d})
    if existing:
        await tenant.site_daily_rosters.update_one({"id": existing["id"]}, {"$set": {
            "workers": workers, "updated_at": now,
        }})
        return await tenant.site_daily_rosters.find_one({"id": existing["id"]}, {"_id": 0})

    doc = {
        "id": str(uuid.uuid4()), "org_id": org_id, "project_id": project_id,
        "date": d, "workers": workers,
        "created_by": user["id"], "created_at": now, "updated_at": now,
    }
    await tenant.site_daily_rosters.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}


@router.get("/technician/site/{project_id}/roster/suggestions")
async def roster_suggestions(project_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    now = datetime.now(timezone.utc)
    cutoff = (now - __import__("datetime").timedelta(days=14)).isoformat()

    # Recent workers from work_sessions + rosters
    recent_ids = set()
    recent = []

    # From past rosters
    past_rosters = await tenant.site_daily_rosters.find(
        {"org_id": org_id, "project_id": project_id, "date": {"$gte": cutoff[:10]}},
        {"_id": 0, "workers": 1},
    ).to_list(30)
    for r in past_rosters:
        for w in r.get("workers", []):
            wid = w.get("worker_id")
            if wid and wid not in recent_ids:
                recent_ids.add(wid)
                recent.append({"worker_id": wid, "worker_name": w.get("worker_name", ""), "source": "recent"})

    # From work_sessions
    sessions = await tenant.work_sessions.find(
        {"org_id": org_id, "site_id": project_id, "started_at": {"$gte": cutoff}},
        {"_id": 0, "worker_id": 1, "worker_name": 1},
    ).to_list(500)
    for s in sessions:
        wid = s.get("worker_id")
        if wid and wid not in recent_ids:
            recent_ids.add(wid)
            recent.append({"worker_id": wid, "worker_name": s.get("worker_name", ""), "source": "recent"})

    # All active employees
    all_employees = []
    profiles = await tenant.employee_profiles.find(
        {"org_id": org_id, "active": True}, {"_id": 0, "user_id": 1}
    ).to_list(200)
    profile_ids = {p["user_id"] for p in profiles}

    users = await tenant.users.find(
        {"org_id": org_id, "id": {"$in": list(profile_ids)}},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1},
    ).to_list(200)
    for u in users:
        name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
        all_employees.append({"worker_id": u["id"], "worker_name": name, "source": "all"})

    # If no profiles, fall back to all org users
    if not all_employees:
        all_users = await tenant.users.find(
            {"org_id": org_id},
            {"_id": 0, "id": 1, "first_name": 1, "last_name": 1},
        ).to_list(200)
        for u in all_users:
            name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
            all_employees.append({"worker_id": u["id"], "worker_name": name, "source": "all"})

    return {"recent": recent, "all": all_employees}


@router.post("/technician/site/{project_id}/roster/copy-yesterday")
async def copy_yesterday_roster(project_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()

    # Find most recent roster before today
    prev = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": {"$lt": today}},
        {"_id": 0}, sort=[("date", -1)],
    )
    if not prev or not prev.get("workers"):
        raise HTTPException(status_code=404, detail="No previous roster found")

    existing = await tenant.site_daily_rosters.find_one({"org_id": org_id, "project_id": project_id, "date": today})
    if existing:
        await tenant.site_daily_rosters.update_one({"id": existing["id"]}, {"$set": {
            "workers": prev["workers"], "updated_at": now,
        }})
        return await tenant.site_daily_rosters.find_one({"id": existing["id"]}, {"_id": 0})

    doc = {
        "id": str(uuid.uuid4()), "org_id": org_id, "project_id": project_id,
        "date": today, "workers": prev["workers"],
        "created_by": user["id"], "created_at": now, "updated_at": now,
    }
    await tenant.site_daily_rosters.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}


# ── Roster: Enriched + Available People ────────────────────────────

@router.get("/technician/site/{project_id}/roster/enriched")
async def get_enriched_roster(project_id: str, user: dict = Depends(get_current_user)):
    """Get today's roster with profile info (photo, position, daily hours)."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    doc = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": today}, {"_id": 0}
    )
    workers_raw = doc.get("workers", []) if doc else []

    # Get attendance status for all workers
    raw_ids = [w.get("worker_id", "") for w in workers_raw if w.get("worker_id")]
    att_map = {}
    if raw_ids:
        # Р166 / FLOW-013: the status on THIS object (the hours below are the day's total)
        att_entries = await tenant.attendance_entries.find(
            {"org_id": org_id, "date": today, "project_id": project_id, "user_id": {"$in": raw_ids}},
            {"_id": 0, "user_id": 1, "status": 1},
        ).to_list(None)
        att_map = {e["user_id"]: e["status"] for e in att_entries}

    workers = []
    for w in workers_raw:
        wid = w.get("worker_id", "")
        # Get profile
        profile = await tenant.employee_profiles.find_one(
            {"org_id": org_id, "user_id": wid},
            {"_id": 0, "avatar_url": 1, "position": 1, "role": 1},
        )
        # Get avatar from users collection (primary source)
        user_doc = await tenant.users.find_one(
            {"id": wid}, {"_id": 0, "avatar_url": 1}
        )
        avatar = (user_doc or {}).get("avatar_url") or (profile or {}).get("avatar_url")
        # Get today's hours: ALL projects for this worker (cross-project total)
        all_today = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "worker_id": wid, "date": today},
            {"_id": 0, "hours": 1, "project_id": 1},
        ).to_list(50)
        day_total = round(sum(r.get("hours", 0) for r in all_today), 2)
        this_project_hours = round(sum(r.get("hours", 0) for r in all_today if r.get("project_id") == project_id), 2)
        normal_hours = min(day_total, 8)
        overtime_hours = round(max(day_total - 8, 0), 2)
        multi_project = len(set(r.get("project_id") for r in all_today if r.get("project_id"))) > 1

        workers.append({
            "worker_id": wid,
            "worker_name": w.get("worker_name", ""),
            "avatar_url": avatar,
            "position": (profile or {}).get("position") or (profile or {}).get("role", ""),
            "status": att_map.get(wid) or w.get("status", "Present"),
            "total_hours": day_total,
            "this_project_hours": this_project_hours,
            "normal_hours": normal_hours,
            "overtime_hours": overtime_hours,
            "has_overtime": overtime_hours > 0,
            "multi_project": multi_project,
        })

    return {"workers": workers, "total": len(workers), "date": today}


@router.get("/technician/site/{project_id}/roster/available")
async def get_available_people(project_id: str, user: dict = Depends(get_current_user)):
    """Get all active employees NOT already in today's roster for this site."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Current roster IDs
    doc = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": today}, {"_id": 0, "workers": 1}
    )
    existing_ids = {w.get("worker_id") for w in (doc or {}).get("workers", [])}

    # Recent workers on this site (last 14 days)
    cutoff = (datetime.now(timezone.utc) - __import__("datetime").timedelta(days=14)).strftime("%Y-%m-%d")
    recent_ids = set()
    past_rosters = await tenant.site_daily_rosters.find(
        {"org_id": org_id, "project_id": project_id, "date": {"$gte": cutoff}},
        {"_id": 0, "workers": 1},
    ).to_list(30)
    for r in past_rosters:
        for w in r.get("workers", []):
            recent_ids.add(w.get("worker_id"))

    # All active profiles
    profiles = await tenant.employee_profiles.find(
        {"org_id": org_id, "active": True},
        {"_id": 0, "user_id": 1, "avatar_url": 1, "position": 1, "role": 1},
    ).to_list(200)
    profile_map = {p["user_id"]: p for p in profiles}
    profile_ids = set(profile_map.keys())
    positions_set = set()

    # All org users (with avatar from users collection)
    all_users = await tenant.users.find(
        {"org_id": org_id},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "avatar_url": 1},
    ).to_list(200)

    available = []
    for u in all_users:
        uid = u["id"]
        if uid in existing_ids:
            continue
        p = profile_map.get(uid, {})
        name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
        pos = p.get("position") or p.get("role", "")
        if pos:
            positions_set.add(pos)
        available.append({
            "worker_id": uid,
            "worker_name": name,
            "avatar_url": u.get("avatar_url") or p.get("avatar_url"),
            "position": pos,
            "has_profile": uid in profile_ids,
            "recent_on_site": uid in recent_ids,
        })

    available.sort(key=lambda x: (0 if x["recent_on_site"] else 1, x["worker_name"]))
    return {"available": available, "total": len(available), "positions": sorted(positions_set)}


@router.post("/technician/site/{project_id}/roster/remove-worker")
async def remove_worker_from_roster(project_id: str, data: dict, user: dict = Depends(get_current_user)):
    """Remove a single worker from today's roster."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    worker_id = data.get("worker_id")
    if not worker_id:
        raise HTTPException(status_code=400, detail="worker_id required")

    doc = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": today}
    )
    if not doc:
        raise HTTPException(status_code=404, detail="No roster for today")

    now = datetime.now(timezone.utc).isoformat()
    new_workers = [w for w in doc.get("workers", []) if w.get("worker_id") != worker_id]
    await tenant.site_daily_rosters.update_one({"id": doc["id"]}, {"$set": {"workers": new_workers, "updated_at": now}})
    return {"ok": True, "remaining": len(new_workers)}


@router.post("/technician/site/{project_id}/roster/add-workers")
async def add_workers_to_roster(project_id: str, data: dict, user: dict = Depends(get_current_user)):
    """Add workers to today's roster (without replacing existing ones)."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    new_workers = data.get("workers", [])
    if not new_workers:
        raise HTTPException(status_code=400, detail="workers list required")

    now = datetime.now(timezone.utc).isoformat()
    doc = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": today}
    )

    if doc:
        existing = doc.get("workers", [])
        existing_ids = {w.get("worker_id") for w in existing}
        for nw in new_workers:
            if nw.get("worker_id") not in existing_ids:
                existing.append({"worker_id": nw["worker_id"], "worker_name": nw.get("worker_name", "")})
        await tenant.site_daily_rosters.update_one({"id": doc["id"]}, {"$set": {"workers": existing, "updated_at": now}})
    else:
        import uuid as _uuid
        doc = {
            "id": str(_uuid.uuid4()), "org_id": org_id, "project_id": project_id,
            "date": today, "workers": [{"worker_id": w["worker_id"], "worker_name": w.get("worker_name", "")} for w in new_workers],
            "created_by": user["id"], "created_at": now, "updated_at": now,
        }
        await tenant.site_daily_rosters.insert_one(doc)

    result = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": today}, {"_id": 0}
    )
    return {k: v for k, v in result.items() if k != "_id"}


# ── Daily Report (DRAFT — NO work_sessions) ───────────────────────

REPORT_AUTO_PRESENCE = "report_auto_presence"


# FG-641: the setting is read by the ONE presence check (LAB-R96: labor_report_service).
report_auto_presence_enabled = labor.report_auto_presence_enabled


async def set_report_auto_presence(user, enabled: bool) -> None:
    """FG-641: switched only by the platform administrator (PUT /api/feature-flags), with an
    AuditEvent — Krum's answer to D21."""
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    tenant = _tenant(user)
    stamp = datetime.now(timezone.utc).isoformat()
    await tenant.feature_flags.update_one(
        {"org_id": user["org_id"], "module_code": REPORT_AUTO_PRESENCE},
        {"$set": {"enabled": bool(enabled), "updated_at": stamp, "updated_by": user["id"]},
         "$setOnInsert": {"created_at": stamp}}, upsert=True)
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action="attendance.report_auto_presence_set", source_flow="FLOW-013",
        retention_class=RETENTION_R1_CRITICAL_BUSINESS, entity_type="feature_flag",
        entity_id=REPORT_AUTO_PRESENCE, reason=None, structured_diff={"enabled": bool(enabled)},
        effective_role_assignments=[user.get("role") or ""], idempotency_key=None,
        source_channel="feature_flags"))


async def _audit_auto_presence(user, project_id, date, ap):
    # RC90 WP-03: the one AuditEvent of the presence В1 creates (shared with every path)
    await labor.audit_auto_presence(user, project_id, date, ap)


async def _insert_auto_attendance(tenant, kw, entry):
    """FG-635: duplicate day key = already marked. Inside the offline transaction the error
    must abort it (the batch item is then retried and finds the entry), so it is re-raised."""
    try:
        await tenant.attendance_entries.insert_one(entry, **kw)
    except DuplicateKeyError:
        if kw.get("session") is not None:
            raise


@router.post("/technician/daily-report")
async def submit_daily_report(data: DailyReportSubmit, request: Request, user: dict = Depends(get_current_user)):
    """
    DRAFT ONLY: Saves to employee_daily_reports with status=Draft.
    work_sessions are created on APPROVE, not here.
    See /app/memory/SOURCE_OF_TRUTH.md for full policy.
    LAB-R96: every check and the write go through labor_report_service ("Отчет на труда");
    an ``Idempotency-Key`` header makes a repeated submit return the first answer.
    """
    return await submit_daily_report_core(data, user,
                                          idempotency_key=request.headers.get("Idempotency-Key"))


async def submit_daily_report_core(data: DailyReportSubmit, user: dict, sync_stamp: Optional[dict] = None,
                                   idempotency_key: Optional[str] = None):
    """The daily-report write (the route above and the PWA-02 offline sync).

    ``sync_stamp`` (PWA-02 only, additive): the offline record's fields — every draft is
    inserted already carrying ``sync_local_id`` (+ ``sync_entry_index``), and all writes run in
    ONE transaction, so a crash or a stale takeover can never leave an untagged duplicate
    (AUDIT-2 PWA92-M1). Without it the online path behaves exactly as before.
    """
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = data.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()

    project = await tenant.projects.find_one({"id": data.project_id, "org_id": org_id})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # LAB-R96: a repeated submit with the same Idempotency-Key answers with what it wrote
    if idempotency_key and not sync_stamp:
        prev = await labor.lines_by_idempotency(tenant, org_id, user["id"], idempotency_key)
        if prev:
            return {"report_id": None, "draft_report_ids": [d["id"] for d in prev], "roster_id": None,
                    "missing_smr_created": [], "total_hours": round(sum(d.get("hours", 0) for d in prev), 2),
                    "hours_warnings": [], "attendance_warnings": [], "idempotent_replay": True}

    # Get roster for validation
    roster = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": data.project_id, "date": today}, {"_id": 0}
    )

    # LAB-R96 (Р100): ONE service runs every check for every entry before anything is written —
    # who may report for whom, project writable (PRJ-01), backdate (FLOW-014), presence on THIS
    # object (FG-641 / FLOW-013, HARD BLOCK; auto presence only with report_auto_presence ON)
    # and "Вече има отчет" (one line per person × day × project × activity).
    attendance_warnings = []
    plans = await labor.plan_lines(
        user, data.project_id, today,
        [{"worker_id": entry.worker_id or user["id"], "worker_name": entry.worker_name,
          "activity": entry.smr_type, "hours": entry.hours} for entry in data.entries],
        reason=data.general_notes or " ".join(e.notes or "" for e in data.entries).strip() or None,
        sync=bool(sync_stamp), allow_auto_presence=True, late_request=data.late_request,
        over_8_confirmed=data.over_8_confirmed,                 # Р182/Р183: the same question here
        pause_reason=data.pause_reason)                         # Р203
    auto_presence = [p["auto_presence"] for p in plans if p.get("auto_presence")]
    # RC90 WP-03: a late request („Закъснял — чака офиса", Р61(3)) writes only its lines —
    # no presence, no „ново СМР", no work_report summary until the office confirms it
    late = any(p.get("date_mode") == "late" for p in plans)

    roster_ids = set()
    if roster:
        roster_ids = {w.get("worker_id") for w in roster.get("workers", [])}

    # Get known SMR types
    known_types = set()
    budgets = await tenant.activity_budgets.find(
        {"org_id": org_id, "project_id": data.project_id}, {"_id": 0, "type": 1}
    ).to_list(100)
    for b in budgets:
        known_types.add(b["type"].lower())
    offers = await tenant.offers.find(
        {"org_id": org_id, "project_id": data.project_id}, {"_id": 0, "lines": 1}
    ).to_list(50)
    for o in offers:
        for ln in o.get("lines", []):
            t = ln.get("activity_type") or ln.get("activity_name", "")
            if t:
                known_types.add(t.lower())
    analyses = await tenant.smr_analyses.find(
        {"org_id": org_id, "project_id": data.project_id}, {"_id": 0, "lines": 1}
    ).to_list(50)
    for a in analyses:
        for ln in a.get("lines", []):
            if ln.get("smr_type"):
                known_types.add(ln["smr_type"].lower())

    missing_smr_created = []
    draft_ids = []
    drafts_written = []
    report = {}

    async def _write(session):
        # may run more than once (a transaction retry): start clean every time
        kw = {} if session is None else {"session": session}
        missing_smr_created.clear()
        draft_ids.clear()
        drafts_written.clear()
        report.clear()

        for entry_index, entry in enumerate(data.entries):
            wid = entry.worker_id or user["id"]

            # Validate worker is in roster (if roster exists)
            if roster_ids and wid not in roster_ids and wid != user["id"]:
                raise HTTPException(status_code=400, detail=f"Worker {wid} not in today's roster")

            # Get worker name
            worker_name = entry.worker_name
            if not worker_name and roster:
                for rw in roster.get("workers", []):
                    if rw.get("worker_id") == wid:
                        worker_name = rw.get("worker_name", "")
                        break
            if not worker_name:
                worker_name = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip()

            # Determine SMR source
            smr_source = "known" if entry.smr_type.lower() in known_types else "manual"

            # Create DRAFT in employee_daily_reports
            is_admin_entry = user["role"] in ["Admin", "Owner", "SiteManager"]
            draft = {
                "id": str(uuid.uuid4()),
                "org_id": org_id,
                "project_id": data.project_id,
                "date": today,
                "worker_id": wid,
                "worker_name": worker_name,
                "smr_type": entry.smr_type,
                "smr_subtype": entry.smr_subtype or "",
                "hours": round(entry.hours, 2),
                "notes": entry.notes or "",
                "location_id": entry.location_id,
                "smr_source": smr_source,
                "status": "Draft",
                "submitted_by": user["id"],
                "created_by": user["id"],
                "entered_by_admin": is_admin_entry,
                "entry_mode": "admin_field_portal" if is_admin_entry else "technician_portal",
                "labor_key": plans[entry_index]["key"],
                "created_at": now,
                "updated_at": now,
            }
            if idempotency_key:
                draft["idempotency_key"] = idempotency_key
            if sync_stamp:
                draft.update(sync_stamp)
                draft["sync_entry_index"] = entry_index
            draft.update(labor.rc90_fields(user, plans[entry_index], now))      # RC90 WP-03
            await labor.insert_line(tenant, draft, session=session)
            draft_ids.append(draft["id"])
            drafts_written.append(draft)
            if late:
                continue

            # Auto-create attendance_entry if not exists (report = present).
            # FG-640 (FLOW-013): per worker, OBJECT and day — a report on a second object
            # creates that object's entry (4 h here + 4 h there = two entries, 8 h summed).
            existing_att = await tenant.attendance_entries.find_one(
                {"org_id": org_id, "date": today, "user_id": wid, "project_id": data.project_id}, **kw
            )
            auto = next((ap for ap in auto_presence if ap["worker_id"] == wid), None)
            if not existing_att and auto:
                # RC90 WP-03 — В1: the presence the report creates is ``source=report``
                await _insert_auto_attendance(tenant, kw, labor.auto_presence_doc(
                    user, data.project_id, today, wid, now, auto.get("paused")))

            # Check if SMR type is unknown → create missing_smr
            if smr_source == "manual":
                ms = {
                    "id": str(uuid.uuid4()),
                    "org_id": org_id,
                    "project_id": data.project_id,
                    "project_name": project.get("name", ""),
                    "smr_type": entry.smr_type,
                    "activity_type": entry.smr_type,
                    "activity_subtype": entry.smr_subtype or "",
                    "qty": entry.hours,
                    "unit": "часа",
                    "source": "mobile",
                    "status": "reported",
                    "urgency_type": "emergency",
                    "emergency_reason": "Въведено от терена",
                    "notes": entry.notes,
                    "created_at": now,
                    "updated_at": now,
                    "created_by": user["id"],
                    "created_by_name": worker_name,
                    "attachments": [],
                    "client_approval": None,
                    "ai_estimated_price": None,
                    "ai_price_breakdown": None,
                    "offer_line_ids": [],
                    "linked_extra_work_id": None,
                    "linked_offer_id": None,
                    "linked_change_order_id": None,
                }
                await tenant.missing_smr.insert_one(ms, **kw)
                missing_smr_created.append(ms["id"])

        if late:
            return
        # Create/update work_report summary
        total_hours = round(sum(e.hours for e in data.entries), 2)
        report.update({
            "id": str(uuid.uuid4()),
            "org_id": org_id,
            "project_id": data.project_id,
            "user_id": user["id"],
            "date": today,
            "submitted_by": user["id"],
            "submitted_at": now,
            "entries_count": len(data.entries),
            "total_hours": total_hours,
            "general_notes": data.general_notes,
            "photos": data.photos,
            "source": "technician_mobile",
            "status": "Draft",
        })
        existing_report = await tenant.work_reports.find_one(
            {"org_id": org_id, "project_id": data.project_id, "user_id": user["id"], "date": today}, **kw
        )
        if existing_report:
            await tenant.work_reports.update_one({"id": existing_report["id"]}, {"$set": {
                "entries_count": report["entries_count"], "total_hours": total_hours,
                "general_notes": report["general_notes"], "photos": report["photos"],
                "submitted_at": now, "status": "Draft",
            }}, **kw)
            report["id"] = existing_report["id"]
        else:
            await tenant.work_reports.insert_one(report, **kw)

    if sync_stamp:
        from app.services.invoice_line_lock import run_transaction
        await run_transaction(tenant, _write)
    else:
        await _write(None)
    total_hours = round(sum(e.hours for e in data.entries), 2)
    for ap in ([] if late else auto_presence):
        await _audit_auto_presence(user, data.project_id, today, ap)
    for d in drafts_written:
        await labor.audit(user, "labor_line.created", d, {"after": labor.line_summary(d)},
                          idempotency_key=idempotency_key or (sync_stamp or {}).get("sync_local_id"),
                          source_channel="offline_sync" if sync_stamp else "technician")
        await labor.audit_date_mode(user, d)

    # Hours warnings per unique worker
    hours_warnings = []
    try:
        from app.routes.daily_reports import check_employee_hours
        seen_workers = set()
        for entry in data.entries:
            wid = entry.worker_id or user["id"]
            if wid not in seen_workers:
                seen_workers.add(wid)
                hw = await check_employee_hours(org_id, wid, today)
                if hw["level"] != "ok":
                    hw["worker_name"] = entry.worker_name or wid
                    hours_warnings.append(hw)
    except Exception:
        pass

    return {
        "report_id": report.get("id"),
        "late_request": late,
        "draft_report_ids": draft_ids,
        "roster_id": roster["id"] if roster else None,
        "missing_smr_created": missing_smr_created,
        "total_hours": total_hours,
        "hours_warnings": hours_warnings,
        "attendance_warnings": attendance_warnings,
    }


# ── Quick SMR ──────────────────────────────────────────────────────

@router.post("/technician/quick-smr", status_code=201)
async def quick_smr(data: QuickSMR, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    project = await tenant.projects.find_one({"id": data.project_id, "org_id": org_id})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    now = datetime.now(timezone.utc).isoformat()
    ms = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "project_id": data.project_id,
        "project_name": project.get("name", ""),
        "smr_type": data.smr_type,
        "activity_type": data.smr_type,
        "notes": data.description,
        "qty": data.qty,
        "unit": data.unit,
        "source": "mobile",
        "status": "reported",
        "urgency_type": "emergency",
        "emergency_reason": "Ново от терена",
        "location_id": data.location_id,
        "attachments": [{"media_id": p, "url": f"/api/media/file/{p}", "filename": ""} for p in data.photos],
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
        "created_by_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip(),
        "client_approval": None,
        "ai_estimated_price": None,
        "ai_price_breakdown": None,
        "offer_line_ids": [],
        "linked_extra_work_id": None,
        "linked_offer_id": None,
        "linked_change_order_id": None,
    }
    await tenant.missing_smr.insert_one(ms)
    return {"missing_smr_id": ms["id"]}


# ── Material Request ───────────────────────────────────────────────

# RC90 WP-03: DEPRECATED — the new homes are WP-05 (заявки, ``/material-requests``) and WP-07
# (бонове / разходи). Kept working until those land; removed only then (MASTER_PLAN_90 WP-03).
@router.post("/technician/material-request", status_code=201, deprecated=True)
async def material_request(data: MaterialRequestSubmit, request: Request, user: dict = Depends(get_current_user)):
    """BOT2-11 (Р181): the old phone route writes through the ONE request service (WP-05) — a
    number and status „чака" at once, the same rights, never a draft without a number. The old
    client sends no Idempotency-Key, so one is made for it (each send is its own request)."""
    from app.routes.procurement import get_next_request_number
    from app.services.deliveries import common as wp05, requests as wp05_rq
    tenant = _tenant(user)
    body = {"project_id": data.project_id, "source_channel": "phone",
            "needed_when": "today" if data.urgent else None,
            "notes": "Спешна заявка от терена" if data.urgent else None,
            "lines": [{"material_name": i.item_name, "qty_requested": i.qty, "unit": i.unit, "notes": i.notes or ""}
                      for i in data.items]}
    await wp05_rq.precheck_create(tenant, user, body)
    op = wp05.KeyedOp(tenant, user, "material_request.create",
                      request.headers.get("Idempotency-Key") or str(uuid.uuid4()))

    async def write():
        return await wp05_rq.create_request(tenant, user, body, op, await get_next_request_number(user["org_id"]))
    req = await op.run({"body": body}, write)
    return {"request_id": req["id"], "request_number": req["request_number"], "status": req["status"]}


# ── Photo Invoice ──────────────────────────────────────────────────

# RC90 WP-03: DEPRECATED — the new homes are WP-05 (заявки, ``/material-requests``) and WP-07
# (бонове / разходи). Kept working until those land; removed only then (MASTER_PLAN_90 WP-03).
@router.post("/technician/photo-invoice", status_code=201, deprecated=True)
async def photo_invoice(
    file: UploadFile = File(...),
    project_id: str = Form(...),
    description: str = Form(""),
    amount: float = Form(0),
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    org_id = user["org_id"]
    now = datetime.now(timezone.utc).isoformat()

    # Upload file
    content = await file.read()
    ext = file.filename.split(".")[-1] if "." in file.filename else "jpg"
    media_id = str(uuid.uuid4())
    filename = f"{media_id}.{ext}"

    from pathlib import Path
    upload_dir = Path("/app/backend/uploads")
    upload_dir.mkdir(parents=True, exist_ok=True)
    with open(upload_dir / filename, "wb") as f:
        f.write(content)

    media = {
        "id": media_id, "org_id": org_id, "owner_user_id": user["id"],
        "filename": file.filename, "stored_filename": filename,
        "url": f"/api/media/file/{filename}", "content_type": file.content_type or "image/jpeg",
        "file_size": len(content), "context_type": "project", "context_id": project_id,
        "created_at": now,
    }
    await tenant.media_files.insert_one(media)

    # Create pending expense
    expense = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "project_id": project_id,
        "submitted_by": user["id"],
        "submitted_by_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip(),
        "submitted_at": now,
        "media_id": media_id,
        "media_url": media["url"],
        "description": description,
        "amount": amount,
        "currency": "EUR",   # FIX-SEC-06: amounts are entered in EUR (money() in the UI)
        "status": "pending_approval",
        "approved_by": None,
        "approved_at": None,
        "rejection_reason": None,
        "expense_id": None,
        "created_at": now,
    }
    await tenant.pending_expenses.insert_one(expense)
    return {"expense_id": expense["id"], "media_id": media_id}


# ── Pending Expenses (Admin) ───────────────────────────────────────

# RC90 WP-03: DEPRECATED — the new homes are WP-05 (заявки, ``/material-requests``) and WP-07
# (бонове / разходи). Kept working until those land; removed only then (MASTER_PLAN_90 WP-03).
@router.get("/pending-expenses", deprecated=True)
async def list_pending_expenses(status: str = "pending_approval", user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    items = await tenant.pending_expenses.find(
        {"org_id": user["org_id"], "status": status}, {"_id": 0}
    ).sort("submitted_at", -1).to_list(200)
    return {"items": items, "total": len(items)}


# RC90 WP-03: DEPRECATED — the new homes are WP-05 (заявки, ``/material-requests``) and WP-07
# (бонове / разходи). Kept working until those land; removed only then (MASTER_PLAN_90 WP-03).
@router.put("/pending-expenses/{expense_id}/approve", deprecated=True)
async def approve_expense(expense_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    ex = await tenant.pending_expenses.find_one({"id": expense_id, "org_id": user["org_id"]})
    if not ex:
        raise HTTPException(status_code=404, detail="Expense not found")
    now = datetime.now(timezone.utc).isoformat()
    await tenant.pending_expenses.update_one({"id": expense_id}, {"$set": {
        "status": "approved", "approved_by": user["id"], "approved_at": now,
    }})
    return await tenant.pending_expenses.find_one({"id": expense_id}, {"_id": 0})


# RC90 WP-03: DEPRECATED — the new homes are WP-05 (заявки, ``/material-requests``) and WP-07
# (бонове / разходи). Kept working until those land; removed only then (MASTER_PLAN_90 WP-03).
@router.put("/pending-expenses/{expense_id}/reject", deprecated=True)
async def reject_expense(expense_id: str, reason: str = "", user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    ex = await tenant.pending_expenses.find_one({"id": expense_id, "org_id": user["org_id"]})
    if not ex:
        raise HTTPException(status_code=404, detail="Expense not found")
    now = datetime.now(timezone.utc).isoformat()
    await tenant.pending_expenses.update_one({"id": expense_id}, {"$set": {
        "status": "rejected", "approved_by": user["id"], "approved_at": now, "rejection_reason": reason,
    }})
    return await tenant.pending_expenses.find_one({"id": expense_id}, {"_id": 0})


# ── Equipment ──────────────────────────────────────────────────────

@router.get("/technician/my-equipment")
async def my_equipment(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    items = await tenant.equipment_assignments.find(
        {"org_id": user["org_id"], "assigned_to": user["id"], "status": "active"},
        {"_id": 0},
    ).to_list(100)
    return {"items": items, "total": len(items)}


@router.post("/technician/request-equipment", status_code=201)
async def request_equipment(data: EquipmentRequest, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    now = datetime.now(timezone.utc).isoformat()
    req = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": data.project_id,
        "requested_by": user["id"],
        "item_id": data.item_id,
        "item_description": data.item_description,
        "needed_from": data.needed_from,
        "needed_to": data.needed_to,
        "notes": data.notes,
        "status": "pending",
        "created_at": now,
    }
    await tenant.equipment_requests.insert_one(req)
    return {"request_id": req["id"]}


# ── Draft Editing ──────────────────────────────────────────────────

class DraftLineUpdate(BaseModel):
    smr_type: Optional[str] = None
    hours: Optional[float] = None
    notes: Optional[str] = None
    over_8_confirmed: bool = False              # RC90 WP-03 (Р182): as on the report itself
    pause_reason: Optional[str] = None          # Р203: why on a paused object



@router.post("/technician/site/{project_id}/check-remove-worker")
async def check_remove_worker(project_id: str, data: dict, user: dict = Depends(get_current_user)):
    """Check if worker has reports for this project+date before removal."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    worker_id = data.get("worker_id", "")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    drafts = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": worker_id,
         "status": {"$in": ["Draft"]}},
        {"_id": 0, "id": 1, "smr_type": 1, "hours": 1},
    ).to_list(50)

    submitted = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": worker_id,
         "status": {"$in": ["Submitted", "SUBMITTED"]}},
        {"_id": 0, "id": 1},
    ).to_list(50)

    approved = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": worker_id,
         "status": {"$in": ["Approved", "APPROVED"]}},
        {"_id": 0, "id": 1},
    ).to_list(50)

    return {
        "worker_id": worker_id,
        "has_reports": len(drafts) + len(submitted) + len(approved) > 0,
        "draft_count": len(drafts),
        "submitted_count": len(submitted),
        "approved_count": len(approved),
        "can_auto_remove": len(submitted) == 0 and len(approved) == 0,
    }


@router.post("/technician/site/{project_id}/remove-worker-with-drafts")
async def remove_worker_with_drafts(project_id: str, data: dict, user: dict = Depends(get_current_user)):
    """Remove worker from attendance AND delete their Draft reports for today."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    worker_id = data.get("worker_id", "")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()

    # Check no submitted/approved reports
    blocking = await tenant.employee_daily_reports.count_documents(
        {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": worker_id,
         "status": {"$in": ["Submitted", "SUBMITTED", "Approved", "APPROVED"]}}
    )
    if blocking > 0:
        raise HTTPException(status_code=400, detail="Работникът има подаден или одобрен отчет. Първо коригирайте отчета.")
    # FG-655: a report the office already has keeps status "Draft" but carries the approval
    # state — never voided from the field
    in_office = await tenant.employee_daily_reports.count_documents(
        {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": worker_id,
         "approval_status": {"$in": ["SUBMITTED", "APPROVED"]}})
    if in_office:
        raise HTTPException(status_code=409, detail={
            "error_code": "REPORT_SUBMITTED",
            "message": "Отчетът вече е подаден/одобрен в офиса — корекцията минава през отчета"})

    # FG-650: VOID (never delete) the Draft reports and then the presence, with a reason
    from app.services import attendance_void
    reason = (data.get("reason") or "").strip() or attendance_void.DEFAULT_ROSTER_REASON
    drafts = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": worker_id,
         "status": {"$in": ["Draft"]}}, {"_id": 0}).to_list(100)
    entries = await tenant.attendance_entries.find(
        {"org_id": org_id, "project_id": project_id, "date": today, "user_id": worker_id},
        {"_id": 0}).to_list(50)
    draft_ids = [r["id"] for r in drafts]
    for e in entries:
        locked = await attendance_void.correction_locked(tenant, e)      # FG-659
        if locked:
            raise attendance_void.refuse_locked(e, locked)
        why = await attendance_void.attendance_in_use(tenant, e, ignore_report_ids=draft_ids)
        if why:
            raise attendance_void.refuse_in_use(e, why)
    voided_reports = await attendance_void.void_reports(tenant, user, drafts, reason)
    await attendance_void.void_attendance(tenant, user, entries, reason)

    # Remove from roster
    roster = await tenant.site_daily_rosters.find_one(
        {"org_id": org_id, "project_id": project_id, "date": today}
    )
    if roster:
        new_workers = [w for w in roster.get("workers", []) if w.get("worker_id") != worker_id]
        await tenant.site_daily_rosters.update_one(
            {"id": roster["id"]},
            {"$set": {"workers": new_workers, "updated_at": now}}
        )

    return {
        "removed": True,
        "drafts_deleted": len(voided_reports),   # FG-650: voided, the rows stay
        "drafts_voided": len(voided_reports),
        "worker_id": worker_id,
    }



@router.get("/technician/site/{project_id}/my-drafts")
async def get_my_drafts(project_id: str, user: dict = Depends(get_current_user)):
    """Get current user's draft report entries for a project today."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    drafts = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "date": today,
         "status": {"$in": ["Draft", "Submitted"]},
         "submitted_by": user["id"]},
        {"_id": 0},
    ).sort("created_at", 1).to_list(200)
    return {"items": drafts, "total": len(drafts), "date": today}


@router.put("/technician/draft/{draft_id}")
async def update_draft(draft_id: str, data: DraftLineUpdate, user: dict = Depends(get_current_user)):
    """Edit a draft report line (only if still Draft status)."""
    tenant = _tenant(user)
    doc = await tenant.employee_daily_reports.find_one(
        {"id": draft_id, "org_id": user["org_id"]}
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Draft not found")
    if doc.get("status") not in ["Draft", "Submitted"]:
        raise HTTPException(status_code=400, detail="Cannot edit approved/rejected reports")
    # LAB-R96: through the service (a new activity is a new key → "Вече има отчет"; editor kept)
    return await labor.update_line(user, doc, {"smr_type": data.smr_type, "hours": data.hours,
                                               "notes": data.notes},
                                   over_8_confirmed=data.over_8_confirmed, pause_reason=data.pause_reason)


@router.delete("/technician/draft/{draft_id}")
async def delete_draft(draft_id: str, user: dict = Depends(get_current_user)):
    """Delete a draft report line (only if still Draft)."""
    tenant = _tenant(user)
    doc = await tenant.employee_daily_reports.find_one(
        {"id": draft_id, "org_id": user["org_id"]}
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Draft not found")
    if doc.get("status") not in ["Draft"]:
        raise HTTPException(status_code=400, detail="Can only delete Draft entries")
    # FG-650: voided with a reason and an AuditEvent — the row stays in history
    from app.services import attendance_void
    await attendance_void.void_reports(tenant, user, [doc], "Изтрит ред от черновата")
    return {"ok": True}



@router.get("/technician/worker-day-hours")
async def get_worker_day_hours(worker_ids: str, date: str = "", user: dict = Depends(get_current_user)):
    """Get total hours per worker across ALL projects for a given date."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    d = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    ids = [wid.strip() for wid in worker_ids.split(",") if wid.strip()]
    if not ids:
        return {"workers": {}, "date": d}

    reports = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "date": d, "worker_id": {"$in": ids}},
        {"_id": 0, "worker_id": 1, "hours": 1, "project_id": 1},
    ).to_list(500)

    result = {}
    for wid in ids:
        worker_reports = [r for r in reports if r.get("worker_id") == wid]
        total = round(sum(r.get("hours", 0) for r in worker_reports), 2)
        projects = len(set(r.get("project_id") for r in worker_reports if r.get("project_id")))
        result[wid] = {"total_hours": total, "projects_count": projects}

    return {"workers": result, "date": d}
