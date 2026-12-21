"""
Routes - Asset Custody (кой отговаря за вещта + приемане), FLOW-011.

RC90 WP-11: правилата са в ``app.services.assets.custody`` — отговорността се сменя САМО при
„Прието“; докато предаването чака, отговорник е предишният. Един отговорник и едно чакащо
предаване на актив (уникални индекси + транзакция), всичко през слоя на фирмата.

  POST /assets/custody/give              предай на човек / обект / склад / гост
  POST /assets/custody/{id}/accept       „Прието“ (само получателят; за гост — с потвърждение)
  POST /assets/custody/{id}/decline      „Отказвам“ / „Проблем“ с причина
  POST /assets/custody/{id}/cancel       предаващият оттегля
  POST /assets/custody/{id}/release      складът приема обратно (за държателя: „върни“)
  GET  /assets/custody/my                моите, чакащи мен, предадени и още неприети
  GET  /assets/custody/my-pending        чакащи моето „Прието“
  GET  /assets/custody/targets           на кого може да се предаде (имена, без лични данни)
  GET  /assets/custody/unit/{unit_id}    отговорник + чакащо предаване
  GET  /assets/custody/unit/{unit_id}/history
  GET  /assets/custody/alerts            неприети, просрочени за връщане, без отговорник

Полетата локация (в asset_units) и отговорник са независими (Крум, 12.06.2026).
"""
from fastapi import APIRouter, Depends, HTTPException
from typing import List, Optional
from pydantic import BaseModel
from datetime import datetime, timezone, timedelta

from app.db import db
from app.deps.auth import get_current_user
from app.services.assets import custody as cs
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["AssetCustody"])

ADMIN_ROLES = ["Admin", "Owner", "SiteManager"]
PENDING_ALERT_HOURS = 24


