"""
Project routes - /api/projects/*, /api/project-enums, /api/persons/*, /api/companies/*
Includes owner (person/company) management merged from Sites module.
"""
from fastapi import APIRouter, Body, Depends, Header, HTTPException, UploadFile, File, Form, Request
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone
from pathlib import Path
import uuid
import re
import logging

logger = logging.getLogger(__name__)

from app.db import db
from app.tenancy.data_access import TenantData
from app.tenancy import project_team
from app.services.paid_labor import paid_labor_for_projects_v3
from app.services.payment_state import active_allocations
from app.deps.auth import (
    get_current_user, require_admin,
    can_access_project, can_read_project, can_manage_project, get_user_project_ids, require_team_role_assignable,
)
from app.deps.modules import enforce_limit
from app.permissions.money_write import (check_money_write, require_finance_read, strip_money_for_non_finance)
from app.utils.audit import log_audit
from app.master_data.legacy_adapter import guarded_identity_delete
from app.services import project_lifecycle as lifecycle
from app.services import project_site, project_status_flow   # RC90 WP-12 (Р184, FLOW-001 P-04A/P-10)

router = APIRouter(tags=["projects"])



def _team(user: dict) -> TenantData:
    """The session user's tenant view for the project-team authorization relation.

    W0-03E-A2: the tenant is the ``org_id`` of the session document
    ``get_current_user`` loaded server-side by the verified JWT user id. A
    tenant value from the path, query, form or body is never an input.
    """
    return project_team.tenant_for(db, user)

def _tenant(user: dict) -> TenantData:
    """W0-03E-A1: the session user's tenant view of the legacy database."""
    return TenantData.for_user(db, user)

# Constants
# RC90 WP-12 (FLOW-001 P-04): + "FinanciallyClosed" (Приключен финансово) — set ONLY through
# POST /projects/{id}/financial-close after the P-10 check.
PROJECT_STATUSES = ["Draft", "Active", "Paused", "Stopped", "Completed", "Cancelled", "Overhead", "Archived", "Finished",
                    "FinanciallyClosed"]
PROJECT_TYPES = ["Billable", "Overhead", "Warranty"]
PROJECT_TEAM_ROLES = ["SiteManager", "Technician", "Viewer"]
OWNER_TYPES = ["person", "company"]
WARRANTY_OPTIONS = [3, 6, 12, 24]  # months
OBJECT_TYPES = ["apartment", "house", "office", "commercial", "industrial", "public", "other"]
# PRJ-01 / R54 (FG-236): "Warranty" stays a known type of the EXISTING legacy projects (the
# migration links each to its original project); no project is created or turned into one.
WARRANTY_TYPE = "Warranty"
# PRJ-01 (FG-239): archive/cancel carry a reason, Owner/Admin rights and an AuditEvent —
# only through POST /projects/{id}/archive and /cancel, never through the generic PUT.
LIFECYCLE_ENDPOINT_STATUSES = {"Archived": "archive", "Cancelled": "cancel",
                               "FinanciallyClosed": "financial-close"}   # RC90 WP-12 (P-10)


def _warranty_in_original() -> HTTPException:
    return lifecycle.refuse(
        409, "WARRANTY_IN_ORIGINAL_PROJECT",
        "Гаранционната работа не създава нов обект — отворете отново оригиналния обект "
        "(POST /projects/{id}/reopen, вид „warranty“). FLOW-001 P-08, P-13; Р54.")

# Models
class ProjectCreate(BaseModel):
    code: str
    name: str
    status: str = "Draft"
    type: str = "Billable"
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    planned_days: Optional[int] = None
    budget_planned: Optional[float] = None
    default_site_manager_id: Optional[str] = None
    tags: List[str] = []
    notes: str = ""
    # Owner fields (from Sites merge)
    address_text: Optional[str] = None
    owner_type: Optional[str] = None  # "person" or "company"
    owner_id: Optional[str] = None
    warranty_months: Optional[int] = None  # 3, 6, 12, 24
    # Extended fields
    object_type: Optional[str] = None
    structured_address: Optional[dict] = None
    contacts: Optional[dict] = None
    invoice_details: Optional[dict] = None
    object_details: Optional[dict] = None
    parent_project_id: Optional[str] = None
    # RC90 WP-12 (Р184): the site — coordinates, how to get there, the person on site
    site_location: Optional[dict] = None
    site_access_notes: Optional[str] = None
    site_contact_name: Optional[str] = None
    site_contact_phone: Optional[str] = None

class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    status: Optional[str] = None
    # PRJ-01 / D3 (FLOW-001 P-04A, P-08): why the status changes — required with a change
    status_reason: Optional[str] = None
    type: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    planned_days: Optional[int] = None
    budget_planned: Optional[float] = None
    default_site_manager_id: Optional[str] = None
    tags: Optional[List[str]] = None
    notes: Optional[str] = None
    # Owner fields (from Sites merge)
    address_text: Optional[str] = None
    owner_type: Optional[str] = None
    owner_id: Optional[str] = None
    warranty_months: Optional[int] = None  # 3, 6, 12, 24
    # Extended fields
    object_type: Optional[str] = None
    structured_address: Optional[dict] = None
    contacts: Optional[dict] = None
    invoice_details: Optional[dict] = None
    object_details: Optional[dict] = None
    parent_project_id: Optional[str] = None
    # RC90 WP-12 (Р184): the site — coordinates, how to get there, the person on site
    site_location: Optional[dict] = None
    site_access_notes: Optional[str] = None
    site_contact_name: Optional[str] = None
    site_contact_phone: Optional[str] = None

class TeamMemberAdd(BaseModel):
    user_id: str
    role_in_project: str = "Technician"
    from_date: Optional[str] = None
    to_date: Optional[str] = None

class PhaseCreate(BaseModel):
    name: str
    order: int = 0
    status: str = "Draft"
    planned_start: Optional[str] = None
    planned_end: Optional[str] = None

class PhaseUpdate(BaseModel):
    name: Optional[str] = None
    order: Optional[int] = None
    status: Optional[str] = None
    planned_start: Optional[str] = None
    planned_end: Optional[str] = None

# Enums
@router.get("/project-enums")
async def get_project_enums():
    return {
        "statuses": PROJECT_STATUSES,
        "types": PROJECT_TYPES,
        "team_roles": PROJECT_TEAM_ROLES,
        "object_types": OBJECT_TYPES,
    }

# Project CRUD
@router.get("/projects")
@strip_money_for_non_finance   # BOT5-01 (Р182): budget_planned and every money key
async def list_projects(
    user: dict = Depends(get_current_user),
    status: Optional[str] = None,
    type: Optional[str] = None,
    search: Optional[str] = None,
):
    tenant = _tenant(user)
    org_id = user["org_id"]
    query = {"org_id": org_id}
    if status:
        query["status"] = status
    if type:
        query["type"] = type
    if user["role"] not in ["Admin", "Owner", "Accountant"]:
        assigned_ids = await get_user_project_ids(user["id"], user)
        query["id"] = {"$in": assigned_ids}
    projects = await tenant.projects.find(query, {"_id": 0}).sort("updated_at", -1).to_list(1000)
    if search:
        s = search.lower()
        projects = [p for p in projects if s in p.get("code", "").lower() or s in p.get("name", "").lower()]
    for p in projects:
        if p.get("default_site_manager_id"):
            mgr = await tenant.users.find_one({"id": p["default_site_manager_id"], "org_id": user["org_id"]},
                                          {"_id": 0, "first_name": 1, "last_name": 1})
            p["site_manager_name"] = f"{mgr['first_name']} {mgr['last_name']}" if mgr else ""
        else:
            p["site_manager_name"] = ""
        p["team_count"] = await project_team.active_member_count(_team(user), p["id"])
    # RC90 WP-12 (Р184): the worker sees the site, not the owner / phone
    return [project_site.strip_contact(p, user) for p in projects]

@router.post("/projects", status_code=201)
async def create_project(data: ProjectCreate, request: Request,
                         user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    # FIX-PERM-03 (R111, Krum): only Admin or Owner create an object (project).
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions to create projects")
    if data.owner_type or data.owner_id:
        # SEC-01-C01 (R14): the paying client of a project is a money write — the same
        # rule as PATCH /projects/{id}/client-link, before any read or write.
        await check_money_write(request, user, "project.client_link.update",
                                module="M5", resource_type="project")
    await enforce_limit(user["org_id"], "projects")
    if data.status not in PROJECT_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be: {', '.join(PROJECT_STATUSES)}")
    if data.type not in PROJECT_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid type. Must be: {', '.join(PROJECT_TYPES)}")
    if data.type == WARRANTY_TYPE:
        raise _warranty_in_original()
    # Validate owner type if provided
    if data.owner_type and data.owner_type not in OWNER_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid owner type. Must be: {', '.join(OWNER_TYPES)}")
    existing = await tenant.projects.find_one({"org_id": user["org_id"], "code": data.code})
    if existing:
        raise HTTPException(status_code=400, detail="Project code already exists in this organization")
    site = project_site.validate_site_fields(
        {f: getattr(data, f) for f in project_site.SITE_FIELDS})       # RC90 WP-12 (Р184)
    now = datetime.now(timezone.utc).isoformat()

    # Generate formatted address_text from structured_address if provided
    addr_text = data.address_text
    sa = data.structured_address
    if sa and not addr_text:
        parts = []
        if sa.get("city"): parts.append(f"гр. {sa['city']}")
        if sa.get("district"): parts.append(f"кв. {sa['district']}")
        if sa.get("street"): parts.append(sa["street"])
        if sa.get("block"): parts.append(f"бл. {sa['block']}")
        if sa.get("entrance"): parts.append(f"вх. {sa['entrance']}")
        if sa.get("floor"): parts.append(f"ет. {sa['floor']}")
        if sa.get("apartment"): parts.append(f"ап. {sa['apartment']}")
        if parts:
            addr_text = ", ".join(parts)

    project = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "code": data.code,
        "name": data.name,
        "status": data.status,
        "type": data.type,
        "start_date": data.start_date,
        "end_date": data.end_date,
        "planned_days": data.planned_days,
        "budget_planned": data.budget_planned,
        "default_site_manager_id": data.default_site_manager_id,
        "tags": data.tags,
        "notes": data.notes,
        # Owner fields
        "address_text": addr_text,
        "owner_type": data.owner_type,
        "owner_id": data.owner_id,
        "warranty_months": data.warranty_months,
        # Extended fields
        "object_type": data.object_type,
        "structured_address": data.structured_address,
        "contacts": data.contacts,
        "invoice_details": data.invoice_details,
        "object_details": data.object_details,
        **{f: v for f, v in site.items() if v is not None},           # RC90 WP-12 (Р184)
        "created_at": now,
        "updated_at": now,
    }
    await tenant.projects.insert_one(project)
    if data.default_site_manager_id:
        # W0-03E-A2: the membership carries the server-resolved active tenant.
        await project_team.add_member(
            _team(user), member_id=str(uuid.uuid4()), project_id=project["id"],
            user_id=data.default_site_manager_id, role_in_project="SiteManager",
            active=True, from_date=data.start_date, to_date=data.end_date)
    await log_audit(user["org_id"], user["id"], user["email"], "created", "project", project["id"], {"code": data.code, "name": data.name})
    return {k: v for k, v in project.items() if k != "_id"}

@router.get("/projects/{project_id}")
@strip_money_for_non_finance   # BOT5-01 (Р182)
async def get_project(project_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]}, {"_id": 0})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_read_project(user, project_id):   # FIX-PERM-03 (R20): + Accountant, read only
        raise HTTPException(status_code=403, detail="Access denied")
    if project.get("default_site_manager_id"):
        mgr = await tenant.users.find_one({"id": project["default_site_manager_id"], "org_id": user["org_id"]},
                                      {"_id": 0, "first_name": 1, "last_name": 1})
        project["site_manager_name"] = f"{mgr['first_name']} {mgr['last_name']}" if mgr else ""
    else:
        project["site_manager_name"] = ""
    project["team_count"] = await project_team.active_member_count(_team(user), project_id)
    return project_site.strip_contact(project, user)                 # RC90 WP-12 (Р184)

