"""
Routes - Counterparties (Suppliers and Clients) with pagination and filters.
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from typing import Optional
from datetime import datetime, timezone
import uuid
import re

from app.db import db
from app.tenancy.data_access import TenantData
from app.deps.auth import get_current_user
from app.deps.modules import require_m5
from app.utils.audit import log_audit
from app.master_data.legacy_adapter import guarded_identity_delete
from app.master_data import counterparty_merge as cpm   # RC90 WP-15 (FLOW-032 merge)
from app.services.project_lifecycle import require_key
from ..models.finance import CounterpartyCreate, CounterpartyUpdate

router = APIRouter(tags=["Counterparties"])


def _tenant(user: dict) -> TenantData:
    """W0-03E-A1: the session user's tenant view of the legacy database."""
    return TenantData.for_user(db, user)


def _refuse_merged(counterparty: dict) -> None:
    """RC90 WP-15: a merged record is history — it is changed only by the reversal."""
    if counterparty.get("merged_into"):
        raise HTTPException(status_code=409, detail={
            "error_code": "COUNTERPARTY_MERGED",
            "message": "Записът е слят в друг контрагент и не се променя",
            "merged_into": counterparty["merged_into"]})


def finance_permission(user: dict) -> bool:
    """Check if user has finance access"""
    return user["role"] in ["Admin", "Owner", "Accountant"]


def parse_filters(filters: Optional[str]) -> dict:
    """
    Parse filter string like 'name.contains=test,type.in=supplier|client,active.bool=true'
    Supports operators: contains, equals, in, bool, min, max, from, to
    """
    if not filters:
        return {}
    result = {}
    for part in filters.split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            result[key] = value
    return result


def build_mongo_query(org_id: str, filters: dict, base_query: dict = None) -> dict:
    """Build MongoDB query from parsed filters with full operator support"""
    query = base_query or {"org_id": org_id}
    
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
        elif op == "min":
            if field not in query:
                query[field] = {}
            query[field]["$gte"] = float(value)
        elif op == "max":
            if field not in query:
                query[field] = {}
            query[field]["$lte"] = float(value)
        elif op == "from":
            if field not in query:
                query[field] = {}
            query[field]["$gte"] = value
        elif op == "to":
            if field not in query:
                query[field] = {}
            query[field]["$lte"] = value
    
    return query


# ── Counterparties CRUD ────────────────────────────────────────────

@router.get("/counterparties")
async def list_counterparties(
    user: dict = Depends(require_m5),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    sort_by: str = Query("name"),
    sort_dir: str = Query("asc"),
    search: Optional[str] = None,
    filters: Optional[str] = None,
    type: Optional[str] = None,
    active_only: bool = True,
):
    """List counterparties with pagination, sorting, and filters"""
    tenant = _tenant(user)
    base_query = {"org_id": user["org_id"]}
    
    if type:
        base_query["type"] = type
    if active_only:
        base_query["active"] = True
    
    # Parse additional filters
    parsed_filters = parse_filters(filters)
    query = build_mongo_query(user["org_id"], parsed_filters, base_query)
    
    # Global search
    if search:
        query["$or"] = [
            {"name": {"$regex": re.escape(search), "$options": "i"}},
            {"eik": {"$regex": re.escape(search), "$options": "i"}},
            {"vat_number": {"$regex": re.escape(search), "$options": "i"}},
            {"email": {"$regex": re.escape(search), "$options": "i"}},
            {"phone": {"$regex": re.escape(search), "$options": "i"}},
        ]
    
    # Count total
    total = await tenant.counterparties.count_documents(query)
    
    # Sort
    sort_direction = 1 if sort_dir == "asc" else -1
    
    # Paginate
    skip = (page - 1) * page_size
    counterparties = await tenant.counterparties.find(query, {"_id": 0}).sort(sort_by, sort_direction).skip(skip).limit(page_size).to_list(page_size)
    
    # Add invoice counts
    for cp in counterparties:
        # Count invoices where this is the supplier — RC90 WP-15: also the ones entered
        # under a record later merged into this one (a merge does not rewrite documents)
        ids = [cp["id"]] if cp.get("merged_into") else await cpm.family_ids(tenant, cp["id"])
        invoice_count = await tenant.invoices.count_documents({
            "org_id": user["org_id"],
            "supplier_counterparty_id": {"$in": ids}
        })
        cp["invoice_count"] = invoice_count
    
    return {
        "items": counterparties,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
    }


