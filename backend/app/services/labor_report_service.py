"""
Service — „Отчет на труда" (LAB-R96 step 2): the ONE write path for labor.

Decisions: Р96 (one labor logic: the daily report, FLOW-013/014), Р100 (approved map "Един
вход за труда": one service, one format, one line = person × day × project × activity, a
second entry is a visible conflict "Вече има отчет", another person approves), Р101 (the clock
"Започни / Приключи" is removed), Р102 (reported / approved / paid).

Design note
-----------
* ONE storage format: the flat line in ``employee_daily_reports`` — ``org_id, worker_id,
  worker_name, date, project_id, smr_type, hours, status`` (``Draft`` → ``Submitted`` →
  ``APPROVED`` | ``REJECTED``). It is the shape the technician path, the PWA-02 offline sync and
  payroll marking (``payroll_sync``) already use. Old-format rows (``employee_id /
  report_date / day_entries``) are NOT migrated or deleted (that is step 5, with Krum's "да");
  every reader keeps reading both formats (``report_normalizer``) and so does the conflict
  check below — an old row is an existing line.
* Every entry path calls this module: ``POST /technician/daily-report`` (+ offline sync),
  ``POST/PUT /daily-reports``, ``/daily-reports/batch-save``, ``/work-reports`` ("Моят ден"),
  ``/daily-logs`` ("Дневници"), the SMR group report. The old-format endpoints are adapters:
  same request bodies, write flat lines here, GET answers keep the shape the screens expect
  (``old_shape_day`` below).
* Uniqueness: ``labor_key = worker|date|project|activity`` (activity case/space-normalised),
  stamped on every line written here. Enforced (1) here, before any write, against flat AND
  old-format rows, and inside one request (two entries with the same key); (2) by a PARTIAL
  unique index ``(org_id, labor_key)`` (``offline_sync.UNIQUE_INDEXES``, same startup
  pattern / alarm as PWA-02). Historic rows carry no ``labor_key``, so the index builds over
  any data; a void moves the key to ``voided_labor_key`` so the slot is free again.
  An index over the historic rows themselves (duplicates may exist) is NOT built — follow-up
  that needs ОП-2 counts.
* Conflict = visible: ``LaborLineExists`` → 409 ``{"error_code": "LABOR_LINE_EXISTS",
  "message": "Вече има отчет за <човек> на <дата> по <обект> / <СМР> — отвори го.",
  "existing": {line_id, report_id, worker, date, project, activity, hours, status,
  entered_by}}``. Endpoints whose duplicate answer was already 400 (``POST /daily-reports``,
  ``POST /daily-logs``) keep 400 with the same body (their screens / tests read 400).
* Checks on every path, all before the first write, in this order: who may report for whom →
  project writable (PRJ-01) → backdate (FLOW-014) → presence (FLOW-013 / FG-641 — the
  technician path's check, moved here, not copied) → conflict.
  - Who: anyone for himself; Technician / SiteManager for people of a project they are an
    active member of (``project_team.is_member``) or its ``default_site_manager_id``;
    office roles (Admin, Owner, Accountant) for anyone.
  - Backdate: a date before the tenant's local day (and before the UTC day) only by
    Admin / Owner, with a reason. The offline sync is not re-checked: its date is the
    server-derived capture day, late records already need the PWA-02 late confirmation.
* Four-eyes: the approver is none of worker, creator, submitter, last editor, correctors
  (idea from #75 ``self_approval_ids``); checked inside ``approve_report_one`` so every
  approve endpoint (single, bulk, the day dialog, "Моят ден") gets it.
* Idempotency: an ``Idempotency-Key`` header is stamped as ``idempotency_key`` on the lines a
  request writes; the same key again returns those lines instead of a conflict. The offline
  sync keeps ``sync_local_id`` (+ its unique index) exactly as before.
* AuditEvent: ``labor_line.created / updated / submitted / approved / rejected / voided``
  through ``app.audit.store.record_event`` (W0-04 chain, FLOW-014, R1), after the write.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.db import db
from app.services import paused_object
from app.tenancy import project_team
from app.tenancy.data_access import TenantData

SOURCE_FLOW = "FLOW-014"
OFFICE_ROLES = ("Admin", "Owner", "Accountant")
FIELD_ROLES = ("SiteManager", "Technician")
#: FLOW-013 §Забрана / FLOW-014 §Backdated: "Admin/Owner/упълномощен офис админ"; В4 (Krum
#: 20.12.2026): the authorised office admin is the Accountant — with a reason and an AuditEvent.
BACKDATE_ROLES = ("Admin", "Owner", "Accountant")
APPROVER_ROLES = ("Admin", "Owner", "SiteManager")
EDITABLE = ("Draft", "Submitted", "REJECTED", "Rejected")
ERR_EXISTS = "LABOR_LINE_EXISTS"
ERR_FORBIDDEN = "LABOR_REPORT_FORBIDDEN"
ERR_BACKDATE = "LABOR_BACKDATE_FORBIDDEN"
ERR_FUTURE = "LABOR_FUTURE_DATE"
ERR_WORKER = "WORKER_NOT_FOUND"
ERR_SELF = "FOUR_EYES"
ERR_NOT_REVIEWER = "NOT_PROJECT_SITE_MANAGER"
NOT_REVIEWER_MSG = "Одобрява или отказва само ръководителят на този обект, администратор или собственик."
SELF_APPROVAL_MSG = "Не можете да одобрите отчет, който сте създали или поправили — одобрява друг човек."


def _tenant(user: dict) -> TenantData:
    return TenantData.for_user(db, user)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ═══════════════════════════════════════════════════════════════════ key
def norm_activity(activity: Any) -> str:
    return re.sub(r"\s+", " ", str(activity or "").strip()).lower()


def labor_key(worker_id: str, date: str, project_id: str, activity: Any) -> str:
    return "%s|%s|%s|%s" % (worker_id, date, project_id, norm_activity(activity))


# ═══════════════════════════════════════════════════════════════════ errors
class LaborLineExists(HTTPException):
    """409 "Вече има отчет" with the existing line (``existing``)."""

    def __init__(self, existing: Dict[str, Any], status_code: int = 409):
        self.existing = existing
        super().__init__(status_code=status_code, detail=conflict_detail(existing))


def conflict_detail(existing: Dict[str, Any]) -> Dict[str, Any]:
    who = existing.get("worker_name") or existing.get("worker_id") or ""
    where = existing.get("project_name") or existing.get("project_id") or ""
    what = existing.get("activity") or "—"
    return {
        "error_code": ERR_EXISTS,
        "message": "Вече има отчет за %s на %s по %s / %s — отвори го." % (who, existing.get("date"), where, what),
        "message_en": "A labor report already exists for this person, day, project and activity.",
        "existing": existing,
    }


def as_legacy_400(exc: LaborLineExists) -> HTTPException:
    """For endpoints whose duplicate answer was already 400 (their screens read it)."""
    return HTTPException(status_code=400, detail=exc.detail)


def _forbidden(message: str, code: str = ERR_FORBIDDEN) -> HTTPException:
    return HTTPException(status_code=403, detail={"error_code": code, "message": message})


# ═══════════════════════════════════════════════════════════════════ who for whom
async def check_may_report(tenant: TenantData, actor: dict, worker_id: str, project_id: str) -> None:
    if worker_id == actor.get("id") or actor.get("role") in OFFICE_ROLES:
        return
    if actor.get("role") in FIELD_ROLES and project_id:
        team = project_team.tenant_for(db, actor)
        if await project_team.is_member(team, actor["id"], project_id):
            return
        if await tenant.projects.find_one({"id": project_id, "org_id": actor["org_id"],
                                           "default_site_manager_id": actor["id"]}, {"_id": 0, "id": 1}):
            return
        raise _forbidden("Можете да отчитате хора само на обект, в чийто екип сте.")
    raise _forbidden("Можете да отчитате само собствения си труд.")


async def check_workers_exist(tenant: TenantData, actor: dict, worker_ids: Iterable[str],
                              names: Optional[Dict[str, str]] = None, what: str = "отчет") -> None:
    """BOT1-05 (Р183): the person reported is a user / employee of THIS company — no labor and
    no presence for somebody who does not exist (it could reach a pay run). ``names`` / ``what``:
    who and what the refusal names (the site attendance list carries typed names)."""
    ids = {w for w in worker_ids if w != actor.get("id")}
    if not ids:
        return
    flt = {"org_id": actor["org_id"]}
    known = {u["id"] for u in await tenant.users.find({**flt, "id": {"$in": list(ids)}},
                                                      {"_id": 0, "id": 1}).to_list(None)}
    if ids - known:
        known |= {p["user_id"] for p in await tenant.employee_profiles.find(
            {**flt, "user_id": {"$in": list(ids - known)}}, {"_id": 0, "user_id": 1}).to_list(None)}
    for wid in sorted(ids - known, key=str):
        raise HTTPException(status_code=404, detail={
            "error_code": ERR_WORKER, "worker_id": wid,
            "message": "%s не е намерен сред хората на фирмата — %s за него не се записва."
                       % ((names or {}).get(wid) or "Човекът", what)})


# ═══════════════════════════════════════════════════════════════════ backdate (FLOW-014)
async def today_range(actor: dict) -> tuple:
    """The tenant's local day and the UTC day, (earlier, later) — a report for either is "today"."""
    from app.services.offline_sync import local_day, tenant_zone
    now = datetime.now(timezone.utc)
    try:
        local = local_day(now, await tenant_zone(actor))
    except Exception:                                          # noqa: BLE001 — no org row / tz
        local = now.strftime("%Y-%m-%d")
    utc = now.strftime("%Y-%m-%d")
    return min(local, utc), max(local, utc)


async def local_today(actor: dict) -> str:
    return (await today_range(actor))[0]


async def check_backdate(actor: dict, date: str, reason: Optional[str],
                         late_request: bool = False) -> Optional[str]:
    """None — today; a future day → 400 for everybody (BOT1-04: a report is for work done);
    ``"backdated"`` — a past date by an office role with a reason
    (В4); ``"late"`` — RC90 WP-03 (Р61(3)): a technician / worker asked explicitly
    (``late_request``) to send a past day as „Закъснял — чака офиса" — the line is NOT a report
    until the office confirms it. Anything else → 400 (the technician never backdates)."""
    if not date:
        return None
    first, last = await today_range(actor)
    if date > last:
        raise HTTPException(status_code=400, detail={
            "error_code": ERR_FUTURE, "message": "Отчет за бъдеща дата (%s) не се приема — отчита се свършена "
                                                 "работа." % date})
    if date >= first:
        return None
    if actor.get("role") not in BACKDATE_ROLES:
        if late_request:
            return "late"
        raise HTTPException(status_code=400, detail={
            "error_code": ERR_BACKDATE, "late_request_allowed": True,
            "message": "Отчет за минала дата (%s) може да въведе само администратор, собственик или "
                       "счетоводител, с причина. Можете да го изпратите като „Закъснял — чака офиса“." % date})
    if not (reason or "").strip():
        raise HTTPException(status_code=400, detail={
            "error_code": "LABOR_BACKDATE_REASON_REQUIRED",
            "message": "Отчет за минала дата изисква причина (бележка)."})
    return "backdated"


