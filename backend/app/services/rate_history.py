"""
RC90 WP-04 — the history of a worker's pay rate and the second person (FLOW-002, FLOW-028).

Canon: FLOW-002 §Двустепенно одобрение („промяна на заплата или ставка" needs two different
authorised people; „Един човек не може да изпълни и двете стъпки"), §Критични действия
(„промяна на заплата" — explicit rights + AuditEvent), MASTER_PLAN_90 part D №19 („История на
ставката — Полета (масив) в employee_profiles + одит"), Р158 (an approved line keeps the rate
it was approved with — a later change never touches it), Р110 (monthly ÷ 22 ÷ 8).

Data (no new collection): ``employee_profiles.rate_history`` — an append-only array, one entry
per rate change::

    {id, status: pending | approved | rejected | cancelled | applied,
     before: {pay_type, hourly_rate, daily_rate, monthly_salary, working_days_per_month,
              standard_hours_per_day},
     after:  {...the same fields...}, effective_from, reason,
     requested_by, requested_at, decided_by, decided_at, decision_reason, initial: bool}

Rules
* The FIRST rate of a profile (no hourly / daily / monthly rate yet) is applied at once
  (``applied``, ``initial``): there is nothing to change yet.
* A CHANGE of an existing rate becomes ``pending``; the profile keeps the old rate until ANOTHER
  person (Owner / Admin / Accountant) approves it — then it is applied (``approved``). The
  requester cannot approve; he can withdraw it (``cancelled``); another person can reject it
  with a reason (``rejected``). One pending change per worker at a time (409).
* The approval is applied only if the profile still has the rate the change was made against
  (compare-and-set on ``before``) — else 409, nothing written.
* Tenant setting ``feature_flags[module_code=rate_change_second_person]`` with
  ``enabled: false`` turns the second person off (a one-person firm): the change is applied at
  once and recorded as ``applied`` (still history + AuditEvent). Default ON — the canon.
* Every write records one canonical AuditEvent (D-08), source FLOW-002.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException

RATE_FIELDS = ("pay_type", "hourly_rate", "daily_rate", "monthly_salary",
               "working_days_per_month", "standard_hours_per_day")
MONEY_FIELDS = ("hourly_rate", "daily_rate", "monthly_salary")
FLAG = "rate_change_second_person"
PENDING, APPROVED, REJECTED, CANCELLED, APPLIED = "pending", "approved", "rejected", "cancelled", "applied"
SOURCE_FLOW = "FLOW-002"


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message, **extra})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_num(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v or v in (float("inf"), float("-inf")) or v <= 0:
        return None
    return round(v, 4)


def view(profile: Optional[dict]) -> Dict[str, Any]:
    """The rate part of a profile, normalised (0 / empty → None) — what is compared and stored."""
    p = profile or {}
    out = {"pay_type": (p.get("pay_type") or "Monthly").strip()}
    for k in RATE_FIELDS[1:]:
        out[k] = _norm_num(p.get(k))
    return out


def has_rate(profile: Optional[dict]) -> bool:
    v = view(profile)
    return any(v[k] for k in MONEY_FIELDS)


def proposed(current: Optional[dict], update: Dict[str, Any]) -> Dict[str, Any]:
    """The rate view after ``update`` (only the rate fields it carries) on top of ``current``."""
    merged = dict(current or {})
    for k in RATE_FIELDS:
        if k in update:
            merged[k] = update[k]
    return view(merged)


def pending_of(profile: Optional[dict]) -> Optional[dict]:
    return next((h for h in (profile or {}).get("rate_history") or [] if h.get("status") == PENDING), None)


async def second_person_on(tenant, org_id: str) -> bool:
    flag = await tenant.feature_flags.find_one({"org_id": org_id, "module_code": FLAG},
                                               {"_id": 0, "enabled": 1})
    return not (flag and flag.get("enabled") is False)


async def audit(db, user: dict, action: str, worker_id: str, entry: dict, reason: Optional[str] = None) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"], action=action,
        source_flow=SOURCE_FLOW, retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type="employee_rate", entity_id="%s:%s" % (worker_id, entry["id"]), reason=reason,
        structured_diff={"before": entry.get("before"), "after": entry.get("after"),
                         "status": entry.get("status"), "effective_from": entry.get("effective_from")},
        effective_role_assignments=[user.get("role") or ""], idempotency_key=None,
        source_channel="api"))


def split_update(update: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(rate part, the rest) of a profile update."""
    rate = {k: v for k, v in update.items() if k in RATE_FIELDS}
    rest = {k: v for k, v in update.items() if k not in RATE_FIELDS}
    return rate, rest


