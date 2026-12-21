"""
Routes - Asset Intake Pending (заскладяване с одобрение).

Поток: всеки (с право) подава заскладяване → запис в asset_intake_pending (status=pending).
Админ преглежда → одобри (поединично или накуп) → ЧАК ТОГАВА се създава реален
артикул + бройка + QR на избраното място. Или отхвърля.
Едно правило за всички: и админ минава през pending.

RC90 WP-11: инструмент или машина, купени на бон, идват тук сами като чернова
(``source = receipt``, ``services/assets/intake.py``, Р197). Одобрението е веднъж: записът се
заема (``approving``), преди да се създаде каквото и да е, така че двама одобряващи не правят
две бройки (SKLAD-14). Човек отговаря за вещта чак след своето „Прието“ — одобрението му я
предава, не му я записва (FLOW-011).
"""
from fastapi import APIRouter, Body, Depends, HTTPException
from typing import Optional, List
from pydantic import BaseModel
from datetime import datetime, timedelta, timezone
import uuid

from app.db import db
from app.deps.auth import get_current_user, require_admin
from app.routes.asset_item_types import all_type_keys, BUILTIN_TYPES
from app.routes.assets_qr import _make_qr
from app.services.assets import custody as cs
from app.services.assets.intake import drafts_from_invoices
from app.services.assets.vehicles import new_unit_fields
from app.tenancy.guard import TenantContext
from app.permissions.deps import require_permission
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["AssetIntakePending"])

REVIEW_ROLES = ["Admin", "Owner"]
#: an approval that died half-way is taken over after this long
CLAIM_MINUTES = 10


class IntakeSubmit(BaseModel):
    location_type: str          # warehouse | project | employee | guest
    location_id: Optional[str] = None
    location_name: Optional[str] = None
    suggestion: dict            # name, type_label, type_key, brand, model, serial_no, ...
    matched_item_id: Optional[str] = None
    photo_b64: Optional[str] = None     # умалена снимка за преглед


def _now():
    return datetime.now(timezone.utc).isoformat()


async def _can_submit(user: dict) -> bool:
    """Админ/Owner винаги. Техник/SiteManager — само ако е включено във фирмените настройки."""
    if user["role"] in ["Admin", "Owner"]:
        return True
    org = await _tenant(user).own_organization({"_id": 0, "asset_intake_roles": 1}) or {}
    intake = org.get("asset_intake_roles", {})
    if user["role"] == "SiteManager":
        return bool(intake.get("site_manager"))
    if user["role"] in ["Technician", "Worker", "Warehousekeeper"]:
        return bool(intake.get("technician"))
    return False


@router.get("/assets/intake/can-submit")
async def can_submit(user: dict = Depends(get_current_user)):
    return {"allowed": await _can_submit(user)}


@router.post("/assets/intake/submit", status_code=201)
async def submit_intake(data: IntakeSubmit, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if not await _can_submit(user):
        raise HTTPException(status_code=403, detail="Нямате право да заскладявате")
    if data.location_type == "guest":
        # FLOW-011: a guest needs a phone and a return date — a handover of an existing asset
        raise HTTPException(status_code=422,
                            detail="На гост се предава след заскладяването — с телефон и срок за връщане")
    rec = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "status": "pending",
        "location_type": data.location_type,
        "location_id": data.location_id,
        "location_name": data.location_name,
        "suggestion": data.suggestion or {},
        "matched_item_id": data.matched_item_id,
        "photo_b64": data.photo_b64,
        "submitted_by": user["id"],
        "submitted_by_name": user.get("name") or user.get("email") or user["id"],
        "submitted_at": _now(),
        "reviewed_by": None,
        "reviewed_at": None,
    }
    await tenant.asset_intake_pending.insert_one(rec)
    return {"id": rec["id"], "status": "pending"}