# ═══════════════════════════════════════════════════════════════════ presence (FLOW-013)
REPORT_AUTO_PRESENCE = "report_auto_presence"
#: RC90 WP-03 — the presence statuses (FLOW-013 §Статуси за деня, the canon 12 + the old codes):
#: a labor line may stand on Present / Late / weekend work / overtime; an absence blocks.
PRESENT_STATUSES = ("Present", "Late", "WeekendWork", "Overtime")
ABSENCE_STATUSES = ("Absent", "SickLeave", "Leave", "Vacation", "Excused", "UnpaidLeave", "DayOff",
                    "Unexcused", "ToCheck")


async def report_auto_presence_enabled(tenant, org_id) -> bool:
    """FG-641: the tenant setting (default OFF) — Krum's answer to D21 only flips it."""
    flag = await tenant.feature_flags.find_one({"org_id": org_id, "module_code": REPORT_AUTO_PRESENCE},
                                               {"_id": 0, "enabled": 1})
    return bool(flag and flag.get("enabled") is True)


async def check_presence(tenant: TenantData, org_id: str, wid: str, worker_name: Optional[str],
                         date: str, project_id: str, allow_auto: bool = False) -> Optional[dict]:
    """FG-641 (FLOW-013 L89-90): a report for ANYONE on this object needs a presence (Present /
    Late / weekend work / overtime) on THIS object that day. RC90 WP-03 — В1 (D21 answered
    „да", 20.12.2026): with the tenant setting ``report_auto_presence`` ON (default OFF), on a
    path that writes the auto presence (``allow_auto``), a missing presence on THIS object is
    created by the report itself (``source=report``) — unless the person is absent / on leave
    that day. Returns the auto entry to write (or None)."""
    label = worker_name or wid
    day_flt = {"org_id": org_id, "date": date, "user_id": wid}
    att = await tenant.attendance_entries.find_one({**day_flt, "project_id": project_id},
                                                   {"_id": 0, "status": 1})
    auto = None
    if att is None:
        # RC90 WP-03 — В1 (Krum 20.12.2026, D21 = „да"): with ``report_auto_presence`` ON the
        # report itself creates the presence (``source=report``) — ONLY on THIS object (a
        # presence on another object never counts for this one, FLOW-013 §Забрана, Р166). A
        # person marked absent / on leave that day (any object) or in the calendar is refused.
        absent_elsewhere = await tenant.attendance_entries.find_one(
            {**day_flt, "status": {"$in": list(ABSENCE_STATUSES)}}, {"_id": 0, "status": 1})
        elsewhere = await tenant.attendance_entries.find_one(
            {**day_flt, "status": {"$in": list(PRESENT_STATUSES)}}, {"_id": 0, "project_id": 1})
        if allow_auto and not absent_elsewhere and await report_auto_presence_enabled(tenant, org_id):
            auto = {"worker_id": wid, "from_project_id": (elsewhere or {}).get("project_id")}
            att = {"status": "Present"}
        else:
            raise HTTPException(status_code=400, detail={
                "error_code": "PRESENCE_REQUIRED_ON_OBJECT",
                "message": f"Работникът {label} не е отбелязан като присъстващ "
                           f"на този обект за датата. Първо потвърдете присъствието в Хора."})
    cal = await tenant.worker_calendar.find_one(
        {"org_id": org_id, "date": date, "worker_id": wid, "status": {"$in": ["leave", "sick", "vacation"]}},
        {"_id": 0, "status": 1})
    if cal:
        raise HTTPException(status_code=400, detail=f"Работникът {label} е в {cal['status']}. Не може да бъде отчетен.")
    if att.get("status") in ("SickLeave", "Leave", "Vacation", "Excused", "UnpaidLeave", "DayOff"):
        raise HTTPException(status_code=400, detail=f"Работникът {label} е {att['status']}. Не може да бъде отчетен.")
    if att.get("status") not in PRESENT_STATUSES:
        raise HTTPException(status_code=400, detail=(
            f"Работникът {label} не е отбелязан като присъстващ за този обект и дата. "
            f"Първо потвърдете присъствието в Хора."))
    return auto


# ═══════════════════════════════════════════════════════════════════ existing lines
async def _names(tenant: TenantData, user_ids: Iterable[str]) -> Dict[str, str]:
    ids = [i for i in set(user_ids) if i]
    if not ids:
        return {}
    rows = await tenant.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "first_name": 1,
                                                          "last_name": 1}).to_list(len(ids))
    return {u["id"]: ("%s %s" % (u.get("first_name", ""), u.get("last_name", ""))).strip() for u in rows}


async def existing_view(tenant: TenantData, org_id: str, doc: dict, entry: Optional[dict] = None) -> dict:
    """What the conflict shows about an existing line (flat row, or one old-format entry)."""
    if entry is None:
        worker, date, pid = doc.get("worker_id"), doc.get("date"), doc.get("project_id")
        activity, hours = doc.get("smr_type"), doc.get("hours")
        status, by, fmt, line_id = doc.get("status"), doc.get("submitted_by") or doc.get("created_by"), "line", doc.get("id")
        report_id = doc.get("work_report_id") or doc.get("daily_log_id") or doc.get("id")
    else:
        worker, date, pid = doc.get("employee_id"), doc.get("report_date"), entry.get("project_id")
        activity, hours = entry.get("work_description") or entry.get("smr_id"), entry.get("hours_worked")
        status, by, fmt, line_id = doc.get("approval_status"), doc.get("created_by"), "old", entry.get("id")
        report_id = doc.get("id")
    names = await _names(tenant, [worker, by])
    proj = await tenant.projects.find_one({"id": pid, "org_id": org_id}, {"_id": 0, "name": 1}) if pid else None
    return {"line_id": line_id, "report_id": report_id, "format": fmt,
            "worker_id": worker, "worker_name": doc.get("worker_name") or names.get(worker, ""),
            "date": date, "project_id": pid, "project_name": (proj or {}).get("name", ""),
            "activity": activity, "hours": hours, "status": status,
            "entered_by": by, "entered_by_name": names.get(by, ""),
            "work_report_id": doc.get("work_report_id"), "daily_log_id": doc.get("daily_log_id")}


async def find_existing(tenant: TenantData, org_id: str, worker_id: str, date: str, project_id: str,
                        activity: Any, ignore_ids: Iterable[str] = (), session=None) -> Optional[dict]:
    """The live line already holding (worker, date, project, activity) — flat or old format."""
    kw = {} if session is None else {"session": session}
    key, ignore = norm_activity(activity), set(ignore_ids or ())
    flat = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "worker_id": worker_id, "date": date, "project_id": project_id},
        {"_id": 0}, **kw).to_list(500)
    for d in flat:
        if d.get("id") not in ignore and norm_activity(d.get("smr_type")) == key:
            return await existing_view(tenant, org_id, d)
    olds = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "employee_id": worker_id, "report_date": date}, {"_id": 0}, **kw).to_list(50)
    for d in olds:
        if d.get("id") in ignore:
            continue
        for e in d.get("day_entries") or []:
            if e.get("project_id") != project_id or e.get("id") in ignore:
                continue
            names = {norm_activity(e.get("work_description")), norm_activity(e.get("smr_id"))}
            if key in names or (not key and not any(names)):
                return await existing_view(tenant, org_id, d, e)
    return None


async def lines_by_idempotency(tenant: TenantData, org_id: str, actor_id: str, key: Optional[str]) -> List[dict]:
    if not key:
        return []
    return await tenant.employee_daily_reports.find(
        {"org_id": org_id, "idempotency_key": key, "created_by": actor_id}, {"_id": 0}).sort(
        "created_at", 1).to_list(500)


# ═══════════════════════════════════════════════════════════════════ plan + write
class LinePlan(dict):
    """One validated line, ready to insert (all checks passed for the whole request)."""


async def plan_lines(actor: dict, project_id: str, date: str, entries: List[dict], *,
                     reason: Optional[str] = None, sync: bool = False, allow_auto_presence: bool = True,
                     ignore_ids: Iterable[str] = (), skip_presence_for: Iterable[str] = (),
                     late_request: bool = False,
                     over_8_confirmed: Optional[bool] = None, day_checked: bool = False,
                     pause_reason: Optional[str] = None,
                     check_date: Optional[bool] = None) -> List[LinePlan]:
    """Run every check for every entry BEFORE anything is written (all or nothing).

    ``over_8_confirmed`` (Р182 / Р183, BOT1-01): True / False — the path asks its author about
    a day over 8 h (False → 400 ``OVER_8_CONFIRM_REQUIRED``); None — the path cannot ask. The day of a person never exceeds 24 h on any path (BOT1-03);
    ``day_checked`` — the caller runs ``check_day`` for the whole request itself (several objects,
    or changed lines next to the new ones).
    ``entries``: ``{"worker_id", "worker_name", "activity", "hours", ...extra}``.
    ``ignore_ids``: lines this request replaces (they do not conflict with themselves).
    ``check_date``: the backdate rule; default — on, but off for ``sync`` (its day is the day the
    phone wrote it). An offline report for ANOTHER day passes True: offline is no way round it.
    RC90 WP-03: ``allow_auto_presence`` is on for every path (В1 — the tenant flag still decides);
    ``late_request`` (Р61(3)) turns a technician's / worker's past day into a „Закъснял — чака
    офиса" request: no presence check now (it runs when the office confirms), status LatePending.
    """
    from app.services.project_guards import check_project_writable
    tenant, org_id = _tenant(actor), actor["org_id"]
    project = await tenant.projects.find_one({"id": project_id, "org_id": org_id}, {"_id": 0, "id": 1, "name": 1})
    if not project:
        await check_project_writable(project_id, org_id, "отчети")    # tombstoned → 409
        raise HTTPException(status_code=404, detail="Project not found")
    await check_project_writable(project_id, org_id, "отчети")
    date_mode = None
    if (not sync) if check_date is None else check_date:
        date_mode = await check_backdate(actor, date, reason, late_request)
    # Р203: a paused object takes the day only with a reason (offline → kept, marked)
    paused = await paused_object.check(tenant, org_id, project_id, date, pause_reason, missing_ok=sync)
    plans, seen = [], {}
    for e in entries:
        wid = e["worker_id"]
        await check_may_report(tenant, actor, wid, project_id)
    await check_workers_exist(tenant, actor, [e["worker_id"] for e in entries])
    missing = await _names(tenant, [e["worker_id"] for e in entries if not e.get("worker_name")])
    for e in entries:
        if not e.get("worker_name"):
            e["worker_name"] = missing.get(e["worker_id"], "")
    for e in entries:
        wid = e["worker_id"]
        auto = None
        if wid not in set(skip_presence_for) and date_mode != "late":
            auto = await check_presence(tenant, org_id, wid, e.get("worker_name"), date, project_id,
                                        allow_auto=allow_auto_presence)
            if auto:
                auto["paused"] = paused              # the presence takes the report's reason
        k = labor_key(wid, date, project_id, e.get("activity"))
        if k in seen:
            raise LaborLineExists({**seen[k], "same_request": True})
        found = await find_existing(tenant, org_id, wid, date, project_id, e.get("activity"), ignore_ids)
        if found:
            raise LaborLineExists(found)
        seen[k] = {"worker_id": wid, "worker_name": e.get("worker_name") or wid, "date": date,
                   "project_id": project_id, "project_name": project.get("name", ""),
                   "activity": e.get("activity"), "hours": e.get("hours"), "status": "Draft",
                   "entered_by": actor["id"]}
        plans.append(LinePlan(entry=e, key=k, auto_presence=auto, date_mode=date_mode, reason=reason,
                              paused=paused))
    if not day_checked:
        await check_day(tenant, org_id, date, plans, over_8_confirmed, ignore_ids=ignore_ids, sync=sync)
    return plans