async def on_profile_write(db, tenant, user: dict, profile: Optional[dict], worker_id: str,
                           rate_update: Dict[str, Any], *, reason: str = "",
                           effective_from: Optional[str] = None) -> Tuple[Dict[str, Any], Optional[dict]]:
    """Decide what a profile write does with its rate part. Returns ``(fields to $set now,
    history entry to $push or None)``. Raises 409 when another change is pending."""
    before = view(profile)
    after = proposed(profile, rate_update)
    if after == before:
        return {}, None                                 # the UI resends the same numbers
    pend = pending_of(profile)
    if pend is not None:
        if pend.get("after") == after:
            return {}, None                             # the same change again: still pending
        raise _err(409, "RATE_CHANGE_PENDING",
                   "Има чакаща промяна на ставката — първо я одобрете или откажете", change_id=pend["id"])
    now = _now()
    entry = {"id": str(uuid.uuid4()), "before": before, "after": after,
             "effective_from": effective_from or now[:10], "reason": (reason or "").strip(),
             "requested_by": user["id"], "requested_at": now,
             "decided_by": None, "decided_at": None, "decision_reason": None,
             "initial": not has_rate(profile)}
    if entry["initial"] or not await second_person_on(tenant, user["org_id"]):
        entry.update(status=APPLIED, decided_by=user["id"], decided_at=now)
        await audit(db, user, "hr.employee_rate.applied", worker_id, entry, entry["reason"] or None)
        return {k: rate_update[k] for k in rate_update}, entry
    entry["status"] = PENDING
    await audit(db, user, "hr.employee_rate.requested", worker_id, entry, entry["reason"] or None)
    return {}, entry


async def decide(db, tenant, user: dict, worker_id: str, change_id: str, *, approve: bool,
                 reason: str = "") -> dict:
    """Approve (another person; applies the change) or reject / withdraw a pending change."""
    org_id = user["org_id"]
    prof = await tenant.employee_profiles.find_one({"org_id": org_id, "user_id": worker_id}, {"_id": 0})
    if not prof:
        raise _err(404, "PROFILE_NOT_FOUND", "Профилът не е намерен")
    entry = next((h for h in prof.get("rate_history") or [] if h.get("id") == change_id), None)
    if not entry:
        raise _err(404, "RATE_CHANGE_NOT_FOUND", "Промяната не е намерена")
    if entry.get("status") != PENDING:
        raise _err(409, "RATE_CHANGE_NOT_PENDING", "Промяната вече е решена", change_status=entry.get("status"))
    own = entry.get("requested_by") == user["id"]
    if approve and own:
        raise _err(409, "RATE_CHANGE_SAME_PERSON",
                   "Промяната на ставка се одобрява от друг човек (FLOW-002)")
    reason = (reason or "").strip()
    if not approve and not own and not reason:
        raise _err(422, "REASON_REQUIRED", "Посочете причина за отказа")
    now = _now()
    target = APPROVED if approve else (CANCELLED if own else REJECTED)
    flt = {"org_id": org_id, "user_id": worker_id,
           "rate_history": {"$elemMatch": {"id": change_id, "status": PENDING}}}
    # the positional "$" is the entry the $elemMatch above found (this change, still pending)
    setter = {"rate_history.$.status": target, "rate_history.$.decided_by": user["id"],
              "rate_history.$.decided_at": now, "rate_history.$.decision_reason": reason or None,
              "updated_at": now}
    if approve:
        if view(prof) != entry.get("before"):
            raise _err(409, "RATE_CHANGED_MEANWHILE",
                       "Ставката беше променена след заявката — откажете я и подайте нова")
        for k in RATE_FIELDS:
            setter[k] = entry["after"].get(k)
        for k in RATE_FIELDS:                           # compare-and-set on the old rate
            flt[k] = prof.get(k)
    res = await tenant.employee_profiles.update_one(flt, {"$set": setter})
    if res.modified_count != 1:
        raise _err(409, "RATE_CHANGE_CONFLICT", "Промяната се реши междувременно — презаредете")
    entry = dict(entry, status=target, decided_by=user["id"], decided_at=now, decision_reason=reason or None)
    await audit(db, user, "hr.employee_rate.%s" % target, worker_id, entry, reason or None)
    if target == REJECTED:                                        # RC90 fix-14 (FLOW-034)
        from app.services import decision_notice
        await decision_notice.refused(tenant, user, kind="rate", record_id=change_id, reason=reason, at=now,
                                      people=[entry.get("requested_by")])
    return entry
