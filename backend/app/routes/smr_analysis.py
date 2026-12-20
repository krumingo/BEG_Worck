"""
Routes - SMR Analysis (Анализ на СМР).
Full cost analysis with materials, labor, logistics, markup, risk.
"""
from fastapi import APIRouter, Depends, HTTPException
from typing import Optional, List
from datetime import datetime, timezone
from pydantic import BaseModel
import uuid
import copy
import os

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import (require_finance_read, require_money_write,
                                         strip_money_for_non_finance)
from app.deps.modules import require_m2
from app.services.ai_proposal import rule_based_proposal, get_ai_proposal

router = APIRouter(tags=["SMR Analysis"])


# ── Pydantic Models ────────────────────────────────────────────────

class AnalysisCreate(BaseModel):
    project_id: str
    name: str
    created_from: Optional[str] = None
    created_from_type: Optional[str] = None  # missing_smr | offer


class AnalysisUpdate(BaseModel):
    name: Optional[str] = None


class LineCreate(BaseModel):
    smr_type: str
    smr_subtype: Optional[str] = None
    unit: str = "m2"
    qty: float = 1
    materials: Optional[list] = None
    labor_price_per_unit: float = 0
    logistics_pct: float = 10
    markup_pct: float = 15
    risk_pct: float = 5


class LineUpdate(BaseModel):
    smr_type: Optional[str] = None
    smr_subtype: Optional[str] = None
    unit: Optional[str] = None
    qty: Optional[float] = None
    materials: Optional[list] = None
    labor_price_per_unit: Optional[float] = None
    logistics_pct: Optional[float] = None
    markup_pct: Optional[float] = None
    risk_pct: Optional[float] = None


class AISuggestRequest(BaseModel):
    line_id: str
    city: Optional[str] = None


# ── Calculation Logic ──────────────────────────────────────────────

def calc_material_cost(materials: list) -> float:
    """Σ(unit_price × qty_per_unit × (1 + waste%) × (1 + logistics%))"""
    total = 0
    for m in (materials or []):
        up = m.get("unit_price", 0) or 0
        qpu = m.get("qty_per_unit", 0) or 0
        waste = m.get("waste_pct", 0) or 0
        raw = up * qpu * (1 + waste / 100)
        total += raw
    return round(total, 4)


def calc_line(line: dict) -> dict:
    """Recalculate all derived fields for a single line."""
    materials = line.get("materials", [])
    qty = line.get("qty", 1) or 1
    logistics_pct = line.get("logistics_pct", 10) or 0
    markup_pct = line.get("markup_pct", 15) or 0
    risk_pct = line.get("risk_pct", 5) or 0
    labor = line.get("labor_price_per_unit", 0) or 0

    mat_raw = calc_material_cost(materials)
    mat_with_logistics = round(mat_raw * (1 + logistics_pct / 100), 4)

    total_cost = round(mat_with_logistics + labor, 4)
    final_price = round(total_cost * (1 + markup_pct / 100) * (1 + risk_pct / 100), 2)
    final_total = round(final_price * qty, 2)

    line["material_cost_per_unit"] = round(mat_raw, 2)
    line["total_cost_per_unit"] = round(total_cost, 2)
    line["final_price_per_unit"] = final_price
    line["final_total"] = final_total
    return line


def calc_totals(lines: list) -> dict:
    """Compute analysis-level totals from all ACTIVE lines."""
    material_total = 0
    labor_total = 0
    logistics_total = 0
    cost_total = 0
    markup_total = 0
    risk_total = 0
    grand_total = 0

    for ln in lines:
        if not ln.get("is_active", True):
            continue
        qty = ln.get("qty", 1) or 1
        mat_raw = ln.get("material_cost_per_unit", 0) or 0
        labor = ln.get("labor_price_per_unit", 0) or 0
        logistics_pct = ln.get("logistics_pct", 10) or 0
        markup_pct = ln.get("markup_pct", 15) or 0
        risk_pct = ln.get("risk_pct", 5) or 0

        mat_total_line = mat_raw * qty
        lab_total_line = labor * qty
        logistics_line = mat_raw * (logistics_pct / 100) * qty
        cost_line = (mat_raw * (1 + logistics_pct / 100) + labor) * qty
        cost_with_markup = cost_line * (1 + markup_pct / 100)
        cost_full = cost_with_markup * (1 + risk_pct / 100)

        material_total += mat_total_line
        labor_total += lab_total_line
        logistics_total += logistics_line
        cost_total += cost_line
        markup_total += cost_with_markup - cost_line
        risk_total += cost_full - cost_with_markup
        grand_total += cost_full

    return {
        "material_total": round(material_total, 2),
        "labor_total": round(labor_total, 2),
        "logistics_total": round(logistics_total, 2),
        "cost_total": round(cost_total, 2),
        "markup_total": round(markup_total, 2),
        "risk_total": round(risk_total, 2),
        "grand_total": round(grand_total, 2),
    }


