"""
Routes - Extra Works Draft + AI Proposal (M2 extension).
Uses hybrid AI service (LLM + rule-based fallback).
"""
from fastapi import APIRouter, Depends, Header, HTTPException
from typing import Optional, List
from datetime import datetime, timezone
from pydantic import BaseModel, Field
import math
import uuid

from app.db import db
from app.tenancy.data_access import TenantData
from app.tenancy.settings_identity import WORKER_RATES, settings_id
from app.deps.auth import can_manage_project, get_current_user
from app.permissions.money_write import (require_finance_read, require_money_write,
                                         strip_money_for_non_finance)
from app.deps.modules import require_m2
from app.utils.audit import log_audit
from app.services.ai_proposal import get_ai_proposal as hybrid_ai_proposal

router = APIRouter(tags=["Extra Works / AI Offers"])

def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)



# ── Pydantic Models ────────────────────────────────────────────────

class ExtraWorkCreate(BaseModel):
    project_id: str
    work_date: Optional[str] = None
    title: str
    unit: str = "m2"
    qty: float = 1
    location_floor: Optional[str] = None
    location_room: Optional[str] = None
    location_zone: Optional[str] = None
    location_notes: Optional[str] = None
    notes: Optional[str] = None
    # RC90 WP-12 (FLOW-007): who pays, and the field report it came from
    payer: Optional[str] = None
    source_report_id: Optional[str] = None


class ExtraWorkUpdate(BaseModel):
    title: Optional[str] = None
    unit: Optional[str] = None
    qty: Optional[float] = None
    location_floor: Optional[str] = None
    location_room: Optional[str] = None
    location_zone: Optional[str] = None
    location_notes: Optional[str] = None
    notes: Optional[str] = None
    ai_material_price_per_unit: Optional[float] = None
    ai_labor_price_per_unit: Optional[float] = None
    ai_total_price_per_unit: Optional[float] = None
    ai_small_qty_adjustment: Optional[float] = None
    ai_confidence: Optional[float] = None
    normalized_activity_type: Optional[str] = None
    normalized_activity_subtype: Optional[str] = None
    suggested_materials: Optional[list] = None
    suggested_related_smr: Optional[list] = None
    status: Optional[str] = None


class CreateOfferFromDrafts(BaseModel):
    draft_ids: List[str]
    title: Optional[str] = None
    currency: str = "EUR"
    vat_percent: float = Field(20.0, ge=0, le=100, allow_inf_nan=False)   # BOT4-19


class AIProposalRequest(BaseModel):
    title: str
    unit: str = "m2"
    qty: float = 1
    city: Optional[str] = None


class BatchLineInput(BaseModel):
    title: str
    unit: str = "m2"
    qty: float = 1
    location_floor: Optional[str] = None
    location_room: Optional[str] = None
    location_zone: Optional[str] = None

class BatchAIRequest(BaseModel):
    lines: List[BatchLineInput]
    city: Optional[str] = None
    project_id: Optional[str] = None


# ── Hourly Rate Configuration ──────────────────────────────────────

# DEMO defaults — used ONLY when org has no configured rates
DEMO_WORKER_RATES = {
    "общ работник": {"hourly_rate": 15, "min_hours": 2, "min_job_price": 40},
    "майстор": {"hourly_rate": 22, "min_hours": 2, "min_job_price": 60},
    "бояджия": {"hourly_rate": 18, "min_hours": 2, "min_job_price": 50},
    "шпакловчик": {"hourly_rate": 20, "min_hours": 2, "min_job_price": 55},
    "електротехник": {"hourly_rate": 28, "min_hours": 1, "min_job_price": 50},
    "вик": {"hourly_rate": 26, "min_hours": 1, "min_job_price": 50},
    "монтажник": {"hourly_rate": 20, "min_hours": 2, "min_job_price": 50},
    "плочкаджия": {"hourly_rate": 25, "min_hours": 3, "min_job_price": 80},
}

ACTIVITY_TO_WORKER = {
    "Мокри процеси": "майстор", "Довършителни": "майстор",
    "Боядисване": "бояджия", "Шпакловка": "шпакловчик",
    "Облицовка": "плочкаджия", "Инсталации": "електротехник",
    "Електро": "електротехник", "ВиК": "вик",
    "Сухо строителство": "монтажник",
}

async def get_org_worker_rates(org_id: str) -> dict:
    """Load org-configured worker rates from DB, fallback to DEMO"""
    # W0-03E-A2C: the row id is per-tenant (settings_identity), and the read is
    # tenant-scoped, so a second tenant has its own rates instead of colliding
    # on a single global ``_id``.
    tenant = TenantData.for_resolved_org(db, org_id)
    settings = await tenant.settings.find_one(
        {"_id": settings_id(WORKER_RATES, org_id)})
    if settings and settings.get("rates"):
        return settings["rates"]
    return None  # None means use DEMO

def get_worker_rate_sync(activity_type: str, activity_subtype: str, org_rates: dict = None) -> dict:
    """Get worker hourly rate — uses org rates if available, DEMO otherwise"""
    worker = ACTIVITY_TO_WORKER.get(activity_subtype) or ACTIVITY_TO_WORKER.get(activity_type) or "майстор"
    source_rates = org_rates if org_rates else DEMO_WORKER_RATES
    rate = source_rates.get(worker, source_rates.get("майстор", DEMO_WORKER_RATES["майстор"]))
    is_demo = org_rates is None
    return {"worker_type": worker, "is_demo": is_demo, **rate}


