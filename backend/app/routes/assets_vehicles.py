"""
Routes - company vehicles (RC90 WP-11, Р193). Rules: ``app.services.assets.vehicles``.

A vehicle is an ``asset_units`` row (``kind = "vehicle"``) with its QR and its responsible
person like any other asset; these routes add the plate, the kilometres and the oil change.

  GET  /assets/vehicles                      cars: plate, km, oil state, holder (no amounts)
  GET  /assets/vehicles/my                   the car(s) I answer for
  GET  /assets/vehicles/oil-due              due soon / overdue (office)
  POST /assets/vehicles                      new car (Admin/Owner)
  GET  /assets/vehicles/{id}                 the card with the last readings
  PUT  /assets/vehicles/{id}                 plate, notes, oil interval, active (Admin/Owner)
  POST /assets/vehicles/{id}/km              a reading by hand, or of a trip start / end
  POST /assets/vehicles/{id}/oil-change      km + date; the counter starts again
  POST /assets/vehicles/{id}/km/{rid}/void   the office takes back a wrong reading
  GET  /assets/vehicles/{id}/stats?month=    costs, l/100 km, € per km (office / own car;
                                             a field role: only his own receipts, Р182)

A reading from a fuel or car receipt needs no call: the receipt carries ``odometer_km``.
"""
from fastapi import APIRouter, Depends, HTTPException
from typing import Any, Optional
from pydantic import BaseModel
from datetime import datetime, timezone
import uuid

from app.db import db
from app.deps.auth import get_current_user, require_admin
from app.routes.assets_qr import _make_qr
from app.services.assets import custody as cs
from app.services.assets import vehicles as vh
from app.services.invoice_number_uniqueness import is_duplicate_key_error
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["AssetVehicles"])

READINGS_SHOWN = 30
PLATE_TAKEN = "Вече има кола с този регистрационен номер"


class VehicleCreate(BaseModel):
    name: str
    plate: str
    brand: Optional[str] = None
    model: Optional[str] = None
    km: Any = None
    oil_last_km: Any = None
    oil_last_date: Optional[str] = None
    oil_interval_km: Any = None
    holder_user_id: Optional[str] = None
    notes: Optional[str] = None


class VehicleUpdate(BaseModel):
    plate: Optional[str] = None
    oil_interval_km: Any = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None


class KmReading(BaseModel):
    km: Any = None                     # missing → 422 with a plain text, not a schema error
    date: Optional[str] = None
    note: Optional[str] = None
    trip_id: Optional[str] = None
    moment: Optional[str] = None       # start | end (with trip_id)


class VoidReading(BaseModel):
    reason: Optional[str] = None


def _interval(value: Any) -> Optional[int]:
    if value is None:
        return None
    n = vh.parse_km(value, field="Интервалът за масло")
    if n < 1000:
        raise HTTPException(status_code=422, detail="Интервалът за масло е поне 1000 км")
    return n


async def _card(tenant, vehicle_id: str) -> dict:
    return await vh.present(tenant, await vh.get_vehicle(tenant, vehicle_id), readings=READINGS_SHOWN)


async def _writable(tenant, user: dict, vehicle_id: str) -> None:
    if not await vh.may_write(tenant, user, await vh.get_vehicle(tenant, vehicle_id)):
        raise HTTPException(status_code=403, detail="Колата не е при теб")


@router.get("/assets/vehicles")
async def list_vehicles(user: dict = Depends(get_current_user)):
    if user.get("role") == "Worker":             # Р193/Р195: the worker has no company car
        return {"items": []}
    return {"items": await vh.list_vehicles(_tenant(user))}


