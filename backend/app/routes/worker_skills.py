"""
Р171 (FLOW-048 §5) — routes of „Умения“ (worker skills with a level in %) and of the skills
catalog „Типове работа“.

Rights (the legacy role model production runs in; the same answer in every mode):

* read a worker's skills, suggestion and history — whoever may read the employee card
  (``require_m4`` + ``people_view``: Owner / Admin / Accountant, the SiteManager (no money —
  skills carry none), and the worker himself);
* read the catalog — every user of the tenant with module M4;
* change a worker's skills and the catalog — Owner / Admin only (FLOW-048 §5: the Skill Matrix
  is approved and changed by hand by Krum). The suggestion never writes.

Every write needs an ``Idempotency-Key`` (none → 428) and runs in one transaction with its
history row and canonical AuditEvent (``project_lifecycle.keyed_transaction``). The tenant is
the session's (``TenantData.for_user``); a worker or type of another tenant is never found (404).
There is no delete route: removal is ``active: false``.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, Request
from pymongo.errors import DuplicateKeyError, OperationFailure

from app.db import db
from app.deps.modules import require_m4
from app.permissions.people_read import people_view
from app.services import project_lifecycle as lifecycle
from app.services import worker_skills as svc
from app.tenancy.data_access import TenantData

router = APIRouter(tags=["Worker Skills"])

SKILL_WRITE_ROLES = ("Owner", "Admin")


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)


def _may_edit(user: dict) -> bool:
    return user.get("role") in SKILL_WRITE_ROLES


def _require_editor(user: dict) -> None:
    if not _may_edit(user):
        raise lifecycle.refuse(403, "FORBIDDEN", "Уменията се променят само от собственик/админ")


async def _readable(request: Request, user: dict, worker_id: str) -> None:
    if await people_view(request, user, subject_id=worker_id) is None:
        raise lifecycle.refuse(403, "FORBIDDEN", "Нямате достъп до картата на този служител")


def _body(body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise lifecycle.refuse(400, "INVALID_BODY", "Невалидна заявка")
    return body


async def _run(user: dict, key: str, action: str, fingerprint: Dict[str, Any], work):
    await svc.ensure_indexes(db)
    try:
        return await lifecycle.keyed_transaction(user, key, action, fingerprint, work)
    except (DuplicateKeyError, OperationFailure) as exc:
        # two writes at once (e.g. two first PUTs both seeding the catalog, or two PUTs of the
        # same new skill): the unique index / a write conflict stopped the second → 409, not 500
        conflict = (isinstance(exc, DuplicateKeyError) or exc.code == 112
                    or exc.has_error_label("TransientTransactionError"))
        if conflict:
            raise lifecycle.refuse(409, "CONCURRENT_CHANGE",
                                   "Някой друг промени същото в този момент — опитайте пак")
        raise


# ═══════════════════════════════════════════════════════════════════════ catalog
@router.get("/skills/work-types")
async def list_work_types(user: dict = Depends(require_m4)):
    """The tenant's „Типове работа“ for skills; before the first write, the Р171 default
    catalog (not stored, ids ``default:<code>``)."""
    types, seeded = await svc.catalog(_tenant(user))
    return {"items": types, "catalog_seeded": seeded, "can_edit": _may_edit(user)}


@router.post("/skills/work-types", status_code=201)
async def create_work_type(body: Optional[Dict[str, Any]] = Body(None),
                           user: dict = Depends(require_m4),
                           idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Add a type: ``name``, ``keywords`` (plain words), ``reason`` (required), optional
    ``sort`` / ``generic``."""
    _require_editor(user)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.create_type(tenant, user, data, session, key)
    return await _run(user, key, "skills.work_type.create", {"body": data}, work)


@router.patch("/skills/work-types/{type_id}")
async def update_work_type(type_id: str, body: Optional[Dict[str, Any]] = Body(None),
                           user: dict = Depends(require_m4),
                           idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Rename, edit keywords / sort / generic, or deactivate (``active: false``), with a
    required ``reason``. Never deleted."""
    _require_editor(user)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.update_type(tenant, user, type_id, data, session, key)
    return await _run(user, key, "skills.work_type.update", {"type_id": type_id, "body": data},
                      work)


# ═══════════════════════════════════════════════════════════════════════ a worker's skills
@router.get("/workers/{worker_id}/skills")
async def get_worker_skills(worker_id: str, request: Request,
                            user: dict = Depends(require_m4)):
    """The CONFIRMED skills (active), the catalog and whether the caller may edit."""
    await _readable(request, user, worker_id)
    tenant = _tenant(user)
    await svc.require_worker(tenant, worker_id)
    types, seeded = await svc.catalog(tenant)
    return {"worker_id": worker_id, "skills": await svc.list_skills(tenant, worker_id, types),
            "work_types": types, "catalog_seeded": seeded, "can_edit": _may_edit(user)}


@router.get("/workers/{worker_id}/skills/suggestions")
async def get_worker_skill_suggestions(worker_id: str, request: Request,
                                       user: dict = Depends(require_m4)):
    """Read-only hint (Р171): hours, last date and suggested % per type from the APPROVED
    reports of the last 24 months. Never writes a level."""
    await _readable(request, user, worker_id)
    tenant = _tenant(user)
    await svc.require_worker(tenant, worker_id)
    types, _seeded = await svc.catalog(tenant)
    out = await svc.suggest_levels(tenant, worker_id, types)
    out["worker_id"] = worker_id
    return out


@router.get("/workers/{worker_id}/skills/history")
async def get_worker_skill_history(worker_id: str, request: Request,
                                   user: dict = Depends(require_m4)):
    """Every change: who · when · old → new · why (newest first)."""
    await _readable(request, user, worker_id)
    tenant = _tenant(user)
    await svc.require_worker(tenant, worker_id)
    return {"worker_id": worker_id, "items": await svc.list_history(tenant, worker_id)}


@router.put("/workers/{worker_id}/skills/{type_id}")
async def set_worker_skill(worker_id: str, type_id: str,
                           body: Optional[Dict[str, Any]] = Body(None),
                           user: dict = Depends(require_m4),
                           idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Confirm / change a level. Body: ``level`` (0–100, whole), ``reason`` (required),
    optional ``note``."""
    _require_editor(user)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.set_skill(tenant, user, worker_id, type_id, data, session, key)
    return await _run(user, key, "worker_skill.set",
                      {"worker_id": worker_id, "type_id": type_id, "body": data}, work)


@router.post("/workers/{worker_id}/skills/{type_id}/remove")
async def remove_worker_skill(worker_id: str, type_id: str,
                              body: Optional[Dict[str, Any]] = Body(None),
                              user: dict = Depends(require_m4),
                              idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Remove a confirmed skill (``active: false``, kept in history). Body: ``reason``."""
    _require_editor(user)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.remove_skill(tenant, user, worker_id, type_id, data, session, key)
    return await _run(user, key, "worker_skill.remove",
                      {"worker_id": worker_id, "type_id": type_id, "body": data}, work)