# ── AuditEvent (FIX-AUD-02) ────────────────────────────────────────
# CLAUDE.md §2.8 / §14 and FLOW-040: every write here records one canonical W0-04
# AuditEvent (hash-chained ``audit_events``) through ``record_event``, written only AFTER
# the business write, so a refused or invalid request leaves no event. The analysis is the
# FLOW-023 price analysis: drafting is R2; approval, lock and the offer made from it are R1
# (exact-version approvals and offers, FLOW-040 §6). Diffs name lines and totals, not people.
SOURCE_FLOW = "FLOW-023"


async def _audit(user: dict, action: str, analysis: dict, diff: dict, *,
                 critical: bool = False, channel: str = "api") -> None:
    from app.audit.envelope import (ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS,
                                    RETENTION_R2_PROJECT_OPERATIONAL, build_event)
    from app.audit.store import record_event
    version = analysis.get("version")
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action=action, source_flow=SOURCE_FLOW,
        retention_class=RETENTION_R1_CRITICAL_BUSINESS if critical else RETENTION_R2_PROJECT_OPERATIONAL,
        entity_type="smr_analysis", entity_id=analysis["id"],
        entity_version=str(version) if version is not None else None,
        scope_type="project", scope_id=analysis.get("project_id"),
        structured_diff=diff, effective_role_assignments=[user.get("role") or ""],
        source_channel=channel))


def _grand(doc: dict) -> float:
    return (doc.get("totals") or {}).get("grand_total", 0)


def _line_ref(line: dict) -> dict:
    return {k: line.get(k) for k in ("line_id", "smr_type", "unit", "qty", "is_active",
                                     "labor_price_per_unit", "final_total")}


def _created_diff(analysis: dict) -> dict:
    return {"after": {"name": analysis["name"], "version": analysis["version"],
                      "status": analysis["status"], "line_count": len(analysis.get("lines") or []),
                      "grand_total": _grand(analysis),
                      "created_from": analysis.get("created_from"),
                      "created_from_type": analysis.get("created_from_type")}}


# ── CRUD ───────────────────────────────────────────────────────────

@router.post("/smr-analyses", status_code=201)
async def create_analysis(data: AnalysisCreate, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    project = await tenant.projects.find_one({"id": data.project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Auto-increment version within project
    last = await tenant.smr_analyses.find_one(
        {"org_id": user["org_id"], "project_id": data.project_id},
        {"_id": 0, "version": 1},
        sort=[("version", -1)],
    )
    version = (last["version"] + 1) if last else 1

    now = datetime.now(timezone.utc).isoformat()
    analysis = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": data.project_id,
        "project_name": project.get("name", ""),
        "name": data.name,
        "version": version,
        "status": "draft",
        "lines": [],
        "totals": calc_totals([]),
        "created_from": data.created_from,
        "created_from_type": data.created_from_type,
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
        "created_by_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip(),
        "approved_by": None,
        "approved_at": None,
    }

    # Pre-populate lines from source
    if data.created_from and data.created_from_type == "missing_smr":
        src = await tenant.missing_smr.find_one({"id": data.created_from, "org_id": user["org_id"]}, {"_id": 0})
        if src:
            line = {
                "line_id": str(uuid.uuid4()),
                "smr_type": src.get("smr_type") or src.get("activity_type") or "",
                "smr_subtype": src.get("activity_subtype") or "",
                "unit": src.get("unit", "m2"),
                "qty": src.get("qty", 1),
                "materials": [],
                "material_cost_per_unit": 0,
                "labor_price_per_unit": 0,
                "logistics_pct": 10,
                "markup_pct": 15,
                "risk_pct": 5,
                "total_cost_per_unit": 0,
                "final_price_per_unit": 0,
                "final_total": 0,
            }
            analysis["lines"] = [calc_line(line)]
            analysis["totals"] = calc_totals(analysis["lines"])

    await tenant.smr_analyses.insert_one(analysis)
    await _audit(user, "smr_analysis.created", analysis, _created_diff(analysis))
    return {k: v for k, v in analysis.items() if k != "_id"}


@router.get("/smr-analyses")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def list_analyses(
    project_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    user: dict = Depends(require_m2),
):
    from app.utils.pagination import paginate_query
    query = {"org_id": user["org_id"]}
    if project_id:
        query["project_id"] = project_id
    if status:
        query["status"] = status
    tenant = _tenant(user)
    return await paginate_query(tenant.smr_analyses, query, page, page_size, "created_at", -1)


@router.get("/smr-analyses/{analysis_id}")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def get_analysis(analysis_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return doc


@router.put("/smr-analyses/{analysis_id}")
async def update_analysis(analysis_id: str, data: AnalysisUpdate, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] == "locked":
        raise HTTPException(status_code=400, detail="Analysis is locked")
    update = {}
    if data.name is not None:
        update["name"] = data.name
    update["updated_at"] = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one({"id": analysis_id}, {"$set": update})
    changed = [k for k in update if k != "updated_at"]
    if changed:
        await _audit(user, "smr_analysis.updated", doc, {
            "before": {k: doc.get(k) for k in changed}, "after": {k: update[k] for k in changed}})
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


# ── Line Management ────────────────────────────────────────────────

@router.post("/smr-analyses/{analysis_id}/lines")
async def add_line(analysis_id: str, data: LineCreate, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] == "locked":
        raise HTTPException(status_code=400, detail="Analysis is locked")

    line = {
        "line_id": str(uuid.uuid4()),
        "smr_type": data.smr_type,
        "smr_subtype": data.smr_subtype or "",
        "unit": data.unit,
        "qty": data.qty,
        "materials": data.materials or [],
        "material_cost_per_unit": 0,
        "labor_price_per_unit": data.labor_price_per_unit,
        "logistics_pct": data.logistics_pct,
        "markup_pct": data.markup_pct,
        "risk_pct": data.risk_pct,
        "total_cost_per_unit": 0,
        "final_price_per_unit": 0,
        "final_total": 0,
    }
    line = calc_line(line)
    lines = doc.get("lines", []) + [line]
    totals = calc_totals(lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"lines": lines, "totals": totals, "updated_at": now}},
    )
    await _audit(user, "smr_analysis.line_added", doc, {
        "before": {"grand_total": _grand(doc)},
        "after": {"line": _line_ref(line), "grand_total": totals["grand_total"]}})
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


@router.put("/smr-analyses/{analysis_id}/lines/{line_id}")
async def update_line(analysis_id: str, line_id: str, data: LineUpdate, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] == "locked":
        raise HTTPException(status_code=400, detail="Analysis is locked")

    lines = doc.get("lines", [])
    found = False
    changes = {k: v for k, v in data.model_dump().items() if v is not None}
    before_line: dict = {}
    for ln in lines:
        if ln["line_id"] == line_id:
            before_line = {k: copy.deepcopy(ln.get(k)) for k in changes}
            for k, v in data.model_dump().items():
                if v is not None:
                    ln[k] = v
            calc_line(ln)
            found = True
            break
    if not found:
        raise HTTPException(status_code=404, detail="Line not found")

    grand_before = _grand(doc)
    totals = calc_totals(lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"lines": lines, "totals": totals, "updated_at": now}},
    )
    await _audit(user, "smr_analysis.line_updated", doc, {
        "before": {"line_id": line_id, **before_line, "grand_total": grand_before},
        "after": {"line_id": line_id, **changes, "grand_total": totals["grand_total"]}})
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


