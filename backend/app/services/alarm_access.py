"""
RC90 WP-16 — who sees which alarm and who may act on it (FLOW-026, FLOW-002, Р182).

* Owner, Admin, Accountant — the whole company (the SEC-02 money filters stay on top);
* SiteManager, Technician, Warehousekeeper, Viewer — the objects they are on, and what is
  addressed to them;
* „каса на минус“ (Р206) — only the three roles that read the cash itself;
* Worker, Driver and any other role — only what they reported or what is addressed to them.

„Видяна“ and „решена“: the answerable person, the SiteManager on his own object, Owner, Admin.
„Игнорирана“ and „отвори отново“: Owner, Admin and the SiteManager on his own object, with a
reason; a blocking alarm cannot be ignored. Another answerable person: Owner and Admin. The
Accountant sees everything and acts on what is assigned to him. Seen is not solved. Nothing is deleted; every step goes to the audit log.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.services import alarm_owner as owner
from app.services import alarm_rules as ar

SITE_ROLES = ("SiteManager", "Technician", "Warehousekeeper", "Viewer")
MIN_REASON = 3
#: an amount in a free text; a percent („50% влага“) is not money
CURRENCY = re.compile(r"\d\s*(eur\b|евро|€|лв|bgn\b|usd\b|\$)|(€|\$)\s*\d", re.I)
#: internal to the engine, never in an answer
_PRIVATE = ("direct", "holder_ids", "open_key", "overdue_told_at", "assigned_by")
CHIEFS = ("Owner", "Admin")


def _refuse(status: int, code: str, message: str):
    from app.services.project_lifecycle import refuse
    return refuse(status, code, message)


async def own_sites(tenant, user: Dict[str, Any]) -> List[str]:
    """The objects the person is on TODAY (the membership dates count)."""
    from app.tenancy import project_team
    ids = await project_team.assigned_project_ids(tenant, user["id"])
    return [i for i in ids if await project_team.is_member(tenant, user["id"], i)]


class Scope:
    """What one person may see: a Mongo filter part and the view of one alarm."""

    def __init__(self, user: Dict[str, Any], sites: Optional[List[str]]):
        self.user, self.sites = user, sites          # sites None = the whole company
        self.whole = sites is None

    @property
    def filter(self) -> Dict[str, Any]:
        if self.whole:
            return {}
        uid, either = self.user["id"], []
        if self.user.get("role") in SITE_ROLES and self.sites:
            either = [{"site_id": {"$in": self.sites}}, {"site_ids": {"$in": self.sites}}]
        return {"$or": either + [{"recipient_ids": uid}, {"reported_by": uid}, {"assignee_id": uid}],
                "$and": [{"type": {"$ne": ar.CASH}}]}     # also for somebody who had the right before

    def on_site(self, ev: Dict[str, Any]) -> bool:
        return self.whole or bool(set(self.sites) & {ev.get("site_id"), *(ev.get("site_ids") or [])})

    def may_ignore(self, ev: Dict[str, Any]) -> bool:
        role = self.user.get("role")
        return role in CHIEFS or (role == "SiteManager" and self.on_site(ev))

    def may_act(self, ev: Dict[str, Any]) -> bool:
        return self.may_ignore(ev) or ev.get("assignee_id") == self.user["id"]

    def view(self, ev: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in ev.items() if k not in _PRIVATE and k != "_id"}
        out["severity"] = ar.level(out.get("severity"))
        out["can_act"], out["can_reopen"] = self.may_act(ev), self.may_ignore(ev)
        out["can_ignore"] = self.may_ignore(ev) and out["severity"] != "blocking"
        out["can_assign"] = self.user.get("role") in CHIEFS
        out["overdue"] = owner.is_overdue(ev)
        mine = ev.get("reported_by") == self.user["id"]
        answers = ev.get("assignee_id") == self.user["id"]
        if not self.whole:
            out.pop("recipient_ids", None)
            if not mine:                              # no names of other people's objects
                out["site_ids"] = [s for s in out.get("site_ids") or [] if s in self.sites]
                if out.get("site_id") and out["site_id"] not in self.sites and not answers:
                    out["site_id"] = out["site_name"] = None
            for key in ("note", "resolve_notes", "ignore_reason"):
                if self.user.get("role") not in ar.FINANCE_ROLES and not (mine and key == "note") \
                        and isinstance(out.get(key), str) and CURRENCY.search(out[key]):
                    out[key] = "Текстът съдържа сума — подробности при офиса."
        return out


async def scope_of(tenant, user: Dict[str, Any]) -> Scope:
    if user.get("role") in ar.COMPANY_ROLES:
        return Scope(user, None)
    return Scope(user, await own_sites(tenant, user))


# ═══════════════════════════════════════════════════════ the steps of a person
STEPS = {
    # step: (allowed from, new status, audit action)
    "acknowledge": ((ar.ACTIVE,), ar.ACKNOWLEDGED, "alarm.acknowledged"),
    "resolve": (ar.OPEN_STATUSES, ar.RESOLVED, "alarm.resolved"),
    "ignore": (ar.OPEN_STATUSES, ar.IGNORED, "alarm.ignored"),
    "reopen": ((ar.RESOLVED, ar.IGNORED), ar.ACTIVE, "alarm.reopened"),
}


def clean_reason(value: Optional[str], what: str) -> str:
    reason = (value or "").strip()
    if len(reason) < MIN_REASON:
        raise _refuse(422, "ALARM_REASON_REQUIRED", "Напиши причина, за да %s алармата." % what)
    return reason[:1000]


async def take_step(tenant, scope: Scope, event_id: str, step: str, reason: Optional[str],
                    band: Dict[str, Any]) -> Dict[str, Any]:
    """One step of a person, with its AuditEvent in the same transaction. The same step twice is
    not an error and writes nothing."""
    from pymongo.errors import DuplicateKeyError
    from app.db import db
    from app.services import auth_tx, project_lifecycle
    from app.services.alarm_engine import open_key
    user, (before, after, action) = scope.user, STEPS[step]
    ev = await tenant.alarm_events.find_one({"id": event_id, **band, **scope.filter}, {"_id": 0})
    if not ev:
        raise _refuse(404, "ALARM_NOT_FOUND", "Няма такава аларма.")
    chiefs_only = step in ("ignore", "reopen")
    if not (scope.may_ignore(ev) if chiefs_only else scope.may_act(ev)):
        raise _refuse(403, "ALARM_ACTION_FORBIDDEN",
                      "Само ръководителят на обекта, Админ или Собственик може това." if chiefs_only else
                      "Само отговорникът, ръководителят на обекта, Админ или Собственик приключва аларма.")
    if step == "ignore" and ar.level(ev.get("severity")) == "blocking":
        raise _refuse(409, "ALARM_BLOCKING",
                      "Блокираща аларма не се игнорира. Затваря се, когато причината изчезне.")
    if step == "ignore":
        reason = clean_reason(reason, "игнорираш")
    elif step == "reopen":
        reason = clean_reason(reason, "отвориш отново")
    else:
        reason = (reason or "").strip()[:1000] or None
    if ev["status"] == after:
        return ev
    if ev["status"] not in before:
        raise _refuse(409, "ALARM_ALREADY_CLOSED" if step != "reopen" else "ALARM_OPEN",
                      "Алармата вече е приключена." if step != "reopen" else "Алармата е отворена.")
    now = datetime.now(timezone.utc).isoformat()
    upd: Dict[str, Any] = {"status": after}
    unset: Dict[str, Any] = {}
    if step == "acknowledge":
        upd.update(acknowledged_by=user["id"], acknowledged_at=now)
    elif step == "resolve":
        upd.update(resolved_by=user["id"], resolved_at=now, resolve_notes=reason)
        unset = {"open_key": ""}
    elif step == "ignore":
        # the key stays: while the cause is there the alarm is not made again
        upd.update(ignored_by=user["id"], ignored_at=now, ignore_reason=reason)
    else:
        upd.update(reopened_by=user["id"], reopened_at=now, reopen_reason=reason, resolved_by=None,
                   resolved_at=None, acknowledged_by=None, acknowledged_at=None, overdue_told_at=None)
        rule = await owner.rule_for(tenant, ev)
        upd["due_at"] = owner.due_from(rule, ev.get("severity"), datetime.fromisoformat(now))
        if not await owner.person(tenant, ev.get("assignee_id")):
            upd.update({**await owner.pick(tenant, rule, ev), "assigned_at": now})
        if ev.get("type") != ar.FIELD_PROBLEM:
            upd["open_key"] = open_key(ev["rule_id"], (ev.get("context") or {}).get("entity_id"))

    async def work(session):
        kw = {"session": session} if session is not None else {}
        res = await tenant.alarm_events.update_one(
            {"id": event_id, "status": ev["status"], "severity": ev.get("severity")},
            {"$set": upd, **({"$unset": unset} if unset else {})}, **kw)
        if not res.matched_count:
            raise _refuse(409, "ALARM_CHANGED", "Алармата беше променена от друг. Обнови екрана.")
        await project_lifecycle.audit(
            session, user, action=action, entity_type="alarm_event", entity_id=event_id, reason=reason,
            diff={"before": {"status": ev["status"]}, "after": {"status": after},
                  "type": ev.get("type"), "severity": ev.get("severity"), "site_id": ev.get("site_id")},
            key=None, source_flow="FLOW-026")
        return await tenant.alarm_events.find_one({"id": event_id}, {"_id": 0}, **kw)

    try:
        done = await auth_tx.run_in_transaction(db, work)
    except DuplicateKeyError:
        raise _refuse(409, "ALARM_OPEN", "За същата причина вече има отворена аларма.") from None
    if ev.get("reported_by") and ev["reported_by"] != user["id"] and step in ("resolve", "ignore"):
        await _tell_reporter(tenant, done, step, now)
    return done


async def assign(tenant, scope: Scope, event_id: str, user_id: Any, band: Dict[str, Any]) -> Dict[str, Any]:
    """Another answerable person (Owner, Admin), with its AuditEvent. A term that is already set stays."""
    from app.db import db
    from app.services import auth_tx, project_lifecycle
    from app.services.alarm_engine import recipients
    user = scope.user
    if user.get("role") not in CHIEFS:
        raise _refuse(403, "ALARM_ASSIGN_FORBIDDEN", "Само Собственик и Админ сменят отговорника.")
    ev = await tenant.alarm_events.find_one({"id": event_id, **band, **scope.filter}, {"_id": 0})
    if not ev:
        raise _refuse(404, "ALARM_NOT_FOUND", "Няма такава аларма.")
    if ev["status"] not in ar.OPEN_STATUSES:
        raise _refuse(409, "ALARM_ALREADY_CLOSED", "Алармата вече е приключена.")
    who = await owner.person(tenant, user_id)
    if not who:
        raise _refuse(422, "ALARM_ASSIGNEE_UNKNOWN", "Избери активен човек от фирмата.")
    if owner.is_money(ev.get("type")) and who.get("role") not in ar.FINANCE_ROLES:
        raise _refuse(422, "ALARM_ASSIGNEE_MONEY", "Аларма със суми се възлага само на офиса.")
    if ev.get("assignee_id") == who["id"]:
        return ev
    from app.services.labor_report_service import actor_name
    now = datetime.now(timezone.utc).isoformat()
    upd = {"assignee_id": who["id"], "assignee_name": actor_name(who), "assigned_by": user["id"],
           "assigned_at": now}
    rule = await owner.rule_for(tenant, ev)
    if not ev.get("due_at"):               # an alarm from before fix-16: the term starts now
        upd.update({"due_at": owner.due_from(rule, ev.get("severity"), datetime.fromisoformat(now)),
                    "overdue_told_at": None})
    upd["recipient_ids"] = await recipients(tenant, rule, {**ev, **upd})

    async def work(session):
        kw = {"session": session} if session is not None else {}
        res = await tenant.alarm_events.update_one(
            {"id": event_id, "status": ev["status"], "assignee_id": ev.get("assignee_id")}, {"$set": upd}, **kw)
        if not res.matched_count:
            raise _refuse(409, "ALARM_CHANGED", "Алармата беше променена от друг. Обнови екрана.")
        await project_lifecycle.audit(
            session, user, action="alarm.assigned", entity_type="alarm_event", entity_id=event_id, reason=None,
            diff={"before": {"assignee_id": ev.get("assignee_id")}, "after": {"assignee_id": who["id"]},
                  "type": ev.get("type"), "site_id": ev.get("site_id")}, key=None, source_flow="FLOW-026")
        return await tenant.alarm_events.find_one({"id": event_id}, {"_id": 0}, **kw)

    done = await auth_tx.run_in_transaction(db, work)
    if who["id"] != user["id"]:
        await owner.tell_assigned(tenant, done)
    return done


async def _tell_reporter(tenant, ev: Dict[str, Any], step: str, stamp: str) -> None:
    from app.services import notify
    said = ev.get("resolve_notes") if step == "resolve" else ev.get("ignore_reason")
    await notify.send(
        tenant, [ev["reported_by"]], ntype="alarm_answer", subject="%s:%s:%s" % (ev["id"], step, stamp),
        title="Проблемът е решен" if step == "resolve" else "Проблемът е затворен без действие",
        message=" — ".join(x for x in (ev.get("site_name"), said) if x) or "Виж сигнала.",
        link="/portal/problem?alarm=%s" % ev["id"], data={"alarm_id": ev["id"], "project_id": ev.get("site_id")})
