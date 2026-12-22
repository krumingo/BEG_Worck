"""
Attendance, Work Reports, Reminders & Notifications routes.
/api/attendance/*, /api/work-reports/*, /api/reminders/*, /api/notifications/*
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError
from typing import Optional, List
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import uuid

from app.db import db
from app.tenancy import project_team
from app.deps.auth import get_current_user
from app.utils.audit import log_audit
from app.tenancy.data_access import TenantData, all_tenant_ids
from app.services import labor_report_service as labor
from app.services import paused_object


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["attendance"])


def _team(user: dict):
    """W0-03E-A2 — the session user's tenant view of the authorization relation."""
    return project_team.tenant_for(db, user)


def _team_org(org_id: str):
    """Same relation, for a helper handed an already server-resolved ``org_id``."""
    return project_team.tenant_for_org(db, org_id)


# Constants
ATTENDANCE_STATUSES = ["Present", "Absent", "Late", "SickLeave", "Vacation"]
# RC90 WP-03 — FLOW-013 §Статуси за деня: the 12 canonical day statuses (codes + Bulgarian
# labels). The five old codes stay valid (``Absent`` ≈ „Няма го / за проверка", ``Late`` ≈ „На
# работа"), nothing stored is rewritten; the canonical ones are added to the accepted list.
ATTENDANCE_CANON_STATUSES = {
    "Present": "На работа",
    "OtherSite": "На друг обект",
    "ToCheck": "Няма го / за проверка",
    "Unexcused": "Самоотлъчка",
    "Vacation": "Платен отпуск",
    "UnpaidLeave": "Неплатен отпуск",
    "SickLeave": "Болничен",
    "DayOff": "Почивен ден",
    "BusinessTrip": "Командировка",
    "WeekendWork": "Работа събота/неделя",
    "Overtime": "Извънреден труд",
    "Other": "Друго",
}
ATTENDANCE_LEGACY_STATUSES = {"Absent": "Отсъства", "Late": "Закъснял"}
ATTENDANCE_STATUSES += [s for s in ATTENDANCE_CANON_STATUSES if s not in ATTENDANCE_STATUSES]
REPORT_STATUSES = ["Draft", "Submitted", "Approved", "Rejected"]
REMINDER_TYPES = ["MissingAttendance", "MissingWorkReport"]

# Models
class AttendanceMarkSelf(BaseModel):
    project_id: Optional[str] = None
    status: str = "Present"
    note: str = ""
    source: str = "Web"
    pause_reason: Optional[str] = None          # Р203: why on a paused object

class AttendanceMarkForUser(BaseModel):
    user_id: str
    project_id: Optional[str] = None
    status: str = "Present"
    note: str = ""
    source: str = "Web"
    pause_reason: Optional[str] = None          # Р203: why on a paused object

class WorkReportLineInput(BaseModel):
    activity_name: str
    hours: float
    note: str = ""

class WorkReportDraftCreate(BaseModel):
    project_id: str
    date: Optional[str] = None

class WorkReportUpdate(BaseModel):
    summary_note: Optional[str] = None
    lines: Optional[List[WorkReportLineInput]] = None
    over_8_confirmed: bool = False              # RC90 WP-03 (Р182): as on the technician's report
    pause_reason: Optional[str] = None          # Р203: why on a paused object

class WorkReportReject(BaseModel):
    reason: str

class SendReminderRequest(BaseModel):
    type: str
    date: Optional[str] = None
    user_ids: List[str]
    project_id: Optional[str] = None

class ExcuseRequest(BaseModel):
    type: str
    date: str
    user_id: str
    project_id: Optional[str] = None
    reason: str

# ── Helpers ──
def today_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")

def now_hour():
    return datetime.now(timezone.utc).hour

async def get_org_attendance_window(org_id: str):
    org = await TenantData.for_resolved_org(db, org_id).own_organization(
        {"_id": 0, "attendance_start": 1, "attendance_end": 1})
    start = org.get("attendance_start", "06:00") if org else "06:00"
    end = org.get("attendance_end", "10:00") if org else "10:00"
    return start, end

async def get_user_active_project_ids(user_id: str, org_id: str):
    tenant = _team_org(org_id)
    pids = await project_team.assigned_project_ids(tenant, user_id, limit=100)
    if not pids:
        return []
    active = await tenant.projects.find(
        {"id": {"$in": pids}, "status": {"$in": ["Active", "Paused"]}},      # Р203: paused — with a reason
        {"_id": 0, "id": 1}).to_list(100)
    return [p["id"] for p in active]

async def is_past_deadline(org_id: str):
    _, end = await get_org_attendance_window(org_id)
    end_hour = int(end.split(":")[0])
    return now_hour() >= end_hour

async def day_hours(org_id: str, user_id: str, date: str) -> dict:
    """Р166 / FLOW-013 „Един човек на няколко обекта“: the worker's hours for the day summed
    over EVERY object, with the existing overtime alarm (``daily_reports.check_employee_hours``:
    > 8 h warning, > 12 h critical) — one source for the total and the alarm."""
    from app.routes.daily_reports import check_employee_hours
    chk = await check_employee_hours(org_id, user_id, date)
    return {"day_total_hours": chk["total_hours"], "day_hours_level": chk["level"],
            "day_hours_warnings": chk["warnings"], "day_projects_count": chk["projects_count"]}


def entries_by_user(entries) -> dict:
    """Р166: a worker may have one entry per OBJECT for the day — never a single one per day."""
    out: dict = {}
    for e in entries:
        out.setdefault(e.get("user_id"), []).append(e)
    return out


def attendance_day_key(org_id, user_id, project_id, date) -> str:
    """FG-640: org | worker | object | local day (FLOW-013: a worker may be on two objects)."""
    return "%s|%s|%s|%s" % (org_id, user_id, project_id or "", date)


