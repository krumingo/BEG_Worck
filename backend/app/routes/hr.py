"""
Routes - HR / Payroll (M4) Endpoints.
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from typing import Optional
from datetime import datetime, timezone
import math
import uuid

from app.db import db
from app.tenancy import project_team
from app.tenancy.data_access import TenantData
from app.services.legacy_payslips import legacy_payslips, legacy_payslip_one
from app.deps.auth import get_current_user
from app.permissions.money_write import require_finance_read
from app.permissions.people_read import (
    people_view, VIEW_FULL, VIEW_NO_MONEY, employee_no_money, employee_row_no_money, dashboard_no_money,
    calendar_no_money,
)
from app.permissions.money_input import MoneyWrite, money_value  # FIX-ADV-01, FIX-PAY-01
from app.deps.modules import require_m4
from app.utils.audit import log_audit
from app.master_data.legacy_adapter import advance_master_person
from app.services.report_normalizer import fetch_normalized_report_lines, enrich_hours_batch
from app.services import rate_history                      # RC90 WP-04 (FLOW-002)
from pydantic import BaseModel
from ..models.hr import (
    PAY_TYPES, PAY_SCHEDULES, ADVANCE_TYPES, ADVANCE_STATUSES,
    PAYROLL_STATUSES, PAYSLIP_STATUSES, PAYMENT_METHODS,
    EmployeeProfileCreate, EmployeeProfileUpdate,
    AdvanceLoanCreate,
)

router = APIRouter(tags=["HR / Payroll"])

# ── Helpers ────────────────────────────────────────────────────────

def payroll_permission(user: dict) -> bool:
    """Check if user has payroll access"""
    return user["role"] in ["Admin", "Owner", "Accountant"]


# ── Employee Profiles ──────────────────────────────────────────────

@router.get("/employees")
async def list_employees(request: Request, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    # FIX-PERM-01 (Р98): finance roles — as before; SiteManager — people without money
    # (app/permissions/people_read.py); every other role 403.
    view = await people_view(request, user)
    if view is None:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    users = await tenant.users.find(
        {"org_id": user["org_id"]},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "name": 1, "email": 1, "role": 1, "phone": 1, "avatar_url": 1}
    ).to_list(500)
    
    # Get profiles
    profiles = await tenant.employee_profiles.find(
        {"org_id": user["org_id"]},
        {"_id": 0}
    ).to_list(500)
    profile_map = {p["user_id"]: p for p in profiles}
    
    result = []
    for u in users:
        prof = profile_map.get(u["id"])
        result.append({
            **u,
            "profile": prof,
            "has_profile": prof is not None,
        })
    if view == VIEW_NO_MONEY:
        return [employee_row_no_money(r) for r in result]
    return result


@router.get("/employees/{user_id}")
async def get_employee(user_id: str, request: Request, user: dict = Depends(require_m4)):
    # Own record or a finance role; any other role's own record is without money (Р182)
    tenant = _tenant(user)
    if user["id"] != user_id and not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    target = await tenant.users.find_one(
        {"id": user_id, "org_id": user["org_id"]},
        {"_id": 0, "id": 1, "name": 1, "email": 1, "role": 1}
    )
    if not target:
        raise HTTPException(status_code=404, detail="Employee not found")
    
    profile = await tenant.employee_profiles.find_one(
        {"org_id": user["org_id"], "user_id": user_id},
        {"_id": 0}
    )
    if await people_view(request, user, subject_id=user_id) != VIEW_FULL:
        return employee_no_money(target, profile)
    return {**target, "profile": profile}


@router.post("/employees", status_code=201)
async def upsert_employee_profile(data: EmployeeProfileCreate, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    target = await tenant.users.find_one({"id": data.user_id, "org_id": user["org_id"]})
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    
    now = datetime.now(timezone.utc).isoformat()
    existing = await tenant.employee_profiles.find_one({"org_id": user["org_id"], "user_id": data.user_id})
    
    profile = {
        "org_id": user["org_id"],
        "user_id": data.user_id,
        "pay_type": data.pay_type,
        "position": data.position,
        "hourly_rate": data.hourly_rate,
        "daily_rate": data.daily_rate,
        "monthly_salary": data.monthly_salary,
        "akord_note": data.akord_note,
        "insurance_pct": data.insurance_pct,
        "insurance_amount": data.insurance_amount,
        "standard_hours_per_day": data.standard_hours_per_day,
        "working_days_per_month": data.working_days_per_month,
        "pay_schedule": data.pay_schedule,
        "active": data.active,
        "start_date": data.start_date,
        "updated_at": now,
    }
    
    # RC90 WP-04 (FLOW-002): a CHANGE of an existing rate waits for a second person; the first
    # rate is applied at once. The rate part goes through the rate history either way.
    rate_part, rest = rate_history.split_update(profile)
    apply_now, entry = await rate_history.on_profile_write(
        db, tenant, user, existing, data.user_id, rate_part, reason=data.rate_change_reason or "",
        effective_from=data.rate_effective_from)
    # An existing profile keeps its rate fields unless the change applies now (a pending change,
    # or the same pending numbers sent again, must not touch them).
    profile = dict(rest, **apply_now) if existing else dict(profile)
    if data.pay_account_id is not None:
        profile["pay_account_id"] = await _valid_pay_account(tenant, user["org_id"], data.pay_account_id)
    push = {"$push": {"rate_history": entry}} if entry else {}
    if existing:
        await tenant.employee_profiles.update_one(
            {"id": existing["id"]},
            {"$set": profile, **push}
        )
        profile["id"] = existing["id"]
        profile["created_at"] = existing["created_at"]
    else:
        profile["id"] = str(uuid.uuid4())
        profile["created_at"] = now
        if entry:
            profile["rate_history"] = [entry]
        await tenant.employee_profiles.insert_one(profile)
    
    await log_audit(user["org_id"], user["id"], user["email"], "employee_profile_updated", "employee", data.user_id,
                    {"pay_type": data.pay_type})
    
    out = await tenant.employee_profiles.find_one({"id": profile["id"]}, {"_id": 0}) or profile
    if entry and entry.get("status") == rate_history.PENDING:
        out = dict(out, rate_change_pending=entry)
    return {k: v for k, v in out.items() if k != "_id"}


@router.put("/employees/{user_id}")
async def update_employee_profile(user_id: str, data: EmployeeProfileUpdate, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    profile = await tenant.employee_profiles.find_one({"org_id": user["org_id"], "user_id": user_id})
    if not profile:
        # Auto-create profile if missing
        now = datetime.now(timezone.utc).isoformat()
        profile = {
            "id": str(uuid.uuid4()),
            "org_id": user["org_id"],
            "user_id": user_id,
            "pay_type": "Monthly",
            "active": True,
            "standard_hours_per_day": 8,
            "working_days_per_month": 22,
            "created_at": now,
            "updated_at": now,
        }
        await tenant.employee_profiles.insert_one(profile)
    
    meta = {"rate_change_reason", "rate_effective_from", "pay_account_id"}
    update = {k: v for k, v in data.model_dump().items() if v is not None and k not in meta}
    # RC90 WP-04 (FLOW-002): the rate part → the rate history (a change waits for a 2nd person)
    rate_part, update = rate_history.split_update(update)
    apply_now, entry = await rate_history.on_profile_write(
        db, tenant, user, profile, user_id, rate_part, reason=data.rate_change_reason or "",
        effective_from=data.rate_effective_from)
    update.update(apply_now)
    if data.pay_account_id is not None:                # Р120: the worker's salary account
        update["pay_account_id"] = await _valid_pay_account(tenant, user["org_id"], data.pay_account_id)
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    
    change = {"$set": update}
    if entry:
        change["$push"] = {"rate_history": entry}
    await tenant.employee_profiles.update_one({"id": profile["id"]}, change)
    await log_audit(user["org_id"], user["id"], user["email"], "employee_profile_updated", "employee", user_id, update)
    
    out = await tenant.employee_profiles.find_one({"id": profile["id"]}, {"_id": 0})
    if entry and entry.get("status") == rate_history.PENDING:
        out = dict(out, rate_change_pending=entry)
    return out


async def _valid_pay_account(tenant, org_id: str, account_id: str) -> Optional[str]:
    """Р120: the worker's salary account — an active Каса/Банка of this tenant ("" clears it)."""
    account_id = (account_id or "").strip()
    if not account_id:
        return None
    acc = await tenant.financial_accounts.find_one({"org_id": org_id, "id": account_id}, {"_id": 0})
    if not acc or acc.get("active") is False:
        raise HTTPException(status_code=422, detail={"error_code": "PAY_ACCOUNT_INVALID",
                                                     "message": "Сметката не е намерена или е неактивна"})
    return account_id


class RateDecision(BaseModel):
    reason: str = ""


@router.get("/employees/{user_id}/rate-history")
async def get_rate_history(user_id: str, user: dict = Depends(require_m4)):
    """RC90 WP-04: the worker's rate changes (newest first) and the pending one — finance roles."""
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    prof = await tenant.employee_profiles.find_one({"org_id": user["org_id"], "user_id": user_id},
                                                   {"_id": 0, "rate_history": 1})
    if prof is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    items = list(reversed(prof.get("rate_history") or []))
    return {"items": items, "pending": rate_history.pending_of(prof),
            "second_person": await rate_history.second_person_on(tenant, user["org_id"])}


@router.post("/employees/{user_id}/rate-changes/{change_id}/approve")
async def approve_rate_change(user_id: str, change_id: str, user: dict = Depends(require_m4)):
    """RC90 WP-04 (FLOW-002): another person approves → the new rate is applied."""
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    entry = await rate_history.decide(db, tenant, user, user_id, change_id, approve=True)
    await log_audit(user["org_id"], user["id"], user["email"], "employee_rate_approved", "employee", user_id,
                    {"change_id": change_id, "after": entry.get("after")})
    return entry


@router.post("/employees/{user_id}/rate-changes/{change_id}/reject")
async def reject_rate_change(user_id: str, change_id: str, data: RateDecision, user: dict = Depends(require_m4)):
    """RC90 WP-04 (FLOW-002): another person rejects (reason), or the requester withdraws."""
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    entry = await rate_history.decide(db, tenant, user, user_id, change_id, approve=False, reason=data.reason)
    await log_audit(user["org_id"], user["id"], user["email"], "employee_rate_" + entry["status"], "employee",
                    user_id, {"change_id": change_id, "reason": data.reason})
    return entry


@router.put("/employees/{user_id}/basic")
async def update_employee_basic(user_id: str, data: dict, user: dict = Depends(require_m4)):
    """Update employee basic info (name, phone, avatar).

    R0-03 (AUD-025): ``role`` and ``email`` are not changed here. A request that
    carries either is refused (400) before anything is written — not silently
    trimmed. Roles change only through ``PUT /users/{id}`` (hierarchy checks);
    there is no email change route.
    """
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    forbidden = sorted(k for k in ("role", "email") if k in data)
    if forbidden:
        raise HTTPException(status_code=400, detail={
            "error_code": "FIELD_NOT_ALLOWED", "fields": forbidden,
            "message": "role and email cannot be changed here"})
    
    target = await tenant.users.find_one({"id": user_id, "org_id": user["org_id"]})
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    
    allowed = ["first_name", "last_name", "phone", "avatar_url"]
    update = {k: v for k, v in data.items() if k in allowed and v is not None}
    if update:
        update["updated_at"] = datetime.now(timezone.utc).isoformat()
        await tenant.users.update_one({"id": user_id}, {"$set": update})
    
    return await tenant.users.find_one({"id": user_id}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "email": 1, "phone": 1, "role": 1, "avatar_url": 1})


