"""
RC90 WP-09 — AI settings of the firm and Claude reading a receipt / invoice.

    GET  /api/ai/status                      any user: is AI available for my firm?
    GET  /api/ai/settings                    Owner / Admin: switch, model, key source (never the key)
                                             ?with_models=true (Owner): also the models the
                                             key may use, asked from the provider now
    PUT  /api/ai/settings                    Owner only: switch, model, key (stored encrypted)
    POST /api/ai/receipts/read-file          read a stored original -> reading (writes nothing)
    POST /api/ai/receipts/{intake_id}/read   read the intake's original -> fills the
                                             ``ocr_invoice_intake`` draft (WP-07 turns it into
                                             an invoice / expense after the human review)

Р76: without key / model / switch the AI is off and every path answers with an
empty reading + "AI не е настроен" — never a 500; manual entry continues.
An archived file is refused with 410 before any call (FLOW-029).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.db import db
from app.deps.auth import get_current_user
from app.services.ai import provider, receipt_reader
from app.services.ai import settings as ai_settings
from app.services.media.registry import refuse
from app.tenancy.data_access import TenantData

router = APIRouter(tags=["AI"])

SETTINGS_READ_ROLES = ("Owner", "Admin")
SETTINGS_WRITE_ROLES = ("Owner",)
#: Who may run the reading on someone else's upload (В8: the author always may).
OFFICE_ROLES = ("Owner", "Admin", "Accountant", "SiteManager")


def _tenant(user: dict) -> TenantData:
    return TenantData.for_user(db, user)


class AISettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    model: Optional[str] = Field(default=None, max_length=100)
    api_key: Optional[str] = Field(default=None, min_length=8, max_length=400)
    clear_api_key: bool = False


class ReadFile(BaseModel):
    file_id: str = Field(min_length=1, max_length=100)


async def _audit_settings(user: dict, change: dict) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action="settings.ai.updated", source_flow="FLOW-030",
        retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type="organization", entity_id=user["org_id"],
        scope_type="company", scope_id=user["org_id"],
        structured_diff=change,              # key-free: switch, model, key_stored, last4
        effective_role_assignments=[user.get("role") or ""], source_channel="api",
        tool_or_endpoint="PUT /api/ai/settings"))


# ── availability / settings ────────────────────────────────────────

@router.get("/ai/status")
async def ai_status(user: dict = Depends(get_current_user)):
    return await provider.availability(user.get("org_id"))


@router.get("/ai/settings")
async def get_ai_settings(with_models: bool = False, user: dict = Depends(get_current_user)):
    if user.get("role") not in SETTINGS_READ_ROLES:
        raise HTTPException(status_code=403, detail="Само собственик или администратор")
    if with_models and user.get("role") not in SETTINGS_WRITE_ROLES:
        raise HTTPException(status_code=403, detail="Моделът се избира само от собственика")
    view = ai_settings.public_view(await ai_settings.resolve(user["org_id"]))
    if with_models:
        found = await provider.list_models(user["org_id"])
        view.update(models=found["models"], models_status=found["status"])
    return view


@router.put("/ai/settings")
async def put_ai_settings(data: AISettingsUpdate, user: dict = Depends(get_current_user)):
    if user.get("role") not in SETTINGS_WRITE_ROLES:
        raise HTTPException(status_code=403, detail="AI се включва само от собственика")
    if data.api_key and data.clear_api_key:
        raise HTTPException(status_code=422, detail="api_key и clear_api_key не може заедно")
    if data.api_key and any(ch.isspace() for ch in data.api_key.strip()):
        raise HTTPException(status_code=422, detail="Невалиден ключ")
    try:
        change = await ai_settings.update(
            user["org_id"], user["id"], enabled=data.enabled, model=data.model,
            api_key=data.api_key, clear_api_key=data.clear_api_key)
    except ai_settings.SecretStoreUnavailable as exc:
        raise HTTPException(status_code=409, detail={
            "error_code": "AI_KEY_STORE_UNAVAILABLE", "message": str(exc)}) from None
    await _audit_settings(user, change)
    return ai_settings.public_view(await ai_settings.resolve(user["org_id"]))


# ── reading ────────────────────────────────────────────────────────

async def _read(user: dict, file_id: Optional[str]) -> dict:
    reading = await receipt_reader.read_receipt(user["org_id"], file_id, user["id"])
    if reading["status"] == receipt_reader.STATUS_ARCHIVED:
        raise refuse(410, "MEDIA_ARCHIVED", receipt_reader.ARCHIVED_WARNING)
    return reading


@router.post("/ai/receipts/read-file")
async def read_file(data: ReadFile, user: dict = Depends(get_current_user)):
    media = await _tenant(user).media_files.find_one(
        {"id": data.file_id, "org_id": user["org_id"]}, {"_id": 0, "owner_user_id": 1})
    if not media:
        raise HTTPException(status_code=404, detail="Файлът не е намерен")
    if media.get("owner_user_id") != user["id"] and user.get("role") not in OFFICE_ROLES:
        raise HTTPException(status_code=403, detail="Само своите файлове")
    return await _read(user, data.file_id)


@router.post("/ai/receipts/{intake_id}/read")
async def read_into_intake(intake_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    doc = await tenant.ocr_invoice_intake.find_one(
        {"id": intake_id, "org_id": user["org_id"]},
        {"_id": 0, "id": 1, "created_by": 1, "media_id": 1, "status": 1})
    if not doc:
        raise HTTPException(status_code=404, detail="Intake not found")
    if doc.get("created_by") != user["id"] and user.get("role") not in OFFICE_ROLES:
        raise HTTPException(status_code=403, detail="Само своите бележки")
    if doc.get("status") in receipt_reader.FINAL_STATUSES:
        raise HTTPException(status_code=409, detail="Already finalized")
    reading = await _read(user, doc.get("media_id"))
    try:
        return await receipt_reader.apply_reading_to_intake(user["org_id"], intake_id, reading)
    except receipt_reader.IntakeNotFound:
        raise HTTPException(status_code=404, detail="Intake not found") from None
    except receipt_reader.IntakeFinalized:
        raise HTTPException(status_code=409, detail="Already finalized") from None
