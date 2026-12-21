"""
RC90 fix-03c — the reports of the field portal in the offline queue (PWA-02, R61).

Three operations of the EXISTING queue (no second queue, no new collection), one for each write
of ``routes/labor_reports.py``, with the same body:

* ``labor.day_report``        — my day (``POST /labor/day-report``);
* ``labor.team_report``       — the technician for his people (``POST /labor/team-report``);
* ``labor.quick_management``  — ⚡ „Управление" (``POST /labor/quick-management``).

Everything is written by ``labor_report_service`` (Р96 / Р100), as online:

* the day is the day the phone wrote it (``captured_date``). ``payload.date`` may name an EARLIER
  day — then the online rule applies (``check_backdate``: a technician only as „Закъснял — чака
  офиса", the office with a reason); a later day is refused;
* a record that reaches the server on a later day is late (``offline_sync.late_reason``): it is not
  a report until Owner / Admin confirms it in the console, exactly as ``technician.daily_report``;
* nobody can be asked any more, so over 8 h → ``over_8_unconfirmed`` and a paused object without
  a reason → ``pause_reason_missing`` (Р203); over 24 h, no presence, foreign object … → refused,
  with the reason in the receipt, and the record stays on the phone;
* ``payload.request_key`` — the Idempotency-Key of the online attempt whose answer was lost: if
  that attempt did write, its lines are the result and nothing is written twice.
"""
from __future__ import annotations

from datetime import date as day_type
from typing import Any, Dict, List

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.db import db
from app.services import labor_report_service as labor
from app.services import offline_sync as sync
from app.tenancy.data_access import TenantData

DAY_REPORT, TEAM_REPORT, QUICK_MANAGEMENT = "labor.day_report", "labor.team_report", "labor.quick_management"
OPS = (DAY_REPORT, TEAM_REPORT, QUICK_MANAGEMENT)
MAX_KEY = 200


def _answer(lines: List[dict], date: str, *, replay: bool = False) -> Dict[str, Any]:
    return {"entity_type": "daily_report", "entity_id": lines[0]["id"], "draft_report_ids": [ln["id"] for ln in lines],
            "date": lines[0].get("date") or date, "total_hours": round(sum(float(x.get("hours") or 0) for x in lines), 2),
            "over_8_unconfirmed": any(ln.get("over_8_unconfirmed") for ln in lines),
            "pause_reason_missing": any(ln.get("pause_reason_missing") for ln in lines),
            "late_request": any(ln.get("status") == labor.LATE_STATUS for ln in lines),
            **({"already": True} if replay else {})}


def _body(op: str, payload: Dict[str, Any]):
    """The same model as the online endpoint."""
    from app.routes import labor_reports as routes
    model = {DAY_REPORT: routes.DayReport, TEAM_REPORT: routes.TeamReport,
             QUICK_MANAGEMENT: routes.QuickManagement}[op]
    try:
        return model(**payload)
    except Exception as exc:                                   # noqa: BLE001 — pydantic
        raise sync.SyncRejected("PAYLOAD_INVALID", "Невалиден отчет: %s" % str(exc)[:200])


def _people(op: str, data, user: Dict[str, Any]) -> List[tuple]:
    """[(worker, object, hours)] of the record."""
    if op == TEAM_REPORT:
        return [(w.worker_id, data.project_id, w.hours or data.hours) for w in data.workers]
    return [(user["id"], e.project_id, e.hours) for e in (data.entries if op == DAY_REPORT else data.items)]


async def _paid_day(tenant, op: str, data, user: Dict[str, Any], date: str) -> None:
    """R61-4: a day already in the payroll takes no field record — only a correction. A line that
    is only submitted / approved does NOT close the day for ANOTHER activity (as online; the same
    activity is „Вече има отчет")."""
    from app.services.attendance_void import correction_locked, lock_kind
    for wid, pid, hours in _people(op, data, user):
        why = await correction_locked(tenant, {"user_id": wid, "date": date, "project_id": pid})
        if why and why not in ("report_submitted", "report_approved"):
            kind = lock_kind(why)
            raise sync.SyncConflict(
                entity_type="daily_report", entity_id="%s:%s" % (wid, date), kind=kind,
                office={"date": date, "worker_id": wid, "project_id": pid, "closed": kind},
                field={"date": date, "worker_id": wid, "project_id": pid, "hours": hours})