# ── Advances / Loans ───────────────────────────────────────────────

@router.get("/advances")
async def list_advances(
    user: dict = Depends(require_m4),
    user_id: Optional[str] = None,
    status: Optional[str] = None,
):
    # Finance roles only; a field role does not see its own advances either (Р182, BOT5-04)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    tenant = TenantData.for_user(db, user)          # W0-03E-A1
    query = {}
    if user_id:
        query["user_id"] = user_id
    if status:
        query["status"] = status
    
    advances = await tenant.advances.find(query, {"_id": 0}).sort("issued_date", -1).to_list(500)
    
    # Enrich with recipient name (employee or external guest)
    for adv in advances:
        if adv.get("recipient_name"):
            adv["user_name"] = adv["recipient_name"]
        elif adv.get("user_id"):
            # W0-03E/C03: the recipient's name comes only from this org's users
            u = await tenant.users.get(adv["user_id"], {"_id": 0, "name": 1, "email": 1})
            adv["user_name"] = u.get("name", u.get("email", "Unknown").split("@")[0]) if u else "Unknown"
        else:
            adv["user_name"] = adv.get("guest_name") or "—"
    
    return advances


ADVANCE_CREATE_ACTION = "hr.advance.create"   # FIX-ADV-01: the Idempotency-Key namespace
#                                               (and the Р118 approval action, BOT3-06)