@router.delete("/smr-analyses/{analysis_id}/lines/{line_id}")
async def delete_line(analysis_id: str, line_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] == "locked":
        raise HTTPException(status_code=400, detail="Analysis is locked")

    lines = [ln for ln in doc.get("lines", []) if ln["line_id"] != line_id]
    if len(lines) == len(doc.get("lines", [])):
        raise HTTPException(status_code=404, detail="Line not found")
    removed = next(ln for ln in doc.get("lines", []) if ln["line_id"] == line_id)

    totals = calc_totals(lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"lines": lines, "totals": totals, "updated_at": now}},
    )
    await _audit(user, "smr_analysis.line_deleted", doc, {
        "before": {"line": _line_ref(removed), "grand_total": _grand(doc)},
        "after": {"grand_total": totals["grand_total"]}})
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


# ── Recalculate ────────────────────────────────────────────────────

@router.post("/smr-analyses/{analysis_id}/recalculate")
async def recalculate(
    analysis_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.smr_analysis_recalculation.execute", module="M2", resource_type="smr_analysis_recalculation")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")

    grand_before = _grand(doc)
    lines = doc.get("lines", [])
    for ln in lines:
        calc_line(ln)
    totals = calc_totals(lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"lines": lines, "totals": totals, "updated_at": now}},
    )
    await _audit(user, "smr_analysis.recalculated", doc, {
        "before": {"grand_total": grand_before},
        "after": {"grand_total": totals["grand_total"], "line_count": len(lines)}})
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


# ── AI Suggest ─────────────────────────────────────────────────────

@router.post("/smr-analyses/{analysis_id}/ai-suggest")
async def ai_suggest(analysis_id: str, data: AISuggestRequest, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] == "locked":
        raise HTTPException(status_code=400, detail="Analysis is locked")

    lines = doc.get("lines", [])
    target = None
    for ln in lines:
        if ln["line_id"] == data.line_id:
            target = ln
            break
    if not target:
        raise HTTPException(status_code=404, detail="Line not found")

    title = target["smr_type"]
    unit = target.get("unit", "m2")
    qty = target.get("qty", 1)

    proposal = await get_ai_proposal(title, unit, qty, data.city, user["org_id"])

    # Map AI materials to analysis format
    ai_materials = []
    for mat in proposal.get("materials", []):
        ai_materials.append({
            "name": mat.get("name", ""),
            "unit": mat.get("unit", ""),
            "qty_per_unit": mat.get("qty_per_unit") or mat.get("estimated_qty", 0) / max(qty, 1) if mat.get("estimated_qty") else 0,
            "unit_price": 0,
            "waste_pct": 5,
            "source": "ai",
        })

    target["materials"] = ai_materials
    target["labor_price_per_unit"] = proposal["pricing"]["labor_price_per_unit"]
    # Set material unit prices from AI total
    if ai_materials:
        mat_per_unit = proposal["pricing"]["material_price_per_unit"]
        # Distribute across materials proportionally
        for m in ai_materials:
            if m["qty_per_unit"] > 0:
                m["unit_price"] = round(mat_per_unit / len(ai_materials), 2)

    grand_before = _grand(doc)
    calc_line(target)
    totals = calc_totals(lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"lines": lines, "totals": totals, "updated_at": now}},
    )
    await _audit(user, "smr_analysis.ai_suggestion_applied", doc, {
        "before": {"grand_total": grand_before},
        "after": {"line_id": data.line_id, "materials_count": len(ai_materials),
                  "labor_price_per_unit": target["labor_price_per_unit"],
                  "fallback": bool(proposal.get("fallback_reason")),
                  "grand_total": totals["grand_total"]}}, channel="ai_suggest")
    updated = await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})
    return {"analysis": updated, "proposal": proposal}


