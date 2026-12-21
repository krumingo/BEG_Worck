"""
Е1 „График“ (Р170, FLOW-027) — routes of the project schedule and the „Типове работа“ catalog.

Rights (CLAUDE.md §14; the legacy role model that production runs in, PERMISSION_SERVICE_MODE
off — the same answer in every mode):

* read a project's schedule: whoever may read the project (``can_read_project``: Owner / Admin /
  Accountant company-wide, everyone else through the project team);
* write a project's schedule: whoever may manage the project (``can_manage_project``: Owner /
  Admin, or the project's SiteManager — „управител обект“);
* read the catalog: every user of the tenant; write it: Owner / Admin (it is the tenant's
  default for every project).

Money (R20, SEC-02 rule 5): an hourly rate is money — norm × rate is the labor price per
unit that an offer hides, and a person's rate is his pay (FLOW-037 §3.4). A caller without
``finance.money_values.read`` (off/shadow: the legacy finance roles; enforce: the
Permission Service) gets both reads WITHOUT the rate a task used (``rate_eur_h``, Р176) or a
type's stored ``avg_hourly_rate`` (:data:`MONEY_KEYS`), without a norm derived from a rate
(``norm_source`` ``worker_rate`` / ``company_rate``) and with ``money_hidden: true``. Who is
assigned and where the rate came from (``norm_basis``: assigned / company / none) stay
visible. The schedule never sends
the offer line's prices at all (``present_task`` / the baseline snapshot carry no price).

Every write needs an ``Idempotency-Key`` (none → 428) and runs in one transaction with its
canonical AuditEvent (``project_lifecycle.keyed_transaction``). The tenant is the session's
(``TenantData.for_user``); a project, task or baseline of another tenant is never found (404).
There is no route that changes or deletes a baseline.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, Request

from app.db import db
from app.deps.auth import can_manage_project, can_read_project, get_current_user
from app.permissions.money_write import money_values_visible, without_keys
from app.services import project_lifecycle as lifecycle
from app.services import project_schedule as svc
from app.tenancy.data_access import TenantData
from app.services.project_guards import refuse_if_closed

router = APIRouter(tags=["Project Schedule"])

CATALOG_WRITE_ROLES = ("Owner", "Admin")
#: money keys of the schedule's reads — removed for a caller without the finance right
MONEY_KEYS = frozenset({"avg_hourly_rate", "labor_unit_cost", "rate_eur_h"})
#: norms computed from a rate (Р176) — hidden with the rate
NORM_FROM_RATE = frozenset({"worker_rate", "company_rate"})


async def _money_view(request: Request, user: dict, out: Dict[str, Any]) -> Dict[str, Any]:
    """R20 / SEC-02 rule 5: the rate only for a caller who may see money values."""
    if await money_values_visible(request, user):
        out["money_hidden"] = False
        return out
    out = without_keys(out, MONEY_KEYS)
    # a norm DERIVED from a rate (labor €/unit ÷ €/h) goes too: with the rate known from
    # anywhere it gives the hidden labor price back; a norm from the offer's hours stays
    for t in out.get("tasks") or []:
        if isinstance(t, dict) and t.get("norm_source") in NORM_FROM_RATE:
            t.pop("norm_hours_per_unit", None)
    out["money_hidden"] = True
    return out


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)


def _forbidden() -> Exception:
    return lifecycle.refuse(403, "FORBIDDEN", "Нямате право да променяте графика")


async def _readable(user: dict, project_id: str) -> None:
    if not await can_read_project(user, project_id):
        raise lifecycle.refuse(403, "FORBIDDEN", "Нямате достъп до този обект")


async def _manageable(user: dict, project_id: str) -> None:
    """Every schedule WRITE: the manager of the project, and the project is not closed."""
    if not await can_manage_project(user, project_id):
        raise _forbidden()
    await refuse_if_closed(_tenant(user), project_id, "промени по графика")         # BOT4-38


def _body(body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise lifecycle.refuse(400, "INVALID_BODY", "Невалидна заявка")
    return body


async def _run(user: dict, key: str, action: str, fingerprint: Dict[str, Any], work):
    await svc.ensure_schedule_indexes(db)
    return await lifecycle.keyed_transaction(user, key, action, fingerprint, work)


# ═══════════════════════════════════════════════════════════════════════ catalog
@router.get("/schedule/work-types")
async def list_work_types(request: Request, user: dict = Depends(get_current_user)):
    """The tenant's „Типове работа“; before the first write, the default catalog (not stored,
    ids ``default:<code>``). Without the finance right: no average rate."""
    tenant = _tenant(user)
    rows = await svc.list_work_types(tenant)
    return await _money_view(request, user, {
        "items": rows or svc.virtual_catalog(), "catalog_seeded": bool(rows),
        "can_edit": user.get("role") in CATALOG_WRITE_ROLES})


@router.post("/schedule/work-types", status_code=201)
async def create_work_type(body: Optional[Dict[str, Any]] = Body(None),
                           user: dict = Depends(get_current_user),
                           idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    if user.get("role") not in CATALOG_WRITE_ROLES:
        raise lifecycle.refuse(403, "FORBIDDEN", "Каталогът се променя от собственик/админ")
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.create_work_type(tenant, user, data, session, key)
    return await _run(user, key, "schedule.work_type.create", {"body": data}, work)


@router.patch("/schedule/work-types/{type_id}")
async def update_work_type(type_id: str, body: Optional[Dict[str, Any]] = Body(None),
                           user: dict = Depends(get_current_user),
                           idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Edit a type (rank, overlap, rate, keywords, name) or archive it (``is_active: false``).
    A type is never deleted."""
    if user.get("role") not in CATALOG_WRITE_ROLES:
        raise lifecycle.refuse(403, "FORBIDDEN", "Каталогът се променя от собственик/админ")
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.update_work_type(tenant, user, type_id, data, session, key)
    return await _run(user, key, "schedule.work_type.update",
                      {"type_id": type_id, "body": data}, work)


