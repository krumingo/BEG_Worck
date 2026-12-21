"""
Service - Alarm Engine. Evaluates rules against live data (FLOW-026).

RC90 WP-16: one source event = ONE open alarm. :func:`evaluate_rule` only looks (it writes
nothing) and :func:`evaluate_all_rules` compares what it found with the open alarms:

* new cause            → one alarm (``open_key`` = rule + source, unique while it lives) and a
                         notification to the people of the rule;
* the cause is there   → the same alarm, refreshed; a higher level tells people again;
* the cause is gone    → closed („auto“), or kept when an old rule has no ``auto_resolve``;
* ignored              → stays quiet until the cause is gone, then the next one is new;
* closed by a person while the cause is there → comes back after ``cooldown_hours``;
* blocking             → no pause and no ignoring: it goes away only with its cause;
* every alarm has an answerable person and a term (services/alarm_owner.py); past the term the
  Owner is told once.

An event is never deleted. The old three levels are read as they are.
"""
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional
import logging
import uuid

from pymongo.errors import DuplicateKeyError

from app.db import db
from app.services import alarm_owner as owner
from app.services import alarm_rules as ar
from app.services import notify as notices
from app.tenancy.data_access import TenantData

logger = logging.getLogger(__name__)

NTYPE = "alarm"


def open_key(rule_id: str, entity_id: Any) -> str:
    return "%s:%s" % (rule_id, entity_id or "-")


def new_event(org_id: str, rule: Dict[str, Any], message: str, *, now: str, entity_id=None,
              entity_type=None, metric_value: Any = 0, site_id=None, site_name=None, site_ids=None,
              severity: Optional[str] = None, link: Optional[str] = None, details=None,
              **extra) -> Dict[str, Any]:
    """The stored shape of an alarm (the old fields first, the WP-16 ones after them)."""
    return {
        "id": str(uuid.uuid4()), "org_id": org_id, "rule_id": rule["id"],
        "rule_name": rule.get("name", ""), "severity": severity or rule.get("severity", "warning"),
        "type": rule.get("type", "custom"),
        "site_id": site_id, "site_name": site_name,
        "triggered_at": now,
        "message": message,
        "context": {"metric_value": metric_value,
                    "threshold": (rule.get("condition") or {}).get("threshold", 0),
                    "entity_id": entity_id, "entity_type": entity_type, "details": details or {}},
        "status": ar.ACTIVE,
        "acknowledged_by": None, "acknowledged_at": None,
        "resolved_by": None, "resolved_at": None, "resolve_notes": None,
        "site_ids": list(dict.fromkeys(x for x in [site_id, *(site_ids or [])] if x)),
        "link": link, "last_seen_at": now, "recipient_ids": [], **extra}