class Guest(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    company: Optional[str] = None


class CustodyGive(BaseModel):
    unit_id: str
    custodian_user_id: Optional[str] = None
    project_id: Optional[str] = None
    warehouse_id: Optional[str] = None
    guest: Optional[Guest] = None
    due_back_at: Optional[str] = None      # ГГГГ-ММ-ДД; за гост е задължителен
    note: Optional[str] = None


class CustodyAccept(BaseModel):
    note: Optional[str] = None             # състояние / как е потвърдил гостът
    file_ids: List[str] = []


class CustodyDecline(BaseModel):
    reason: Optional[str] = None
    kind: str = "refused"                  # refused | problem
    file_ids: List[str] = []


class CustodyRelease(BaseModel):
    warehouse_id: Optional[str] = None


@router.post("/assets/custody/give")
async def give_custody(data: CustodyGive, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    to = {k: getattr(data, k) for k in ("custodian_user_id", "project_id", "warehouse_id")}
    to["guest"] = data.guest.dict() if data.guest else None
    rec = await cs.handover(tenant, user, data.unit_id, to, note=data.note,
                            due_back_at=data.due_back_at)
    return await cs.present(tenant, rec, user)


@router.post("/assets/custody/{custody_id}/accept")
async def accept_custody(custody_id: str, data: Optional[CustodyAccept] = None,
                         user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    rec = await cs.accept(tenant, user, custody_id, data.dict() if data else None)
    return await cs.present(tenant, rec, user)


@router.post("/assets/custody/{custody_id}/decline")
async def decline_custody(custody_id: str, data: Optional[CustodyDecline] = None,
                          user: dict = Depends(get_current_user)):
    data = data or CustodyDecline()
    await cs.decline(_tenant(user), user, custody_id, reason=data.reason, kind=data.kind,
                     file_ids=data.file_ids)
    return {"ok": True}


@router.post("/assets/custody/{custody_id}/cancel")
async def cancel_custody(custody_id: str, user: dict = Depends(get_current_user)):
    await cs.cancel(_tenant(user), user, custody_id)
    return {"ok": True}


@router.post("/assets/custody/{custody_id}/release")
async def release_custody(custody_id: str, data: Optional[CustodyRelease] = None,
                          user: dict = Depends(get_current_user)):
    """The responsibility ends when the store takes the asset back: at once when the store
    itself does it, otherwise a return that waits for its „Прието“."""
    tenant = _tenant(user)
    rec = await tenant.asset_custody.get(custody_id, {"_id": 0})
    if not rec:
        raise HTTPException(status_code=404, detail="Not found")
    if rec["status"] != cs.ACCEPTED:
        raise HTTPException(status_code=400, detail="Not active")
    if not (data and data.warehouse_id):
        raise HTTPException(status_code=422, detail="Изберете склад, който да приеме инструмента")
    out = await cs.handover(tenant, user, rec["unit_id"], {"warehouse_id": data.warehouse_id})
    return {"ok": True, "status": out["status"]}


@router.get("/assets/custody/my")
async def my_custody(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    out = await cs.mine(tenant, user)
    units = await tenant.asset_units.find(
        {"id": {"$in": out.pop("unit_ids")}},
        {"_id": 0, "id": 1, "item_id": 1, "qr_id": 1, "status": 1, "kind": 1, "plate": 1,
         "location_type": 1, "location_id": 1}).to_list(1000)
    items = await tenant.asset_items.get_many([u.get("item_id") for u in units],
                                              {"_id": 0, "name": 1, "brand": 1, "model": 1, "type": 1})
    waiting = {r["unit_id"]: r for r in out["outgoing"]}
    for u in units:
        item = items.get(u.get("item_id")) or {}
        u.update({"item_name": item.get("name") or u.get("plate") or "", "brand": item.get("brand"),
                  "model": item.get("model"), "item_type": item.get("type"),
                  "pending": waiting.get(u["id"])})
    return {"items": sorted(units, key=lambda u: u["item_name"]), **out}


@router.get("/assets/custody/my-pending")
async def my_pending_custody(user: dict = Depends(get_current_user)):
    return {"items": await cs.incoming(_tenant(user), user)}


@router.get("/assets/custody/targets")
async def custody_targets(user: dict = Depends(get_current_user)):
    """Names only — a worker chooses a colleague without the user list and its contacts."""
    tenant = _tenant(user)
    people = await tenant.users.find(
        {"is_active": {"$ne": False}, "id": {"$ne": user["id"]}, "role": {"$ne": "Viewer"}},
        {"_id": 0, "id": 1, "name": 1, "first_name": 1, "last_name": 1, "email": 1}).to_list(1000)
    stores = await tenant.warehouses.find({"active": {"$ne": False}}, {"_id": 0, "id": 1, "name": 1}).to_list(300)
    projects = await tenant.projects.find({"status": "Active"}, {"_id": 0, "id": 1, "name": 1, "code": 1}).to_list(500)
    return {"people": sorted(({"id": p["id"], "name": cs.user_name(p) or p["id"]} for p in people),
                             key=lambda p: p["name"]),
            "warehouses": [{"id": w["id"], "name": w.get("name") or w["id"]} for w in stores],
            "projects": [{"id": p["id"], "name": p.get("name") or p.get("code") or p["id"]}
                         for p in projects]}


@router.get("/assets/custody/unit/{unit_id}")
async def unit_custody(unit_id: str, user: dict = Depends(get_current_user)):
    return await cs.state(_tenant(user), unit_id, user)


@router.get("/assets/custody/unit/{unit_id}/history")
async def unit_custody_history(unit_id: str, user: dict = Depends(get_current_user)):
    return {"items": await cs.history(_tenant(user), unit_id, user)}


@router.get("/assets/custody/alerts")
async def custody_alerts(user: dict = Depends(get_current_user)):
    if user.get("role") not in ADMIN_ROLES:
        raise HTTPException(status_code=403, detail="Admin access required")
    threshold = (datetime.now(timezone.utc) - timedelta(hours=PENDING_ALERT_HOURS)).isoformat()
    out = await cs.alerts(_tenant(user), pending_before=threshold)
    return {**out, "pending_hours": PENDING_ALERT_HOURS}