# ═══════════════════════════════════════════════════════════════════════ schedule
@router.get("/projects/{project_id}/schedule")
async def get_schedule(project_id: str, request: Request,
                       user: dict = Depends(get_current_user)):
    """The schedule, its tasks (with the offer line each points to, and the stable ``row_no``),
    the catalog, the holidays around its range and its baselines. ``forecast`` is empty (Е3).
    ``deadline`` is the project's „Крайна дата“ and ``current_plan.deadline_overrun_workdays``
    how many working days the plan ends after it (Р177). Without the finance right: no rate."""
    await _readable(user, project_id)
    can_edit = await can_manage_project(user, project_id)
    # the people a task may be assigned to — for the manager only (Р176)
    out = await svc.read_schedule(_tenant(user), project_id, include_people=can_edit)
    out["can_edit"] = can_edit
    return await _money_view(request, user, out)


@router.post("/projects/{project_id}/schedule/generate")
async def generate_schedule(project_id: str, body: Optional[Dict[str, Any]] = Body(None),
                            user: dict = Depends(get_current_user),
                            idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Generate (or extend) the schedule from the ACCEPTED offers of the project.
    Body (all optional): ``offer_ids``, ``project_start`` (YYYY-MM-DD), ``expected_revision``,
    ``reason``. An offer that is not Accepted → 409 ``OFFER_NOT_ACCEPTED``."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    if "offer_ids" in data and (not isinstance(data["offer_ids"], list) or any(
            not isinstance(x, str) for x in data["offer_ids"]) or len(data["offer_ids"]) > 100):
        raise lifecycle.refuse(400, "INVALID_OFFERS", "offer_ids е списък от id на оферти")
    if data.get("project_start") is not None and not svc.cal.in_range(svc.cal.parse_date(
            data["project_start"] if isinstance(data["project_start"], str) else None)):
        raise lifecycle.refuse(400, "INVALID_DATE", "Невалидна начална дата (години %d–%d)"
                               % (svc.cal.MIN_YEAR, svc.cal.MAX_YEAR))
    tenant = _tenant(user)

    async def work(session):
        return await svc.generate(tenant, user, project_id, data, session, key)
    return await _run(user, key, "schedule.generate", {"project_id": project_id, "body": data},
                      work)