@router.post("/advances", status_code=201)
async def create_advance(
    data: AdvanceLoanCreate,
    request: Request,
    user: dict = Depends(require_m4),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """FIX-ADV-01 (CLAUDE.md §14, §2.5 / FLOW-006): the advance/loan and its ONE Outflow row
    in ``finance_payments`` are written through ``MoneyWrite`` (the SUB-ADV-01 pattern).

    Same ``Idempotency-Key`` + same body -> the same advance and the same single payment,
    the same 201 body (replay); same key + different body -> 409 ``IDEMPOTENCY_CONFLICT``;
    different keys -> separate advances. No key -> 428 ``IDEMPOTENCY_KEY_REQUIRED``, nothing
    written (R29, Krum 06.11.2026: a money write without a key is refused) — with or without
    ``account_id``, as for the subcontractor advance (the key is checked by
    ``MoneyWrite.begin``, after validation and the reads, before any write).

    BOT3-06 (Р118): above the firm's limit the advance/loan waits for ANOTHER person —
    202 with one pending approval; no advance, no money movement. After the approval the same
    body with ``approval_id`` (and a new key) gives it. The rule is the Payment Core's own
    (``approval_gate``), per payment; with or without ``account_id``.
    """
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    org = user["org_id"]
    tenant = TenantData.for_user(db, user)          # W0-03E-A1
    is_loan = (data.type or "").lower() == "loan"

    # W0-03E / §4.5 (Krum, 20.09.2026): in MASTER_DATA_MODE=enforce a NEW advance
    # or loan refers to an official Master Person; a guest_name alone is refused.
    # off/shadow: None, and nothing below changes.
    master_person = await advance_master_person(
        user, person_id=data.person_id, user_id=data.user_id, guest_name=data.guest_name,
        request=request)

    # Resolve recipient: employee (user_id) or external guest (loan only)
    recipient_name = None
    if data.user_id:
        target = await tenant.users.get(data.user_id)
        if not target:
            raise HTTPException(status_code=404, detail="User not found")
        recipient_name = target.get("name") or " ".join(filter(None, [target.get("first_name"), target.get("last_name")])) or target.get("email") or "Служител"
    elif is_loan and data.guest_name:
        recipient_name = data.guest_name.strip()
    elif is_loan and master_person:
        recipient_name = master_person["display_name"]
    else:
        raise HTTPException(status_code=400, detail="Изберете служител (или външен човек за заем)")

    if not data.amount or data.amount <= 0:
        raise HTTPException(status_code=400, detail="Сумата трябва да е положителна")
    if not math.isfinite(data.amount):      # NaN / 1e309 would slip past the limit check
        raise HTTPException(status_code=422, detail="Сумата трябва да е число")

    now = datetime.now(timezone.utc).isoformat()
    issued = data.issued_date or now[:10]
    type_label = "Заем" if is_loan else "Аванс"

    account = None
    if data.account_id:
        account = await tenant.financial_accounts.get(data.account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Сметката не е намерена")

    # BOT3-06 (Р118): read-only, before the key is taken; bound to this exact request.
    from fastapi.responses import JSONResponse
    from app.services import payment_core
    ctx = payment_core.PaymentContext(user=user, db=db, tenant=tenant)
    request_body = data.model_dump(exclude={"approval_id"})
    gate = await payment_core.approval_gate(
        ctx, action=ADVANCE_CREATE_ACTION, amount=data.amount, request=request_body,
        approval_id=data.approval_id, idempotency_key=(idempotency_key or "").strip())

    # FIX-ADV-01: after validation and the reads, right before the writes — the canonical
    # idempotency registry; no key -> 428 (R29), nothing written.
    mw = await MoneyWrite.begin(
        user, ADVANCE_CREATE_ACTION, idempotency_key,
        {**request_body, **({"approval_id": data.approval_id} if data.approval_id else {})})
    waiting = mw.replay_payload()           # the same request again: the same 202
    if waiting:
        return JSONResponse(status_code=202, content=waiting)
    if mw.replay_id:
        given = await tenant.advances.find_one({"id": mw.replay_id}, {"_id": 0})
        return given and {**given, **await payment_core.replayed_warnings(ctx, given.get("payment_id"))}

    if gate.must_ask:                       # ONE pending approval and nothing else (202)
        async with mw:
            appr = await payment_core.request_approval(
                ctx, approval_id=mw.new_id("payment_approval"), action=ADVANCE_CREATE_ACTION,
                amount=data.amount, currency=data.currency, request=request_body,
                limit=gate.limit, idempotency_key=idempotency_key.strip(), subject={
                    "type": "advance", "advance_type": data.type, "user_id": data.user_id,
                    "recipient_name": recipient_name, "account_id": data.account_id,
                    "project_id": data.project_id})
            mw.result_payload = payment_core.pending_approval_response(appr)
        return JSONResponse(status_code=202, content=mw.result_payload)

    advance_id = mw.new_id("advance")
    payment_id = mw.new_id("finance_payment") if account else None
    async with mw:
        if gate.approval_id:                # the first write: "used" by this key, once
            await payment_core.use_approval(ctx, gate.approval_id, idempotency_key.strip())
        # Cash movement — money leaves Каса/Банка (the missing register entry)
        if account:
            acc_type = (account.get("type") or "").lower()
            method = "Cash" if acc_type in ("cash", "каса") else "BankTransfer"
            # RC90 WP-04 (Р117, CLAUDE §2.5): the Outflow is written by the Payment Core —
            # the same row as before (+ ``advance_id``, + one canonical AuditEvent), once per key.
            await payment_core.record_payment(
                ctx, direction="Outflow", amount=data.amount, currency=data.currency, date=issued,
                method=method, account_id=data.account_id, counterparty_name=recipient_name,
                reference="", note=f"{type_label} · {recipient_name}",
                extra={"category": type_label, "user_id": data.user_id, "advance_id": advance_id,
                       **({"approval_id": gate.approval_id} if gate.approval_id else {})},
                payment_id=payment_id, idempotency_key=mw.key, source="hr_advance",
                source_ref={"advance_id": advance_id, "type": data.type},
                insert_once=True, now=now, approval_id=gate.approval_id)

        advance = {
            "id": advance_id,
            "org_id": org,
            "user_id": data.user_id,
            "guest_name": data.guest_name if not data.user_id else None,
            "recipient_name": recipient_name,
            "type": data.type,
            "amount": data.amount,
            "remaining_amount": data.amount,
            "currency": data.currency,
            "account_id": data.account_id,
            "project_id": data.project_id,
            "installment_amount": data.installment_amount,
            "installment_period": data.installment_period,
            "payment_id": payment_id,
            "issued_date": issued,
            "note": data.note,
            "status": "Open",
            "created_at": now,
            "updated_at": now,
        }
        if master_person:
            advance["master_person_id"] = master_person["master_person_id"]
        if gate.approval_id:
            advance["payment_approval_id"] = gate.approval_id
        async with mw.insert_once():
            await tenant.advances.insert_one(mw.unique(advance))

        await mw.step("audit", lambda: log_audit(
            org, user["id"], user["email"], "advance_created", "advance", advance["id"],
            {"recipient": recipient_name, "type": data.type, "amount": data.amount},
            entry_id=mw.new_id("audit_advance_created")))       # exactly one row per key
        # AUDIT-2 PR1-2 (CLAUDE.md §2.8/§14, FLOW-040): + the canonical AuditEvent, once per key.
        await mw.step("audit_event", lambda: _advance_audit_event(
            mw, user, "hr.advance.created", advance, {"after": {
                "type": data.type, "amount": data.amount, "remaining_amount": data.amount,
                "currency": data.currency, "account_id": data.account_id,
                "payment_id": payment_id, "status": "Open"}}))
        mw.result_id = advance["id"]

    return {**{k: v for k, v in advance.items() if k != "_id"},
            **payment_core.warnings_of(ctx)}                # Р205, Р206


ADVANCE_DEDUCTION_ACTION = "hr.advance.apply_deduction"   # FIX-ADV-02: key namespace
ADVANCE_REPAY_ACTION = "hr.advance.repay"                   # FIX-ADV-02: key namespace


async def _advance_audit_event(mw, user: dict, action: str, advance: dict, diff: dict) -> None:
    """AUDIT-2 PR1 (CLAUDE.md §2.8/§14, FLOW-040, FLOW-028): the canonical W0-04 AuditEvent
    of an advance money write. Its ``event_id`` is derived from the Idempotency-Key, so a
    retry — even one that resumes after the event was appended but before the step was
    marked done — never appends a second event. Scope = the advance's project, if any."""
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import AUDIT_COLLECTION, record_event
    event_id = "ae_" + mw.new_id("audit_event")
    if await db[AUDIT_COLLECTION].find_one(
            {"tenant_id": user["org_id"], "event_id": event_id}, {"_id": 1}):
        return
    project_id = advance.get("project_id") or None
    event = build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action=action, source_flow="FLOW-028", retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type="advance", entity_id=advance["id"],
        scope_type="project" if project_id else None, scope_id=project_id,
        structured_diff=diff, effective_role_assignments=[user.get("role") or ""],
        idempotency_key=mw.key, source_channel="api")
    event["event_id"] = event_id
    await record_event(db, event)


class _AdvanceChanged(Exception):
    """The advance changed between the read and the conditional update (a concurrent write)."""


async def _reduce_advance_once(tenant, advance_id: str, org_id: str,
                               entry_field: str, entry_id: str, compute) -> dict:
    """FIX-ADV-02: reduce ``remaining_amount`` of one advance at most once per key.

    The entry (a repayment / a deduction) carries the key-derived ``entry_id``; the update is
    conditional on the ``remaining_amount`` just read and on that entry not being there yet,
    so a retry (or a resumed FAILED attempt) never decrements twice and two concurrent writes
    under different keys can never both apply to the same balance (the loser gets 409 and the
    same request may be repeated). ``compute(advance)`` validates the fresh advance and returns
    ``(entry, new_remaining)``. Returns the entry as stored.
    """
    advance = await tenant.advances.find_one({"id": advance_id, "org_id": org_id}, {"_id": 0})
    if not advance:
        raise HTTPException(status_code=404, detail="Advance not found")
    done = next((e for e in advance.get(entry_field) or [] if e.get("id") == entry_id), None)
    if done:
        return done                                   # this key already reduced the balance
    entry, new_remaining = compute(advance)
    res = await tenant.advances.update_one(
        {"id": advance_id, "org_id": org_id, "status": {"$ne": "Closed"},
         "remaining_amount": advance.get("remaining_amount"),
         entry_field + ".id": {"$ne": entry_id}},
        {"$set": {"remaining_amount": new_remaining,
                  "status": "Closed" if new_remaining <= 0 else "Open",
                  "updated_at": entry["at"]},
         "$push": {entry_field: entry}})
    if res.modified_count != 1:
        again = await tenant.advances.find_one({"id": advance_id, "org_id": org_id}, {"_id": 0})
        done = next((e for e in (again or {}).get(entry_field) or []
                     if e.get("id") == entry_id), None)
        if done:
            return done                               # a concurrent attempt of this key
        raise _AdvanceChanged()
    return entry


def _advance_changed() -> HTTPException:
    return HTTPException(status_code=409, detail={
        "error_code": "ADVANCE_CHANGED",
        "message": "Остатъкът се промени междувременно; опитайте отново"})


@router.post("/advances/{advance_id}/apply-deduction")
async def apply_advance_deduction(advance_id: str, user: dict = Depends(require_m4)):
    """RC90 WP-04 / Р121 (П2 step 4, Krum 28.11.2026 „Само през ведомостта"): a manual deduction
    without money is no longer possible — an advance is deducted only through the Pay Run
    (an ``advance`` adjustment with its ``ref_id``) or repaid with money (``/repay``). The old
    manual deductions stay as history (``manual_deductions``, never deleted). 410, nothing
    written; the permission check stays first."""
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    raise HTTPException(status_code=410, detail={
        "error_code": "ADVANCE_MANUAL_DEDUCTION_REMOVED",
        "message": "Авансът се удържа само през ведомостта или с връщане на пари в касата (Р121)"})


@router.post("/advances/{advance_id}/repay")
async def repay_advance(
    advance_id: str, amount: float, account_id: str = None, user: dict = Depends(require_m4),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Repay a loan with money: records a cash INFLOW and reduces the balance.

    FIX-ADV-02 (R29, Krum 06.11.2026; CLAUDE.md §14, §2.5 / FLOW-006): a money write through
    ``MoneyWrite``. No ``Idempotency-Key`` -> 428 ``IDEMPOTENCY_KEY_REQUIRED``, nothing written;
    same key + same amount/account -> replay: ONE repayment entry, ``remaining_amount``
    reduced once, ONE ``finance_payments`` Inflow row; same key + different body -> 409.
    Р122 (RC90 WP-04): an amount above the remaining balance is REFUSED -> 400
    ``REPAY_ABOVE_REMAINING`` naming what is owed, nothing written (no silent cap any more);
    a closed advance -> 400. The Inflow is written by the Payment Core (Р117).
    """
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    org_id = user["org_id"]
    advance = await tenant.advances.find_one({"id": advance_id, "org_id": org_id})
    if not advance:
        raise HTTPException(status_code=404, detail="Advance not found")
    amt_req = round(amount, 2)
    if amt_req <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")

    # FIX-ADV-02: after validation and the reads, right before the writes; the state checks
    # (closed / remaining) run on a fresh read inside, so a retry of a repayment that closed
    # the advance is a replay, not a 400.
    mw = await MoneyWrite.begin(user, ADVANCE_REPAY_ACTION, idempotency_key,
                                {"advance_id": advance_id, "amount": amount,
                                 "account_id": account_id})
    if mw.replay_id:
        return await tenant.advances.find_one({"id": mw.replay_id}, {"_id": 0})

    repayment_id = mw.new_id("repayment")
    payment_id = mw.new_id("finance_payment")

    def compute(adv: dict):
        if adv.get("status") == "Closed":
            raise HTTPException(status_code=400, detail="Already closed")
        rem = round(adv.get("remaining_amount") or 0, 2)
        if amt_req > rem + 0.005:
            # RC90 WP-04 / Р122: more than owed is refused, nothing written (no silent cap)
            raise HTTPException(status_code=400, detail={
                "error_code": "REPAY_ABOVE_REMAINING", "remaining_amount": rem,
                "message": "Дължи само %.2f €" % rem})
        amt = amt_req
        new_remaining = round(rem - amt, 2)
        if new_remaining < 0:
            new_remaining = 0
        now = datetime.now(timezone.utc).isoformat()
        balance.update(before=rem, after=new_remaining)
        return ({"amount": amt, "date": now[:10],
                 "account_id": account_id or adv.get("account_id"), "at": now,
                 "id": repayment_id, "payment_id": payment_id}, new_remaining)

    balance: dict = {"before": None, "after": None}   # None: reduced by an earlier attempt
    async with mw:
        try:
            entry = await _reduce_advance_once(tenant, advance_id, org_id, "repayments",
                                               repayment_id, compute)
        except _AdvanceChanged:
            raise _advance_changed()
        # The Inflow row of exactly this repayment (its amount as stored), once per key.
        label = advance.get("recipient_name") or advance.get("guest_name") or "Заем"
        # RC90 WP-04 (Р117): through the Payment Core — the same row (+ ``advance_id``), once
        from app.services import payment_core
        await payment_core.record_payment(
            payment_core.PaymentContext(user=user, db=db, tenant=tenant),
            direction="Inflow", amount=entry["amount"], currency=advance.get("currency", "EUR"),
            date=entry["date"], method="Cash", account_id=entry["account_id"],
            counterparty_name=label, reference="", note=f"Връщане на заем · {label}",
            extra={"category": "Връщане заем", "user_id": advance.get("user_id"),
                   "advance_id": advance_id},
            payment_id=payment_id, idempotency_key=mw.key, source="hr_advance_repayment",
            source_ref={"advance_id": advance_id, "repayment_id": entry["id"]},
            insert_once=True, now=entry["at"])
        # AUDIT-2 PR1-1 (CLAUDE.md §2.8/§14, FLOW-040): one canonical AuditEvent per key;
        # applied_amount is the amount after the cap at the remaining balance.
        await mw.step("audit_event", lambda: _advance_audit_event(
            mw, user, "hr.advance.repaid", advance, {
                "remaining_amount": {"before": balance["before"], "after": balance["after"]},
                "requested_amount": amt_req, "applied_amount": entry["amount"],
                "repayment_id": entry["id"], "payment_id": entry["payment_id"],
                "account_id": entry["account_id"]}))
        mw.result_id = advance_id

    return await tenant.advances.find_one({"id": advance_id}, {"_id": 0})


# ── Payslips ───────────────────────────────────────────────────────

@router.get("/payslips")
async def list_payslips(
    user: dict = Depends(require_m4),
    payroll_run_id: Optional[str] = None,
    user_id: Optional[str] = None,
):
    # Finance roles only — nobody sees pay from the field, not even his own (Р182, BOT5-04)
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    payslips = await legacy_payslips(
        user["org_id"],
        employee_id=user_id or None,
        pay_run_id=payroll_run_id or None,
        limit=500,
    )
    
    # Enrich
    for ps in payslips:
        uid = ps.get("user_id") or ps.get("employee_id")
        u = await tenant.users.find_one({"id": uid}, {"_id": 0, "first_name": 1, "last_name": 1, "email": 1})
        if u:
            ps["user_name"] = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() or u.get("email", "Unknown").split("@")[0]
        elif ps.get("employee_name"):
            ps["user_name"] = ps["employee_name"]
        else:
            ps["user_name"] = "Unknown"
        # Period: from v3 pay_runs (via source_pay_run_id) or from payslip directly
        if not ps.get("period_start"):
            src_id = ps.get("source_pay_run_id") or ps.get("payroll_run_id")
            if src_id:
                run = await tenant.pay_runs.find_one({"id": src_id}, {"_id": 0, "period_start": 1, "period_end": 1})
                if run:
                    ps["period_start"] = run.get("period_start")
                    ps["period_end"] = run.get("period_end")
    
    return payslips


@router.get("/payslips/{payslip_id}")
async def get_payslip(payslip_id: str, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    # Finance roles only (Р182, BOT5-04). Before: only a Technician was limited to his own
    # slip and every other role could open ANY slip by its id.
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    payslip = await legacy_payslip_one(user["org_id"], payslip_id)
    if not payslip:
        raise HTTPException(status_code=404, detail="Payslip not found")
    
    # Enrich
    u = await tenant.users.find_one({"id": payslip["user_id"]}, {"_id": 0, "name": 1, "email": 1})
    payslip["user_name"] = u.get("name", u.get("email", "Unknown").split("@")[0]) if u else "Unknown"
    payslip["user_email"] = u.get("email", "") if u else ""
    
    src_id = payslip.get("source_pay_run_id") or payslip.get("payroll_run_id")
    run = await tenant.pay_runs.find_one({"id": src_id}, {"_id": 0}) if src_id else None
    payslip["payroll_run"] = run
    
    return payslip




# ── Employee Dashboard / Detail ────────────────────────────────────

@router.get("/employees/{user_id}/dashboard")
async def get_employee_dashboard(user_id: str, request: Request, user: dict = Depends(require_m4)):
    """Comprehensive employee detail with attendance, projects, hours"""
    tenant = _tenant(user)
    org_id = user["org_id"]
    # FIX-PERM-01 (Р98): own record / finance roles — as before; SiteManager — no money;
    # any other role's own record — no money either (Р182).
    view = await people_view(request, user, subject_id=user_id)
    if view is None:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    target = await tenant.users.find_one({"id": user_id, "org_id": org_id},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "email": 1, "role": 1, "phone": 1, "avatar_url": 1})
    if not target:
        raise HTTPException(status_code=404, detail="Employee not found")
    
    profile = await tenant.employee_profiles.find_one({"org_id": org_id, "user_id": user_id}, {"_id": 0})
    
    # Recent attendance (last 30 days)
    from datetime import timedelta
    cutoff_30 = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    # Р166 / FLOW-013: one entry per OBJECT and day — not capped at ~2 per day
    attendance = await tenant.attendance_entries.find(
        {"org_id": org_id, "user_id": user_id, "date": {"$gte": cutoff_30}},
        {"_id": 0}
    ).sort("date", -1).to_list(None)
    
    # Enrich attendance with project names
    for att in attendance:
        if att.get("project_id"):
            p = await tenant.projects.find_one({"id": att["project_id"]}, {"_id": 0, "code": 1, "name": 1})
            att["project_code"] = p["code"] if p else ""
            att["project_name"] = p["name"] if p else ""
    
    # Project history from team assignments
    # W0-03E-A2: assignment history inside this tenant only; an ownerless or
    # another tenant's membership row is not part of this employee's history.
    team_entries = await project_team.user_rows(
        project_team.tenant_for_org(db, org_id), user_id, {"_id": 0},
        active_only=False, limit=100)
    
    project_history = []
    for te in team_entries:
        p = await tenant.projects.find_one({"id": te["project_id"], "org_id": org_id}, {"_id": 0, "code": 1, "name": 1, "status": 1})
        if p:
            # Count attendance days for this project
            days = await tenant.attendance_entries.count_documents(
                {"org_id": org_id, "user_id": user_id, "project_id": te["project_id"], "status": "Present"})
            # Count work report hours
            reports = await tenant.work_reports.find(
                {"org_id": org_id, "user_id": user_id, "project_id": te["project_id"]},
                {"_id": 0, "lines": 1}
            ).to_list(500)
            total_hours = sum(
                sum(l.get("hours", 0) for l in r.get("lines", []))
                for r in reports
            )
            last_att = await tenant.attendance_entries.find_one(
                {"org_id": org_id, "user_id": user_id, "project_id": te["project_id"]},
                {"_id": 0, "date": 1}, sort=[("date", -1)])
            
            project_history.append({
                "project_id": te["project_id"],
                "project_code": p["code"],
                "project_name": p["name"],
                "project_status": p["status"],
                "role_in_project": te.get("role_in_project", ""),
                "days_present": days,
                "total_hours": round(total_hours, 1),
                "last_attendance": last_att["date"] if last_att else None,
                "active": te.get("active", True),
            })
    
    project_history.sort(key=lambda x: x.get("last_attendance") or "", reverse=True)
    
    # Also include projects from daily reports not covered by project_team
    daily_project_ids = await tenant.employee_daily_reports.distinct("day_entries.project_id", {"org_id": org_id, "employee_id": user_id})
    existing_pids = set(ph["project_id"] for ph in project_history)
    for dpid in daily_project_ids:
        if not dpid or dpid in existing_pids:
            continue
        p = await tenant.projects.find_one({"id": dpid, "org_id": org_id}, {"_id": 0, "code": 1, "name": 1, "status": 1})
        if not p:
            continue
        # Count hours from daily reports
        dr_list = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "employee_id": user_id, "day_entries.project_id": dpid},
            {"_id": 0, "day_entries": 1, "report_date": 1}
        ).to_list(500)
        dr_hours = 0
        dr_days = set()
        last_date = None
        for dr in dr_list:
            for e in dr.get("day_entries", []):
                if e.get("project_id") == dpid:
                    dr_hours += e.get("hours_worked", 0)
                    dr_days.add(dr["report_date"])
            if not last_date or dr["report_date"] > last_date:
                last_date = dr["report_date"]
        project_history.append({
            "project_id": dpid,
            "project_code": p["code"],
            "project_name": p["name"],
            "project_status": p.get("status", ""),
            "role_in_project": "",
            "days_present": len(dr_days),
            "total_hours": round(dr_hours, 1),
            "last_attendance": last_date,
            "active": True,
            "source": "daily_reports",
        })
    project_history.sort(key=lambda x: x.get("last_attendance") or "", reverse=True)
    
    # Hours summary (current month) — includes both old work_reports and new daily_reports
    month_start = datetime.now(timezone.utc).strftime("%Y-%m-01")
    # FG-647: worker-DAYS, not entries (one entry per object — FLOW-013)
    month_att = len(await tenant.attendance_entries.distinct(
        "date", {"org_id": org_id, "user_id": user_id, "date": {"$gte": month_start}, "status": "Present"}))
    month_reports = await tenant.work_reports.find(
        {"org_id": org_id, "user_id": user_id, "created_at": {"$gte": month_start + "T00:00:00"}},
        {"_id": 0, "lines": 1}
    ).to_list(100)
    month_hours = sum(sum(l.get("hours", 0) for l in r.get("lines", [])) for r in month_reports)
    
    # Add hours from daily reports
    month_daily = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "employee_id": user_id, "report_date": {"$gte": month_start}},
        {"_id": 0, "total_hours": 1, "report_date": 1}
    ).to_list(31)
    daily_hours = sum(r.get("total_hours", 0) for r in month_daily)
    daily_days = len(month_daily)
    
    combined_hours = month_hours + daily_hours
    combined_days = month_att + daily_days
    
    if view == VIEW_NO_MONEY:                  # Р98: no payslips are even read
        return dashboard_no_money({
            "employee": target, "profile": profile, "attendance": attendance,
            "project_history": project_history,
            "hours_summary": {"current_month_days": combined_days,
                              "current_month_hours": round(combined_hours, 1),
                              "total_projects": len(project_history)},
        })

    # Recent payslips — from v3 (period already included by the adapter)
    payslips_raw = await legacy_payslips(org_id, employee_id=user_id, limit=5)
    
    payslips = []
    for ps in payslips_raw:
        src_id = ps.get("source_pay_run_id") or ps.get("payroll_run_id")
        run = await tenant.pay_runs.find_one({"id": src_id}, {"_id": 0, "period_start": 1, "period_end": 1}) if src_id else None
        ps["period_start"] = run.get("period_start") if run else None
        ps["period_end"] = run.get("period_end") if run else None
        ps["gross_pay"] = ps.get("base_amount", 0)
        ps.pop("payroll_run_id", None)
        ps.pop("source_pay_run_id", None)
        ps.pop("base_amount", None)
        payslips.append(ps)
    
    return {
        "employee": target,
        "profile": profile,
        "attendance": attendance,
        "project_history": project_history,
        "hours_summary": {
            "current_month_days": combined_days,
            "current_month_hours": round(combined_hours, 1),
            "total_projects": len(project_history),
        },
        "payslips": payslips,
    }


@router.get("/employees/{user_id}/calendar")
async def get_employee_calendar(user_id: str, request: Request, month: str = None,
                                user: dict = Depends(require_m4)):
    """Get calendar data for employee (attendance + work reports by day)"""
    tenant = _tenant(user)
    org_id = user["org_id"]
    # FIX-PERM-01 (Р98): own record / finance roles — as before; SiteManager and a field
    # role's own record (Р182, BOT5-03) — no pay status.
    view = await people_view(request, user, subject_id=user_id)
    if view is None:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    if not month:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
    
    date_from = f"{month}-01"
    # Calculate last day of month
    y, m = int(month[:4]), int(month[5:7])
    if m == 12:
        date_to = f"{y+1}-01-01"
    else:
        date_to = f"{y}-{m+1:02d}-01"
    
    # Р166 / FLOW-013: one entry per OBJECT and day — a month may hold more than 31
    attendance = await tenant.attendance_entries.find(
        {"org_id": org_id, "user_id": user_id, "date": {"$gte": date_from, "$lt": date_to}},
        {"_id": 0}
    ).sort([("date", 1), ("marked_at", 1)]).to_list(None)
    
    # Enrich with project info
    for att in attendance:
        if att.get("project_id"):
            p = await tenant.projects.find_one({"id": att["project_id"]}, {"_id": 0, "code": 1, "name": 1})
            att["project_code"] = p["code"] if p else ""
    
    # ─────────────────────────────────────────────────────────────
    # P1-0.2: Unified reports via normalizer (replaces 2 separate find()s).
    # Normalizer reads both NEW (worker_id+date) and OLD (employee_id+report_date+day_entries[])
    # schemas of employee_daily_reports and returns a flat unified line list.
    # enrich_hours_batch computes per-day running total → correct overtime split.
    # ─────────────────────────────────────────────────────────────
    # Calculate inclusive end-of-month date string for normalizer (which uses $lte, not $lt).
    import calendar as _cal
    last_day_of_month = _cal.monthrange(y, m)[1]
    date_to_inclusive = f"{y}-{m:02d}-{last_day_of_month:02d}"

    raw_lines = await fetch_normalized_report_lines(
        org_id=org_id,
        date_from=date_from,
        date_to=date_to_inclusive,
        worker_id=user_id,
    )
    enrich_hours_batch(raw_lines)

    # Build project_code map once (avoid N+1 queries during day building).
    pids = {ln.get("project_id") for ln in raw_lines if ln.get("project_id")}
    proj_code_map = {}
    if pids:
        projs = await tenant.projects.find(
            {"id": {"$in": list(pids)}}, {"_id": 0, "id": 1, "code": 1}
        ).to_list(200)
        proj_code_map = {p["id"]: p.get("code", "") for p in projs}

    # Build calendar entries by day
    days = {}

    # Step A: attendance entries → days[d].attendance
    # Р166 / FLOW-013: a day may hold one entry per OBJECT — the day keeps every one
    # (``attendance_entries``); ``attendance`` is the day's summary: Present / Late when any
    # entry says so (else the first entry's status) and every object's code.
    for att in attendance:
        d = att["date"]
        if d not in days:
            days[d] = {"date": d, "attendance": None, "work_reports": [], "daily_report": None, "total_hours": 0, "reports": [], "normal_hours": 0, "overtime_hours": 0, "report_count": 0}
        days[d].setdefault("attendance_entries", []).append(
            {"status": att["status"], "project_id": att.get("project_id"),
             "project_code": att.get("project_code", "")})
    for d_obj in days.values():
        day_entries = d_obj.get("attendance_entries") or []
        if not day_entries:
            continue
        statuses = [e["status"] for e in day_entries]
        status = next((s for s in ("Present", "Late") if s in statuses), statuses[0])
        codes = [e["project_code"] for e in day_entries if e.get("project_code")]
        d_obj["attendance"] = {"status": status,
                               "project_code": ", ".join(dict.fromkeys(codes))}

    # Step B: unified reports → days[d].reports[] + legacy work_reports[] + total_hours
    for ln in raw_lines:
        d = ln.get("date", "")
        if not d:
            continue
        if d not in days:
            days[d] = {"date": d, "attendance": None, "work_reports": [], "daily_report": None, "total_hours": 0, "reports": [], "normal_hours": 0, "overtime_hours": 0, "report_count": 0}
        proj_code = proj_code_map.get(ln.get("project_id", ""), "")
        ln_hours = float(ln.get("hours") or 0)
        ln_normal = float(ln.get("normal_hours") or 0)
        ln_overtime = float(ln.get("overtime_hours") or 0)
        # New unified per-report detail
        days[d]["reports"].append({
            "report_id": ln.get("id", ""),
            "project_id": ln.get("project_id", ""),
            "project_code": proj_code,
            "hours": ln_hours,
            "normal_hours": ln_normal,
            "overtime_hours": ln_overtime,
            "smr_type": ln.get("smr_type", ""),
            "status": ln.get("status", ""),
            "payroll_status": ln.get("payroll_status", "none"),
        })
        # Legacy compat: keep work_reports[] (project_code + hours) for old frontend
        days[d]["work_reports"].append({"project_code": proj_code, "hours": ln_hours})
        # Per-day aggregates from batch enrichment
        days[d]["total_hours"] += ln_hours
        days[d]["normal_hours"] += ln_normal
        days[d]["overtime_hours"] += ln_overtime
        days[d]["report_count"] += 1

    # Round per-day aggregates
    for d_obj in days.values():
        d_obj["total_hours"] = round(d_obj["total_hours"], 1)
        d_obj["normal_hours"] = round(d_obj["normal_hours"], 1)
        d_obj["overtime_hours"] = round(d_obj["overtime_hours"], 1)

    # Step C: OLD-schema read for day_status ONLY (read-only fallback).
    # IMPORTANT: status (APPROVED/DRAFT/REJECTED) ≠ day_status (WORKING/LEAVE/SICK/ABSENT_UNEXCUSED).
    # Normalizer flattens OLD entries into report lines (one per day_entry) but doesn't
    # carry day_status (it's a day-level field, not entry-level). We read it here purely
    # to populate days[d].daily_report.day_status — used by frontend for Leave/Sick badges.
    old_day_meta = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "employee_id": user_id, "report_date": {"$gte": date_from, "$lt": date_to}},
        {"_id": 0, "report_date": 1, "day_status": 1, "approval_status": 1, "total_hours": 1, "day_entries": 1}
    ).to_list(31)

    for dr in old_day_meta:
        d = dr.get("report_date", "")
        if not d:
            continue
        if d not in days:
            days[d] = {"date": d, "attendance": None, "work_reports": [], "daily_report": None, "total_hours": 0, "reports": [], "normal_hours": 0, "overtime_hours": 0, "report_count": 0}
        # Build project codes from day_entries for daily_report payload (legacy field).
        proj_codes = []
        for entry in dr.get("day_entries", []):
            pid = entry.get("project_id")
            if pid:
                code = proj_code_map.get(pid, "")
                if not code:
                    p = await tenant.projects.find_one({"id": pid}, {"_id": 0, "code": 1})
                    code = p["code"] if p else ""
                if code:
                    proj_codes.append(code)
        days[d]["daily_report"] = {
            "day_status": dr.get("day_status"),
            "approval_status": dr.get("approval_status"),
            "hours": dr.get("total_hours", 0),
            "project_codes": list(set(proj_codes)),
        }
        # Set attendance from daily report's day_status if no attendance_entries record exists.
        # This handles Leave/Sick/Absent which come from day_status, not from report status.
        day_st = dr.get("day_status")
        if not days[d]["attendance"]:
            if day_st == "WORKING":
                days[d]["attendance"] = {"status": "Present", "project_code": ", ".join(set(proj_codes))}
            elif day_st == "LEAVE":
                days[d]["attendance"] = {"status": "Leave", "project_code": ""}
            elif day_st == "SICK":
                days[d]["attendance"] = {"status": "Sick", "project_code": ""}
            elif day_st == "ABSENT_UNEXCUSED":
                days[d]["attendance"] = {"status": "Absent", "project_code": ""}

    result = {
        "month": month,
        "days": sorted(days.values(), key=lambda x: x["date"]),
        "total_present": sum(1 for d in days.values() if d.get("attendance") and d["attendance"].get("status") == "Present"),
        "total_hours": round(sum(d["total_hours"] for d in days.values()), 1),
    }
    return calendar_no_money(result) if view == VIEW_NO_MONEY else result


# ═══════════════════════════════════════════════════════════════════
# WEEKLY PAYROLL + CONTRACT PAYMENTS
# ═══════════════════════════════════════════════════════════════════

from pydantic import BaseModel as PydanticBaseModel
from typing import List as TypingList


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

class WeeklyRunCreate(PydanticBaseModel):
    week_start: str
    week_end: str
    name: Optional[str] = None

class ContractPaymentCreate(PydanticBaseModel):
    worker_name: str
    worker_id: Optional[str] = None
    contract_type: str = "one_time"
    description: str = ""
    total_amount: float
    site_id: Optional[str] = None
    activity_budget_id: Optional[str] = None
    tranches: list = []

class ContractPaymentUpdate(PydanticBaseModel):
    worker_name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None

class PayTrancheRequest(PydanticBaseModel):
    tranche_index: int
    # FIX-PAY-01 (Р97): the "Платен" button asks for the account (Каса/Банка) and the date.
    # Optional in the model so a refused caller still gets 403 (not 422); required in the
    # handler, after the permission check.
    account_id: Optional[str] = None
    date: Optional[str] = None
    notes: Optional[str] = None
    # Р118 (PR 2 / AUDIT-2): the approved second-person request this payment executes
    approval_id: Optional[str] = None


# ── Contract Payments ──────────────────────────────────────────────

#: What the client may give for a NEW tranche (the obligation). Everything else on a
#: tranche (status, paid_*, payment_id, payment_*, account_id, reversal_*) is written by
#: the server only — pay-tranche (FIX-PAY-01) and the two-person reversal (FIX-PAY-02).
TRANCHE_CLIENT_FIELDS = frozenset({"amount", "due_date", "notes", "description"})


def _new_tranche(raw) -> dict:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail={
            "error_code": "TRANCHE_INVALID", "message": "Траншът трябва да е обект"})
    extra = sorted(k for k in raw if k not in TRANCHE_CLIENT_FIELDS)
    if extra:
        raise HTTPException(status_code=422, detail={
            "error_code": "TRANCHE_FIELD_NOT_ALLOWED", "fields": extra,
            "message": "Нов транш има само сума, падеж и бележка — плащането и сторното се "
                       "записват от системата"})
    return {"amount": raw.get("amount"), "due_date": raw.get("due_date"),
            **({"description": raw["description"]} if "description" in raw else {}),
            "paid_date": None, "status": "pending", "paid_by": None,
            "notes": raw.get("notes") or ""}


def _ledger_link_error() -> HTTPException:
    return HTTPException(status_code=409, detail={
        "error_code": "TRANCHE_LEDGER_LINK_MISMATCH",
        "message": "Плащането в регистъра не е на този транш"})


def _require_ledger_link(row: Optional[dict], payment_id: str, idx: int) -> None:
    """AUDIT-2 (Р104): the ledger row a tranche points to must be THIS tranche's own row
    (written by pay-tranche): ``contract_payment_id`` == the contract, ``tranche_index`` ==
    the index — never another contract's tranche nor a finance / other module's payment."""
    if row is None:
        return
    if row.get("contract_payment_id") != payment_id or row.get("tranche_index") != idx:
        raise _ledger_link_error()

@router.post("/contract-payments", status_code=201)
async def create_contract_payment(data: ContractPaymentCreate, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    now = datetime.now(timezone.utc).isoformat()
    tranches = data.tranches
    if not tranches:
        tranches = [{"amount": data.total_amount, "due_date": now[:10], "paid_date": None, "status": "pending", "paid_by": None, "notes": ""}]
    else:
        # PR 2 / AUDIT-2 (Р104, Р97): a new tranche is an obligation only — the client gives
        # what is owed and when; every payment / reversal field is the server's (a forged
        # "paid" tranche with a pending reversal_request must never exist) → 422.
        tranches = [_new_tranche(t) for t in tranches]

    doc = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "worker_name": data.worker_name,
        "worker_id": data.worker_id,
        "contract_type": data.contract_type,
        "description": data.description,
        "total_amount": data.total_amount,
        "site_id": data.site_id,
        "activity_budget_id": data.activity_budget_id,
        "tranches": tranches,
        "status": "active",
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
    }
    await tenant.contract_payments.insert_one(doc)
    # FIX-AUD-02 (CLAUDE.md §2.8/§14, FLOW-040): one canonical AuditEvent after the write.
    # The contract is a payroll obligation (FLOW-028), R1; no worker name in the diff.
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action="contract_payment.created", source_flow="FLOW-028",
        retention_class=RETENTION_R1_CRITICAL_BUSINESS, entity_type="contract_payment",
        entity_id=doc["id"], scope_type="project" if doc["site_id"] else None,
        scope_id=doc["site_id"], effective_role_assignments=[user.get("role") or ""],
        source_channel="api", structured_diff={"after": {
            "worker_id": doc["worker_id"], "contract_type": doc["contract_type"],
            "total_amount": doc["total_amount"], "activity_budget_id": doc["activity_budget_id"],
            "tranche_count": len(tranches), "status": doc["status"]}}))
    return {k: v for k, v in doc.items() if k != "_id"}


@router.get("/contract-payments")
async def list_contract_payments(
    _sec02: dict = Depends(require_finance_read(
        "finance.contract_payment.read", module="M4", resource_type="contract_payment")),  # SEC-02 (R20-1): before any read
    site_id: Optional[str] = None,
    status: Optional[str] = None,
    worker_name: Optional[str] = None,
    user: dict = Depends(require_m4),
):
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    if site_id:
        query["site_id"] = site_id
    if status:
        query["status"] = status
    if worker_name:
        query["worker_name"] = {"$regex": worker_name, "$options": "i"}
    items = await tenant.contract_payments.find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    return {"items": items, "total": len(items)}


@router.get("/contract-payments/{payment_id}")
async def get_contract_payment(payment_id: str, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    doc = await tenant.contract_payments.find_one({"id": payment_id, "org_id": user["org_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Contract payment not found")
    return doc


@router.put("/contract-payments/{payment_id}")
async def update_contract_payment(payment_id: str, data: ContractPaymentUpdate, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    doc = await tenant.contract_payments.find_one({"id": payment_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Not found")
    update = {k: v for k, v in data.model_dump().items() if v is not None}
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await tenant.contract_payments.update_one({"id": payment_id}, {"$set": update})
    return await tenant.contract_payments.find_one({"id": payment_id}, {"_id": 0})


# FIX-PAY-01 (Р97, Krum 16.11.2026): category of the ledger row of a paid contract tranche.
CONTRACT_TRANCHE_CATEGORY = "Договорно плащане"
_TRANCHE_LEDGER_NS = uuid.UUID("5f0a9d43-2b7e-4c1e-9d0b-f1c0a97e0001")


def _tranche_ledger_id(org_id: str, contract_id: str, idx: int, generation: int) -> str:
    """THE ledger row of one payment of one tranche — the same id whatever the key, so two
    requests under different keys can never both write an Outflow for the same tranche
    (``_id`` is unique). ``generation`` is the tranche's ``payment_generation`` (0 until a
    reversal; an approved reversal raises it, FIX-PAY-02/Р104, so the tranche can be paid
    again with a NEW ledger row)."""
    return str(uuid.uuid5(_TRANCHE_LEDGER_NS, "%s\x1f%s\x1f%d\x1f%d" % (
        org_id, contract_id, idx, generation)))


def _valid_iso_date(value) -> Optional[str]:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None
    return value


@router.post("/contract-payments/{payment_id}/pay-tranche")
async def pay_tranche(payment_id: str, data: PayTrancheRequest, user: dict = Depends(require_m4),
                      idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
    """Pay one tranche of a crew/worker contract (FIX-PAY-01, Р97).

    The tranche is an obligation (FLOW-028); the payment is ONE Outflow row in the single
    payment ledger ``finance_payments`` (FLOW-006, CLAUDE.md §2.5/§7). The tranche becomes
    ``paid`` only after that row exists, and points to it (``payment_id``).

      * ``account_id`` (Каса/Банка of THIS tenant) and ``date`` (YYYY-MM-DD) are required
        (422; an unknown/foreign account -> 404), checked before any write;
      * R29: no ``Idempotency-Key`` -> 428, nothing written; the same key + body replays the
        original response; the same key + another body -> 409;
      * a tranche already paid -> 400 "Tranche already paid" (as before);
      * the ledger row id is derived from the tranche (not from the key): a second request
        under another key cannot write a second Outflow for the same tranche.

    Correction: the ledger row carries ``contract_payment_id`` -> its source module is
    ``contract_payment`` (``app.services.payment_state.source_module``), so the generic
    finance reversal refuses it (409 SOURCE_MODULE_REVERSAL_REQUIRED, FG-45) instead of
    leaving a "paid" tranche with a reversed payment. The tranche is reversed here, with two
    people (FIX-PAY-02, Р104: ``.../tranches/{index}/reversal-request`` + ``-approve``).
    """
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    org_id = user["org_id"]

    doc = await tenant.contract_payments.find_one({"id": payment_id, "org_id": org_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Not found")

    tranches = doc.get("tranches", [])
    idx = data.tranche_index
    if idx < 0 or idx >= len(tranches):
        raise HTTPException(status_code=400, detail="Invalid tranche index")

    # Р97: the button asks for the account and the date — both required, nothing defaulted.
    if not isinstance(data.account_id, str) or not data.account_id.strip():
        raise HTTPException(status_code=422, detail={
            "error_code": "PAYMENT_ACCOUNT_REQUIRED",
            "message": "Изберете сметка (Каса/Банка)"})
    pay_date = _valid_iso_date(data.date)
    if pay_date is None:
        raise HTTPException(status_code=422, detail={
            "error_code": "PAYMENT_DATE_INVALID",
            "message": "Въведете дата на плащане (ГГГГ-ММ-ДД)"})
    account = await tenant.financial_accounts.get(data.account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Сметката не е намерена")
    acc_type = (account.get("type") or "").lower()
    method = "Cash" if acc_type in ("cash", "каса") else "BankTransfer"   # as create_advance

    # Р118 (decided: every outgoing payment): above the firm's limit the tranche payment
    # waits for a SECOND person — read-only here, before the key is taken. The approval is
    # bound to the exact request (the body without ``approval_id``) and the tranche amount.
    from fastapi.responses import JSONResponse
    from app.services import payment_core
    ctx = payment_core.PaymentContext(user=user, db=db, tenant=tenant)
    request = {"contract_payment_id": payment_id,
               **{k: v for k, v in data.model_dump().items() if k != "approval_id"}}
    try:
        gate_amount = money_value(tranches[idx].get("amount"), "amount")
    except HTTPException:
        gate_amount = 0.0           # refused below (409 TRANCHE_AMOUNT_INVALID), inside the key
    gate = await payment_core.approval_gate(
        ctx, action=TRANCHE_PAYMENT_ACTION, amount=gate_amount, request=request,
        approval_id=data.approval_id, idempotency_key=idempotency_key)

    mw = await MoneyWrite.begin(user, TRANCHE_PAYMENT_ACTION,
                                idempotency_key, {"contract_payment_id": payment_id,
                                                  **data.model_dump()})
    if mw.replay_id:            # the same request again: the original answer, no new row
        payload = mw.replay_payload()
        if isinstance(payload, dict) and payload.get("approval_required"):
            return JSONResponse(status_code=202, content=payload)
        return payload

    async with mw:
        # Re-read inside the key: the state the write starts from.
        doc = await tenant.contract_payments.find_one({"id": payment_id, "org_id": org_id})
        if not doc:
            raise HTTPException(status_code=404, detail="Not found")
        tranches = doc.get("tranches") or []
        if idx < 0 or idx >= len(tranches):     # AUDIT-2: changed meanwhile → 409, never a 500
            raise HTTPException(status_code=409, detail={
                "error_code": "TRANCHE_STATE_CHANGED",
                "message": "Траншът е променен — заредете отново"})
        tranche = tranches[idx]
        generation = int(tranche.get("payment_generation") or 0)
        ledger_id = _tranche_ledger_id(org_id, payment_id, idx, generation)
        attempt_ref = mw.new_id("contract_tranche_payment")
        # Paid already -> 400, unless it is THIS key's own earlier (interrupted) attempt.
        # A tranche paid before FIX-PAY-01 has no payment_id: it is paid, not re-paid.
        if tranche.get("status") == "paid" and (
                tranche.get("payment_id") != ledger_id
                or tranche.get("payment_attempt_ref") != attempt_ref):
            raise HTTPException(status_code=400, detail="Tranche already paid")
        try:
            amount = money_value(tranche.get("amount"), "amount")
        except HTTPException:
            raise HTTPException(status_code=409, detail={
                "error_code": "TRANCHE_AMOUNT_INVALID",
                "message": "Сумата на транша не е валидна — коригирайте договора"})
        if abs(amount - gate_amount) > 0.005:   # the amount the limit was checked on changed
            raise HTTPException(status_code=409, detail={
                "error_code": "TRANCHE_STATE_CHANGED",
                "message": "Траншът е променен — заредете отново"})

        if gate.must_ask:
            # Р118: ONE pending approval (id derived from the key), nothing else written; the
            # same key replays the 202, on every attempt (also after an interrupted one).
            appr = await payment_core.request_approval(
                ctx, approval_id=mw.new_id("payment_approval"), action=TRANCHE_PAYMENT_ACTION,
                amount=amount, currency=account.get("currency") or "EUR", request=request,
                limit=gate.limit, idempotency_key=idempotency_key.strip(), subject={
                    "type": "contract_tranche_payment", "contract_payment_id": payment_id,
                    "tranche_index": idx, "account_id": account["id"],
                    "project_id": doc.get("site_id"), "worker_id": doc.get("worker_id")})
            mw.result_payload = payment_core.pending_approval_response(appr)
        else:
            await _write_tranche_payment(mw, ctx, tenant, user, doc, tranche, idx, account,
                                         method, pay_date, amount, data, payment_id,
                                         ledger_id, attempt_ref, gate.approval_id,
                                         idempotency_key.strip())
    if isinstance(mw.result_payload, dict) and mw.result_payload.get("approval_required"):
        return JSONResponse(status_code=202, content=mw.result_payload)
    return mw.result_payload


TRANCHE_PAYMENT_ACTION = "finance.contract_tranche_payment.create"
EVENT_TRANCHE_PAID = "finance.contract_tranche.paid"
EVENT_TRANCHE_REVERSAL_REQUESTED = "finance.contract_tranche_reversal.requested"
EVENT_TRANCHE_REVERSAL_APPROVED = "finance.contract_tranche_reversal.approved"
EVENT_TRANCHE_REVERSAL_REJECTED = "finance.contract_tranche_reversal.rejected"


async def _tranche_event(user: dict, tenant: TenantData, action: str, entity_type: str,
                         entity_id: str, reason: Optional[str], diff: dict, key: Optional[str],
                         project_id: Optional[str], approval_id: Optional[str] = None) -> None:
    """AUDIT-2 (CLAUDE §2.8, D-08): the canonical W0-04 AuditEvent of a tranche action, in
    the tenant's chain, once per entity (an interrupted retry never records a second one)."""
    from app.services import payment_core
    ctx = payment_core.PaymentContext(user=user, db=db, tenant=tenant)
    scope = {"scope_type": "project", "scope_id": project_id} if project_id else {}
    if approval_id:
        scope["approval_id"] = approval_id
    await payment_core.record_event_once(ctx, action, entity_type, entity_id, reason, diff,
                                         key, **scope)


async def _write_tranche_payment(mw, ctx, tenant, user, doc, tranche, idx, account, method,
                                 pay_date, amount, data, payment_id, ledger_id, attempt_ref,
                                 approval_id, key):
    """The writes of one tranche payment (FIX-PAY-01), each once per Idempotency-Key:
    the approval used (Р118, if any) → ONE ledger Outflow → the tranche paid → audit."""
    from app.services import payment_core
    org_id = user["org_id"]
    now = datetime.now(timezone.utc).isoformat()
    if approval_id:             # Р118: the approval becomes "used" by THIS key, once
        await payment_core.use_approval(ctx, approval_id, key)
    worker = doc.get("worker_name") or "Работник"
    ledger_row = {
        "id": ledger_id, "org_id": org_id, "direction": "Outflow", "amount": amount,
        "currency": account.get("currency") or "EUR", "date": pay_date, "method": method,
        "account_id": account["id"], "counterparty_name": worker,
        "reference": "Транш %d" % (idx + 1),
        "note": "%s · %s · транш %d" % (CONTRACT_TRANCHE_CATEGORY, worker, idx + 1),
        "category": CONTRACT_TRANCHE_CATEGORY,
        "contract_payment_id": payment_id, "tranche_index": idx,
        "payment_attempt_ref": attempt_ref,
        "project_id": doc.get("site_id"), "user_id": doc.get("worker_id"),
        "created_by": user["id"], "created_at": now, "updated_at": now,
    }
    if approval_id:
        ledger_row["approval_id"] = approval_id
    ledger_row = {k: v for k, v in ledger_row.items()
                  if not (k in ("project_id", "user_id") and v is None)}

    async def _held_by_another() -> bool:
        existing = await tenant.finance_payments.get(ledger_id, {"_id": 0})
        return bool(existing) and existing.get("payment_attempt_ref") != attempt_ref

    def _in_progress() -> HTTPException:
        return HTTPException(status_code=409, detail={
            "error_code": "TRANCHE_PAYMENT_IN_PROGRESS",
            "message": "Траншът вече се плаща от друга заявка"})

    # RC90 WP-04 (Р117): the ledger row is written by the Payment Core (``insert_once`` on the
    # tranche's deterministic id — the same row as before, + one canonical AuditEvent). A row
    # already there from ANOTHER request (another key) → 409; this key's own earlier attempt
    # → resume.
    if await _held_by_another():
        if approval_id:             # nothing moved for THIS request: the approval back
            await payment_core.release_approval(ctx, approval_id, key)
        raise _in_progress()
    fixed = ("id", "org_id", "direction", "amount", "currency", "date", "method", "account_id",
             "counterparty_name", "reference", "note", "created_at", "updated_at")
    await payment_core.record_payment(
        ctx, direction="Outflow", amount=amount, currency=ledger_row["currency"], date=pay_date,
        method=method, account_id=account["id"], counterparty_name=worker,
        reference=ledger_row["reference"], note=ledger_row["note"],
        extra={k: v for k, v in ledger_row.items() if k not in fixed},
        payment_id=ledger_id, idempotency_key=key, source="contract_tranche",
        source_ref={"contract_payment_id": payment_id, "tranche_index": idx},
        insert_once=True, now=now, approval_id=approval_id)
    if await _held_by_another():    # a concurrent request of another key won the insert
        if approval_id:
            await payment_core.release_approval(ctx, approval_id, key)
        raise _in_progress()

    # Only now, after the ledger row: the tranche is paid and points to it.
    p = "tranches.%d." % idx
    await tenant.contract_payments.update_one(
        {"id": payment_id, "org_id": org_id, p + "status": {"$ne": "paid"}},
        {"$set": {p + "status": "paid", p + "paid_date": pay_date, p + "paid_by": user["id"],
                  p + "notes": data.notes or tranche.get("notes", ""),
                  p + "payment_id": ledger_id, p + "payment_attempt_ref": attempt_ref,
                  p + "account_id": account["id"], p + "paid_at": now,
                  "status": "active", "updated_at": now}})
    # All tranches paid -> completed (one conditional write; the last payer sees it).
    await tenant.contract_payments.update_one(
        {"id": payment_id, "org_id": org_id,
         "tranches": {"$not": {"$elemMatch": {"status": {"$ne": "paid"}}}}},
        {"$set": {"status": "completed", "updated_at": now}})

    await mw.step("audit", lambda: log_audit(
        org_id, user["id"], user.get("email", ""), "contract_tranche_paid", "payment",
        ledger_id, {"amount": amount, "contract_payment_id": payment_id,
                    "tranche_index": idx, "account_id": account["id"], "date": pay_date},
        entry_id=mw.new_id("audit_contract_tranche_payment")))
    # AUDIT-2 (D-08): the canonical AuditEvent of the payment, once per ledger row
    await _tranche_event(user, tenant, EVENT_TRANCHE_PAID, "finance.payment", ledger_id,
                         None, {"after": {"status": "paid", "amount": amount,
                                          "direction": "Outflow", "account_id": account["id"],
                                          "date": pay_date},
                                "contract_payment_id": payment_id, "tranche_index": idx},
                         key, doc.get("site_id"), approval_id)
    result = await tenant.contract_payments.find_one({"id": payment_id}, {"_id": 0})
    result.update(payment_core.warnings_of(ctx))            # Р205, Р206: in the answer only
    mw.result_payload = result
    return result


# ── FIX-PAY-02 (Р104, Krum 16.11.2026): reversal of a paid tranche, with two people ────
#
# "An Accountant, Admin or Owner requests the reversal with a reason. It takes effect only
# when ANOTHER person from these roles approves it (like R81). The reversal returns the
# money to the account via a reverse entry in the payment register (FLOW-006) and returns
# the tranche to 'pending', no deletion, with history. While waiting for approval the
# tranche stays paid."
#
# State on the tranche (the contract document is the source of truth of the obligation):
#   * ``reversal_request`` — the ONE open request {id, status, reason, requested_by,
#     requested_at, payment_id, payment_generation}; ``status`` is "pending", then
#     "approving" once an approver has claimed it (a reject can no longer win from there);
#   * ``reversal_history[]`` — every decided request (approved / rejected), never removed;
#   * ``payment_history[]`` — every reversed payment of the tranche (its ledger row id, the
#     reversal row id, account, date, who paid / requested / approved, the reason).
# The ledger side is THE Payment Core reversal (payment_core.reverse_payment with
# owner_module="contract_payment", Р117): the Outflow is marked
# ``reversed`` and kept, one ``reversal`` Inflow row is written — nothing is deleted.
REVERSAL_PENDING, REVERSAL_APPROVING = "pending", "approving"


class TrancheReversalRequest(PydanticBaseModel):
    reason: Optional[str] = None


class TrancheReversalDecision(PydanticBaseModel):
    # the exact request being decided (an approval points to an exact version, CLAUDE.md §8)
    request_id: Optional[str] = None
    reason: Optional[str] = None


def _reversal_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message})


