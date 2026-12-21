"""
Routes - Centralized Alarm System (FLOW-026).

RC90 WP-16: five levels, one open alarm per source event (services/alarm_engine.py), who sees
and who may act (services/alarm_access.py), built-in rules (services/alarm_rules.py), the
„⚠️ Проблем“ report from the phone (services/field_problem.py). The steps of a person and every
rule change go to the audit log.
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from typing import List, Optional
from datetime import datetime, timezone, timedelta
from pydantic import BaseModel, Field
import uuid

from app.db import db
from app.deps.auth import get_current_user
from app.services import alarm_access, alarm_owner, alarm_rules as ar, field_problem
from app.services.alarm_engine import evaluate_all_rules
from app.permissions.money_write import strip_money_for_non_finance  # SEC-02-G (FG-111)
from app.permissions.money_write import money_values_visible, money_alarm_exclusion, require_finance_read


async def _band_filter(request: Request, user: dict) -> dict:
    """SEC-02-G (audit SEC71-04; R31): for a caller without the finance right, the money
    alarms of a site whose labor cost comes from fewer than 2 paid workers do not exist —
    not in the list, the ?severity= filter, the counts, the dashboard or one event."""
    if await money_values_visible(request, user):
        return {}
    return await money_alarm_exclusion(user)
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Alarms"])

VALID_SEVERITIES = list(ar.LEVELS)
VALID_TYPES = list(ar.VALID_TYPES)


class RuleCreate(BaseModel):
    name: str
    type: str = "custom"
    condition: dict
    severity: str = "warning"
    notify_roles: list = []
    cooldown_hours: int = 24
    auto_resolve: bool = False
    assign_to: Optional[str] = None      # SiteManager (of the object) | Owner | Admin
    due_hours: Optional[int] = None      # 0 or empty = by the level


class RuleUpdate(BaseModel):
    name: Optional[str] = None
    condition: Optional[dict] = None
    severity: Optional[str] = None
    notify_roles: Optional[list] = None
    cooldown_hours: Optional[int] = None
    auto_resolve: Optional[bool] = None
    assign_to: Optional[str] = None
    due_hours: Optional[int] = None      # 0 = by the level


class AcknowledgeRequest(BaseModel):
    notes: Optional[str] = None


class ReasonRequest(BaseModel):
    reason: Optional[str] = None


class AssigneeRequest(BaseModel):
    user_id: str


class ProblemCreate(BaseModel):
    project_id: str
    text: str
    file_ids: List[str] = Field(default_factory=list, max_length=20)


def _by_level(rows) -> dict:
    out = {code: 0 for code in ar.LEVELS}
    for e in rows:
        out[ar.level(e.get("severity"))] += 1
    return out


# ── Alarm Events ───────────────────────────────────────────────────

@router.get("/alarms")
@strip_money_for_non_finance   # SEC-02-G (FG-111; R20-5M): money in alarm text / metric
async def list_alarms(
    request: Request,
    severity: Optional[str] = None,
    type: Optional[str] = None,
    site_id: Optional[str] = None,
    status: str = "active",
    page: int = 1,
    page_size: int = 50,
    mine: bool = False,
    overdue: bool = False,
    assigned: str = "",
    user: dict = Depends(get_current_user),
):
    """``status``: one status, ``open`` (new + seen) or empty for all. ``mine`` = reported by me,
    ``overdue`` = open and past its term, ``assigned`` = ``me`` or ``none`` (nobody answers)."""
    from app.utils.pagination import paginate_query
    tenant = _tenant(user)
    scope = await alarm_access.scope_of(tenant, user)
    query = {"org_id": user["org_id"], **await _band_filter(request, user), **scope.filter}
    if mine:
        query["reported_by"] = user["id"]
    if status == "open":
        query["status"] = {"$in": list(ar.OPEN_STATUSES)}
    elif status:
        query["status"] = status
    if overdue:
        query["due_at"] = {"$type": "string", "$lt": datetime.now(timezone.utc).isoformat()}
        query["status"] = status if status in ar.OPEN_STATUSES else {"$in": list(ar.OPEN_STATUSES)}
    if assigned == "me":
        query["assignee_id"] = user["id"]
    elif assigned == "none":
        query["assignee_id"] = None
    if severity:
        query["severity"] = severity
    if type:
        query["type"] = type
    if site_id:
        query["site_id"] = site_id
    out = await paginate_query(tenant.alarm_events, query, page, page_size, "triggered_at", -1)
    out["items"] = [scope.view(e) for e in out["items"]]
    return out


@router.get("/alarms/count")
async def alarm_count(request: Request, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    band = await _band_filter(request, user)   # SEC-02-G (SEC71-04)
    scope = await alarm_access.scope_of(tenant, user)
    rows = await tenant.alarm_events.find(
        {"org_id": org_id, "status": {"$in": list(ar.OPEN_STATUSES)}, **band, **scope.filter},
        {"_id": 0, "severity": 1, "status": 1, "due_at": 1}).to_list(None)
    new = [e for e in rows if e["status"] == ar.ACTIVE]
    # „видяна“ is not „решена“: a seen alarm can still be overdue
    return {**_by_level(new), "total": len(new), "overdue": sum(1 for e in rows if alarm_owner.is_overdue(e))}


@router.get("/alarms/dashboard")
@strip_money_for_non_finance   # SEC-02-G (FG-111; R20-5M): money in alarm text / metric
async def alarm_dashboard(request: Request, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    band = await _band_filter(request, user)   # SEC-02-G (SEC71-04)
    scope = await alarm_access.scope_of(tenant, user)
    band = {**band, **scope.filter}
    active = await tenant.alarm_events.find({"org_id": org_id, "status": "active", **band}, {"_id": 0}).to_list(None)

    # the old three are always there; the two new levels only when something is on them
    by_severity = {"critical": 0, "warning": 0, "info": 0}
    by_type = {}
    by_site = {}
    for e in active:
        lv = ar.level(e.get("severity"))
        by_severity[lv] = by_severity.get(lv, 0) + 1
        t = e.get("type", "custom")
        by_type[t] = by_type.get(t, 0) + 1
        sid = e.get("site_id")
        if sid and (scope.whole or sid in scope.sites):
            if sid not in by_site:
                by_site[sid] = {"site_id": sid, "name": e.get("site_name", ""), "count": 0}
            by_site[sid]["count"] += 1

    recent = await tenant.alarm_events.find(
        {"org_id": org_id, **band}, {"_id": 0}
    ).sort("triggered_at", -1).limit(10).to_list(10)

    # 7-day trend
    trend = []
    now = datetime.now(timezone.utc)
    for i in range(6, -1, -1):
        d = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        count = await tenant.alarm_events.count_documents(
            {"org_id": org_id, "triggered_at": {"$gte": f"{d}T00:00:00", "$lte": f"{d}T23:59:59"}, **band}
        )
        trend.append({"date": d, "count": count})

    return {
        "by_severity": by_severity,
        "by_type": by_type,
        "by_site": list(by_site.values()),
        "recent": [scope.view(e) for e in recent],
        "trend": trend,
    }


@router.get("/alarms/{event_id}")
@strip_money_for_non_finance   # SEC-02-G (FG-111; R20-5M): money in alarm text / metric
async def get_alarm(event_id: str, request: Request, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    scope = await alarm_access.scope_of(tenant, user)
    ev = await tenant.alarm_events.find_one({"id": event_id, "org_id": user["org_id"],
                                             **await _band_filter(request, user), **scope.filter}, {"_id": 0})
    if not ev:
        raise HTTPException(status_code=404, detail="Alarm not found")
    return scope.view(ev)


async def _step(event_id: str, step: str, reason: Optional[str], request: Request, user: dict) -> dict:
    tenant = _tenant(user)
    scope = await alarm_access.scope_of(tenant, user)
    band = await _band_filter(request, user)  # SEC71-04
    return scope.view(await alarm_access.take_step(tenant, scope, event_id, step, reason, band))


@router.put("/alarms/{event_id}/acknowledge")
@strip_money_for_non_finance   # SEC-02-G (FG-111; R20-5M): money in alarm text / metric
async def acknowledge_alarm(event_id: str, data: AcknowledgeRequest, request: Request,
                    user: dict = Depends(get_current_user)):
    """„Видяна“ — seen, not solved."""
    return await _step(event_id, "acknowledge", data.notes, request, user)


@router.put("/alarms/{event_id}/resolve")
@strip_money_for_non_finance   # SEC-02-G (FG-111; R20-5M): money in alarm text / metric
async def resolve_alarm(event_id: str, data: AcknowledgeRequest, request: Request,
                    user: dict = Depends(get_current_user)):
    return await _step(event_id, "resolve", data.notes, request, user)


@router.put("/alarms/{event_id}/ignore")
@strip_money_for_non_finance
async def ignore_alarm(event_id: str, data: ReasonRequest, request: Request,
                       user: dict = Depends(get_current_user)):
    """FLOW-026: only with a reason (422 without), written to the audit log."""
    return await _step(event_id, "ignore", data.reason, request, user)


@router.put("/alarms/{event_id}/reopen")
@strip_money_for_non_finance
async def reopen_alarm(event_id: str, data: ReasonRequest, request: Request,
                       user: dict = Depends(get_current_user)):
    """The way back from „решена“ / „игнорирана“, with a reason."""
    return await _step(event_id, "reopen", data.reason, request, user)


@router.put("/alarms/{event_id}/assignee")
@strip_money_for_non_finance
async def assign_alarm(event_id: str, data: AssigneeRequest, request: Request,
                       user: dict = Depends(get_current_user)):
    """Another answerable person — Owner and Admin, written to the audit log."""
    tenant = _tenant(user)
    scope = await alarm_access.scope_of(tenant, user)
    return scope.view(await alarm_access.assign(tenant, scope, event_id, data.user_id,
                                                await _band_filter(request, user)))


# ── „⚠️ Проблем“ from the phone ─────────────────────────────────────

@router.get("/field-problems/sites")
async def problem_sites(user: dict = Depends(get_current_user)):
    """The objects the caller may report a problem on (names only)."""
    if user["role"] not in field_problem.REPORTERS:
        return {"items": []}
    return {"items": await field_problem.my_sites(_tenant(user), user)}


@router.post("/field-problems", status_code=201)
async def create_problem(data: ProblemCreate, user: dict = Depends(get_current_user),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    from app.services.project_lifecycle import require_key
    return await field_problem.report(user, require_key(idempotency_key), project_id=data.project_id,
                                      text=data.text, file_ids=data.file_ids)


@router.post("/alarms/evaluate")
async def evaluate_alarms(
    request: Request,
    # SEC-02-G (audit SEC71-05; R20): evaluating every rule (and auto-resolving) answers
    # with counts over EVERY site's money alarms — finance roles only. The only caller is
    # the Alarms page button (no cron). In enforce a denial writes the canonical
    # "permission denied" AuditEvent (who called it).
    _sec02: dict = Depends(require_finance_read(
        "finance.alarm_evaluation.execute", module=None, resource_type="alarm_rules")),
    user: dict = Depends(get_current_user)):
    result = await evaluate_all_rules(user["org_id"])
    if not await money_values_visible(request, user):
        # defence in depth (unreachable for a non-finance role): no counter / list from a
        # money alarm of a single-paid-worker site; resolved_events is not attributable
        from app.permissions.finance_read import MONEY_ALARM_TYPES, strip_money
        from app.permissions.money_write import single_paid_sites
        single = await single_paid_sites(user, [e.get("site_id") for e in result["events"]])
        events = [e for e in result["events"]
                  if not (e.get("type") in MONEY_ALARM_TYPES and e.get("site_id") in single)]
        result = strip_money({"new_events": len(events), "events": events})
    return result


# ── Notifications ──────────────────────────────────────────────────

@router.post("/notifications/{notification_id}/read")
async def read_notification(notification_id: str, user: dict = Depends(get_current_user)):
    """One of the caller's own notifications is read (opened from the bell)."""
    res = await _tenant(user).notifications.update_one(
        {"id": notification_id, "user_id": user["id"]}, {"$set": {"is_read": True}})
    if not res.matched_count:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"ok": True}