@router.patch("/projects/{project_id}/schedule")
async def update_schedule_settings(project_id: str, body: Optional[Dict[str, Any]] = Body(None),
                                   user: dict = Depends(get_current_user),
                                   idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Move the project start (``project_start``); needs ``expected_revision``."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.update_settings(tenant, user, project_id, data, session, key)
    return await _run(user, key, "schedule.settings.update",
                      {"project_id": project_id, "body": data}, work)


@router.post("/projects/{project_id}/schedule/auto-order")
async def auto_order_schedule(project_id: str, body: Optional[Dict[str, Any]] = Body(None),
                              user: dict = Depends(get_current_user),
                              idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Return every task to the automatic technological order (clears manual links, starts
    and durations); needs ``expected_revision``."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.auto_order(tenant, user, project_id, data, session, key)
    return await _run(user, key, "schedule.auto_order",
                      {"project_id": project_id, "body": data}, work)


@router.patch("/projects/{project_id}/schedule/tasks/{task_id}")
async def update_schedule_task(project_id: str, task_id: str,
                               body: Optional[Dict[str, Any]] = Body(None),
                               user: dict = Depends(get_current_user),
                               idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Manual edit of one task — ``work_type_id``, ``crew_size``, ``zone``, ``pinned_start``
    (drag; null = back to automatic), ``duration_days`` (stretch; null = computed),
    ``predecessors`` ([{predecessor_id, type FS|SS, lag_days, overlap_percent}]),
    ``assignee_ids`` (Р176: active users of this tenant, up to 20; the crew becomes their
    number and ``crew_size`` is refused while anyone is assigned), and (Р177) ``person_days``
    (days = ⌈person-days ÷ people⌉), ``finish_date`` (the working days from the task's start
    to that date, inclusive) — at most one of duration_days / person_days / finish_date — and
    ``name`` (a task added by hand only); needs ``expected_revision``. Everything is
    recalculated (CPM) with the rates read again."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.update_task(tenant, user, project_id, task_id, data, session, key)
    return await _run(user, key, "schedule.task.update",
                      {"project_id": project_id, "task_id": task_id, "body": data}, work)


@router.post("/projects/{project_id}/schedule/tasks", status_code=201)
async def create_schedule_task(project_id: str, body: Optional[Dict[str, Any]] = Body(None),
                               user: dict = Depends(get_current_user),
                               idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„+ Нова задача“ (Р177) — a task outside the offer: ``name`` (required, up to 200),
    optional ``work_type_id``, ``duration_days`` OR ``person_days``, ``crew_size`` OR
    ``assignee_ids``, ``predecessors``; needs ``expected_revision``."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    tenant = _tenant(user)

    async def work(session):
        return await svc.create_task(tenant, user, project_id, data, session, key)
    return await _run(user, key, "schedule.task.create",
                      {"project_id": project_id, "body": data}, work)


@router.post("/projects/{project_id}/schedule/tasks/{task_id}/deactivate")
async def deactivate_schedule_task(project_id: str, task_id: str,
                                   body: Optional[Dict[str, Any]] = Body(None),
                                   user: dict = Depends(get_current_user),
                                   idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„✕“ (Р177): take a task out of the plan — never a delete. ``reason`` is required;
    needs ``expected_revision``. It comes back only with …/restore."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    reason = lifecycle.require_reason(data.get("reason"))
    tenant = _tenant(user)

    async def work(session):
        return await svc.set_task_active(tenant, user, project_id, task_id, False, reason,
                                         data, session, key)
    return await _run(user, key, "schedule.task.deactivate",
                      {"project_id": project_id, "task_id": task_id, "body": data}, work)


@router.post("/projects/{project_id}/schedule/tasks/{task_id}/restore")
async def restore_schedule_task(project_id: str, task_id: str,
                                body: Optional[Dict[str, Any]] = Body(None),
                                user: dict = Depends(get_current_user),
                                idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„Върни“ (Р177): a task the manager took out comes back; needs ``expected_revision``."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    reason = data.get("reason") if isinstance(data.get("reason"), str) else None
    if reason is not None:
        reason = lifecycle.require_reason(reason)
    tenant = _tenant(user)

    async def work(session):
        return await svc.set_task_active(tenant, user, project_id, task_id, True, reason,
                                         data, session, key)
    return await _run(user, key, "schedule.task.restore",
                      {"project_id": project_id, "task_id": task_id, "body": data}, work)


# ═══════════════════════════════════════════════════════════════════════ baselines
@router.get("/projects/{project_id}/schedule/baselines")
async def list_schedule_baselines(project_id: str, user: dict = Depends(get_current_user)):
    await _readable(user, project_id)
    tenant = _tenant(user)
    await svc.project_or_404(tenant, project_id)
    return {"items": await svc.list_baselines(tenant, project_id)}


@router.get("/projects/{project_id}/schedule/baselines/{baseline_id}")
async def get_schedule_baseline(project_id: str, baseline_id: str,
                                user: dict = Depends(get_current_user)):
    await _readable(user, project_id)
    tenant = _tenant(user)
    await svc.project_or_404(tenant, project_id)
    return await svc.get_baseline(tenant, project_id, baseline_id)


@router.post("/projects/{project_id}/schedule/baselines", status_code=201)
async def create_schedule_baseline(project_id: str, body: Optional[Dict[str, Any]] = Body(None),
                                   user: dict = Depends(get_current_user),
                                   idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„Запиши като базов план“ — ``reason`` is required. The baseline is immutable: there is
    no route that changes or deletes it; the next one is a new version."""
    await _manageable(user, project_id)
    key = lifecycle.require_key(idempotency_key)
    data = _body(body)
    reason = lifecycle.require_reason(data.get("reason"))
    tenant = _tenant(user)

    async def work(session):
        return await svc.create_baseline(tenant, user, project_id, reason, data, session, key)
    return await _run(user, key, "schedule.baseline.create",
                      {"project_id": project_id, "body": data}, work)
