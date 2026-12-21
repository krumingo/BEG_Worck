"""
Routes - OCR Invoice Intake v1.
Upload → Extract → Review → Approve cycle.
"""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from typing import Optional
from datetime import datetime, timezone
from pydantic import BaseModel
import uuid

from app.db import db
from app.master_data.legacy_adapter import annotate_refs, require_tenant_identity
from app.deps.auth import get_current_user
from app.services.ocr_invoice import create_ocr_intake, OCR_CURRENCIES
from app.services.receipts import (FLOW as RECEIPT_FLOW, is_finance, refuse, refuse_foreign_media,
                                   refuse_viewer, reject_receipt, withdraw_receipt)
from app.services.project_lifecycle import require_reason
from app.master_data.intake_hooks import observe_ocr_supplier
from app.tenancy.data_access import TenantData
from app.permissions.money_write import (require_money_write, strip_money_for_non_finance)


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["OCR Invoice"])


class ReviewData(BaseModel):
    supplier_name: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    currency: Optional[str] = None
    total_amount: Optional[float] = None
    vat_amount: Optional[float] = None
    subtotal_amount: Optional[float] = None
    notes: Optional[str] = None
    items: Optional[list] = None


class FromMedia(BaseModel):
    media_id: str
    project_id: Optional[str] = None
    supplier_id: Optional[str] = None


class RejectBody(BaseModel):
    reason: str = ""


# ── Upload ─────────────────────────────────────────────────────────

@router.post("/ocr-invoice/upload", status_code=201)
async def upload_invoice(
    file: UploadFile = File(...),
    project_id: str = Form(None),
    supplier_id: str = Form(None),
    user: dict = Depends(get_current_user),
):
    """BOT6-04 (FLOW-016, CLAUDE.md §2.6): the file goes through the one file register — the
    same call as ``POST /media/upload``: Viewer refused, type / size / content checked, the
    original written once, SHA-256, AuditEvent; the same bytes again → the SAME ``media_id``
    (``media_duplicate: true``). The intake is then linked to that file (``ocrIntake``)."""
    from app.routes.media import upload_media
    from app.services.media.registry import link_file, refuse
    tenant = _tenant(user)
    org_id = user["org_id"]
    if project_id and not await tenant.projects.get(project_id, {"_id": 0, "id": 1}):
        raise refuse(404, "PROJECT_NOT_FOUND", "Обектът не съществува в тази фирма")
    # W0-03E: in MASTER_DATA_MODE=enforce a supplier id handed to the AI/OCR path
    # must be a counterparty of the server-resolved tenant — checked before the
    # file, the media record or the intake is written.
    await require_tenant_identity(user, db, collection="counterparties", legacy_id=supplier_id)

    # No project relation: a receipt photo is money (В8, R20) and stays with its intake.
    media = await upload_media(file=file, context_type=None, context_id=None, category="receipt",
                               tags=None, comment=None, user=user)
    media_id = media["id"]

    intake = await create_ocr_intake(
        org_id, media_id, user["id"],
        project_id=project_id, supplier_id=supplier_id,
        source_type="upload", file_name=file.filename,
    )
    await link_file(user, media_id, "ocrIntake", intake["id"], check_access=False)
    intake["media_duplicate"] = media["duplicate"]
    # W0-03: offer the OCR-detected supplier to pending mapping. A no-op while
    # MASTER_DATA_MODE=off, and unable to raise - the intake already succeeded.
    await observe_ocr_supplier(user, intake.get("detected_data"),
                               source_ref="ocr-intake:%s" % intake.get("id"))
    return (await annotate_refs(user, [intake], {"supplier_id": "counterparties"}))[0]


@router.post("/ocr-invoice/from-media", status_code=201)
async def from_media(data: FromMedia, user: dict = Depends(get_current_user)):
    refuse_viewer(user)                         # BOT3-01
    tenant = _tenant(user)
    media = await tenant.media_files.find_one({"id": data.media_id, "org_id": user["org_id"]})
    if not media:
        raise HTTPException(status_code=404, detail="Media not found")
    await refuse_foreign_media(user, media)          # before anything is read from the photo
    await require_tenant_identity(user, db, collection="counterparties", legacy_id=data.supplier_id)

    intake = await create_ocr_intake(
        user["org_id"], data.media_id, user["id"],
        project_id=data.project_id, supplier_id=data.supplier_id,
        source_type="photo", file_name=media.get("filename", ""),
    )
    # W0-03: offer the OCR-detected supplier to pending mapping. A no-op while
    # MASTER_DATA_MODE=off, and unable to raise - the intake already succeeded.
    await observe_ocr_supplier(user, intake.get("detected_data"),
                               source_ref="ocr-intake:%s" % intake.get("id"))
    return (await annotate_refs(user, [intake], {"supplier_id": "counterparties"}))[0]


# ── List / Detail ──────────────────────────────────────────────────