async def evaluate_rule(rule: dict, org_id: str, now: Optional[datetime] = None) -> list:
    """What the rule finds NOW, as unsaved AlarmEvents. Writes nothing."""
    tenant = TenantData.for_resolved_org(db, org_id)
    events = []
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    cond = rule.get("condition") or {}
    op = cond.get("operator", ">")
    threshold = cond.get("threshold", 0)

    def _compare(value, op, thresh):
        if op == ">": return value > thresh
        if op == "<": return value < thresh
        if op == ">=": return value >= thresh
        if op == "<=": return value <= thresh
        if op == "==": return value == thresh
        if op == "!=": return value != thresh
        return False

    def _make_event(message, **kw):
        return new_event(org_id, rule, message, now=now_iso, **kw)

    rtype = rule.get("type", "custom")

    from app.services.alarm_sources import SOURCES
    if rtype in SOURCES:
        return [_make_event(f.pop("message"), **f) for f in await SOURCES[rtype](tenant, org_id, rule, now)]

    if rtype == "budget":
        projects = await tenant.projects.find(
            {"org_id": org_id, "status": {"$in": ["Active", "Draft"]}},
            {"_id": 0, "id": 1, "name": 1},
        ).to_list(None)
        for p in projects:
            pid = p["id"]
            budgets = await tenant.activity_budgets.find({"org_id": org_id, "project_id": pid}, {"_id": 0, "labor_budget": 1}).to_list(None)
            total_budget = sum(b.get("labor_budget", 0) for b in budgets)
            if total_budget <= 0:
                continue
            # LAB-R96 step 3b: spent = the approved labor lines + the old clock sessions
            # (Р101) — the burn figure; approval work_sessions are not added on top
            from app.services.labor_cost_reader import counted, project_labor
            spent = counted((await project_labor(org_id, pid))["totals"])["cost"]
            burn_pct = round(spent / total_budget * 100, 1)

            if not _compare(burn_pct, op, threshold):
                continue

            # Check secondary condition
            sec_metric = cond.get("secondary_metric")
            if sec_metric == "progress_pct":
                pkgs = await tenant.execution_packages.find(
                    {"org_id": org_id, "project_id": pid}, {"_id": 0, "progress_percent": 1}
                ).to_list(None)
                progress = sum(pk.get("progress_percent", 0) for pk in pkgs) / max(len(pkgs), 1) if pkgs else 0
                sec_op = cond.get("secondary_operator", "<")
                sec_thresh = cond.get("secondary_threshold", 50)
                if not _compare(progress, sec_op, sec_thresh):
                    continue

            events.append(_make_event(
                f"{p['name']}: бюджет {burn_pct}% изхарчен",
                entity_id=pid, entity_type="project", metric_value=burn_pct,
                site_id=pid, site_name=p["name"],
            ))

    elif rtype == "overtime":
        week_ago = (now - timedelta(days=7)).isoformat()
        # LAB-R96 step 3b (Р100 one normal/overtime split): the overtime hours of the APPROVED
        # labor lines of the last 7 days (over the worker's whole day) + the overtime old
        # clock sessions (Р101); approval work_sessions are not added on top.
        from app.services.labor_cost_reader import clock_sessions, labor_lines
        ot = {}
        for ln in await labor_lines(org_id, date_from=week_ago[:10], include_reported=False):
            if ln["overtime_hours"] > 0 and ln["worker_id"]:
                r = ot.setdefault(ln["worker_id"], {"_id": ln["worker_id"], "total_ot": 0,
                                                    "name": ln["worker_name"]})
                r["total_ot"] += ln["overtime_hours"]
                r["name"] = r["name"] or ln["worker_name"]
        for cs in await clock_sessions(org_id, started_from=week_ago):
            if cs["is_overtime"] and cs["worker_id"]:
                r = ot.setdefault(cs["worker_id"], {"_id": cs["worker_id"], "total_ot": 0,
                                                    "name": cs["worker_name"]})
                r["total_ot"] += cs["hours"]
        results = list(ot.values())
        for r in results:
            if _compare(r["total_ot"], op, threshold):
                wid = r["_id"]
                events.append(_make_event(
                    f"{r.get('name', wid[:8])}: {round(r['total_ot'], 1)}ч извънреден труд/седмица",
                    entity_id=wid, entity_type="worker", metric_value=round(r["total_ot"], 1),
                ))

    elif rtype == "attendance":
        projects = await tenant.projects.find(
            {"org_id": org_id, "status": "Active"}, {"_id": 0, "id": 1, "name": 1}
        ).to_list(None)
        for p in projects:
            days_back = int(threshold) + 1
            found_workers = False
            for d in range(1, days_back + 1):
                check_date = (now - timedelta(days=d)).strftime("%Y-%m-%d")
                # LAB-R96 step 3b: people on the site that day = its labor lines (reported or
                # approved, both formats) + the old clock sessions (Р101)
                from app.services.labor_cost_reader import clock_sessions, labor_lines
                count = len(await labor_lines(org_id, project_id=p["id"], date_from=check_date,
                                              date_to=check_date))
                if not count:
                    count = len(await clock_sessions(
                        org_id, project_id=p["id"], started_from=f"{check_date}T00:00:00",
                        started_before=f"{check_date}T23:59:59.999"))
                if count > 0:
                    found_workers = True
                    break
            if not found_workers:
                events.append(_make_event(
                    f"{p['name']}: без работници > {int(threshold)} дни",
                    entity_id=p["id"], entity_type="project", metric_value=int(threshold),
                    site_id=p["id"], site_name=p["name"],
                ))

    elif rtype == "overhead":
        from app.services.overhead_realtime import compute_realtime_overhead
        current_month = now.strftime("%Y-%m")
        prev_dt = now.replace(day=1) - timedelta(days=1)
        prev_month = prev_dt.strftime("%Y-%m")
        cur = await compute_realtime_overhead(org_id, current_month)
        prev = await compute_realtime_overhead(org_id, prev_month)
        if prev["overhead_per_person_day"] > 0:
            change = round((cur["overhead_per_person_day"] - prev["overhead_per_person_day"]) / prev["overhead_per_person_day"] * 100, 1)
            if _compare(change, op, threshold):
                events.append(_make_event(
                    f"Режийни +{change}% спрямо миналия месец",
                    entity_id="overhead", entity_type="org", metric_value=change,
                ))

    elif rtype == "deadline":
        projects = await tenant.projects.find(
            {"org_id": org_id, "status": "Active", "end_date": {"$ne": None}},
            {"_id": 0, "id": 1, "name": 1, "end_date": 1},
        ).to_list(None)
        for p in projects:
            try:
                ed = datetime.fromisoformat(str(p["end_date"]).replace("Z", "+00:00"))
                days_left = (ed - now).days
                if _compare(days_left, op, threshold):
                    events.append(_make_event(
                        f"{p['name']}: {days_left} дни до крайния срок",
                        entity_id=p["id"], entity_type="project", metric_value=days_left,
                        site_id=p["id"], site_name=p["name"],
                    ))
            except (ValueError, TypeError):
                pass

    return events