def line_doc(actor: dict, plan: LinePlan, project_id: str, date: str, now: str,
             entry_mode: str, idempotency_key: Optional[str] = None) -> dict:
    """The ONE flat line format (the technician shape + key / creator / idempotency)."""
    e = plan["entry"]
    is_admin_entry = actor["role"] in ("Admin", "Owner", "SiteManager")
    doc = {
        "id": str(uuid.uuid4()), "org_id": actor["org_id"], "project_id": project_id, "date": date,
        "worker_id": e["worker_id"], "worker_name": e.get("worker_name") or "",
        "smr_type": e.get("activity") or "", "smr_subtype": e.get("smr_subtype") or "",
        "hours": round(float(e.get("hours") or 0), 2), "notes": e.get("notes") or "",
        "status": "Draft", "submitted_by": actor["id"], "created_by": actor["id"],
        "entered_by_admin": is_admin_entry, "entry_mode": entry_mode,
        "labor_key": plan["key"], "created_at": now, "updated_at": now,
    }
    if idempotency_key:
        doc["idempotency_key"] = idempotency_key
    for k, v in (e.get("extra") or {}).items():
        doc[k] = v
    doc.update(rc90_fields(actor, plan, now))
    return doc


async def insert_line(tenant: TenantData, doc: dict, session=None) -> None:
    kw = {} if session is None else {"session": session}
    try:
        await tenant.employee_daily_reports.insert_one(doc, **kw)
    except DuplicateKeyError as exc:
        if "labor_key" not in str(exc):
            raise
        # the partial unique index: a concurrent request committed the same line first
        raise LaborLineExists({"worker_id": doc["worker_id"], "worker_name": doc.get("worker_name"),
                               "date": doc["date"], "project_id": doc["project_id"],
                               "activity": doc.get("smr_type"), "concurrent": True})


async def write_lines(actor: dict, plans: List[LinePlan], project_id: str, date: str, *,
                      entry_mode: str, idempotency_key: Optional[str] = None,
                      source_channel: str = "api") -> List[dict]:
    """Insert planned lines (no transaction — callers that need one use ``insert_line``)."""
    tenant, now, docs = _tenant(actor), _now(), []
    for p in plans:
        doc = line_doc(actor, p, project_id, date, now, entry_mode, idempotency_key)
        await insert_line(tenant, doc)
        docs.append(doc)
    autos = await write_auto_presence(actor, plans, project_id, date, now)   # RC90 WP-03 — В1
    for doc in docs:
        await audit(actor, "labor_line.created", doc, {"after": line_summary(doc)},
                    idempotency_key=idempotency_key, source_channel=source_channel)
        await audit_date_mode(actor, doc)
    for ap in autos:
        await audit_auto_presence(actor, project_id, date, ap)
    return [{k: v for k, v in d.items() if k != "_id"} for d in docs]


def line_summary(doc: dict) -> dict:
    return {k: doc.get(k) for k in ("worker_id", "date", "project_id", "smr_type", "hours", "status",
                                    "entry_mode", "source", "filed_by")}


# ═══════════════════════════════════════════════════════════════════ payment lock (step 4)
#: LAB-R96 step 4 (Р100 "плащането заключва реда"): a line in a pay run (batched) or paid is
#: locked against edit / void / reset — the correction goes through the pay run's reopen /
#: the correction-reversal path, never through the line.
PAYMENT_LOCKED = ("batched", "paid")
ERR_PAID = "LABOR_LINE_PAID"


def payment_lock(doc: dict) -> Optional[str]:
    """"paid" / "batched" when the line (flat) or any line of an old-format report is in a
    pay run, else None."""
    states = [doc.get("payroll_status")] + [e.get("payroll_status") for e in doc.get("day_entries") or []]
    if "paid" in states:
        return "paid"
    if "batched" in states:
        return "batched"
    return None


def refuse_payment_locked(doc: dict, why: str) -> HTTPException:
    return HTTPException(status_code=409, detail={
        "error_code": ERR_PAID, "payroll_status": why, "line_id": doc.get("id"),
        "message": ("Редът е платен — поправката е само с корекция/сторно през заплатите."
                    if why == "paid" else
                    "Редът е във ведомост — първо се отваря ведомостта, после се поправя.")})


def check_not_paid(doc: dict) -> None:
    why = payment_lock(doc)
    if why:
        raise refuse_payment_locked(doc, why)


# ═══════════════════════════════════════════════════════════════════ update / submit / void
async def update_line(actor: dict, line: dict, changes: Dict[str, Any], reason: Optional[str] = None,
                      over_8_confirmed: Optional[bool] = None, day_checked: bool = False,
                      pause_reason: Optional[str] = None) -> dict:
    """Edit a Draft / Submitted / Rejected line. A new activity is a new key → conflict check.
    The editor is recorded (``last_edited_by``, ``correctors``) for four-eyes.
    ``over_8_confirmed`` / ``day_checked`` as in ``plan_lines``: the day's hours are checked when
    the edit adds hours to it. With ``day_checked`` the caller says it for this line: True — his
    ``check_day`` found the day over 8 h, confirmed."""
    tenant, org_id = _tenant(actor), actor["org_id"]
    check_not_paid(line)                                         # LAB-R96 step 4
    if line.get("status") not in EDITABLE:
        raise HTTPException(status_code=400, detail="Cannot edit approved/rejected reports")
    await check_may_report(tenant, actor, line.get("worker_id"), line.get("project_id"))
    upd = {k: v for k, v in changes.items() if v is not None}
    if "hours" in upd:
        upd["hours"] = round(float(upd["hours"]), 2)
    paused = await check_paused_edit(actor, line, upd.get("hours"), pause_reason)
    over_8 = bool(over_8_confirmed) if day_checked else await check_person_day(
        tenant, org_id, line.get("worker_id"), line.get("worker_name") or "", line.get("date"),
        upd.get("hours", line.get("hours")), over_8_confirmed, ignore_ids=[line["id"]])
    if over_8:
        upd.update({"over_8_confirmed": True, "over_8_confirmed_at": _now()})
    if "smr_type" in upd and norm_activity(upd["smr_type"]) != norm_activity(line.get("smr_type")):
        found = await find_existing(tenant, org_id, line["worker_id"], line["date"], line["project_id"],
                                    upd["smr_type"], ignore_ids=[line["id"]])
        if found:
            raise LaborLineExists(found)
        upd["labor_key"] = labor_key(line["worker_id"], line["date"], line["project_id"], upd["smr_type"])
    upd.update(paused)
    before = {k: line.get(k) for k in upd}
    if line.get("status") in ("REJECTED", "Rejected"):
        upd["status"] = "Draft"
    now = _now()
    upd.update({"updated_at": now, "last_edited_by": actor["id"], "last_edited_at": now})
    await tenant.employee_daily_reports.update_one(
        {"id": line["id"], "org_id": org_id},
        {"$inc": {"version": 1}, "$set": upd, "$addToSet": {"correctors": actor["id"]}})
    after = await tenant.employee_daily_reports.find_one({"id": line["id"], "org_id": org_id}, {"_id": 0})
    await audit(actor, "labor_line.updated", after, {"before": before, "after": {k: after.get(k) for k in before}},
                reason=reason)
    if paused:
        await audit_paused(actor, after)
    return after


async def check_paused_edit(actor: dict, line: dict, hours: Any, pause_reason: Optional[str]) -> dict:
    """Р203 for an edit: more hours on a paused object are new labor there — a reason, unless the
    line already stands with its mark. Callers with several writes run it before the first one."""
    if hours is None or float(hours) <= float(line.get("hours") or 0) or line.get("project_paused"):
        return {}
    return await paused_object.check(_tenant(actor), actor["org_id"], line.get("project_id"), line.get("date"),
                                     pause_reason)


async def submit_lines(actor: dict, lines: List[dict]) -> List[str]:
    tenant, now, done = _tenant(actor), _now(), []
    for ln in lines:
        if ln.get("status") not in ("Draft", "REJECTED", "Rejected"):
            continue
        await tenant.employee_daily_reports.update_one(
            {"id": ln["id"], "org_id": actor["org_id"]},
            {"$inc": {"version": 1}, "$set": {"status": "Submitted", "submitted_at": now, "updated_at": now}})
        done.append(ln["id"])
        await audit(actor, "labor_line.submitted", ln, {"before": {"status": ln.get("status")},
                                                        "after": {"status": "Submitted"}})
    return done


async def void_lines(actor: dict, lines: List[dict], reason: str) -> List[str]:
    """Remove a line from a draft: voided with a reason and an AuditEvent (FG-650) — the row
    stays in history; its key is released."""
    from app.services import attendance_void
    tenant = _tenant(actor)
    for ln in lines:
        check_not_paid(ln)                                       # LAB-R96 step 4
        if ln.get("status") not in ("Draft", "Submitted", "REJECTED", "Rejected"):
            raise HTTPException(status_code=400, detail="Одобрен ред е заключен — поправката е с история.")
    return await attendance_void.void_reports(tenant, actor, lines, reason)


# ═══════════════════════════════════════════════════════════════════ four-eyes
def self_approval_ids(report: dict) -> set:
    """Everyone who may NOT approve this line: its worker, authors and correctors (#75), and
    who moved it to another object (О3 „ново одобрение" — by another person, BOT1-02)."""
    ids = {report.get(k) for k in ("worker_id", "employee_id", "submitted_by", "created_by",
                                   "last_edited_by", "corrected_by", "moved_by")}
    ids |= {h.get("by") for h in report.get("move_history") or []}
    ids |= set(report.get("correctors") or [])
    return {i for i in ids if i}


def is_self_approval(report: dict, actor: dict) -> bool:
    return actor.get("id") in self_approval_ids(report)


def four_eyes_http() -> HTTPException:
    return _forbidden(SELF_APPROVAL_MSG, ERR_SELF)


async def may_review(actor: dict, report: dict) -> bool:
    """BOT1-06 (FLOW-002 / FLOW-037): Admin / Owner review every line; a SiteManager — only the
    lines of his objects (the same rule as quantities and downtime). An old-format day counts
    all its objects; a day without work (leave, no object) stays as it was."""
    if actor.get("role") != "SiteManager":
        return actor.get("role") in APPROVER_ROLES
    from app.services.labor_quantity_service import is_project_site_manager
    if report.get("worker_id") or report.get("project_id"):
        projects = {report.get("project_id")}
    else:
        projects = {e.get("project_id") for e in report.get("day_entries") or []}
    for pid in projects:
        if not await is_project_site_manager(actor, pid):
            return False
    return True


def not_his_object_http() -> HTTPException:
    return _forbidden(NOT_REVIEWER_MSG, ERR_NOT_REVIEWER)