@router.get("/assets/vehicles/my")
async def my_vehicles(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    ids = (await cs.mine(tenant, user))["unit_ids"]
    return {"items": await vh.list_vehicles(tenant, {"id": {"$in": ids}}) if ids else []}


@router.get("/assets/vehicles/oil-due")
async def oil_due(user: dict = Depends(get_current_user)):
    if user.get("role") not in vh.OFFICE_ROLES:
        raise HTTPException(status_code=403, detail="Само офисът")
    return {"items": await vh.oil_due(_tenant(user)), "warn_km": vh.OIL_WARN_KM}


@router.post("/assets/vehicles", status_code=201)
async def create_vehicle(data: VehicleCreate, user: dict = Depends(require_admin)):
    tenant = _tenant(user)
    name, plate = cs.text(data.name, 120), vh.normalize_plate(data.plate)
    if not name or not plate:
        raise HTTPException(status_code=422, detail="Името и регистрационният номер са задължителни")
    if await tenant.asset_units.find_one({"plate": plate}, {"_id": 0, "id": 1}):
        raise HTTPException(status_code=409, detail=PLATE_TAKEN)
    # everything is checked before anything is written
    km = None if data.km is None else vh.parse_km(data.km)
    oil_km = None if data.oil_last_km is None else vh.parse_km(data.oil_last_km)
    if oil_km is not None and not data.oil_last_date:
        raise HTTPException(status_code=422, detail="Посочете датата на последната смяна на масло")
    oil_date = vh.parse_date(data.oil_last_date) if oil_km is not None else None
    interval = _interval(data.oil_interval_km)
    if data.holder_user_id and not await tenant.users.get(data.holder_user_id, {"_id": 0, "id": 1}):
        raise HTTPException(status_code=404, detail="User not found")
    now = datetime.now(timezone.utc).isoformat()
    brand, model = cs.text(data.brand, 80), cs.text(data.model, 80)
    item = await tenant.asset_items.find_one(
        {"type": vh.ITEM_TYPE, "name": name, "brand": brand, "model": model}, {"_id": 0, "id": 1})
    item_id = (item or {}).get("id") or str(uuid.uuid4())
    if not item:
        await tenant.asset_items.insert_one({
            "id": item_id, "org_id": user["org_id"], "name": name, "type": vh.ITEM_TYPE,
            "group": None, "brand": brand, "model": model, "article_no": None, "unit": "бр",
            "purchase_price": None, "purchase_currency": "EUR", "purchase_date": None,
            "warranty_months": None, "activities": [], "photo_url": None, "is_active": True,
            "created_at": now, "created_by": user["id"]})
    unit_id = str(uuid.uuid4())
    qr = await _make_qr(user["org_id"], user["id"], "asset_unit", unit_id, name, plate)
    try:
        await tenant.asset_units.insert_one({
            "id": unit_id, "org_id": user["org_id"], "item_id": item_id, "qr_id": qr["qr_id"],
            **vh.new_unit_fields(vh.ITEM_TYPE), "plate": plate, "serial_no": None, "inventory_no": None,
            "status": "available", "location_type": None, "location_id": None,
            "notes": cs.text(data.notes, 1000), "purchase_date": None, "warranty_months": None,
            "purchase_price": None,
            "oil": {"last_km": None, "last_date": None, "interval_km": interval},
            "is_active": True, "created_at": now, "created_by": user["id"]})
    except Exception as exc:
        if is_duplicate_key_error(exc):
            raise HTTPException(status_code=409, detail=PLATE_TAKEN) from None
        raise
    if oil_km is not None:
        await vh.record_km(tenant, user, unit_id, oil_km, on=oil_date, source=vh.SRC_INITIAL, oil_change=True)
    if km is not None:
        await vh.record_km(tenant, user, unit_id, km, on=vh.today(), source=vh.SRC_INITIAL)
    if data.holder_user_id:
        # FLOW-011: the driver answers for the car after his own „Прието“
        await cs.handover(tenant, user, unit_id, {"custodian_user_id": data.holder_user_id})
    await vh._audit(tenant, user, "asset_unit.created", unit_id,           # noqa: SLF001
                    {"after": {"kind": vh.KIND, "plate": plate, "km": km, "item_id": item_id}})
    return await _card(tenant, unit_id)


@router.get("/assets/vehicles/{vehicle_id}")
async def get_vehicle(vehicle_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    out = await _card(tenant, vehicle_id)
    if user.get("role") == "Worker" and out["holder_user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Колата не е при теб")
    return out


@router.put("/assets/vehicles/{vehicle_id}")
async def update_vehicle(vehicle_id: str, data: VehicleUpdate, user: dict = Depends(require_admin)):
    tenant = _tenant(user)
    before = await vh.get_vehicle(tenant, vehicle_id)
    given = data.dict(exclude_unset=True)
    interval = _interval(given.pop("oil_interval_km")) if "oil_interval_km" in given else False
    if "plate" in given:
        given["plate"] = vh.normalize_plate(given["plate"])
        if not given["plate"]:
            raise HTTPException(status_code=422, detail="Регистрационният номер е задължителен")
        if await tenant.asset_units.find_one({"plate": given["plate"], "id": {"$ne": vehicle_id}}, {"_id": 0, "id": 1}):
            raise HTTPException(status_code=409, detail=PLATE_TAKEN)
    if "notes" in given:
        given["notes"] = cs.text(given["notes"], 1000)
    if given.get("is_active", True) is None:
        raise HTTPException(status_code=422, detail="is_active е да или не")
    if given:
        try:
            await tenant.asset_units.update_one({"id": vehicle_id}, {"$set": given})
        except Exception as exc:
            if is_duplicate_key_error(exc):
                raise HTTPException(status_code=409, detail=PLATE_TAKEN) from None
            raise
        keys = [k for k in given if k != "notes"]
        await vh._audit(tenant, user, "asset_unit.updated", vehicle_id, {  # noqa: SLF001
            "before": {k: before.get(k) for k in keys}, "after": {k: given[k] for k in keys}})
    if interval is not False:
        await vh.set_interval(tenant, user, vehicle_id, interval)
    return await _card(tenant, vehicle_id)


@router.post("/assets/vehicles/{vehicle_id}/km")
async def add_km(vehicle_id: str, data: KmReading, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    km = vh.parse_km(data.km)
    if data.trip_id:
        await vh.record_trip_km(tenant, user, vehicle_id, data.trip_id, data.moment or "", km)
    else:
        await _writable(tenant, user, vehicle_id)
        await vh.record_km(tenant, user, vehicle_id, km, on=vh.parse_date(data.date),
                           source=vh.SRC_MANUAL, note=cs.text(data.note))
    return await _card(tenant, vehicle_id)


@router.post("/assets/vehicles/{vehicle_id}/oil-change")
async def oil_change(vehicle_id: str, data: KmReading, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if data.km is None:
        raise HTTPException(status_code=422, detail=vh.OIL_NEEDS_KM)
    await _writable(tenant, user, vehicle_id)
    await vh.record_km(tenant, user, vehicle_id, vh.parse_km(data.km), on=vh.parse_date(data.date),
                       source=vh.SRC_MANUAL, oil_change=True, note=cs.text(data.note))
    return await _card(tenant, vehicle_id)


@router.post("/assets/vehicles/{vehicle_id}/km/{reading_id}/void")
async def void_km(vehicle_id: str, reading_id: str, data: VoidReading,
                  user: dict = Depends(get_current_user)):
    if user.get("role") not in vh.OFFICE_ROLES:
        raise HTTPException(status_code=403, detail="Само офисът маха показание")
    tenant = _tenant(user)
    await vh.void_reading(tenant, user, vehicle_id, reading_id, data.reason)
    return await _card(tenant, vehicle_id)


@router.get("/assets/vehicles/{vehicle_id}/stats")
async def vehicle_stats(vehicle_id: str, month: Optional[str] = None,
                        user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    v = await vh.get_vehicle(tenant, vehicle_id)
    if not await vh.may_see_costs(tenant, user, v):
        raise HTTPException(status_code=403, detail="Разходите се виждат от офиса и от този, при когото е колата")
    return await vh.stats(tenant, v, month or vh.today()[:7], user)