# ═══════════════════════════════════════════════════════ one alarm per source event
def is_builtin(rule: Dict[str, Any]) -> bool:
    return rule.get("type") in ar.BUILTIN_TYPES


async def recipients(tenant, rule: Dict[str, Any], ev: Dict[str, Any]) -> List[str]:
    """The people of the rule (FLOW-026: „към точния човек“). A money alarm goes to the finance
    roles only; a rule without roles goes to the Owner and the Admin."""
    from app.permissions.finance_read import MONEY_ALARM_TYPES
    roles = [r for r in rule.get("notify_roles") or [] if r in ar.NOTIFY_ROLES] or ["Owner", "Admin"]
    if ev.get("type") in MONEY_ALARM_TYPES:
        roles = [r for r in roles if r in ar.FINANCE_ROLES] or ["Owner", "Admin"]
    out = await notices.people_for(tenant, roles, ev.get("site_ids") or [ev.get("site_id")])
    if ev.get("holder_ids"):
        people = await notices.active_people(tenant, ev["holder_ids"])
        out += [i for i, u in people.items() if u.get("role") in roles and i not in out]
    direct = list((ev.get("direct") or {}).get("user_ids") or [])
    if ev.get("assignee_id"):
        direct.append(ev["assignee_id"])
    if direct:
        out += [i for i in await notices.active_people(tenant, direct) if i not in out]
    return out


