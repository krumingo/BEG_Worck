"""
RC90 WP-03 — Р203 (Krum 21.12.2026 „Да, с причина … с предупреждение"): presence and labor on a
temporarily paused object (project status ``Paused``, FLOW-001 P-04A; ``project_status_flow``).

* From the day of the pause on (that day included) a presence / a report is accepted only with a
  reason: no reason → 422 ``PROJECT_PAUSED_REASON_REQUIRED``, nothing written. The days before the
  pause are unchanged. Every other status keeps its behaviour (``project_guards``).
* The record carries ``project_paused``, ``paused_from`` and ``pause_reason`` (the mark in the
  review lists), leaves an AuditEvent and goes through the usual approval.
* The driver's „🏁 Приключвам за днес" asks him like any report (fix-03e): nothing is written
  without the reason, one answer for all paused objects of the day.
* A record nobody can ask any more (offline) is never lost: it is written with ``pause_reason_missing`` — „без причина – за проверка" (as over 8 h, Р182).
* The pause day: ``pause.pause_date`` → the moment of the pause → the status history (AuditEvent)
  → unknown: the object counts as paused from today (``known`` False).
"""
from __future__ import annotations

from datetime import date as _date, datetime, timezone
from typing import Any, Dict, Iterable, Optional

from fastapi import HTTPException

from app.services.project_status_flow import PAUSED

ERR_PAUSED = "PROJECT_PAUSED_REASON_REQUIRED"
MAX_REASON = 500
#: what a record carries; copied from a late request to the presence its confirmation creates
FIELDS = ("project_paused", "paused_from", "pause_reason", "pause_reason_missing")


def _day(value: Any) -> Optional[str]:
    try:
        return _date.fromisoformat(str(value or "")[:10]).isoformat()
    except ValueError:
        return None


async def _zone(tenant):
    from app.services.offline_sync import zone
    org = await tenant.own_organization({"_id": 0, "org_timezone": 1})
    return zone((org or {}).get("org_timezone"))


def _local(moment: Any, tz) -> Optional[str]:
    from app.services.offline_sync import local_day
    try:
        dt = datetime.fromisoformat(str(moment).replace("Z", "+00:00"))
    except ValueError:
        return None
    return local_day(dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc), tz)


async def _from_history(tenant, project_id: str) -> Optional[str]:
    """When the status last became Paused, by the canonical AuditEvents of the object."""
    rows = await tenant._db["audit_events"].find(                 # noqa: SLF001 — read only, own tenant
        {"tenant_id": tenant.org_id, "entity_type": "project", "entity_id": project_id,
         "structured_diff.after.status": PAUSED},
        {"_id": 0, "occurred_at": 1}).sort("sequence", -1).to_list(1)
    return rows[0].get("occurred_at") if rows else None


async def paused_since(tenant, org_id: str, project_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """``{"from": day, "known": bool, "message"}`` for a paused object, else None."""
    if not project_id:
        return None
    project = await tenant.projects.find_one({"id": project_id, "org_id": org_id},
                                             {"_id": 0, "status": 1, "pause": 1})
    if not project or project.get("status") != PAUSED:
        return None
    pause = project.get("pause") or {}
    day, tz = _day(pause.get("pause_date")), None
    if not day:
        tz = await _zone(tenant)
        moment = pause.get("paused_at") or await _from_history(tenant, project_id)
        day = _local(moment, tz) if moment else None
    known = bool(day)
    if not day:
        now = datetime.now(timezone.utc)                          # "today": the local or the UTC day
        day = min(now.strftime("%Y-%m-%d"), _local(now.isoformat(), tz))
    shown = "%s.%s.%s" % (day[8:10], day[5:7], day[:4])
    return {"from": day, "known": known,
            "message": "Обектът е временно спрян от %s." % shown if known else
                       "Обектът е временно спрян (датата не е записана — смята се от днес, %s)." % shown}


async def check(tenant, org_id: str, project_id: Optional[str], day: str, reason: Optional[str],
                *, missing_ok: bool = False) -> Dict[str, Any]:
    """The fields of a presence / labor record for ``day``: ``{}`` — the rule does not apply."""
    since = await paused_since(tenant, org_id, project_id)
    if not since or not day or day < since["from"]:
        return {}
    out = {"project_paused": True, "paused_from": since["from"]}
    reason = reason.strip() if isinstance(reason, str) else ""
    if reason and (len(reason) <= MAX_REASON or missing_ok):
        return {**out, "pause_reason": reason[:MAX_REASON]}
    if missing_ok:
        return {**out, "pause_reason_missing": True}
    raise HTTPException(status_code=422, detail={
        "error_code": ERR_PAUSED, "project_id": project_id, "date": day,
        "paused_from": since["from"], "paused_from_known": since["known"],
        "message": since["message"] + (" Причината е до %d знака." % MAX_REASON if reason else
                                       " Присъствие и отчет за този ден се приемат само с причина.")})


async def check_all(tenant, org_id: str, project_ids: Iterable[str], day: str,
                    reason: Optional[str]) -> None:
    """One question for a write to several objects: refuses like ``check`` for the first one, and
    ``paused_projects`` names every paused object the reason will stand on."""
    refusals = []
    for pid in dict.fromkeys(project_ids):
        try:
            await check(tenant, org_id, pid, day, reason)
        except HTTPException as exc:
            refusals.append(exc)
    if refusals:
        first = refusals[0]
        raise HTTPException(status_code=first.status_code, detail={
            **first.detail, "paused_projects": [{"project_id": x.detail["project_id"],
                                                 "message": x.detail["message"]} for x in refusals]})


def fields_of(record: Dict[str, Any]) -> Dict[str, Any]:
    return {k: record[k] for k in FIELDS if record.get(k)}


def moved(record: Dict[str, Any], paused: Dict[str, Any]) -> Dict[str, Any]:
    """The update of a record that goes to another object: the new marks, the old ones cleared."""
    return {**{k: None for k in FIELDS if record.get(k)}, **paused}


async def audit_presence(actor: Dict[str, Any], project_id: str, day: str, worker_id: str,
                         paused: Optional[Dict[str, Any]], source_channel: str) -> None:
    """A presence on a paused object leaves its AuditEvent with the reason."""
    if not paused:
        return
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    from app.db import db
    await record_event(db, build_event(
        tenant_id=actor["org_id"], actor_type=ACTOR_HUMAN, actor_id=actor["id"],
        action="attendance.on_paused_object", source_flow="FLOW-013",
        retention_class=RETENTION_R1_CRITICAL_BUSINESS, entity_type="attendance",
        entity_id="%s:%s:%s" % (worker_id, project_id, day), reason=paused.get("pause_reason"),
        structured_diff={"worker_id": worker_id, "project_id": project_id, "date": day, **paused},
        effective_role_assignments=[actor.get("role") or ""], idempotency_key=None,
        source_channel=source_channel))