def apply_hourly_pricing(proposal: dict, qty: float, org_rates: dict = None) -> dict:
    """Apply hourly rate logic to proposal for small quantities"""
    rec = proposal.get("recognized", {})
    worker = get_worker_rate_sync(rec.get("activity_type", ""), rec.get("activity_subtype", ""), org_rates)
    
    labor_price = proposal["pricing"]["labor_price_per_unit"]
    estimated_labor_total = labor_price * qty
    min_job = worker["min_job_price"]
    
    hourly_info = {
        "worker_type": worker["worker_type"],
        "hourly_rate": worker["hourly_rate"],
        "min_hours": worker["min_hours"],
        "min_job_price": min_job,
        "estimated_labor_total": round(estimated_labor_total, 2),
        "is_demo": worker.get("is_demo", False),
        "currency": "EUR",
    }
    
    # If estimated labor is below minimum, apply minimum
    if estimated_labor_total < min_job and qty <= 10:
        adjusted_labor_per_unit = round(min_job / qty, 2) if qty > 0 else labor_price
        proposal["pricing"]["labor_price_per_unit"] = adjusted_labor_per_unit
        proposal["pricing"]["total_price_per_unit"] = round(
            proposal["pricing"]["material_price_per_unit"] + adjusted_labor_per_unit, 2)
        proposal["pricing"]["total_estimated"] = round(
            proposal["pricing"]["total_price_per_unit"] * qty, 2)
        hourly_info["min_applied"] = True
        hourly_info["adjusted_labor_per_unit"] = adjusted_labor_per_unit
    else:
        hourly_info["min_applied"] = False
    
    proposal["hourly_info"] = hourly_info
    return proposal


# ── Extra Work Draft CRUD ──────────────────────────────────────────

# BOT4-29 (FLOW-007, FLOW-002): who creates, edits and deletes an extra work
EXTRA_WRITE_ROLES = ("Admin", "Owner", "SiteManager")


def _require_extra_write(user: dict) -> None:
    if user.get("role") not in EXTRA_WRITE_ROLES:
        raise HTTPException(status_code=403, detail="Insufficient permissions")


def _extra_qty(value) -> float:
    """BOT4-31 (FLOW-007): the quantity of an extra work is a finite number > 0 — dropped work
    is „отпаднало“, not a minus. A plain text answer: the forms show it as it is."""
    try:
        qty = float(value) if not isinstance(value, bool) else 0.0
    except (TypeError, ValueError):
        qty = 0.0
    if not (math.isfinite(qty) and qty > 0):
        raise HTTPException(status_code=422, detail="Количеството трябва да е число, по-голямо от 0")
    return qty