# ═══════════════════════════════════════════════════════════════════ approve / reject
async def _get_hourly_rate_for_approval(org_id: str, worker_id: str) -> float:
    """Get hourly rate from employee profile for work_session creation."""
    from app.services.resolve_hourly_rate import resolve_worker_hourly_rate
    result = await resolve_worker_hourly_rate(worker_id, org_id)
    if isinstance(result, dict):
        return float(result.get("rate", 0))
    return float(result or 0)


async def approve_report_one(report: dict, actor: dict, override: dict | None = None,
                             block_overtime_without_override: bool = False, allow_r190: bool = False) -> dict:
    """
    Canonical approval for ONE report (moved here from daily_reports.py, logic unchanged
    except the four-eyes gate and the AuditEvent). Does NOT raise — returns:
      {"status": "ok"|"blocked"|"failed", "report_id": ..., ...}
    Canonical decisions (P1-0.5):
      - slip counter key: counter_type="slip_number"
      - work_session SMR field: smr_type_id (canonical) + smr_type (compat)
      - labor_cost = regular*rate + overtime*rate*coefficient
      - default overtime_coefficient = 1.0 (no auto-overpay), split always stored
    """
    from app.routes.daily_reports import check_employee_hours
    tenant = _tenant(actor)
    org_id = actor["org_id"]
    rid = report["id"]
    now = _now()

    status = report.get("approval_status") or report.get("status", "")
    if status == "APPROVED":
        return {"status": "failed", "report_id": rid, "reason": "already_approved"}
    if status == LATE_STATUS:                                    # RC90 WP-03 — Р61(3)
        return {"status": "failed", "report_id": rid, "reason": "late_pending_office"}
    if not allow_r190 and not await may_review(actor, report):
        return {"status": "failed", "report_id": rid, "reason": "not_project_site_manager"}
    r190 = r190_exception(report, actor) if allow_r190 else False
    if is_self_approval(report, actor) and not r190:            # Р100 four-eyes (Р190: ⚡ of the Owner)
        return {"status": "failed", "report_id": rid, "reason": "self_approval"}

    worker_id = report.get("worker_id", "")
    hours = float(report.get("hours") or report.get("hours_worked") or 0)
    report_date = report.get("date") or report.get("report_date") or now[:10]
    project_id = report.get("project_id", "")
    smr_type = report.get("smr_type") or report.get("activity_type", "")

    line_is_overtime = hours > 8

    # Overtime gate. Bulk path blocks >8h until admin supplies an override
    # (drives the override modal). Single path (B2) does NOT block — falls
    # through to the default split below.
    if line_is_overtime and override is None and block_overtime_without_override:
        from app.services.hours_validator import get_worker_hours_for_day
        day_total = await get_worker_hours_for_day(org_id, worker_id, report_date)
        proj_name = ""
        if project_id:
            proj_doc = await tenant.projects.find_one({"id": project_id}, {"_id": 0, "name": 1})
            if proj_doc:
                proj_name = proj_doc.get("name", "")
        return {
            "status": "blocked", "report_id": rid,
            "worker_name": report.get("worker_name", ""), "worker_id": worker_id,
            "current_hours": day_total, "report_hours": hours, "date": report_date,
            "project_id": project_id, "project_name": proj_name,
        }

    # Split + coefficient (default coef 1.0 = no overpay)
    coefficient = 1.0
    reason_text = ""
    if line_is_overtime and override:
        o_reg = float(override.get("regular_hours", 0))
        o_ot = float(override.get("overtime_hours", 0))
        o_coef = float(override.get("overtime_coefficient", 0))
        o_reason = (override.get("reason") or "").strip()
        if abs(o_reg + o_ot - hours) > 0.01:
            return {"status": "failed", "report_id": rid, "reason": "split_mismatch"}
        if o_reg < 0 or o_ot < 0:
            return {"status": "failed", "report_id": rid, "reason": "negative_split_value"}
        if o_coef < 1:
            return {"status": "failed", "report_id": rid, "reason": "coefficient_must_be_at_least_1"}
        if not o_reason:
            return {"status": "failed", "report_id": rid, "reason": "reason_required"}
        regular_hours, overtime_hours, coefficient, reason_text = o_reg, o_ot, o_coef, o_reason
    elif line_is_overtime:
        regular_hours = min(hours, 8)
        overtime_hours = max(0, hours - 8)
    else:
        regular_hours = hours
        overtime_hours = 0

    # A) Slip number — canonical counter_type sequence (shared by single + bulk)
    slip_number = report.get("slip_number")
    if not slip_number:
        counter = await tenant.org_counters.find_one_and_update(
            {"org_id": org_id, "counter_type": "slip_number"},
            {"$inc": {"value": 1}}, upsert=True, return_document=True,
        )
        slip_number = (counter or {}).get("value", 1)

    rate = await _get_hourly_rate_for_approval(org_id, worker_id)
    labor_cost = round(regular_hours * rate + overtime_hours * rate * coefficient, 2)
    # Р158 (Krum 03.12.2026 „Ставката към деня на работа"): the worker's rates are locked on the
    # line at its approval — the reader and the pay run cost it with them, also while unpaid
    from app.services.labor_cost_reader import rate_snapshot
    rate_worker = worker_id or report.get("employee_id") or ""
    profile = await tenant.employee_profiles.find_one(
        {"org_id": org_id, "user_id": rate_worker}, {"_id": 0}) if rate_worker else None
    snapshot = rate_snapshot(profile or {}, now)

    # B) work_session (source of truth for labor cost) — dedup like single path
    sessions_created = 0
    if worker_id and hours and hours > 0 and project_id:
        existing_ws = await tenant.work_sessions.find_one({
            "org_id": org_id, "worker_id": worker_id, "site_id": project_id,
            "smr_type_id": smr_type,
            "started_at": {"$gte": f"{report_date}T00:00:00", "$lte": f"{report_date}T23:59:59"},
            "source_method": "APPROVED_REPORT",
        })
        if not existing_ws:
            project = await tenant.projects.find_one({"id": project_id, "org_id": org_id}, {"_id": 0, "name": 1})
            session = {
                "id": str(uuid.uuid4()), "org_id": org_id,
                "worker_id": worker_id, "worker_name": report.get("worker_name", ""),
                "site_id": project_id, "site_name": (project or {}).get("name", ""),
                "smr_type_id": smr_type,   # canonical
                "smr_type": smr_type,      # compat (P1-0.5)
                "started_at": f"{report_date}T08:00:00",
                "ended_at": f"{report_date}T{8 + int(hours):02d}:{int((hours % 1) * 60):02d}:00",
                "source_method": "APPROVED_REPORT",
                "is_flagged": False, "flag_reason": None,
                "duration_hours": round(hours, 2),
                "is_overtime": line_is_overtime,
                "overtime_type": "over_8h" if line_is_overtime else None,
                "regular_hours": regular_hours, "overtime_hours": overtime_hours,
                "overtime_coefficient": coefficient,
                "overtime_reason": reason_text if line_is_overtime else None,
                "override_by_user_id": actor["id"] if (line_is_overtime and override) else None,
                "override_at": now if (line_is_overtime and override) else None,
                "hourly_rate_at_date": rate, "labor_cost": labor_cost,
                "notes": report.get("notes", ""),
                "approved_report_id": rid, "approved_by": actor["id"],
                "entered_by_admin": report.get("entered_by_admin", False),
                "entry_mode": report.get("entry_mode", "technician_portal"),
                "submitted_by": report.get("submitted_by"),
                "created_at": now, "updated_at": now,
            }
            await tenant.work_sessions.insert_one(session)
            sessions_created = 1

        # C2) activity_budget consumed
        if smr_type and project_id:
            budget = await tenant.activity_budgets.find_one({
                "org_id": org_id, "project_id": project_id, "smr_type_id": smr_type,
            })
            if budget:
                new_consumed = round((budget.get("consumed_hours", 0) or 0) + hours, 2)
                planned = budget.get("planned_hours", 0) or 1
                burn_pct = round((new_consumed / planned) * 100, 1)
                await tenant.activity_budgets.update_one(
                    {"id": budget["id"]},
                    {"$set": {"consumed_hours": new_consumed, "burn_percent": burn_pct, "last_updated": now}},
                )

        # C3) worker_calendar
        cal_existing = await tenant.worker_calendar.find_one(
            {"org_id": org_id, "worker_id": worker_id, "date": report_date}
        )
        cal_doc = {
            "org_id": org_id, "worker_id": worker_id, "date": report_date,
            "status": "working", "site_id": project_id,
            "hours": round(hours, 2), "source": "approved_report", "updated_at": now,
        }
        if cal_existing:
            await tenant.worker_calendar.update_one({"id": cal_existing["id"]}, {"$set": cal_doc})
        else:
            cal_doc["id"] = str(uuid.uuid4())
            cal_doc["created_at"] = now
            cal_doc["created_by"] = "system"
            await tenant.worker_calendar.insert_one(cal_doc)

    # D) Update report status + frozen split
    update = {
        "approval_status": "APPROVED", "status": "APPROVED",
        "approved_by": actor["id"], "approved_at": now, "updated_at": now,
        "slip_number": slip_number, "payroll_ready": True,
        "sessions_created": sessions_created,
        "regular_hours": regular_hours, "overtime_hours": overtime_hours,
        "overtime_coefficient": coefficient if line_is_overtime else None,
        "overtime_reason": reason_text if line_is_overtime else None,
        "labor_cost": labor_cost,
        "rate_snapshot": snapshot,                                   # Р158
    }
    if r190:                       # RC90 WP-03: the Owner's ⚡ „Управление" — no review (Р190)
        update.update({"r190_self_approved": True, "review_required": False})
    await tenant.employee_daily_reports.update_one({"id": rid}, {"$inc": {"version": 1}, "$set": update})
    result = await tenant.employee_daily_reports.find_one({"id": rid}, {"_id": 0})
    await audit(actor, "labor_line.approved", result, {
        "before": {"status": status}, "after": {"status": "APPROVED", "hours": hours,
                                                "labor_cost": labor_cost, "slip_number": slip_number}},
                reason=R190_REASON if r190 else None)

    # E) Hours warnings (informational)
    emp_id = report.get("employee_id") or worker_id
    r_date = report.get("report_date") or report.get("date", now[:10])
    warnings = []
    if emp_id and r_date:
        warnings = await check_employee_hours(org_id, emp_id, r_date)

    return {"status": "ok", "report_id": rid, "slip_number": slip_number,
            "overtime_applied": line_is_overtime, "report": result, "hours_warnings": warnings}


async def reject_report_one(report: dict, actor: dict, reason: str = "") -> dict:
    """
    Canonical rejection for ONE report. Does NOT raise — returns:
      {"status": "ok"|"skipped"|"failed", "report_id": ...}
    Decision A: APPROVED cannot be rejected directly (failed); already REJECTED is an
    idempotent skip; always writes rejected_by + reject_reason + updated_at.
    """
    tenant = _tenant(actor)
    rid = report["id"]
    now = _now()
    status = report.get("approval_status") or report.get("status", "")
    if status == "APPROVED":
        return {"status": "failed", "report_id": rid, "reason": "cannot_reject_approved"}
    if status == "REJECTED":
        return {"status": "skipped", "report_id": rid, "reason": "already_rejected"}
    if not await may_review(actor, report):
        return {"status": "failed", "report_id": rid, "reason": "not_project_site_manager"}
    await tenant.employee_daily_reports.update_one({"id": rid}, {"$inc": {"version": 1}, "$set": {
        "approval_status": "REJECTED", "status": "REJECTED",
        "reject_reason": reason, "rejected_by": actor["id"], "updated_at": now,
    }})
    await audit(actor, "labor_line.rejected", report, {"before": {"status": status},
                                                       "after": {"status": "REJECTED"}}, reason=reason or None)
    await _tell_author(actor, report, "report", reason, now)
    return {"status": "ok", "report_id": rid}


