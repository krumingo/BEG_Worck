"""
RC90 WP-05 — driver trips on the existing ``deliveries`` collection (FLOW-012,
Р186–Р188, Р192). Thin routes; the logic is in ``app.services.deliveries``.

Every write needs an ``Idempotency-Key`` header (428 without it).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Request

from app.db import db
from app.deps.modules import require_m2
from app.services.deliveries import requests as rq, trips
from app.services.deliveries.common import KeyedOp, check_body, err, history
from app.services.deliveries.constants import DECIDER_ROLES, DRIVER_ROLE, TRIP_KIND
from app.tenancy.data_access import TenantData

router = APIRouter(prefix="/deliveries", tags=["Deliveries"])


def _tenant(user: dict) -> TenantData:
    return TenantData.for_user(db, user)


async def _run(request: Request, user: dict, action: str, payload: dict, fn):
    tenant = _tenant(user)
    check_body(payload.get("body") or {})
    op = KeyedOp(tenant, user, action, request.headers.get("Idempotency-Key"))
    return await op.run(payload, lambda: fn(tenant, op))


# ─────────────────────────────────────────────────────────────── reads
@router.get("/pool")
async def deliveries_pool(user: dict = Depends(require_m2)):
    """Р192(1) "Заявки" of the driver: requests with free lines."""
    trips.require_driver(user)
    return await trips.pool(_tenant(user), user)


@router.get("/my")
async def my_trips(date: Optional[str] = None, user: dict = Depends(require_m2)):
    """The driver's trips (active first), Р192(2) "Моят курс" + "Моите часове"."""
    trips.require_driver(user)
    flt = {"kind": TRIP_KIND, "driver_user_id": user["id"]}
    if date:
        flt["work_date"] = date
    rows = await _tenant(user).deliveries.find(flt, {"_id": 0}).sort(
        "created_at", -1).to_list(200)
    active = [r for r in rows if r.get("status") in ("loading", "on_road")]
    return {"active": active[0] if active else None, "trips": rows}


@router.get("/to-accept")
async def deliveries_to_accept(user: dict = Depends(require_m2)):
    """Technician "📥 Доставки": unloaded lines on my projects waiting for me."""
    if user.get("role") == DRIVER_ROLE:
        raise err(403, "DRIVER_CANNOT_ACCEPT", "Шофьорът не може да приеме вместо обекта")
    return await trips.to_accept(_tenant(user), user)


@router.get("/{trip_id}")
async def get_trip(trip_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    trip = await trips.get_trip(tenant, trip_id)
    if user.get("role") not in DECIDER_ROLES + ("Accountant",) \
            and trip.get("driver_user_id") != user["id"]:
        from app.tenancy import project_team
        ids = set(await project_team.assigned_project_ids(tenant, user["id"]))
        if not ids & set(trip.get("project_ids") or []):
            raise err(404, "TRIP_NOT_FOUND", "Курсът не е намерен")
    return trip


@router.get("/{trip_id}/history")
async def trip_history(trip_id: str, user: dict = Depends(require_m2)):
    trip = await get_trip(trip_id, user)
    return {"trip_id": trip_id, "history": await history(_tenant(user), [trip["id"]])}


# ─────────────────────────────────────────────────────────────── writes
@router.post("/take")
async def take_lines(data: dict, request: Request, user: dict = Depends(require_m2)):
    """✋ — {request_id, line_ids: [...]} or {request_id, all: true}."""
    return await _run(request, user, "delivery.take", {"body": data},
                      lambda t, op: trips.take(t, user, data, op))


@router.post("/{trip_id}/release")
async def release_line(trip_id: str, data: dict, request: Request,
                       user: dict = Depends(require_m2)):
    return await _run(request, user, "delivery.release", {"id": trip_id, "body": data},
                      lambda t, op: trips.release(t, user, trip_id, data, op))


@router.post("/{trip_id}/load")
async def load_line(trip_id: str, data: dict, request: Request,
                    user: dict = Depends(require_m2)):
    """Р187 — {request_id, line_id, status: ok|part|miss|dmg|wrong, qty, qty_bad,
    file_ids} or {lines: [...]}; damaged needs a photo."""
    return await _run(request, user, "delivery.load", {"id": trip_id, "body": data},
                      lambda t, op: trips.load(t, user, trip_id, data, op))


@router.post("/{trip_id}/load-all")
async def load_all(trip_id: str, request: Request, user: dict = Depends(require_m2)):
    return await _run(request, user, "delivery.load_all", {"id": trip_id},
                      lambda t, op: trips.load_all(t, user, trip_id, op))


@router.post("/{trip_id}/invoice")
async def trip_invoice(trip_id: str, data: dict, request: Request,
                       user: dict = Depends(require_m2)):
    """Р188(3) — {file_ids: [...]} of the invoice / receipt photo."""
    return await _run(request, user, "delivery.invoice", {"id": trip_id, "body": data},
                      lambda t, op: trips.invoice(t, user, trip_id, data, op))


@router.post("/{trip_id}/depart")
async def depart(trip_id: str, data: dict, request: Request, user: dict = Depends(require_m2)):
    """"Натоварено — тръгвам" — {without_invoice: bool}."""
    return await _run(request, user, "delivery.depart", {"id": trip_id, "body": data},
                      lambda t, op: trips.depart(t, user, trip_id, data, op, request))


@router.post("/{trip_id}/stops/{project_id}/unload")
async def unload(trip_id: str, project_id: str, request: Request,
                 user: dict = Depends(require_m2)):
    return await _run(request, user, "delivery.unload", {"id": trip_id, "p": project_id},
                      lambda t, op: trips.unload(t, user, trip_id, project_id, op))


@router.post("/{trip_id}/stops/{project_id}/accept")
async def accept(trip_id: str, project_id: str, data: dict, request: Request,
                 user: dict = Depends(require_m2)):
    """Р180 / Р186 — {lines: [{request_id, line_id, qty}], note, file_ids}; the
    technician of the project or Owner/Admin, never the driver."""
    return await _run(request, user, "delivery.accept",
                      {"id": trip_id, "p": project_id, "body": data},
                      lambda t, op: trips.accept_stop(t, user, trip_id, project_id, data, op,
                                                      request))


@router.post("/day-close")
async def day_close(data: dict, request: Request, user: dict = Depends(require_m2)):
    """"🏁 Приключвам за днес" (Р188(5), Р189) → WP-03 driver day report."""
    return await _run(request, user, "delivery.day_close", {"body": data},
                      lambda t, op: trips.day_close(t, user, data, op))


__all__ = ["router", "rq"]