# ── Approve / Lock ─────────────────────────────────────────────────

@router.post("/smr-analyses/{analysis_id}/approve")
async def approve_analysis(analysis_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] not in ["draft"]:
        raise HTTPException(status_code=400, detail="Only draft analyses can be approved")

    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {
            "status": "approved",
            "approved_by": user["id"],
            "approved_by_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip(),
            "approved_at": now,
            "updated_at": now,
        }},
    )
    await _audit(user, "smr_analysis.approved", doc, {
        "before": {"status": doc["status"]},
        "after": {"status": "approved", "grand_total": _grand(doc)}}, critical=True)
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


@router.post("/smr-analyses/{analysis_id}/lock")
async def lock_analysis(analysis_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] not in ["draft", "approved"]:
        raise HTTPException(status_code=400, detail="Cannot lock from current status")

    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"status": "locked", "updated_at": now}},
    )
    await _audit(user, "smr_analysis.locked", doc, {
        "before": {"status": doc["status"]},
        "after": {"status": "locked", "grand_total": _grand(doc)}}, critical=True)
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


# ── Snapshot (version+1 copy) ──────────────────────────────────────

@router.post("/smr-analyses/{analysis_id}/snapshot")
async def snapshot_analysis(analysis_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")

    last = await tenant.smr_analyses.find_one(
        {"org_id": user["org_id"], "project_id": doc["project_id"]},
        {"_id": 0, "version": 1},
        sort=[("version", -1)],
    )
    new_version = (last["version"] + 1) if last else 1

    now = datetime.now(timezone.utc).isoformat()
    new_doc = copy.deepcopy(doc)
    new_doc["id"] = str(uuid.uuid4())
    # W0-03E-A2B: the copy's owner is the session tenant, stamped explicitly.
    new_doc["org_id"] = user["org_id"]
    new_doc["version"] = new_version
    new_doc["status"] = "draft"
    new_doc["name"] = f"{doc['name']} (v{new_version})"
    new_doc["created_at"] = now
    new_doc["updated_at"] = now
    new_doc["created_by"] = user["id"]
    new_doc["approved_by"] = None
    new_doc["approved_at"] = None
    # Give new line_ids
    for ln in new_doc.get("lines", []):
        ln["line_id"] = str(uuid.uuid4())

    await tenant.smr_analyses.insert_one(new_doc)
    await _audit(user, "smr_analysis.snapshot_created", new_doc, {"after": {
        "snapshot_of": analysis_id, "snapshot_of_version": doc.get("version"),
        "version": new_version, "status": "draft",
        "line_count": len(new_doc.get("lines") or []), "grand_total": _grand(new_doc)}})
    return {k: v for k, v in new_doc.items() if k != "_id"}


# ── Compare Versions ───────────────────────────────────────────────

@router.get("/smr-analyses/{analysis_id}/compare/{version}")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def compare_versions(analysis_id: str, version: int, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    current = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]}, {"_id": 0})
    if not current:
        raise HTTPException(status_code=404, detail="Analysis not found")

    other = await tenant.smr_analyses.find_one(
        {"org_id": user["org_id"], "project_id": current["project_id"], "version": version},
        {"_id": 0},
    )
    if not other:
        raise HTTPException(status_code=404, detail=f"Version {version} not found")

    return {
        "current": current,
        "compare": other,
        "diff": {
            "grand_total_diff": round(
                (current.get("totals", {}).get("grand_total", 0) or 0)
                - (other.get("totals", {}).get("grand_total", 0) or 0), 2
            ),
            "lines_current": len(current.get("lines", [])),
            "lines_compare": len(other.get("lines", [])),
        },
    }


# ── To Offer Bridge ───────────────────────────────────────────────