async def _require_own_project(user: dict, project_id: str) -> None:
    """BOT4-30 (FLOW-002): a SiteManager writes changes only on the projects they manage;
    the company roles (Owner/Admin/Accountant) are checked by their own role list."""
    if user.get("role") == "SiteManager" and not await can_manage_project(user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")


@router.post("/extra-works", status_code=201)
async def create_extra_work(data: ExtraWorkCreate, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    await _require_own_project(user, data.project_id)
    qty = _extra_qty(data.qty)
    from app.services.project_guards import check_project_writable
    await check_project_writable(data.project_id, user["org_id"], "допълнителни работи")

    project = await tenant.projects.find_one({"id": data.project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    now = datetime.now(timezone.utc).isoformat()
    draft = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": data.project_id,
        "source_type": "extra_work",
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
        "work_date": data.work_date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "status": "draft",
        "title": data.title,
        "normalized_activity_type": None,
        "normalized_activity_subtype": None,
        "unit": data.unit,
        "qty": qty,
        "ai_provider_used": None,
        "ai_material_price_per_unit": None,
        "ai_labor_price_per_unit": None,
        "ai_total_price_per_unit": None,
        "ai_small_qty_adjustment": None,
        "ai_confidence": None,
        "ai_raw_response_summary": None,
        "ai_price_before_manual_edit": None,
        "final_user_accepted_price": None,
        "location_floor": data.location_floor,
        "location_room": data.location_room,
        "location_zone": data.location_zone,
        "location_notes": data.location_notes,
        "notes": data.notes,
        "photos": [],
        "suggested_related_smr": [],
        "suggested_materials": [],
        "target_offer_id": None,
        "group_batch_id": None,
        # RC90 WP-12 (FLOW-007 „Кой плаща“; връзка от дневния отчет)
        "payer": _payer(data.payer) if data.payer is not None else "tbd",
        "source_report_id": data.source_report_id,
    }
    await tenant.extra_work_drafts.insert_one(draft)
    return {k: v for k, v in draft.items() if k != "_id"}


@router.get("/extra-works")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def list_extra_works(
    project_id: Optional[str] = None,
    status: Optional[str] = None,
    user: dict = Depends(require_m2),
):
    tenant = _tenant(user)
    query = {"org_id": user["org_id"]}
    if project_id:
        query["project_id"] = project_id
    if status:
        query["status"] = status
    
    drafts = await tenant.extra_work_drafts.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return drafts


@router.get("/extra-works/{draft_id}")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def get_extra_work(draft_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    draft = await tenant.extra_work_drafts.find_one({"id": draft_id, "org_id": user["org_id"]}, {"_id": 0})
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    return draft


@router.put("/extra-works/{draft_id}")
async def update_extra_work(draft_id: str, data: ExtraWorkUpdate, user: dict = Depends(require_m2)):
    _require_extra_write(user)                           # BOT4-29
    tenant = _tenant(user)
    draft = await tenant.extra_work_drafts.find_one({"id": draft_id, "org_id": user["org_id"]})
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    await _require_own_project(user, draft["project_id"])
    if draft["status"] not in ["draft"]:
        raise HTTPException(status_code=400, detail="Can only edit draft items")
    if (draft.get("change_decision") or {}).get("decision") == "authorized":
        # BOT4-32: the approval is for this exact quantity, price and scope
        raise HTTPException(status_code=409, detail={
            "error_code": "CHANGE_AUTHORIZED",
            "message": "Промяната е разрешена за изпълнение — за друго количество или цена "
                       "направете нова промяна"})
    
    update = {k: v for k, v in data.model_dump().items() if v is not None}
    if "qty" in update:
        update["qty"] = _extra_qty(update["qty"])
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await tenant.extra_work_drafts.update_one({"id": draft_id}, {"$set": update})
    return await tenant.extra_work_drafts.find_one({"id": draft_id}, {"_id": 0})


@router.delete("/extra-works/{draft_id}")
async def delete_extra_work(draft_id: str, user: dict = Depends(require_m2)):
    _require_extra_write(user)                           # BOT4-29
    tenant = _tenant(user)
    draft = await tenant.extra_work_drafts.find_one({"id": draft_id, "org_id": user["org_id"]})
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    await _require_own_project(user, draft["project_id"])
    if draft["status"] not in ["draft"]:
        raise HTTPException(status_code=400, detail="Can only delete draft items")
    if draft.get("change_decision") or draft.get("payer_history"):
        # CLAUDE §2.9: a change with a decision / a payer change is history — it is refused
        # with „отказано“, not removed
        raise HTTPException(status_code=409, detail={
            "error_code": "CHANGE_HAS_HISTORY",
            "message": "По промяната има решение — откажете я с причина, не се трие"})
    await tenant.extra_work_drafts.delete_one({"id": draft_id})
    return {"ok": True}


# ── AI Proposal Endpoint (Hybrid) ──────────────────────────────────

@router.post("/extra-works/ai-proposal")
@strip_money_for_non_finance   # SEC-02-E (R20-5M, sweep)
async def get_ai_proposal_endpoint(data: AIProposalRequest, user: dict = Depends(require_m2)):
    """Generate AI proposal using hybrid provider (LLM → rule-based fallback)"""
    org_rates = await get_org_worker_rates(user["org_id"])
    proposal = await hybrid_ai_proposal(data.title, data.unit, data.qty, data.city, user["org_id"])
    proposal = apply_hourly_pricing(proposal, data.qty, org_rates)
    return proposal


@router.post("/extra-works/ai-batch")
async def batch_ai_proposal(data: BatchAIRequest, user: dict = Depends(require_m2)):
    """Batch AI proposal for multiple lines at once"""
    org_rates = await get_org_worker_rates(user["org_id"])
    results = []
    combined_materials = {}
    
    for line in data.lines:
        proposal = await hybrid_ai_proposal(line.title, line.unit, line.qty, data.city, user["org_id"])
        proposal = apply_hourly_pricing(proposal, line.qty, org_rates)
        proposal["_input"] = {"title": line.title, "unit": line.unit, "qty": line.qty,
                              "location_floor": line.location_floor, "location_room": line.location_room,
                              "location_zone": line.location_zone}
        results.append(proposal)
        
        # Aggregate materials
        for mat in proposal.get("materials", []):
            key = mat["name"]
            if key not in combined_materials:
                combined_materials[key] = {**mat, "sources": [line.title]}
            else:
                if mat.get("estimated_qty"):
                    combined_materials[key]["estimated_qty"] = round(
                        (combined_materials[key].get("estimated_qty") or 0) + mat["estimated_qty"], 2)
                combined_materials[key]["sources"].append(line.title)
    
    # Deduplicate combined materials
    combined_list = sorted(combined_materials.values(), key=lambda x: (
        0 if x["category"] == "primary" else 1 if x["category"] == "secondary" else 2, x["name"]))
    
    grand_total = sum(r["pricing"]["total_estimated"] for r in results)
    
    return {
        "results": results,
        "combined_materials": combined_list,
        "grand_total": round(grand_total, 2),
        "line_count": len(results),
    }


# ── Two-Stage AI Endpoints ─────────────────────────────────────────

from app.services.ai_proposal import rule_based_proposal

@router.post("/extra-works/ai-fast")
async def fast_ai_proposal(data: BatchAIRequest, user: dict = Depends(require_m2)):
    """Stage A: Fast rule-based proposals for all lines (instant, no LLM)"""
    org_rates = await get_org_worker_rates(user["org_id"])
    results = []
    combined_materials = {}
    
    for line in data.lines:
        proposal = rule_based_proposal(line.title, line.unit, line.qty, data.city)
        proposal = apply_hourly_pricing(proposal, line.qty, org_rates)
        proposal["_input"] = {"title": line.title, "unit": line.unit, "qty": line.qty,
                              "location_floor": line.location_floor, "location_room": line.location_room,
                              "location_zone": line.location_zone}
        proposal["stage"] = "fast"
        results.append(proposal)
        
        for mat in proposal.get("materials", []):
            key = mat["name"]
            if key not in combined_materials:
                combined_materials[key] = {**mat, "sources": [line.title]}
            else:
                if mat.get("estimated_qty"):
                    combined_materials[key]["estimated_qty"] = round(
                        (combined_materials[key].get("estimated_qty") or 0) + mat["estimated_qty"], 2)
                combined_materials[key]["sources"].append(line.title)
    
    combined_list = sorted(combined_materials.values(), key=lambda x: (
        0 if x["category"] == "primary" else 1 if x["category"] == "secondary" else 2, x["name"]))
    
    return {
        "results": results,
        "combined_materials": combined_list,
        "grand_total": round(sum(r["pricing"]["total_estimated"] for r in results), 2),
        "line_count": len(results),
        "stage": "fast",
    }


@router.post("/extra-works/ai-refine")
async def refine_ai_proposal(data: BatchAIRequest, user: dict = Depends(require_m2)):
    """Stage B: LLM refinement for all lines (slower, richer results)"""
    org_rates = await get_org_worker_rates(user["org_id"])
    results = []
    combined_materials = {}
    
    for line in data.lines:
        proposal = await hybrid_ai_proposal(line.title, line.unit, line.qty, data.city, user["org_id"])
        proposal = apply_hourly_pricing(proposal, line.qty, org_rates)
        proposal["_input"] = {"title": line.title, "unit": line.unit, "qty": line.qty,
                              "location_floor": line.location_floor, "location_room": line.location_room,
                              "location_zone": line.location_zone}
        proposal["stage"] = "refined"
        results.append(proposal)
        
        for mat in proposal.get("materials", []):
            key = mat["name"]
            if key not in combined_materials:
                combined_materials[key] = {**mat, "sources": [line.title]}
            else:
                if mat.get("estimated_qty"):
                    combined_materials[key]["estimated_qty"] = round(
                        (combined_materials[key].get("estimated_qty") or 0) + mat["estimated_qty"], 2)
                combined_materials[key]["sources"].append(line.title)
    
    combined_list = sorted(combined_materials.values(), key=lambda x: (
        0 if x["category"] == "primary" else 1 if x["category"] == "secondary" else 2, x["name"]))
    
    return {
        "results": results,
        "combined_materials": combined_list,
        "grand_total": round(sum(r["pricing"]["total_estimated"] for r in results), 2),
        "line_count": len(results),
        "stage": "refined",
    }


@router.post("/extra-works/{draft_id}/apply-ai")
async def apply_ai_to_draft(draft_id: str, city: Optional[str] = None, user: dict = Depends(require_m2)):
    """Generate and apply AI proposal to an existing draft"""
    _require_extra_write(user)                           # BOT4-29: it writes the price
    tenant = _tenant(user)
    draft = await tenant.extra_work_drafts.find_one({"id": draft_id, "org_id": user["org_id"]})
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    await _require_own_project(user, draft["project_id"])
    
    proposal = await hybrid_ai_proposal(draft["title"], draft["unit"], draft["qty"], city, user["org_id"])
    
    update = {
        "normalized_activity_type": proposal["recognized"]["activity_type"],
        "normalized_activity_subtype": proposal["recognized"]["activity_subtype"],
        "ai_provider_used": proposal.get("provider", "unknown"),
        "ai_material_price_per_unit": proposal["pricing"]["material_price_per_unit"],
        "ai_labor_price_per_unit": proposal["pricing"]["labor_price_per_unit"],
        "ai_total_price_per_unit": proposal["pricing"]["total_price_per_unit"],
        "ai_small_qty_adjustment": proposal["pricing"]["small_qty_adjustment_percent"],
        "ai_confidence": proposal["confidence"],
        "ai_raw_response_summary": proposal.get("explanation", ""),
        "ai_price_before_manual_edit": proposal["pricing"]["total_price_per_unit"],
        "suggested_related_smr": proposal["related_smr"],
        "suggested_materials": proposal["materials"],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    await tenant.extra_work_drafts.update_one({"id": draft_id}, {"$set": update})
    
    updated = await tenant.extra_work_drafts.find_one({"id": draft_id}, {"_id": 0})
    return {"draft": updated, "proposal": proposal}


# ── Create Offer from Draft Rows ───────────────────────────────────

@router.post("/extra-works/create-offer", status_code=201)
@strip_money_for_non_finance   # OFF-02 FG-350 (R20): a write answers like the read
async def create_offer_from_drafts(data: CreateOfferFromDrafts,
                                   _r67: dict = Depends(require_money_write(
                                       "offers.offer_from_extra_works.create", module="M2", resource_type="offer")),  # OFF-02 R67: Owner/Admin/Accountant only
                                   user: dict = Depends(require_m2)):
    """Create a new offer from selected draft extra work rows (OFF-02 R67: gate above)"""
    tenant = _tenant(user)
    
    if not data.draft_ids:
        raise HTTPException(status_code=400, detail="No draft rows selected")
    
    drafts = await tenant.extra_work_drafts.find(
        {"id": {"$in": data.draft_ids}, "org_id": user["org_id"], "status": "draft"},
        {"_id": 0}
    ).to_list(100)
    
    if not drafts:
        raise HTTPException(status_code=404, detail="No valid draft rows found")
    not_client = [d["id"] for d in drafts if d.get("payer") not in (None, "tbd", "client")]
    if not_client:
        # RC90 WP-12 (FLOW-007 „Кой плаща“): a client offer only for what the client pays
        raise HTTPException(status_code=409, detail={
            "error_code": "EXTRA_WORK_PAYER_NOT_CLIENT",
            "message": "Някои редове не се плащат от клиента (BEG / подизпълнител / доставчик / "
                       "гаранция) — те не влизат в оферта към клиента", "draft_ids": not_client})
    
    project_ids = set(d["project_id"] for d in drafts)
    if len(project_ids) > 1:
        raise HTTPException(status_code=400, detail="All draft rows must belong to the same project")
    
    project_id = drafts[0]["project_id"]
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]}, {"_id": 0, "code": 1, "name": 1})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    
    last = await tenant.offers.find_one({"org_id": user["org_id"]}, {"_id": 0, "offer_no": 1}, sort=[("created_at", -1)])
    if last and last.get("offer_no"):
        try:
            num = int(last["offer_no"].split("-")[1]) + 1
        except Exception:
            num = 1
    else:
        num = 1
    offer_no = f"OFF-{num:04d}"
    
    now = datetime.now(timezone.utc).isoformat()
    batch_id = str(uuid.uuid4())
    
    lines = []
    for i, draft in enumerate(drafts):
        material = draft.get("ai_material_price_per_unit") or 0
        labor = draft.get("ai_labor_price_per_unit") or 0
        qty = draft.get("qty", 1)
        line_material = round(qty * material, 2)
        line_labor = round(qty * labor, 2)
        
        location_parts = []
        if draft.get("location_floor"):
            location_parts.append(f"Ет.{draft['location_floor']}")
        if draft.get("location_room"):
            location_parts.append(draft["location_room"])
        if draft.get("location_zone"):
            location_parts.append(draft["location_zone"])
        location_str = ", ".join(location_parts)
        
        note_parts = []
        if location_str:
            note_parts.append(f"Локация: {location_str}")
        if draft.get("location_notes"):
            note_parts.append(draft["location_notes"])
        if draft.get("notes"):
            note_parts.append(draft["notes"])
        
        lines.append({
            "id": str(uuid.uuid4()),
            "activity_code": None,
            "activity_name": draft["title"],
            "unit": draft.get("unit", "m2"),
            "qty": qty,
            "material_unit_cost": material,
            "labor_unit_cost": labor,
            "labor_hours_per_unit": None,
            "line_material_cost": line_material,
            "line_labor_cost": line_labor,
            "line_total": round(line_material + line_labor, 2),
            "note": "; ".join(note_parts) if note_parts else None,
            "sort_order": i,
            "activity_type": draft.get("normalized_activity_type") or "Общо",
            "activity_subtype": draft.get("normalized_activity_subtype") or "",
        })
    
    subtotal = sum(l["line_total"] for l in lines)
    vat_amount = round(subtotal * data.vat_percent / 100, 2)
    total = round(subtotal + vat_amount, 2)
    
    title = data.title or f"Допълнителни СМР - {project.get('code', '')} ({datetime.now().strftime('%d.%m.%Y')})"
    
    offer = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": project_id,
        "offer_no": offer_no,
        "title": title,
        "offer_type": "extra",
        "status": "Draft",
        "version": 1,
        "parent_offer_id": None,
        "currency": data.currency,
        "vat_percent": data.vat_percent,
        "lines": lines,
        "notes": f"Създадена от {len(drafts)} допълнителни СМР",
        "subtotal": round(subtotal, 2),
        "vat_amount": vat_amount,
        "total": total,
        "created_at": now,
        "updated_at": now,
        "sent_at": None,
        "accepted_at": None,
        "source_batch_id": batch_id,
    }
    
    await tenant.offers.insert_one(offer)
    
    await tenant.extra_work_drafts.update_many(
        {"id": {"$in": data.draft_ids}},
        {"$set": {
            "status": "converted",
            "target_offer_id": offer["id"],
            "group_batch_id": batch_id,
            "updated_at": now,
        }}
    )
    # RC90 WP-12 (FLOW-007): an offer to the client means the client pays these rows
    await tenant.extra_work_drafts.update_many(
        {"id": {"$in": data.draft_ids}, "payer": {"$in": [None, "tbd"]}},
        {"$set": {"payer": "client"}})
    
    await log_audit(user["org_id"], user["id"], user["email"], "extra_offer_created", "offer", offer["id"],
                    {"offer_no": offer_no, "drafts_count": len(drafts)})
    
    return {k: v for k, v in offer.items() if k != "_id"}



# ── Batch Save Drafts ──────────────────────────────────────────────

@router.post("/extra-works/batch-save", status_code=201)
async def batch_save_drafts(data: dict, user: dict = Depends(require_m2)):
    """Save multiple extra work drafts with AI data in one call"""
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    
    project_id = data.get("project_id")
    if not project_id:
        raise HTTPException(status_code=400, detail="project_id required")
    
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    await _require_own_project(user, project_id)
    from app.services.project_guards import check_project_writable
    await check_project_writable(project_id, user["org_id"], "допълнителни работи")   # BOT4-34
    
    lines = data.get("lines", [])
    if not lines:
        raise HTTPException(status_code=400, detail="No lines to save")
    quantities = [_extra_qty(line.get("qty", 1)) for line in lines]      # before any write
    
    now = datetime.now(timezone.utc).isoformat()
    batch_id = str(uuid.uuid4())
    saved = []
    
    for line, qty in zip(lines, quantities):
        draft = {
            "id": str(uuid.uuid4()),
            "org_id": user["org_id"],
            "project_id": project_id,
            "source_type": "extra_work",
            "created_at": now,
            "updated_at": now,
            "created_by": user["id"],
            "work_date": data.get("work_date", now[:10]),
            "status": "draft",
            "title": line.get("title", ""),
            "normalized_activity_type": line.get("activity_type"),
            "normalized_activity_subtype": line.get("activity_subtype"),
            "unit": line.get("unit", "m2"),
            "qty": qty,
            "ai_provider_used": line.get("provider"),
            "ai_material_price_per_unit": line.get("material_price"),
            "ai_labor_price_per_unit": line.get("labor_price"),
            "ai_total_price_per_unit": line.get("total_price"),
            "ai_small_qty_adjustment": line.get("small_qty_adj"),
            "ai_confidence": line.get("confidence"),
            "ai_raw_response_summary": line.get("explanation"),
            "ai_price_before_manual_edit": line.get("original_total_price"),
            "final_user_accepted_price": line.get("total_price"),
            "location_floor": line.get("location_floor"),
            "location_room": line.get("location_room"),
            "location_zone": line.get("location_zone"),
            "location_notes": line.get("location_notes"),
            "notes": line.get("notes"),
            "photos": [],
            "suggested_related_smr": line.get("related_smr", []),
            "suggested_materials": line.get("materials", []),
            "target_offer_id": None,
            "group_batch_id": batch_id,
        }
        await tenant.extra_work_drafts.insert_one(draft)
        saved.append(draft["id"])
    
    return {"ok": True, "saved_count": len(saved), "batch_id": batch_id, "draft_ids": saved}


# ── Hourly Rates Config ────────────────────────────────────────────

@router.get("/ai-config/hourly-rates")
async def get_hourly_rates(
    _sec02: dict = Depends(require_finance_read(
        "finance.worker_hourly_rate.read", module="M2", resource_type="worker_hourly_rate")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(require_m2)):
    """Get worker hourly rate configuration (org-specific or DEMO)"""
    org_rates = await get_org_worker_rates(user["org_id"])
    if org_rates:
        return {"source": "organization", "currency": "EUR", "rates": org_rates}
    return {"source": "demo", "currency": "EUR", "rates": DEMO_WORKER_RATES}


@router.put("/ai-config/hourly-rates")
async def save_hourly_rates(data: dict, user: dict = Depends(require_m2)):
    """Save org-specific worker hourly rates"""
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Admin only")
    
    rates = data.get("rates", {})
    now = datetime.now(timezone.utc).isoformat()
    
    tenant = _tenant(user)
    row_id = settings_id(WORKER_RATES, tenant.org_id)
    await tenant.settings.update_one(
        {"_id": row_id},
        {"$set": {"_id": row_id, "org_id": tenant.org_id, "rates": rates,
                  "updated_at": now, "updated_by": user["id"]}},
        upsert=True,
    )
    return {"ok": True, "source": "organization", "rates": rates}


# ── Aggregated SMR view (grouped, deduplicated) ─────────────────────

@router.get("/projects/{project_id}/smr-aggregated")
async def get_smr_aggregated(project_id: str, user: dict = Depends(get_current_user)):
    """
    Aggregated SMR rows for a project: groups similar items by title+unit+location.
    Merges from both extra_work_drafts and missing_smr.
    """
    tenant = _tenant(user)
    org_id = user["org_id"]

    # Fetch from both sources
    drafts = await tenant.extra_work_drafts.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "id": 1, "title": 1, "qty": 1, "unit": 1,
         "location_room": 1, "location_floor": 1, "location_zone": 1,
         "status": 1, "target_offer_id": 1, "notes": 1,
         "normalized_activity_type": 1},
    ).to_list(500)

    missing = await tenant.missing_smr.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "id": 1, "smr_type": 1, "activity_type": 1,
         "qty": 1, "unit": 1, "room": 1, "floor": 1, "zone": 1,
         "status": 1, "linked_offer_id": 1, "notes": 1},
    ).to_list(500)

    # Normalize to flat rows
    rows = []
    for d in drafts:
        rows.append({
            "id": d["id"],
            "source": "draft",
            "title": d.get("title") or d.get("normalized_activity_type") or "—",
            "qty": float(d.get("qty") or 0),
            "unit": d.get("unit", ""),
            "location": d.get("location_room") or d.get("location_floor") or d.get("location_zone") or "",
            "status": d.get("status", "draft"),
            "offer_id": d.get("target_offer_id"),
            "notes": d.get("notes", ""),
        })
    for m in missing:
        rows.append({
            "id": m["id"],
            "source": "missing",
            "title": m.get("smr_type") or m.get("activity_type") or "—",
            "qty": float(m.get("qty") or 0),
            "unit": m.get("unit", ""),
            "location": m.get("room") or m.get("floor") or m.get("zone") or "",
            "status": m.get("status", "open"),
            "offer_id": m.get("linked_offer_id"),
            "notes": m.get("notes", ""),
        })

    # Group by normalized key: title_lower + unit + location
    groups = {}
    for r in rows:
        key = f"{r['title'].lower().strip()}|{r['unit']}|{r['location'].lower().strip()}"
        if key not in groups:
            groups[key] = {
                "title": r["title"],
                "unit": r["unit"],
                "location": r["location"],
                "total_qty": 0,
                "source_count": 0,
                "sources": [],
                "has_offer": False,
                "all_statuses": set(),
            }
        g = groups[key]
        g["total_qty"] += r["qty"]
        g["source_count"] += 1
        g["sources"].append({"id": r["id"], "source": r["source"], "qty": r["qty"], "status": r["status"]})
        if r["offer_id"]:
            g["has_offer"] = True
        g["all_statuses"].add(r["status"])

    # Convert to list
    result = []
    for g in groups.values():
        result.append({
            "title": g["title"],
            "unit": g["unit"],
            "location": g["location"],
            "total_qty": round(g["total_qty"], 2),
            "source_count": g["source_count"],
            "source_ids": [s["id"] for s in g["sources"]],
            "has_offer": g["has_offer"],
            "status": "in_offer" if g["has_offer"] else ("open" if "open" in g["all_statuses"] or "draft" in g["all_statuses"] else "closed"),
            "sources": g["sources"],
        })

    result.sort(key=lambda x: (0 if x["status"] == "open" else 1, x["title"]))

    return {"items": result, "total": len(result), "source_rows": len(rows)}