@router.get("/assets/intake/pending")
async def list_pending(user: dict = Depends(require_admin)):
    tenant = _tenant(user)
    recs = await tenant.asset_intake_pending.find(
        {"org_id": user["org_id"], "status": {"$in": ["pending", "approving"]}}, {"_id": 0}
    ).sort("submitted_at", 1).to_list(500)
    return {"items": recs, "count": len(recs)}


async def _materialize(tenant: TenantData, rec: dict, reviewer: dict) -> dict:
    """Създава реалния артикул + бройка + QR от зает (``approving``) запис.

    W0-02 PR-04: `tenant` is bound to the tenant-resolved handle of the caller, so every
    write lands in the caller's tenant database. A second run for the same record (a taken
    over approval) finds the asset by ``from_intake`` and only finishes the handover.
    """
    org, _db = tenant.org_id, tenant._db                              # noqa: SLF001
    person = rec.get("location_id") if rec.get("location_type") == "employee" else None
    if person:
        u = await tenant.users.get(person, {"_id": 0, "id": 1, "is_active": 1})
        person = person if u and u.get("is_active") is not False else None
    made = await tenant.asset_units.find_one({"from_intake": rec["id"]}, {"_id": 0})
    if made:
        return await _hand_to(tenant, reviewer, person,
                              {"item_id": made["item_id"], "unit_id": made["id"], "qr_id": made["qr_id"]})
    s = rec.get("suggestion", {})
    # тип
    type_key = s.get("type_key")
    if not type_key and s.get("type_label"):
        label = s["type_label"].strip()
        keys = await all_type_keys(org, db_handle=_db)
        # съпоставяне по label
        label_map = {b["label_bg"].lower(): b["key"] for b in BUILTIN_TYPES}
        async for t in tenant.asset_item_types.find({}, {"_id": 0, "key": 1, "label_bg": 1}):
            label_map[(t["label_bg"] or "").lower()] = t["key"]
        type_key = label_map.get(label.lower())
        if not type_key:
            import re
            type_key = re.sub(r"[^a-z0-9а-я]+", "_", label.lower()).strip("_") or "tool"
            await tenant.asset_item_types.insert_one({
                "id": str(uuid.uuid4()), "org_id": org, "key": type_key,
                "label_bg": label, "created_by": reviewer["id"],
            })
    if not type_key:
        type_key = "tool"

    # артикул — съществуващ или нов
    item_id = rec.get("matched_item_id")
    if item_id and not await tenant.asset_items.get(item_id, {"_id": 0, "id": 1}):
        item_id = None
    if not item_id:
        item_id = str(uuid.uuid4())
        await tenant.asset_items.insert_one({
            "id": item_id, "org_id": org, "name": (s.get("name") or "").strip() or "Без име",
            "type": type_key, "group": s.get("group"), "brand": s.get("brand"), "model": s.get("model"),
            "article_no": s.get("article_no"), "unit": "бр",
            "purchase_price": s.get("estimated_price_eur"), "purchase_currency": "EUR",
            "purchase_date": datetime.now(timezone.utc).date().isoformat(),
            "warranty_months": s.get("warranty_months"), "activities": s.get("activities") or [],
            "photo_url": (
                rec.get("photo_b64") if not rec.get("photo_b64")
                else (rec["photo_b64"] if rec["photo_b64"].startswith("data:") else f"data:image/jpeg;base64,{rec['photo_b64']}")
            ),
            "is_active": True, "created_at": _now(), "created_by": reviewer["id"],
        })

    # бройка + QR
    unit_id = str(uuid.uuid4())
    item = await tenant.asset_items.get(item_id, {"_id": 0, "name": 1, "type": 1})
    code = (s.get("serial_no") or "").strip()
    qr = await _make_qr(org, reviewer["id"], "asset_unit", unit_id, (item or {}).get("name", ""), code,
                        db_handle=_db)
    loc_type = rec.get("location_type")
    loc_id = rec.get("location_id")
    if loc_type == "employee":
        loc_type = loc_id = None        # идва при човека чак с неговото „Прието“
    # guest локация (стари записи) се пази като тип guest с името
    await tenant.asset_units.insert_one({
        "id": unit_id, "org_id": org, "item_id": item_id, "qr_id": qr["qr_id"],
        "serial_no": code or None, "inventory_no": None, "status": "available",
        "location_type": loc_type if loc_id or loc_type == "guest" else None,
        "location_id": loc_id, "location_name_cached": rec.get("location_name") if loc_type else None,
        # дата/гаранция/цена на ниво БРОЙКА (всяка вещ си има своите)
        "purchase_date": s.get("purchase_date") or datetime.now(timezone.utc).date().isoformat(),
        "warranty_months": s.get("warranty_months"),
        "purchase_price": s.get("estimated_price_eur"),
        "notes": None, "is_active": True, "created_at": _now(), "created_by": reviewer["id"],
        "from_intake": rec["id"],
        **{k: rec[k] for k in ("source_receipt_id", "source_invoice_id", "source_line_id",
                               "supplier_name", "document_no") if rec.get(k)},
        **new_unit_fields((item or {}).get("type")),
    })
    return await _hand_to(tenant, reviewer, person,
                          {"item_id": item_id, "unit_id": unit_id, "qr_id": qr["qr_id"]})