async def create_attendance_entry(org_id, date, project_id, user_id, status, note, marked_by, source,
                                  extra=None, pause_reason=None, offline=False, marker_role=""):
    """``extra`` (PWA-02, additive): fields the offline sync stamps on the entry it creates
    (``version``, ``sync_local_id``, ``captured_at``, ``device_id``…); never overrides the
    fields below. Р203: a presence on a paused object needs ``pause_reason``; ``offline`` — kept
    without one, marked for review."""
    tenant = TenantData.for_resolved_org(db, org_id)
    # FG-640 (FLOW-013 „Един човек на няколко обекта“): one entry per worker, OBJECT and day —
    # 4 h on one object and 4 h on another are two entries; the hours are summed elsewhere.
    existing = await tenant.attendance_entries.find_one(
        {"org_id": org_id, "date": date, "user_id": user_id, "project_id": project_id})
    if existing:
        raise HTTPException(status_code=400, detail="Attendance already marked for this user today")
    if status not in ATTENDANCE_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be: {', '.join(ATTENDANCE_STATUSES)}")
    if status == "Present" and await is_past_deadline(org_id) and marked_by == user_id:
        status = "Late"
    paused = {}
    if status in labor.PRESENT_STATUSES:
        paused = await paused_object.check(tenant, org_id, project_id, date, pause_reason, missing_ok=offline)
    entry = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "date": date,
        "project_id": project_id,
        "user_id": user_id,
        "status": status,
        "note": note,
        "marked_at": datetime.now(timezone.utc).isoformat(),
        "marked_by_user_id": marked_by,
        "source": source,
        **paused,
    }
    for k, v in (extra or {}).items():
        entry.setdefault(k, v)
    # FG-627/640: one entry per worker, object and day, enforced by a partial unique index
    # (PWA-02, ``ensure_sync_indexes``) — the check above alone is check-then-insert.
    entry["attendance_day_key"] = attendance_day_key(org_id, user_id, project_id, date)
    try:
        await tenant.attendance_entries.insert_one(entry)
    except DuplicateKeyError:
        raise HTTPException(status_code=400, detail="Attendance already marked for this user today")
    await auto_resolve_reminders(org_id, "MissingAttendance", date, user_id, user_id)
    await paused_object.audit_presence({"id": marked_by, "org_id": org_id, "role": marker_role}, project_id, date,
                                       user_id, paused, "offline_sync" if offline else "attendance")
    return {k: v for k, v in entry.items() if k != "_id"}

# Work Report helpers
async def can_access_report(user: dict, report: dict) -> bool:
    if user["role"] in ["Admin", "Owner"]:
        return True
    if report["user_id"] == user["id"]:
        return True
    if user["role"] == "SiteManager":
        return await project_team.is_member(_team(user), user["id"], report["project_id"],
                                            project_team.ROLE_SITE_MANAGER)
    return False

async def can_review_report(user: dict, report: dict) -> bool:
    if user["role"] in ["Admin", "Owner"]:
        return True
    if user["role"] == "SiteManager":
        return await project_team.is_member(_team(user), user["id"], report["project_id"],
                                            project_team.ROLE_SITE_MANAGER)
    return False

def enrich_report(report: dict) -> dict:
    r = {k: v for k, v in report.items() if k != "_id"}
    r["total_hours"] = sum(line.get("hours", 0) for line in r.get("lines", []))
    return r

# Reminder helpers
async def get_org_reminder_policy(org_id: str):
    org = await TenantData.for_resolved_org(db, org_id).own_organization({"_id": 0})
    return {
        "attendance_deadline": org.get("attendance_end", "10:00") if org else "10:00",
        "work_report_deadline": org.get("work_report_deadline", "18:30") if org else "18:30",
        "max_reminders_per_day": org.get("max_reminders_per_day", 2) if org else 2,
        "escalation_after_days": org.get("escalation_after_days", 2) if org else 2,
        "timezone": org.get("org_timezone", "Europe/Sofia") if org else "Europe/Sofia",
    }

def get_local_now(tz_name: str):
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("Europe/Sofia")
    return datetime.now(tz)

async def compute_missing_attendance(org_id: str, date: str, scoped_project_ids=None):
    tenant = TenantData.for_resolved_org(db, org_id)
    if scoped_project_ids:
        pids = scoped_project_ids
    else:
        active = await tenant.projects.find({"org_id": org_id, "status": "Active"}, {"_id": 0, "id": 1}).to_list(200)
        pids = [p["id"] for p in active]
    if not pids:
        return []
    members = await project_team.project_rows(_team_org(org_id), pids, {"_id": 0}, limit=1000)
    seen = set()
    unique_uids = []
    for m in members:
        if m["user_id"] not in seen:
            seen.add(m["user_id"])
            unique_uids.append(m["user_id"])
    if not unique_uids:
        return []
    marked = await tenant.attendance_entries.find(
        {"org_id": org_id, "date": date, "user_id": {"$in": unique_uids}}, {"_id": 0, "user_id": 1}
    ).to_list(1000)
    marked_set = {e["user_id"] for e in marked}
    missing = []
    for uid in unique_uids:
        if uid not in marked_set:
            u = await tenant.users.find_one({"id": uid}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "email": 1, "role": 1})
            if u and u.get("role") not in ["Admin", "Owner"]:
                missing.append({"user_id": uid, "user_name": f"{u['first_name']} {u['last_name']}", "user_email": u["email"], "user_role": u.get("role", "")})
    return missing

async def compute_missing_work_reports(org_id: str, date: str, scoped_project_ids=None):
    tenant = TenantData.for_resolved_org(db, org_id)
    present = await tenant.attendance_entries.find(
        {"org_id": org_id, "date": date, "status": {"$in": ["Present", "Late"]}}, {"_id": 0, "user_id": 1}
    ).to_list(1000)
    present_uids = list({e["user_id"] for e in present})
    if not present_uids:
        return []
    if scoped_project_ids:
        pids = scoped_project_ids
    else:
        active = await tenant.projects.find({"org_id": org_id, "status": "Active"}, {"_id": 0, "id": 1}).to_list(200)
        pids = [p["id"] for p in active]
    members = await project_team.project_rows(_team_org(org_id), pids, {"_id": 0},
                                              limit=1000, user_ids=present_uids)
    user_projects = {}
    for m in members:
        user_projects.setdefault(m["user_id"], []).append(m["project_id"])
    submitted = await tenant.work_reports.find(
        {"org_id": org_id, "date": date, "status": {"$in": ["Submitted", "Approved"]}}, {"_id": 0, "user_id": 1, "project_id": 1}
    ).to_list(1000)
    submitted_keys = {(r["user_id"], r["project_id"]) for r in submitted}
    missing = []
    for uid, proj_ids in user_projects.items():
        for pid in proj_ids:
            if (uid, pid) not in submitted_keys:
                u = await tenant.users.find_one({"id": uid}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "email": 1})
                p = await tenant.projects.find_one({"id": pid}, {"_id": 0, "code": 1, "name": 1})
                if u:
                    missing.append({
                        "user_id": uid, "project_id": pid,
                        "user_name": f"{u['first_name']} {u['last_name']}", "user_email": u["email"],
                        "project_code": p["code"] if p else "", "project_name": p["name"] if p else "",
                    })
    return missing

async def create_notification(org_id, user_id, ntype, title, message, data=None):
    tenant = TenantData.for_resolved_org(db, org_id)
    notif = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "user_id": user_id,
        "type": ntype,
        "title": title,
        "message": message,
        "data": data or {},
        "is_read": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await tenant.notifications.insert_one(notif)
    return {k: v for k, v in notif.items() if k != "_id"}