async def tell(tenant, ev: Dict[str, Any], user_ids: List[str], *, step: str = "new", session=None) -> int:
    """The notification of an alarm, with an address the person can open: the office screens do
    not open for the field roles."""
    direct, own, groups = ev.get("direct") or {}, "/portal/problem?alarm=%s" % ev["id"], {}
    link = ev.get("link") or "/alarms?alarm=%s" % ev["id"]
    for uid, u in (await notices.active_people(tenant, user_ids)).items():
        if u.get("role") not in ar.OFFICE_SCREEN_ROLES:
            to = direct.get("link") if uid in (direct.get("user_ids") or []) else \
                link if link.startswith("/portal/") and uid != ev.get("assignee_id") else None
            groups.setdefault(to or own, []).append(uid)
        else:
            groups.setdefault(link, []).append(uid)
    data = {"alarm_id": ev["id"], "severity": ev["severity"], "alarm_type": ev["type"],
            "project_id": ev.get("site_id")}
    sent = 0
    for to, ids in groups.items():
        sent += await notices.send(
            tenant, ids, ntype=NTYPE, subject="%s:%s:%s" % (ev["id"], step, ev["severity"]),
            title=ev["rule_name"], message=ev["message"], link=to, data=data, session=session)
    return sent


async def open_alarm(tenant, rule: Dict[str, Any], ev: Dict[str, Any], session=None) -> Optional[Dict[str, Any]]:
    """Store ``ev`` and tell its people; ``None`` when the same source already has an alarm."""
    ev = {**ev, "org_id": tenant.org_id, **await owner.pick(tenant, rule, ev),
          "assigned_at": ev["triggered_at"], "overdue_told_at": None,
          "due_at": owner.due_from(rule, ev["severity"], datetime.fromisoformat(ev["triggered_at"]))}
    ev["recipient_ids"] = await recipients(tenant, rule, ev)
    try:
        await tenant.alarm_events.insert_one(ev, **({"session": session} if session is not None else {}))
    except DuplicateKeyError:
        return None                       # another evaluation opened it a moment ago
    ev.pop("_id", None)
    await tell(tenant, ev, ev["recipient_ids"], session=session)
    return ev


def _legacy_or_key(e: Dict[str, Any]) -> str:
    return e.get("open_key") or open_key(e.get("rule_id"), (e.get("context") or {}).get("entity_id"))


async def _close(tenant, e: Dict[str, Any], now: str, note: str) -> int:
    async def work(session):
        kw = {"session": session} if session is not None else {}
        res = await tenant.alarm_events.update_one(
            {"id": e["id"], "status": {"$in": list(ar.OPEN_STATUSES)}},
            {"$set": {"status": ar.RESOLVED, "resolved_at": now, "resolved_by": "auto", "resolve_notes": note},
             "$unset": {"open_key": ""}}, **kw)
        if res.modified_count and e.get("type") == ar.CASH:
            await _audit_closed(tenant, e, note, session)
        return res.modified_count
    if e.get("type") != ar.CASH:
        return await work(None)
    from app.services import auth_tx
    return await auth_tx.run_in_transaction(db, work)


async def _audit_closed(tenant, e: Dict[str, Any], note: str, session) -> None:
    """Р206: the end of „каса на минус“ stays in the audit log, written by the program itself."""
    from app.audit.envelope import ACTOR_SYSTEM, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=tenant.org_id, actor_type=ACTOR_SYSTEM, actor_id="alarm_engine", action="alarm.auto_resolved",
        source_flow="FLOW-026", retention_class=RETENTION_R1_CRITICAL_BUSINESS, entity_type="alarm_event",
        entity_id=e["id"], reason=note, source_channel="job",
        structured_diff={"before": {"status": e["status"]}, "after": {"status": ar.RESOLVED},
                         "type": e["type"], "account_id": (e.get("context") or {}).get("entity_id")}),
        session=session)