async def _hand_to(tenant: TenantData, reviewer: dict, person: Optional[str], refs: dict) -> dict:
    if not person:
        return refs
    unit = await cs.state(tenant, refs["unit_id"], reviewer)
    if unit["holder_user_id"] != person and not unit["pending"]:
        await cs.handover(tenant, reviewer, refs["unit_id"], {"custodian_user_id": person}, system=True)
    return {**refs, "waiting_for": person}


async def _approve(tenant: TenantData, intake_id: str, user: dict) -> Optional[dict]:
    """Одобрение веднъж: ``None`` = някой друг вече го е разгледал."""
    stale = (datetime.now(timezone.utc) - timedelta(minutes=CLAIM_MINUTES)).isoformat()
    rec = await tenant.asset_intake_pending.find_one_and_update(
        {"id": intake_id, "$or": [{"status": "pending"},
                                  {"status": "approving", "claimed_at": {"$lt": stale}}]},
        {"$set": {"status": "approving", "claimed_at": _now(), "claimed_by": user["id"]}},
        projection={"_id": 0})
    if rec is None:
        return None
    try:
        created = await _materialize(tenant, rec, user)
    except Exception:
        await tenant.asset_intake_pending.update_one(
            {"id": intake_id, "status": "approving"}, {"$set": {"status": "pending"}})
        raise
    await tenant.asset_intake_pending.update_one(
        {"id": intake_id, "status": "approving"},
        {"$set": {"status": "approved", "reviewed_by": user["id"], "reviewed_at": _now(), "created_refs": created}},
    )
    return created


@router.post("/assets/intake/{intake_id}/approve")
async def approve_intake(
    intake_id: str,
    ctx: TenantContext = Depends(require_permission(
        "asset_intake.approve", module="M8", scope="company", resource_type="asset_intake",
        legacy_check=lambda user, request: user["role"] in REVIEW_ROLES,
    )),
):
    user = ctx.user
    # W0-02 PR-04: ONE tenant for authorization, ownership and data. In
    # off/shadow ctx is the legacy compat context (user["org_id"] + global db,
    # exactly as before); in enforce it is the registry-resolved active tenant.
    tdb = await ctx.db()
    rec = await tdb.asset_intake_pending.find_one({"id": intake_id, **ctx.owner_filter()}, {"_id": 0})
    if not ctx.owns(rec):
        raise HTTPException(status_code=404, detail="Not found")   # foreign == missing
    if rec["status"] not in ("pending", "approving"):
        raise HTTPException(status_code=400, detail="Already reviewed")
    created = await _approve(TenantData.for_context(tdb, ctx), intake_id, user)
    if created is None:
        raise HTTPException(status_code=400, detail="Already reviewed")
    return {"ok": True, **created}


