"""
Routes - Asset Items (артикули — каталог на машини/инструменти).
Нова колекция asset_items. НЕ пипа съществуващи колекции.
Моделът е Артикул (каталог) -> Активи (физически бройки, идват в Етап 1B).
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from typing import Optional, List
from pydantic import BaseModel
from datetime import datetime, timezone
import uuid
import re

from app.db import db
from app.master_data.legacy_adapter import guarded_identity_delete
from app.deps.auth import get_current_user, require_admin
from app.routes.asset_item_types import all_type_keys
from app.services.assets.custody import hide_money
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["AssetItems"])

ASSET_ITEM_TYPES = ["machine", "tool"]
ENTITY_TYPE = "asset_item"
ITEM_AUDIT_FIELDS = ("name", "type", "group", "brand", "model", "article_no", "unit",
                     "purchase_price", "purchase_currency", "purchase_date", "warranty_months",
                     "is_active")


# ── AuditEvent (FIX-AUD-02) ────────────────────────────────────────
# CLAUDE.md §2.8 / §14 and FLOW-040: every write here records one canonical W0-04
# AuditEvent (hash-chained ``audit_events``) through ``record_event``, the writer of the
# hardened routes, written only AFTER the business write — a refused or invalid request
# leaves no event. Asset history is R2 (FLOW-040 §6); FLOW-011 owns assets and QR.
async def _audit(user: dict, action: str, entity_id: str, diff: dict) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R2_PROJECT_OPERATIONAL, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action=action, source_flow="FLOW-011", retention_class=RETENTION_R2_PROJECT_OPERATIONAL,
        entity_type=ENTITY_TYPE, entity_id=entity_id, structured_diff=diff,
        effective_role_assignments=[user.get("role") or ""], source_channel="api"))


class AssetItemCreate(BaseModel):
    name: str
    type: str = "tool"            # machine | tool
    group: Optional[str] = None
    brand: Optional[str] = None
    model: Optional[str] = None
    article_no: Optional[str] = None
    unit: str = "бр"
    purchase_price: Optional[float] = None
    purchase_currency: str = "EUR"
    purchase_date: Optional[str] = None
    warranty_months: Optional[int] = None
    activities: List[str] = []
    photo_url: Optional[str] = None


class AssetItemUpdate(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    group: Optional[str] = None
    brand: Optional[str] = None
    model: Optional[str] = None
    article_no: Optional[str] = None
    unit: Optional[str] = None
    purchase_price: Optional[float] = None
    purchase_currency: Optional[str] = None
    purchase_date: Optional[str] = None
    warranty_months: Optional[int] = None
    activities: Optional[List[str]] = None
    photo_url: Optional[str] = None
    is_active: Optional[bool] = None


def _parse_filters(filters: Optional[str]) -> dict:
    if not filters:
        return {}
    result = {}
    for part in filters.split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            result[key] = value
    return result


def _build_query(filters: dict, base_query: dict) -> dict:
    query = base_query
    for key, value in filters.items():
        if "." in key:
            field, op = key.rsplit(".", 1)
        else:
            field, op = key, "equals"
        if op == "contains":
            query[field] = {"$regex": re.escape(value), "$options": "i"}
        elif op == "equals":
            query[field] = value
        elif op == "in":
            query[field] = {"$in": value.split("|")}
        elif op == "bool":
            query[field] = value.lower() == "true"
    return query


async def _count_units(org_id: str, item_id: str) -> int:
    # Units (asset_units) come in Етап 1B; collection may not exist yet -> 0.
    tenant = TenantData.for_resolved_org(db, org_id)
    try:
        return await tenant.asset_units.count_documents({"org_id": org_id, "item_id": item_id})
    except Exception:
        return 0


@router.get("/assets/items")
async def list_asset_items(
    user: dict = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    sort_by: str = Query("name"),
    sort_dir: str = Query("asc"),
    search: Optional[str] = None,
    filters: Optional[str] = None,
    type: Optional[str] = None,
    active_only: bool = False,
):
    """List asset items (артикули) with pagination, sorting, search, filters."""
    tenant = _tenant(user)
    base_query = {"org_id": user["org_id"]}
    if type:
        base_query["type"] = type
    if active_only:
        base_query["is_active"] = True

    query = _build_query(_parse_filters(filters), base_query)

    if search:
        query["$or"] = [
            {"name": {"$regex": re.escape(search), "$options": "i"}},
            {"brand": {"$regex": re.escape(search), "$options": "i"}},
            {"model": {"$regex": re.escape(search), "$options": "i"}},
            {"article_no": {"$regex": re.escape(search), "$options": "i"}},
        ]

    total = await tenant.asset_items.count_documents(query)
    sort_direction = 1 if sort_dir == "asc" else -1
    skip = (page - 1) * page_size
    items = (
        await tenant.asset_items.find(query, {"_id": 0})
        .sort(sort_by, sort_direction)
        .skip(skip)
        .limit(page_size)
        .to_list(page_size)
    )
    for it in items:
        it["asset_count"] = await _count_units(user["org_id"], it["id"])
        hide_money(user, it, "purchase_price")               # R20 / Р182

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
    }


@router.post("/assets/items", status_code=201)
async def create_asset_item(data: AssetItemCreate, user: dict = Depends(require_admin)):
    tenant = _tenant(user)
    valid_types = await all_type_keys(user["org_id"])
    if data.type not in valid_types:
        raise HTTPException(status_code=400, detail="Invalid type")
    item = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "name": data.name.strip(),
        "type": data.type,
        "group": (data.group or "").strip() or None,
        "brand": (data.brand or "").strip() or None,
        "model": (data.model or "").strip() or None,
        "article_no": (data.article_no or "").strip() or None,
        "unit": (data.unit or "бр").strip() or "бр",
        "purchase_price": data.purchase_price,
        "purchase_currency": data.purchase_currency or "EUR",
        "purchase_date": data.purchase_date,
        "warranty_months": data.warranty_months,
        "activities": data.activities or [],
        "photo_url": data.photo_url,
        "is_active": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": user["id"],
    }
    await tenant.asset_items.insert_one(item)
    await _audit(user, "asset_item.created", item["id"],
                 {"after": {k: item.get(k) for k in ITEM_AUDIT_FIELDS}})
    item.pop("_id", None)
    item["asset_count"] = 0
    return item


@router.get("/assets/items/{item_id}")
async def get_asset_item(item_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    item = await tenant.asset_items.find_one({"id": item_id, "org_id": user["org_id"]}, {"_id": 0})
    if not item:
        raise HTTPException(status_code=404, detail="Not found")
    item["asset_count"] = await _count_units(user["org_id"], item_id)
    return hide_money(user, item, "purchase_price")


@router.put("/assets/items/{item_id}")
async def update_asset_item(item_id: str, data: AssetItemUpdate, user: dict = Depends(require_admin)):
    tenant = _tenant(user)
    update = {k: v for k, v in data.dict(exclude_unset=True).items()}
    if "type" in update:
        valid_types = await all_type_keys(user["org_id"])
        if update["type"] not in valid_types:
            raise HTTPException(status_code=400, detail="Invalid type")
    if not update:
        raise HTTPException(status_code=400, detail="Nothing to update")
    before = await tenant.asset_items.find_one_and_update(
        {"id": item_id, "org_id": user["org_id"]}, {"$set": update},
        projection={"_id": 0, **{k: 1 for k in update}})
    if before is None:
        raise HTTPException(status_code=404, detail="Not found")
    await _audit(user, "asset_item.updated", item_id, {
        "before": {k: before.get(k) for k in update}, "after": update})
    item = await tenant.asset_items.find_one({"id": item_id, "org_id": user["org_id"]}, {"_id": 0})
    item["asset_count"] = await _count_units(user["org_id"], item_id)
    return item


@router.delete("/assets/items/{item_id}")
async def delete_asset_item(item_id: str, request: Request, user: dict = Depends(require_admin)):
    # Safety: block delete if this артикул already has физически активи.
    tenant = _tenant(user)
    if await _count_units(user["org_id"], item_id) > 0:
        raise HTTPException(status_code=400, detail="Има активи към този артикул")
    if await tenant.asset_items.find_one({"id": item_id, "org_id": user["org_id"]}) is None:
        raise HTTPException(status_code=404, detail="Not found")
    done = await guarded_identity_delete(user, request, db, collection="asset_items",
                                         legacy_id=item_id, deleted_response={"deleted": True})
    if done is not None:
        return done
    gone = await tenant.asset_items.find_one_and_delete(
        {"id": item_id, "org_id": user["org_id"]},
        projection={"_id": 0, **{k: 1 for k in ITEM_AUDIT_FIELDS}})
    if gone is None:
        raise HTTPException(status_code=404, detail="Not found")
    await _audit(user, "asset_item.deleted", item_id,
                 {"before": {k: gone.get(k) for k in ITEM_AUDIT_FIELDS}})
    return {"deleted": True}