@router.put("/projects/{project_id}")
@strip_money_for_non_finance   # BOT5-01 (Р182): the answer is the same record
async def update_project(project_id: str, data: ProjectUpdate, request: Request,
                         user: dict = Depends(get_current_user),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    update = {k: v for k, v in data.model_dump().items() if v is not None}
    status_request = {"project_id": project_id, "update": dict(update)}
    if "status" in update and isinstance(idempotency_key, str) and idempotency_key.strip():
        done = await lifecycle.stored_result(user, lifecycle.require_key(idempotency_key),
                                             "project.status_change", status_request)
        if done is not None:
            return done                                        # BOT4-03: a replay
    project_site.validate_site_fields(update)       # RC90 WP-12 (Р184); {} / "" clears a field
    status_reason = update.pop("status_reason", None)
    if "parent_project_id" in update:
        # PRJ-01 / FG-279 (R60): the structure changes ONLY through the structure commands
        # (create-sub-project / wrap-in-group / the warranty link), which check depth and
        # warranty and write an AuditEvent. The same value is a no-op.
        if (update["parent_project_id"] or None) != (project.get("parent_project_id") or None):
            raise lifecycle.refuse(
                409, "PARENT_CHANGE_NOT_ALLOWED",
                "Структурата на обекта не се сменя с редакция — използвайте „Нов под-обект“ "
                "или „Обвий в шапка“ (create-sub-project / wrap-in-group)",
                current_parent_project_id=project.get("parent_project_id"))
        update.pop("parent_project_id")
    if any(f in update and update[f] != project.get(f) for f in ("owner_type", "owner_id")):
        # SEC-01-C01 (R14): changing the paying client is a money write — the same rule
        # as PATCH /projects/{id}/client-link, before any write. Unchanged values pass.
        await check_money_write(request, user, "project.client_link.update",
                                module="M5", resource_type="project")
    if "default_site_manager_id" in update and (
            (update["default_site_manager_id"] or None) != (project.get("default_site_manager_id") or None)):
        # BOT5-05 (FLOW-048 §2, FLOW-002): the leader of a project is appointed / changed /
        # removed only by Owner/Admin — the same rule as POST /projects/{id}/team. The field
        # also opens the field reports of the project. An unchanged value passes.
        require_team_role_assignable(user, "SiteManager")
    if "status" in update and update["status"] not in PROJECT_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")
    
    # Enforce status transitions
    if "status" in update:
        TRANSITIONS = lifecycle.TRANSITIONS
        current_status = project.get("status", "Draft")
        new_status = update["status"]
        if current_status != new_status:
            # BOT4-01 (FLOW-001 P-07): the project manager edits the project; activating,
            # pausing, resuming, completing and archiving it is Owner/Admin.
            project_status_flow.require_lifecycle_role(user)
            # BOT4-02 (FLOW-001 P-04A): pause and resume carry their own fields (who asked,
            # who is responsible, scope, date, condition; the seven checks). „Stopped“ is not a
            # canonical status (P-04) — it was the way around them; existing ones are resumed.
            special = "pause" if new_status in project_status_flow.RESUMABLE else (
                "resume" if new_status == "Active"
                and current_status in project_status_flow.RESUMABLE else None)
            if special:
                raise lifecycle.refuse(
                    409, "USE_LIFECYCLE_ENDPOINT",
                    "Спирането и възобновяването стават от страницата на обекта — с причина, "
                    "отговорна страна и условие (POST /projects/{id}/%s)" % special)
        if current_status != new_status and new_status in LIFECYCLE_ENDPOINT_STATUSES:
            # PRJ-01 (FG-239): archive/cancel need a reason, Owner/Admin and an AuditEvent.
            raise lifecycle.refuse(
                409, "USE_LIFECYCLE_ENDPOINT",
                "Архивиране/отказ става с причина: POST /projects/{id}/%s"
                % LIFECYCLE_ENDPOINT_STATUSES[new_status])
        if current_status != new_status:
            allowed = TRANSITIONS.get(current_status, [])
            if new_status not in allowed:
                raise HTTPException(
                    status_code=400,
                    detail=f"Не е позволен преход от {current_status} към {new_status}. Позволени: {', '.join(allowed) if allowed else 'няма'}",
                )
    if "type" in update and update["type"] not in PROJECT_TYPES:
        raise HTTPException(status_code=400, detail="Invalid type")
    if "type" in update and update["type"] != project.get("type"):
        # PRJ-01 / R54 (FG-236): no project becomes a warranty project, and the type is
        # fixed once the project has its first record (else the history is relabelled).
        if update["type"] == WARRANTY_TYPE:
            raise _warranty_in_original()
        links = await lifecycle.business_links(tenant, project_id)
        if links:
            raise lifecycle.refuse(409, "PROJECT_TYPE_LOCKED",
                                   "Типът на обекта не се сменя след първия запис", links=links)
    # Auto-generate address_text from structured_address
    sa = update.get("structured_address")
    if sa and "address_text" not in update:
        parts = []
        if sa.get("city"): parts.append(f"гр. {sa['city']}")
        if sa.get("district"): parts.append(f"кв. {sa['district']}")
        if sa.get("street"): parts.append(sa["street"])
        if sa.get("block"): parts.append(f"бл. {sa['block']}")
        if sa.get("entrance"): parts.append(f"вх. {sa['entrance']}")
        if sa.get("floor"): parts.append(f"ет. {sa['floor']}")
        if sa.get("apartment"): parts.append(f"ап. {sa['apartment']}")
        if parts:
            update["address_text"] = ", ".join(parts)
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    current_status = project.get("status", "Draft")
    if "status" in update and update["status"] != current_status:
        # PRJ-01 / D3 (FLOW-001 P-04A pause/resume, P-08 close again, P-10 complete): a
        # status change states why, carries an Idempotency-Key and is ONE transaction with
        # its canonical AuditEvent ``project.status_change``.
        reason = lifecycle.require_reason(status_reason)
        key = lifecycle.require_key(idempotency_key)
        new_status = update["status"]

        async def work(session):
            res = await tenant.projects.update_one(
                {"id": project_id, "org_id": user["org_id"], "status": current_status},
                {"$set": {**update, "status_reason": reason}}, session=session)
            if res.matched_count != 1:
                raise lifecycle.refuse(409, "STATUS_CHANGED", "Статусът на обекта току-що се промени")
            closed = None
            if new_status == "Completed" and project.get("current_reopen_id"):
                # PRJ-01 (FLOW-001 P-08): closing again ends the open reopen cycle.
                closed = project["current_reopen_id"]
                await tenant.projects.update_one(
                    {"id": project_id, "org_id": user["org_id"]},
                    {"$set": {"reopen_cycles.$[c].closed_at": update["updated_at"],
                              "reopen_cycles.$[c].closed_by": user["id"]},
                     "$unset": {"current_reopen_id": ""}},
                    array_filters=[{"c.id": closed}], session=session)
            diff = {"before": {"status": current_status}, "after": {"status": new_status}}
            if closed:
                diff["reopen_cycle_closed"] = closed
            await lifecycle.audit(session, user, action="project.status_change",
                                  entity_type="project", entity_id=project_id, reason=reason,
                                  key=key, diff=diff)
            return await tenant.projects.find_one({"id": project_id}, {"_id": 0},
                                                  session=session)

        return await lifecycle.keyed_transaction(
            user, key, "project.status_change", status_request, work)
    # W0-03E-A2B: write and re-read THIS tenant's project only (ids collide across tenants).
    await tenant.projects.update_one({"id": project_id, "org_id": user["org_id"]}, {"$set": update})
    await log_audit(user["org_id"], user["id"], user["email"], "updated", "project", project_id, update)
    return await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]}, {"_id": 0})

@router.delete("/projects/{project_id}")
async def delete_project(project_id: str, user: dict = Depends(require_admin),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """PRJ-01 (FG-239; CLAUDE.md §2 rule 9; FLOW-001 P-04, P-06): no hard delete of history.

    * a project that ANY tenant record names (offer, act, invoice, payment, warehouse
      movement, report, photo, file, labor, subcontract, child project, ...) → 409
      ``PROJECT_HAS_HISTORY`` with the links: archive or cancel it instead;
    * a project that is not a Draft → 409 ``PROJECT_NOT_DRAFT`` (same advice);
    * only an EMPTY Draft is removed (P-06 „Празно ниво може да се изтрие“), with its team
      and phases, in one transaction with the canonical AuditEvent ``project.delete``.
    Owner/Admin (``require_admin``); Idempotency-Key required (428)."""
    key = lifecycle.require_key(idempotency_key)
    tenant = _tenant(user)
    seen: dict = {}

    async def links_of(project, session=None):
        """R56(2) + FG-272: client → team → phases → any record (cheapest first)."""
        if project.get("owner_id") or project.get("client_id"):
            return {"client": "owner_id"}
        if await project_team.any_row_count(_team(user), project_id, session=session):
            return {"team_members": "project_id"}
        kw = {} if session is None else {"session": session}
        if await tenant.project_phases.find_one({"project_id": project_id}, {"_id": 1}, **kw):
            return {"project_phases": "project_id"}
        return await lifecycle.business_links(tenant, project_id, session=session)

    def has_history(links):
        return lifecycle.refuse(
            409, "PROJECT_HAS_HISTORY",
            "Обектът има история и не се изтрива — архивирайте го "
            "(POST /projects/{id}/archive) или го откажете (POST /projects/{id}/cancel)",
            links=links)

    async def check():
        """FG-274: the scan runs first, outside the transaction (a fast refusal)."""
        project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]},
                                                 {"_id": 0})
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project.get("status") != "Draft":
            raise lifecycle.refuse(
                409, "PROJECT_NOT_DRAFT",
                "Изтрива се само празна чернова — архивирайте или откажете обекта")
        links = await links_of(project)
        if links:
            raise has_history(links)
        seen["project"] = project

    async def work(session):
        project = seen["project"]
        # D14: the SAME checks again inside the transaction, right before the CAS — a record
        # that arrived after the first scan is seen here (→ 409, nothing changed).
        links = await links_of(project, session=session)
        if links:
            raise has_history(links)
        now = lifecycle.now_iso()
        # D14 (CLAUDE.md §2 rule 9): no delete_one — the empty Draft becomes a TOMBSTONE,
        # invisible to every list/search/selector (data_access.TOMBSTONED); a writer that
        # names it later gets 409 PROJECT_DELETED. The code is freed for reuse (unique per
        # tenant) and the original kept. CAS: still the same Draft the check saw.
        freed_code = "%s~deleted~%s" % (project.get("code") or "", project_id[:8])
        res = await tenant.projects.update_one(
            {"id": project_id, "status": "Draft", "updated_at": project.get("updated_at")},
            {"$set": {"status": "deleted", "deleted_at": now, "deleted_by": user["id"],
                      "deleted_reason": "празна чернова", "original_code": project.get("code"),
                      "code": freed_code, "status_before_delete": "Draft", "updated_at": now}},
            session=session)
        if res.modified_count != 1:
            raise lifecycle.refuse(409, "PROJECT_CHANGED",
                                   "Обектът току-що се промени — опитайте отново")
        await lifecycle.audit(session, user, action="project.delete", entity_type="project",
                              entity_id=project_id, reason="празна чернова", key=key,
                              diff={"before": {k: project.get(k) for k in
                                               ("code", "name", "status", "type")},
                                    "after": {"status": "deleted", "code": freed_code,
                                              "tombstone": True}})
        return {"ok": True, "deleted": project_id}

    return await lifecycle.keyed_transaction(user, key, "project.delete",
                                             {"project_id": project_id}, work, precheck=check)


async def _change_status(user: dict, project_id: str, key: str, *, action: str,
                         target: str, reason: str, extra_set: dict,
                         extra_push: Optional[dict] = None, allowed_from=None,
                         refuse_warranty: bool = False, array_filters=None) -> dict:
    """One status change of PRJ-01: conditional on the status read, one transaction with
    its AuditEvent, once per Idempotency-Key."""
    tenant = _tenant(user)

    async def work(session):
        project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]},
                                                 {"_id": 0}, session=session)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if refuse_warranty and (project.get("type") == WARRANTY_TYPE
                                or project.get("warranty_of_project_id")):
            # PRJ-01 / FG-253 (P-13, R54-1): a legacy Warranty project is not reopened — the
            # warranty work goes to the ORIGINAL project.
            raise lifecycle.refuse(
                409, "WARRANTY_IN_ORIGINAL_PROJECT",
                "Гаранционен обект не се отваря отново — отворете оригиналния обект",
                original_project_id=project.get("warranty_of_project_id"))
        current = project.get("status", "Draft")
        allowed = (current in allowed_from) if allowed_from is not None else \
            (target in lifecycle.TRANSITIONS.get(current, []))
        if not allowed:
            raise lifecycle.refuse(409, "INVALID_TRANSITION",
                                   "Не е позволен преход от %s към %s" % (current, target),
                                   current_status=current)
        now = lifecycle.now_iso()
        update = {"$set": {"status": target, "updated_at": now, **extra_set(now, current)}}
        if extra_push:
            update["$push"] = extra_push(now)
        kw = {"array_filters": array_filters} if array_filters and project.get("reopen_requests") else {}
        if not kw and array_filters:
            update["$set"] = {k: v for k, v in update["$set"].items()
                              if not k.startswith("reopen_requests.$[")}
        res = await tenant.projects.update_one({"id": project_id, "status": current}, update,
                                               session=session, **kw)
        if res.matched_count != 1:
            raise lifecycle.refuse(409, "STATUS_CHANGED", "Статусът на обекта току-що се промени")
        after = {"status": target}
        if extra_push:
            cycle = update["$push"]["reopen_cycles"]
            after.update({"kind": cycle["kind"], "reopen_id": cycle["id"]})
        await lifecycle.audit(session, user, action=action, entity_type="project",
                              entity_id=project_id, reason=reason, key=key,
                              diff={"before": {"status": current}, "after": after})
        return await tenant.projects.find_one({"id": project_id}, {"_id": 0}, session=session)

    return await lifecycle.keyed_transaction(user, key, action,
                                             {"project_id": project_id, "target": target,
                                              "reason": reason}, work)


@router.post("/projects/{project_id}/archive")
async def archive_project(project_id: str, body: Optional[dict] = Body(None),
                          user: dict = Depends(require_admin),
                          idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """PRJ-01 (FG-239; FLOW-001 P-07, P-11): Owner/Admin archive a project with a reason.
    The project stays in every financial report; nothing is deleted."""
    key = lifecycle.require_key(idempotency_key)
    reason = lifecycle.require_reason((body or {}).get("reason"))
    return await _change_status(
        user, project_id, key, action="project.archive", target="Archived", reason=reason,
        extra_set=lambda now, current: {"archived_reason": reason, "archived_at": now,
                                        "archived_by": user["id"],
                                        "status_before_archive": current})


@router.post("/projects/{project_id}/cancel")
async def cancel_project(project_id: str, body: Optional[dict] = Body(None),
                         user: dict = Depends(require_admin),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """PRJ-01 (FG-239; FLOW-001 P-04 „Отказан“, P-07): Owner/Admin cancel with a reason."""
    key = lifecycle.require_key(idempotency_key)
    reason = lifecycle.require_reason((body or {}).get("reason"))
    return await _change_status(
        user, project_id, key, action="project.cancel", target="Cancelled", reason=reason,
        extra_set=lambda now, current: {"cancelled_reason": reason, "cancelled_at": now,
                                        "cancelled_by": user["id"],
                                        "status_before_cancel": current})


@router.post("/projects/{project_id}/reopen-request", status_code=201)
async def request_project_reopen(project_id: str, body: Optional[dict] = Body(None),
                                 user: dict = Depends(get_current_user),
                                 idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """PRJ-01 / R56(1): the technical manager (the project's SiteManager) cannot reopen a
    Completed project, only REQUEST it. The request (kind, reason, who, when) is kept on the
    project, every active Owner/Admin gets a notification, and an AuditEvent
    ``project.reopen_request`` is written in the same transaction. The Owner/Admin then
    reopens with POST /projects/{id}/reopen, which marks the open requests done."""
    if user.get("role") != "SiteManager" or not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    key = lifecycle.require_key(idempotency_key)
    body = body or {}
    reason = lifecycle.require_reason(body.get("reason"))
    kind = body.get("kind")
    if kind not in lifecycle.REOPEN_KINDS:
        raise lifecycle.refuse(400, "REOPEN_KIND_INVALID",
                               "Вид на повторното отваряне: " + ", ".join(lifecycle.REOPEN_KINDS))
    tenant = _tenant(user)
    import uuid as _uuid
    req_id = str(_uuid.uuid5(_uuid.NAMESPACE_URL, "beg-project-reopen-request:%s:%s:%s:%s" % (
        user["org_id"], project_id, user["id"], key)))

    async def work(session):
        project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]},
                                                 {"_id": 0}, session=session)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project.get("type") == WARRANTY_TYPE or project.get("warranty_of_project_id"):
            raise lifecycle.refuse(409, "WARRANTY_IN_ORIGINAL_PROJECT",
                                   "Гаранционен обект не се отваря отново — поискайте оригиналния")
        if project.get("status") not in lifecycle.REOPENABLE:
            raise lifecycle.refuse(409, "INVALID_TRANSITION",
                                   "Отваряне се иска само за приключен обект",
                                   current_status=project.get("status"))
        now = lifecycle.now_iso()
        request_row = {"id": req_id, "kind": kind, "reason": reason, "requested_by": user["id"],
                       "requested_at": now, "status": "open"}
        await tenant.projects.update_one({"id": project_id}, {"$push": {"reopen_requests": request_row}},
                                         session=session)
        approvers = await tenant.users.find({"role": {"$in": ["Owner", "Admin"]},
                                             "is_active": {"$ne": False}},
                                            {"_id": 0, "id": 1}, session=session).to_list(200)
        for a in approvers:
            await tenant.notifications.insert_one({
                "id": str(_uuid.uuid5(_uuid.NAMESPACE_URL, "%s:%s" % (req_id, a["id"]))),
                "org_id": user["org_id"], "user_id": a["id"], "type": "project_reopen_request",
                "title": "Искане за повторно отваряне на обект",
                "message": "%s: %s" % (project.get("code") or project_id, reason),
                "data": {"project_id": project_id, "request_id": req_id, "kind": kind},
                "is_read": False, "created_at": now}, session=session)
        await lifecycle.audit(session, user, action="project.reopen_request",
                              entity_type="project", entity_id=project_id, reason=reason,
                              key=key, diff={"after": {"request_id": req_id, "kind": kind},
                                             "notified": len(approvers)})
        return {"ok": True, "request": request_row, "notified": len(approvers)}

    return await lifecycle.keyed_transaction(user, key, "project.reopen_request",
                                             {"project_id": project_id, "kind": kind,
                                              "reason": reason}, work)