async def _file(op: str, user: Dict[str, Any], env: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    from app.deps.modules import require_module
    from app.services.offline_sync_handlers import _stamp
    await require_module("M4", user)                           # the gate of the /labor/* routes
    payload = dict(env["payload"] or {})
    key = str(payload.pop("request_key", None) or env["idempotency_key"])[:MAX_KEY]
    captured = ctx["captured_date"]
    date = payload.get("date") or captured
    try:
        date = day_type.fromisoformat(date).isoformat()
    except (TypeError, ValueError):
        raise sync.SyncRejected("PAYLOAD_INVALID", "Невалидна дата на отчета")
    if date > captured:
        raise sync.SyncRejected(labor.ERR_FUTURE, "Отчет за бъдеща дата (%s) не се приема — отчита се свършена "
                                                  "работа." % date)
    data = _body(op, {**payload, "date": date})
    tenant = TenantData.for_user(db, user)
    prev = await labor.lines_by_idempotency(tenant, user["org_id"], user["id"], key)
    if not prev:
        await _paid_day(tenant, op, data, user, date)
    stamp = _stamp(env, ctx)
    if ctx.get("confirmed_by") and data.reason:
        stamp["late_reason"] = data.reason
    common = {"over_8_confirmed": data.over_8_confirmed, "late_request": data.late_request, "reason": data.reason,
              "idempotency_key": key, "pause_reason": data.pause_reason or data.reason,
              # confirmed by the office in the console → its decision is the permission for the day
              "offline": {"stamp": stamp, "other_day": date < captured and not ctx.get("confirmed_by")}}
    try:
        if op == TEAM_REPORT:
            res = await labor.file_team_report(user, date, data.project_id, [w.model_dump() for w in data.workers],
                                               activity=data.activity, hours=data.hours, notes=data.notes, **common)
        elif op == QUICK_MANAGEMENT:
            res = await labor.file_quick_management(user, date, [i.model_dump() for i in data.items], **common)
        else:
            res = await labor.file_day_report(user, date, [dict(e.model_dump(), worker_id=user["id"])
                                                           for e in data.entries],
                                              entry_mode="rc90_day_report", **common)
    except (labor.LaborLineExists, DuplicateKeyError) as exc:
        # the online attempt or another sender of the same record was first: its lines answer
        mine = await labor.lines_by_idempotency(tenant, user["org_id"], user["id"], key)
        if mine:
            return _answer(mine, date, replay=True)
        if isinstance(exc, DuplicateKeyError):
            raise
        ex = exc.existing
        if ex.get("same_request"):
            raise HTTPException(status_code=400, detail={"error_code": labor.ERR_EXISTS,
                                                         "message": exc.detail["message"]})
        raise sync.SyncConflict(
            entity_type="daily_report", entity_id=ex.get("line_id") or "%s:%s" % (ex.get("worker_id"), date),
            office=dict(ex, message=exc.detail["message"]),
            field={"date": date, "worker_id": ex.get("worker_id"), "smr_type": ex.get("activity")},
            kind="already_recorded")
    except HTTPException as exc:
        # fix-03d: the list of objects on the phone may be up to 72 h old
        if exc.status_code == 404 and exc.detail == "Project not found":
            raise sync.SyncRejected("PROJECT_NOT_FOUND", "Обектът вече го няма в програмата. Изберете друг обект "
                                                         "или попитайте офиса.", 404)
        raise
    return _answer(res["lines"], date, replay=bool(res.get("idempotent_replay")))


def _handler(op: str):
    async def handle(user, env, ctx):
        return await _file(op, user, env, ctx)
    handle.__name__ = op.replace(".", "_")
    return handle


def register() -> None:
    for op in OPS:
        handler = _handler(op)
        sync.register(op, handler, confirm=handler)