@router.post("/projects/{project_id}/smr-to-offer")
@strip_money_for_non_finance   # OFF-02 FG-350 (R20): a write answers like the read
async def create_offer_from_smr(project_id: str, data: dict,
                                _r67: dict = Depends(require_money_write(
                                    "offers.offer_from_smr.create", module="M2", resource_type="offer")),  # OFF-02 R67: Owner/Admin/Accountant only
                                user: dict = Depends(get_current_user)):
    """Create an offer from selected SMR rows (OFF-02 R67: gate above)."""
    tenant = _tenant(user)

    org_id = user["org_id"]
    source_ids = data.get("source_ids", [])
    if not source_ids:
        raise HTTPException(status_code=400, detail="Изберете поне 1 СМР ред")

    project = await tenant.projects.find_one(
        {"id": project_id, "org_id": org_id},
        {"_id": 0, "id": 1, "name": 1, "code": 1, "owner_id": 1},
    )
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Gather selected rows from both collections
    lines = []
    drafts = await tenant.extra_work_drafts.find(
        {"org_id": org_id, "id": {"$in": source_ids}}, {"_id": 0}
    ).to_list(500)
    for d in drafts:
        lines.append({
            "description": d.get("title", ""),
            "qty": float(d.get("qty") or 1),
            "unit": d.get("unit", "m2"),
            "unit_price": float(d.get("ai_total_price_per_unit") or 0),
        })

    missing_rows = await tenant.missing_smr.find(
        {"org_id": org_id, "id": {"$in": source_ids}}, {"_id": 0}
    ).to_list(500)
    for m in missing_rows:
        lines.append({
            "description": m.get("smr_type") or m.get("activity_type") or "—",
            "qty": float(m.get("qty") or 1),
            "unit": m.get("unit", "m2"),
            "unit_price": 0,
        })

    if not lines:
        raise HTTPException(status_code=400, detail="Не са намерени валидни СМР редове")

    # Compute totals
    for ln in lines:
        ln["total"] = round(ln["qty"] * ln["unit_price"], 2)

    # Create offer
    import uuid
    now = datetime.now(timezone.utc).isoformat()
    offer_count = await tenant.offers.count_documents({"org_id": org_id})
    offer_id = str(uuid.uuid4())

    offer = {
        "id": offer_id,
        "org_id": org_id,
        "offer_no": f"OFF-{offer_count + 1:04d}",
        "project_id": project_id,
        "project_name": project.get("name", ""),
        "project_code": project.get("code", ""),
        "status": "Draft",
        "lines": lines,
        "subtotal": round(sum(ln["total"] for ln in lines), 2),
        "total": round(sum(ln["total"] for ln in lines), 2),
        "notes": f"Създадена от {len(source_ids)} СМР реда",
        "created_by": user["id"],
        "created_at": now,
        "updated_at": now,
    }
    await tenant.offers.insert_one(offer)

    # Mark source rows as linked to this offer
    await tenant.extra_work_drafts.update_many(
        {"id": {"$in": source_ids}, "org_id": org_id},
        {"$set": {"target_offer_id": offer_id, "status": "in_offer"}},
    )
    await tenant.missing_smr.update_many(
        {"id": {"$in": source_ids}, "org_id": org_id},
        {"$set": {"linked_offer_id": offer_id, "status": "in_offer"}},
    )

    return {
        "offer_id": offer_id,
        "offer_no": offer["offer_no"],
        "lines_count": len(lines),
        "subtotal": offer["subtotal"],
    }