@router.post("/projects/{project_id}/reopen")
async def reopen_project(project_id: str, body: Optional[dict] = Body(None),
                         user: dict = Depends(require_admin),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """PRJ-01 (FG-237; FLOW-001 P-08, P-13; FLOW-018; R54): a Completed project opens
    again to Active — for warranty, a defect, completion, additional work or a correction.

    Owner/Admin (P-07: they activate, pause, resume and close projects). A reason is
    required; the reopen cycle (kind, reason, who, when) is kept on the project and closed
    when the project is set to Completed again; the canonical AuditEvent ``project.reopen``
    is written in the same transaction. Warranty work is done HERE, in the original
    project, never in a new one."""
    key = lifecycle.require_key(idempotency_key)
    body = body or {}
    reason = lifecycle.require_reason(body.get("reason"))
    kind = body.get("kind")
    if kind not in lifecycle.REOPEN_KINDS:
        raise lifecycle.refuse(400, "REOPEN_KIND_INVALID",
                               "Вид на повторното отваряне: " + ", ".join(lifecycle.REOPEN_KINDS))
    import uuid as _uuid
    cycle_id = str(_uuid.uuid5(_uuid.NAMESPACE_URL, "beg-project-reopen:%s:%s:%s:%s" % (
        user["org_id"], project_id, user["id"], key)))

    return await _change_status(
        user, project_id, key, action="project.reopen", target="Active", reason=reason,
        allowed_from=lifecycle.REOPENABLE, refuse_warranty=True,
        extra_set=lambda now, current: {"current_reopen_id": cycle_id,
                                        # R56(1): the open requests are answered by this reopen
                                        "reopen_requests.$[r].status": "done",
                                        "reopen_requests.$[r].done_by_reopen": cycle_id},
        array_filters=[{"r.status": "open"}],
        extra_push=lambda now: {"reopen_cycles": {
            "id": cycle_id, "kind": kind, "reason": reason, "opened_at": now,
            "opened_by": user["id"], "closed_at": None, "closed_by": None}})

# ── RC90 WP-12: site card (Р184), pause / resume (P-04A), financial close (P-10) ─────

async def _readable_project(user: dict, project_id: str) -> dict:
    project = await _tenant(user).projects.find_one({"id": project_id, "org_id": user["org_id"]},
                                                    {"_id": 0})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_read_project(user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")
    return project


@router.get("/projects/{project_id}/site-card")
async def get_project_site_card(project_id: str, user: dict = Depends(get_current_user)):
    """Р184: address, how to get there, „📍 Навигация“; owner + phone („Обади се“) only for
    the technician, the manager and the office — the worker gets ``contact_hidden``."""
    project = await _readable_project(user, project_id)
    return await project_site.site_card(_tenant(user), project, user)


@router.post("/projects/{project_id}/pause")
async def pause_project(project_id: str, body: Optional[dict] = Body(None),
                        user: dict = Depends(require_admin),
                        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """FLOW-001 P-04A: Активен → Временно спрян with reason, who asked, responsible party,
    scope, date and resume condition (Owner/Admin, P-07). AuditEvent ``project.paused``."""
    project_status_flow.require_lifecycle_role(user)
    key = lifecycle.require_key(idempotency_key)
    data = project_status_flow.validate_pause(body)
    project = await _readable_project(user, project_id)
    return await project_status_flow.pause_project(_tenant(user), user, project, data, key)


@router.post("/projects/{project_id}/resume")
async def resume_project(project_id: str, body: Optional[dict] = Body(None),
                         user: dict = Depends(require_admin),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """FLOW-001 P-04A: Временно спрян → Активен after the resume check (conditions, prices,
    materials, resources, risk, schedule, contract effect). AuditEvent ``project.resumed``."""
    project_status_flow.require_lifecycle_role(user)
    key = lifecycle.require_key(idempotency_key)
    data = project_status_flow.validate_resume(body)
    project = await _readable_project(user, project_id)
    return await project_status_flow.resume_project(_tenant(user), user, project, data, key)


@router.get("/projects/{project_id}/financial-close-check")
async def get_financial_close_check(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_financial_close_check.read", module=None,
        resource_type="project_financial_close_check")),   # RC90 WP-12: open amounts = R20-2
    user: dict = Depends(get_current_user)):
    """FLOW-001 P-10: what is still open before the project can be closed financially."""
    project = await _readable_project(user, project_id)
    return await project_status_flow.financial_close_check(_tenant(user), project)


@router.post("/projects/{project_id}/financial-close")
async def financial_close_project(project_id: str, body: Optional[dict] = Body(None),
                                  user: dict = Depends(require_admin),
                                  idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """FLOW-001 P-10: Приключен технически → Приключен финансово, only with no open position
    (retentions with a future due date are tracked, not blocking). Owner/Admin (P-07)."""
    project_status_flow.require_lifecycle_role(user)
    key = lifecycle.require_key(idempotency_key)
    reason = lifecycle.require_reason((body or {}).get("reason"))
    project = await _readable_project(user, project_id)
    return await project_status_flow.financial_close(_tenant(user), user, project, reason, key)


@router.post("/projects/{project_id}/retention-due-date")
async def set_project_retention_due_date(
        project_id: str, body: Optional[dict] = Body(None), user: dict = Depends(require_admin),
        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """BOT4-06 (P-10): the due date missing on the retention of a confirmed act, asked for before
    the financial close: ``act_type`` client_act | subcontractor_act, ``act_id``, ``due_date``.
    Owner/Admin — the people who close the project (P-07)."""
    project_status_flow.require_lifecycle_role(user)
    key = lifecycle.require_key(idempotency_key)
    project = await _readable_project(user, project_id)
    return await project_status_flow.set_retention_due_date(
        _tenant(user), user, project, body if isinstance(body, dict) else {}, key)


# ── Extended Project Details Endpoints ──────────────────────────────

@router.get("/projects/{project_id}/invoice-details")
async def get_invoice_details(
    project_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.project_invoice_detail.read", module=None, resource_type="project_invoice_detail")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]}, {"_id": 0, "invoice_details": 1, "id": 1})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"project_id": project_id, "invoice_details": project.get("invoice_details") or {}}


@router.post("/projects/{project_id}/import-client-invoice")
async def import_client_invoice(project_id: str, user: dict = Depends(get_current_user)):
    """Copy invoice_details from the project's linked client/company record."""
    project = await _tenant(user).projects.get(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    owner_id = project.get("owner_id")
    owner_type = project.get("owner_type")
    if not owner_id:
        raise HTTPException(status_code=400, detail="Project has no linked client")

    invoice = {}
    source_collection = None
    if owner_type == "company":
        source_collection = "companies"
        company = await _tenant(user).companies.get(owner_id, {"_id": 0})
        if not company:
            source_collection = "clients"
            company = await _tenant(user).clients.get(owner_id, {"_id": 0})
        if company:
            invoice = {
                "company_name": company.get("name") or company.get("companyName") or "",
                "eik": company.get("eik") or "",
                "vat_number": company.get("vat_number") or company.get("vatNumber") or "",
                "mol": company.get("mol") or "",
                "registered_address": company.get("address") or "",
                "correspondence_address": "",
                "bank_name": "",
                "iban": "",
                "is_vat_registered": bool(company.get("vat_number") or company.get("vatNumber")),
                "notes": "",
            }
    elif owner_type == "person":
        source_collection = "persons"
        person = await _tenant(user).persons.get(owner_id, {"_id": 0})
        if not person:
            source_collection = "clients"
            person = await _tenant(user).clients.get(owner_id, {"_id": 0})
        if person:
            invoice = {
                "company_name": person.get("full_name") or person.get("fullName") or f"{person.get('first_name', '')} {person.get('last_name', '')}".strip(),
                "eik": person.get("egn") or "",
                "registered_address": person.get("address") or "",
                "is_vat_registered": False,
            }

    if not invoice:
        raise HTTPException(status_code=404, detail="Client data not found")

    now = datetime.now(timezone.utc).isoformat()
    await _tenant(user).projects.update_one({"id": project_id, "org_id": user["org_id"]},
                                 {"$set": {"invoice_details": invoice, "updated_at": now}})
    result = {"ok": True, "invoice_details": invoice}
    # W0-03E: in enforce the imported owner identity also names its Master record.
    from app.master_data.legacy_adapter import annotate_refs
    owner = [{"owner_id": owner_id}]
    await annotate_refs(user, owner, {"owner_id": source_collection})
    if "owner_master_ref" in owner[0]:
        result["owner_master_ref"] = owner[0]["owner_master_ref"]
    return result


# Team routes
@router.get("/projects/{project_id}/team")
async def list_project_team(project_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_read_project(user, project_id):   # FIX-PERM-03 (R20): + Accountant, read only
        raise HTTPException(status_code=403, detail="Access denied")
    members = await project_team.project_rows(_team(user), [project_id], {"_id": 0}, limit=100)
    for m in members:
        # W0-03E-A2B: the member's user in THIS tenant — a user id is not unique
        # across tenants, so a bare-id lookup could name another tenant's person.
        u = await tenant.users.find_one({"id": m["user_id"], "org_id": user["org_id"]},
                                    {"_id": 0, "first_name": 1, "last_name": 1, "email": 1, "role": 1})
        if u:
            m["user_name"] = f"{u['first_name']} {u['last_name']}"
            m["user_email"] = u["email"]
            m["user_role"] = u["role"]
        else:
            m["user_name"] = "Unknown"
            m["user_email"] = ""
            m["user_role"] = ""
    return members

@router.post("/projects/{project_id}/team", status_code=201)
async def add_team_member(project_id: str, data: TeamMemberAdd, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    if data.role_in_project not in PROJECT_TEAM_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role. Must be: {', '.join(PROJECT_TEAM_ROLES)}")
    require_team_role_assignable(user, data.role_in_project)  # FLOW-048: only Owner/Admin appoint a SiteManager
    target_user = await tenant.users.find_one({"id": data.user_id, "org_id": user["org_id"]})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found in organization")
    team_tenant = _team(user)
    if await project_team.is_member(team_tenant, data.user_id, project_id):
        raise HTTPException(status_code=400, detail="User already on team")
    # W0-03E-A2: stamped with the server-resolved active tenant; a tenant value
    # from the body/path/query is never an input.
    member = await project_team.add_member(
        team_tenant, member_id=str(uuid.uuid4()), project_id=project_id,
        user_id=data.user_id, role_in_project=data.role_in_project, active=True,
        from_date=data.from_date, to_date=data.to_date)
    await log_audit(user["org_id"], user["id"], user["email"], "team_added", "project", project_id, {"member_id": data.user_id, "role": data.role_in_project})
    # W0-02: mirror the new membership into a project-scope RoleAssignment so the
    # Permission Service reflects it. Skipped while mode='off' (behavior unchanged).
    from app.permissions.deps import current_mode, MODE_OFF, MODE_SHADOW
    _mode = current_mode()
    if _mode != MODE_OFF:
        from app.permissions.sync import sync_project_membership, compat_ctx, shadow_sync
        from app.permissions.catalog import LEGACY_ROLE_MAP
        rid = LEGACY_ROLE_MAP.get(target_user.get("role", ""), "LEGACY_" + str(target_user.get("role", "")).upper())
        _ctx = compat_ctx(user)

        def _sync():
            return sync_project_membership(_ctx, data.user_id, rid, project_id,
                                           data.role_in_project, True, actor_id=user["id"],
                                           from_date=data.from_date, to_date=data.to_date)
        if _mode == MODE_SHADOW:
            # PR-06: in shadow the legacy membership write above is the truth and
            # stays done; a sync failure is observed (warning + FAILED reservation)
            # and must never turn a successful legacy write into a 5xx.
            await shadow_sync(_ctx, db, "project.team_add", f"{project_id}:{data.user_id}", _sync)
        else:
            await _sync()
    return {k: v for k, v in member.items() if k != "_id"}

@router.delete("/projects/{project_id}/team/{member_id}")
async def remove_team_member(project_id: str, member_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    team_tenant = _team(user)
    mem = await project_team.row_by_id(team_tenant, member_id, project_id)
    result = await project_team.deactivate_member(team_tenant, member_id=member_id,
                                                  project_id=project_id)
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Team member not found")
    await log_audit(user["org_id"], user["id"], user["email"], "team_removed", "project", project_id, {"member_id": member_id})
    # W0-02: revoke the mirrored project-scope assignment so the removed member
    # loses project access on the next request (even with an unexpired JWT).
    from app.permissions.deps import current_mode, MODE_OFF, MODE_SHADOW
    _mode = current_mode()
    if mem and _mode != MODE_OFF:
        from app.permissions.sync import sync_project_membership, compat_ctx, shadow_sync
        _ctx = compat_ctx(user)

        def _sync():
            return sync_project_membership(_ctx, mem["user_id"], mem.get("role_in_project", ""),
                                           project_id, mem.get("role_in_project", ""), False,
                                           actor_id=user["id"])
        if _mode == MODE_SHADOW:
            # PR-06: same as add — the legacy removal stays done; a failed revoke
            # is reported observationally, not propagated as a 5xx.
            await shadow_sync(_ctx, db, "project.team_remove", f"{project_id}:{member_id}", _sync)
        else:
            await _sync()
    return {"ok": True}

# Phase routes
@router.get("/projects/{project_id}/phases")
async def list_phases(project_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_access_project(user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")
    return await tenant.project_phases.find({"project_id": project_id}, {"_id": 0}).sort("order", 1).to_list(100)

@router.post("/projects/{project_id}/phases", status_code=201)
async def create_phase(project_id: str, data: PhaseCreate, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    phase = {
        "id": str(uuid.uuid4()),
        # W0-03E-A2B: a phase is tenant-owned; stamped from the session tenant.
        "org_id": user["org_id"],
        "project_id": project_id,
        "name": data.name,
        "order": data.order,
        "status": data.status,
        "planned_start": data.planned_start,
        "planned_end": data.planned_end,
    }
    await tenant.project_phases.insert_one(phase)
    await log_audit(user["org_id"], user["id"], user["email"], "phase_created", "project", project_id, {"phase": data.name})
    return {k: v for k, v in phase.items() if k != "_id"}

@router.put("/projects/{project_id}/phases/{phase_id}")
async def update_phase(project_id: str, phase_id: str, data: PhaseUpdate, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    update = {k: v for k, v in data.model_dump().items() if v is not None}
    result = await tenant.project_phases.update_one({"id": phase_id, "project_id": project_id}, {"$set": update})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Phase not found")
    return await tenant.project_phases.find_one({"id": phase_id}, {"_id": 0})

@router.delete("/projects/{project_id}/phases/{phase_id}")
async def delete_phase(project_id: str, phase_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    result = await tenant.project_phases.delete_one({"id": phase_id, "project_id": project_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Phase not found")
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════════════════
# OWNER HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def normalize_phone(phone: str) -> str:
    """Normalize phone number - keep only digits and +"""
    return re.sub(r'[^\d+]', '', phone.strip())


def normalize_eik(eik: str) -> str:
    """Normalize EIK - keep only digits"""
    return re.sub(r'\D', '', eik.strip())


async def get_owner_info(owner_type: str, owner_id: str, org_id: str) -> dict:
    """Get owner display info for a project"""
    tenant = TenantData.for_resolved_org(db, org_id)
    if owner_type == "person":
        person = await tenant.persons.find_one({"id": owner_id, "org_id": org_id}, {"_id": 0})
        if person:
            return {
                "owner_name": f"{person.get('first_name', '')} {person.get('last_name', '')}".strip(),
                "owner_identifier": person.get("phone", ""),
            }
    elif owner_type == "company":
        company = await tenant.companies.find_one({"id": owner_id, "org_id": org_id}, {"_id": 0})
        if company:
            return {
                "owner_name": company.get("name", ""),
                "owner_identifier": company.get("eik", ""),
            }
    return {"owner_name": "", "owner_identifier": ""}


# ══════════════════════════════════════════════════════════════════════════════
# PERSONS (ЧАСТНИ ЛИЦА) - Owners for Projects
# ══════════════════════════════════════════════════════════════════════════════

class PersonCreate(BaseModel):
    phone: str
    first_name: str
    last_name: str
    email: Optional[str] = None
    notes: Optional[str] = ""


class PersonUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    email: Optional[str] = None
    notes: Optional[str] = None


def _require_client_read(user: dict) -> None:
    """BOT4-13 (Р184, FLOW-010 §3.2): the register of the clients — names, phones, addresses —
    only for the roles that see the owner of a project; a worker, driver, viewer or
    warehousekeeper gets 403, before any read."""
    if not project_site.sees_site_contact(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")


@router.get("/persons")
async def list_persons(user: dict = Depends(get_current_user), q: Optional[str] = None):
    """List all persons in organization"""
    _require_client_read(user)
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    persons = await tenant.persons.find(query, {"_id": 0}).sort("last_name", 1).to_list(500)
    if q:
        q_lower = q.lower()
        persons = [p for p in persons if q_lower in p.get("first_name", "").lower()
                   or q_lower in p.get("last_name", "").lower()
                   or q_lower in p.get("phone", "").lower()]
    return persons


@router.post("/persons", status_code=201)
async def create_person(data: PersonCreate, user: dict = Depends(get_current_user)):
    """Create a new person"""
    tenant = _tenant(user)
    # FIX-PERM-04 (R112, Krum): a person (a client of an object) is created only by Admin, Owner and the Accountant.
    if user["role"] not in ["Admin", "Owner", "Accountant"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    org_id = user["org_id"]
    phone = normalize_phone(data.phone)
    if not phone:
        raise HTTPException(status_code=400, detail="Phone number is required")
    existing = await tenant.persons.find_one({"org_id": org_id, "phone": phone})
    if existing:
        raise HTTPException(status_code=400, detail="Person with this phone already exists")
    now = datetime.now(timezone.utc).isoformat()
    person = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "phone": phone,
        "first_name": data.first_name.strip(),
        "last_name": data.last_name.strip(),
        "email": data.email.strip() if data.email else None,
        "notes": data.notes or "",
        "created_at": now,
        "updated_at": now,
    }
    await tenant.persons.insert_one(person)
    await log_audit(org_id, user["id"], user["email"], "created", "person", person["id"], 
                    {"phone": phone, "name": f"{data.first_name} {data.last_name}"})
    return {k: v for k, v in person.items() if k != "_id"}


@router.get("/persons/find-by-phone")
async def find_person_by_phone(phone: str, user: dict = Depends(get_current_user)):
    """Find person by phone number"""
    _require_client_read(user)
    tenant = _tenant(user)
    normalized = normalize_phone(phone)
    person = await tenant.persons.find_one({"org_id": user["org_id"], "phone": normalized}, {"_id": 0})
    if not person:
        return {"found": False, "person": None}
    return {"found": True, "person": person}


@router.get("/persons/{person_id}")
async def get_person(person_id: str, user: dict = Depends(get_current_user)):
    """Get person by ID"""
    _require_client_read(user)
    tenant = _tenant(user)
    person = await tenant.persons.find_one({"id": person_id, "org_id": user["org_id"]}, {"_id": 0})
    if not person:
        raise HTTPException(status_code=404, detail="Person not found")
    return person


# ── BAZA-09 (R112): clients of an object are kept only by the office ──────────
# R112 (Krum, 28.11.2026): clients / counterparties are created only by Admin, Owner and
# the Accountant; the same rule applies to CHANGING them (name, VAT number, address, ...
# land on the invoice: invoice-context, import-client-invoice). The same role list as
# ``finance_permission`` (clients.py / counterparties.py / finance.py). Refused BEFORE the
# record is read, so the answer does not depend on whether the id exists. Every change
# records one canonical AuditEvent (W0-04 ``record_event`` + ``build_event``) with the
# before/after of the fields that actually changed — written only after the update, so a
# refused or no-op request leaves no event. The update stays inside the route handler, so the
# A1 tenant-access guard still sees it. FLOW-010 (clients/contacts), R1 (the data is
# copied onto invoices).
CLIENT_WRITE_ROLES = ("Admin", "Owner", "Accountant")


def _require_client_write(user: dict) -> None:
    if user.get("role") not in CLIENT_WRITE_ROLES:
        raise HTTPException(status_code=403, detail="Insufficient permissions")


def _changed_fields(record: dict, update: dict) -> dict:
    """The fields of ``update`` whose value differs from the stored record."""
    return {k: v for k, v in update.items() if v != record.get(k)}


async def _record_client_change(user: dict, entity_type: str, collection: str, record: dict,
                                changed: dict) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action=entity_type + ".updated", source_flow="FLOW-010",
        retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type=entity_type, entity_id=record["id"],
        structured_diff={"before": {k: record.get(k) for k in changed}, "after": dict(changed)},
        effective_role_assignments=[user.get("role") or ""], source_channel="api",
        tool_or_endpoint="PUT /%s/{id}" % collection))


@router.put("/persons/{person_id}")
async def update_person(person_id: str, data: PersonUpdate, user: dict = Depends(get_current_user)):
    """Update person (BAZA-09 / R112: Admin, Owner, Accountant only)"""
    _require_client_write(user)
    person = await _tenant(user).persons.get(person_id)
    if not person:
        raise HTTPException(status_code=404, detail="Person not found")
    update = {k: v.strip() if isinstance(v, str) else v for k, v in data.model_dump().items() if v is not None}
    changed = _changed_fields(person, update)
    if changed:
        await _tenant(user).persons.update_one(
            {"id": person_id}, {"$set": {**changed, "updated_at": datetime.now(timezone.utc).isoformat()}})
        await _record_client_change(user, "person", "persons", person, changed)
    return await _tenant(user).persons.get(person_id, {"_id": 0})


@router.delete("/persons/{person_id}")
async def delete_person(person_id: str, request: Request, user: dict = Depends(require_admin)):
    """Delete person (admin only)"""
    person = await _tenant(user).persons.get(person_id)
    if not person:
        raise HTTPException(status_code=404, detail="Person not found")
    project_count = await _tenant(user).projects.count({"owner_type": "person", "owner_id": person_id,
                                                       "org_id": user["org_id"]})
    if project_count > 0:
        raise HTTPException(status_code=400, detail=f"Cannot delete: person is owner of {project_count} project(s)")
    done = await guarded_identity_delete(user, request, db, collection="persons",
                                         legacy_id=person_id)
    if done is not None:
        return done
    await _tenant(user).persons.delete_one({"id": person_id, "org_id": user["org_id"]})
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════════════════
# COMPANIES (ФИРМИ) - Owners for Projects
# ══════════════════════════════════════════════════════════════════════════════

class CompanyCreate(BaseModel):
    eik: str
    name: str
    vat_number: Optional[str] = None
    mol: Optional[str] = None
    address: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    notes: Optional[str] = ""


class CompanyUpdate(BaseModel):
    name: Optional[str] = None
    vat_number: Optional[str] = None
    mol: Optional[str] = None
    address: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    notes: Optional[str] = None


@router.get("/companies")
async def list_companies(user: dict = Depends(get_current_user), q: Optional[str] = None):
    """List all companies in organization"""
    _require_client_read(user)
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    companies = await tenant.companies.find(query, {"_id": 0}).sort("name", 1).to_list(500)
    if q:
        q_lower = q.lower()
        companies = [c for c in companies if q_lower in c.get("name", "").lower() or q_lower in c.get("eik", "").lower()]
    return companies


@router.post("/companies", status_code=201)
async def create_company(data: CompanyCreate, user: dict = Depends(get_current_user)):
    """Create a new company"""
    tenant = _tenant(user)
    # FIX-PERM-04 (R112, Krum): a company (a client of an object) is created only by Admin, Owner and the Accountant.
    if user["role"] not in ["Admin", "Owner", "Accountant"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    org_id = user["org_id"]
    eik = normalize_eik(data.eik)
    if not eik:
        raise HTTPException(status_code=400, detail="EIK is required")
    existing = await tenant.companies.find_one({"org_id": org_id, "eik": eik})
    if existing:
        raise HTTPException(status_code=400, detail="Company with this EIK already exists")
    now = datetime.now(timezone.utc).isoformat()
    company = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "eik": eik,
        "name": data.name.strip(),
        "vat_number": data.vat_number.strip() if data.vat_number else None,
        "mol": data.mol.strip() if data.mol else None,
        "address": data.address.strip() if data.address else None,
        "email": data.email.strip() if data.email else None,
        "phone": normalize_phone(data.phone) if data.phone else None,
        "notes": data.notes or "",
        "created_at": now,
        "updated_at": now,
    }
    await tenant.companies.insert_one(company)
    await log_audit(org_id, user["id"], user["email"], "created", "company", company["id"], 
                    {"eik": eik, "name": data.name})
    return {k: v for k, v in company.items() if k != "_id"}


@router.get("/companies/find-by-eik")
async def find_company_by_eik(eik: str, user: dict = Depends(get_current_user)):
    """Find company by EIK"""
    _require_client_read(user)
    tenant = _tenant(user)
    normalized = normalize_eik(eik)
    company = await tenant.companies.find_one({"org_id": user["org_id"], "eik": normalized}, {"_id": 0})
    if not company:
        return {"found": False, "company": None}
    return {"found": True, "company": company}


@router.get("/companies/{company_id}")
async def get_company(company_id: str, user: dict = Depends(get_current_user)):
    """Get company by ID"""
    _require_client_read(user)
    tenant = _tenant(user)
    company = await tenant.companies.find_one({"id": company_id, "org_id": user["org_id"]}, {"_id": 0})
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")
    return company


@router.put("/companies/{company_id}")
async def update_company(company_id: str, data: CompanyUpdate, user: dict = Depends(get_current_user)):
    """Update company (BAZA-09 / R112: Admin, Owner, Accountant only)"""
    _require_client_write(user)
    company = await _tenant(user).companies.get(company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")
    update = {}
    for k, v in data.model_dump().items():
        if v is not None:
            if k == "phone" and v:
                update[k] = normalize_phone(v)
            elif isinstance(v, str):
                update[k] = v.strip()
            else:
                update[k] = v
    changed = _changed_fields(company, update)
    if changed:
        await _tenant(user).companies.update_one(
            {"id": company_id}, {"$set": {**changed, "updated_at": datetime.now(timezone.utc).isoformat()}})
        await _record_client_change(user, "company", "companies", company, changed)
    return await _tenant(user).companies.get(company_id, {"_id": 0})


@router.delete("/companies/{company_id}")
async def delete_company(company_id: str, request: Request, user: dict = Depends(require_admin)):
    """Delete company (admin only)"""
    company = await _tenant(user).companies.get(company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")
    project_count = await _tenant(user).projects.count({"owner_type": "company", "owner_id": company_id,
                                                       "org_id": user["org_id"]})
    if project_count > 0:
        raise HTTPException(status_code=400, detail=f"Cannot delete: company is owner of {project_count} project(s)")
    done = await guarded_identity_delete(user, request, db, collection="companies",
                                         legacy_id=company_id)
    if done is not None:
        return done
    await _tenant(user).companies.delete_one({"id": company_id, "org_id": user["org_id"]})
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════════════════
# PROJECT PHOTOS
# ══════════════════════════════════════════════════════════════════════════════

ALLOWED_PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp", "image/heic"]
PHOTO_RETIRED = "retired"   # PRJ-01 (FG-238): a retired photo stays, hidden from the list
MAX_PHOTO_SIZE_MB = 10


@router.get("/projects/{project_id}/photos")
async def list_project_photos(project_id: str, include_retired: bool = False,
                              user: dict = Depends(get_current_user)):
    """List all photos for a project"""
    tenant = _tenant(user)
    org_id = user["org_id"]
    project = await tenant.projects.find_one({"id": project_id, "org_id": org_id}, {"_id": 0, "id": 1})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    flt = {"project_id": project_id, "org_id": org_id}
    if not include_retired:
        flt["status"] = {"$ne": PHOTO_RETIRED}   # PRJ-01 (FG-238): retired, not deleted
    photos = await tenant.project_photos.find(flt, {"_id": 0}).sort("uploaded_at", -1).to_list(100)
    user_ids = list(set(p.get("uploaded_by") for p in photos if p.get("uploaded_by")))
    users_map = {}
    if user_ids:
        users = await tenant.users.find({"id": {"$in": user_ids}, "org_id": org_id},
                                    {"_id": 0, "id": 1, "first_name": 1, "last_name": 1}).to_list(100)
        users_map = {u["id"]: f"{u.get('first_name', '')} {u.get('last_name', '')}".strip() for u in users}
    for photo in photos:
        photo["uploader_name"] = users_map.get(photo.get("uploaded_by"), "")
    return photos


@router.post("/projects/{project_id}/photos", status_code=201)
async def upload_project_photo(
    project_id: str,
    file: UploadFile = File(...),
    note: str = Form(""),
    user: dict = Depends(get_current_user)
):
    """Upload a photo to a project"""
    tenant = _tenant(user)
    org_id = user["org_id"]
    project = await tenant.projects.find_one({"id": project_id, "org_id": org_id}, {"_id": 0, "id": 1, "name": 1})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if file.content_type not in ALLOWED_PHOTO_TYPES:
        raise HTTPException(status_code=400, detail={"error_code": "INVALID_FILE_TYPE", "message": f"Allowed: {ALLOWED_PHOTO_TYPES}"})
    content = await file.read()
    file_size = len(content)
    if file_size > MAX_PHOTO_SIZE_MB * 1024 * 1024:
        raise HTTPException(status_code=400, detail={"error_code": "FILE_TOO_LARGE", "message": f"Max {MAX_PHOTO_SIZE_MB}MB"})
    ext = file.filename.split(".")[-1] if "." in file.filename else "jpg"
    photo_id = str(uuid.uuid4())
    filename = f"project_{photo_id}.{ext}"
    upload_dir = Path("/app/backend/uploads/projects")
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_path = upload_dir / filename
    with open(file_path, "wb") as f:
        f.write(content)
    file_url = f"/api/projects/photos/file/{filename}"
    now = datetime.now(timezone.utc).isoformat()
    photo = {
        "id": photo_id,
        "org_id": org_id,
        "project_id": project_id,
        "url": file_url,
        "filename": file.filename,
        "stored_filename": filename,
        "content_type": file.content_type,
        "file_size": file_size,
        "note": note.strip() if note else "",
        "uploaded_by": user["id"],
        "uploaded_at": now,
    }
    await tenant.project_photos.insert_one(photo)
    await log_audit(org_id, user["id"], user["email"], "photo_uploaded", "project", project_id, {"photo_id": photo_id})
    result = {k: v for k, v in photo.items() if k != "_id"}
    result["uploader_name"] = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip()
    return result


@router.get("/projects/photos/file/{filename}")
async def serve_project_photo(filename: str, user: dict = Depends(get_current_user)):
    """Serve project photo file"""
    tenant = _tenant(user)
    from fastapi.responses import FileResponse
    UPLOAD_DIR = Path("/app/backend/uploads/projects")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    file_path = (UPLOAD_DIR / filename).resolve()
    if not str(file_path).startswith(str(UPLOAD_DIR.resolve())):
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    photo = await tenant.project_photos.find_one({"stored_filename": filename, "org_id": user["org_id"]}, {"_id": 0, "content_type": 1, "status": 1})
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found or access denied")
    if photo.get("status") == PHOTO_RETIRED and user.get("role") not in ("Owner", "Admin"):
        # PRJ-01 / D6: a retired photo is kept as evidence for Owner/Admin, not served to others
        raise HTTPException(status_code=404, detail="Photo not found or access denied")
    return FileResponse(file_path, media_type=photo.get("content_type", "image/jpeg"))


@router.delete("/projects/photos/{photo_id}")
async def delete_project_photo(photo_id: str, body: Optional[dict] = Body(None),
                               reason: Optional[str] = None,
                               user: dict = Depends(get_current_user),
                               idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """PRJ-01 (FG-238; FLOW-018 „НЕ … изтриване на дефектна история“; CLAUDE.md §2 rule 9,
    §4): a project photo is evidence — it is RETIRED, never deleted.

    The row stays with ``status="retired"``, the reason, who and when; the original file
    stays where it is; the default photo list no longer shows it. Same rights as before
    (the uploader, Admin or Owner); a reason (body or ``?reason=``) and an Idempotency-Key
    are required; one transaction with the canonical AuditEvent ``project.photo.retire``."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    key = lifecycle.require_key(idempotency_key)
    why = lifecycle.require_reason((body or {}).get("reason") if (body or {}).get("reason")
                                   is not None else reason)

    async def work(session):
        photo = await tenant.project_photos.find_one({"id": photo_id, "org_id": org_id},
                                                     {"_id": 0}, session=session)
        if not photo:
            raise HTTPException(status_code=404, detail="Photo not found")
        if photo.get("uploaded_by") != user["id"] and user["role"] not in ["Admin", "Owner"]:
            raise HTTPException(status_code=403, detail="Only the uploader or admin can retire this photo")
        if photo.get("status") == PHOTO_RETIRED:
            raise lifecycle.refuse(409, "PHOTO_ALREADY_RETIRED", "Снимката вече е скрита")
        now = lifecycle.now_iso()
        res = await tenant.project_photos.update_one(
            {"id": photo_id, "status": {"$ne": PHOTO_RETIRED}},
            {"$set": {"status": PHOTO_RETIRED, "retired_reason": why, "retired_at": now,
                      "retired_by": user["id"]}}, session=session)
        if res.matched_count != 1:
            raise lifecycle.refuse(409, "PHOTO_ALREADY_RETIRED", "Снимката вече е скрита")
        await lifecycle.audit(session, user, action="project.photo.retire",
                              entity_type="project_photo", entity_id=photo_id, reason=why,
                              key=key, source_flow="FLOW-029",
                              diff={"before": {"status": photo.get("status") or "active"},
                                    "after": {"status": PHOTO_RETIRED},
                                    "project_id": photo.get("project_id")})
        return {"ok": True, "retired": photo_id}

    return await lifecycle.keyed_transaction(user, key, "project.photo.retire",
                                             {"photo_id": photo_id, "reason": why}, work)


@router.get("/projects/{project_id}/invoice-context")
async def get_invoice_context(project_id: str, user: dict = Depends(get_current_user)):
    """Get pre-fill data for creating an invoice from a project context."""
    _require_client_read(user)          # BOT4-13: the client's name / ЕГН / phone
    tenant = _tenant(user)
    org_id = user["org_id"]
    project = await tenant.projects.find_one({"id": project_id, "org_id": org_id}, {"_id": 0})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    client_data = None
    owner_id = project.get("owner_id")
    owner_type = project.get("owner_type")

    if owner_id:
        if owner_type == "company":
            c = await tenant.companies.find_one({"id": owner_id, "org_id": org_id}, {"_id": 0})
            if c:
                client_data = {
                    "id": c.get("id"),
                    "name": c.get("company_name") or c.get("name", ""),
                    "tax_id": c.get("eik") or c.get("tax_id", ""),
                    "vat_number": c.get("vat_number", ""),
                    "responsible_person": c.get("mol", ""),
                    "address": c.get("address", ""),
                    "email": c.get("email", ""),
                    "phone": c.get("phone", ""),
                }
        elif owner_type == "person":
            p = await tenant.persons.find_one({"id": owner_id, "org_id": org_id}, {"_id": 0})
            if p:
                client_data = {
                    "id": p.get("id"),
                    "name": f"{p.get('first_name', '')} {p.get('last_name', '')}".strip(),
                    "tax_id": p.get("egn", ""),
                    "vat_number": "",
                    "responsible_person": "",
                    "address": p.get("address", ""),
                    "email": p.get("email", ""),
                    "phone": p.get("phone", ""),
                }
        # Fallback: check unified clients collection
        if not client_data:
            c = await tenant.clients.find_one({"id": owner_id, "org_id": org_id}, {"_id": 0})
            if c:
                client_data = {
                    "id": c.get("id"),
                    "name": c.get("company_name") or c.get("companyName") or f"{c.get('first_name', '')} {c.get('last_name', '')}".strip() or c.get("name", ""),
                    "tax_id": c.get("eik") or c.get("tax_id", ""),
                    "vat_number": c.get("vat_number") or c.get("vatNumber", ""),
                    "responsible_person": c.get("mol", ""),
                    "address": c.get("address", ""),
                    "email": c.get("email", ""),
                    "phone": c.get("phone", ""),
                }

    return {
        "project": {"id": project["id"], "code": project.get("code", ""), "name": project.get("name", "")},
        "client": client_data,
        "default_currency": "EUR",
        "default_vat_rate": 20,
    }


# ══════════════════════════════════════════════════════════════════════════════
# PROJECT DASHBOARD - Single endpoint for all card data
# ══════════════════════════════════════════════════════════════════════════════

async def _project_materials_money(tenant, org_id: str, project_id: str) -> dict:
    """WH-FIX-01 (FG-150) — the project's material cost through the shared
    canonical helper (``canonical_material_cost.project_material_cost``, the
    same number as P&L / financial results) and the input VAT of the invoice
    lines allocated to it (``project_input_vat``, the P&L VAT rule)."""
    from app.services.canonical_material_cost import (
        project_input_vat, project_material_cost,
    )
    cost = await project_material_cost(tenant, org_id, project_id)
    materials_ex_vat = round(float(cost.get("total_cost") or 0), 2)
    # PR 3 (AUDIT-2 #2, FIX-PNL-01): a subcontractor's invoice line (cost_category
    # Subcontract) left the material figure. These readers have no subcontract
    # bucket (they never read packages), so — as centralized_reports — the line
    # stays in their total as its own figure: the base of its input VAT
    # (project_input_vat counts it) and part of the expenses, counted once.
    sub_inv = round(float(cost.get("subcontract_invoice_cost") or 0), 2)
    ex_vat = round(materials_ex_vat + sub_inv, 2)
    vat = await project_input_vat(tenant, org_id, project_id)
    return {"ex_vat": ex_vat, "materials_ex_vat": materials_ex_vat,
            "subcontract_invoice_ex_vat": sub_inv,
            "vat": vat, "inc_vat": round(ex_vat + vat, 2),
            "count": len(cost.get("lines") or []), "source": cost.get("source")}


@router.get("/projects/{project_id}/dashboard")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def get_project_dashboard(project_id: str, user: dict = Depends(get_current_user)):
    """
    Get all dashboard data for a project in one call.
    Returns structured data for all 8 cards.
    """
    tenant = _tenant(user)
    org_id = user["org_id"]
    
    # ── Fetch project ───────────────────────────────────────────────────────
    # BOT4-14 (FLOW-002): the same access as GET /projects/{id} — 404 unknown, 403 not mine
    project = await _readable_project(user, project_id)
    
    # ── Card 1: Project Info ────────────────────────────────────────────────
    card_project = {
        "id": project["id"],
        "code": project.get("code", ""),
        "name": project.get("name", ""),
        "status": project.get("status", ""),
        "type": project.get("type", ""),
        "warranty_months": project.get("warranty_months"),
        "address_text": project.get("address_text", ""),
        "notes": project.get("notes", ""),
        "parent_project_id": project.get("parent_project_id"),
        # RC90 WP-12 (Р184 / FLOW-001 P-04A, P-10)
        "site_location": project.get("site_location"),
        "site_access_notes": project.get("site_access_notes", ""),
        "navigation_url": project_site.navigation_url(project),
        "pause": project.get("pause"),
        "financial_close": project.get("financial_close"),
    }
    if project_site.sees_site_contact(user):
        card_project["site_contact_name"] = project.get("site_contact_name", "")
        card_project["site_contact_phone"] = project.get("site_contact_phone", "")

    # ── Sub-projects ────────────────────────────────────────────────────
    children = await tenant.projects.find(
        {"org_id": org_id, "parent_project_id": project_id},
        {"_id": 0, "id": 1, "code": 1, "name": 1, "status": 1, "type": 1},
    ).sort("code", 1).to_list(50)

    # Parent info if this is a child
    parent_info = None
    if project.get("parent_project_id"):
        parent = await tenant.projects.find_one(
            {"id": project["parent_project_id"], "org_id": org_id},
            {"_id": 0, "id": 1, "code": 1, "name": 1},
        )
        parent_info = parent
    
    # ── Card 2: Owner/Client Info ───────────────────────────────────────────
    # For child projects, inherit shared data from parent
    effective_project = project
    if project.get("parent_project_id"):
        parent_full = await tenant.projects.find_one(
            {"id": project["parent_project_id"], "org_id": org_id},
            {"_id": 0, "owner_type": 1, "owner_id": 1, "address_text": 1,
             "structured_address": 1, "contacts": 1, "invoice_details": 1},
        )
        if parent_full:
            effective_project = {**project}
            for field in ["owner_type", "owner_id", "address_text", "structured_address", "contacts", "invoice_details"]:
                if not effective_project.get(field) and parent_full.get(field):
                    effective_project[field] = parent_full[field]

    card_client = {
        "owner_type": effective_project.get("owner_type"),
        "owner_id": effective_project.get("owner_id"),
        "owner_data": None,
    }
    
    if effective_project.get("owner_type") == "person" and effective_project.get("owner_id"):
        person = await tenant.persons.find_one({"id": effective_project["owner_id"], "org_id": org_id}, {"_id": 0})
        if person:
            card_client["owner_data"] = {
                "type": "person",
                "first_name": person.get("first_name", ""),
                "last_name": person.get("last_name", ""),
                "phone": person.get("phone", ""),
                "email": person.get("email", ""),
                "notes": person.get("notes", ""),
            }
    elif effective_project.get("owner_type") == "company" and effective_project.get("owner_id"):
        company = await tenant.companies.find_one({"id": effective_project["owner_id"], "org_id": org_id}, {"_id": 0})
        if company:
            card_client["owner_data"] = {
                "type": "company",
                "name": company.get("name", ""),
                "eik": company.get("eik", ""),
                "vat_number": company.get("vat_number", ""),
                "mol": company.get("mol", ""),
                "phone": company.get("phone", ""),
                "email": company.get("email", ""),
                "address": company.get("address", ""),
                "notes": company.get("notes", ""),
            }
    
    if card_client.get("owner_data") and not project_site.sees_site_contact(user):
        # RC90 WP-12 (Р184): no owner / phone for the worker (and every other field role)
        card_client = {"owner_type": None, "owner_id": None, "owner_data": None,
                       "contact_hidden": True}

    # ── Card 3: Progress/Timeline ───────────────────────────────────────────
    start_date = project.get("start_date")
    end_date = project.get("end_date")
    planned_days = project.get("planned_days") or 0
    
    days_total = 0
    days_elapsed = 0
    days_remaining = 0
    progress_percent = 0
    
    if start_date and end_date:
        try:
            from datetime import date
            start = date.fromisoformat(start_date[:10])
            end = date.fromisoformat(end_date[:10])
            today = date.today()
            
            days_total = (end - start).days
            if days_total > 0:
                days_elapsed = min(max((today - start).days, 0), days_total)
                days_remaining = max(days_total - days_elapsed, 0)
                progress_percent = round((days_elapsed / days_total) * 100, 1)
        except Exception as e:
            logger.warning(f"projects.py calc error: {e}")
    
    card_progress = {
        "start_date": start_date,
        "end_date": end_date,
        "planned_days": planned_days,
        "days_total": days_total,
        "days_elapsed": days_elapsed,
        "days_remaining": days_remaining,
        "progress_percent": progress_percent,
    }
    
    # ── Card 4: Team/Personnel ──────────────────────────────────────────────
    team_members = await project_team.project_rows(_team(user), [project_id], {"_id": 0},
                                                   limit=100)
    
    user_ids = [m["user_id"] for m in team_members]
    users_map = {}
    if user_ids:
        users = await tenant.users.find(
            {"id": {"$in": user_ids}},
            {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "role": 1}
        ).to_list(100)
        users_map = {u["id"]: u for u in users}
    
    team_list = []
    for m in team_members:
        u = users_map.get(m["user_id"], {})
        team_list.append({
            "user_id": m["user_id"],
            "name": f"{u.get('first_name', '')} {u.get('last_name', '')}".strip(),
            "role_in_project": m.get("role_in_project", ""),
            "system_role": u.get("role", ""),
        })
    
    # Calculate total paid salaries for this project (from payroll if exists)
    total_salaries_paid = 0
    try:
        payroll_entries = await tenant.payroll_entries.find(
            {"project_id": project_id, "org_id": org_id, "status": "Paid"},
            {"_id": 0, "net_pay": 1}
        ).to_list(1000)
        total_salaries_paid = sum(e.get("net_pay", 0) for e in payroll_entries)
    except Exception as e:
        logger.warning(f"projects.py calc error: {e}")
    
    card_team = {
        "members": team_list,
        "count": len(team_list),
        "total_salaries_paid": total_salaries_paid,
    }

    # Reported/Approved today for this project (from employee_daily_reports)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    drafts_today = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "date": today, "worker_id": {"$exists": True}},
        {"_id": 0, "worker_id": 1, "worker_name": 1, "hours": 1, "status": 1},
    ).to_list(200)

    # Also check new-style daily reports (day_entries with project_id)
    new_style_reports = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "report_date": today, "day_entries.project_id": project_id},
        {"_id": 0, "employee_id": 1, "day_entries": 1, "approval_status": 1},
    ).to_list(200)

    reported_ids = set()
    approved_ids = set()
    total_hours = 0

    # Old-style reports
    for d in drafts_today:
        reported_ids.add(d.get("worker_id"))
        total_hours += d.get("hours", 0)
        if (d.get("status") or "").upper() == "APPROVED":
            approved_ids.add(d.get("worker_id"))

    # New-style reports
    for r in new_style_reports:
        emp_id = r.get("employee_id")
        if emp_id:
            reported_ids.add(emp_id)
            if (r.get("approval_status") or "").upper() == "APPROVED":
                approved_ids.add(emp_id)
            for entry in r.get("day_entries", []):
                if entry.get("project_id") == project_id:
                    total_hours += float(entry.get("hours_worked", 0))

    card_team["reported_today"] = len(reported_ids)
    card_team["approved_today"] = len(approved_ids)
    card_team["reported_hours"] = round(total_hours, 1)

    # "На обекта днес" = attendance_entries for today (source of truth from Теренен портал → Хора)
    attendance_today = await tenant.attendance_entries.find(
        {"org_id": org_id, "project_id": project_id, "date": today,
         "status": {"$in": ["Present", "Late"]}},
        {"_id": 0, "user_id": 1},
    ).to_list(200)
    on_site_ids = set(a["user_id"] for a in attendance_today)
    # Also count reported workers as "on site" (fallback for projects without formal attendance)
    on_site_ids |= reported_ids
    card_team["on_site_today"] = len(on_site_ids)

    # Pending approval count for this project
    pending = await tenant.employee_daily_reports.count_documents(
        {"org_id": org_id, "project_id": project_id, "status": "SUBMITTED"}
    )
    card_team["pending_approval"] = pending
    
    # ── Card 5: Invoices ────────────────────────────────────────────────────
    # Source of truth: invoice.paid_amount, invoice.remaining_amount, invoice.total
    invoices = await tenant.invoices.find(
        {"project_id": project_id, "org_id": org_id},
        {"_id": 0}
    ).sort("created_at", -1).to_list(500)
    
    invoice_list = []
    totals_paid = 0
    totals_unpaid = 0
    # F-81-03: client money in (Issued) vs money paid to suppliers (Received) —
    # the card keeps both as document turnover; only the Issued part is income.
    totals_paid_issued = 0
    totals_paid_received = 0
    totals_proforma_future = 0
    totals_subtotal = 0
    totals_vat = 0
    totals_total = 0
    
    # Batch-fetch all payment allocations for this project's invoices
    invoice_ids = [inv.get("id") for inv in invoices if inv.get("id")]
    all_allocations = []
    if invoice_ids:
        all_allocations = await tenant.payment_allocations.find(  # PAY-01: cancelled ones are history
            active_allocations({"invoice_id": {"$in": invoice_ids}}),
            {"_id": 0}
        ).sort("allocated_at", -1).to_list(2000)
    
    # Batch-fetch all related finance_payments
    payment_ids = list(set(a.get("payment_id") for a in all_allocations if a.get("payment_id")))
    payments_map = {}
    if payment_ids:
        fp_list = await tenant.finance_payments.find(
            {"id": {"$in": payment_ids}},
            {"_id": 0, "id": 1, "date": 1, "method": 1, "reference": 1, "note": 1}
        ).to_list(2000)
        payments_map = {fp["id"]: fp for fp in fp_list}
    
    # Group allocations by invoice_id
    alloc_by_invoice = {}
    for a in all_allocations:
        inv_id = a.get("invoice_id")
        if inv_id not in alloc_by_invoice:
            alloc_by_invoice[inv_id] = []
        fp = payments_map.get(a.get("payment_id"), {})
        alloc_by_invoice[inv_id].append({
            "id": a.get("id"),
            "amount": a.get("amount_allocated", 0),
            "date": fp.get("date"),
            "method": fp.get("method"),
            "reference": fp.get("reference"),
            "note": fp.get("note"),
        })
    
    for inv in invoices:
        subtotal = inv.get("subtotal", 0) or 0
        vat_amount = inv.get("vat_amount", 0) or 0
        total = inv.get("total", 0) or 0
        paid_amount = inv.get("paid_amount", 0) or 0
        remaining_amount = inv.get("remaining_amount", total) if inv.get("remaining_amount") is not None else total
        
        # Skip cancelled invoices from financial totals
        if inv.get("status") != "Cancelled":
            if (inv.get("kind") or "Invoice") == "Proforma":
                # Proforma = future receivable, kept out of P&L revenue
                totals_proforma_future += remaining_amount
            else:
                totals_paid += paid_amount
                if inv.get("direction") == "Issued":
                    totals_paid_issued += paid_amount
                elif inv.get("direction") == "Received":
                    totals_paid_received += paid_amount
                totals_unpaid += remaining_amount
                totals_subtotal += subtotal
                totals_vat += vat_amount
            totals_total += total
        
        inv_id = inv.get("id")
        invoice_list.append({
            "id": inv_id,
            "invoice_no": inv.get("invoice_no", ""),
            "direction": inv.get("direction", "Issued"),
            "lines_count": len(inv.get("lines", [])),
            "client_name": inv.get("counterparty_name", ""),
            "project_code": project.get("code", ""),
            "issue_date": inv.get("issue_date"),
            "due_date": inv.get("due_date"),
            "currency": inv.get("currency") or "EUR",  # FIX-SEC-06: models.finance default
            "vat_percent": inv.get("vat_percent", 20),
            "subtotal": subtotal,
            "vat_amount": vat_amount,
            "total": total,
            "paid_amount": paid_amount,
            # FIX-INV-01: the paid proforma advance offset against this invoice (not a payment)
            "advance_offset_amount": inv.get("advance_offset_amount", 0) or 0,
            "remaining_amount": remaining_amount,
            "status": inv.get("status", "Draft"),
            "payments": alloc_by_invoice.get(inv_id, []),
        })
    
    card_invoices = {
        "invoices": invoice_list,
        "count": len(invoice_list),
        "totals": {
            "subtotal": round(totals_subtotal, 2),
            "vat": round(totals_vat, 2),
            "total": round(totals_total, 2),
            "paid": round(totals_paid, 2),
            "paid_issued": round(totals_paid_issued, 2),       # F-81-03: client money in
            "paid_received": round(totals_paid_received, 2),   # F-81-03: paid to suppliers
            "unpaid": round(totals_unpaid, 2),
            "proforma_future": round(totals_proforma_future, 2),
        },
    }
    
    # ── Card 6: Offers ──────────────────────────────────────────────────────
    offers = await tenant.offers.find(
        {"project_id": project_id, "org_id": org_id, "status": "Accepted"},
        {"_id": 0, "total_ex_vat": 1, "total_vat": 1, "total_inc_vat": 1}
    ).to_list(500)
    
    offers_ex_vat = sum(o.get("total_ex_vat", 0) or 0 for o in offers)
    offers_vat = sum(o.get("total_vat", 0) or 0 for o in offers)
    offers_inc_vat = sum(o.get("total_inc_vat", 0) or 0 for o in offers)
    
    # Extra offers for this project
    all_offers = await tenant.offers.find(
        {"project_id": project_id, "org_id": org_id},
        {"_id": 0, "id": 1, "offer_no": 1, "title": 1, "status": 1, "offer_type": 1,
         "version": 1, "total": 1, "subtotal": 1, "currency": 1,
         "sent_at": 1, "accepted_at": 1, "created_at": 1, "review_token": 1,
         "lines": 1}
    ).sort("created_at", -1).to_list(100)
    
    extra_offers = [o for o in all_offers if o.get("offer_type") == "extra"]
    accepted_offers = [o for o in all_offers if o.get("status") == "Accepted"]
    accepted_lines = sum(len(o.get("lines", o.get("offer_lines", o.get("items", [])))) for o in accepted_offers)
    accepted_value = round(sum(float(o.get("subtotal", 0) or 0) for o in accepted_offers), 2)
    
    # Strip lines from the list response to save bandwidth
    for o in all_offers:
        o.pop("lines", None)
    
    card_offers = {
        "approved_count": len(offers),
        "accepted_count": len(accepted_offers),
        "accepted_lines": accepted_lines,
        "accepted_value": accepted_value,
        "total_ex_vat": offers_ex_vat,
        "total_vat": offers_vat,
        "total_inc_vat": offers_inc_vat,
        "extra_offers": extra_offers,
    }
    
    # ── Card 7: Materials (Warehouse) ───────────────────────────────────────
    # Check if warehouse_transactions collection exists
    materials_ex_vat = 0
    materials_vat = 0
    materials_inc_vat = 0
    
    # WH-FIX-01 (FG-150): the ONE project material-cost helper every finance
    # report uses (canonical ledger + Р13 legacy split + Path B) — the legacy
    # `warehouse_transactions.total_ex_vat` field is carried by no canonical
    # row, so the card showed 0. No silent fallback: an error propagates.
    mat = await _project_materials_money(tenant, org_id, project_id)
    materials_ex_vat, materials_vat, materials_inc_vat = (
        mat["ex_vat"], mat["vat"], mat["inc_vat"])
    card_materials = {
        "total_ex_vat": materials_ex_vat,
        "total_vat": materials_vat,
        "total_inc_vat": materials_inc_vat,
        # PR 3: the breakdown of total_ex_vat (the base of total_vat)
        "materials_ex_vat": mat["materials_ex_vat"],
        "subcontract_invoice_ex_vat": mat["subcontract_invoice_ex_vat"],
        "source": mat["source"],
    }
    
    # ── Card 8: Balance ─────────────────────────────────────────────────────
    # Income = actual paid amounts of SALES invoices (source of truth: paid_amount).
    # F-81-03: a payment TO a supplier (Received) is cash out, never income; the
    # supplier cost reaches this card through materials, not through income.
    income = totals_paid_issued
    
    # Check for project payments (additional income)
    try:
        payments = await tenant.project_payments.find(
            {"project_id": project_id, "org_id": org_id, "type": "incoming"},
            {"_id": 0, "amount": 1}
        ).to_list(1000)
        income += sum(p.get("amount", 0) or 0 for p in payments)
    except Exception as e:
        logger.warning(f"projects.py calc error: {e}")
    
    # Expenses = salaries + materials
    expenses = total_salaries_paid + materials_inc_vat
    
    card_balance = {
        "income": income,
        "expenses": expenses,
        "balance": income - expenses,
    }
    
    # ── Return all cards ────────────────────────────────────────────────────
    return {
        "project": card_project,
        "client": card_client,
        "progress": card_progress,
        "team": card_team,
        "invoices": card_invoices,
        "offers": card_offers,
        "materials": card_materials,
        "balance": card_balance,
        "sub_projects": children,
        "parent_project": parent_info,
    }



# ── Project pending reports (for inline approve) ──────────────────

@router.get("/projects/{project_id}/pending-reports")
async def get_project_pending_reports(project_id: str, user: dict = Depends(get_current_user)):
    """Reports submitted for this project, awaiting approval."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    reports = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id,
         "status": "SUBMITTED", "worker_id": {"$exists": True}},
        {"_id": 0, "id": 1, "worker_id": 1, "worker_name": 1, "date": 1,
         "hours": 1, "smr_type": 1, "notes": 1, "status": 1, "created_at": 1},
    ).sort("date", -1).to_list(100)
    return {"items": reports, "total": len(reports)}



# ── Cyrillic auto-letter sub-project creation ─────────────────────
CYRILLIC_LETTERS = "АБВГДЕЖЗИКЛМНОПРСТУФХЦЧШЩЪЬЮЯ"


class CreateSubProjectRequest(BaseModel):
    name: str  # Name for the NEW sub-project (Б, В, Г...)


# ── New: Wrap-in-group (без миграция) ─────────────────────────────
class WrapInGroupRequest(BaseModel):
    group_name: Optional[str] = None  # default = името на обекта
    new_subproject_name: str  # име на новия празен под-обект


class AddSubProjectRequest(BaseModel):
    name: str  # име на новия празен под-обект към съществуваща шапка


@router.post("/projects/{project_id}/create-sub-project", status_code=201)
async def create_sub_project(project_id: str, data: CreateSubProjectRequest, user: dict = Depends(get_current_user)):
    """
    Auto-letter sub-project creation with Cyrillic suffixes.
    First call: original → child А (migrates data), new empty child Б.
    Subsequent calls: new child В, Г, Д...
    """
    tenant = _tenant(user)
    # FIX-PERM-04 (R111, Krum): only Admin or Owner create an object (also a sub-object / group).
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    org_id = user["org_id"]
    parent = await tenant.projects.find_one({"id": project_id, "org_id": org_id}, {"_id": 0})
    if not parent:
        raise HTTPException(status_code=404, detail="Project not found")

    if parent.get("type") == WARRANTY_TYPE:
        # PRJ-01 / FG-252 (P-13, R54-1): a child of a legacy Warranty project would be a NEW
        # Warranty project — refused before anything is written.
        raise _warranty_in_original()

    # Don't allow nested sub-projects (a child can't have children)
    if parent.get("parent_project_id"):
        raise HTTPException(status_code=400, detail="Под-обект не може да има собствени под-обекти")

    now = datetime.now(timezone.utc).isoformat()
    existing_children = await tenant.projects.find(
        {"org_id": org_id, "parent_project_id": project_id},
        {"_id": 0, "id": 1, "code": 1},
    ).sort("created_at", 1).to_list(50)

    parent_code = parent.get("code", "")

    # Auto-rename legacy children that don't have Cyrillic letter codes
    for idx, child in enumerate(existing_children):
        child_code = child.get("code", "")
        last_part = child_code.split("-")[-1] if "-" in child_code else ""
        if last_part not in CYRILLIC_LETTERS:
            new_letter = CYRILLIC_LETTERS[idx] if idx < len(CYRILLIC_LETTERS) else f"_{idx+1}"
            new_code = f"{parent_code}-{new_letter}"
            # PRJ-01 / FG-273: a code change is never silent — the rename and its canonical
            # AuditEvent ``project.code_change`` commit together.
            old_code = child_code

            async def rename(session, child=child, new_code=new_code, old_code=old_code):
                res = await tenant.projects.update_one(
                    {"id": child["id"], "code": old_code},
                    {"$set": {"code": new_code, "updated_at": now}}, session=session)
                if res.modified_count == 1:
                    await lifecycle.audit(
                        session, user, action="project.code_change", entity_type="project",
                        entity_id=child["id"], key=None,
                        reason="create-sub-project: буквен код на под-обекта под %s" % parent_code,
                        diff={"before": {"code": old_code}, "after": {"code": new_code},
                              "parent_project_id": project_id})

            from app.services.auth_tx import run_in_transaction
            await run_in_transaction(db, rename)
            child["code"] = new_code

    results = {"parent_id": project_id, "children_created": []}

    if len(existing_children) == 0:
        # ══ FIRST TIME: Migrate original → child А, create child Б ══

        # --- Child А: clone of original with all operational data ---
        child_a_id = str(uuid.uuid4())
        child_a_code = f"{parent_code}-А"
        child_a = {
            "id": child_a_id,
            "org_id": org_id,
            "code": child_a_code,
            "name": parent.get("name", ""),
            "status": parent.get("status", "Active"),
            "type": parent.get("type", "Billable"),
            "start_date": parent.get("start_date"),
            "end_date": parent.get("end_date"),
            "planned_days": parent.get("planned_days"),
            "budget_planned": parent.get("budget_planned"),
            "default_site_manager_id": parent.get("default_site_manager_id"),
            "tags": parent.get("tags", []),
            "notes": parent.get("notes", ""),
            "warranty_months": parent.get("warranty_months"),
            "object_type": parent.get("object_type"),
            # Shared data inherited from parent (not stored on child)
            "parent_project_id": project_id,
            "created_at": now,
            "updated_at": now,
        }
        await tenant.projects.insert_one(child_a)

        # --- Migrate operational data from parent → child А ---
        collections_to_migrate = [
            ("invoices", "project_id"),
            ("offers", "project_id"),
            ("employee_daily_reports", "project_id"),
            ("extra_works", "project_id"),
            ("payroll_payment_allocations", "project_id"),
            # WH-FIX-01 (FG-193, FLOW-009 / CLAUDE.md §2.9): the warehouse
            # ledger (`warehouse_transactions`) is NOT rewritten here. Its rows
            # are append-only and written only by the canonical command
            # service; their projections (material_entries, warehouse_batches)
            # stay on the parent, and a subproject's canonical project IS its
            # parent (5C-C26d, FG-38). Sub-project А inherits the warehouse
            # history through `parent_project_id` — a relation, no rewrite.
            ("subcontractor_payments", "project_id"),
        ]
        migration_log = {}
        for coll_name, field in collections_to_migrate:
            # W0-03E-A2C: a scoped view, so the update_many below cannot be
            # widened by forgetting the tenant in one of these collections.
            coll = tenant.collection(coll_name)
            result = await coll.update_many(
                {field: project_id, "org_id": org_id},
                {"$set": {field: child_a_id, "updated_at": now}},
            )
            if result.modified_count > 0:
                migration_log[coll_name] = result.modified_count

        kept = await tenant.warehouse_transactions.count_documents(
            {"project_id": project_id, "org_id": org_id})
        if kept:
            migration_log["warehouse_transactions_kept_on_parent"] = kept

        # Work sessions use site_id instead of project_id
        ws_result = await tenant.work_sessions.update_many(
            {"site_id": project_id, "org_id": org_id},
            {"$set": {"site_id": child_a_id, "updated_at": now}},
        )
        if ws_result.modified_count > 0:
            migration_log["work_sessions"] = ws_result.modified_count

        # Contract payments also use site_id
        cp_result = await tenant.contract_payments.update_many(
            {"site_id": project_id, "org_id": org_id},
            {"$set": {"site_id": child_a_id, "updated_at": now}},
        )
        if cp_result.modified_count > 0:
            migration_log["contract_payments"] = cp_result.modified_count

        # Project team: clone (not move) so parent can still display
        team_tenant = _team(user)
        team_members = await team_tenant.collection("project_team").find(
            {"project_id": project_id}, {"_id": 0}).to_list(100)
        for tm in team_members:
            # W0-03E-A2: the clone is stamped from the active tenant, and the
            # source rows were read inside it, so a foreign row is never cloned.
            await project_team.add_member(
                team_tenant, member_id=str(uuid.uuid4()), project_id=child_a_id,
                user_id=tm.get("user_id"), role_in_project=tm.get("role_in_project"),
                active=tm.get("active", True), from_date=tm.get("from_date"),
                to_date=tm.get("to_date"))
        if team_members:
            migration_log["project_team_cloned"] = len(team_members)

        results["children_created"].append({
            "id": child_a_id, "code": child_a_code,
            "name": child_a.get("name"), "letter": "А",
            "migration": migration_log,
        })

        # --- Child Б: new empty sub-project ---
        child_b_id = str(uuid.uuid4())
        child_b_code = f"{parent_code}-Б"
        child_b = {
            "id": child_b_id,
            "org_id": org_id,
            "code": child_b_code,
            "name": data.name,
            "status": "Draft",
            "type": parent.get("type", "Billable"),
            "start_date": None,
            "end_date": None,
            "planned_days": None,
            "budget_planned": None,
            "default_site_manager_id": None,
            "tags": [],
            "notes": "",
            "warranty_months": parent.get("warranty_months"),
            "object_type": parent.get("object_type"),
            "parent_project_id": project_id,
            "created_at": now,
            "updated_at": now,
        }
        await tenant.projects.insert_one(child_b)
        results["children_created"].append({
            "id": child_b_id, "code": child_b_code,
            "name": data.name, "letter": "Б",
        })

        # Mark parent as wrapper (clear operational budget, keep shared data)
        await tenant.projects.update_one(
            {"id": project_id},
            {"$set": {"updated_at": now, "is_parent": True}},
        )

        await log_audit(org_id, user["id"], user["email"], "split_to_subprojects", "project", project_id,
                        {"child_a": child_a_code, "child_b": child_b_code, "migration": migration_log})

    else:
        # ══ SUBSEQUENT: Just add next letter ══
        next_idx = len(existing_children)
        if next_idx >= len(CYRILLIC_LETTERS):
            raise HTTPException(status_code=400, detail="Максимален брой под-обекти достигнат")

        letter = CYRILLIC_LETTERS[next_idx]
        new_child_id = str(uuid.uuid4())
        new_child_code = f"{parent_code}-{letter}"

        # Check code uniqueness
        if await tenant.projects.find_one({"org_id": org_id, "code": new_child_code}):
            raise HTTPException(status_code=400, detail=f"Код {new_child_code} вече съществува")

        new_child = {
            "id": new_child_id,
            "org_id": org_id,
            "code": new_child_code,
            "name": data.name,
            "status": "Draft",
            "type": parent.get("type", "Billable"),
            "start_date": None,
            "end_date": None,
            "planned_days": None,
            "budget_planned": None,
            "default_site_manager_id": None,
            "tags": [],
            "notes": "",
            "warranty_months": parent.get("warranty_months"),
            "object_type": parent.get("object_type"),
            "parent_project_id": project_id,
            "created_at": now,
            "updated_at": now,
        }
        await tenant.projects.insert_one(new_child)
        results["children_created"].append({
            "id": new_child_id, "code": new_child_code,
            "name": data.name, "letter": letter,
        })

        await log_audit(org_id, user["id"], user["email"], "created_subproject", "project", project_id,
                        {"child": new_child_code, "letter": letter})

    return results


# ── Wrap-in-group: преобразува съществуващ обект в шапка БЕЗ миграция ─
@router.post("/projects/{project_id}/wrap-in-group", status_code=201)
async def wrap_in_group(project_id: str, data: WrapInGroupRequest, user: dict = Depends(get_current_user)):
    """
    Wraps an existing project as a sub-project under a NEW group (parent).
    NO DATA MIGRATION — existing project keeps all its data, just gets a parent.
    Creates: new empty group (parent) + reassigns existing project as child + new empty sub-project.
    """
    tenant = _tenant(user)
    # FIX-PERM-04 (R111, Krum): only Admin or Owner create an object (also a sub-object / group).
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    org_id = user["org_id"]
    project = await tenant.projects.find_one({"id": project_id, "org_id": org_id}, {"_id": 0})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.get("type") == WARRANTY_TYPE:
        raise _warranty_in_original()   # PRJ-01 / FG-252: no new Warranty group or sibling
    if project.get("parent_project_id"):
        raise HTTPException(status_code=400, detail="Този обект вече е под-обект на друг")

    has_children = await tenant.projects.count_documents(
        {"parent_project_id": project_id, "org_id": org_id}
    )
    if has_children > 0:
        raise HTTPException(status_code=400, detail="Този обект вече е шапка с под-обекти")

    if not data.new_subproject_name or not data.new_subproject_name.strip():
        raise HTTPException(status_code=400, detail="Името на новия под-обект е задължително")

    now = datetime.now(timezone.utc).isoformat()
    group_name = (data.group_name or "").strip() or project.get("name", "Шапка")

    # 1) Създаваме нова шапка (parent) — празна обвивка
    group_id = str(uuid.uuid4())
    parent_code = project.get("code", "")
    group_code = f"{parent_code}-Г" if parent_code else None

    group_doc = {
        "id": group_id,
        "org_id": org_id,
        "code": group_code,
        "name": group_name,
        "status": project.get("status", "Active"),
        "type": project.get("type", "Billable"),
        "is_group": True,
        "client_id": project.get("client_id"),
        "owner_id": project.get("owner_id"),
        "owner_type": project.get("owner_type"),
        "address_text": project.get("address_text"),
        "object_type": project.get("object_type"),
        "tags": project.get("tags", []),
        "notes": "",
        "created_at": now,
        "updated_at": now,
        "created_by": user.get("id"),
    }
    await tenant.projects.insert_one(group_doc)

    # 2) Existing project става child под шапката — БЕЗ ДА ПИПАМЕ ДРУГИ ДАННИ
    # PRJ-01 / FG-279: the parent change and its canonical AuditEvent commit together.
    async def reparent(session):
        res = await tenant.projects.update_one(
            {"id": project_id, "org_id": org_id, "parent_project_id": project.get("parent_project_id")},
            {"$set": {"parent_project_id": group_id, "updated_at": now}}, session=session)
        if res.modified_count != 1:
            raise lifecycle.refuse(409, "PROJECT_CHANGED", "Обектът току-що се промени")
        await lifecycle.audit(session, user, action="project.parent_change", entity_type="project",
                              entity_id=project_id, key=None, reason="wrap-in-group",
                              diff={"before": {"parent_project_id": project.get("parent_project_id")},
                                    "after": {"parent_project_id": group_id}})

    from app.services.auth_tx import run_in_transaction
    await run_in_transaction(db, reparent)

    # 3) Създаваме нов празен под-обект (втори брат)
    new_sub_id = str(uuid.uuid4())
    new_sub_code = f"{parent_code}-2" if parent_code else None
    new_sub_doc = {
        "id": new_sub_id,
        "org_id": org_id,
        "code": new_sub_code,
        "name": data.new_subproject_name.strip(),
        "status": "Active",
        "type": project.get("type", "Billable"),
        "client_id": project.get("client_id"),
        "owner_id": project.get("owner_id"),
        "owner_type": project.get("owner_type"),
        "address_text": project.get("address_text"),
        "parent_project_id": group_id,
        "created_at": now,
        "updated_at": now,
        "created_by": user.get("id"),
    }
    await tenant.projects.insert_one(new_sub_doc)

    return {
        "ok": True,
        "group_id": group_id,
        "group_name": group_name,
        "group_code": group_code,
        "existing_child_id": project_id,
        "existing_child_name": project.get("name", ""),
        "new_subproject_id": new_sub_id,
        "new_subproject_name": data.new_subproject_name.strip(),
        "new_subproject_code": new_sub_code,
    }


# ── Add sub-project to existing group ───────────────────────────────
@router.post("/projects/{group_id}/add-subproject", status_code=201)
async def add_subproject_to_group(group_id: str, data: AddSubProjectRequest, user: dict = Depends(get_current_user)):
    """
    Add a new empty sub-project to an existing group (parent project).
    """
    tenant = _tenant(user)
    # FIX-PERM-04 (R111, Krum): only Admin or Owner create an object (also a sub-object / group).
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    org_id = user["org_id"]
    group = await tenant.projects.find_one({"id": group_id, "org_id": org_id}, {"_id": 0})
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    if group.get("type") == WARRANTY_TYPE:
        raise _warranty_in_original()   # PRJ-01 / FG-252: no new Warranty sub-project
    if group.get("parent_project_id"):
        raise HTTPException(status_code=400, detail="Този обект е под-обект, не може да има деца")

    if not data.name or not data.name.strip():
        raise HTTPException(status_code=400, detail="Името е задължително")

    now = datetime.now(timezone.utc).isoformat()
    children_count = await tenant.projects.count_documents(
        {"parent_project_id": group_id, "org_id": org_id}
    )

    new_sub_id = str(uuid.uuid4())
    group_code = group.get("code", "")
    new_sub_code = f"{group_code}-{children_count + 1}" if group_code else None

    new_sub_doc = {
        "id": new_sub_id,
        "org_id": org_id,
        "code": new_sub_code,
        "name": data.name.strip(),
        "status": "Active",
        "type": group.get("type", "Billable"),
        "client_id": group.get("client_id"),
        "owner_id": group.get("owner_id"),
        "owner_type": group.get("owner_type"),
        "address_text": group.get("address_text"),
        "parent_project_id": group_id,
        "created_at": now,
        "updated_at": now,
        "created_by": user.get("id"),
    }
    await tenant.projects.insert_one(new_sub_doc)

    return {
        "ok": True,
        "new_subproject_id": new_sub_id,
        "new_subproject_name": data.name.strip(),
        "new_subproject_code": new_sub_code,
        "group_id": group_id,
        "siblings_count": children_count + 1,
    }


# ── Site Workers (filtered shortlist, no new table) ────────────────

@router.get("/projects/{project_id}/site-workers")
@strip_money_for_non_finance   # SEC-02-B (R20-5M)
async def get_site_workers(project_id: str, user: dict = Depends(get_current_user)):
    """
    Historical shortlist of workers who have been on this site.
    Source: employee_daily_reports + attendance_entries + work_sessions.
    No new table — pure filtered extraction.
    """
    tenant = _tenant(user)
    org_id = user["org_id"]
    from collections import defaultdict

    worker_data = defaultdict(lambda: {
        "first_date": "9999-99-99", "last_date": "0000-00-00",
        "days": set(), "report_count": 0, "total_hours": 0,
        "total_earned": 0, "name": "",
    })

    # A) From employee_daily_reports (new-style flat)
    reports = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "project_id": project_id, "worker_id": {"$exists": True}},
        {"_id": 0, "worker_id": 1, "worker_name": 1, "date": 1, "hours": 1},
    ).to_list(5000)
    for r in reports:
        wid = r.get("worker_id", "")
        if not wid:
            continue
        d = r.get("date", "")
        h = float(r.get("hours", 0))
        wd = worker_data[wid]
        if d:
            wd["days"].add(d)
            if d < wd["first_date"]:
                wd["first_date"] = d
            if d > wd["last_date"]:
                wd["last_date"] = d
        wd["report_count"] += 1
        wd["total_hours"] += h
        if r.get("worker_name"):
            wd["name"] = r["worker_name"]

    # B) From old-style daily reports (day_entries with project_id)
    old_reports = await tenant.employee_daily_reports.find(
        {"org_id": org_id, "day_entries.project_id": project_id, "employee_id": {"$exists": True}},
        {"_id": 0, "employee_id": 1, "report_date": 1, "day_entries": 1},
    ).to_list(2000)
    for r in old_reports:
        wid = r.get("employee_id", "")
        if not wid:
            continue
        d = r.get("report_date", "")
        wd = worker_data[wid]
        if d:
            wd["days"].add(d)
            if d < wd["first_date"]:
                wd["first_date"] = d
            if d > wd["last_date"]:
                wd["last_date"] = d
        for entry in r.get("day_entries", []):
            if entry.get("project_id") == project_id:
                wd["total_hours"] += float(entry.get("hours_worked", 0))
                wd["report_count"] += 1

    # C) Earned — LAB-R96 step 3b (Р100): the approved labor lines of this site (both stored
    # formats, the pay run's formula) + the old clock sessions as before (Р101), each visible;
    # the approval work_sessions are the same approved lines and are not added on top.
    from app.services.labor_cost_reader import labor_lines, clock_sessions
    for ln in await labor_lines(org_id, project_id=project_id):
        wid = ln["worker_id"]
        if not wid:
            continue
        wd = worker_data[wid]
        if ln["state"] == "reported":
            wd["earned_forecast"] = wd.get("earned_forecast", 0) + ln["cost"]
            continue
        wd["total_earned"] += ln["cost"]
        wd["earned_approved"] = wd.get("earned_approved", 0) + ln["cost"]
        wd["approved_hours"] = wd.get("approved_hours", 0) + ln["hours"]
    sessions = await clock_sessions(org_id, project_id=project_id)
    for s in sessions:
        wid = s.get("worker_id", "")
        if not wid:
            continue
        wd = worker_data[wid]
        wd["total_earned"] += s["cost"]
        wd["earned_clock_legacy"] = wd.get("earned_clock_legacy", 0) + s["cost"]
        d = s.get("date") or ""
        if d:
            wd["days"].add(d)
            if d < wd["first_date"]:
                wd["first_date"] = d
            if d > wd["last_date"]:
                wd["last_date"] = d
        if s.get("worker_name"):
            wd["name"] = s["worker_name"]

    # D) From attendance_entries
    att_entries = await tenant.attendance_entries.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "user_id": 1, "date": 1},
    ).to_list(5000)
    for a in att_entries:
        wid = a.get("user_id", "")
        if not wid:
            continue
        d = a.get("date", "")
        wd = worker_data[wid]
        if d:
            wd["days"].add(d)
            if d < wd["first_date"]:
                wd["first_date"] = d
            if d > wd["last_date"]:
                wd["last_date"] = d

    if not worker_data:
        return {"workers": [], "total": 0}

    # Enrich with user info + active status
    all_wids = list(worker_data.keys())
    users = await tenant.users.find(
        {"id": {"$in": all_wids}},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "avatar_url": 1, "role": 1},
    ).to_list(300)
    user_map = {u["id"]: u for u in users}

    profiles = await tenant.employee_profiles.find(
        {"org_id": org_id, "user_id": {"$in": all_wids}},
        {"_id": 0, "user_id": 1, "position": 1, "active": 1},
    ).to_list(300)
    prof_map = {p["user_id"]: p for p in profiles}

    result = []
    for wid, wd in worker_data.items():
        u = user_map.get(wid, {})
        prof = prof_map.get(wid, {})
        name = wd["name"] or f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
        is_active = prof.get("active", True) if prof else True

        result.append({
            "worker_id": wid,
            "worker_name": name,
            "avatar_url": u.get("avatar_url"),
            "position": prof.get("position", ""),
            "is_active": is_active,
            "first_date": wd["first_date"] if wd["first_date"] != "9999-99-99" else None,
            "last_date": wd["last_date"] if wd["last_date"] != "0000-00-00" else None,
            "days_count": len(wd["days"]),
            "report_count": wd["report_count"],
            "total_hours": round(wd["total_hours"], 1),
            "total_earned": round(wd["total_earned"], 2),
            # LAB-R96 step 3b: the parts of total_earned + the reported (not counted) forecast
            "earned_approved": round(wd.get("earned_approved", 0), 2),
            "approved_hours": round(wd.get("approved_hours", 0), 2),
            "earned_clock_legacy": round(wd.get("earned_clock_legacy", 0), 2),
            "earned_forecast": round(wd.get("earned_forecast", 0), 2),
        })

    result.sort(key=lambda x: x["days_count"], reverse=True)
    return {"workers": result, "total": len(result)}


# ── Parent aggregate (own + children, read-only) ──────────────────

@router.get("/projects/{project_id}/aggregate")
async def get_project_aggregate(project_id: str, user: dict = Depends(get_current_user)):
    """Read-only aggregate: own data + all children data (a child includes its warranty
    sub-projects — R60, FG-280)."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not await tenant.projects.get(project_id, {"_id": 0, "id": 1}):
        # PRJ-01 / FG-280: another tenant's (or an unknown) project is not found here
        raise HTTPException(status_code=404, detail="Project not found")

    # Get all project IDs (parent + children)
    children = await tenant.projects.find(
        {"org_id": org_id, "parent_project_id": project_id},
        {"_id": 0, "id": 1, "name": 1, "code": 1, "status": 1},
    ).to_list(50)
    child_ids = [c["id"] for c in children]

    if not child_ids:
        return {"has_children": False}

    # PRJ-01 / FG-280 (R60): a legacy warranty project may sit one level BELOW a child (the
    # only second level allowed); its data rolls up to that child, then to this project.
    warranty_kids = await tenant.projects.find(
        {"org_id": org_id, "type": WARRANTY_TYPE, "parent_project_id": {"$in": child_ids}},
        {"_id": 0, "id": 1, "parent_project_id": 1}).to_list(500)
    group = {cid: [cid] for cid in child_ids}
    for w in warranty_kids:
        group[w["parent_project_id"]].append(w["id"])
    subtree_ids = [pid for cid in child_ids for pid in group[cid]]

    # ── Team ──
    async def count_team(pid):
        # W0-03E-A2: one relation accessor; the tenant predicate is applied last.
        return await _team(user).collection("project_team").count({"project_id": pid})

    async def count_reported(pid):
        reps = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "project_id": pid, "date": today, "worker_id": {"$exists": True}},
            {"_id": 0, "worker_id": 1, "status": 1, "hours": 1},
        ).to_list(200)
        reported = len(set(r.get("worker_id") for r in reps))
        approved = len(set(r.get("worker_id") for r in reps if (r.get("status") or "").upper() == "APPROVED"))
        hours = round(sum(r.get("hours", 0) for r in reps), 1)
        return {"reported": reported, "approved": approved, "hours": hours}

    own_team = await count_team(project_id)
    own_rpt = await count_reported(project_id)
    child_team = 0
    child_rpt = {"reported": 0, "approved": 0, "hours": 0}
    per_child = {}
    for c in children:
        cid = c["id"]
        ct, cr = 0, {"reported": 0, "approved": 0, "hours": 0}
        for gid in group[cid]:
            ct += await count_team(gid)
            r_ = await count_reported(gid)
            cr = {k: cr[k] + r_[k] for k in cr}
        child_team += ct
        child_rpt["reported"] += cr["reported"]
        child_rpt["approved"] += cr["approved"]
        child_rpt["hours"] += cr["hours"]
        per_child[cid] = {"team": {"count": ct, **cr}}

    # ── Invoices ──
    async def count_invoices(pids):
        invs = await tenant.invoices.find(
            {"org_id": org_id, "project_id": {"$in": pids}, "direction": "Issued"},  # WH81-03: revenue = Issued only (a supplier invoice is a cost, not revenue)
            {"_id": 0, "total": 1, "paid_amount": 1, "status": 1, "due_date": 1, "kind": 1,
             "advance_offset_amount": 1},
        ).to_list(500)
        # FIX-INV-01: what is due on a final invoice = total − its payments − offset advance
        from app.services.advance_offset import amount_due
        # Proformas are future receivables, not P&L revenue — kept out of invoiced/paid
        real = [i for i in invs if (i.get("kind") or "Invoice") != "Proforma"]
        profs = [i for i in invs if (i.get("kind") or "Invoice") == "Proforma"]
        count = len(real)
        invoiced = round(sum(i.get("total", 0) for i in real if i.get("status") not in ["Draft", "Cancelled"]), 2)
        paid = round(sum(i.get("paid_amount", 0) or 0 for i in real), 2)
        unpaid = round(sum(amount_due(i) for i in real if i.get("status") not in ["Draft", "Cancelled"]), 2)
        overdue = round(sum(
            amount_due(i)
            for i in real
            if i.get("status") not in ["Draft", "Cancelled", "Paid"]
            and (i.get("due_date") or "9999") < today
        ), 2)
        proforma_future = round(sum(
            (i.get("total", 0) - (i.get("paid_amount") or 0))
            for i in profs if i.get("status") != "Cancelled"
        ), 2)
        # FIX-PNL-02 (Р86, Р89, Р90): приход = the money received (FLOW-006 ledger), без ДДС
        from app.services.revenue_documents import received_revenue
        _rec = await received_revenue(tenant, org_id, pids)
        return {"count": count, "invoiced": invoiced, "paid": paid, "unpaid": unpaid, "overdue": overdue, "proforma_future": proforma_future,
                "received_net": _rec["received_net"], "awaiting_payment_net": _rec["awaiting_payment_net"]}

    own_inv = await count_invoices([project_id])
    child_inv = await count_invoices(subtree_ids) if subtree_ids else {"count": 0, "invoiced": 0, "paid": 0, "unpaid": 0, "overdue": 0, "received_net": 0.0, "awaiting_payment_net": 0.0}
    for c in children:
        per_child[c["id"]]["invoices"] = await count_invoices(group[c["id"]])

    # ── Offers ──
    async def count_offers(pids):
        count = await tenant.offers.count_documents({"org_id": org_id, "project_id": {"$in": pids}})
        approved = await tenant.offers.count_documents({"org_id": org_id, "project_id": {"$in": pids}, "status": "Approved"})
        return {"count": count, "approved": approved}

    own_off = await count_offers([project_id])
    child_off = await count_offers(subtree_ids) if subtree_ids else {"count": 0, "approved": 0}
    for c in children:
        per_child[c["id"]]["offers"] = await count_offers(group[c["id"]])

    # ── Reports total (all time) ──
    async def count_report_hours(pids):
        reps = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "project_id": {"$in": pids}, "worker_id": {"$exists": True}},
            {"_id": 0, "hours": 1},
        ).to_list(5000)
        return {"count": len(reps), "hours": round(sum(r.get("hours", 0) for r in reps), 1)}

    own_reps = await count_report_hours([project_id])
    child_reps = await count_report_hours(subtree_ids) if subtree_ids else {"count": 0, "hours": 0}
    for c in children:
        per_child[c["id"]]["reports"] = await count_report_hours(group[c["id"]])

    # ── Labor „Труд (одобрен)" (часове + labor cost) — LAB-R96 step 3b (Р100): the APPROVED
    # labor lines (labor_cost_reader, the pay run's formula) + the old clock sessions as before
    # (Р101, visible in clock_legacy); the approval work_sessions are not added on top.
    async def count_work(pids):
        from app.services.labor_cost_reader import counted, project_labor
        hours = cost = forecast = 0.0
        clock = {"sessions": 0, "hours": 0.0, "cost": 0.0}
        approved = {"hours": 0.0, "cost": 0.0}
        for pid in pids:
            t = (await project_labor(org_id, pid))["totals"]
            c = counted(t)
            hours += c["hours"]
            cost += c["cost"]
            forecast += t["forecast_cost"]
            approved["hours"] += t["hours"]
            approved["cost"] += t["cost"]
            for k in clock:
                clock[k] += t["clock"][k]
        return {"hours": round(hours, 1), "labor_cost": round(cost, 2),
                "sessions": clock["sessions"],
                "approved_lines": {k: round(v, 2) for k, v in approved.items()},
                "clock_legacy": {"label": "часовник (стар)", "sessions": clock["sessions"],
                                 "hours": round(clock["hours"], 2), "cost": round(clock["cost"], 2)},
                "forecast_cost": round(forecast, 2)}

    own_work = await count_work([project_id])
    child_work = await count_work(subtree_ids) if subtree_ids else {"hours": 0, "labor_cost": 0, "sessions": 0}
    for c in children:
        per_child[c["id"]]["work"] = await count_work(group[c["id"]])

    # ── Materials (от warehouse transactions) ──
    async def count_materials(pids):
        # WH-FIX-01 (FG-150): the shared canonical material-cost helper.
        ex_vat = inc_vat = sub_inv = 0.0
        count = 0
        for pid in pids:
            m = await _project_materials_money(tenant, org_id, pid)
            ex_vat += m["ex_vat"]
            inc_vat += m["inc_vat"]
            sub_inv += m["subcontract_invoice_ex_vat"]
            count += m["count"]
        # PR 3: ex_vat includes a subcontractor's invoice line (FIX-PNL-01), shown apart
        return {"ex_vat": round(ex_vat, 2), "inc_vat": round(inc_vat, 2), "count": count,
                "subcontract_invoice_ex_vat": round(sub_inv, 2)}

    own_mat = await count_materials([project_id])
    child_mat = await count_materials(subtree_ids) if subtree_ids else {"ex_vat": 0, "inc_vat": 0, "count": 0,
                                                                         "subcontract_invoice_ex_vat": 0}
    for c in children:
        per_child[c["id"]]["materials"] = await count_materials(group[c["id"]])

    # ── Paid Labor (from v3 paid pay_runs) ──
    async def count_paid_labor(pids):
        return await paid_labor_for_projects_v3(org_id, pids)

    own_paid = await count_paid_labor([project_id])
    child_paid = await count_paid_labor(subtree_ids) if subtree_ids else {"gross_labor": 0, "paid_hours": 0}
    for c in children:
        per_child[c["id"]]["paid_labor"] = await count_paid_labor(group[c["id"]])

    def merge(own, children):
        return {k: round((own.get(k, 0) or 0) + (children.get(k, 0) or 0), 2) for k in set(list(own.keys()) + list(children.keys()))}

    return {
        "has_children": True,
        "children_count": len(children),
        "children": [
            {
                "id": c["id"], "code": c.get("code", ""), "name": c["name"], "status": c.get("status", ""),
                **(per_child.get(c["id"], {})),
            }
            for c in children
        ],
        "team": {
            "own": {"count": own_team, **own_rpt},
            "children": {"count": child_team, **child_rpt},
            "total": {"count": own_team + child_team, "reported": own_rpt["reported"] + child_rpt["reported"], "approved": own_rpt["approved"] + child_rpt["approved"], "hours": round(own_rpt["hours"] + child_rpt["hours"], 1)},
        },
        "invoices": {
            "own": own_inv,
            "children": child_inv,
            "total": merge(own_inv, child_inv),
        },
        "offers": {
            "own": own_off,
            "children": child_off,
            "total": merge(own_off, child_off),
        },
        "reports": {
            "own": own_reps,
            "children": child_reps,
            "total": merge(own_reps, child_reps),
        },
        "work": {
            "own": own_work, "children": child_work,
            "total": {"hours": round(own_work["hours"] + child_work["hours"], 1), "labor_cost": round(own_work["labor_cost"] + child_work["labor_cost"], 2)},
        },
        "materials": {
            "own": own_mat, "children": child_mat,
            "total": {"ex_vat": round(own_mat["ex_vat"] + child_mat["ex_vat"], 2)},
        },
        "paid_labor": {
            "own": own_paid, "children": child_paid,
            "total": {"gross_labor": round(own_paid["gross_labor"] + child_paid["gross_labor"], 2)},
        },
        "pnl": {
            # FIX-PNL-02 (Р86, Р89): received, без ДДС (it was paid_amount, с ДДС)
            "revenue": round(own_inv["received_net"] + child_inv["received_net"], 2),
            "revenue_basis": "received_payments_net",
            "expenses": round(
                own_paid["gross_labor"] + child_paid["gross_labor"] +
                own_mat["ex_vat"] + child_mat["ex_vat"], 2),
            "profit": round(
                (own_inv["received_net"] + child_inv["received_net"]) -
                (own_paid["gross_labor"] + child_paid["gross_labor"] +
                 own_mat["ex_vat"] + child_mat["ex_vat"]), 2),
        },
    }