@router.post("/counterparties", status_code=201)
async def create_counterparty(data: CounterpartyCreate, user: dict = Depends(require_m5)):
    """Create a new counterparty (supplier/client)"""
    tenant = _tenant(user)
    if not finance_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    # Normalize EIK - treat empty string as None
    eik_value = data.eik.strip() if data.eik else None
    
    # Check EIK uniqueness if provided and not empty
    if eik_value:
        # RC90 WP-15 (FLOW-033): the same ЕИК however it is typed ("BG…", spaces)
        existing = await cpm.find_same_eik(tenant, eik_value)
        if existing:
            raise HTTPException(status_code=400, detail="Counterparty with this EIK already exists")
    
    now = datetime.now(timezone.utc).isoformat()
    counterparty = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "name": data.name,
        "type": data.type,
        "vat_number": data.vat_number,
        "address": data.address,
        "phone": data.phone,
        "email": data.email,
        "contact_person": data.contact_person,
        "payment_terms_days": data.payment_terms_days,
        "notes": data.notes,
        "active": data.active,
        "created_at": now,
        "updated_at": now,
    }
    
    # Only include EIK if it's not empty (for sparse unique index)
    if eik_value:
        counterparty["eik"] = eik_value
    
    try:
        await tenant.counterparties.insert_one(counterparty)
    except Exception as e:
        if "duplicate key" in str(e).lower():
            raise HTTPException(status_code=400, detail="Duplicate key error")
        raise
    
    await log_audit(user["org_id"], user["id"], user["email"], "counterparty_created", "counterparty", counterparty["id"],
                    {"name": data.name, "type": data.type})
    
    return {k: v for k, v in counterparty.items() if k != "_id"}


# ── RC90 WP-15 (FLOW-032): duplicates → review → merge, history kept ──────────────

class _MergePair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    target_id: str


class CounterpartyMergeBody(_MergePair):
    preview_token: str
    confirm: bool = False
    reason: Optional[str] = None


class CounterpartyUnmergeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Optional[str] = None


@router.get("/counterparties/duplicates")
async def list_counterparty_duplicates(user: dict = Depends(require_m5)):
    """Records with the same ЕИК, and hints by the same name. Writes nothing."""
    cpm.require_reader(user)
    return await cpm.duplicate_groups(_tenant(user))


@router.get("/counterparties/merge-preview")
async def counterparty_merge_preview(source_id: str, target_id: str,
                                     user: dict = Depends(require_m5)):
    """The review step: conflicts, documents, what changes and what does not."""
    return await cpm.preview(_tenant(user), user, source_id, target_id)