# ══════════════════════════════════════════════════════════════════════════════
# RC90 WP-12 — FLOW-007 „Промени по обекта“: who pays and where each change stands
# ══════════════════════════════════════════════════════════════════════════════
# New fields on ``extra_work_drafts`` (no new collection): ``payer`` (one of PAYERS;
# "tbd" = за уточняване), ``payer_history``, ``change_decision`` ("authorized" /
# "rejected" with reason, who, when), ``source_report_id`` (the field report).

PAYERS = ("client", "beg", "subcontractor", "supplier", "warranty", "tbd")
CHANGE_DECISIONS = ("authorized", "rejected")
CHANGE_ROLES = ("Admin", "Owner", "Accountant", "SiteManager")


def _payer(value) -> str:
    if value not in PAYERS:
        raise HTTPException(status_code=422, detail={
            "error_code": "PAYER_INVALID", "message": "Кой плаща: " + ", ".join(PAYERS),
            "allowed": list(PAYERS)})
    return value


def change_status(draft: dict, offer: Optional[dict]) -> str:
    """FLOW-007 „нови желания; без цена; чакащи клиент; одобрени; разрешени; отказани“."""
    decision = (draft.get("change_decision") or {}).get("decision")
    if decision == "rejected" or draft.get("status") == "rejected":
        return "rejected"
    if decision == "authorized":
        return "authorized"
    if offer is not None:
        if offer.get("status") == "Accepted":
            return "approved"
        if offer.get("status") in ("Rejected", "Cancelled"):
            return "rejected"
        return "waiting_client"
    if draft.get("payer") in ("beg", "warranty", "subcontractor", "supplier"):
        return "new"          # not the client's — decided inside BEG, no client offer
    price = draft.get("final_user_accepted_price") or draft.get("ai_total_price_per_unit")
    return "new" if price else "no_price"


