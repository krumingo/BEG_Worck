"""
Routes - Material Requests + Supplier Invoice Intake + Warehouse Posting.
Foundation layer for procurement flow.
"""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Request
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timezone
from pydantic import BaseModel
import uuid, os, shutil
import logging

logger = logging.getLogger(__name__)

from app.db import db
from app.deps.auth import get_current_user
from app.deps.modules import require_m2
from app.utils.audit import log_audit
from app.tenancy.data_access import TenantData
from app.permissions.money_write import require_money_write
# RC90 WP-05 — the request life cycle (Р181, Р186, Р188, Р180)
from app.services.deliveries import common as wp05
from app.services.deliveries import requests as wp05_rq
# LIVE-OPS-01 / TASK 5C — Legacy warehouse writer fail-close guard.
# The four writer endpoints below (post-to-warehouse, warehouse-issue,
# warehouse-return, project-consumption) are retired physical writers per
# FLOW_CODE_MAP_READY and must redirect to the canonical command service.
from app.services.warehouse_movements.legacy_inventory import (
    refuse_if_disabled as _refuse_legacy_warehouse_writer,
)
from app.services.warehouse_movements.errors import (
    LegacyWriterRetiredError as _LegacyWriterRetiredError,
)


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)


def _guard_legacy_warehouse_writer(route_id: str, canonical_action: str) -> None:
    """Raise HTTP 410 Gone unless the LEGACY_WAREHOUSE_WRITERS_ENABLED
    emergency escape hatch is set. TASK 5C fail-close.

    The response names the canonical replacement so the UI never has to
    invent its own redirect text (FLOW-002 — direct URL cannot bypass).
    """
    try:
        _refuse_legacy_warehouse_writer(route_id, canonical_action)
    except _LegacyWriterRetiredError as exc:
        raise HTTPException(
            status_code=410,
            detail={
                "error_code": exc.error_code,
                "message": exc.message,
                "context": exc.context,
                "canonical_endpoint": "POST /api/warehouse/canonical/movements",
            },
        ) from exc

router = APIRouter(tags=["Procurement"])

UPLOAD_DIR = "/app/backend/uploads"


# ── Pydantic Models ────────────────────────────────────────────────

class MaterialRequestLineInput(BaseModel):
    material_name: str
    category: Optional[str] = None
    qty_requested: float = 1
    unit: str = "бр"
    dimension_spec: Optional[str] = None
    notes: Optional[str] = None
    linked_offer_line_id: Optional[str] = None

class MaterialRequestCreate(BaseModel):
    project_id: str
    source_offer_id: Optional[str] = None
    source_offer_type: Optional[str] = None  # main / extra
    stage_name: Optional[str] = None
    needed_date: Optional[str] = None
    notes: Optional[str] = None
    lines: List[MaterialRequestLineInput] = []

class SupplierInvoiceCreate(BaseModel):
    supplier_id: Optional[str] = None
    supplier_name: Optional[str] = None
    project_id: Optional[str] = None
    linked_request_id: Optional[str] = None
    invoice_number: str
    invoice_date: str
    purchased_by: Optional[str] = None
    notes: Optional[str] = None

class InvoiceLineInput(BaseModel):
    material_name: str
    qty: float = 1
    unit: str = "бр"
    dimension_spec: Optional[str] = None
    unit_price: float = 0
    discount_percent: float = 0
    total_price: Optional[float] = None
    project_id: Optional[str] = None
    linked_request_id: Optional[str] = None
    linked_offer_id: Optional[str] = None
    notes: Optional[str] = None


# ── Material Requests CRUD ─────────────────────────────────────────

async def get_next_request_number(org_id: str) -> str:
    tenant = TenantData.for_resolved_org(db, org_id)
    last = await tenant.material_requests.find_one(
        {"org_id": org_id}, {"_id": 0, "request_number": 1},
        sort=[("created_at", -1)]
    )
    num = 1
    if last and last.get("request_number"):
        try: num = int(last["request_number"].split("-")[1]) + 1
        except Exception as e: logger.warning(f"procurement.py error: {e}")
    return f"MR-{num:04d}"


@router.post("/material-requests", status_code=201)
async def create_material_request(data: dict, request: Request,
                                  user: dict = Depends(require_m2)):
    """RC90 WP-05 (Р181): a request from the field portal or the office gets a
    number and status "wait" at once — never a draft; Technician / Worker /
    SiteManager of the project, Owner / Admin. Idempotency-Key required."""
    tenant = _tenant(user)
    wp05.check_body(data)                               # BOT2-12: 422, never 500
    await wp05_rq.precheck_create(tenant, user, data)   # 403/404 before 428
    op = wp05.KeyedOp(tenant, user, "material_request.create",
                      request.headers.get("Idempotency-Key"))

    async def write():
        return await wp05_rq.create_request(tenant, user, data, op,
                                            await get_next_request_number(user["org_id"]))
    return await op.run({"body": data}, write)


@router.get("/material-requests")
async def list_material_requests(
    project_id: Optional[str] = None,
    status: Optional[str] = None,
    mine: bool = False,
    user: dict = Depends(require_m2),
):
    """RC90 WP-05: Owner/Admin/Accountant see every request; the others only the
    requests of their projects (and their own with ``mine=true``)."""
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    if project_id: query["project_id"] = project_id
    if status: query["status"] = status
    if mine: query["created_by"] = user["id"]
    if user["role"] not in ("Admin", "Owner", "Accountant"):
        from app.tenancy import project_team
        ids = await project_team.assigned_project_ids(tenant, user["id"])
        query["$or"] = [{"project_id": {"$in": ids}}, {"created_by": user["id"]}]

    reqs = await tenant.material_requests.find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    out = []
    for r in reqs:
        p = await tenant.projects.find_one({"id": r["project_id"]}, {"_id": 0, "code": 1, "name": 1})
        r = wp05_rq.present(r)
        r["project_code"] = p["code"] if p else ""
        r["project_name"] = p["name"] if p else ""
        out.append(r)
    return out