@router.post("/counterparties/merge")
async def merge_counterparties(data: CounterpartyMergeBody, user: dict = Depends(require_m5),
                               idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    return await cpm.merge(_tenant(user), user, require_key(idempotency_key), **data.model_dump())


@router.post("/counterparties/{counterparty_id}/unmerge")
async def unmerge_counterparty(counterparty_id: str, data: CounterpartyUnmergeBody,
                               user: dict = Depends(require_m5),
                               idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    return await cpm.unmerge(_tenant(user), user, require_key(idempotency_key),
                             source_id=counterparty_id, reason=data.reason)


@router.get("/counterparties/{counterparty_id}/merge-history")
async def counterparty_merge_history(counterparty_id: str, user: dict = Depends(require_m5)):
    """Every merge and reversal of this record, with BOTH records as they were."""
    return {"items": await cpm.history(_tenant(user), user, counterparty_id)}


@router.get("/counterparties/{counterparty_id}")
async def get_counterparty(counterparty_id: str, user: dict = Depends(require_m5)):
    """Get counterparty details"""
    tenant = _tenant(user)
    counterparty = await tenant.counterparties.find_one(
        {"id": counterparty_id, "org_id": user["org_id"]},
        {"_id": 0}
    )
    if not counterparty:
        raise HTTPException(status_code=404, detail="Counterparty not found")
    
    # Get related invoices summary (RC90 WP-15: with the records merged into this one)
    ids = await cpm.family_ids(tenant, counterparty_id)
    counterparty["merged_from"] = ids[1:]
    invoices = await tenant.invoices.find(
        {"org_id": user["org_id"], "supplier_counterparty_id": {"$in": ids}},
        {"_id": 0, "id": 1, "invoice_no": 1, "total": 1, "status": 1, "issue_date": 1}
    ).sort("issue_date", -1).to_list(20)
    
    counterparty["recent_invoices"] = invoices
    counterparty["total_invoiced"] = sum(inv.get("total", 0) for inv in invoices)
    
    return counterparty


@router.put("/counterparties/{counterparty_id}")
async def update_counterparty(counterparty_id: str, data: CounterpartyUpdate, user: dict = Depends(require_m5)):
    """Update counterparty"""
    if not finance_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    counterparty = await _tenant(user).counterparties.get(counterparty_id)
    if not counterparty:
        raise HTTPException(status_code=404, detail="Counterparty not found")
    _refuse_merged(counterparty)
    
    # Check EIK uniqueness if changed
    if data.eik and data.eik != counterparty.get("eik"):
        existing = await cpm.find_same_eik(_tenant(user), data.eik, exclude_id=counterparty_id)
        if existing:
            raise HTTPException(status_code=400, detail="Counterparty with this EIK already exists")
    
    update = {k: v for k, v in data.model_dump().items() if v is not None}
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    
    await _tenant(user).counterparties.update_one({"id": counterparty_id}, {"$set": update})
    return await _tenant(user).counterparties.get(counterparty_id, {"_id": 0})


@router.delete("/counterparties/{counterparty_id}")
async def delete_counterparty(counterparty_id: str, request: Request,
                              user: dict = Depends(require_m5)):
    """Delete counterparty (soft delete)"""
    if not finance_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    counterparty = await _tenant(user).counterparties.get(counterparty_id)
    if not counterparty:
        raise HTTPException(status_code=404, detail="Counterparty not found")
    _refuse_merged(counterparty)
    if len(await cpm.family_ids(_tenant(user), counterparty_id)) > 1:
        # RC90 WP-15: other records were merged into it — their documents resolve here
        raise HTTPException(status_code=409, detail={
            "error_code": "COUNTERPARTY_HAS_MERGED",
            "message": "В този контрагент са слети други записи — не се изтрива"})
    
    # Check if has invoices
    invoice_count = await _tenant(user).invoices.count({"supplier_counterparty_id": counterparty_id})
    if invoice_count > 0:
        # Soft delete only
        await _tenant(user).counterparties.update_one(
            {"id": counterparty_id, "org_id": user["org_id"]},
            {"$set": {"active": False, "updated_at": datetime.now(timezone.utc).isoformat()}}
        )
        return {"ok": True, "soft_deleted": True, "reason": "Has linked invoices"}
    
    done = await guarded_identity_delete(user, request, db, collection="counterparties",
                                         legacy_id=counterparty_id)
    if done is not None:
        return done
    await _tenant(user).counterparties.delete_one({"id": counterparty_id, "org_id": user["org_id"]})
    return {"ok": True}


@router.get("/counterparties/enums/types")
async def get_counterparty_types():
    """Get available counterparty types"""
    return {"types": ["supplier", "client", "both", "person"]}


# ── Counterparty-Client Linking ────────────────────────────────────────────────

@router.post("/counterparties/{counterparty_id}/link-client")
async def link_counterparty_to_client(counterparty_id: str, data: dict, user: dict = Depends(require_m5)):
    """Link a counterparty (type=person) to a client record"""
    tenant = _tenant(user)
    if not finance_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    counterparty = await tenant.counterparties.find_one({"id": counterparty_id, "org_id": user["org_id"]})
    if not counterparty:
        raise HTTPException(status_code=404, detail="Counterparty not found")
    
    client_id = data.get("client_id")
    if not client_id:
        raise HTTPException(status_code=400, detail="client_id is required")
    
    # Verify client exists
    client = await tenant.clients.find_one({"id": client_id, "org_id": user["org_id"]})
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    
    # Update counterparty
    await tenant.counterparties.update_one(
        {"id": counterparty_id},
        {"$set": {"client_id": client_id, "updated_at": datetime.now(timezone.utc).isoformat()}}
    )
    
    await log_audit(user["org_id"], user["id"], user["email"], "counterparty_linked", "counterparty", counterparty_id,
                    {"client_id": client_id})
    
    return {"ok": True, "client_id": client_id}


@router.delete("/counterparties/{counterparty_id}/unlink-client")
async def unlink_counterparty_from_client(counterparty_id: str, user: dict = Depends(require_m5)):
    """Unlink a counterparty from its client record"""
    tenant = _tenant(user)
    if not finance_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    counterparty = await tenant.counterparties.find_one({"id": counterparty_id, "org_id": user["org_id"]})
    if not counterparty:
        raise HTTPException(status_code=404, detail="Counterparty not found")
    
    await tenant.counterparties.update_one(
        {"id": counterparty_id},
        {"$unset": {"client_id": ""}, "$set": {"updated_at": datetime.now(timezone.utc).isoformat()}}
    )
    
    return {"ok": True}


@router.post("/counterparties/{counterparty_id}/auto-link-client")
async def auto_link_counterparty_to_client(counterparty_id: str, user: dict = Depends(require_m5)):
    """Auto-find or create client from counterparty phone and link them"""
    tenant = _tenant(user)
    if not finance_permission(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    counterparty = await tenant.counterparties.find_one({"id": counterparty_id, "org_id": user["org_id"]})
    if not counterparty:
        raise HTTPException(status_code=404, detail="Counterparty not found")
    
    phone = counterparty.get("phone")
    if not phone:
        raise HTTPException(status_code=400, detail="Counterparty has no phone number")
    
    # Normalize phone
    phone_normalized = re.sub(r"[^0-9+]", "", phone)
    if phone.startswith("+"):
        phone_normalized = "+" + re.sub(r"[^0-9]", "", phone[1:])
    else:
        phone_normalized = re.sub(r"[^0-9]", "", phone)
    
    # Find existing client
    existing_client = await tenant.clients.find_one({
        "org_id": user["org_id"],
        "phone_normalized": phone_normalized
    })
    
    if existing_client:
        client_id = existing_client["id"]
        created = False
    else:
        # Create new client from counterparty data
        name_parts = counterparty.get("name", "").split(" ", 1)
        first_name = name_parts[0] if name_parts else ""
        last_name = name_parts[1] if len(name_parts) > 1 else ""
        
        now = datetime.now(timezone.utc).isoformat()
        new_client = {
            "id": str(uuid.uuid4()),
            "org_id": user["org_id"],
            "first_name": first_name,
            "last_name": last_name,
            "phone": phone,
            "phone_normalized": phone_normalized,
            "email": counterparty.get("email"),
            "address": counterparty.get("address"),
            "notes": f"Създаден от контрагент: {counterparty.get('name')}",
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        }
        await tenant.clients.insert_one(new_client)
        client_id = new_client["id"]
        created = True
    
    # Link counterparty to client
    await tenant.counterparties.update_one(
        {"id": counterparty_id},
        {"$set": {"client_id": client_id, "updated_at": datetime.now(timezone.utc).isoformat()}}
    )
    
    return {"ok": True, "client_id": client_id, "created": created}