async def send_reminder_for_user(org_id, rtype, date, user_id, project_id, policy, triggered_by="system"):
    tenant = TenantData.for_resolved_org(db, org_id)
    key = {"org_id": org_id, "type": rtype, "date": date, "user_id": user_id}
    if project_id:
        key["project_id"] = project_id
    existing = await tenant.reminder_logs.find_one(key)
    now = datetime.now(timezone.utc).isoformat()
    if existing:
        if existing["status"] in ["Resolved", "Excused"]:
            return None
        if existing["reminder_count"] >= policy["max_reminders_per_day"]:
            return None
        if existing.get("last_reminded_at"):
            last = datetime.fromisoformat(existing["last_reminded_at"])
            if (datetime.now(timezone.utc) - last).total_seconds() < 3600:
                return None
        await tenant.reminder_logs.update_one({"id": existing["id"]}, {"$set": {
            "status": "Reminded", "reminder_count": existing["reminder_count"] + 1,
            "last_reminded_at": now, "updated_at": now,
        }})
        reminder_id = existing["id"]
    else:
        reminder_id = str(uuid.uuid4())
        log_entry = {
            "id": reminder_id, "org_id": org_id, "type": rtype, "date": date,
            "user_id": user_id, "project_id": project_id, "status": "Reminded",
            "reminder_count": 1, "last_reminded_at": now, "resolved_at": None,
            "resolved_by_user_id": None, "excused_reason": None,
            "created_at": now, "updated_at": now,
        }
        await tenant.reminder_logs.insert_one(log_entry)
    if rtype == "MissingAttendance":
        title = "Attendance Reminder"
        message = f"You haven't marked attendance for {date}. Please mark now."
    else:
        title = "Work Report Reminder"
        message = f"You haven't submitted your work report for {date}. Please fill it now."
    await create_notification(org_id, user_id, rtype, title, message, {"date": date, "project_id": project_id})
    return reminder_id

async def auto_resolve_reminders(org_id, rtype, date, user_id, resolved_by=None):
    tenant = TenantData.for_resolved_org(db, org_id)
    query = {"org_id": org_id, "type": rtype, "date": date, "user_id": user_id, "status": {"$in": ["Open", "Reminded"]}}
    now = datetime.now(timezone.utc).isoformat()
    result = await tenant.reminder_logs.update_many(query, {"$set": {
        "status": "Resolved", "resolved_at": now, "resolved_by_user_id": resolved_by, "updated_at": now,
    }})
    return result.modified_count

async def run_reminder_jobs():
    """Platform-level scheduler: it walks EVERY tenant and then works inside one.

    W0-03E-A2C: the organization enumeration is deliberately cross-tenant — that
    is what a scheduler does — but everything it reads or writes per organization
    goes through that organization's own ``TenantData`` view, so one tenant's
    reminder run can never read or notify another tenant's people.
    """
    for org_id in await all_tenant_ids(db, limit=100):
        tenant = TenantData.for_resolved_org(db, org_id)
        policy = await get_org_reminder_policy(org_id)
        local_now = get_local_now(policy["timezone"])
        date = local_now.strftime("%Y-%m-%d")
        current_time = local_now.strftime("%H:%M")
        current_hour = int(current_time.split(":")[0])

        if current_time >= policy["attendance_deadline"]:
            missing_att = await compute_missing_attendance(org_id, date)
            for m in missing_att:
                await send_reminder_for_user(org_id, "MissingAttendance", date, m["user_id"], None, policy)
        if current_time >= policy["work_report_deadline"]:
            missing_rep = await compute_missing_work_reports(org_id, date)
            for m in missing_rep:
                await send_reminder_for_user(org_id, "MissingWorkReport", date, m["user_id"], m["project_id"], policy)

        # Unclear status reminders at 09:00, 12:00, 17:00
        if current_hour in (9, 12, 17):
            reminder_type = f"UnclearStatus_{current_hour:02d}"
            existing = await tenant.reminder_logs.find_one(
                {"org_id": org_id, "type": reminder_type, "date": date}
            )
            if not existing:
                # Count unclear workers
                profiles = await tenant.employee_profiles.find(
                    {"org_id": org_id, "active": True}, {"_id": 0, "user_id": 1}
                ).to_list(500)
                active_ids = [p["user_id"] for p in profiles]
                if active_ids:
                    att = await tenant.attendance_entries.find(
                        {"org_id": org_id, "date": date, "user_id": {"$in": active_ids}},
                        {"_id": 0, "user_id": 1}
                    ).to_list(500)
                    marked_ids = set(e["user_id"] for e in att)
                    unclear_count = len([uid for uid in active_ids if uid not in marked_ids])
                    if unclear_count > 0:
                        level = "info" if current_hour == 9 else "warning" if current_hour == 12 else "critical"
                        msg = {9: "Присъствието не е попълнено", 12: f"{unclear_count} неясни по статут", 17: f"ФИНАЛНО: {unclear_count} без статус за деня"}[current_hour]
                        # Create notification for admins
                        admins = await tenant.users.find(
                            {"org_id": org_id, "role": {"$in": ["Admin", "Owner"]}},
                            {"_id": 0, "id": 1}
                        ).to_list(20)
                        for admin in admins:
                            await tenant.notifications.insert_one({
                                "id": str(uuid.uuid4()), "org_id": org_id, "user_id": admin["id"],
                                "type": "UnclearStatus", "level": level,
                                "title": f"Неясни по статут ({current_hour}:00)",
                                "message": msg, "is_read": False,
                                "created_at": datetime.now(timezone.utc).isoformat(),
                            })
                        await tenant.reminder_logs.insert_one({
                            "id": str(uuid.uuid4()), "org_id": org_id,
                            "type": reminder_type, "date": date,
                            "unclear_count": unclear_count, "level": level,
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        })

        open_reminders = await tenant.reminder_logs.find(
            {"org_id": org_id, "date": date, "status": {"$in": ["Open", "Reminded"]}}, {"_id": 0}
        ).to_list(1000)
        for rl in open_reminders:
            if rl["type"] == "MissingAttendance":
                att = await tenant.attendance_entries.find_one({"org_id": org_id, "date": date, "user_id": rl["user_id"]})
                if att:
                    await auto_resolve_reminders(org_id, "MissingAttendance", date, rl["user_id"])
            elif rl["type"] == "MissingWorkReport":
                rep = await tenant.work_reports.find_one({
                    "org_id": org_id, "date": date, "user_id": rl["user_id"],
                    "project_id": rl.get("project_id"), "status": {"$in": ["Submitted", "Approved"]}
                })
                if rep:
                    await auto_resolve_reminders(org_id, "MissingWorkReport", date, rl["user_id"])

# ══════════════════════════════════════════════════════════════════
# ATTENDANCE ROUTES
# ══════════════════════════════════════════════════════════════════

@router.post("/attendance/mark", status_code=201)
async def mark_attendance_self(data: AttendanceMarkSelf, user: dict = Depends(get_current_user)):
    from app.services.project_guards import check_project_writable
    await check_project_writable(data.project_id, user["org_id"], "присъствия")
    date = today_str()
    entry = await create_attendance_entry(
        user["org_id"], date, data.project_id, user["id"],
        data.status, data.note, user["id"], data.source,
        pause_reason=data.pause_reason, marker_role=user["role"]
    )
    await log_audit(user["org_id"], user["id"], user["email"], "attendance_marked", "attendance", entry["id"],
                    {"status": entry["status"], "date": date})
    return entry

