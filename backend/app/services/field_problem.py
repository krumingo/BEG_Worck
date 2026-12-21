"""
RC90 WP-16 — „⚠️ Проблем“ from the phone (Р182, FLOW-026).

The object, what is wrong and photos → one alarm of type ``field_problem`` in ``alarm_events``
for the managers of the object. The photos are files of the File Registry (WP-10): the phone
uploads them first and sends only their ids. A person reports only on his own objects.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.db import db
from app.services import alarm_access, alarm_engine, alarm_rules as ar
from app.services.project_lifecycle import refuse
from app.tenancy.data_access import TenantData

REPORTERS = ("Worker", "Technician", "Driver", "SiteManager", "Admin", "Owner")
ANY_SITE = ("Owner", "Admin")
MAX_TEXT, MAX_FILES = 2000, 8
CLOSED_PROJECTS = ("Archived", "Cancelled")
#: a driver stands on the objects of his trips; how long back such a trip counts
TRIP_DAYS = 14
OP_TYPE = "field.problem"


async def my_sites(tenant, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The objects the person may report on: the Owner and the Admin — all, everybody else — the
    ones he is on, a driver also the ones he drives to."""
    flt: Dict[str, Any] = {"status": {"$nin": list(CLOSED_PROJECTS)}}
    if user.get("role") not in ANY_SITE:
        ids = await alarm_access.own_sites(tenant, user)
        if user.get("role") == "Driver":
            from app.services.deliveries.constants import TRIP_KIND
            since = (datetime.now(timezone.utc) - timedelta(days=TRIP_DAYS)).isoformat()
            for t in await tenant.deliveries.find(
                    {"kind": TRIP_KIND, "driver_user_id": user["id"], "created_at": {"$gte": since}},
                    {"_id": 0, "stops.project_id": 1}).to_list(None):
                ids += [s["project_id"] for s in t.get("stops") or [] if s.get("project_id") not in ids]
        flt["id"] = {"$in": ids}
    return await tenant.projects.find(
        flt, {"_id": 0, "id": 1, "name": 1, "code": 1, "address_text": 1}).sort("name", 1).to_list(None)


def _clean(user: Dict[str, Any], project_id: Any, text: Any, file_ids: Any) -> Dict[str, Any]:
    if user.get("role") not in REPORTERS:
        raise refuse(403, "PROBLEM_FORBIDDEN", "Нямаш право да съобщаваш проблем.")
    if not isinstance(project_id, str) or not project_id:
        raise refuse(422, "PROBLEM_SITE_REQUIRED", "Избери обект.")
    text = text.strip() if isinstance(text, str) else ""
    if len(text) < 3:
        raise refuse(422, "PROBLEM_TEXT_REQUIRED", "Напиши какъв е проблемът.")
    if len(text) > MAX_TEXT:
        raise refuse(422, "PROBLEM_TEXT_TOO_LONG", "Текстът е твърде дълъг (до %d знака)." % MAX_TEXT)
    files = list(dict.fromkeys(f for f in file_ids or [] if isinstance(f, str) and f))
    if len(files) > MAX_FILES:
        raise refuse(422, "PROBLEM_TOO_MANY_FILES", "До %d снимки наведнъж." % MAX_FILES)
    return {"project_id": project_id, "text": text, "file_ids": files}


async def report(user: Dict[str, Any], key: str, *, project_id: Any, text: Any, file_ids: Any = None,
                 offline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One problem = one alarm. The same ``key`` again gives the same answer, nothing twice."""
    from app.services import project_lifecycle
    from app.services.labor_report_service import actor_name
    from app.services.media import registry
    body = _clean(user, project_id, text, file_ids)
    tenant = TenantData.for_user(db, user)
    site = next((p for p in await my_sites(tenant, user) if p["id"] == project_id), None)
    if not site:                           # the same answer for a foreign, a closed and an unknown one
        raise refuse(404, "PROBLEM_SITE_NOT_FOUND", "Обектът не е сред твоите обекти.")
    rows = await tenant.media_files.get_many(body["file_ids"], {"_id": 0})
    for fid in body["file_ids"]:
        row = rows.get(fid)
        if not row or user["id"] not in registry.uploaders(row) or registry.is_archived(row):
            raise refuse(404, "PROBLEM_FILE_NOT_FOUND", "Снимката не е намерена. Снимай пак.")

    async def work(session):
        rule = await ar.rule_of_type(tenant, user["org_id"], ar.FIELD_PROBLEM)
        now, who, name = datetime.now(timezone.utc).isoformat(), actor_name(user), site.get("name") or site["id"]
        short = body["text"] if len(body["text"]) <= 160 else body["text"][:157].rstrip() + "…"
        ev = alarm_engine.new_event(
            user["org_id"], rule, "%s: %s" % (name, short), now=now, entity_id=project_id,
            entity_type="project", metric_value=None, site_id=project_id, site_name=name,
            reported_by=user["id"], reported_by_name=who, reported_by_role=user.get("role"),
            note=body["text"], file_ids=body["file_ids"], **({"offline": offline} if offline else {}))
        ev["context"]["threshold"] = None
        ev["link"] = "/alarms?alarm=%s" % ev["id"]
        for fid in body["file_ids"]:
            # the right to the object was checked above; the managers see the file through it
            await registry.link_file(user, fid, "project", project_id, session=session, check_access=False)
        saved = await alarm_engine.open_alarm(tenant, rule, ev, session=session)
        await project_lifecycle.audit(
            session, user, action="alarm.field_problem_reported", entity_type="alarm_event",
            entity_id=saved["id"], reason=None, key=key, source_flow="FLOW-026",
            diff={"project_id": project_id, "severity": saved["severity"], "files": len(body["file_ids"])})
        return alarm_access.Scope(user, [project_id]).view(saved)

    return await project_lifecycle.keyed_transaction(user, key, "alarm.field_problem", body, work)


# ─────────────────────────────────────────────────────── offline queue (PWA-02)
async def _from_queue(user, env, ctx) -> Dict[str, Any]:
    """The text-only problem from the phone's queue — the same path as the online one. A photo
    does not wait in the queue: there it would never become final."""
    p = env["payload"]
    saved = await report(user, env["idempotency_key"], project_id=env.get("project_id") or p.get("project_id"),
                         text=p.get("text"),
                         offline={"captured_at": env["captured_at"], "local_id": env["local_id"]})
    return {"entity_type": "alarm_event", "entity_id": saved["id"], "record_id": saved["id"]}


def register_offline() -> None:
    from app.services import offline_sync
    offline_sync.register(OP_TYPE, _from_queue, confirm=_from_queue)


register_offline()
