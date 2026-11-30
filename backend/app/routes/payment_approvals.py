"""
П2 step 2 — the firm's payment approval limit and the second person's answer (Р118, Р119).

Canon: CLAUDE.md §8 (Approval → exact version + evidence), §14 (permission, tenant,
idempotency, AuditEvent); FLOW-006; decisions Р118 / Р119 (28.11.2026) and
FIXES_2026-11-16 Q2 (only Owner and Admin set or switch off the limit — the Accountant
pays and must not switch off the control over themselves).

  GET  /settings/payment-approval-limit       finance roles read the limit (R20-1)
  PUT  /settings/payment-approval-limit       Owner/Admin: {limit: number | null, reason}
  GET  /payment-approvals                     finance roles: the approvals (?status=pending)
  POST /payment-approvals/{id}/approve        Owner/Admin/Accountant, never the requester
  POST /payment-approvals/{id}/reject         Owner/Admin/Accountant, reason required

Every write needs an Idempotency-Key (R29) and records a canonical AuditEvent (D-08) in
the Payment Core. Approving moves no money: the requester sends the same request again
with ``approval_id`` and the payment / reversal is then executed by its own route.
No screen yet (FIXES_2026-11-16 Q5: a separate step before live testing).
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException

from app.db import db
from app.deps.modules import require_m5
from app.permissions.money_input import MoneyWrite, money_value
from app.permissions.money_write import (OWNER_ADMIN_ROLES, require_finance_read,
                                         require_money_write)
from app.services import payment_core
from app.tenancy.data_access import TenantData

router = APIRouter(tags=["Payment approvals"])

LIMIT_READ = "finance.payment_approval_limit.read"
LIMIT_UPDATE = "finance.payment_approval_limit.update"
APPROVAL_READ = "finance.payment_approval.read"
APPROVAL_APPROVE = "finance.payment_approval.approve"
APPROVAL_REJECT = "finance.payment_approval_reject.execute"
_STATUSES = (payment_core.APPROVAL_PENDING, payment_core.APPROVAL_APPROVED,
             payment_core.APPROVAL_REJECTED, payment_core.APPROVAL_USED)


def _ctx(user: dict) -> payment_core.PaymentContext:
    return payment_core.PaymentContext(user=user, db=db, tenant=TenantData.for_user(db, user))


def _reason(value, required: bool) -> str:
    """The PAY-01 rule for reasons: text ≤ 500, no control / invisible characters → 422."""
    from app.routes.subcontractors import _reason as check
    return check(value, required=required)


@router.get("/settings/payment-approval-limit")
async def get_payment_approval_limit(
    _sec02: dict = Depends(require_finance_read(LIMIT_READ, module="M5",
                                                resource_type="payment_approval_limit")),
    user: dict = Depends(require_m5),
):
    limit = await payment_core.approval_limit(TenantData.for_user(db, user))
    return {"limit": limit, "enabled": limit is not None}


@router.put("/settings/payment-approval-limit")
async def set_payment_approval_limit(
    data: dict,
    _sec01: dict = Depends(require_money_write(LIMIT_UPDATE, module="M5",
                                               resource_type="payment_approval_limit",
                                               roles=OWNER_ADMIN_ROLES)),
    user: dict = Depends(require_m5),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Body: ``limit`` — a finite number > 0 (the amount above which a payment waits for a
    second person) or ``null`` (off, the default); ``reason`` — required. 422 before any
    write on a bad value; an unchanged value writes nothing."""
    if not isinstance(data, dict) or "limit" not in data:
        raise HTTPException(status_code=422, detail={
            "error_code": "LIMIT_REQUIRED", "message": "Посочете лимит (сума) или null за изключване"})
    raw = data.get("limit")
    limit = None if raw is None else round(money_value(raw, "limit"), 2)
    reason = _reason(data.get("reason"), required=True)
    mw = await MoneyWrite.begin(user, LIMIT_UPDATE, idempotency_key, data)
    if mw.replay_id:
        return mw.replay_payload()
    async with mw:
        mw.result_payload = await payment_core.set_approval_limit(
            _ctx(user), limit, reason, idempotency_key.strip())
    return mw.result_payload


@router.get("/payment-approvals")
async def list_payment_approvals(
    status: Optional[str] = None,
    _sec02: dict = Depends(require_finance_read(APPROVAL_READ, module="M5",
                                                resource_type="payment_approval")),
    user: dict = Depends(require_m5),
):
    flt = {}
    if status is not None:
        if status not in _STATUSES:
            raise HTTPException(status_code=422, detail={
                "error_code": "STATUS_INVALID", "message": "Непознат статус"})
        flt["status"] = status
    tenant = TenantData.for_user(db, user)
    return await tenant.payment_approvals.find(flt, {"_id": 0}).sort(
        "requested_at", -1).to_list(200)


async def _decide(user: dict, approval_id: str, data: dict, idempotency_key: Optional[str], *,
                  approve: bool, action: str):
    reason = _reason((data or {}).get("reason"), required=not approve)
    mw = await MoneyWrite.begin(user, action, idempotency_key,
                                {**(data or {}), "approval_id": approval_id})
    tenant = TenantData.for_user(db, user)
    if mw.replay_id:
        return await tenant.payment_approvals.find_one({"id": mw.replay_id}, {"_id": 0})
    async with mw:
        await payment_core.decide_approval(_ctx(user), approval_id, approve=approve,
                                           reason=reason, idempotency_key=idempotency_key.strip())
        mw.result_id = approval_id
    return await tenant.payment_approvals.find_one({"id": approval_id}, {"_id": 0})


@router.post("/payment-approvals/{approval_id}/approve")
async def approve_payment(
    approval_id: str,
    data: Optional[dict] = None,
    _sec01: dict = Depends(require_money_write(APPROVAL_APPROVE, module="M5",
                                               resource_type="payment_approval")),
    user: dict = Depends(require_m5),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """The second person approves (never the requester → 409 APPROVAL_SAME_PERSON). Moves
    no money; the requester then sends the same request with ``approval_id``."""
    return await _decide(user, approval_id, data or {}, idempotency_key, approve=True,
                         action=APPROVAL_APPROVE)


@router.post("/payment-approvals/{approval_id}/reject")
async def reject_payment(
    approval_id: str,
    data: Optional[dict] = None,
    _sec01: dict = Depends(require_money_write(APPROVAL_REJECT, module="M5",
                                               resource_type="payment_approval")),
    user: dict = Depends(require_m5),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Reject a pending approval (reason required). The request it stood for is never paid."""
    return await _decide(user, approval_id, data or {}, idempotency_key, approve=False,
                         action=APPROVAL_REJECT)