async def _refresh(tenant, rule: Dict[str, Any], old: Dict[str, Any], ev: Dict[str, Any], key: str) -> Optional[Dict[str, Any]]:
    """The cause is still there: the same alarm with today's text."""
    worse = ar.rank(ev["severity"]) > ar.rank(old.get("severity"))
    ignored = old["status"] == ar.IGNORED
    if ignored and not (worse and ar.level(ev["severity"]) == "blocking"):   # a blocking one is never kept quiet
        await tenant.alarm_events.update_one({"id": old["id"], "status": ar.IGNORED},
                                             {"$set": {"last_seen_at": ev["last_seen_at"]}})
        return None
    upd = {k: ev.get(k) for k in ("message", "severity", "rule_name", "site_name", "site_ids", "link",
                                  "context", "last_seen_at", "direct", "holder_ids")}
    upd["open_key"] = key
    handed = not await owner.still_answers(tenant, old, ev)
    if handed:                             # nobody answers yet, or the one who did is gone
        upd.update({**await owner.pick(tenant, rule, ev), "assigned_at": ev["last_seen_at"]})
        handed = bool(upd["assignee_id"]) and (bool(old.get("assignee_id"))
                                               or upd["assignee_id"] not in (old.get("recipient_ids") or []))
    upd["recipient_ids"] = await recipients(
        tenant, rule, {**ev, "assignee_id": upd.get("assignee_id") or old.get("assignee_id")})
    term = owner.due_from(rule, ev["severity"], datetime.fromisoformat(ev["last_seen_at"]))
    if ignored or not old.get("due_at"):
        upd.update({"due_at": term, "overdue_told_at": None})
    elif worse and term < old["due_at"]:
        upd["due_at"] = term               # a higher level shortens the term, never extends it
    if worse:                              # „видяна“ was said about the lower level
        upd.update({"status": ar.ACTIVE, "acknowledged_by": None, "acknowledged_at": None})
    try:
        res = await tenant.alarm_events.update_one(
            {"id": old["id"], "status": ar.IGNORED if ignored else {"$in": list(ar.OPEN_STATUSES)}}, {"$set": upd})
    except DuplicateKeyError:
        return None
    if not res.matched_count:
        return None                        # a person closed it meanwhile
    if worse:
        await tell(tenant, {**old, **upd}, upd["recipient_ids"], step="raised")
    if handed:
        await owner.tell_assigned(tenant, {**old, **upd})
    return {**old, **upd}


async def _reconcile(tenant, rule: Dict[str, Any], found: List[Dict[str, Any]],
                     now: datetime) -> tuple:
    now_iso, rid = now.isoformat(), rule["id"]
    by_key = {open_key(rid, (e["context"] or {}).get("entity_id")): e for e in found}
    tracked = await tenant.alarm_events.find(
        {"rule_id": rid, "$or": [{"status": {"$in": list(ar.OPEN_STATUSES)}},
                                 {"open_key": {"$type": "string"}}]},
        {"_id": 0}).sort("triggered_at", -1).to_list(None)
    known, closed, created, still = {}, 0, [], []
    for e in tracked:
        key = _legacy_or_key(e)
        if key in known:                   # the old cooldown made a second one for the same cause
            closed += await _close(tenant, e, now_iso, "Повторение на същата аларма")
        else:
            known[key] = e
    for key, e in known.items():
        if key in by_key:
            still += [x for x in [await _refresh(tenant, rule, e, by_key[key], key)] if x]
        elif e["status"] == ar.IGNORED:
            await tenant.alarm_events.update_one({"id": e["id"]}, {"$unset": {"open_key": ""}})
        elif is_builtin(rule) or rule.get("auto_resolve"):
            closed += await _close(tenant, e, now_iso, "Касата вече не е на минус"
                                   if e.get("type") == ar.CASH else "Причината изчезна")
    if not rule.get("is_active", True):
        return created, still, closed
    for key, ev in by_key.items():
        if key in known:
            continue
        last = await tenant.alarm_events.find(
            {"rule_id": rid, "context.entity_id": ev["context"]["entity_id"], "status": ar.RESOLVED},
            {"_id": 0, "id": 1, "resolved_by": 1, "resolved_at": 1}).sort("resolved_at", -1).to_list(1)
        if last and last[0].get("resolved_by") not in (None, "auto"):
            quiet = 0 if ar.level(ev["severity"]) == "blocking" else rule.get("cooldown_hours") or 0
            pause = timedelta(hours=quiet)
            if (last[0].get("resolved_at") or "") > (now - pause).isoformat():
                continue                   # a person has just closed it: give him the time
            ev["reopened_from"] = last[0]["id"]
        saved = await open_alarm(tenant, rule, {**ev, "open_key": key})
        if saved:
            created.append(saved)
    return created, still, closed