# ── Alarm Rules ────────────────────────────────────────────────────

def _rules_admin(user: dict) -> None:
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Admin only")


def _bad(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"error_code": code, "message": message})


def _check_rule(rtype: str, *, name=None, severity=None, notify_roles=None, condition=None,
                cooldown_hours=None, assign_to=None, due_hours=None) -> None:
    if name is not None and not name.strip():
        raise _bad("ALARM_RULE_NAME", "Напиши име на правилото.")
    if severity is not None and severity not in ar.LEVELS:
        raise _bad("ALARM_RULE_LEVEL", "Непознато ниво на алармата.")
    if cooldown_hours is not None and not 0 <= cooldown_hours <= 24 * 90:
        raise _bad("ALARM_RULE_PAUSE", "Паузата е от 0 до 2160 часа.")
    if assign_to is not None and ar.assign_to({"type": rtype, "assign_to": assign_to}) != assign_to:
        raise _bad("ALARM_RULE_ASSIGNEE", "Отговорникът е ръководителят на обекта, Собственик или Админ; "
                                          "за аларма със суми — Собственик или Админ.")
    if due_hours is not None and not 0 <= due_hours <= ar.MAX_DUE_HOURS:
        raise _bad("ALARM_RULE_DUE", "Срокът е до %d часа; 0 значи според нивото." % ar.MAX_DUE_HOURS)
    if notify_roles is not None and [r for r in notify_roles if r not in ar.NOTIFY_ROLES]:
        raise _bad("ALARM_RULE_ROLE", "Непозната роля.")
    if condition is not None and "threshold" in condition:
        value = condition["threshold"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
            raise _bad("ALARM_RULE_THRESHOLD", "Прагът е число.")
        limits = ar.LIMITS.get(rtype)
        if limits and not limits[0] <= value <= limits[1]:
            raise _bad("ALARM_RULE_THRESHOLD", "Прагът е от %d до %d." % limits)


async def _rule_change(user: dict, action: str, rule_id: str, write, *, before=None, after=None) -> None:
    """One rule write and its AuditEvent, together."""
    from app.services import auth_tx, project_lifecycle

    async def work(session):
        await write({"session": session} if session is not None else {})
        await project_lifecycle.audit(
            session, user, action=action, entity_type="alarm_rule", entity_id=rule_id, reason=None,
            diff={"before": before, "after": after}, key=None, source_flow="FLOW-026")
    await auth_tx.run_in_transaction(db, work)


async def _load_rule(tenant, user: dict, rule_id: str) -> dict:
    rule = await tenant.alarm_rules.find_one({"id": rule_id, "org_id": user["org_id"]}, {"_id": 0}) \
        or ar.default_by_id(user["org_id"], rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    return rule


async def _save_rule(tenant, user: dict, action: str, rule: dict, changes: dict) -> dict:
    """Change a rule; a built-in one gets its row now, at its first change."""
    now = datetime.now(timezone.utc).isoformat()
    new = {**rule, **changes, "updated_at": now, "created_at": rule.get("created_at") or now}
    fields = {k: v for k, v in new.items() if k not in ("id", "org_id")}

    async def write(kw):
        await tenant.alarm_rules.update_one(
            {"id": rule["id"]}, {"$set": fields, "$setOnInsert": {"id": rule["id"], "org_id": user["org_id"]}},
            upsert=True, **kw)
    await _rule_change(user, action, rule["id"], write,
                       before={k: rule.get(k) for k in changes}, after=changes)
    return ar.full(await tenant.alarm_rules.find_one({"id": rule["id"]}, {"_id": 0}))


@router.get("/alarm-rules")
async def list_rules(request: Request, user: dict = Depends(get_current_user)):
    """The stored rules and the built-in ones nobody has changed yet (nothing is written)."""
    tenant = _tenant(user)
    items = [ar.full(r) for r in await ar.list_rules(tenant, user["org_id"])]
    if not await money_values_visible(request, user):
        # SEC-02-G (FG-133): only the known non-money keys of a rule's condition
        from app.permissions.finance_read import safe_alarm_rule
        items = [safe_alarm_rule(r) for r in items]
    return {"items": items, "total": len(items), "levels": list(ar.LEVELS),
            "roles": list(ar.NOTIFY_ROLES), "limits": ar.LIMITS,
            "assign_roles": list(ar.ASSIGN_ROLES), "due_by_level": ar.DUE_HOURS}


@router.post("/alarm-rules", status_code=201)
async def create_rule(data: RuleCreate, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    _rules_admin(user)
    if data.type not in ar.OLD_TYPES:
        # the built-in kinds are there already, once per company
        raise _bad("ALARM_RULE_TYPE", "Този вид правило вече го има — промени него.")
    _check_rule(data.type, name=data.name, severity=data.severity, notify_roles=data.notify_roles,
                condition=data.condition, cooldown_hours=data.cooldown_hours, assign_to=data.assign_to,
                due_hours=data.due_hours)
    now = datetime.now(timezone.utc).isoformat()
    rule = {
        "id": str(uuid.uuid4()), "org_id": user["org_id"],
        "name": data.name, "type": data.type,
        "condition": data.condition, "severity": data.severity,
        "is_active": True, "notify_roles": data.notify_roles,
        "cooldown_hours": data.cooldown_hours, "auto_resolve": data.auto_resolve,
        "assign_to": ar.assign_to({"type": data.type, "assign_to": data.assign_to}),
        "due_hours": data.due_hours or None,
        "created_at": now, "updated_at": now,
    }

    async def write(kw):
        await tenant.alarm_rules.insert_one(dict(rule), **kw)
    await _rule_change(user, "alarm_rule.created", rule["id"], write, after=rule)
    return rule


@router.put("/alarm-rules/{rule_id}")
async def update_rule(rule_id: str, data: RuleUpdate, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    _rules_admin(user)
    rule = await _load_rule(tenant, user, rule_id)
    update = {k: v for k, v in data.model_dump().items() if v is not None}
    _check_rule(rule["type"], **{k: v for k, v in update.items() if k != "auto_resolve"})
    if "due_hours" in update:
        update["due_hours"] = update["due_hours"] or None
    if "condition" in update and rule["type"] in ar.BUILTIN_TYPES:
        # only the threshold of a built-in rule is a setting; what it measures is fixed
        cond = dict(ar.DEFAULTS[rule["type"]]["condition"])
        if cond:
            cond["threshold"] = update["condition"].get("threshold", (rule.get("condition") or {}).get("threshold"))
        update["condition"] = cond
        update.pop("auto_resolve", None)
    return await _save_rule(tenant, user, "alarm_rule.updated", rule, update)


@router.put("/alarm-rules/{rule_id}/toggle")
async def toggle_rule(rule_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    _rules_admin(user)
    rule = await _load_rule(tenant, user, rule_id)
    if rule["type"] == ar.FIELD_PROBLEM:
        raise HTTPException(status_code=409, detail={
            "error_code": "ALARM_RULE_ALWAYS_ON",
            "message": "Сигналът „Проблем“ от обекта не се изключва. Промени нивото или кой го получава."})
    return await _save_rule(tenant, user, "alarm_rule.toggled", rule,
                            {"is_active": not rule.get("is_active", True)})


@router.delete("/alarm-rules/{rule_id}")
async def delete_rule(rule_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    _rules_admin(user)
    if ar.default_by_id(user["org_id"], rule_id):
        raise HTTPException(status_code=409, detail={
            "error_code": "ALARM_RULE_BUILTIN", "message": "Вграденото правило не се трие — изключи го."})
    rule = await tenant.alarm_rules.find_one({"id": rule_id, "org_id": user["org_id"]}, {"_id": 0})
    if rule:
        async def write(kw):
            await tenant.alarm_rules.delete_one({"id": rule_id, "org_id": user["org_id"]}, **kw)
            # nobody would ever close them: the rule that watched the cause is gone
            await tenant.alarm_events.update_many(
                {"rule_id": rule_id, "status": {"$in": list(ar.OPEN_STATUSES)}},
                {"$set": {"status": ar.RESOLVED, "resolved_by": "auto", "resolve_notes": "Правилото е изтрито",
                          "resolved_at": datetime.now(timezone.utc).isoformat()},
                 "$unset": {"open_key": ""}}, **kw)
        await _rule_change(user, "alarm_rule.deleted", rule_id, write, before=rule)
    return {"ok": True}