@router.get("/projects/{project_id}/changes")
@strip_money_for_non_finance   # RC90 WP-12 (R20-5M): prices only for the finance roles
async def list_project_changes(project_id: str, user: dict = Depends(require_m2)):
    """FLOW-007 screen „Промени по обекта“: every change of the project with who pays, its
    status and the offer / field report it is linked to."""
    from app.deps.auth import can_read_project
    tenant = _tenant(user)
    if not await tenant.projects.find_one({"id": project_id}, {"_id": 0, "id": 1}):
        raise HTTPException(status_code=404, detail="Project not found")
    if not await can_read_project(user, project_id):
        raise HTTPException(status_code=403, detail="Access denied")
    drafts = await tenant.extra_work_drafts.find({"project_id": project_id}, {"_id": 0}) \
        .sort("created_at", -1).to_list(1000)
    offer_ids = sorted({d["target_offer_id"] for d in drafts if d.get("target_offer_id")})
    offers = {o["id"]: o for o in await tenant.offers.find(
        {"id": {"$in": offer_ids}}, {"_id": 0, "id": 1, "offer_no": 1, "status": 1}).to_list(500)}
    rows, counts = [], {}
    for d in drafts:
        offer = offers.get(d.get("target_offer_id"))
        st = change_status(d, offer)
        counts[st] = counts.get(st, 0) + 1
        qty = float(d.get("qty") or 0)
        unit_price = d.get("final_user_accepted_price") or d.get("ai_total_price_per_unit")
        rows.append({
            "id": d["id"], "title": d.get("title"), "unit": d.get("unit"), "qty": qty,
            "work_date": d.get("work_date"), "payer": d.get("payer") or "tbd",
            "change_status": st, "draft_status": d.get("status"),
            "offer_id": d.get("target_offer_id"), "offer_no": (offer or {}).get("offer_no"),
            "offer_status": (offer or {}).get("status"),
            "source_report_id": d.get("source_report_id"),
            "decision": d.get("change_decision"),
            "unit_price": unit_price, "total_price": round(qty * float(unit_price), 2) if unit_price else None,
            "created_at": d.get("created_at"),
        })
    return {"project_id": project_id, "items": rows, "counts": counts,
            "payers": list(PAYERS), "unassigned_payer": sum(1 for r in rows if r["payer"] == "tbd")}