async def _tell_author(actor: dict, line: dict, kind: str, reason: str, at: str) -> None:
    """RC90 fix-14 (FLOW-034): who filed the report and whose work it is learn the refusal and why."""
    from app.services import decision_notice
    await decision_notice.refused(
        _tenant(actor), actor, kind=kind, record_id=line["id"], reason=reason, at=at,
        people=[line.get("submitted_by"), line.get("filed_by"), line.get("created_by"),
                line.get("worker_id") or line.get("employee_id")],
        about=line.get("worker_name"), day=line.get("date") or line.get("report_date"))


# ═══════════════════════════════════════════════════════════════════ old shape (adapters)
def _approval_of(lines: List[dict]) -> str:
    st = [(ln.get("approval_status") or ln.get("status") or "").upper() for ln in lines]
    if st and all(s == "APPROVED" for s in st):
        return "APPROVED"
    if any(s == "REJECTED" for s in st):
        return "REJECTED"
    if st and all(s in ("SUBMITTED", "APPROVED") for s in st):
        return "SUBMITTED"
    return "DRAFT"


def entry_of(line: dict) -> dict:
    """A flat line as an old-format ``day_entries`` item (the id IS the line id)."""
    return {"id": line["id"], "line_id": line["id"], "project_id": line.get("project_id"),
            "smr_id": line.get("smr_id"), "extra_work_id": line.get("extra_work_id"),
            "work_description": line.get("work_description") or line.get("smr_type") or "",
            "hours_worked": float(line.get("hours") or 0), "note": line.get("notes") or "",
            "status": line.get("status"), "smr_type": line.get("smr_type")}


async def day_lines(tenant: TenantData, org_id: str, worker_id: str, date: str) -> List[dict]:
    return await tenant.employee_daily_reports.find(
        {"org_id": org_id, "worker_id": worker_id, "date": date}, {"_id": 0}).sort("created_at", 1).to_list(500)


def old_shape_day(head_id: str, worker_id: str, date: str, lines: List[dict]) -> dict:
    """The employee's day (all live flat lines) in the shape ``DailyReportDialog`` and the
    personnel card read: ``employee_id / report_date / day_entries / approval_status``."""
    first = lines[0] if lines else {}
    return {
        "id": head_id, "org_id": first.get("org_id"), "storage": "labor_lines",
        "employee_id": worker_id, "report_date": date, "day_status": "WORKING",
        "leave_from": None, "leave_to": None, "notes": first.get("day_notes") or None,
        "day_entries": [entry_of(ln) for ln in lines],
        "total_hours": round(sum(float(ln.get("hours") or 0) for ln in lines), 2),
        "approval_status": _approval_of(lines), "line_ids": [ln["id"] for ln in lines],
        "created_by": first.get("created_by") or first.get("submitted_by"),
        "submitted_by": first.get("submitted_by"),
        "approved_by": first.get("approved_by"), "approved_at": first.get("approved_at"),
        "created_at": first.get("created_at"), "updated_at": first.get("updated_at"),
    }


# ═══════════════════════════════════════════════════════════════════ AuditEvent
async def audit(actor: dict, action: str, line: dict, diff: dict, *, reason: Optional[str] = None,
                idempotency_key: Optional[str] = None, source_channel: str = "api") -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=actor["org_id"], actor_type=ACTOR_HUMAN, actor_id=actor["id"],
        action=action, source_flow=SOURCE_FLOW, retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type="labor_line", entity_id=line.get("id"),
        scope_type="project", scope_id=line.get("project_id"), structured_diff=diff,
        reason=reason, effective_role_assignments=[actor.get("role") or ""],
        idempotency_key=idempotency_key, source_channel=source_channel))


# ═══════════════════════════════════════════════════════════════════ RC90 WP-03
# MASTER_PLAN_90 WP-03 (20.12.2026): the daily reports of every role go through this service.
# Decisions: В1 (presence from the report, flag ``report_auto_presence``, THIS object only),
# В4 (backdate: Admin / Owner / Accountant, reason + AuditEvent), Р61(3) („Закъснял — чака
# офиса"), Р182/Р183 (over 8 h → „Потвърждавам"; the technician files for his people, one by
# one or several at once, „отчетен от техник <име>"), Р188(5) (driver hours split equally
# between the objects of the day), Р190 (⚡ „Управление"; the Owner's own is saved as checked),
# О3 (moving a report to another object needs presence there and a new approval).
#
# New fields on ``employee_daily_reports`` lines (no new collection):
#   filed_by, filed_by_name, filed_by_role, source (SOURCES), over_8_confirmed,
#   over_8_confirmed_at, over_8_unconfirmed (offline), late_request, late_requested_at, late_reason, late_confirmed_by,
#   late_confirmed_at, late_confirm_reason, backdated, backdate_reason, entered_at,
#   r190_self_approved, review_required, moved_from_project_id, moved_by, moved_at,
#   move_reason, move_history[], side_activity, side_activity_type, file_ids[],
#   delivery_ids[], driver_split
# On ``attendance_entries``: source="report" (+ auto_from_report) for the presence В1 creates.
# On ``activity_catalog``: two company-wide rows (project_id None, system True,
#   labor_activity True): „Управление" and „Доставка (курс)".

LATE_STATUS = "LatePending"
LATE_LABEL = "Закъснял — чака офиса"
SOURCE_SELF = "self"
SOURCE_TECH = "technician"
SOURCE_TECH_BULK = "technician_bulk"
SOURCE_QUICK_MGMT = "quick_mgmt"
SOURCE_DRIVER = "auto_driver_trips"
SOURCE_OWNER = "owner"
SOURCES = (SOURCE_SELF, SOURCE_TECH, SOURCE_TECH_BULK, SOURCE_QUICK_MGMT, SOURCE_DRIVER, SOURCE_OWNER)
ACTIVITY_MANAGEMENT = "Управление"
ACTIVITY_DELIVERY = "Доставка (курс)"
SYSTEM_ACTIVITIES = ({"code": "RC90-MGMT", "name": ACTIVITY_MANAGEMENT},
                     {"code": "RC90-DELIVERY", "name": ACTIVITY_DELIVERY})
OVER_8 = 8.0
ERR_OVER_8 = "OVER_8_CONFIRM_REQUIRED"
ERR_DAY_LIMIT = "DAY_HOURS_LIMIT"
ERR_SIDE_TYPE = "SIDE_ACTIVITY_TYPE_REQUIRED"
ERR_LATE = "LATE_PENDING_OFFICE"
R190_REASON = "Р190: ⚡ „Управление“ на собственика — записва се направо като проверен"
LATE_CONFIRM_ROLES = BACKDATE_ROLES
MOVE_ROLES = OFFICE_ROLES + ("SiteManager",)
MAX_DAY_HOURS = 24.0


def actor_name(user: dict) -> str:
    return ("%s %s" % (user.get("first_name") or "", user.get("last_name") or "")).strip()


def derive_source(actor: dict, worker_id: str, bulk: bool = False) -> str:
    """Who filed the line for whom (MASTER_PLAN_90 WP-03 ``source``)."""
    if worker_id == actor.get("id"):
        return SOURCE_SELF
    if actor.get("role") in OFFICE_ROLES:
        return SOURCE_OWNER
    return SOURCE_TECH_BULK if bulk else SOURCE_TECH


def rc90_fields(actor: dict, plan: LinePlan, now: str) -> dict:
    """The WP-03 stamp of a new line: who filed it, the source, over-8 confirmation, and the
    date mode (late request / backdated by the office). Used by ``line_doc`` and by the
    technician path (which builds its own draft)."""
    e = plan["entry"]
    out = {"filed_by": actor["id"], "filed_by_name": actor_name(actor), "filed_by_role": actor.get("role") or "",
           "source": e.get("source") or derive_source(actor, e["worker_id"])}
    if e.get("over_8_confirmed"):
        out.update({"over_8_confirmed": True, "over_8_confirmed_at": now})
    elif e.get("over_8_unconfirmed"):                  # an offline record nobody can ask any more
        out["over_8_unconfirmed"] = True
    out.update(plan.get("paused") or {})               # Р203: the object is paused
    mode = plan.get("date_mode")
    if mode == "late":
        out.update({"status": LATE_STATUS, "late_request": True, "late_requested_at": now,
                    "late_reason": plan.get("reason") or ""})
    elif mode == "backdated":
        out.update({"backdated": True, "backdate_reason": plan.get("reason") or "", "entered_at": now})
    return out


# ─────────────────────────────────────────────── presence from the report (В1)
def auto_presence_doc(actor: dict, project_id: str, date: str, worker_id: str, now: str,
                      paused: Optional[dict] = None) -> dict:
    """The presence В1 creates: ``source=report``, on THIS object, for that day."""
    from app.routes.attendance import attendance_day_key
    return {"id": str(uuid.uuid4()), "org_id": actor["org_id"], "date": date, "project_id": project_id,
            "user_id": worker_id, "status": "Present", "note": "Автоматично от отчет",
            "auto_from_report": True, "marked_at": now, "marked_by_user_id": actor["id"],
            "source": "report", "attendance_day_key": attendance_day_key(actor["org_id"], worker_id, project_id, date),
            **(paused or {})}


async def write_auto_presence(actor: dict, plans: List[LinePlan], project_id: str, date: str, now: str,
                              session=None) -> List[dict]:
    tenant, out, done = _tenant(actor), [], set()
    kw = {} if session is None else {"session": session}
    for p in plans:
        ap = p.get("auto_presence")
        if not ap or ap["worker_id"] in done:
            continue
        done.add(ap["worker_id"])
        if await tenant.attendance_entries.find_one({"org_id": actor["org_id"], "date": date, "project_id": project_id,
                                                     "user_id": ap["worker_id"]}, {"_id": 0, "id": 1}, **kw):
            continue
        try:
            await tenant.attendance_entries.insert_one(
                auto_presence_doc(actor, project_id, date, ap["worker_id"], now, ap.get("paused")), **kw)
        except DuplicateKeyError:
            if session is not None:
                raise                              # it aborted the transaction: the record is sent again
            continue                               # a concurrent request marked it first
        out.append(ap)
    return out


async def audit_auto_presence(actor: dict, project_id: str, date: str, ap: dict) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=actor["org_id"], actor_type=ACTOR_HUMAN, actor_id=actor["id"],
        action="attendance.auto_from_report", source_flow="FLOW-013",
        retention_class=RETENTION_R1_CRITICAL_BUSINESS, entity_type="attendance",
        entity_id="%s:%s:%s" % (ap["worker_id"], project_id, date), reason="автоматично от отчет",
        structured_diff={"worker_id": ap["worker_id"], "project_id": project_id, "date": date,
                         "presence_on": ap.get("from_project_id"), "setting": REPORT_AUTO_PRESENCE,
                         "source": "report"},
        effective_role_assignments=[actor.get("role") or ""], idempotency_key=None,
        source_channel="daily_report"))
    await paused_object.audit_presence(actor, project_id, date, ap["worker_id"], ap.get("paused"), "daily_report")