@router.post("/smr-analyses/{analysis_id}/to-offer")
async def to_offer(analysis_id: str,
                   _r67: dict = Depends(require_money_write(
                       "offers.offer_from_smr_analysis.create", module="M2", resource_type="offer")),  # OFF-02 R67: Owner/Admin/Accountant only
                   user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")

    project = await tenant.projects.find_one(
        {"id": doc["project_id"], "org_id": user["org_id"]},
        {"_id": 0, "code": 1, "name": 1},
    )
    last_offer = await tenant.offers.find_one(
        {"org_id": user["org_id"]}, {"_id": 0, "offer_no": 1}, sort=[("created_at", -1)]
    )
    num = 1
    if last_offer and last_offer.get("offer_no"):
        try:
            num = int(last_offer["offer_no"].split("-")[1]) + 1
        except Exception:
            pass
    offer_no = f"OFF-{num:04d}"

    now = datetime.now(timezone.utc).isoformat()
    offer_lines = []
    for i, ln in enumerate(doc.get("lines", [])):
        offer_lines.append({
            "id": str(uuid.uuid4()),
            "activity_code": None,
            "activity_name": ln.get("smr_type", ""),
            "unit": ln.get("unit", "m2"),
            "qty": ln.get("qty", 1),
            "material_unit_cost": ln.get("material_cost_per_unit", 0),
            "labor_unit_cost": ln.get("labor_price_per_unit", 0),
            "labor_hours_per_unit": None,
            "line_material_cost": round((ln.get("material_cost_per_unit", 0) or 0) * (ln.get("qty", 1) or 1), 2),
            "line_labor_cost": round((ln.get("labor_price_per_unit", 0) or 0) * (ln.get("qty", 1) or 1), 2),
            "line_total": ln.get("final_total", 0),
            "note": f"Markup {ln.get('markup_pct', 15)}%, Risk {ln.get('risk_pct', 5)}%",
            "sort_order": i,
            "activity_type": ln.get("smr_type", "Общо"),
            "activity_subtype": ln.get("smr_subtype", ""),
        })

    subtotal = sum(l["line_total"] for l in offer_lines)
    vat = round(subtotal * 0.2, 2)

    offer = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": doc["project_id"],
        "offer_no": offer_no,
        "title": f"От анализ: {doc['name']}",
        "offer_type": "smr_analysis",
        "status": "Draft",
        "version": 1,
        "parent_offer_id": None,
        "currency": "EUR",
        "vat_percent": 20.0,
        "lines": offer_lines,
        "notes": f"Генерирана от Анализ на СМР v{doc['version']}",
        "subtotal": round(subtotal, 2),
        "vat_amount": vat,
        "total": round(subtotal + vat, 2),
        "created_at": now,
        "updated_at": now,
        "sent_at": None,
        "accepted_at": None,
        "source_analysis_id": analysis_id,
    }
    await tenant.offers.insert_one(offer)
    await _audit(user, "smr_analysis.offer_created", doc, {"after": {
        "offer_id": offer["id"], "offer_no": offer_no, "offer_status": "Draft",
        "line_count": len(offer_lines), "subtotal": offer["subtotal"], "total": offer["total"]}},
        critical=True)

    return {"ok": True, "offer_id": offer["id"], "offer_no": offer_no}


# ═══════════════════════════════════════════════════════════════════
# KSS EXTENSIONS: Excel Import/Export, Toggle, Bulk, Diff
# ═══════════════════════════════════════════════════════════════════

from fastapi import UploadFile, File, Form
from fastapi.responses import Response
from app.services.excel_import import import_kss_from_excel, export_kss_to_excel
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)


class BulkUpdateRequest(BaseModel):
    action: str  # adjust_price | adjust_qty | toggle
    filter: Optional[dict] = None
    adjustment: Optional[dict] = None
    active: Optional[bool] = None


# ── Import Excel ───────────────────────────────────────────────────

@router.post("/smr-analyses/import-excel", status_code=201)
async def import_excel(
    file: UploadFile = File(...),
    project_id: str = Form(...),
    name: str = Form(""),
    user: dict = Depends(require_m2),
):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner", "SiteManager"]:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    content = await file.read()
    result = await import_kss_from_excel(content, user["org_id"], project_id, user["id"], project.get("name", ""))

    if not result["lines"]:
        raise HTTPException(status_code=400, detail="No valid lines found in Excel file")

    # Recalculate lines
    for ln in result["lines"]:
        calc_line(ln)

    now = datetime.now(timezone.utc).isoformat()
    last = await tenant.smr_analyses.find_one(
        {"org_id": user["org_id"], "project_id": project_id},
        {"_id": 0, "version": 1}, sort=[("version", -1)],
    )
    version = (last["version"] + 1) if last else 1

    analysis = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": project_id,
        "project_name": project.get("name", ""),
        "name": name or f"КСС Import - {file.filename}",
        "version": version,
        "status": "draft",
        "analysis_type": "kss",
        "is_kss": True,
        "imported_from": "excel",
        "import_filename": file.filename,
        "lines": result["lines"],
        "totals": calc_totals(result["lines"]),
        "created_from": None,
        "created_from_type": None,
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
        "created_by_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip(),
        "approved_by": None,
        "approved_at": None,
    }
    await tenant.smr_analyses.insert_one(analysis)
    await _audit(user, "smr_analysis.imported", analysis, {"after": {
        **_created_diff(analysis)["after"], "imported_from": "excel",
        "skipped": result["skipped_count"]}}, channel="excel_import")

    # W0-03: the spreadsheet carried activity and unit names as free text.
    # Offer them for mapping; the import above is unaffected either way.
    from app.master_data.intake_hooks import observe_excel_kss_lines
    await observe_excel_kss_lines(user, result["lines"],
                                  source_ref="smr-analysis:%s" % analysis["id"])

    return {
        "analysis_id": analysis["id"],
        "lines_imported": result["lines_count"],
        "skipped": result["skipped_count"],
        "warnings": result["warnings"],
    }


# ── Export Excel ───────────────────────────────────────────────────