#: FLOW-003 „Interim Approval Receipt“: the carriers that come as a file (the third one, the
#: protected page, is the acceptance of the additional offer itself)
APPROVAL_FILE_METHODS = ("signed_pdf", "verified_email")


async def _written_approval(tenant: TenantData, draft: dict, body: dict) -> dict:
    """BOT4-32 (FLOW-007 „Писмено одобрение“): the client's written approval behind an
    authorised client change — the accepted additional offer the change is in, or a file
    (signed PDF / verified e-mail) of this tenant. Bound to the exact quantity and price.
    „По телефона“ is not one → 409, nothing written."""
    bound = {"qty": draft.get("qty"), "unit": draft.get("unit"),
             "unit_price": draft.get("final_user_accepted_price") or draft.get("ai_total_price_per_unit")}
    if draft.get("target_offer_id"):
        offer = await tenant.offers.find_one(
            {"id": draft["target_offer_id"]}, {"_id": 0, "id": 1, "status": 1, "version": 1})
        if offer and offer.get("status") == "Accepted":
            return {"method": "accepted_offer", "offer_id": offer["id"],
                    "offer_version": offer.get("version"), **bound}
    file_id = body.get("approval_file_id")
    if isinstance(file_id, str) and file_id.strip():
        from app.routes.offers import _check_evidence_file
        method = body.get("approval_method")
        if method not in APPROVAL_FILE_METHODS:
            raise HTTPException(status_code=422, detail={
                "error_code": "APPROVAL_METHOD_INVALID",
                "message": "Писменото одобрение е подписан документ или потвърден имейл",
                "allowed": list(APPROVAL_FILE_METHODS)})
        await _check_evidence_file(tenant, {"project_id": draft["project_id"]}, file_id.strip())
        return {"method": method, "file_id": file_id.strip(), **bound}
    raise HTTPException(status_code=409, detail={
        "error_code": "CLIENT_APPROVAL_REQUIRED",
        "message": "Клиентът плаща — нужно е писмено одобрение: приета допълнителна оферта или "
                   "подписан документ. Устно съгласие не е достатъчно"})