class BulkApprove(BaseModel):
    ids: List[str]


@router.post("/assets/intake/approve-bulk")
async def approve_bulk(data: BulkApprove, user: dict = Depends(require_admin)):
    tenant = _tenant(user)
    done, failed = [], []
    for iid in dict.fromkeys(data.ids):
        try:
            created = await _approve(tenant, iid, user)
        except Exception:
            created = None
        (failed if created is None else done).append(iid)
    return {"approved": done, "failed": failed}


@router.post("/assets/intake/sync-receipts")
async def sync_receipts(user: dict = Depends(require_admin)):
    """„Вземи от боновете“ — черновите за инструменти от вече одобрени бонове, които още
    нямат такива. Може да се пуска колкото пъти трябва: нищо не се дублира."""
    return {"created": len(await drafts_from_invoices(_tenant(user), None))}


@router.get("/assets/intake/locations")
async def intake_locations(type: str, user: dict = Depends(get_current_user)):
    """Леки списъци за избор на локация при заскладяване. Достъпно за всеки с право да заскладява.
    type: warehouse | project | employee"""
    tenant = _tenant(user)
    if not await _can_submit(user):
        raise HTTPException(status_code=403, detail="Нямате право да заскладявате")
    org = user["org_id"]
    if type == "warehouse":
        rows = await tenant.warehouses.find({"org_id": org}, {"_id": 0, "id": 1, "name": 1}).to_list(300)
        return {"items": [{"id": w["id"], "name": w.get("name") or w["id"]} for w in rows]}
    if type == "project":
        rows = await tenant.projects.find(
            {"org_id": org, "status": {"$in": ["Active", "Draft"]}},
            {"_id": 0, "id": 1, "name": 1, "code": 1},
        ).to_list(500)
        return {"items": [{"id": p["id"], "name": p.get("name") or p.get("code") or p["id"]} for p in rows]}
    if type == "employee":
        rows = await tenant.users.find(
            {"org_id": org}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "name": 1, "email": 1, "role": 1, "avatar_url": 1}
        ).to_list(500)
        items = []
        for u in rows:
            nm = u.get("name") or f"{u.get('first_name','')} {u.get('last_name','')}".strip() or u.get("email") or u["id"]
            items.append({"id": u["id"], "name": nm, "role": u.get("role"), "avatar_url": u.get("avatar_url")})
        return {"items": items}
    raise HTTPException(status_code=400, detail="Invalid type")


@router.post("/assets/intake/{intake_id}/reject")
async def reject_intake(intake_id: str, data: Optional[dict] = Body(default=None),
                        user: dict = Depends(require_admin)):
    """RC90 WP-14 (FLOW-034 §Отказ): a refusal always carries its reason (422 without one)."""
    tenant = _tenant(user)
    org = user["org_id"]
    waiting = {"id": intake_id, "org_id": org, "status": "pending"}
    rec = await tenant.asset_intake_pending.find_one(waiting, {"_id": 0, "photo_b64": 0})
    if not rec:
        raise HTTPException(status_code=404, detail="Not found")
    reason = (data or {}).get("reason")
    reason = reason.strip()[:500] if isinstance(reason, str) else ""
    if not reason:
        raise HTTPException(status_code=422, detail={
            "error_code": "REASON_REQUIRED", "message": "Напишете причина за отказа"})
    res = await tenant.asset_intake_pending.update_one(waiting, {"$set": {
        "status": "rejected", "reject_reason": reason, "reviewed_by": user["id"], "reviewed_at": _now()}})
    if res.matched_count != 1:
        raise HTTPException(status_code=404, detail="Not found")
    from app.services import decision_notice                      # RC90 fix-14 (FLOW-034)
    await decision_notice.refused(tenant, user, kind="asset_intake", record_id=intake_id, reason=reason, at=None,
                                  people=[rec.get("submitted_by")],
                                  about=(rec.get("suggestion") or {}).get("name"))
    return {"ok": True}