async def evaluate_all_rules(org_id: str, now: Optional[datetime] = None) -> dict:
    """Evaluate every rule of an org. A switched off rule opens nothing new, but its open alarms
    are still closed when their cause is gone. A rule that fails closes nothing.

    ``new_events`` counts the alarms opened now; ``events`` lists every open alarm whose cause
    is there now — the new ones first, then those that were already open."""
    tenant = TenantData.for_resolved_org(db, org_id)
    now = now or datetime.now(timezone.utc)
    all_new, all_still, resolved, failed = [], [], 0, 0
    for rule in await ar.list_rules(tenant, org_id):
        if rule.get("type") == ar.FIELD_PROBLEM:
            continue                       # written by people, closed by people
        if not rule.get("is_active", True) and not await tenant.alarm_events.count_documents(
                {"rule_id": rule["id"], "status": {"$in": list(ar.OPEN_STATUSES)}}):
            continue
        try:
            found = await evaluate_rule(rule, org_id, now)
            created, still, closed = await _reconcile(tenant, rule, found, now)
        except Exception:                  # noqa: BLE001 — one rule must not stop the others
            logger.exception("ALARM RC90 WP-16: rule %s (%s) failed", rule.get("id"), rule.get("type"))
            failed += 1
            continue
        all_new.extend(created)
        all_still.extend(still)
        resolved += closed
    try:
        overdue = await owner.tell_overdue(tenant, now)
    except Exception:                      # noqa: BLE001 — the next check tells it
        logger.exception("ALARM RC90 fix-16: the overdue notice failed")
        overdue, failed = 0, failed + 1
    return {"new_events": len(all_new), "overdue_told": overdue, "resolved_events": resolved, "failed_rules": failed,
            "events": all_new + all_still}


async def run_alarm_jobs() -> Dict[str, int]:
    """Every tenant in turn (background, server.py)."""
    from app.tenancy.data_access import all_tenant_ids
    out = {"tenants": 0, "new": 0, "closed": 0, "failed": 0}
    for org_id in await all_tenant_ids(db):
        try:
            r = await evaluate_all_rules(org_id)
        except Exception:                  # noqa: BLE001 — one tenant must not stop the others
            logger.exception("ALARM RC90 WP-16: evaluation failed for a tenant")
            out["failed"] += 1
            continue
        out["tenants"] += 1
        out["new"] += r["new_events"]
        out["closed"] += r["resolved_events"]
        out["failed"] += r["failed_rules"]
    return out


#: one open alarm per source event, enforced by the database (only rows with a text key)
OPEN_KEY_INDEX = "wp16_alarm_one_open"


async def ensure_alarm_indexes_for_installation(op_db, system_db) -> List[Dict[str, Any]]:
    from app.services.invoice_number_uniqueness import installation_database_names
    try:
        names = await installation_database_names(op_db, system_db)
    except Exception as exc:               # noqa: BLE001 — never block the start
        logger.error("ALARM RC90 WP-16: tenant registry unreadable: %s", type(exc).__name__)
        names = [op_db.name]
    out = []
    for n in names:
        base = op_db if n == op_db.name else op_db.client[n]
        ok = True
        try:
            await base["alarm_events"].create_index(
                [("org_id", 1), ("open_key", 1)], name=OPEN_KEY_INDEX, unique=True,
                partialFilterExpression={"open_key": {"$type": "string"}})
        except Exception as exc:           # noqa: BLE001
            ok = False
            logger.error("ALARM RC90 WP-16: index %s not created in %s: %s",
                         OPEN_KEY_INDEX, n, type(exc).__name__)
        out.append({"database": n, "ok": ok})
    return out