@router.post("/attendance/mark-for-user", status_code=201)
async def mark_attendance_for_user(data: AttendanceMarkForUser, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Only managers/admins can mark for others")
    target = await tenant.users.find_one({"id": data.user_id, "org_id": user["org_id"]})
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if user["role"] == "SiteManager":
        mgr_pids = set(await project_team.managed_project_ids(_team(user), user["id"], limit=100))
        target_pids = set(await project_team.assigned_project_ids(_team(user), data.user_id,
                                                                  limit=100))
        if not mgr_pids & target_pids:
            raise HTTPException(status_code=403, detail="User not in any of your managed projects")
    date = today_str()
    entry = await create_attendance_entry(
        user["org_id"], date, data.project_id, data.user_id,
        data.status, data.note, user["id"], data.source,
        pause_reason=data.pause_reason, marker_role=user["role"]
    )
    await log_audit(user["org_id"], user["id"], user["email"], "attendance_overridden", "attendance", entry["id"],
                    {"for_user": data.user_id, "status": entry["status"], "date": date})
    return entry

@router.get("/attendance/my-today")
async def get_my_attendance_today(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    date = today_str()
    # FG-647: one entry per object (FLOW-013) — all of today's, ``entry`` stays the first one
    entries = await tenant.attendance_entries.find(
        {"org_id": user["org_id"], "date": date, "user_id": user["id"]}, {"_id": 0}
    ).sort("marked_at", 1).to_list(50)
    if entries:
        pids = list({e.get("project_id") for e in entries if e.get("project_id")})
        names = {p["id"]: p for p in await tenant.projects.find(
            {"id": {"$in": pids}}, {"_id": 0, "id": 1, "code": 1, "name": 1}).to_list(50)} if pids else {}
        for e in entries:
            pr = names.get(e.get("project_id")) or {}
            e["project_name"], e["project_code"] = pr.get("name", ""), pr.get("code", "")
    entry = entries[0] if entries else None
    past_deadline = await is_past_deadline(user["org_id"])
    active_pids = await get_user_active_project_ids(user["id"], user["org_id"])
    projects = []
    if active_pids:
        projs = await tenant.projects.find({"id": {"$in": active_pids}}, {"_id": 0, "id": 1, "code": 1, "name": 1}).to_list(100)
        projects = projs
        for p in projects:
            p["paused"] = await paused_object.paused_since(tenant, user["org_id"], p["id"])     # Р203
    _, end = await get_org_attendance_window(user["org_id"])
    return {"entry": entry, "entries": entries, "date": date, "past_deadline": past_deadline, "deadline": end,
            "active_projects": projects,
            **await day_hours(user["org_id"], user["id"], date)}         # Р166: the day's total

@router.get("/attendance/my-range")
async def get_my_attendance_range(user: dict = Depends(get_current_user), from_date: str = "", to_date: str = ""):
    tenant = _tenant(user)
    if not from_date:
        from_date = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
    if not to_date:
        to_date = today_str()
    entries = await tenant.attendance_entries.find(
        {"org_id": user["org_id"], "user_id": user["id"], "date": {"$gte": from_date, "$lte": to_date}},
        {"_id": 0}
    ).sort("date", -1).to_list(100)
    return entries

@router.get("/attendance/site-today")
async def get_site_attendance_today(user: dict = Depends(get_current_user), project_id: str = ""):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    date = today_str()
    org_id = user["org_id"]
    if project_id:
        if user["role"] == "SiteManager":
            if not await project_team.is_member(_team(user), user["id"], project_id,
                                                project_team.ROLE_SITE_MANAGER):
                raise HTTPException(status_code=403, detail="Not managing this project")
        members = await project_team.project_rows(_team(user), [project_id], {"_id": 0}, limit=100)

        # Include workers with attendance_entries for this project today (source of truth from TechPortal → Хора)
        att_entries = await tenant.attendance_entries.find(
            {"org_id": org_id, "project_id": project_id, "date": date},
            {"_id": 0, "user_id": 1},
        ).to_list(200)
        for ae in att_entries:
            uid = ae.get("user_id")
            if uid and not any(m.get("user_id") == uid for m in members):
                members.append({"user_id": uid})

        # Also include workers who reported on this project today
        old_reports = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "project_id": project_id, "date": date, "worker_id": {"$exists": True}},
            {"_id": 0, "worker_id": 1},
        ).to_list(200)
        new_reports = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "report_date": date, "day_entries.project_id": project_id},
            {"_id": 0, "employee_id": 1},
        ).to_list(200)
        reported_ids = set(r["worker_id"] for r in old_reports if r.get("worker_id"))
        reported_ids |= set(r["employee_id"] for r in new_reports if r.get("employee_id"))
        for rid in reported_ids:
            if not any(m.get("user_id") == rid for m in members):
                members.append({"user_id": rid})
    else:
        if user["role"] == "SiteManager":
            pids = await project_team.managed_project_ids(_team(user), user["id"], limit=100)
            members = await project_team.project_rows(_team(user), pids, {"_id": 0}, limit=500)
        else:
            active_projs = await tenant.projects.find({"org_id": org_id, "status": "Active"}, {"_id": 0, "id": 1}).to_list(100)
            pids = [p["id"] for p in active_projs]
            members = await project_team.project_rows(_team(user), pids, {"_id": 0}, limit=500)

        # Also include workers from attendance_entries + daily reports (both schemas)
        att_all = await tenant.attendance_entries.find(
            {"org_id": org_id, "date": date}, {"_id": 0, "user_id": 1}
        ).to_list(500)
        for ae in att_all:
            uid = ae.get("user_id")
            if uid and not any(m.get("user_id") == uid for m in members):
                members.append({"user_id": uid})

        old_reps = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "date": date, "worker_id": {"$exists": True, "$ne": None}},
            {"_id": 0, "worker_id": 1}
        ).to_list(500)
        for r in old_reps:
            uid = r.get("worker_id")
            if uid and not any(m.get("user_id") == uid for m in members):
                members.append({"user_id": uid})

        new_reps = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "report_date": date, "employee_id": {"$exists": True, "$ne": None}},
            {"_id": 0, "employee_id": 1}
        ).to_list(500)
        for r in new_reps:
            uid = r.get("employee_id")
            if uid and not any(m.get("user_id") == uid for m in members):
                members.append({"user_id": uid})
    seen = set()
    unique_user_ids = []
    for m in members:
        if m["user_id"] not in seen:
            seen.add(m["user_id"])
            unique_user_ids.append(m["user_id"])
    entries_map = {}
    if unique_user_ids:
        entries = await tenant.attendance_entries.find(
            {"org_id": org_id, "date": date, "user_id": {"$in": unique_user_ids}}, {"_id": 0}
        ).sort("marked_at", 1).to_list(None)
        entries_map = entries_by_user(entries)
    result = []
    for uid in unique_user_ids:
        u = await tenant.users.find_one({"id": uid}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "email": 1, "role": 1})
        if not u:
            continue
        # Р166 / FLOW-013: one entry per object — for one object its OWN entry (the worker may
        # be marked on another object and still be missing here), for all objects the first
        day_entries = entries_map.get(uid, [])
        if project_id:
            entry = next((e for e in day_entries if e.get("project_id") == project_id), None)
        else:
            entry = day_entries[0] if day_entries else None
        # Check for daily reports (for workers without attendance but with reports)
        report_check = await tenant.employee_daily_reports.find_one(
            {"org_id": org_id, "date": date, "worker_id": uid,
             **({"project_id": project_id} if project_id else {})},
            {"_id": 0, "id": 1},
        )
        result.append({
            "user_id": uid, "user_name": f"{u['first_name']} {u['last_name']}",
            "user_email": u["email"], "user_role": u["role"],
            "attendance": entry, "marked": entry is not None,
            "has_report": report_check is not None,
            "attendance_entries": day_entries,                  # Р166: every object of the day
            **await day_hours(org_id, uid, date),
        })
    missing_count = sum(1 for r in result if not r["marked"])
    return {"users": result, "missing_count": missing_count, "date": date}