@router.patch("/extra-works/{draft_id}/change")
@strip_money_for_non_finance   # the approval keeps the price; the SiteManager sees no money (R20)
async def update_project_change(draft_id: str, body: dict, user: dict = Depends(require_m2),
                                idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """FLOW-007: set „Кой плаща“ and/or the decision (разрешено за изпълнение / отказано)
    with a reason; every change is kept in ``payer_history`` and a canonical AuditEvent.
    BOT4-33: Idempotency-Key required (R29) — the same request again changes nothing."""
    from app.permissions.money_input import MoneyWrite
    from app.services import project_lifecycle as lifecycle
    if user["role"] not in CHANGE_ROLES:
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    body = body if isinstance(body, dict) else {}
    tenant = _tenant(user)
    draft = await tenant.extra_work_drafts.find_one({"id": draft_id}, {"_id": 0})
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    await _require_own_project(user, draft["project_id"])
    reason = lifecycle.require_reason(body.get("reason"))
    mw = await MoneyWrite.begin(user, "extra_work.change", idempotency_key,
                                {**body, "draft_id": draft_id})
    if not mw.replay_id:
        async with mw:
            await _apply_change(mw, tenant, user, draft, body, reason)
            mw.result_id = draft_id
    # no prices in the answer: the SiteManager sets the payer but sees no money (R20)
    return await tenant.extra_work_drafts.find_one(
        {"id": draft_id}, {"_id": 0, "id": 1, "project_id": 1, "title": 1, "payer": 1,
                           "change_decision": 1, "payer_history": 1, "status": 1})


async def _apply_change(mw, tenant: TenantData, user: dict, draft: dict, body: dict,
                        reason: str) -> None:
    from app.services import project_lifecycle as lifecycle
    draft_id = draft["id"]
    now = datetime.now(timezone.utc).isoformat()
    upd: dict = {"updated_at": now}
    diff: dict = {}
    if "payer" in body:
        payer = _payer(body.get("payer"))
        if draft.get("target_offer_id") and payer != "client":
            raise HTTPException(status_code=409, detail={
                "error_code": "CHANGE_IN_CLIENT_OFFER",
                "message": "Редът вече е в оферта към клиента — платецът остава клиентът"})
        upd["payer"] = payer
        diff["payer"] = [draft.get("payer"), payer]
    if "decision" in body:
        decision = body.get("decision")
        if decision not in CHANGE_DECISIONS:
            raise HTTPException(status_code=422, detail={
                "error_code": "DECISION_INVALID", "message": "Решение: authorized или rejected"})
        if decision == "authorized" and (upd.get("payer") or draft.get("payer") or "tbd") == "tbd":
            raise HTTPException(status_code=409, detail={
                "error_code": "PAYER_REQUIRED",
                "message": "Преди да разрешите изпълнението, посочете кой плаща"})
        upd["change_decision"] = {"decision": decision, "reason": reason, "by": user["id"],
                                  "at": now}
        diff["decision"] = decision
    decided = upd.get("change_decision") or draft.get("change_decision") or {}
    if decided.get("decision") == "authorized" and not decided.get("approval") \
            and (upd.get("payer") or draft.get("payer")) == "client":
        # also when an authorised change is moved to the client afterwards
        upd["change_decision"] = {**decided, "approval": await _written_approval(tenant, draft, body)}
        diff["approval"] = upd["change_decision"]["approval"]
    if not diff:
        raise HTTPException(status_code=400, detail={
            "error_code": "NOTHING_TO_CHANGE", "message": "Посочете платец или решение"})
    entry_id = mw.new_id("history")          # one entry per key, also after an interrupted try
    await tenant.extra_work_drafts.update_one(
        {"id": draft_id, "payer_history.id": {"$ne": entry_id}},
        {"$set": upd, "$push": {"payer_history": {"id": entry_id, **diff, "reason": reason,
                                                  "by": user["id"], "at": now}}})
    await mw.step("audit", lambda: lifecycle.audit(
        None, user, action="extra_work.change_updated", entity_type="extra_work_draft",
        entity_id=draft_id, reason=reason, diff=diff, key=mw.key, source_flow="FLOW-007"))