async def audit_paused(actor: dict, doc: dict) -> None:
    if doc.get("project_paused"):
        await audit(actor, "labor_line.on_paused_object", doc, {
            "after": {**line_summary(doc), **paused_object.fields_of(doc)}}, reason=doc.get("pause_reason") or None)


async def audit_date_mode(actor: dict, doc: dict) -> None:
    """В4 / Р61(3): a backdated line and a late request each leave their own AuditEvent; so does
    a line on a paused object (Р203)."""
    await audit_paused(actor, doc)
    if doc.get("late_request"):
        await audit(actor, "labor_line.late_requested", doc, {"after": line_summary(doc)},
                    reason=doc.get("late_reason") or None)
    elif doc.get("backdated"):
        await audit(actor, "labor_line.backdated", doc, {"after": line_summary(doc)},
                    reason=doc.get("backdate_reason") or None)


# ─────────────────────────────────────────────── the day of a person: 24 h, over 8 h (Р182 / Р183)
async def day_hours(tenant: TenantData, org_id: str, worker_id: str, date: str) -> Dict[str, float]:
    """``{line_id: hours}`` — the person's live hours that day, flat lines and old-format
    entries (voided rows are hidden by the data layer, rejected ones do not count)."""
    out: Dict[str, float] = {}
    for r in await tenant.employee_daily_reports.find(
            {"org_id": org_id, "$or": [{"worker_id": worker_id, "date": date},
                                       {"employee_id": worker_id, "report_date": date}]},
            {"_id": 0, "id": 1, "hours": 1, "status": 1, "approval_status": 1, "day_entries": 1}).to_list(None):
        if (r.get("approval_status") or r.get("status") or "").upper() in ("REJECTED", "VOIDED"):
            continue
        hours = float(r.get("hours") or 0) + sum(float(e.get("hours_worked") or 0) for e in r.get("day_entries") or [])
        out[r["id"]] = out.get(r["id"], 0) + hours
    return out


async def check_person_day(tenant: TenantData, org_id: str, worker_id: str, worker_name: str, date: str,
                           new_hours: Any, confirmed: Optional[bool], ignore_ids: Iterable[str] = ()) -> bool:
    """The day of one person after the request: ``new_hours`` + his other lines (``ignore_ids`` —
    the lines the request replaces). Over 24 h is impossible — refused, confirmed or not
    (BOT1-03). Over 8 h → the author must confirm („Потвърждавам", Р182); ``confirmed`` None —
    the path does not ask. A request that does not add hours to the day is never refused (an old
    wrong day can be lowered). True — over 8 h, confirmed: the lines carry ``over_8_confirmed``."""
    day, ignore = await day_hours(tenant, org_id, worker_id, date), set(ignore_ids or ())
    before = round(sum(day.values()), 2)
    total = round(sum(h for i, h in day.items() if i not in ignore) + float(new_hours or 0), 2)
    if total <= OVER_8 or total <= before:
        return False
    if total > MAX_DAY_HOURS:
        raise HTTPException(status_code=400, detail={
            "error_code": ERR_DAY_LIMIT, "worker_id": worker_id, "date": date, "total_hours": total,
            "message": "%s: %s ч. за %s — едно денонощие има 24 часа. Поправете часовете."
                       % (worker_name or worker_id, total, date)})
    if confirmed is None:
        return False
    if not confirmed:
        raise HTTPException(status_code=400, detail={
            "error_code": ERR_OVER_8, "worker_id": worker_id, "date": date, "total_hours": total,
            "message": "%s: %s ч. за %s — над 8 ч. Потвърдете („Потвърждавам“), отчетът отива при "
                       "Крум за проверка." % (worker_name or worker_id, total, date)})
    return True


async def check_day(tenant: TenantData, org_id: str, date: str, plans: List[LinePlan], confirmed: Optional[bool],
                    *, ignore_ids: Iterable[str] = (), kept: Optional[Dict[str, float]] = None,
                    sync: bool = False) -> set:
    """``check_person_day`` for every person of the request, before any write: his planned lines
    of ALL objects, the lines the request changes in place (``kept``: worker → new hours, their
    ids in ``ignore_ids``) and what he already has that day. An offline record (``sync``) was
    made on the phone and cannot be asked any more: it is not lost — its lines carry
    ``over_8_unconfirmed`` for the review. Returns the people whose day is over 8 h (confirmed) —
    the caller stamps the lines it changes in place (``update_line``)."""
    over = set()
    per_worker: Dict[str, List[LinePlan]] = {wid: [] for wid in kept or {}}
    for p in plans:
        per_worker.setdefault(p["entry"]["worker_id"], []).append(p)
    ask = True if sync and confirmed is not None else confirmed
    for wid, mine in per_worker.items():
        hours = (kept or {}).get(wid, 0) + sum(float(p["entry"].get("hours") or 0) for p in mine)
        name = mine[0]["entry"].get("worker_name") if mine else (await _names(tenant, [wid])).get(wid)
        if await check_person_day(tenant, org_id, wid, name or "", date, hours, ask, ignore_ids):
            over.add(wid)
            for p in mine:
                p["entry"]["over_8_confirmed" if confirmed else "over_8_unconfirmed"] = True
    return over


# ─────────────────────────────────────────────── activities „Управление" / „Доставка (курс)"
async def ensure_system_activities(actor: dict) -> List[dict]:
    """The two company-wide labor activities in ``activity_catalog`` (idempotent)."""
    tenant, now, out = _tenant(actor), _now(), []
    for a in SYSTEM_ACTIVITIES:
        row = await tenant.activity_catalog.find_one({"org_id": actor["org_id"], "code": a["code"]}, {"_id": 0})
        if not row:
            row = {"id": str(uuid.uuid4()), "org_id": actor["org_id"], "project_id": None, "code": a["code"],
                   "name": a["name"], "default_unit": "hours", "default_material_unit_cost": 0,
                   "default_labor_unit_cost": 0, "active": True, "system": True, "labor_activity": True,
                   "created_at": now, "updated_at": now}
            await tenant.activity_catalog.insert_one(row)
            row = {k: v for k, v in row.items() if k != "_id"}
        out.append(row)
    return out


# ─────────────────────────────────────────────── one day report (all roles)
def _clean_entry(e: dict) -> dict:
    pid = (e.get("project_id") or "").strip()
    activity = re.sub(r"\s+", " ", str(e.get("activity") or "").strip())
    try:
        hours = round(float(e.get("hours") or 0), 2)
    except (TypeError, ValueError):
        hours = 0
    if not pid:
        raise HTTPException(status_code=400, detail="Всеки ред трябва да има обект.")
    if not activity:
        raise HTTPException(status_code=400, detail="Всеки ред трябва да има дейност.")
    if hours <= 0 or hours > MAX_DAY_HOURS:
        raise HTTPException(status_code=400, detail="Часовете трябва да са между 0 и 24.")
    extra = {}
    if e.get("side_activity"):                                   # FLOW-014 странична дейност
        kind = re.sub(r"\s+", " ", str(e.get("side_activity_type") or "").strip())
        if not kind:                                             # „време, място, причина и класификация"
            raise HTTPException(status_code=400, detail={
                "error_code": ERR_SIDE_TYPE, "message": "Страничната дейност иска вид (класификация)."})
        extra.update({"side_activity": True, "side_activity_type": kind})
    if e.get("file_ids"):                                        # снимки към реда (File Registry)
        extra["file_ids"] = [str(f) for f in e["file_ids"] if f]
    for k in ("delivery_ids", "driver_split"):
        if e.get(k) is not None:
            extra[k] = e[k]
    return {"worker_id": e["worker_id"], "worker_name": e.get("worker_name"), "project_id": pid,
            "activity": activity, "hours": hours, "notes": e.get("notes") or "",
            "source": e.get("source"), "extra": extra}


async def file_day_report(actor: dict, date: Optional[str], entries: List[dict], *,
                          over_8_confirmed: bool = False, late_request: bool = False,
                          reason: Optional[str] = None, submit: bool = True,
                          idempotency_key: Optional[str] = None, entry_mode: str = "rc90_portal",
                          source_channel: str = "api", pause_reason: Optional[str] = None,
                          offline: Optional[dict] = None) -> dict:
    """The ONE write of a day report for any role (worker, technician for his people, driver,
    owner): several objects and activities, every check before any write, then (``submit``)
    straight to „Проверка" (Submitted). ``entries``: ``{worker_id, project_id, activity, hours,
    notes?, source?, side_activity?, side_activity_type?, file_ids?}``.

    ``offline`` (fix-03c, PWA-02 — services/labor_offline.py): ``{"stamp": the sync fields,
    "other_day": True for a day other than the one the phone wrote it}``. The author cannot be
    asked any more, so over 8 h and a paused object are kept with their marks; everything else
    is refused as online. All lines are written in ONE transaction, straight as „Проверка"."""
    tenant, org_id = _tenant(actor), actor["org_id"]
    date = date or await local_today(actor)
    prev = await lines_by_idempotency(tenant, org_id, actor["id"], idempotency_key)
    if prev:
        return {"lines": prev, "date": prev[0].get("date"),
                "total_hours": round(sum(float(d.get("hours") or 0) for d in prev), 2), "idempotent_replay": True}
    if not entries:
        raise HTTPException(status_code=400, detail="Добавете поне един ред (обект, дейност, часове).")
    clean = [_clean_entry(e) for e in entries]
    by_project: Dict[str, List[dict]] = {}
    for e in clean:
        by_project.setdefault(e["project_id"], []).append(e)
    plans = []
    for pid, ents in by_project.items():
        plans.append((pid, await plan_lines(actor, pid, date, ents, reason=reason, late_request=late_request,
                                            day_checked=True, pause_reason=pause_reason, sync=bool(offline),
                                            check_date=bool(offline["other_day"]) if offline else None)))
    await check_day(tenant, org_id, date, [p for _pid, pl in plans for p in pl], over_8_confirmed,
                    sync=bool(offline))
    written = []
    if offline:
        written = await write_offline_day(actor, plans, date, entry_mode=entry_mode,
                                          idempotency_key=idempotency_key, stamp=offline["stamp"])
    for pid, pl in plans if not offline else []:
        written += await write_lines(actor, pl, pid, date, entry_mode=entry_mode,
                                     idempotency_key=idempotency_key, source_channel=source_channel)
    if submit and not offline:
        await submit_lines(actor, [ln for ln in written if ln.get("status") == "Draft"])
    ids = [ln["id"] for ln in written]
    lines = await tenant.employee_daily_reports.find({"org_id": org_id, "id": {"$in": ids}}, {"_id": 0}).to_list(None)
    lines.sort(key=lambda d: ids.index(d["id"]))
    return {"lines": lines, "date": date, "total_hours": round(sum(float(d.get("hours") or 0) for d in lines), 2),
            "late_request": any(d.get("status") == LATE_STATUS for d in lines)}