@router.get("/attendance/missing-today")
async def get_missing_attendance_today(user: dict = Depends(get_current_user), project_id: str = ""):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    date = today_str()
    org_id = user["org_id"]
    if project_id:
        if user["role"] == "SiteManager":
            if not await project_team.is_member(_team(user), user["id"], project_id,
                                                project_team.ROLE_SITE_MANAGER):
                raise HTTPException(status_code=403, detail="Not managing this project")
        proj = await tenant.projects.find_one({"id": project_id, "org_id": org_id, "status": "Active"})
        if not proj:
            return {"missing": [], "count": 0}
        members = await project_team.project_rows(_team(user), [project_id], {"_id": 0}, limit=100)
    else:
        if user["role"] == "SiteManager":
            pids = await project_team.managed_project_ids(_team(user), user["id"], limit=100)
        else:
            active_projs = await tenant.projects.find({"org_id": org_id, "status": "Active"}, {"_id": 0, "id": 1}).to_list(100)
            pids = [p["id"] for p in active_projs]
        members = await project_team.project_rows(_team(user), pids, {"_id": 0}, limit=500)
    seen = set()
    unique_uids = []
    for m in members:
        if m["user_id"] not in seen:
            seen.add(m["user_id"])
            unique_uids.append(m["user_id"])
    marked_uids = set()
    if unique_uids:
        entries = await tenant.attendance_entries.find(
            {"org_id": org_id, "date": date, "user_id": {"$in": unique_uids}}, {"_id": 0, "user_id": 1}
        ).to_list(500)
        marked_uids = {e["user_id"] for e in entries}
    missing = []
    for uid in unique_uids:
        if uid not in marked_uids:
            u = await tenant.users.find_one({"id": uid}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "email": 1})
            if u:
                missing.append({"user_id": uid, "user_name": f"{u['first_name']} {u['last_name']}", "user_email": u["email"]})
    return {"missing": missing, "count": len(missing), "date": date}

@router.get("/attendance/statuses")
async def get_attendance_statuses():
    return ATTENDANCE_STATUSES


@router.get("/attendance/statuses/canon")
async def get_attendance_canon_statuses(user: dict = Depends(get_current_user)):
    """RC90 WP-03: the 12 canonical day statuses of FLOW-013 with their labels, plus the old
    codes that still stand on stored rows."""
    return {"canon": [{"code": k, "label": v} for k, v in ATTENDANCE_CANON_STATUSES.items()],
            "legacy": [{"code": k, "label": v} for k, v in ATTENDANCE_LEGACY_STATUSES.items()],
            "present_for_labor": list(labor.PRESENT_STATUSES)}

# ══════════════════════════════════════════════════════════════════
# WORK REPORT ROUTES
# ══════════════════════════════════════════════════════════════════

# LAB-R96 step 2 (Р100): "Моят ден" is an ADAPTER over the "Отчет на труда" service. The
# work_reports row stays the header of the worker's day on one project (status, note); its
# lines are flat labor lines (``work_report_id`` = the header) written through
# labor_report_service, so they are the ONE format the pay run reads and the other paths
# conflict with. A new header is marked ``labor_lines: True`` and stores no hours; GET answers
# rebuild ``lines`` from the labor lines (same shape as before). Headers written before keep
# their stored ``lines`` and are read as before (no migration).

async def _wr_lines(tenant, report: dict) -> List[dict]:
    return await tenant.employee_daily_reports.find(
        {"org_id": report["org_id"], "work_report_id": report["id"]}, {"_id": 0}).sort("created_at", 1).to_list(200)


async def enrich_report_async(tenant, report: dict) -> dict:
    if not report.get("labor_lines"):
        return enrich_report(report)
    r = {k: v for k, v in report.items() if k != "_id"}
    r["lines"] = [{"id": ln["id"], "line_id": ln["id"], "activity_name": ln.get("smr_type", ""),
                   "hours": ln.get("hours", 0), "note": ln.get("notes", ""), "status": ln.get("status"),
                   **paused_object.fields_of(ln)}
                  for ln in await _wr_lines(tenant, report)]
    r["total_hours"] = sum(line.get("hours", 0) for line in r["lines"])
    return r


async def _person_project_day_line(tenant, org_id: str, worker_id: str, date: str, project_id: str,
                                   header_id: Optional[str] = None) -> Optional[dict]:
    """An existing labor line of this person, day and project not belonging to this header."""
    rows = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "worker_id": worker_id, "date": date, "project_id": project_id}, {"_id": 0}).to_list(50)
    for d in rows:
        if not header_id or d.get("work_report_id") != header_id:
            return await labor.existing_view(tenant, org_id, d)
    olds = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "employee_id": worker_id, "report_date": date}, {"_id": 0}).to_list(20)
    for d in olds:
        for e in d.get("day_entries") or []:
            if e.get("project_id") == project_id:
                return await labor.existing_view(tenant, org_id, d, e)
    return None