def _not_open() -> HTTPException:
    return _reversal_error(409, "REVERSAL_REQUEST_NOT_OPEN",
                           "Няма такава чакаща заявка за сторно на този транш")


async def _load_tranche(tenant: TenantData, org_id: str, payment_id: str, idx: int):
    doc = await tenant.contract_payments.find_one({"id": payment_id, "org_id": org_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Not found")
    tranches = doc.get("tranches") or []
    if idx < 0 or idx >= len(tranches):
        raise HTTPException(status_code=400, detail="Invalid tranche index")
    return doc, tranches[idx]


def _reason_text(raw, required: bool) -> str:
    from app.services.money_amount import check_reason
    reason = raw.strip() if isinstance(raw, str) else ""
    if required and not reason:
        raise _reversal_error(400, "REASON_REQUIRED", "Посочете причина за сторното")
    if reason:
        check_reason(reason)            # as the finance reversal: ≤ 500 chars, no control chars
    return reason


def _decided(tranche: dict, request_id: str) -> Optional[dict]:
    return next((h for h in tranche.get("reversal_history") or [] if h.get("id") == request_id),
                None)


@router.post("/contract-payments/{payment_id}/tranches/{idx}/reversal-request")
async def request_tranche_reversal(payment_id: str, idx: int, data: TrancheReversalRequest,
                                   user: dict = Depends(require_m4),
                                   idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
    """Step 1 of Р104: request the reversal of a PAID tranche. Nothing changes in money: the
    tranche stays paid and its ledger row active until another person approves.

    403 for a role outside Accountant/Admin/Owner; 400 REASON_REQUIRED; 409 TRANCHE_NOT_PAID,
    409 TRANCHE_PAID_WITHOUT_LEDGER_PAYMENT (paid before FIX-PAY-01, no ledger row — no
    backfill), 409 REVERSAL_REQUEST_ALREADY_OPEN (one open request per tranche) — all before
    any write; 428 without an Idempotency-Key (R29)."""
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    org_id = user["org_id"]
    _, tranche = await _load_tranche(tenant, org_id, payment_id, idx)
    reason = _reason_text(data.reason, required=True)
    if tranche.get("status") != "paid":
        raise _reversal_error(409, "TRANCHE_NOT_PAID", "Траншът не е платен — няма какво да се сторнира")
    ledger_id = tranche.get("payment_id")
    if not ledger_id:
        raise _reversal_error(409, "TRANCHE_PAID_WITHOUT_LEDGER_PAYMENT",
                              "Траншът е платен преди регистъра на плащанията — няма плащане за сторниране")
    row = await tenant.finance_payments.get(ledger_id, {"_id": 0})
    _require_ledger_link(row, payment_id, idx)
    if not row or row.get("status") in ("reversed", "reversal"):
        raise _reversal_error(409, "TRANCHE_LEDGER_PAYMENT_NOT_ACTIVE",
                              "Плащането на транша не е активно в регистъра")

    mw = await MoneyWrite.begin(user, "finance.contract_tranche_reversal.request", idempotency_key,
                                {"contract_payment_id": payment_id, "tranche_index": idx,
                                 "reason": reason})
    if mw.replay_id:
        return mw.replay_payload()
    async with mw:
        request_id = mw.new_id("tranche_reversal_request")
        open_id = (tranche.get("reversal_request") or {}).get("id")
        if open_id and open_id != request_id:      # another request is open (not this key's)
            raise _reversal_error(409, "REVERSAL_REQUEST_ALREADY_OPEN",
                                  "Вече има чакаща заявка за сторно на този транш")
        now = datetime.now(timezone.utc).isoformat()
        p = "tranches.%d." % idx
        request = {"id": request_id, "status": REVERSAL_PENDING, "reason": reason,
                   "requested_by": user["id"], "requested_by_email": user.get("email", ""),
                   "requested_at": now, "payment_id": ledger_id,
                   "payment_generation": int(tranche.get("payment_generation") or 0)}
        # ONE open request per tranche: one conditional write on the contract document.
        # NB: not ``{p + "reversal_request": None}`` — on a real MongoDB a null match on an
        # array path ("tranches.0.x") also matches through the elements' missing field "0",
        # i.e. always. "No object there" has no such hole.
        won = await tenant.contract_payments.update_one(
            {"id": payment_id, "org_id": org_id, p + "status": "paid",
             p + "payment_id": ledger_id,
             p + "reversal_request": {"$not": {"$type": "object"}}},
            {"$set": {p + "reversal_request": request, "updated_at": now}})
        if won.modified_count != 1:
            _, current = await _load_tranche(tenant, org_id, payment_id, idx)
            if (current.get("reversal_request") or {}).get("id") != request_id:
                raise _reversal_error(409, "REVERSAL_REQUEST_ALREADY_OPEN",
                                      "Вече има чакаща заявка за сторно на този транш")
            # else: this key's own earlier (interrupted) attempt wrote it — resume
        await mw.step("audit", lambda: log_audit(
            org_id, user["id"], user.get("email", ""), "contract_tranche_reversal_requested",
            "contract_payment", payment_id,
            {"tranche_index": idx, "request_id": request_id, "payment_id": ledger_id,
             "reason": reason}, entry_id=mw.new_id("audit_tranche_reversal_request")))
        result = await tenant.contract_payments.find_one({"id": payment_id}, {"_id": 0})
        # AUDIT-2 (D-08): the canonical AuditEvent of the request, once per request
        await _tranche_event(user, tenant, EVENT_TRANCHE_REVERSAL_REQUESTED,
                             "contract_tranche_reversal_request", request_id, reason, {
                                 "after": {"status": REVERSAL_PENDING},
                                 "contract_payment_id": payment_id, "tranche_index": idx,
                                 "payment_id": ledger_id}, mw.key, result.get("site_id"))
        mw.result_payload = result
    return result


async def _decision_prechecks(tenant: TenantData, user: dict, payment_id: str, idx: int,
                              data: TrancheReversalDecision):
    """Shared by approve / reject (read-only): role, contract, the exact request, a SECOND
    person. Returns the request id."""
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    _, tranche = await _load_tranche(tenant, user["org_id"], payment_id, idx)
    request_id = data.request_id.strip() if isinstance(data.request_id, str) else ""
    if not request_id:
        raise _reversal_error(422, "REVERSAL_REQUEST_ID_REQUIRED", "Липсва заявката за сторно")
    req = tranche.get("reversal_request") or {}
    if req.get("id") != request_id:
        req = _decided(tranche, request_id)
        if req is None:
            raise _not_open()
    else:
        # AUDIT-2 (Р104): an open request decides only THIS tranche's own ledger row
        ledger_id = req.get("payment_id")
        if not ledger_id or ledger_id != tranche.get("payment_id"):
            raise _ledger_link_error()
        row = await tenant.finance_payments.get(ledger_id, {"_id": 0})
        if row is None:
            raise _ledger_link_error()
        _require_ledger_link(row, payment_id, idx)
    if req.get("requested_by") == user["id"]:
        # Р104 (like R81): the requester never decides his own reversal
        raise _reversal_error(403, "REVERSAL_SECOND_PERSON_REQUIRED",
                              "Сторното се одобрява или отказва от друг човек (Счетоводител, Админ или Собственик)")
    return request_id


@router.post("/contract-payments/{payment_id}/tranches/{idx}/reversal-approve")
async def approve_tranche_reversal(payment_id: str, idx: int, data: TrancheReversalDecision,
                                   user: dict = Depends(require_m4),
                                   idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
    """Step 2 of Р104: a SECOND person approves — in one MoneyWrite the ledger Outflow is
    reversed (PAY-01: original ``reversed``, a reversal row, nothing deleted), the tranche is
    back to ``pending`` with its payment in ``payment_history`` and ``payment_generation``+1
    (so it can be paid again with a new ledger row), the contract ``active`` again.

    Order: claim the request (pending → approving) → ledger reversal → tranche → audit. An
    interrupted approval resumes from "approving"; every step is idempotent (deterministic
    reversal row id, conditional writes, the audit once per key)."""
    # PR 2 (Р117): THE reversal of the Payment Core, by the owning module's name — one
    # reversal mechanism for every flow (as the subcontractor module since П2 step 2).
    from app.services import payment_core
    tenant = _tenant(user)
    org_id = user["org_id"]
    request_id = await _decision_prechecks(tenant, user, payment_id, idx, data)
    note = _reason_text(data.reason, required=False)
    mw = await MoneyWrite.begin(user, "finance.contract_tranche_reversal.approve", idempotency_key,
                                {"contract_payment_id": payment_id, "tranche_index": idx,
                                 "request_id": request_id, "reason": note})
    if mw.replay_id:
        return mw.replay_payload()
    async with mw:
        decision_ref = mw.new_id("tranche_reversal_decision")
        now = datetime.now(timezone.utc).isoformat()
        p = "tranches.%d." % idx
        _, tranche = await _load_tranche(tenant, org_id, payment_id, idx)
        decided = _decided(tranche, request_id)
        if decided is not None and decided.get("decision_ref") != decision_ref:
            raise _not_open()           # decided already — by another request / person
        if decided is None:
            # 1. claim: pending → approving. From here a reject cannot win; an interrupted
            #    approval (any approver) resumes from "approving".
            await tenant.contract_payments.update_one(
                {"id": payment_id, "org_id": org_id, p + "reversal_request.id": request_id,
                 p + "reversal_request.status": REVERSAL_PENDING},
                {"$set": {p + "reversal_request.status": REVERSAL_APPROVING,
                          p + "reversal_request.approving_by": user["id"],
                          p + "reversal_request.approving_at": now, "updated_at": now}})
            _, tranche = await _load_tranche(tenant, org_id, payment_id, idx)
            req = tranche.get("reversal_request") or {}
            if req.get("id") != request_id or req.get("status") != REVERSAL_APPROVING:
                raise _not_open()
            ledger_id = req["payment_id"]
            if tranche.get("payment_id") != ledger_id or tranche.get("status") != "paid":
                raise _reversal_error(409, "TRANCHE_STATE_CHANGED",
                                      "Траншът е променен — заредете отново")
            reason = req.get("reason") or ""

            # 2. the ledger: THE PAY-01 reversal of the tranche's Outflow (kept, not deleted)
            ctx = payment_core.PaymentContext(user=user, db=db, tenant=tenant)
            async with payment_core.payment_lock(tenant, ledger_id):
                linked = await tenant.finance_payments.get(ledger_id, {"_id": 0})
                if linked is None:
                    raise _ledger_link_error()
                _require_ledger_link(linked, payment_id, idx)
                done = await payment_core.reverse_payment(ctx, ledger_id, reason, mw.key,
                                                          owner_module="contract_payment")
                original = await tenant.finance_payments.get(ledger_id, {"_id": 0})
                if done is None:
                    if not original or original.get("status") != "reversed":
                        raise _reversal_error(409, "TRANCHE_LEDGER_PAYMENT_NOT_ACTIVE",
                                              "Плащането на транша не е активно в регистъра")
                    await payment_core.repair_reversal(ctx, original, mw.key)  # interrupted
            reversal_id = original.get("reversed_by_payment_id")

            # 3. the tranche: pending again, its payment into the history (after the ledger)
            generation = int(tranche.get("payment_generation") or 0)
            history = {
                "payment_id": ledger_id, "reversal_payment_id": reversal_id,
                "payment_generation": generation, "amount": original.get("amount"),
                "account_id": tranche.get("account_id"), "paid_date": tranche.get("paid_date"),
                "paid_by": tranche.get("paid_by"), "paid_at": tranche.get("paid_at"),
                "reversal_request_id": request_id, "reason": reason,
                "requested_by": req.get("requested_by"), "approved_by": user["id"],
                "reversed_at": now,
            }
            decided = {**{k: v for k, v in req.items() if not k.startswith("approving_")},
                       "status": "approved", "decided_by": user["id"], "decided_at": now,
                       "decision_reason": note or None, "decision_ref": decision_ref,
                       "reversal_payment_id": reversal_id}
            await tenant.contract_payments.update_one(
                {"id": payment_id, "org_id": org_id, p + "reversal_request.id": request_id,
                 p + "reversal_request.status": REVERSAL_APPROVING, p + "payment_id": ledger_id},
                {"$set": {p + "status": "pending", p + "payment_id": None, p + "paid_date": None,
                          p + "paid_by": None, p + "paid_at": None, p + "account_id": None,
                          p + "payment_attempt_ref": None, p + "reversal_request": None,
                          p + "payment_generation": generation + 1, "updated_at": now},
                 "$push": {p + "payment_history": history, p + "reversal_history": decided}})
        # a completed contract has an open tranche again
        await tenant.contract_payments.update_one(
            {"id": payment_id, "org_id": org_id, "status": "completed"},
            {"$set": {"status": "active", "updated_at": now}})
        await mw.step("audit", lambda: log_audit(
            org_id, user["id"], user.get("email", ""), "contract_tranche_reversed",
            "contract_payment", payment_id,
            {"tranche_index": idx, "request_id": request_id, "payment_id": decided.get("payment_id"),
             "reversal_payment_id": decided.get("reversal_payment_id"),
             "requested_by": decided.get("requested_by"), "reason": decided.get("reason")},
            entry_id=mw.new_id("audit_tranche_reversal_approve")))
        result = await tenant.contract_payments.find_one({"id": payment_id}, {"_id": 0})
        # AUDIT-2 (D-08): the canonical AuditEvent of the decision (the ledger reversal
        # itself has its own, finance.payment.reversed, from the Payment Core)
        await _tranche_event(user, tenant, EVENT_TRANCHE_REVERSAL_APPROVED,
                             "contract_tranche_reversal_request", request_id,
                             decided.get("reason"), {
                                 "before": {"status": REVERSAL_PENDING},
                                 "after": {"status": "approved"},
                                 "contract_payment_id": payment_id, "tranche_index": idx,
                                 "requested_by": decided.get("requested_by"),
                                 "payment_id": decided.get("payment_id"),
                                 "reversal_payment_id": decided.get("reversal_payment_id")},
                             mw.key, result.get("site_id"))
        mw.result_payload = result
    return result


@router.post("/contract-payments/{payment_id}/tranches/{idx}/reversal-reject")
async def reject_tranche_reversal(payment_id: str, idx: int, data: TrancheReversalDecision,
                                  user: dict = Depends(require_m4),
                                  idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
    """A SECOND person rejects: the request is closed (into ``reversal_history``), nothing
    else changes — the tranche stays paid, the ledger row active."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    request_id = await _decision_prechecks(tenant, user, payment_id, idx, data)
    note = _reason_text(data.reason, required=False)
    mw = await MoneyWrite.begin(user, "finance.contract_tranche_reversal.reject", idempotency_key,
                                {"contract_payment_id": payment_id, "tranche_index": idx,
                                 "request_id": request_id, "reason": note})
    if mw.replay_id:
        return mw.replay_payload()
    async with mw:
        decision_ref = mw.new_id("tranche_reversal_decision")
        now = datetime.now(timezone.utc).isoformat()
        p = "tranches.%d." % idx
        _, tranche = await _load_tranche(tenant, org_id, payment_id, idx)
        decided = _decided(tranche, request_id)
        if decided is not None and decided.get("decision_ref") != decision_ref:
            raise _not_open()
        if decided is None:
            req = tranche.get("reversal_request") or {}
            if req.get("id") != request_id or req.get("status") != REVERSAL_PENDING:
                raise _not_open()       # an approver claimed it first
            decided = {**req, "status": "rejected", "decided_by": user["id"],
                       "decided_at": now, "decision_reason": note or None,
                       "decision_ref": decision_ref}
            won = await tenant.contract_payments.update_one(
                {"id": payment_id, "org_id": org_id, p + "reversal_request.id": request_id,
                 p + "reversal_request.status": REVERSAL_PENDING},
                {"$set": {p + "reversal_request": None, "updated_at": now},
                 "$push": {p + "reversal_history": decided}})
            if won.modified_count != 1:
                raise _not_open()
        await mw.step("audit", lambda: log_audit(
            org_id, user["id"], user.get("email", ""), "contract_tranche_reversal_rejected",
            "contract_payment", payment_id,
            {"tranche_index": idx, "request_id": request_id,
             "requested_by": decided.get("requested_by"), "reason": note},
            entry_id=mw.new_id("audit_tranche_reversal_reject")))
        result = await tenant.contract_payments.find_one({"id": payment_id}, {"_id": 0})
        # AUDIT-2 (D-08): the canonical AuditEvent of the decision, once per request
        await _tranche_event(user, tenant, EVENT_TRANCHE_REVERSAL_REJECTED,
                             "contract_tranche_reversal_request", request_id, note or None, {
                                 "before": {"status": REVERSAL_PENDING},
                                 "after": {"status": "rejected"},
                                 "contract_payment_id": payment_id, "tranche_index": idx,
                                 "requested_by": decided.get("requested_by")},
                             mw.key, result.get("site_id"))
        mw.result_payload = result
    return result


@router.delete("/contract-payments/{payment_id}")
async def delete_contract_payment(payment_id: str, user: dict = Depends(require_m4)):
    tenant = _tenant(user)
    if not payroll_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    doc = await tenant.contract_payments.find_one({"id": payment_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Not found")
    if any(t["status"] == "paid" for t in doc.get("tranches", [])):
        raise HTTPException(status_code=400, detail="Cannot delete: has paid tranches")
    # FIX-PAY-02 (Р104): a reversed payment is history in the ledger — the contract it
    # belongs to is kept (CLAUDE.md §2.9: no hard delete of financial records).
    if any(t.get("payment_history") or t.get("reversal_request") for t in doc.get("tranches", [])):
        raise HTTPException(status_code=400, detail="Cannot delete: has payment history")
    await tenant.contract_payments.delete_one({"id": payment_id})
    return {"ok": True}