async def write_offline_day(actor: dict, plans: List[tuple], date: str, *, entry_mode: str,
                            idempotency_key: Optional[str], stamp: dict) -> List[dict]:
    """The lines of one offline record (``plans``: [(project_id, [LinePlan])]) and the presence
    they create, all in ONE transaction: a crash or a taken-over receipt never leaves half of a
    report. Every line carries ``sync_local_id`` + ``sync_entry_index`` (the unique index of
    PWA-02) and is inserted as Submitted, a late request as LatePending."""
    from app.services.invoice_line_lock import run_transaction
    tenant, docs, autos = _tenant(actor), [], []

    async def body(session):
        docs.clear()                               # may run again (a transaction retry)
        autos.clear()
        now = _now()
        for pid, pl in plans:
            for p in pl:
                doc = line_doc(actor, p, pid, date, now, entry_mode, idempotency_key)
                doc.update(stamp, sync_entry_index=len(docs))
                if doc["status"] == "Draft":
                    doc.update({"status": "Submitted", "submitted_at": now})
                await insert_line(tenant, doc, session=session)
                docs.append(doc)
            autos.extend([(pid, ap) for ap in await write_auto_presence(actor, pl, pid, date, now, session)])

    await run_transaction(tenant, body)
    for doc in docs:
        await audit(actor, "labor_line.created", doc, {
            "after": {**line_summary(doc), "status": doc["status"]}, "captured_at": stamp.get("captured_at"),
            "device_id": stamp.get("device_id"), "late_confirmed_by": stamp.get("late_confirmed_by")},
            idempotency_key=idempotency_key, source_channel="offline")
        await audit_date_mode(actor, doc)
    for pid, ap in autos:
        await audit_auto_presence(actor, pid, date, ap)
    return [{k: v for k, v in d.items() if k != "_id"} for d in docs]


async def file_team_report(actor: dict, date: Optional[str], project_id: str, workers: List[dict], *,
                           activity: Optional[str] = None, hours: Optional[float] = None,
                           notes: Optional[str] = None, over_8_confirmed: bool = False,
                           late_request: bool = False, reason: Optional[str] = None,
                           idempotency_key: Optional[str] = None, pause_reason: Optional[str] = None,
                           offline: Optional[dict] = None) -> dict:
    """Р183: the technician files for the people he is responsible for — one or several at once,
    the same work (each person may carry own hours / activity). Every line is stamped
    „отчетен от техник <име>" (``filed_by`` / ``filed_by_name``, ``source`` technician[_bulk])
    and goes to Krum's „Проверка"."""
    if not workers:
        raise HTTPException(status_code=400, detail="Изберете поне един човек.")
    bulk = len(workers) > 1
    entries = []
    for w in workers:
        wid = w.get("worker_id")
        if not wid:
            raise HTTPException(status_code=400, detail="Липсва човек (worker_id).")
        entries.append({"worker_id": wid, "worker_name": w.get("worker_name"), "project_id": project_id,
                        "activity": w.get("activity") or activity, "hours": w.get("hours") or hours,
                        "notes": w.get("notes") or notes or "", "file_ids": w.get("file_ids"),
                        "source": derive_source(actor, wid, bulk=bulk)})
    return await file_day_report(actor, date, entries, over_8_confirmed=over_8_confirmed,
                                 late_request=late_request, reason=reason,
                                 idempotency_key=idempotency_key, entry_mode="rc90_team_report",
                                 pause_reason=pause_reason, offline=offline)


# ─────────────────────────────────────────────── ⚡ „Управление" (Р190)
def r190_exception(report: dict, actor: dict) -> bool:
    """Р190 (newer than Р100/Р66): the Owner's own ⚡ „Управление" line is saved as checked —
    only that line (his own, filed by him, activity „Управление", source quick_mgmt, nobody else
    changed it). Every other self-approval stays refused."""
    if actor.get("role") != "Owner":
        return False
    uid = actor.get("id")
    return (report.get("source") == SOURCE_QUICK_MGMT and report.get("worker_id") == uid
            and report.get("filed_by") == uid
            and norm_activity(report.get("smr_type")) == norm_activity(ACTIVITY_MANAGEMENT)
            and set(report.get("correctors") or []) <= {uid})


async def file_quick_management(actor: dict, date: Optional[str], items: List[dict], *,
                                over_8_confirmed: bool = False, late_request: bool = False,
                                reason: Optional[str] = None, idempotency_key: Optional[str] = None,
                                pause_reason: Optional[str] = None, offline: Optional[dict] = None) -> dict:
    """⚡ „Управление" (Р190(1)): the person picks the objects and the hours for each, one send.
    Over 8 h for the day → every role confirms, the Owner too (Р182 / Р190(1), BOT1-08).
    Technician / any role → normal review. The Owner → saved as checked (approved at once,
    AuditEvent with the Р190 reason), also for a past day with a reason (В4).
    Offline: a line the author did not confirm (over 8 h) or explain (paused object) is NOT
    saved as checked — it goes to „Проверка" with its mark, for another approver."""
    await ensure_system_activities(actor)
    is_owner = actor.get("role") == "Owner"
    entries = [{"worker_id": actor["id"], "worker_name": actor_name(actor), "project_id": it.get("project_id"),
                "activity": ACTIVITY_MANAGEMENT, "hours": it.get("hours"), "notes": it.get("notes") or "",
                "source": SOURCE_QUICK_MGMT} for it in (items or [])]
    res = await file_day_report(actor, date, entries, over_8_confirmed=over_8_confirmed, late_request=late_request,
                                reason=reason, idempotency_key=idempotency_key,
                                entry_mode="rc90_quick_management", pause_reason=pause_reason, offline=offline)
    if is_owner and offline:
        # also on a repeated record: the first attempt may have stopped before the approval
        for i, ln in enumerate(res["lines"]):
            if ln.get("status") == "Submitted" and r190_exception(ln, actor) \
                    and not (ln.get("over_8_unconfirmed") or ln.get("pause_reason_missing")):
                r = await approve_report_one(ln, actor, allow_r190=True)
                if r["status"] == "ok":            # otherwise it simply waits in „Проверка"
                    res["lines"][i] = r["report"]
        res["r190_self_approved"] = all(ln.get("r190_self_approved") for ln in res["lines"])
    elif is_owner and not res.get("idempotent_replay"):
        approved = []
        for ln in res["lines"]:
            r = await approve_report_one(ln, actor, allow_r190=True)
            if r["status"] != "ok":
                raise HTTPException(status_code=400, detail=r.get("reason"))
            approved.append(r["report"])
        res["lines"], res["r190_self_approved"] = approved, True
    return res


# ─────────────────────────────────────────────── „Закъснял — чака офиса" (Р61(3))
async def list_late_pending(actor: dict, date_from: Optional[str] = None, date_to: Optional[str] = None) -> List[dict]:
    if actor.get("role") not in LATE_CONFIRM_ROLES:
        raise _forbidden("Закъснелите отчети ги вижда и потвърждава офисът.")
    q: Dict[str, Any] = {"org_id": actor["org_id"], "status": LATE_STATUS}
    if date_from or date_to:
        q["date"] = {k: v for k, v in (("$gte", date_from), ("$lte", date_to)) if v}
    return await _tenant(actor).employee_daily_reports.find(q, {"_id": 0}).sort("date", 1).to_list(None)


async def _late_line(actor: dict, line_id: str, reason: Optional[str]) -> dict:
    if actor.get("role") not in LATE_CONFIRM_ROLES:
        raise _forbidden("Закъснелия отчет го потвърждава офисът (администратор, собственик, счетоводител).")
    line = await _tenant(actor).employee_daily_reports.find_one({"id": line_id, "org_id": actor["org_id"]}, {"_id": 0})
    if not line:
        raise HTTPException(status_code=404, detail="Report not found")
    if line.get("status") != LATE_STATUS:
        raise HTTPException(status_code=400, detail={"error_code": ERR_LATE, "message": "Редът не чака офиса."})
    if not (reason or "").strip():
        raise HTTPException(status_code=400, detail={"error_code": "LABOR_BACKDATE_REASON_REQUIRED",
                                                     "message": "Посочете причина."})
    if actor.get("id") in {line.get("worker_id"), line.get("filed_by"), line.get("created_by")}:
        raise four_eyes_http()
    return line


async def confirm_late(actor: dict, line_id: str, reason: str) -> dict:
    """The office turns a late request into a backdated report (В4: reason + AuditEvent): the
    presence check runs now (В1 may create it on THIS object), then the line goes to „Проверка"
    (Submitted) and is approved by the normal four-eyes approval."""
    from app.services.project_guards import check_project_writable
    line = await _late_line(actor, line_id, reason)
    tenant, org_id, now = _tenant(actor), actor["org_id"], _now()
    await check_project_writable(line["project_id"], org_id, "отчети")
    auto = await check_presence(tenant, org_id, line["worker_id"], line.get("worker_name"), line["date"],
                                line["project_id"], allow_auto=True)
    # Р203: the reason of the request stays; paused after it was sent → the office's reason
    paused = paused_object.fields_of(line) or await paused_object.check(
        tenant, org_id, line["project_id"], line["date"], reason, missing_ok=True)
    if auto:
        auto["paused"] = paused
    await tenant.employee_daily_reports.update_one({"id": line_id, "org_id": org_id}, {"$inc": {"version": 1}, "$set": {
        "status": "Submitted", "submitted_at": now, "updated_at": now, "late_confirmed_by": actor["id"],
        "late_confirmed_at": now, "late_confirm_reason": reason, "backdated": True,
        "backdate_reason": reason, "entered_at": line.get("late_requested_at") or now, **paused}})
    if auto:
        plan = LinePlan(entry={"worker_id": line["worker_id"]}, auto_presence=auto)
        for ap in await write_auto_presence(actor, [plan], line["project_id"], line["date"], now):
            await audit_auto_presence(actor, line["project_id"], line["date"], ap)
    after = await tenant.employee_daily_reports.find_one({"id": line_id, "org_id": org_id}, {"_id": 0})
    await audit(actor, "labor_line.late_confirmed", after, {"before": {"status": LATE_STATUS},
                                                            "after": {"status": "Submitted", "backdated": True}},
                reason=reason)
    return after


async def reject_late(actor: dict, line_id: str, reason: str) -> dict:
    """The office refuses a late request: the line is voided (kept in history, the slot freed)."""
    from app.services import attendance_void
    line = await _late_line(actor, line_id, reason)
    await attendance_void.void_reports(_tenant(actor), actor, [line], reason)
    await audit(actor, "labor_line.late_rejected", line, {"before": {"status": LATE_STATUS},
                                                          "after": {"status": "voided"}}, reason=reason)
    await _tell_author(actor, line, "late_report", reason, _now())
    return {"id": line_id, "status": "voided", "reason": reason}


