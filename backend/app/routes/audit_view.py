"""
RC90 WP-15 — read views over the records: the audit log (FLOW-040, „Одит“ and every
„История“ tab) and the chronology of a project (FLOW-036). Nothing here writes a business
record; the only write is the ``audit.search`` event FLOW-040 §12 requires.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from app.db import db
from app.deps.auth import can_read_project, get_current_user
from app.permissions.money_write import money_values_visible
from app.services import audit_view, project_timeline
from app.services.project_lifecycle import refuse
from app.tenancy.data_access import TenantData

router = APIRouter(tags=["Audit View"])


def _tenant(user: dict) -> TenantData:
    return TenantData.for_user(db, user)


@router.get("/audit/events")
async def list_audit_events(
    request: Request, user: dict = Depends(get_current_user),
    entity_type: Optional[str] = None, entity_id: Optional[str] = None,
    project_id: Optional[str] = None, actor_id: Optional[str] = None,
    action: Optional[str] = None, flow: Optional[str] = None, result: Optional[str] = None,
    date_from: Optional[str] = None, date_to: Optional[str] = None,
    before: Optional[int] = Query(None, ge=1), limit: int = Query(50, ge=1, le=100),
):
    """Filtered by the caller's role; ЕГН / IBAN / phones masked for everyone."""
    return await audit_view.events(
        _tenant(user), user, money=await money_values_visible(request, user),
        entity_type=entity_type, entity_id=entity_id, project_id=project_id, actor_id=actor_id,
        action=action, flow=flow, result=result, date_from=date_from, date_to=date_to,
        before=before, limit=limit)


@router.get("/projects/{project_id}/timeline")
async def get_project_timeline(project_id: str, request: Request,
                               user: dict = Depends(get_current_user)):
    """The project in date order. Invoices, payments and amounts only for the finance roles."""
    if user.get("role") not in project_timeline.READ_ROLES or not await can_read_project(user, project_id):
        raise refuse(403, "PROJECT_ACCESS_DENIED", "Нямате достъп до този обект")
    tenant = _tenant(user)
    if not await tenant.projects.get(project_id, {"_id": 0, "id": 1}):
        raise refuse(404, "PROJECT_NOT_FOUND", "Обектът не е намерен")
    return await project_timeline.timeline(
        tenant, project_id, finance=await money_values_visible(request, user))