@router.get("/smr-analyses/{analysis_id}/export-excel")
async def export_excel(
    analysis_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.smr_analysis.export", module="M2", resource_type="smr_analysis")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")

    xlsx_bytes = export_kss_to_excel(doc)
    safe_name = "".join(c if c.isascii() and c.isalnum() or c in "-_." else "_" for c in doc.get("name", "export"))
    filename = f"KSS_{safe_name}.xlsx"

    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ── Toggle Line Active/Inactive ────────────────────────────────────

@router.put("/smr-analyses/{analysis_id}/lines/{line_id}/toggle")
async def toggle_line(analysis_id: str, line_id: str, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] == "locked":
        raise HTTPException(status_code=400, detail="Analysis is locked")

    lines = doc.get("lines", [])
    found = False
    for ln in lines:
        if ln["line_id"] == line_id:
            was_active = ln.get("is_active", True)
            ln["is_active"] = not was_active
            found = True
            break
    if not found:
        raise HTTPException(status_code=404, detail="Line not found")

    totals = calc_totals(lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"lines": lines, "totals": totals, "updated_at": now}},
    )
    await _audit(user, "smr_analysis.line_toggled", doc, {
        "before": {"line_id": line_id, "is_active": was_active, "grand_total": _grand(doc)},
        "after": {"line_id": line_id, "is_active": not was_active,
                  "grand_total": totals["grand_total"]}})
    return await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})


# ── Bulk Update ────────────────────────────────────────────────────

@router.put("/smr-analyses/{analysis_id}/bulk-update")
async def bulk_update(analysis_id: str, data: BulkUpdateRequest, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    doc = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]})
    if not doc:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if doc["status"] == "locked":
        raise HTTPException(status_code=400, detail="Analysis is locked")

    lines = doc.get("lines", [])
    filt = data.filter or {}
    smr_filter = filt.get("smr_type", "").lower() if filt.get("smr_type") else None
    affected = 0

    for ln in lines:
        # Apply filter
        if smr_filter and smr_filter not in (ln.get("smr_type") or "").lower():
            continue

        if data.action == "toggle":
            ln["is_active"] = data.active if data.active is not None else not ln.get("is_active", True)
            affected += 1

        elif data.action == "adjust_price" and data.adjustment:
            adj = data.adjustment
            if "markup_pct" in adj:
                val = str(adj["markup_pct"])
                if val.startswith("+"):
                    ln["markup_pct"] = (ln.get("markup_pct") or 0) + float(val[1:])
                elif val.startswith("-"):
                    ln["markup_pct"] = max((ln.get("markup_pct") or 0) - float(val[1:]), 0)
                else:
                    ln["markup_pct"] = float(val)
            if "labor_price_per_unit" in adj:
                val = str(adj["labor_price_per_unit"])
                if val.startswith("*"):
                    ln["labor_price_per_unit"] = round((ln.get("labor_price_per_unit") or 0) * float(val[1:]), 2)
                else:
                    ln["labor_price_per_unit"] = float(val)
            calc_line(ln)
            affected += 1

        elif data.action == "adjust_qty" and data.adjustment:
            adj = data.adjustment
            val = str(adj.get("qty", "1"))
            if val.startswith("*"):
                ln["qty"] = round((ln.get("qty") or 1) * float(val[1:]), 2)
            elif val.startswith("+"):
                ln["qty"] = round((ln.get("qty") or 1) + float(val[1:]), 2)
            else:
                ln["qty"] = float(val)
            calc_line(ln)
            affected += 1

    totals = calc_totals(lines)
    now = datetime.now(timezone.utc).isoformat()
    await tenant.smr_analyses.update_one(
        {"id": analysis_id},
        {"$set": {"lines": lines, "totals": totals, "updated_at": now}},
    )
    await _audit(user, "smr_analysis.bulk_updated", doc, {
        "before": {"grand_total": _grand(doc)},
        "after": {"action": data.action, "filter": data.filter, "adjustment": data.adjustment,
                  "active": data.active, "affected": affected,
                  "grand_total": totals["grand_total"]}})
    updated = await tenant.smr_analyses.find_one({"id": analysis_id}, {"_id": 0})
    return {"ok": True, "affected": affected, "analysis": updated}


# ── Extended Diff ──────────────────────────────────────────────────