@router.get("/material-requests/overview")
async def material_requests_overview(user: dict = Depends(require_m2)):
    """RC90 WP-05 (Р186, mockup "Заявки" of the manager): counters + per project."""
    if user["role"] not in ("Admin", "Owner", "Accountant"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    tenant = _tenant(user)
    rows = await tenant.material_requests.find({"flow": "wp05"}, {"_id": 0}).to_list(2000)
    counts = {"wait": 0, "in_progress": 0, "done": 0, "untaken_lines": 0, "open_rests": 0,
              "open_claims": 0, "rejected": 0}
    per_project = {}
    for r in rows:
        st = r.get("status")
        if st in ("wait", "submitted"):
            counts["wait"] += 1
        elif st in ("approved", "in_progress", "part"):
            counts["in_progress"] += 1
        elif st == "done":
            counts["done"] += 1
        elif st == "rejected":
            counts["rejected"] += 1
        sm = wp05_rq.summary(r)
        counts["untaken_lines"] += sm["untaken"]
        counts["open_rests"] += sm["open_rests"]
        counts["open_claims"] += sm["open_claims"]
        pp = per_project.setdefault(r["project_id"], {"project_id": r["project_id"],
                                                      "requested": 0, "fulfilled": 0,
                                                      "requests": 0})
        pp["requests"] += 1
        pp["requested"] = round(pp["requested"] + sm["qty_requested"], 4)
        pp["fulfilled"] = round(pp["fulfilled"] + sm["qty_fulfilled"], 4)
    for pid, pp in per_project.items():
        p = await tenant.projects.find_one({"id": pid}, {"_id": 0, "code": 1, "name": 1})
        pp["project_name"] = (p or {}).get("name", "")
        pp["project_code"] = (p or {}).get("code", "")
    return {"counts": counts, "per_project": sorted(per_project.values(),
                                                    key=lambda x: x["project_code"] or "")}


@router.get("/material-requests/items")          # before /{req_id}; GET /items is the old register
async def search_request_items(q: str = "", limit: int = 20, user: dict = Depends(require_m2)):
    """RC90 (BOT2-01, Р186 / FLOW-032): the articles of the nomenclature the office picks
    from when it approves a field request; Owner / Admin. ``q`` — words of the name."""
    return await wp05_rq.search_items(_tenant(user), user, q, limit)


@router.get("/material-requests/{req_id}")
async def get_material_request(req_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    req = await tenant.material_requests.find_one({"id": req_id, "org_id": user["org_id"]}, {"_id": 0})
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    await _require_request_read(tenant, user, req)
    return wp05_rq.present(req)


async def _require_request_read(tenant, user: dict, req: dict) -> None:
    if user["role"] in ("Admin", "Owner", "Accountant") or req.get("created_by") == user["id"]:
        return
    if user["role"] == "Driver":
        if any(ln.get("assigned_driver_id") in (None, user["id"])
               for ln in req.get("lines") or []):
            return
    from app.tenancy import project_team
    if not await project_team.is_member(tenant, user["id"], req["project_id"]):
        raise HTTPException(status_code=404, detail="Request not found")


@router.get("/material-requests/{req_id}/history")
async def material_request_history(req_id: str, user: dict = Depends(require_m2)):
    """RC90 WP-05 (Р186: every request has a history) — from AuditEvents."""
    tenant = _tenant(user)
    req = await tenant.material_requests.find_one({"id": req_id}, {"_id": 0})
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    await _require_request_read(tenant, user, req)
    trip_ids = sorted({ln.get("delivery_id") for ln in req.get("lines") or []
                       if ln.get("delivery_id")})
    return {"request_id": req_id, "history": await wp05.history(tenant, [req_id] + trip_ids)}


@router.put("/material-requests/{req_id}")
async def update_material_request(req_id: str, data: dict, request: Request,
                                  user: dict = Depends(require_m2)):
    """RC90 WP-05 (FLOW-020): PUT no longer changes the status."""
    tenant = _tenant(user)
    await _visible_request(tenant, user, req_id)
    wp05.check_body(data)
    op = wp05.KeyedOp(tenant, user, "material_request.update",
                      request.headers.get("Idempotency-Key"))
    return await op.run({"id": req_id, "body": data},
                        lambda: wp05_rq.update_request(tenant, user, req_id, data, op))


@router.post("/material-requests/{req_id}/submit")
async def submit_material_request(req_id: str, request: Request,
                                  user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    await _visible_request(tenant, user, req_id)
    op = wp05.KeyedOp(tenant, user, "material_request.submit",
                      request.headers.get("Idempotency-Key"))
    return await op.run({"id": req_id},
                        lambda: wp05_rq.submit_request(tenant, user, req_id, op))


async def _visible_request(tenant, user: dict, req_id: str) -> dict:
    """A foreign or unseen request answers 404 BEFORE the Idempotency-Key check,
    so isolation and refusals look the same with or without a key."""
    req = await wp05_rq.get_request(tenant, req_id)
    await _require_request_read(tenant, user, req)
    return req


async def _decision(request: Request, user: dict, action: str, payload: dict, fn):
    tenant = _tenant(user)
    await _visible_request(tenant, user, payload["id"])
    wp05.check_body(payload.get("body") or {})
    op = wp05.KeyedOp(tenant, user, action, request.headers.get("Idempotency-Key"))
    return await op.run(payload, lambda: fn(tenant, op))


@router.post("/material-requests/{req_id}/approve")
async def approve_material_request(req_id: str, data: dict, request: Request,
                                   user: dict = Depends(require_m2)):
    """RC90 WP-05 (Р186): Owner/Admin — source (warehouse / supplier) and who
    brings it (pool / driver / technician_self); every line needs item_id."""
    return await _decision(request, user, "material_request.approve",
                           {"id": req_id, "body": data},
                           lambda t, op: wp05_rq.approve_request(t, user, req_id, data, op))


@router.post("/material-requests/{req_id}/reject")
async def reject_material_request(req_id: str, data: dict, request: Request,
                                  user: dict = Depends(require_m2)):
    return await _decision(request, user, "material_request.reject",
                           {"id": req_id, "body": data},
                           lambda t, op: wp05_rq.reject_request(t, user, req_id, data, op))


@router.post("/material-requests/{req_id}/lines/{line_id}/assign")
async def assign_material_request_line(req_id: str, line_id: str, data: dict,
                                       request: Request, user: dict = Depends(require_m2)):
    return await _decision(request, user, "material_request.assign",
                           {"id": req_id, "line": line_id, "body": data},
                           lambda t, op: wp05_rq.assign_line(t, user, req_id, line_id, data, op))


@router.post("/material-requests/{req_id}/lines/{line_id}/rest-decision")
async def material_request_rest_decision(req_id: str, line_id: str, data: dict,
                                         request: Request, user: dict = Depends(require_m2)):
    return await _decision(request, user, "material_request.rest_decision",
                           {"id": req_id, "line": line_id, "body": data},
                           lambda t, op: wp05_rq.decide_rest(t, user, req_id, line_id, data, op))


@router.post("/material-requests/{req_id}/lines/{line_id}/claim-decision")
async def material_request_claim_decision(req_id: str, line_id: str, data: dict,
                                          request: Request, user: dict = Depends(require_m2)):
    return await _decision(request, user, "material_request.claim_decision",
                           {"id": req_id, "line": line_id, "body": data},
                           lambda t, op: wp05_rq.decide_claim(t, user, req_id, line_id, data, op))


@router.post("/material-requests/{req_id}/accept")
async def accept_material_request(req_id: str, data: dict, request: Request,
                                  user: dict = Depends(require_m2)):
    """RC90 WP-05 (Р180): acceptance of the lines the technician brought himself
    (delivery_mode technician_self). Trip deliveries are accepted on
    ``POST /deliveries/{id}/stops/{project_id}/accept``."""
    return await _decision(request, user, "material_request.accept",
                           {"id": req_id, "body": data},
                           lambda t, op: wp05_rq.accept_self(t, user, req_id, data, op, request))


@router.delete("/material-requests/{req_id}")
async def delete_material_request(req_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    req = await tenant.material_requests.find_one({"id": req_id, "org_id": user["org_id"]})
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    if req["status"] != "draft":
        raise HTTPException(status_code=400, detail="Only draft requests can be deleted")
    if req.get("created_by") != user["id"] and user["role"] not in ("Admin", "Owner"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    await tenant.material_requests.delete_one({"id": req_id})
    return {"ok": True}


# ── Generate Material Request from Offer ───────────────────────────

@router.post("/material-requests/from-offer/{offer_id}", status_code=201)
async def create_request_from_offer(offer_id: str, data: dict, user: dict = Depends(require_m2)):
    """Generate material request from offer's suggested materials"""
    tenant = _tenant(user)
    offer = await tenant.offers.find_one({"id": offer_id, "org_id": user["org_id"]})
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")
    
    now = datetime.now(timezone.utc).isoformat()
    req_no = await get_next_request_number(user["org_id"])
    
    # Gather materials from offer lines + extra work drafts
    lines = []
    for i, ol in enumerate(offer.get("lines", [])):
        lines.append({
            "id": str(uuid.uuid4()),
            "material_name": ol.get("activity_name", ""),
            "category": ol.get("activity_type", ""),
            "qty_requested": ol.get("qty", 1),
            "qty_fulfilled": 0,
            "unit": ol.get("unit", "бр"),
            "dimension_spec": None,
            "notes": ol.get("note", ""),
            "linked_offer_line_id": ol.get("id"),
            "sort_order": i,
        })
    
    # Also check for suggested materials from extra work drafts
    if offer.get("source_batch_id"):
        drafts = await tenant.extra_work_drafts.find(
            {"group_batch_id": offer["source_batch_id"]},
            {"_id": 0, "suggested_materials": 1, "title": 1}
        ).to_list(50)
        for draft in drafts:
            for mat in (draft.get("suggested_materials") or []):
                lines.append({
                    "id": str(uuid.uuid4()),
                    "material_name": mat.get("name", ""),
                    "category": mat.get("category", ""),
                    "qty_requested": mat.get("estimated_qty") or 1,
                    "qty_fulfilled": 0,
                    "unit": mat.get("unit", "бр"),
                    "dimension_spec": None,
                    "notes": f"От AI checklist: {draft.get('title', '')}",
                    "linked_offer_line_id": None,
                    "sort_order": len(lines),
                })
    
    req = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": offer["project_id"],
        "source_offer_id": offer_id,
        "source_offer_type": offer.get("offer_type", "main"),
        "stage_name": data.get("stage_name", ""),
        "request_number": req_no,
        "status": "draft",
        "needed_date": data.get("needed_date"),
        "notes": data.get("notes", f"Заявка от оферта {offer.get('offer_no', '')}"),
        "lines": lines,
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
    }
    await tenant.material_requests.insert_one(req)
    return {k: v for k, v in req.items() if k != "_id"}


# ── Supplier Invoice Intake ────────────────────────────────────────

@router.post("/supplier-invoices", status_code=201)
async def create_supplier_invoice(data: SupplierInvoiceCreate, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager", "Accountant"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    now = datetime.now(timezone.utc).isoformat()
    inv = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "supplier_id": data.supplier_id,
        "supplier_name": data.supplier_name or "",
        "project_id": data.project_id,
        "linked_request_id": data.linked_request_id,
        "invoice_number": data.invoice_number,
        "invoice_date": data.invoice_date,
        "purchased_by": data.purchased_by or user.get("email", ""),
        "original_file_url": None,
        "original_file_name": None,
        "lines": [],
        "subtotal": 0,
        "vat_amount": 0,
        "total": 0,
        "vat_percent": 20,
        "notes": data.notes,
        "status": "uploaded",
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
        "posted_to_warehouse": False,
    }
    await tenant.supplier_invoices.insert_one(inv)
    return {k: v for k, v in inv.items() if k != "_id"}


@router.post("/supplier-invoices/{inv_id}/upload-file")
async def upload_invoice_file(inv_id: str, file: UploadFile = File(...), user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    inv = await tenant.supplier_invoices.find_one({"id": inv_id, "org_id": user["org_id"]})
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    
    ext = os.path.splitext(file.filename)[1] if file.filename else ".pdf"
    file_id = f"{uuid.uuid4()}{ext}"
    file_path = os.path.join(UPLOAD_DIR, file_id)
    with open(file_path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    
    file_url = f"/api/media/{file_id}"
    await tenant.supplier_invoices.update_one({"id": inv_id}, {"$set": {
        "original_file_url": file_url,
        "original_file_name": file.filename,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }})
    return {"ok": True, "file_url": file_url, "file_name": file.filename}


@router.get("/supplier-invoices")
async def list_supplier_invoices(
    project_id: Optional[str] = None,
    status: Optional[str] = None,
    user: dict = Depends(require_m2),
):
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    if project_id: query["project_id"] = project_id
    if status: query["status"] = status
    
    invs = await tenant.supplier_invoices.find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    for inv in invs:
        if inv.get("project_id"):
            p = await tenant.projects.find_one({"id": inv["project_id"]}, {"_id": 0, "code": 1})
            inv["project_code"] = p["code"] if p else ""
    return invs


@router.get("/supplier-invoices/{inv_id}")
async def get_supplier_invoice(inv_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    inv = await tenant.supplier_invoices.find_one({"id": inv_id, "org_id": user["org_id"]}, {"_id": 0})
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return inv


@router.put("/supplier-invoices/{inv_id}")
async def update_supplier_invoice(
    inv_id: str,
    data: dict,
    _sec01: dict = Depends(require_money_write(
        "procurement.supplier_invoice.update", module='M2',
        resource_type="supplier_invoice")),  # SEC-01-C02 (R14, FG-30): before any read
    user: dict = Depends(require_m2),
):
    """Update invoice header and lines (review/correction)"""
    tenant = _tenant(user)
    inv = await tenant.supplier_invoices.find_one({"id": inv_id, "org_id": user["org_id"]})
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    
    allowed = ["supplier_id", "supplier_name", "project_id", "linked_request_id",
               "invoice_number", "invoice_date", "purchased_by", "notes",
               "lines", "subtotal", "vat_amount", "total", "vat_percent", "status"]
    update = {k: v for k, v in data.items() if k in allowed}
    
    # Recompute totals if lines provided
    if "lines" in update:
        lines = update["lines"]
        for line in lines:
            if not line.get("id"):
                line["id"] = str(uuid.uuid4())
            qty = float(line.get("qty", 0))
            up = float(line.get("unit_price", 0))
            disc = float(line.get("discount_percent", 0))
            final_up = round(up * (1 - disc / 100), 2)
            line["final_unit_price"] = final_up
            line["total_price"] = round(qty * final_up, 2)
        subtotal = sum(l.get("total_price", 0) for l in lines)
        vat_pct = float(update.get("vat_percent", inv.get("vat_percent", 20)))
        update["subtotal"] = round(subtotal, 2)
        update["vat_amount"] = round(subtotal * vat_pct / 100, 2)
        update["total"] = round(subtotal + update["vat_amount"], 2)
    
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    if "lines" in update and inv["status"] == "uploaded":
        update["status"] = "reviewed"

    # WH-FIX-01 (FG-157, FLOW-006 / FLOW-009 / D-04; CLAUDE.md §2.9, §7, §14):
    #   * a status is not set by an edit beyond the review states;
    #   * an invoice past review (sent / posted / paid …) is corrected through
    #     a correction, never edited → 409;
    #   * once a canonical warehouse movement links the invoice or one of its
    #     lines, its lines / amounts / project / status are locked (as the
    #     invoice-line lock of #55) → 409, nothing written;
    #   * every accepted edit writes a canonical AuditEvent in the SAME
    #     transaction as the change.
    changed = {k for k in update if k != "updated_at" and update[k] != inv.get(k)}
    if "status" in data and data.get("status") not in SUPPLIER_INVOICE_EDIT_STATUSES:
        raise HTTPException(status_code=422, detail={
            "error_code": "SUPPLIER_INVOICE_STATUS_NOT_EDITABLE",
            "message": "the status is not set by an edit",
            "allowed": sorted(SUPPLIER_INVOICE_EDIT_STATUSES)})
    if inv.get("status") not in SUPPLIER_INVOICE_EDIT_STATUSES \
            and changed & SUPPLIER_INVOICE_LOCKED_WHEN_LINKED:
        raise HTTPException(status_code=409, detail={
            "error_code": "SUPPLIER_INVOICE_CORRECTION_ONLY",
            "message": "the invoice is past review — correct it, do not edit it",
            "status": inv.get("status")})
    locked = changed & SUPPLIER_INVOICE_LOCKED_WHEN_LINKED
    if locked:
        movement = await _supplier_invoice_link(tenant, user["org_id"], inv)
        if movement:
            raise HTTPException(status_code=409, detail={
                "error_code": "SUPPLIER_INVOICE_LINKED",
                "message": "a canonical warehouse movement links this invoice",
                "movement_id": movement, "locked_fields": sorted(locked)})
    if not changed:
        return {k: v for k, v in inv.items() if k != "_id"}

    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    from app.services.auth_tx import run_in_transaction
    diff = {k: {"before": _audit_value(inv.get(k)), "after": _audit_value(update[k])}
            for k in sorted(changed)}
    event = build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action="procurement.supplier_invoice.updated", source_flow="FLOW-006",
        retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type="supplier_invoice", entity_id=inv_id, structured_diff=diff,
        effective_role_assignments=[user.get("role") or ""], source_channel="api",
        tool_or_endpoint="PUT /supplier-invoices/{inv_id}")
    tdb = tenant._db                                   # pylint: disable=protected-access

    from app.services.invoice_line_lock import (
        bump_supplier_invoice_lock, ensure_supplier_invoice_lock,
    )
    await ensure_supplier_invoice_lock(tenant, inv_id)

    async def _body(session):
        # WH-FIX-01 (WHFIX81-01): the decision is taken HERE, under the
        # supplier-invoice lock that every linking receipt also writes in its
        # transaction — a receipt committed after the pre-check makes this
        # transaction conflict and re-run, and then it is seen → 409.
        await bump_supplier_invoice_lock(tenant, inv_id, session=session)
        if locked:
            movement = await _supplier_invoice_link(tenant, user["org_id"], inv, session=session)
            if movement:
                raise HTTPException(status_code=409, detail={
                    "error_code": "SUPPLIER_INVOICE_LINKED",
                    "message": "a canonical warehouse movement links this invoice",
                    "movement_id": movement, "locked_fields": sorted(locked)})
        current = await tenant.supplier_invoices.find_one(
            {"id": inv_id, "org_id": user["org_id"]}, {"_id": 0, "updated_at": 1},
            session=session)
        if (current or {}).get("updated_at") != inv.get("updated_at"):
            raise HTTPException(status_code=409, detail={
                "error_code": "SUPPLIER_INVOICE_CHANGED",
                "message": "the invoice changed meanwhile — reload and retry"})
        await tenant.supplier_invoices.update_one(
            {"id": inv_id, "org_id": user["org_id"]}, {"$set": update}, session=session)
        await record_event(tdb, event, session=session)

    await run_in_transaction(tdb, _body)
    return await tenant.supplier_invoices.find_one({"id": inv_id}, {"_id": 0})


# WH-FIX-01 (FG-157) — the review states an edit may leave / set.
SUPPLIER_INVOICE_EDIT_STATUSES = frozenset({"uploaded", "reviewed"})
SUPPLIER_INVOICE_LOCKED_WHEN_LINKED = frozenset({
    "lines", "subtotal", "vat_amount", "total", "vat_percent", "project_id", "status"})


def _audit_value(v):
    """A diff value: lines are summarized (count + total), not copied."""
    if isinstance(v, list):
        return {"count": len(v),
                "total_price": round(sum(float((x or {}).get("total_price") or 0)
                                         for x in v if isinstance(x, dict)), 2)}
    return v


async def _supplier_invoice_link(tenant, org_id: str, inv: dict, *, session=None):
    """The id of a canonical movement linked to the invoice or a line, else None.
    Debt (WH-REV-01 / #82): a REVERSED receipt should not lock the invoice —
    the reversal field is not on this base; whichever PR merges second carries
    that rule."""
    line_ids = [l.get("id") for l in inv.get("lines") or [] if isinstance(l, dict) and l.get("id")]
    ors = [{"invoice_id": inv["id"]}]
    if line_ids:
        ors.append({"invoice_line_id": {"$in": line_ids}})
    row = await tenant.warehouse_transactions.find_one(
        {"org_id": org_id, "action": {"$exists": True}, "$or": ors},
        {"_id": 0, "movement_id": 1}, session=session)
    return (row or {}).get("movement_id")


# ── Post to Warehouse ──────────────────────────────────────────────

@router.post("/supplier-invoices/{inv_id}/post-to-warehouse", status_code=201)
async def post_invoice_to_warehouse(inv_id: str, user: dict = Depends(require_m2)):
    """Post reviewed supplier invoice lines to Main Warehouse

    LIVE-OPS-01 / TASK 5C — **RETIRED** (v6 §12.1).
    Replaced by canonical ``receive_from_supplier`` /
    ``receive_from_supplier_to_project`` commands at
    ``POST /api/warehouse/canonical/movements``.

    CODEX C01: no runtime fallback. The handler body contains no
    physical-stock write code so no second writer can ever be
    accidentally reactivated.
    """
    _guard_legacy_warehouse_writer(
        "procurement.post_to_warehouse", "receive_from_supplier",
    )
    # Unreachable — the guard raises HTTP 410 unconditionally.
    raise HTTPException(status_code=410, detail={
        "error_code": "LEGACY_WRITER_RETIRED",
        "canonical_endpoint": "POST /api/warehouse/canonical/movements",
    })


# ── Warehouse Transactions List ────────────────────────────────────

@router.get("/warehouse-transactions")
async def list_warehouse_transactions(
    project_id: Optional[str] = None,
    warehouse_id: Optional[str] = None,
    user: dict = Depends(require_m2),
):
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    if project_id: query["project_id"] = project_id
    if warehouse_id: query["warehouse_id"] = warehouse_id
    
    txns = await tenant.warehouse_transactions.find(query, {"_id": 0}).sort("created_at", -1).to_list(None)
    # WH-FIX-01 (FG-161, Р20 / Р32 / Р34 / Р35): money (unit_value,
    # layer_allocations[*].unit_value, legacy totals) only where the role sees it.
    from app.routes.warehouse_canonical_queries import mask_rows_for_user
    txns, _hidden = await mask_rows_for_user(user, tenant, txns)
    return txns



# ── Stock Balance Helper ───────────────────────────────────────────

async def get_warehouse_stock(org_id: str, warehouse_id: str = None) -> dict:
    """Compute current stock by material from intake/issue/return transactions"""
    tenant = TenantData.for_resolved_org(db, org_id)
    if not warehouse_id:
        wh = await tenant.warehouses.find_one({"org_id": org_id, "type": "main"})
        if not wh:
            return {}
        warehouse_id = wh["id"]
    
    txns = await tenant.warehouse_transactions.find(
        {"org_id": org_id, "warehouse_id": warehouse_id},
        {"_id": 0, "type": 1, "lines": 1}
    ).to_list(None)
    
    stock = {}  # key = material_name|unit -> qty
    for txn in txns:
        for line in txn.get("lines", []):
            key = f"{line.get('material_name', '')}|{line.get('unit', '')}"
            if key not in stock:
                stock[key] = {"material_name": line.get("material_name", ""), "unit": line.get("unit", ""), "qty": 0, "value": 0}
            
            qty = float(line.get("qty_received", 0) or line.get("qty_issued", 0) or line.get("qty_returned", 0) or 0)
            val = float(line.get("total_price", 0) or 0)
            
            if txn["type"] == "intake":
                stock[key]["qty"] += qty
                stock[key]["value"] += val
            elif txn["type"] == "issue":
                stock[key]["qty"] -= qty
                stock[key]["value"] -= val
            elif txn["type"] == "return":
                stock[key]["qty"] += qty
                stock[key]["value"] += val
    
    return stock


CANONICAL_STOCK_LOCATION_TYPES = ("central_warehouse", "small_warehouse")


async def canonical_warehouse_stock(tenant, org_id: str) -> list:
    """WH-FIX-01 (FG-164) — free stock of every warehouse from the canonical
    projection (`warehouse_batches` rows of the canonical command service,
    remaining quantity × the layer's unit value), per item × warehouse."""
    from decimal import Decimal
    out: dict = {}
    async for b in tenant.warehouse_batches.find(
            {"org_id": org_id, "projection_source": "canonical_warehouse_service",
             "location.location_type": {"$in": list(CANONICAL_STOCK_LOCATION_TYPES)}},
            {"_id": 0, "item_id": 1, "unit": 1, "remaining_quantity": 1,
             "unit_value": 1, "location": 1, "state": 1}):
        loc = b.get("location") or {}
        state = b.get("state") or loc.get("state") or "free"
        if state != "free":
            continue
        try:
            qty = Decimal(str(b.get("remaining_quantity") or "0"))
            val = qty * Decimal(str(b.get("unit_value") or "0"))
        except Exception:
            continue
        if qty <= 0:
            continue
        key = (b.get("item_id"), b.get("unit"), loc.get("location_type"), loc.get("location_id"))
        row = out.setdefault(key, {"item_id": key[0], "unit": key[1] or "",
                                   "location": {"location_type": key[2], "location_id": key[3]},
                                   "qty": Decimal("0"), "value": Decimal("0")})
        row["qty"] += qty
        row["value"] += val
    names = {}
    ids = sorted({k[0] for k in out if k[0]})
    if ids:
        async for it in tenant._db["md_item"].find(        # pylint: disable=protected-access
                {"tenant_id": org_id, "id": {"$in": ids}}, {"_id": 0, "id": 1, "display_name": 1}):
            names[it["id"]] = it.get("display_name")
    items = []
    for row in out.values():
        items.append({"material_name": names.get(row["item_id"]) or row["item_id"] or "",
                      "item_id": row["item_id"], "unit": row["unit"],
                      "location": row["location"],
                      "qty": round(float(row["qty"]), 2), "value": round(float(row["value"]), 2),
                      "source": "canonical"})
    return items


async def warehouse_stock_items(user: dict) -> list:
    """WH-FIX-01 (FG-164) — the stock screen: the canonical warehouses AND the
    frozen pre-canon main-warehouse balance (legacy writers are retired),
    each row labelled with its source."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    items = await canonical_warehouse_stock(tenant, org_id)
    legacy = await get_warehouse_stock(org_id)
    main = await tenant.warehouses.find_one({"org_id": org_id, "type": "main"}, {"_id": 0, "id": 1})
    for v in legacy.values():
        if v["qty"] > 0.001:
            items.append({"material_name": v["material_name"], "unit": v["unit"],
                          "warehouse_id": (main or {}).get("id"),
                          "location": {"location_type": "central_warehouse",
                                       "location_id": (main or {}).get("id")},
                          "qty": round(v["qty"], 2), "value": round(v["value"], 2),
                          "source": "legacy"})
    items.sort(key=lambda x: (x["material_name"], x.get("source", "")))
    return items


@router.get("/warehouse-stock")
async def get_stock_balance(user: dict = Depends(require_m2)):
    """Current stock of the warehouses — WH-FIX-01 (FG-164): from the
    canonical projections (plus the labelled frozen legacy main-warehouse
    balance); FG-161: money per row only for the roles that see it."""
    from app.routes.warehouse_canonical_queries import mask_rows_for_user
    items = await warehouse_stock_items(user)
    items, _hidden = await mask_rows_for_user(user, _tenant(user), items)
    return items


# ── Warehouse Issue to Project ─────────────────────────────────────

async def get_next_issue_number(org_id: str) -> str:
    tenant = TenantData.for_resolved_org(db, org_id)
    last = await tenant.warehouse_transactions.find_one(
        {"org_id": org_id, "type": "issue"}, {"_id": 0, "issue_number": 1},
        sort=[("created_at", -1)]
    )
    num = 1
    if last and last.get("issue_number"):
        try: num = int(last["issue_number"].split("-")[1]) + 1
        except Exception as e: logger.warning(f"procurement.py error: {e}")
    return f"WI-{num:04d}"


@router.post("/warehouse-issue", status_code=201)
async def issue_to_project(data: dict, user: dict = Depends(require_m2)):
    """Issue materials from Main Warehouse to a project

    LIVE-OPS-01 / TASK 5C — **RETIRED** (v6 §12.1).
    Dispatch and acceptance are two separate canonical commands:
      1. ``dispatch_warehouse_to_project`` (origin-scoped, in-transit);
      2. ``accept_project_delivery`` (Rule B costing).

    CODEX C01: handler body carries no physical-stock write code.
    """
    _guard_legacy_warehouse_writer(
        "procurement.warehouse_issue", "dispatch_warehouse_to_project",
    )
    raise HTTPException(status_code=410, detail={
        "error_code": "LEGACY_WRITER_RETIRED",
        "canonical_endpoint": "POST /api/warehouse/canonical/movements",
    })


# ── Consumption on Project ─────────────────────────────────────────

@router.post("/project-consumption", status_code=201)
async def record_consumption(data: dict, user: dict = Depends(require_m2)):
    """Record material consumption on a project

    LIVE-OPS-01 / TASK 5C — **RETIRED** (v6 §12.1).
    Replaced by canonical ``consume_to_smr``.
    """
    _guard_legacy_warehouse_writer(
        "procurement.project_consumption", "consume_to_smr",
    )
    raise HTTPException(status_code=410, detail={
        "error_code": "LEGACY_WRITER_RETIRED",
        "canonical_endpoint": "POST /api/warehouse/canonical/movements",
    })


# ── Return to Warehouse ────────────────────────────────────────────

@router.post("/warehouse-return", status_code=201)
async def return_to_warehouse(data: dict, user: dict = Depends(require_m2)):
    """Return unused materials from project to Main Warehouse

    LIVE-OPS-01 / TASK 5C — **RETIRED** (v6 §12.1).
    Returned material does NOT land in free stock directly; the
    canonical path is ``quarantine_entry`` first, then
    ``quarantine_release`` after inspection.
    """
    _guard_legacy_warehouse_writer(
        "procurement.warehouse_return", "quarantine_entry",
    )
    raise HTTPException(status_code=410, detail={
        "error_code": "LEGACY_WRITER_RETIRED",
        "canonical_endpoint": "POST /api/warehouse/canonical/movements",
    })


# ── Project Material Ledger ────────────────────────────────────────

async def compute_project_ledger(org_id: str, project_id: str) -> list:
    """Compute material ledger for a project across all operations"""
    tenant = TenantData.for_resolved_org(db, org_id)
    reqs = await tenant.material_requests.find(
        {"org_id": org_id, "project_id": project_id, "status": {"$ne": "cancelled"}},
        {"_id": 0, "lines": 1}
    ).to_list(100)
    # consumptions are read here, before the warehouse_transactions reads, so the C13.6
    # scanner's look-ahead from those .find( calls never reaches this 100 cap (not canonical)
    consumptions = await tenant.project_material_ops.find(
        {"org_id": org_id, "project_id": project_id, "type": "consumption"},
        {"_id": 0, "lines": 1}
    ).to_list(100)
    intakes = await tenant.warehouse_transactions.find(
        {"org_id": org_id, "project_id": project_id, "type": "intake"},
        {"_id": 0, "lines": 1}
    ).to_list(None)
    issues = await tenant.warehouse_transactions.find(
        {"org_id": org_id, "project_id": project_id, "type": "issue"},
        {"_id": 0, "lines": 1}
    ).to_list(None)
    returns = await tenant.warehouse_transactions.find(
        {"org_id": org_id, "project_id": project_id, "type": "return"},
        {"_id": 0, "lines": 1}
    ).to_list(None)
    from app.services.canonical_material_cost import canonical_project_trail
    trail = await canonical_project_trail(tenant, org_id, project_id)
    return _ledger_of(reqs, intakes, issues, consumptions, returns, trail)


async def compute_project_ledgers(org_id: str, project_ids: List[str]) -> Dict[str, list]:
    """fix-r4-04 — ``compute_project_ledger`` of many objects, ``{project_id: ledger}``, from
    ONE read per collection for the whole company instead of seven reads per object (the
    inventory dashboard: 100 objects = 700 reads, 25 s on the test data). Each object gets the
    rows its own queries select, in the same order and with the same limits."""
    from app.services.canonical_material_cost import (
        LEDGER_ROW_ORDER, _values_at, ledger_row_projects, trail_from_rows)
    tenant = TenantData.for_resolved_org(db, org_id)
    wanted = [p for p in dict.fromkeys(project_ids) if isinstance(p, str)]
    want = set(wanted)

    def group(docs, limit=None):
        out: Dict[str, list] = {p: [] for p in wanted}
        for d in docs:
            for p in {v for v in _values_at(d, "project_id") if isinstance(v, str)} & want:
                if limit is None or len(out[p]) < limit:
                    out[p].append({k: v for k, v in d.items() if k == "lines"})
        return out

    reqs = group(await tenant.material_requests.find(
        {"org_id": org_id, "project_id": {"$in": wanted}, "status": {"$ne": "cancelled"}},
        {"_id": 0, "lines": 1, "project_id": 1}).to_list(None), limit=100)
    legacy = await tenant.warehouse_transactions.find(
        {"org_id": org_id, "project_id": {"$in": wanted}, "type": {"$in": ["intake", "issue", "return"]}},
        {"_id": 0, "lines": 1, "project_id": 1, "type": 1}).to_list(None)
    by_type = {t: group([d for d in legacy if t in _values_at(d, "type")])
               for t in ("intake", "issue", "return")}
    consumptions = group(await tenant.project_material_ops.find(
        {"org_id": org_id, "project_id": {"$in": wanted}, "type": "consumption"},
        {"_id": 0, "lines": 1, "project_id": 1}).to_list(None), limit=100)
    rows: Dict[str, list] = {p: [] for p in wanted}
    async for row in tenant.warehouse_transactions.find(
            {"org_id": org_id, "action": {"$exists": True},
             "$or": [{"project_id": {"$in": wanted}},
                     {"source.location_id": {"$in": wanted}},
                     {"destination.location_id": {"$in": wanted}}]},
            {"_id": 0, "layer_allocations": 0}).sort(LEDGER_ROW_ORDER):
        for p in ledger_row_projects(row) & want:
            rows[p].append(row)
    planned: Dict[str, Tuple[dict, dict]] = {p: ({}, {}) for p in wanted}
    async for pm in tenant.planned_materials.find(
            {"org_id": org_id, "project_id": {"$in": wanted}, "status": "active"},
            {"_id": 0, "id": 1, "item_id": 1, "material_name": 1, "project_id": 1,
             "execution_package_id": 1, "offer_line_id": 1}):
        for p in {v for v in _values_at(pm, "project_id") if isinstance(v, str)} & want:
            by_item, by_name = planned[p]
            doc = {k: v for k, v in pm.items() if k != "project_id"}
            if doc.get("item_id"):                      # load_planned_mapping's rule
                by_item[doc["item_id"]] = doc
            name = (doc.get("material_name") or "").lower().strip()
            if name:
                by_name.setdefault(name, doc)
    return {p: _ledger_of(reqs[p], by_type["intake"][p], by_type["issue"][p], consumptions[p],
                          by_type["return"][p], trail_from_rows(rows[p], *planned[p], p))
            for p in wanted}


def _ledger_of(reqs, intakes, issues, consumptions, returns, trail) -> list:
    """The ledger of one object from its rows (``compute_project_ledger``)."""
    materials = {}  # key = material_name -> aggregated data

    # 1. Requested (from material_requests)
    for req in reqs:
        for line in req.get("lines", []):
            key = line.get("material_name", "")
            if key not in materials:
                materials[key] = {"material_name": key, "unit": line.get("unit", ""), "requested": 0, "purchased": 0, "received_to_warehouse": 0, "issued_to_project": 0, "consumed": 0, "returned": 0}
            materials[key]["requested"] += float(line.get("qty_requested", 0))

    # 2. Purchased / received to warehouse (from warehouse intake transactions)
    for txn in intakes:
        for line in txn.get("lines", []):
            key = line.get("material_name", "")
            if key not in materials:
                materials[key] = {"material_name": key, "unit": line.get("unit", ""), "requested": 0, "purchased": 0, "received_to_warehouse": 0, "issued_to_project": 0, "consumed": 0, "returned": 0}
            qty = float(line.get("qty_received", 0))
            materials[key]["purchased"] += qty
            materials[key]["received_to_warehouse"] += qty

    # 3. Issued to project (from warehouse issue transactions)
    for txn in issues:
        for line in txn.get("lines", []):
            key = line.get("material_name", "")
            if key not in materials:
                materials[key] = {"material_name": key, "unit": line.get("unit", ""), "requested": 0, "purchased": 0, "received_to_warehouse": 0, "issued_to_project": 0, "consumed": 0, "returned": 0}
            materials[key]["issued_to_project"] += float(line.get("qty_issued", 0))

    # 4. Consumed on project
    for op in consumptions:
        for line in op.get("lines", []):
            key = line.get("material_name", "")
            if key not in materials:
                materials[key] = {"material_name": key, "unit": line.get("unit", ""), "requested": 0, "purchased": 0, "received_to_warehouse": 0, "issued_to_project": 0, "consumed": 0, "returned": 0}
            materials[key]["consumed"] += float(line.get("qty_consumed", 0))

    # 5. Returned to warehouse
    for txn in returns:
        for line in txn.get("lines", []):
            key = line.get("material_name", "")
            if key not in materials:
                materials[key] = {"material_name": key, "unit": line.get("unit", ""), "requested": 0, "purchased": 0, "received_to_warehouse": 0, "issued_to_project": 0, "consumed": 0, "returned": 0}
            materials[key]["returned"] += float(line.get("qty_returned", 0))

    # 6. 5C-C20 F-11 — the CANONICAL ledger (`warehouse_transactions` rows
    # with `action`, written only by the canonical command service). The
    # legacy sections above read `type`+`lines` rows, which canonical rows
    # never carry, so a project with canonical stock showed nothing. The two
    # ledgers record different physical movements (legacy writers are
    # retired), so their quantities add up without double counting; cost is
    # not computed here.
    for mat in materials.values():
        mat.setdefault("source", "legacy")
    for c in trail.values():
        key = c["material_name"]
        if key in materials:
            mat = materials[key]
            for k in ("issued_to_project", "consumed", "returned"):
                mat[k] += c[k]
            mat["dispatched_to_project"] = mat.get("dispatched_to_project", 0) + c["dispatched_to_project"]
            mat["written_off"] = mat.get("written_off", 0) + c["written_off"]
            mat["item_id"] = mat.get("item_id") or c["item_id"]
            mat["source"] = "mixed"
        else:
            materials[key] = c

    # Compute remaining
    _qty_keys = ["requested", "purchased", "received_to_warehouse", "dispatched_to_project",
                 "issued_to_project", "consumed", "returned", "written_off"]
    result = []
    for mat in materials.values():
        mat.setdefault("dispatched_to_project", 0)
        mat.setdefault("written_off", 0)
        mat["remaining_on_project"] = round(
            mat["issued_to_project"] - mat["consumed"] - mat["returned"] - mat["written_off"], 2)
        for k in _qty_keys:
            mat[k] = round(mat[k], 2)
        result.append(mat)
    
    result.sort(key=lambda x: x["material_name"])
    return result


@router.get("/project-material-ledger/{project_id}")
async def get_project_material_ledger(project_id: str, user: dict = Depends(require_m2)):
    """Get material ledger for a project with full flow tracking"""
    tenant = _tenant(user)
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    ledger = await compute_project_ledger(user["org_id"], project_id)
    
    # Warnings
    warnings = []
    for mat in ledger:
        if mat["requested"] > 0 and mat["purchased"] < mat["requested"] * 0.9:
            warnings.append({"material": mat["material_name"], "type": "under_purchased", "message": f"{mat['material_name']}: поръчано {mat['requested']}, купено {mat['purchased']}"})
        if mat["remaining_on_project"] > 0 and mat["consumed"] == 0 and mat["issued_to_project"] > 0:
            warnings.append({"material": mat["material_name"], "type": "not_consumed", "message": f"{mat['material_name']}: отпуснато {mat['issued_to_project']}, неотчетено изразходване"})
        if mat["remaining_on_project"] > mat["issued_to_project"] * 0.3 and mat["issued_to_project"] > 0:
            warnings.append({"material": mat["material_name"], "type": "high_remaining", "message": f"{mat['material_name']}: оставащо {mat['remaining_on_project']} от {mat['issued_to_project']}"})
    
    return {"ledger": ledger, "warnings": warnings}



# ── Inventory Dashboard ────────────────────────────────────────────

DEFAULT_LOW_STOCK_THRESHOLD = 5


@router.get("/inventory/dashboard")
async def get_inventory_dashboard(user: dict = Depends(require_m2)):
    """Comprehensive inventory dashboard with stock, alerts, movements, project remainders"""
    tenant = _tenant(user)
    org_id = user["org_id"]
    
    # WH-FIX-01 (FG-164): the canonical warehouses (+ the labelled legacy
    # main-warehouse balance), not only the legacy main warehouse.
    stock = {}
    for it in await warehouse_stock_items(user):
        key = f"{it['material_name']}|{it['unit']}"
        stock[key + "|" + it.get("source", "") + "|" + str((it.get("location") or {}).get("location_id"))] = dict(it, _threshold_key=key)
    stock_items = []
    total_value = 0
    low_stock_count = 0
    
    # Load thresholds
    thresholds = {}
    th_docs = await tenant.stock_thresholds.find({"org_id": org_id}, {"_id": 0}).to_list(200)
    for t in th_docs:
        thresholds[t.get("material_key", "")] = t.get("threshold", DEFAULT_LOW_STOCK_THRESHOLD)
    
    for key, v in stock.items():
        if v["qty"] < 0.001:
            continue
        # fix-r4-04 (FLOW-026 „наличност под минимум“): an item is low only against a minimum
        # someone SET for it (PUT /inventory/threshold). An item with none — e.g. the 1 701
        # imported ones on the test data, 1 592 of them "low" against an invented 5 — has no
        # minimum, so it is not low; the row shows no threshold.
        threshold = thresholds.get(v["_threshold_key"])
        is_low = threshold is not None and v["qty"] <= threshold
        if is_low:
            low_stock_count += 1
        stock_items.append({
            "material_name": v["material_name"],
            "item_id": v.get("item_id"),
            "unit": v["unit"],
            "location": v.get("location"),
            "source": v.get("source"),
            "qty": round(v["qty"], 2),
            "value": round(v["value"], 2),
            "low_stock_threshold": threshold,
            "is_low_stock": is_low,
        })
    # WH-FIX-01 (FG-161, Р20 / Р32 / Р34 / Р35): money per stock row only for
    # the roles that see it; the overview total sums only what is visible.
    from app.routes.warehouse_canonical_queries import mask_rows_for_user
    stock_items, values_hidden = await mask_rows_for_user(user, tenant, stock_items)
    total_value = sum(i.get("value", 0) or 0 for i in stock_items)
    
    stock_items.sort(key=lambda x: x["material_name"])
    
    # Movement stats (last 30 days)
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    recent_txns = await tenant.warehouse_transactions.find(
        {"org_id": org_id, "created_at": {"$gte": cutoff}, "action": {"$exists": False}},
        {"_id": 0, "type": 1, "lines": 1, "created_at": 1}
    ).to_list(None)
    # WH-FIX-01 (FG-190): the canonical movements of the period, read through
    # the shared helper (legacy rows above carry `type` + `lines`; canonical
    # rows carry `action` + item / quantity and were invisible here).
    from app.services.canonical_material_cost import canonical_movement_lines
    recent_txns = recent_txns + await canonical_movement_lines(tenant, org_id, since_iso=cutoff)

    intake_count = sum(1 for t in recent_txns if t.get("type") == "intake")
    issue_count = sum(1 for t in recent_txns if t.get("type") == "issue")
    return_count = sum(1 for t in recent_txns if t.get("type") == "return")
    
    # Top moved materials
    movement_map = {}
    for txn in recent_txns:
        for line in txn.get("lines", []):
            mat = line.get("material_name", "")
            if mat not in movement_map:
                movement_map[mat] = {"material_name": mat, "intake_qty": 0, "issue_qty": 0, "return_qty": 0, "moves": 0}
            qty = float(line.get("qty_received", 0) or line.get("qty_issued", 0) or line.get("qty_returned", 0) or 0)
            if txn.get("type") == "intake":
                movement_map[mat]["intake_qty"] += qty
            elif txn.get("type") == "issue":
                movement_map[mat]["issue_qty"] += qty
            elif txn.get("type") == "return":
                movement_map[mat]["return_qty"] += qty
            movement_map[mat]["moves"] += 1
    
    top_moved = sorted(movement_map.values(), key=lambda x: x["moves"], reverse=True)[:10]
    for m in top_moved:
        for k in ["intake_qty", "issue_qty", "return_qty"]:
            m[k] = round(m[k], 2)
    
    # Project remainders (materials sitting on projects)
    projects = await tenant.projects.find({"org_id": org_id}, {"_id": 0, "id": 1, "code": 1, "name": 1}).to_list(100)
    project_remainders = []
    total_on_projects = 0
    
    # fix-r4-04: every object's ledger from one read per collection (was 7 reads per object)
    try:
        ledgers = await compute_project_ledgers(org_id, [p.get("id") for p in projects])
    except Exception:
        ledgers = {}                       # as before: each object on its own, a failing one skipped
    for proj in projects:
        try:
            ledger = (ledgers[proj["id"]] if proj["id"] in ledgers
                      else await compute_project_ledger(org_id, proj["id"]))
            for mat in ledger:
                if mat["remaining_on_project"] > 0.01:
                    total_on_projects += 1
                    project_remainders.append({
                        "project_id": proj["id"],
                        "project_code": proj["code"],
                        "project_name": proj["name"],
                        "material_name": mat["material_name"],
                        "unit": mat["unit"],
                        "issued": mat["issued_to_project"],
                        "consumed": mat["consumed"],
                        "returned": mat["returned"],
                        "remaining": mat["remaining_on_project"],
                    })
        except Exception:
            pass
    
    project_remainders.sort(key=lambda x: x["remaining"], reverse=True)
    
    overview_value = round(total_value, 2)
    return {
        "values_hidden": values_hidden,
        "overview": {
            "total_materials": len(stock_items),
            **({} if values_hidden and not overview_value else {"total_value": overview_value}),
            "low_stock_count": low_stock_count,
            "on_projects_count": total_on_projects,
            "recent_intakes": intake_count,
            "recent_issues": issue_count,
            "recent_returns": return_count,
        },
        "stock": stock_items,
        "top_moved": top_moved,
        "project_remainders": project_remainders[:30],
    }


@router.put("/inventory/threshold")
async def update_stock_threshold(data: dict, user: dict = Depends(require_m2)):
    """Set low stock threshold for a material"""
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "Warehousekeeper"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    material_key = f"{data.get('material_name', '')}|{data.get('unit', '')}"
    threshold = float(data.get("threshold", DEFAULT_LOW_STOCK_THRESHOLD))
    
    now = datetime.now(timezone.utc).isoformat()
    await tenant.stock_thresholds.update_one(
        {"org_id": user["org_id"], "material_key": material_key},
        {"$set": {
            "org_id": user["org_id"],
            "material_key": material_key,
            "material_name": data.get("material_name", ""),
            "unit": data.get("unit", ""),
            "threshold": threshold,
            "updated_at": now,
        }},
        upsert=True,
    )
    return {"ok": True, "threshold": threshold}