@router.post("/work-reports/draft", status_code=201)
async def create_or_get_draft(data: WorkReportDraftCreate, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    date = data.date or today_str()
    org_id = user["org_id"]
    project = await tenant.projects.find_one({"id": data.project_id, "org_id": org_id})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    # LAB-R96: the same checks as every labor path — backdate (FLOW-014) and presence on
    # THIS object that day (FLOW-013), from the one service
    await labor.check_backdate(user, date, None)
    name = ("%s %s" % (user.get("first_name", ""), user.get("last_name", ""))).strip()
    # RC90 WP-03 — В1: with ``report_auto_presence`` ON the presence is created when the lines
    # are written (submit), so the draft is not refused for a missing one
    await labor.check_presence(tenant, org_id, user["id"], name, date, data.project_id, allow_auto=True)
    att = await tenant.attendance_entries.find_one({
        "org_id": org_id, "date": date, "user_id": user["id"], "project_id": data.project_id,
        "status": {"$in": ["Present", "Late"]}
    })
    existing = await tenant.work_reports.find_one({
        "org_id": org_id, "date": date, "user_id": user["id"], "project_id": data.project_id
    }, {"_id": 0})
    if existing:
        return await enrich_report_async(tenant, existing)
    # "Вече има отчет": someone already reported this person on this object that day
    found = await _person_project_day_line(tenant, org_id, user["id"], date, data.project_id)
    if found:
        raise labor.LaborLineExists(found)
    now = datetime.now(timezone.utc).isoformat()
    report = {
        "id": str(uuid.uuid4()), "org_id": org_id, "date": date,
        "project_id": data.project_id, "user_id": user["id"],
        "attendance_entry_id": (att or {}).get("id"), "status": "Draft",
        "summary_note": "", "lines": [], "labor_lines": True, "submitted_at": None,
        "approved_at": None, "approved_by_user_id": None,
        "reject_reason": None, "created_at": now, "updated_at": now,
    }
    await tenant.work_reports.insert_one(report)
    await log_audit(org_id, user["id"], user["email"], "report_draft_created", "work_report", report["id"], {"date": date, "project": data.project_id})
    return await enrich_report_async(tenant, report)


async def _replace_wr_lines(tenant, user: dict, report: dict, lines: List[WorkReportLineInput],
                            over_8_confirmed: bool = False, pause_reason: Optional[str] = None) -> None:
    """The header's lines through the service: same activity → update, new → checked new line,
    left out → voided with a reason."""
    have = await _wr_lines(tenant, report)
    by_act = {labor.norm_activity(ln.get("smr_type")): ln for ln in have}
    keep, new, seen = [], [], set()
    for ln in lines:
        k = labor.norm_activity(ln.activity_name)
        if k in seen:
            raise HTTPException(status_code=400, detail="Една дейност е въведена два пъти — обединете редовете.")
        seen.add(k)
        (keep if k in by_act else new).append(ln)
    removed = [ln for k, ln in by_act.items() if k not in seen]
    plans = await labor.plan_lines(
        user, report["project_id"], report["date"],
        [{"worker_id": user["id"], "worker_name": ("%s %s" % (user.get("first_name", ""), user.get("last_name", ""))).strip(),
          "activity": ln.activity_name, "hours": ln.hours, "notes": ln.note,
          "extra": {"work_report_id": report["id"]}} for ln in new],
        ignore_ids=[ln["id"] for ln in removed], day_checked=True, pause_reason=pause_reason) if new else []
    for ln in keep:
        await labor.check_paused_edit(user, by_act[labor.norm_activity(ln.activity_name)], ln.hours, pause_reason)
    # RC90 (BOT1-03, Р182): the whole day after the request, before anything is written
    over = await labor.check_day(tenant, user["org_id"], report["date"], plans, over_8_confirmed,
                                 ignore_ids=[ln["id"] for ln in have],
                                 kept={user["id"]: sum(float(ln.hours or 0) for ln in keep)})
    if removed:
        await labor.void_lines(user, removed, "Премахнат ред от „Моят ден“")
    for ln in keep:
        cur = by_act[labor.norm_activity(ln.activity_name)]
        if (float(cur.get("hours") or 0) != float(ln.hours) or (cur.get("notes") or "") != (ln.note or "")
                or cur.get("status") in ("REJECTED", "Rejected")):
            await labor.update_line(user, cur, {"hours": ln.hours, "notes": ln.note}, day_checked=True,
                                    over_8_confirmed=user["id"] in over, pause_reason=pause_reason)
    if plans:
        await labor.write_lines(user, plans, report["project_id"], report["date"], entry_mode="my_day")


@router.put("/work-reports/{report_id}")
async def update_work_report(report_id: str, data: WorkReportUpdate, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    report = await tenant.work_reports.find_one({"id": report_id, "org_id": user["org_id"]})
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    if report["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Can only edit your own reports")
    if report["status"] not in ["Draft", "Rejected"]:
        raise HTTPException(status_code=400, detail="Can only edit Draft or Rejected reports")
    update = {"updated_at": datetime.now(timezone.utc).isoformat()}
    if data.summary_note is not None:
        update["summary_note"] = data.summary_note
    if data.lines is not None:
        if report.get("labor_lines"):
            await _replace_wr_lines(tenant, user, report, data.lines, data.over_8_confirmed,
                                    data.pause_reason)
        else:
            update["lines"] = [
                {"id": str(uuid.uuid4()), "activity_name": l.activity_name, "hours": l.hours, "note": l.note}
                for l in data.lines
            ]
    if report["status"] == "Rejected":
        update["status"] = "Draft"
        update["reject_reason"] = None
    await tenant.work_reports.update_one({"id": report_id}, {"$set": update})
    await log_audit(user["org_id"], user["id"], user["email"], "report_edited", "work_report", report_id)
    updated = await tenant.work_reports.find_one({"id": report_id}, {"_id": 0})
    return await enrich_report_async(tenant, updated)

@router.post("/work-reports/{report_id}/submit")
async def submit_work_report(report_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    report = await tenant.work_reports.find_one({"id": report_id, "org_id": user["org_id"]})
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    if report["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Can only submit your own reports")
    if report["status"] not in ["Draft", "Rejected"]:
        raise HTTPException(status_code=400, detail="Report already submitted")
    lines = await _wr_lines(tenant, report) if report.get("labor_lines") else report.get("lines")
    if not lines or len(lines) == 0:
        raise HTTPException(status_code=400, detail="Report must have at least one activity line")
    if report.get("labor_lines"):
        await labor.submit_lines(user, lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.work_reports.update_one({"id": report_id}, {"$set": {
        "status": "Submitted", "submitted_at": now, "reject_reason": None, "updated_at": now
    }})
    await log_audit(user["org_id"], user["id"], user["email"], "report_submitted", "work_report", report_id, {"date": report["date"]})
    await auto_resolve_reminders(user["org_id"], "MissingWorkReport", report["date"], user["id"], user["id"])
    updated = await tenant.work_reports.find_one({"id": report_id}, {"_id": 0})
    return await enrich_report_async(tenant, updated)

@router.post("/work-reports/{report_id}/approve")
async def approve_work_report(report_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    report = await tenant.work_reports.find_one({"id": report_id, "org_id": user["org_id"]})
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    if not await can_review_report(user, report):
        raise HTTPException(status_code=403, detail="Insufficient permissions to approve")
    if report["status"] != "Submitted":
        raise HTTPException(status_code=400, detail="Only submitted reports can be approved")
    # LAB-R96 four-eyes (Р100 "Одобрява друг човек"): never the author of the report
    lines = await _wr_lines(tenant, report) if report.get("labor_lines") else []
    if user["id"] == report.get("user_id") or any(labor.is_self_approval(ln, user) for ln in lines):
        raise labor.four_eyes_http()
    from app.services.labor_report_service import approve_report_one
    for ln in lines:
        if (ln.get("status") or "").upper() == "APPROVED":
            continue
        res = await approve_report_one(ln, user, block_overtime_without_override=False)
        if res["status"] != "ok":
            raise HTTPException(status_code=400, detail=res.get("reason", "approve_failed"))
    now = datetime.now(timezone.utc).isoformat()
    await tenant.work_reports.update_one({"id": report_id}, {"$set": {
        "status": "Approved", "approved_at": now, "approved_by_user_id": user["id"], "updated_at": now
    }})
    await log_audit(user["org_id"], user["id"], user["email"], "report_approved", "work_report", report_id, {"date": report["date"]})
    updated = await tenant.work_reports.find_one({"id": report_id}, {"_id": 0})
    return await enrich_report_async(tenant, updated)

@router.post("/work-reports/{report_id}/reject")
async def reject_work_report(report_id: str, data: WorkReportReject, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    report = await tenant.work_reports.find_one({"id": report_id, "org_id": user["org_id"]})
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    if not await can_review_report(user, report):
        raise HTTPException(status_code=403, detail="Insufficient permissions to reject")
    if report["status"] != "Submitted":
        raise HTTPException(status_code=400, detail="Only submitted reports can be rejected")
    if report.get("labor_lines"):
        from app.services.labor_report_service import reject_report_one
        for ln in await _wr_lines(tenant, report):
            await reject_report_one(ln, user, data.reason)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.work_reports.update_one({"id": report_id}, {"$set": {
        "status": "Rejected", "reject_reason": data.reason, "updated_at": now
    }})
    await log_audit(user["org_id"], user["id"], user["email"], "report_rejected", "work_report", report_id, {"reason": data.reason})
    updated = await tenant.work_reports.find_one({"id": report_id}, {"_id": 0})
    return await enrich_report_async(tenant, updated)

@router.get("/work-reports/my-today")
async def get_my_work_reports_today(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    date = today_str()
    reports = await tenant.work_reports.find(
        {"org_id": user["org_id"], "date": date, "user_id": user["id"]}, {"_id": 0}
    ).to_list(50)
    return [await enrich_report_async(tenant, r) for r in reports]

@router.get("/work-reports/my-range")
async def get_my_work_reports_range(user: dict = Depends(get_current_user), from_date: str = "", to_date: str = ""):
    tenant = _tenant(user)
    if not from_date:
        from_date = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
    if not to_date:
        to_date = today_str()
    reports = await tenant.work_reports.find(
        {"org_id": user["org_id"], "user_id": user["id"], "date": {"$gte": from_date, "$lte": to_date}},
        {"_id": 0}
    ).sort("date", -1).to_list(200)
    return [await enrich_report_async(tenant, r) for r in reports]

@router.get("/work-reports/project-day")
async def get_project_day_reports(user: dict = Depends(get_current_user), project_id: str = "", date: str = ""):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    if not date:
        date = today_str()
    query = {"org_id": user["org_id"], "date": date}
    if project_id:
        if user["role"] == "SiteManager":
            if not await project_team.is_member(_team(user), user["id"], project_id,
                                                project_team.ROLE_SITE_MANAGER):
                raise HTTPException(status_code=403, detail="Not managing this project")
        query["project_id"] = project_id
    elif user["role"] == "SiteManager":
        pids = await project_team.managed_project_ids(_team(user), user["id"], limit=100)
        query["project_id"] = {"$in": pids}
    reports = await tenant.work_reports.find(query, {"_id": 0}).to_list(200)
    enriched = []
    for r in reports:
        er = await enrich_report_async(tenant, r)
        u = await tenant.users.find_one({"id": r["user_id"]}, {"_id": 0, "first_name": 1, "last_name": 1, "email": 1})
        er["user_name"] = f"{u['first_name']} {u['last_name']}" if u else "Unknown"
        er["user_email"] = u["email"] if u else ""
        p = await tenant.projects.find_one({"id": r["project_id"]}, {"_id": 0, "code": 1, "name": 1})
        er["project_code"] = p["code"] if p else ""
        er["project_name"] = p["name"] if p else ""
        enriched.append(er)
    return enriched

@router.get("/work-reports/{report_id}")
async def get_work_report(report_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    report = await tenant.work_reports.find_one({"id": report_id, "org_id": user["org_id"]}, {"_id": 0})
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    if not await can_access_report(user, report):
        raise HTTPException(status_code=403, detail="Access denied")
    er = await enrich_report_async(tenant, report)
    p = await tenant.projects.find_one({"id": report["project_id"]}, {"_id": 0, "code": 1, "name": 1})
    er["project_code"] = p["code"] if p else ""
    er["project_name"] = p["name"] if p else ""
    return er

# ══════════════════════════════════════════════════════════════════
# REMINDER ROUTES
# ══════════════════════════════════════════════════════════════════

@router.get("/reminders/policy")
async def get_reminder_policy_route(user: dict = Depends(get_current_user)):
    return await get_org_reminder_policy(user["org_id"])

@router.get("/reminders/missing-attendance")
async def api_missing_attendance(user: dict = Depends(get_current_user), date: str = ""):
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    if not date:
        date = today_str()
    scoped = None
    if user["role"] == "SiteManager":
        scoped = await project_team.managed_project_ids(_team(user), user["id"], limit=100)
    return await compute_missing_attendance(user["org_id"], date, scoped)

@router.get("/reminders/missing-work-reports")
async def api_missing_work_reports(user: dict = Depends(get_current_user), date: str = ""):
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    if not date:
        date = today_str()
    scoped = None
    if user["role"] == "SiteManager":
        scoped = await project_team.managed_project_ids(_team(user), user["id"], limit=100)
    return await compute_missing_work_reports(user["org_id"], date, scoped)

@router.get("/reminders/logs")
async def get_reminder_logs(user: dict = Depends(get_current_user), date: str = "", rtype: str = ""):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    if not date:
        date = today_str()
    query = {"org_id": user["org_id"], "date": date}
    if rtype:
        query["type"] = rtype
    if user["role"] == "SiteManager":
        pids = await project_team.managed_project_ids(_team(user), user["id"], limit=100)
        members = await project_team.project_rows(_team(user), pids, {"_id": 0, "user_id": 1},
                                                  limit=500)
        uids = list({m["user_id"] for m in members})
        query["user_id"] = {"$in": uids}
    logs = await tenant.reminder_logs.find(query, {"_id": 0}).sort("updated_at", -1).to_list(500)
    # fix-r4-01: the real reminder_logs hold rows without a user_id (no person to remind) —
    # such a row names nobody, so it is left out instead of failing the whole list (500).
    logs = [rl for rl in logs if rl.get("user_id")]
    for rl in logs:
        u = await tenant.users.find_one({"id": rl["user_id"]}, {"_id": 0, "first_name": 1, "last_name": 1, "email": 1})
        rl["user_name"] = f"{u['first_name']} {u['last_name']}" if u else "Unknown"
        rl["user_email"] = u["email"] if u else ""
        if rl.get("project_id"):
            p = await tenant.projects.find_one({"id": rl["project_id"]}, {"_id": 0, "code": 1, "name": 1})
            rl["project_code"] = p["code"] if p else ""
        else:
            rl["project_code"] = ""
    return logs

@router.post("/reminders/send")
async def send_reminders_manual(data: SendReminderRequest, user: dict = Depends(get_current_user)):
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    if data.type not in REMINDER_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid type. Must be: {', '.join(REMINDER_TYPES)}")
    date = data.date or today_str()
    policy = await get_org_reminder_policy(user["org_id"])
    sent = 0
    for uid in data.user_ids:
        result = await send_reminder_for_user(user["org_id"], data.type, date, uid, data.project_id, policy, user["id"])
        if result:
            sent += 1
    await log_audit(user["org_id"], user["id"], user["email"], "reminder_sent", "reminder", "", {"type": data.type, "count": sent, "date": date})
    return {"sent": sent, "total": len(data.user_ids)}

@router.post("/reminders/excuse")
async def excuse_reminder(data: ExcuseRequest, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")
    query = {"org_id": user["org_id"], "type": data.type, "date": data.date, "user_id": data.user_id}
    if data.project_id:
        query["project_id"] = data.project_id
    existing = await tenant.reminder_logs.find_one(query)
    now = datetime.now(timezone.utc).isoformat()
    if existing:
        await tenant.reminder_logs.update_one({"id": existing["id"]}, {"$set": {
            "status": "Excused", "excused_reason": data.reason, "resolved_by_user_id": user["id"], "updated_at": now,
        }})
    else:
        await tenant.reminder_logs.insert_one({
            "id": str(uuid.uuid4()), "org_id": user["org_id"], "type": data.type, "date": data.date,
            "user_id": data.user_id, "project_id": data.project_id, "status": "Excused",
            "reminder_count": 0, "last_reminded_at": None, "resolved_at": None,
            "resolved_by_user_id": user["id"], "excused_reason": data.reason,
            "created_at": now, "updated_at": now,
        })
    await log_audit(user["org_id"], user["id"], user["email"], "reminder_excused", "reminder", "", {"type": data.type, "user_id": data.user_id, "reason": data.reason})
    return {"ok": True}

@router.post("/internal/run-reminder-jobs")
async def trigger_reminder_jobs():
    await run_reminder_jobs()
    return {"ok": True, "ran_at": datetime.now(timezone.utc).isoformat()}

# ══════════════════════════════════════════════════════════════════
# NOTIFICATION ROUTES
# ══════════════════════════════════════════════════════════════════

@router.get("/notifications/my")
async def get_my_notifications(user: dict = Depends(get_current_user), limit: int = 30):
    tenant = _tenant(user)
    notifs = await tenant.notifications.find(
        {"org_id": user["org_id"], "user_id": user["id"]}, {"_id": 0}
    ).sort("created_at", -1).limit(limit).to_list(limit)
    unread = await tenant.notifications.count_documents({"org_id": user["org_id"], "user_id": user["id"], "is_read": False})
    return {"notifications": notifs, "unread_count": unread}

@router.post("/notifications/mark-read")
async def mark_notifications_read(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    await tenant.notifications.update_many(
        {"org_id": user["org_id"], "user_id": user["id"], "is_read": False},
        {"$set": {"is_read": True}}
    )
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════
# UNCLEAR STATUS (Неясни по статут)
# ══════════════════════════════════════════════════════════════════

@router.get("/attendance/unclear-status")
async def get_unclear_status(user: dict = Depends(get_current_user), project_id: str = ""):
    """Get workers with unclear daily status — not Present, not Leave, not SickLeave, no report elsewhere."""
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Manager access required")

    org_id = user["org_id"]
    date = today_str()

    # Get all active employees from profiles
    profiles = await tenant.employee_profiles.find(
        {"org_id": org_id, "active": True}, {"_id": 0, "user_id": 1}
    ).to_list(500)
    all_active_ids = [p["user_id"] for p in profiles]

    # If no profiles, fallback to all users with Technician role
    if not all_active_ids:
        techs = await tenant.users.find(
            {"org_id": org_id, "role": {"$in": ["Technician", "SiteManager"]}},
            {"_id": 0, "id": 1}
        ).to_list(500)
        all_active_ids = [t["id"] for t in techs]

    if not all_active_ids:
        return {"unclear": [], "total": 0, "date": date}

    # If project_id filter, only check workers assigned to that project
    if project_id:
        team_ids = set(await project_team.project_member_ids(_team(user), project_id, limit=200))
        # Also include workers from today's roster
        roster = await tenant.site_daily_rosters.find_one(
            {"org_id": org_id, "project_id": project_id, "date": date}, {"_id": 0, "workers": 1}
        )
        if roster:
            team_ids |= set(w.get("worker_id") for w in roster.get("workers", []))
        all_active_ids = [uid for uid in all_active_ids if uid in team_ids]

    # Get attendance entries for today
    att_entries = await tenant.attendance_entries.find(
        {"org_id": org_id, "date": date, "user_id": {"$in": all_active_ids}},
        {"_id": 0, "user_id": 1, "status": 1, "project_id": 1},
    ).to_list(None)
    # Р166 / FLOW-013: one entry per object — the worker is clear when ANY of the day's entries
    # says so (an Absent on one object must not hide a Present on another)
    att_by_user = entries_by_user(att_entries)

    # Get workers with reports today (on any project)
    reports_today = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "date": date, "worker_id": {"$in": all_active_ids}},
        {"_id": 0, "worker_id": 1},
    ).to_list(500)
    reported_ids = set(r["worker_id"] for r in reports_today)

    # Get worker_calendar entries (admin leave/sick)
    cal_entries = await tenant.worker_calendar.find(
        {"org_id": org_id, "date": date, "worker_id": {"$in": all_active_ids},
         "status": {"$in": ["leave", "sick", "vacation"]}},
        {"_id": 0, "worker_id": 1, "status": 1},
    ).to_list(500)
    cal_map = {c["worker_id"]: c["status"] for c in cal_entries}

    # Determine unclear
    unclear = []
    clear_ids = set()
    for uid in all_active_ids:
        statuses = {e.get("status") for e in att_by_user.get(uid, [])}
        cal = cal_map.get(uid)

        # Clear if: Present/Late, or SickLeave/Leave, or in calendar as leave/sick
        if statuses & {"Present", "Late"}:
            clear_ids.add(uid)
            continue
        if statuses & {"SickLeave", "Leave", "Vacation", "Excused", "Holiday"}:
            clear_ids.add(uid)
            continue
        if cal:
            clear_ids.add(uid)
            continue
        # Clear if has report on any project today (implies working)
        if uid in reported_ids:
            clear_ids.add(uid)
            continue
        # Otherwise: unclear
        unclear.append({"user_id": uid, "reason": "no_status"})

    # Enrich with names
    if unclear:
        uids = [u["user_id"] for u in unclear]
        users = await tenant.users.find(
            {"id": {"$in": uids}}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1}
        ).to_list(300)
        umap = {u["id"]: f"{u.get('first_name','')} {u.get('last_name','')}".strip() for u in users}
        for u in unclear:
            u["worker_name"] = umap.get(u["user_id"], "")

    return {"unclear": unclear, "total": len(unclear), "date": date, "checked": len(all_active_ids), "clear": len(clear_ids)}
