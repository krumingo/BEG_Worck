"""
RC90 WP-15 — FLOW-033 „Качество на данните“ (/data-quality): the problems of the records
with assign / ignore with a reason / resolve. Logic: ``app/services/data_quality.py``.

GET writes nothing. Every action needs an ``Idempotency-Key`` (428) and writes one
AuditEvent in the same transaction. No amount is ever returned.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict

from app.db import db
from app.deps.auth import get_current_user
from app.services import data_quality as dq
from app.services.project_lifecycle import require_key
from app.tenancy.data_access import TenantData

router = APIRouter(tags=["Data Quality"])


def _tenant(user: dict) -> TenantData:
    return TenantData.for_user(db, user)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssignBody(_Body):
    assigned_to: str
    due_at: Optional[str] = None
    status: Optional[str] = None
    note: Optional[str] = None


class IgnoreBody(_Body):
    reason: Optional[str] = None
    until: Optional[str] = None


class ResolveBody(_Body):
    note: Optional[str] = None


class ReopenBody(_Body):
    reason: Optional[str] = None


@router.get("/dq/issues")
async def list_issues(include_closed: bool = False, user: dict = Depends(get_current_user)):
    """Owner and Admin: every problem. Anyone else: only what is assigned to them, else 403."""
    return await dq.listing(_tenant(user), user, include_closed=include_closed)


@router.get("/dq/assignees")
async def list_assignees(user: dict = Depends(get_current_user)):
    """Active users of the firm for „Възложи“ — name and role only, for Owner / Admin."""
    dq.require_office(user)
    rows = await _tenant(user).users.find(
        {"is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "role": 1}).to_list(1000)
    out = [{"id": r["id"], "role": r.get("role"),
            "name": " ".join(x for x in (r.get("first_name"), r.get("last_name")) if x) or r["id"]}
           for r in rows]
    return {"items": sorted(out, key=lambda r: r["name"].casefold())}


@router.post("/dq/issues/{issue_id}/assign")
async def assign_issue(issue_id: str, data: AssignBody, user: dict = Depends(get_current_user),
                       idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    dq.require_office(user)
    return await dq.assign(_tenant(user), user, issue_id, require_key(idempotency_key),
                           **data.model_dump())


@router.post("/dq/issues/{issue_id}/ignore")
async def ignore_issue(issue_id: str, data: IgnoreBody, user: dict = Depends(get_current_user),
                       idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„Игнорирай“ — without a reason → 400 ``REASON_REQUIRED``."""
    dq.require_office(user)
    return await dq.ignore(_tenant(user), user, issue_id, require_key(idempotency_key),
                           **data.model_dump())


@router.post("/dq/issues/{issue_id}/resolve")
async def resolve_issue(issue_id: str, data: ResolveBody, user: dict = Depends(get_current_user),
                        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„Решено“ — 409 while the source record still has the problem."""
    return await dq.resolve(_tenant(user), user, issue_id, require_key(idempotency_key),
                            **data.model_dump())


@router.post("/dq/issues/{issue_id}/reopen")
async def reopen_issue(issue_id: str, data: ReopenBody, user: dict = Depends(get_current_user),
                       idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Take back an „Игнорирано“."""
    dq.require_office(user)
    return await dq.reopen(_tenant(user), user, issue_id, require_key(idempotency_key),
                           **data.model_dump())