@router.get("/smr-analyses/{analysis_id}/diff/{version}")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def diff_versions(analysis_id: str, version: int, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    current = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": user["org_id"]}, {"_id": 0})
    if not current:
        raise HTTPException(status_code=404, detail="Analysis not found")

    other = await tenant.smr_analyses.find_one(
        {"org_id": user["org_id"], "project_id": current["project_id"], "version": version},
        {"_id": 0},
    )
    if not other:
        raise HTTPException(status_code=404, detail=f"Version {version} not found")

    # Build line maps by smr_type for comparison
    cur_lines = {ln.get("smr_type", ""): ln for ln in current.get("lines", [])}
    oth_lines = {ln.get("smr_type", ""): ln for ln in other.get("lines", [])}

    added = []
    removed = []
    changed = []

    for key, ln in cur_lines.items():
        if key not in oth_lines:
            added.append({"smr_type": key, "qty": ln.get("qty"), "final_total": ln.get("final_total")})
        else:
            oln = oth_lines[key]
            diffs = []
            for field in ["qty", "labor_price_per_unit", "material_cost_per_unit", "markup_pct", "risk_pct", "final_total"]:
                ov = oln.get(field, 0) or 0
                nv = ln.get(field, 0) or 0
                if abs(ov - nv) > 0.01:
                    diffs.append({"field": field, "old": ov, "new": nv})
            if diffs:
                changed.append({"smr_type": key, "changes": diffs})

    for key in oth_lines:
        if key not in cur_lines:
            oln = oth_lines[key]
            removed.append({"smr_type": key, "qty": oln.get("qty"), "final_total": oln.get("final_total")})

    old_total = other.get("totals", {}).get("grand_total", 0)
    new_total = current.get("totals", {}).get("grand_total", 0)
    change_pct = round((new_total - old_total) / old_total * 100, 1) if old_total > 0 else 0

    return {
        "added_lines": added,
        "removed_lines": removed,
        "changed_lines": changed,
        "total_diff": {
            "old_total": old_total,
            "new_total": new_total,
            "change_amount": round(new_total - old_total, 2),
            "change_pct": change_pct,
        },
    }


# ── Create KSS from Offer ─────────────────────────────────────────

@router.post("/smr-analyses/from-offer/{offer_id}", status_code=201)
async def create_from_offer(
    offer_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.smr_analysis_from_offer.execute", module="M2", resource_type="smr_analysis_from_offer")),  # SEC-02 (R20-2): before any read
    user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    offer = await tenant.offers.find_one({"id": offer_id, "org_id": user["org_id"]}, {"_id": 0})
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")

    project_id = offer["project_id"]
    project = await tenant.projects.find_one({"id": project_id, "org_id": user["org_id"]}, {"_id": 0, "name": 1})

    now = datetime.now(timezone.utc).isoformat()
    last = await tenant.smr_analyses.find_one(
        {"org_id": user["org_id"], "project_id": project_id},
        {"_id": 0, "version": 1}, sort=[("version", -1)],
    )
    version = (last["version"] + 1) if last else 1

    lines = []
    for i, oln in enumerate(offer.get("lines", [])):
        mat = oln.get("material_unit_cost", 0) or 0
        lab = oln.get("labor_unit_cost", 0) or 0
        qty = oln.get("qty", 1) or 1
        total_per = round(mat + lab, 2)
        line = {
            "line_id": str(uuid.uuid4()),
            "smr_type": oln.get("activity_name", ""),
            "smr_subtype": oln.get("activity_subtype", ""),
            "unit": oln.get("unit", "m2"),
            "qty": qty,
            "materials": [],
            "material_cost_per_unit": mat,
            "labor_price_per_unit": lab,
            "logistics_pct": 0,
            "markup_pct": 0,
            "risk_pct": 0,
            "total_cost_per_unit": total_per,
            "final_price_per_unit": total_per,
            "final_total": round(total_per * qty, 2),
            "is_active": True,
            "original_qty": qty,
            "original_price": total_per,
            "line_order": i,
        }
        lines.append(line)

    analysis = {
        "id": str(uuid.uuid4()),
        "org_id": user["org_id"],
        "project_id": project_id,
        "project_name": project.get("name", "") if project else "",
        "name": f"КСС от {offer.get('offer_no', offer_id[:8])}",
        "version": version,
        "status": "draft",
        "analysis_type": "kss",
        "is_kss": True,
        "imported_from": "offer",
        "lines": lines,
        "totals": calc_totals(lines),
        "created_from": offer_id,
        "created_from_type": "offer",
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
        "created_by_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip(),
        "approved_by": None,
        "approved_at": None,
    }
    await tenant.smr_analyses.insert_one(analysis)
    await _audit(user, "smr_analysis.created_from_offer", analysis, _created_diff(analysis))
    return {k: v for k, v in analysis.items() if k != "_id"}


# ── AI Material/Labor Breakdown ──

@router.post("/smr-analyses/{analysis_id}/ai-breakdown")
async def ai_breakdown(analysis_id: str, user: dict = Depends(get_current_user)):
    """AI breakdown of mixed-price lines into material + labor components."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    analysis = await tenant.smr_analyses.find_one({"id": analysis_id, "org_id": org_id}, {"_id": 0})
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")

    lines = analysis.get("lines", [])
    if not lines:
        return {"processed": 0, "message": "No lines to process"}

    # RC90 WP-09 (from SEC-03 FG-518): AI availability is decided BEFORE the cache —
    # with AI off for the firm or no key/model, earlier AI results are not applied
    # either; the manual split below is used.
    from app.services.ai import provider as ai_provider
    try:
        await ai_provider.require_ai(org_id)
        ai_unavailable = None
    except ai_provider.AINotConfigured as exc:
        ai_unavailable = exc

    # Check for cached results
    cache_key = f"ai_breakdown_{analysis_id}"
    # W0-03E-A2B: the cache is tenant-owned. An analysis id is not unique across
    # tenants, so a key-only lookup could return another tenant's AI results.
    cached = (await tenant.ai_cache.find_one({"key": cache_key, "org_id": org_id})
              if ai_unavailable is None else None)
    if cached and cached.get("results"):
        # Apply cached results
        for result in cached["results"]:
            for ln in lines:
                if ln.get("line_id") == result.get("line_id") and not ln.get("manual_override"):
                    ln["material_cena_per_unit"] = result.get("material_cena", 0)
                    ln["trud_cena_per_unit"] = result.get("trud_cena", 0)
                    ln["ai_uverenost"] = result.get("uverenost", 0)
                    ln["ai_beleshka"] = result.get("beleshka", "")
                    ln["ai_processed_at"] = cached.get("created_at")
        await tenant.smr_analyses.update_one({"id": analysis_id}, {"$set": {"lines": lines}})
        await _audit(user, "smr_analysis.ai_breakdown_applied", analysis, {"after": {
            "source": "cache", "processed": len(cached["results"])}}, channel="ai_breakdown")
        return {"processed": len(cached["results"]), "source": "cache"}

    # Build prompt for AI
    lines_for_ai = []
    for ln in lines:
        if ln.get("manual_override"):
            continue
        ed_cena = ln.get("unit_price", 0) or ln.get("total_per_unit", 0) or 0
        if ed_cena <= 0:
            continue
        lines_for_ai.append({
            "line_id": ln.get("line_id"),
            "opisanie": ln.get("smr_type", ""),
            "edinica": ln.get("unit", ""),
            "ed_cena": ed_cena,
        })

    if not lines_for_ai:
        return {"processed": 0, "message": "No lines need breakdown"}

    # Call AI (RC90 WP-09 / Р76: Anthropic directly through app/services/ai/provider.py;
    # the firm's key, model and switch in the settings)
    try:
        if ai_unavailable is not None:
            raise ai_unavailable
        prompt = f"""Дадени са СМР редове от строителна оферта. За всеки ред предложи разбивка на единичната цена на МАТЕРИАЛ и ТРУД.
Базирай се на пазарни цени за България 2026.
Върни JSON масив с полета: line_id, material_cena, trud_cena, uverenost (0-100), beleshka.
material_cena + trud_cena трябва да = ed_cena.

Редове:
{str(lines_for_ai[:30])}"""  # Limit to 30 lines per call

        text = await ai_provider.complete(
            org_id, user_id=user.get("id"), feature="smr_ai_breakdown",
            system="Ти си експерт по ценообразуване на СМР в България. Отговаряй само с JSON.",
            text=prompt, max_tokens=4000)

        # Parse AI response
        import json as json_mod
        # Extract JSON from response
        start = text.find("[")
        end = text.rfind("]") + 1
        if start >= 0 and end > start:
            results = json_mod.loads(text[start:end])
        else:
            results = []

        # Apply results
        now = datetime.now(timezone.utc).isoformat()
        processed = 0
        for result in results:
            lid = result.get("line_id")
            for ln in lines:
                if ln.get("line_id") == lid and not ln.get("manual_override"):
                    ln["material_cena_per_unit"] = round(float(result.get("material_cena", 0)), 2)
                    ln["trud_cena_per_unit"] = round(float(result.get("trud_cena", 0)), 2)
                    ln["ai_uverenost"] = int(result.get("uverenost", 50))
                    ln["ai_beleshka"] = result.get("beleshka", "")
                    ln["ai_processed_at"] = now
                    processed += 1

        await tenant.smr_analyses.update_one({"id": analysis_id}, {"$set": {"lines": lines, "ai_breakdown_at": now}})
        await _audit(user, "smr_analysis.ai_breakdown_applied", analysis, {"after": {
            "source": "ai", "processed": processed}}, channel="ai_breakdown")

        # Cache results
        await tenant.ai_cache.update_one(
            {"key": cache_key, "org_id": org_id},
            {"$set": {"results": results, "created_at": now}},
            upsert=True,
        )

        return {"processed": processed, "total_lines": len(lines_for_ai), "source": "ai"}
    except Exception as e:
        # AI not set up / off / failed → the manual fallback below; the reason is a
        # fixed text or the error TYPE, never an SDK text (it can echo the request).
        reason = (ai_provider.AI_NOT_CONFIGURED_MESSAGE if isinstance(e, ai_provider.AINotConfigured)
                  else type(e).__name__)
        # Fallback: simple 60/40 split
        now = datetime.now(timezone.utc).isoformat()
        processed = 0
        for ln in lines:
            if ln.get("manual_override"):
                continue
            ed_cena = ln.get("unit_price", 0) or ln.get("total_per_unit", 0) or 0
            if ed_cena > 0:
                ln["material_cena_per_unit"] = round(ed_cena * 0.6, 2)
                ln["trud_cena_per_unit"] = round(ed_cena * 0.4, 2)
                ln["ai_uverenost"] = 30
                ln["ai_beleshka"] = "Приблизителна разбивка 60/40 (AI недостъпен)"
                ln["ai_processed_at"] = now
                processed += 1

        await tenant.smr_analyses.update_one({"id": analysis_id}, {"$set": {"lines": lines, "ai_breakdown_at": now}})
        await _audit(user, "smr_analysis.ai_breakdown_applied", analysis, {"after": {
            "source": "fallback", "processed": processed}}, channel="ai_breakdown")
        return {"processed": processed, "source": "fallback", "error": reason}