@router.get("/ocr-invoice")
@strip_money_for_non_finance   # SEC-02-B (R20-5M)
async def list_intakes(
    status: Optional[str] = None,
    project_id: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    query = {}
    if status:
        query["status"] = status
    if project_id:
        query["project_id"] = project_id
    items = await tenant.ocr_invoice_intake.find({**query, "org_id": user["org_id"]}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return {"items": items, "total": len(items)}


@router.get("/ocr-invoice/{intake_id}")
async def get_intake(intake_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    doc = await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Intake not found")
    return doc


@router.get("/ocr-invoice/{intake_id}/raw-text")
async def get_raw_text(intake_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    doc = await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Intake not found")
    return {"raw_text": (doc.get("detected_data") or {}).get("raw_text", "")}


# ── Review ─────────────────────────────────────────────────────────

@router.put("/ocr-invoice/{intake_id}/review")
async def review_intake(intake_id: str, data: ReviewData, user: dict = Depends(get_current_user)):
    refuse_viewer(user)                         # BOT3-01
    if not is_finance(user):                    # Р200 В5: the office decides on a receipt
        raise refuse(403, "OFFICE_ONLY", "Само офисът (Owner / Admin / Accountant)")
    tenant = _tenant(user)
    doc = await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Intake not found")
    if doc["status"] in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="Already finalized")
    if doc.get("flow") == RECEIPT_FLOW:         # its status belongs to /receipts/*
        raise refuse(409, "RECEIPT_IN_FLOW", "Този бон се поправя и одобрява в „Бонове“")

    now = datetime.now(timezone.utc).isoformat()
    reviewed = {k: v for k, v in data.model_dump().items() if v is not None}
    # FIX-SEC-06: the currency is picked by the reviewer from OCR_CURRENCIES; an empty one
    # stays empty (the review can be saved, the approval is refused until it is picked).
    cur = (reviewed.get("currency") or "").strip().upper()
    if cur and cur not in OCR_CURRENCIES:
        raise HTTPException(status_code=422, detail={
            "error_code": "OCR_CURRENCY_INVALID",
            "message": "Валутата трябва да е една от: %s" % ", ".join(OCR_CURRENCIES)})
    if cur:
        reviewed["currency"] = cur
    else:
        reviewed.pop("currency", None)
    await tenant.ocr_invoice_intake.update_one({"id": intake_id, "org_id": user["org_id"]}, {"$set": {
        "reviewed_data": reviewed,
        "status": "reviewed",
        "reviewed_by": user["id"],
        "reviewed_at": now,
        "updated_at": now,
    }})
    return await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]}, {"_id": 0})


# ── Approve ────────────────────────────────────────────────────────

@router.put("/ocr-invoice/{intake_id}/approve")
async def approve_intake(
    intake_id: str,
    _sec01: dict = Depends(require_money_write(
        "ocr_invoice.intake.approve", module=None,
        resource_type="ocr_invoice_intake")),  # SEC-01-C02 (R14, FG-30): before any read
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    doc = await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Intake not found")
    if doc["status"] != "reviewed":
        raise HTTPException(status_code=400, detail="Must be reviewed before approval")

    reviewed = doc.get("reviewed_data") or doc.get("detected_data") or {}
    # FIX-SEC-06 (CLAUDE §10): no expense without a currency a human confirmed at review.
    currency = reviewed.get("currency")
    if currency not in OCR_CURRENCIES:
        raise HTTPException(status_code=422, detail={
            "error_code": "OCR_CURRENCY_REQUIRED",
            "message": "Изберете валутата на фактурата при прегледа преди одобрение."})
    now = datetime.now(timezone.utc).isoformat()

    # Create pending expense from reviewed data
    expense = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": doc.get("project_id"),
        "submitted_by": doc.get("created_by"),
        "submitted_by_name": "",
        "submitted_at": now,
        "media_id": doc.get("media_id"),
        "media_url": "",
        "description": f"OCR: {reviewed.get('supplier_name', '')} #{reviewed.get('invoice_number', '')}",
        "amount": reviewed.get("total_amount") or 0,
        "currency": currency,
        "status": "pending_approval",
        "approved_by": None,
        "approved_at": None,
        "rejection_reason": None,
        "expense_id": None,
        "created_at": now,
    }
    await tenant.pending_expenses.insert_one(expense)

    await tenant.ocr_invoice_intake.update_one({"id": intake_id, "org_id": user["org_id"]}, {"$set": {
        "status": "approved",
        "approved_by": user["id"],
        "approved_at": now,
        "linked_expense_id": expense["id"],
        "updated_at": now,
    }})
    return await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]}, {"_id": 0})


# ── Reject ─────────────────────────────────────────────────────────

@router.put("/ocr-invoice/{intake_id}/reject")
async def reject_intake(intake_id: str, data: RejectBody, user: dict = Depends(get_current_user)):
    refuse_viewer(user)                         # BOT3-01
    tenant = _tenant(user)
    doc = await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Intake not found")

    # Р200 В5: the office refuses; a person only takes back his OWN document, not approved yet
    in_flow, office = doc.get("flow") == RECEIPT_FLOW, is_finance(user)
    if not office and doc.get("buyer_user_id" if in_flow else "created_by") != user["id"]:
        raise refuse(403, "OFFICE_ONLY", "Само офисът отказва чужд бон")
    reason = require_reason(data.reason)
    if in_flow:                                 # the same rules as POST /receipts/{id}/reject
        return await (reject_receipt if office else withdraw_receipt)(tenant, user, doc, reason)
    if not office and doc["status"] in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="Already finalized")

    now = datetime.now(timezone.utc).isoformat()
    warnings = doc.get("warnings", []) + [f"Отказано: {reason}"]
    await tenant.ocr_invoice_intake.update_one({"id": intake_id, "org_id": user["org_id"]}, {"$set": {
        "status": "rejected", "warnings": warnings, "updated_at": now,
    }})
    return await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": user["org_id"]}, {"_id": 0})