# ─────────────────────────────────────────────── undo the effects of an approval
async def reverse_approval_effects(actor: dict, report: dict, why: str) -> None:
    """What an approval wrote, undone (moved here from ``POST /daily-reports/{id}/reset``,
    logic unchanged): the work_sessions are flagged ``voided_by_<why>`` and the activity
    budget gives the hours back."""
    tenant, org_id, now = _tenant(actor), actor["org_id"], _now()
    await tenant.work_sessions.update_many(
        {"approved_report_id": report["id"], "org_id": org_id},
        {"$set": {"is_flagged": True, "flag_reason": "voided_by_%s" % why, "updated_at": now}})
    smr_type = report.get("smr_type") or report.get("activity_type", "")
    hours = report.get("hours") or report.get("hours_worked", 0)
    if smr_type and report.get("project_id") and hours:
        budget = await tenant.activity_budgets.find_one({"org_id": org_id, "project_id": report["project_id"],
                                                         "smr_type_id": smr_type})
        if budget:
            new_consumed = max(0, round((budget.get("consumed_hours", 0) or 0) - hours, 2))
            planned = budget.get("planned_hours", 0) or 1
            await tenant.activity_budgets.update_one({"id": budget["id"]}, {"$set": {
                "consumed_hours": new_consumed, "burn_percent": round((new_consumed / planned) * 100, 1),
                "last_updated": now}})


async def void_line_links(actor: dict, report: dict, why: str) -> None:
    # PR 4 / Р151 (FLOW-019): a change of the approved line voids its downtime classification
    from app.services.labor_downtime_service import void_for_line_change
    await void_for_line_change(actor, report, why)
    # AUDIT-2 M1: ... and its akord quantity (approved for the line as it was)
    from app.services.labor_quantity_service import void_for_line_change as void_quantity_for_line_change
    await void_quantity_for_line_change(actor, report, why)


# ─────────────────────────────────────────────── move to another object (О3)
async def move_line(actor: dict, line_id: str, new_project_id: str, reason: str,
                    new_activity: Optional[str] = None) -> dict:
    """О3: the office (Admin / Owner / Accountant) or the approver (SiteManager of BOTH
    objects) moves a report line to the right object BEFORE payment. The new object needs a
    presence (В1 may create it), the slot there must be free, and the line needs a NEW approval
    (an approved line is reset: work_session flagged, budget, downtime and akord voided)."""
    from app.services.project_guards import check_project_writable
    if actor.get("role") not in MOVE_ROLES:
        raise _forbidden("Отчет на друг обект местят офисът и одобряващият.")
    if not (reason or "").strip():
        raise HTTPException(status_code=400, detail={"error_code": "MOVE_REASON_REQUIRED",
                                                     "message": "Посочете причина за преместването."})
    tenant, org_id, now = _tenant(actor), actor["org_id"], _now()
    line = await tenant.employee_daily_reports.find_one({"id": line_id, "org_id": org_id}, {"_id": 0})
    if not line:
        raise HTTPException(status_code=404, detail="Report not found")
    if not line.get("worker_id"):
        raise HTTPException(status_code=400, detail="Старият формат на отчет не се мести — отвори деня.")
    if actor.get("role") not in OFFICE_ROLES:                    # BOT1-07: the object it leaves, too
        await check_may_report(tenant, actor, "", line.get("project_id"))
    check_not_paid(line)
    if line.get("status") == LATE_STATUS:
        raise HTTPException(status_code=400, detail={"error_code": ERR_LATE,
                                                     "message": "Първо офисът потвърждава закъснелия отчет."})
    activity = new_activity or line.get("smr_type")
    if new_project_id == line.get("project_id") and norm_activity(activity) == norm_activity(line.get("smr_type")):
        raise HTTPException(status_code=400, detail="Редът вече е на този обект.")
    project = await tenant.projects.find_one({"id": new_project_id, "org_id": org_id}, {"_id": 0, "id": 1, "name": 1})
    if not project:
        await check_project_writable(new_project_id, org_id, "отчети")
        raise HTTPException(status_code=404, detail="Project not found")
    await check_project_writable(new_project_id, org_id, "отчети")
    if actor.get("role") not in OFFICE_ROLES:
        await check_may_report(tenant, actor, "", new_project_id)
    found = await find_existing(tenant, org_id, line["worker_id"], line["date"], new_project_id, activity,
                                ignore_ids=[line_id])
    if found:
        raise LaborLineExists(found)
    auto = await check_presence(tenant, org_id, line["worker_id"], line.get("worker_name"), line["date"],
                                new_project_id, allow_auto=True)
    # Р203: on a paused object the reason of the move is the reason
    paused = await paused_object.check(tenant, org_id, new_project_id, line["date"], reason, missing_ok=True)
    if auto:
        auto["paused"] = paused
    was = (line.get("approval_status") or line.get("status") or "").upper()
    if was == "APPROVED":
        await reverse_approval_effects(actor, line, "move")
        await void_line_links(actor, line, "line_moved")
    hist = {"from_project_id": line.get("project_id"), "to_project_id": new_project_id,
            "from_activity": line.get("smr_type"), "to_activity": activity, "status_before": line.get("status"),
            "by": actor["id"], "at": now, "reason": reason}
    upd = {"project_id": new_project_id, "smr_type": activity,
           "labor_key": labor_key(line["worker_id"], line["date"], new_project_id, activity),
           "moved_from_project_id": line.get("project_id"), "moved_by": actor["id"], "moved_at": now,
           "move_reason": reason, "updated_at": now, "last_edited_by": actor["id"], "last_edited_at": now,
           **paused_object.moved(line, paused)}
    if was in ("APPROVED", "SUBMITTED"):
        upd.update({"status": "Submitted", "approval_status": "SUBMITTED", "approved_by": None, "approved_at": None,
                    "payroll_ready": False, "sessions_created": 0})
    await tenant.employee_daily_reports.update_one({"id": line_id, "org_id": org_id},
                                                   {"$inc": {"version": 1}, "$set": upd, "$push": {"move_history": hist},
                                                    "$addToSet": {"correctors": actor["id"]}})
    if auto:
        plan = LinePlan(entry={"worker_id": line["worker_id"]}, auto_presence=auto)
        for ap in await write_auto_presence(actor, [plan], new_project_id, line["date"], now):
            await audit_auto_presence(actor, new_project_id, line["date"], ap)
    after = await tenant.employee_daily_reports.find_one({"id": line_id, "org_id": org_id}, {"_id": 0})
    await audit(actor, "labor_line.moved", after, {
        "before": {"project_id": hist["from_project_id"], "smr_type": hist["from_activity"], "status": line.get("status")},
        "after": {"project_id": new_project_id, "smr_type": activity, "status": after.get("status"), **paused}}, reason=reason)
    return after


# ─────────────────────────────────────────────── driver day (Р188(5)) — for WP-05
def split_equally(total: float, n: int) -> List[float]:
    """``total`` hours over ``n`` objects, 2 decimals, the rounding rest on the last one (Σ == total)."""
    if n <= 0:
        return []
    part = round(total / n, 2)
    parts = [part] * (n - 1)
    return parts + [round(total - sum(parts), 2)]


def _iso(v: Any) -> Optional[datetime]:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


async def create_driver_day_report(driver: dict, date: Optional[str], deliveries: List[dict], *,
                                   total_hours: Optional[float] = None, over_8_confirmed: bool = False,
                                   idempotency_key: Optional[str] = None, actor: Optional[dict] = None,
                                   pause_reason: Optional[str] = None) -> dict:
    """RC90 WP-03 → WP-05 contract (published 20.12.2026; WP-05 calls it from „🏁 Приключвам за
    днес" through an adapter). Р188(5): the driver's hours of the day are split EQUALLY between
    the objects of his trips; the report is made automatically and goes to „Проверка".

    Arguments
      driver      — the session user of the driver (``id``, ``org_id``, ``role``, names); he is
                    the worker of every line.
      date        — ``YYYY-MM-DD`` (default: the tenant's day). A past date is filed as a late
                    request („Закъснял — чака офиса", Р61(3)), never as a report.
      deliveries  — ``[{"delivery_id": str, "project_id": str, "started_at"?: ISO,
                    "ended_at"?: ISO, "hours"?: float}]``; the objects are the distinct
                    ``project_id`` in first-seen order.
      total_hours — the hours of the day; if omitted: the span min(started_at) → max(ended_at),
                    else Σ ``hours`` of the deliveries.
      over_8_confirmed — the driver confirmed a day over 8 h (Р182) — else 400
                    ``OVER_8_CONFIRM_REQUIRED``.
      idempotency_key — the same key again returns the lines it wrote.
      actor       — who triggers it (default the driver himself); same checks as any report.
      pause_reason — Р203: why there was a delivery to a temporarily paused object; without it 422
                    ``PROJECT_PAUSED_REASON_REQUIRED`` before any write, once for all paused objects
                    (``paused_projects``). It is kept only on the lines of the paused objects.

    Writes one line per object: activity „Доставка (курс)", ``source=auto_driver_trips``,
    ``delivery_ids`` of that object, ``driver_split`` = {total_hours, objects}, status Submitted.
    Presence: В1 (``report_auto_presence`` ON → created on each object; OFF → 400
    ``PRESENCE_REQUIRED_ON_OBJECT`` like any report). A second close of the same day → 409
    ``LABOR_LINE_EXISTS``.

    Returns ``{"lines": [...], "date", "total_hours", "split": {project_id: hours},
    "late_request": bool}``.
    """
    actor = actor or driver
    if not deliveries:
        raise HTTPException(status_code=400, detail="Няма курсове за деня.")
    projects: List[str] = []
    by_project: Dict[str, List[str]] = {}
    for d in deliveries:
        pid = d.get("project_id")
        if not pid:
            raise HTTPException(status_code=400, detail="Курс без обект.")
        if pid not in by_project:
            projects.append(pid)
            by_project[pid] = []
        if d.get("delivery_id"):
            by_project[pid].append(str(d["delivery_id"]))
    if total_hours is None:
        starts = [s for s in (_iso(d.get("started_at")) for d in deliveries) if s]
        ends = [e for e in (_iso(d.get("ended_at")) for d in deliveries) if e]
        if starts and ends and max(ends) > min(starts):
            total_hours = (max(ends) - min(starts)).total_seconds() / 3600.0
        else:
            total_hours = sum(float(d.get("hours") or 0) for d in deliveries)
    total = round(float(total_hours or 0), 2)
    if total <= 0:
        raise HTTPException(status_code=400, detail="Няма часове за деня.")
    split = dict(zip(projects, split_equally(total, len(projects))))
    tenant, org_id, date = _tenant(actor), actor["org_id"], date or await local_today(actor)
    if not await lines_by_idempotency(tenant, org_id, actor["id"], idempotency_key):   # a repeat asks nothing
        await paused_object.check_all(tenant, org_id, [p for p in projects if split[p] > 0], date, pause_reason)
    await ensure_system_activities(actor)
    entries = [{"worker_id": driver["id"], "worker_name": actor_name(driver), "project_id": pid,
                "activity": ACTIVITY_DELIVERY, "hours": split[pid], "source": SOURCE_DRIVER,
                "notes": "Автоматично от курсовете (%d)" % len(by_project[pid]),
                "delivery_ids": by_project[pid], "driver_split": {"total_hours": total, "objects": len(projects)}}
               for pid in projects if split[pid] > 0]
    res = await file_day_report(actor, date, entries, over_8_confirmed=over_8_confirmed,
                                late_request=True, reason="Автоматичен отчет от курсовете",
                                idempotency_key=idempotency_key, entry_mode="rc90_driver_day",
                                source_channel="driver_day", pause_reason=pause_reason)
    res["split"] = split
    return res
