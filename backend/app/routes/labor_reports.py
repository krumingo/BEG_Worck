"""
Routes — RC90 WP-03 „Труд: отчети и присъствие" (MASTER_PLAN_90, 20.12.2026).

The daily report of EVERY role, one write path (``labor_report_service``, LAB-R96 / Р100),
storage ``employee_daily_reports`` (flat lines). No new collection.

* ``POST /labor/day-report``        — my day: several objects and activities (worker, technician,
                                      driver, site manager, owner — Р182); over 8 h → confirm.
* ``POST /labor/team-report``       — the technician for his people, one or several at once with
                                      the same work, „отчетен от техник <име>" (Р183).
* ``POST /labor/quick-management``  — ⚡ „Управление" by object (Р190(1)); the Owner's own is
                                      saved as checked (Р190, the one four-eyes exception).
* ``GET  /labor/late-pending``      — the office's „Закъснял — чака офиса" queue (Р61(3)).
* ``POST /labor/lines/{id}/confirm-late`` / ``reject-late`` — the office decides (В4: reason).
* ``POST /labor/lines/{id}/move``   — move a line to the right object, new approval (О3).
* ``GET  /labor/system-activities`` — „Управление" and „Доставка (курс)" (``activity_catalog``).

Every write: tenant guard (session user), module M4 (as ``/daily-reports``), the service's
who-for-whom / project writable / backdate / presence / conflict checks, ``Idempotency-Key``,
AuditEvent ``labor_line.*``.
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.deps.modules import require_m4
from app.services import labor_report_service as labor

router = APIRouter(tags=["Labor reports (RC90 WP-03)"])


class DayEntry(BaseModel):
    project_id: str
    activity: str
    hours: float
    notes: Optional[str] = None
    side_activity: bool = False                 # FLOW-014 странична дейност (6 + 2 = 8, no double count)
    side_activity_type: Optional[str] = None
    file_ids: List[str] = Field(default_factory=list)   # снимки към реда (File Registry ids)


class DayReport(BaseModel):
    date: Optional[str] = None
    entries: List[DayEntry]
    over_8_confirmed: bool = False
    late_request: bool = False                  # Р61(3) „Закъснял — чака офиса"
    reason: Optional[str] = None                # backdate reason (office) / why late
    pause_reason: Optional[str] = None          # Р203: why on a paused object (else ``reason``)


class TeamWorker(BaseModel):
    worker_id: str
    worker_name: Optional[str] = None
    hours: Optional[float] = None
    activity: Optional[str] = None
    notes: Optional[str] = None
    file_ids: List[str] = Field(default_factory=list)


class TeamReport(BaseModel):
    date: Optional[str] = None
    project_id: str
    activity: Optional[str] = None
    hours: Optional[float] = None
    notes: Optional[str] = None
    workers: List[TeamWorker]
    over_8_confirmed: bool = False
    late_request: bool = False
    reason: Optional[str] = None
    pause_reason: Optional[str] = None          # Р203: why on a paused object (else ``reason``)


class QuickItem(BaseModel):
    project_id: str
    hours: float
    notes: Optional[str] = None


class QuickManagement(BaseModel):
    date: Optional[str] = None
    items: List[QuickItem]
    over_8_confirmed: bool = False
    late_request: bool = False
    reason: Optional[str] = None
    pause_reason: Optional[str] = None          # Р203: why on a paused object (else ``reason``)


class Reason(BaseModel):
    reason: str = ""


class MoveLine(BaseModel):
    project_id: str
    reason: str = ""
    activity: Optional[str] = None


def _idem(request: Request) -> Optional[str]:
    return request.headers.get("Idempotency-Key")


@router.post("/labor/day-report", status_code=201)
async def post_day_report(data: DayReport, request: Request, user: dict = Depends(require_m4)):
    entries = [dict(e.model_dump(), worker_id=user["id"]) for e in data.entries]
    return await labor.file_day_report(user, data.date, entries, over_8_confirmed=data.over_8_confirmed,
                                       late_request=data.late_request, reason=data.reason,
                                       idempotency_key=_idem(request), entry_mode="rc90_day_report",
                                       pause_reason=data.pause_reason or data.reason)


@router.post("/labor/team-report", status_code=201)
async def post_team_report(data: TeamReport, request: Request, user: dict = Depends(require_m4)):
    return await labor.file_team_report(user, data.date, data.project_id, [w.model_dump() for w in data.workers],
                                        activity=data.activity, hours=data.hours, notes=data.notes,
                                        over_8_confirmed=data.over_8_confirmed, late_request=data.late_request,
                                        reason=data.reason, idempotency_key=_idem(request),
                                        pause_reason=data.pause_reason or data.reason)


@router.post("/labor/quick-management", status_code=201)
async def post_quick_management(data: QuickManagement, request: Request, user: dict = Depends(require_m4)):
    return await labor.file_quick_management(user, data.date, [i.model_dump() for i in data.items],
                                             over_8_confirmed=data.over_8_confirmed, late_request=data.late_request,
                                             reason=data.reason, idempotency_key=_idem(request),
                                             pause_reason=data.pause_reason or data.reason)


@router.get("/labor/late-pending")
async def get_late_pending(date_from: Optional[str] = None, date_to: Optional[str] = None,
                           user: dict = Depends(require_m4)):
    items = await labor.list_late_pending(user, date_from, date_to)
    return {"items": items, "count": len(items), "label": labor.LATE_LABEL}


@router.post("/labor/lines/{line_id}/confirm-late")
async def post_confirm_late(line_id: str, data: Reason, user: dict = Depends(require_m4)):
    return await labor.confirm_late(user, line_id, data.reason)


@router.post("/labor/lines/{line_id}/reject-late")
async def post_reject_late(line_id: str, data: Reason, user: dict = Depends(require_m4)):
    return await labor.reject_late(user, line_id, data.reason)


@router.post("/labor/lines/{line_id}/move")
async def post_move_line(line_id: str, data: MoveLine, user: dict = Depends(require_m4)):
    return await labor.move_line(user, line_id, data.project_id, data.reason, data.activity)


@router.get("/labor/system-activities")
async def get_system_activities(user: dict = Depends(require_m4)):
    return {"items": await labor.ensure_system_activities(user), "sources": list(labor.SOURCES)}
