"""
RC90 fix-16 — who answers for an alarm and until when (FLOW-026 „отговорник, срок“, FLOW-015).

* the answerable person comes from the rule (``assign_to``) and the object: the technical manager
  (SiteManager) of the object, else the Owner, else the Admin. A money alarm is answered only by a
  finance role (Р20, Р182);
* the term is the rule's ``due_hours``, else the one of the level (``alarm_rules.DUE_HOURS``);
* past its term and still open = overdue; the Owner is told once per term.

An old alarm without the two fields is read as it is. A living one gets them the next time its
cause is seen, with a term from that moment — not from its old date.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.services import alarm_rules as ar
from app.services import notify as notices

_PERSON = {"_id": 0, "id": 1, "role": 1, "is_active": 1, "first_name": 1, "last_name": 1}


def is_money(ev_type: Any) -> bool:
    from app.permissions.finance_read import MONEY_ALARM_TYPES
    return ev_type in MONEY_ALARM_TYPES


def due_from(rule: Optional[Dict[str, Any]], severity: Any, now: datetime) -> str:
    return (now + timedelta(hours=ar.due_hours(rule or {}, severity))).isoformat()


def is_overdue(ev: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    due = ev.get("due_at")
    return bool(isinstance(due, str) and ev.get("status") in ar.OPEN_STATUSES
                and due < (now or datetime.now(timezone.utc)).isoformat())


def _who(u: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from app.services.labor_report_service import actor_name
    return {"assignee_id": u["id"] if u else None, "assignee_name": actor_name(u) if u else None,
            "assigned_by": None}


async def person(tenant, user_id: Any) -> Optional[Dict[str, Any]]:
    """An active person of this company, or None."""
    if not user_id:
        return None
    return await tenant.users.find_one({"id": user_id, "is_active": {"$ne": False}}, _PERSON) or None


async def _manager_of(tenant, site: str) -> Optional[Dict[str, Any]]:
    """The technical manager of one object: the one named in the object first, then the first
    SiteManager on its team today."""
    from app.tenancy import project_team
    project = await tenant.projects.find_one({"id": site}, {"_id": 0, "default_site_manager_id": 1}) or {}
    named = project.get("default_site_manager_id")
    for uid in dict.fromkeys([named, *await project_team.project_member_ids(tenant, site)]):
        u = await person(tenant, uid)
        if not u:
            continue
        if uid == named and u.get("role") in ("Owner", "Admin"):
            return u
        if u.get("role") == "SiteManager" and await project_team.is_member(tenant, uid, site):
            return u
    return None


async def pick(tenant, rule: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    """The fields of the answerable person for a new alarm."""
    wanted = ar.assign_to(rule)
    if wanted == "SiteManager" and not is_money(ev.get("type")):
        for site in ev.get("site_ids") or [ev.get("site_id")]:
            u = await _manager_of(tenant, site) if site else None
            if u:
                return _who(u)
    for role in dict.fromkeys([wanted, "Owner", "Admin"]):
        if role not in ("Owner", "Admin"):
            continue
        rows = await tenant.users.find({"role": role, "is_active": {"$ne": False}},
                                       {**_PERSON, "created_at": 1}).to_list(None)
        if rows:
            return _who(min(rows, key=lambda u: (str(u.get("created_at") or ""), u["id"])))
    return _who(None)


async def still_answers(tenant, old: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    """A person who left the company, or the object he managed, answers no more. Somebody chosen by
    hand stays while he is active."""
    from app.tenancy import project_team
    u = await person(tenant, old.get("assignee_id"))
    if not u:
        return False
    if old.get("assigned_by") or u.get("role") in ("Owner", "Admin"):
        return True
    if u.get("role") != "SiteManager":
        return False
    for site in ev.get("site_ids") or []:
        if await project_team.is_member(tenant, u["id"], site):
            return True
    return False


async def rule_for(tenant, ev: Dict[str, Any]) -> Dict[str, Any]:
    """The rule of an alarm as it is now; of a deleted one — what the alarm itself remembers."""
    rid = ev.get("rule_id")
    return await tenant.alarm_rules.find_one({"id": rid}, {"_id": 0}) \
        or ar.default_by_id(tenant.org_id, rid) or {"id": rid, "type": ev.get("type")}


async def tell_assigned(tenant, ev: Dict[str, Any], *, session=None) -> int:
    """To the answerable person: the address is the alarm itself, where he can close it."""
    u = await person(tenant, ev.get("assignee_id"))
    if not u:
        return 0
    office = u.get("role") in ar.OFFICE_SCREEN_ROLES
    return await notices.send(
        tenant, [u["id"]], ntype="alarm", subject="%s:assigned:%s" % (ev["id"], ev.get("assigned_at")),
        title="Възложена ти е аларма: %s" % ev.get("rule_name", ""), message=ev.get("message") or "",
        link=("/alarms?alarm=%s" if office else "/portal/problem?alarm=%s") % ev["id"],
        data={"alarm_id": ev["id"], "severity": ar.level(ev.get("severity")), "alarm_type": ev.get("type"),
              "project_id": ev.get("site_id")}, session=session)


async def tell_overdue(tenant, now: datetime) -> int:
    """Every open alarm past its term → the Owner, once per term. The notification has a fixed id,
    so two checks at the same moment tell it once; a check that stopped half-way tells it again."""
    rows: List[Dict[str, Any]] = await tenant.alarm_events.find(
        {"status": {"$in": list(ar.OPEN_STATUSES)}, "due_at": {"$type": "string", "$lt": now.isoformat()},
         "overdue_told_at": None}, {"_id": 0}).to_list(None)
    if not rows:
        return 0
    chiefs = await tenant.users.find({"role": {"$in": ["Owner", "Admin"]}, "is_active": {"$ne": False}},
                                     {"_id": 0, "id": 1, "role": 1}).to_list(None)
    people = [u["id"] for u in chiefs if u["role"] == "Owner"] or [u["id"] for u in chiefs]
    for ev in rows:
        who = ev.get("assignee_name")
        await notices.send(
            tenant, people, ntype="alarm", subject="%s:overdue:%s" % (ev["id"], ev["due_at"]),
            title="Просрочена аларма: %s" % ev.get("rule_name", ""),
            message="%s — %s" % (ev.get("message") or "", "отговаря %s" % who if who else "няма отговорник"),
            link="/alarms?alarm=%s" % ev["id"],
            data={"alarm_id": ev["id"], "severity": ar.level(ev.get("severity")), "alarm_type": ev.get("type"),
                  "project_id": ev.get("site_id"), "overdue": True})
        await tenant.alarm_events.update_one({"id": ev["id"], "due_at": ev["due_at"]},
                                             {"$set": {"overdue_told_at": now.isoformat()}})
    return len(rows)
