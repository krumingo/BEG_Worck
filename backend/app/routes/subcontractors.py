"""
Routes - Subcontractor Financial Flow.
Phase 1: Subcontractors + Packages
Phase 2: Package Lines from Offer/Execution
Phase 3: Subcontractor Acts (Certified Expense)
Phase 4: Subcontractor Payments
Phase 5: Profit Integration (extends revenue_expense)
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from typing import Optional, List
import logging
import math

logger = logging.getLogger(__name__)
from datetime import datetime, timezone
from pydantic import BaseModel
import uuid

from app.db import db
from app.tenancy.data_access import TenantData
from app.deps.auth import can_manage_project, get_current_user
from app.deps.modules import require_m2
from app.utils.audit import log_audit
from app.services.project_guards import refuse_if_closed
from app.permissions.money_write import require_money_write, require_finance_read, strip_money_for_non_finance
from app.permissions.money_input import MoneyWrite, money_value, project_in_tenant  # SEC-01-C03
from app.services import payment_core                    # П2 step 2 (Р117): the one ledger writer

router = APIRouter(tags=["Subcontractors"])


def _tenant(user: dict) -> TenantData:
    """W0-03E-A1: the session user's tenant view of the legacy database."""
    return TenantData.for_user(db, user)


def _pay_ctx(user: dict, tenant: TenantData) -> "payment_core.PaymentContext":
    """П2 step 2 (W0-05): the Payment Core context of this request (session user, its
    tenant view, the database of the tenant's AuditEvent chain)."""
    return payment_core.PaymentContext(user=user, db=db, tenant=tenant)


def _without_approval(data: dict) -> dict:
    """The request an approval is bound to: the body without the ``approval_id`` itself."""
    return {k: v for k, v in data.items() if k != "approval_id"}


async def _ask_second_person(mw, ctx, gate, *, action: str, amount: float, currency: str,
                             request: dict, subject: dict, key: str) -> JSONResponse:
    """Р118/Р119: over the firm's limit and no approval brought → ONE pending approval
    (id derived from the key), nothing else written; 202. The same key replays the 202."""
    async with mw:
        appr = await payment_core.request_approval(
            ctx, approval_id=mw.new_id("payment_approval"), action=action, amount=amount,
            currency=currency, request=request, subject=subject, limit=gate.limit,
            idempotency_key=key)
        mw.result_payload = payment_core.pending_approval_response(appr)
    return JSONResponse(status_code=202, content=mw.result_payload)


async def _paid_answer(ctx, row_id: str) -> Optional[dict]:
    """The stored payment / advance row and the warnings of its ledger row (Р205, Р206) —
    the first answer and every replay of the same key alike."""
    tenant = ctx.tenant
    row = await tenant.subcontractor_payments.find_one({"id": row_id}, {"_id": 0})
    return row and {**row, **await payment_core.replayed_warnings(ctx, row.get("finance_payment_id"))}


def _replay_pending(mw) -> Optional[JSONResponse]:
    pending = mw.replay_payload()
    return JSONResponse(status_code=202, content=pending) if pending is not None else None


# ── SUB-ADV-01-B (FG-128): the advance is shown to the finance roles only ─────────────
# FLOW-021: Krum sees "даден / прихванат / оставащ аванс"; FLOW-006: the outstanding advance is
# not a P&L line. The given / deducted / remaining advance (and the advance rows) are money:
# visible to Owner/Admin/Accountant only, hidden — never refused — for everyone else.
ADVANCE_PKG_FIELDS = frozenset({
    "advance_total", "advance_deducted_total", "advance_outstanding", "advance_pending_total",
    "advance_deduction_pending_total", "advance_deducted_by_act",
    "advance_deduction_pending_by_act", "advance_reservations", "advance_confirmed",
    "advance_deduction_confirmed", "cash_out_total",
    # П2 step 2: an advance being reversed (held off the deductible advance)
    "advance_reversal_pending_total", "advance_reversal_holds", "advance_reversal_released",
    "advance_reversal_amounts"})
ADVANCE_ACT_FIELDS = frozenset({"advance_deducted", "advance_deductions"})


async def advance_visible(request: Request, user: dict) -> bool:
    """off/shadow: the legacy finance roles; enforce: the Permission Service on the finance
    action ``subcontract.advance_deduction.execute`` (Owner/Admin/Accountant hold it). The
    same pattern as ``money_input.labor_money_visible``; no denial audit (a hidden value is
    not a refused action)."""
    from app.permissions.deps import current_mode, MODE_ENFORCE
    from app.permissions.money_write import FINANCE_WRITE_ROLES
    if current_mode() != MODE_ENFORCE:
        return user.get("role") in FINANCE_WRITE_ROLES
    if request is None:     # a direct (non-HTTP) call in enforce: fail closed, as SEC71-M1
        return False
    from app.tenancy.guard import get_tenant_context
    from app.permissions.service import evaluate_permission
    ctx = await get_tenant_context(request, user)
    decision = await evaluate_permission(ctx, "subcontract.advance_deduction.execute",
                                         module=None, scope_type=None, scope_id=None)
    return bool(decision.allowed)


def _strip(row: Optional[dict], fields) -> Optional[dict]:
    if row is None:
        return None
    return {k: v for k, v in row.items() if k not in fields}


def advance_summary(pkg: dict) -> dict:
    """FLOW-021 "Аванс и плащания": given / deducted / remaining advance of one package."""
    return {"given": round(float(pkg.get("advance_total") or 0), 2),
            "deducted": round(float(pkg.get("advance_deducted_total") or 0), 2),
            "outstanding": round(float(pkg.get("advance_total") or 0)
                                 - float(pkg.get("advance_deducted_total") or 0), 2),
            "pending": round(float(pkg.get("advance_pending_total") or 0), 2)}


# ═══════════════════════════════════════════════════════════════════
# PHASE 1 — SUBCONTRACTORS + PACKAGES
# ═══════════════════════════════════════════════════════════════════

class SubcontractorCreate(BaseModel):
    name: str
    eik: Optional[str] = None
    vat_number: Optional[str] = None
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    notes: Optional[str] = None

class PackageCreate(BaseModel):
    project_id: str
    subcontractor_id: str
    title: str
    description: Optional[str] = None
    source_offer_id: Optional[str] = None
    currency: str = "EUR"
    notes: Optional[str] = None

PKG_STATUSES = ["draft", "confirmed", "in_progress", "partially_certified", "completed", "closed"]

# BOT4-22 (FLOW-021, FLOW-002): who prepares subcontractors, packages, their lines and acts —
# the office, and the SiteManager of THAT project. Confirming an act and paying keep their own
# finance check (SEC-01-C02). Deny by default for every other role.
SUB_WRITE_ROLES = ("Owner", "Admin", "Accountant", "SiteManager")


async def _require_sub_write(user: dict, project_id: Optional[str] = None) -> None:
    role = user.get("role")
    if role not in SUB_WRITE_ROLES or (
            role == "SiteManager" and project_id is not None
            and not await can_manage_project(user, project_id)):
        raise HTTPException(status_code=403, detail={
            "error_code": "SUBCONTRACT_WRITE_FORBIDDEN",
            "message": "Подизпълнител, пакет и акт се правят от офиса или от ръководителя на обекта"})


@router.post("/subcontractors", status_code=201)
async def create_subcontractor(data: SubcontractorCreate, user: dict = Depends(require_m2)):
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    now = datetime.now(timezone.utc).isoformat()
    sub = {
        "id": str(uuid.uuid4()), "org_id": user["org_id"],
        "name": data.name, "eik": data.eik, "vat_number": data.vat_number,
        "contact_person": data.contact_person, "phone": data.phone,
        "email": data.email, "address": data.address, "notes": data.notes,
        "active": True, "created_at": now, "updated_at": now,
    }
    await tenant.subcontractors.insert_one(sub)
    return {k: v for k, v in sub.items() if k != "_id"}


@router.get("/subcontractors")
async def list_subcontractors(user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    subs = await tenant.subcontractors.find({"org_id": user["org_id"]}, {"_id": 0}).sort("name", 1).to_list(200)
    return subs


@router.get("/subcontractors/{sub_id}")
async def get_subcontractor(sub_id: str, user: dict = Depends(require_m2)):
    sub = await _tenant(user).subcontractors.get(sub_id, {"_id": 0})
    if not sub:
        raise HTTPException(status_code=404, detail="Subcontractor not found")
    # W0-03E: additive master_ref in MASTER_DATA_MODE=enforce only.
    from app.master_data.legacy_adapter import annotate
    return (await annotate(user, "subcontractors", [sub]))[0]


async def _get_next_pkg_no(org_id):
    tenant = TenantData.for_resolved_org(db, org_id)
    last = await tenant.subcontractor_packages.find_one({"org_id": org_id}, {"_id": 0, "package_no": 1}, sort=[("created_at", -1)])
    n = 1
    if last and last.get("package_no"):
        try: n = int(last["package_no"].split("-")[1]) + 1
        except Exception as e: logger.warning(f"subcontractors.py error: {e}")
    return f"SP-{n:04d}"


@router.post("/subcontractor-packages", status_code=201)
async def create_package(data: PackageCreate, user: dict = Depends(require_m2)):
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    org_id = user["org_id"]
    project = await tenant.projects.find_one({"id": data.project_id, "org_id": org_id})
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    await _require_sub_write(user, data.project_id)
    await refuse_if_closed(tenant, data.project_id, "наряди")                       # BOT4-10
    sub = await tenant.subcontractors.find_one({"id": data.subcontractor_id, "org_id": org_id})
    if not sub:
        raise HTTPException(status_code=404, detail="Subcontractor not found")

    now = datetime.now(timezone.utc).isoformat()
    pkg = {
        "id": str(uuid.uuid4()), "org_id": org_id,
        "project_id": data.project_id, "subcontractor_id": data.subcontractor_id,
        "package_no": await _get_next_pkg_no(org_id),
        "title": data.title, "description": data.description,
        "source_offer_id": data.source_offer_id, "currency": data.currency,
        "contract_total": 0, "certified_total": 0, "paid_total": 0,
        "payable_total": 0, "remaining_contract_total": 0,
        "planned_margin": 0, "realized_margin": 0,
        "notes": data.notes, "status": "draft",
        "created_at": now, "updated_at": now,
    }
    await tenant.subcontractor_packages.insert_one(pkg)
    return {k: v for k, v in pkg.items() if k != "_id"}


@router.get("/subcontractor-packages")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def list_packages(request: Request = None, project_id: Optional[str] = None, subcontractor_id: Optional[str] = None, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    q = {"org_id": user["org_id"]}
    if project_id: q["project_id"] = project_id
    if subcontractor_id: q["subcontractor_id"] = subcontractor_id
    pkgs = await tenant.subcontractor_packages.find(q, {"_id": 0}).sort("created_at", -1).to_list(200)
    if not await advance_visible(request, user):          # FG-128
        return [_strip(p, ADVANCE_PKG_FIELDS) for p in pkgs]
    for p in pkgs:
        p["advance"] = advance_summary(p)                 # given / deducted / remaining
    return pkgs


@router.get("/subcontractor-packages/{pkg_id}")
@strip_money_for_non_finance   # SEC-02-A (R20-5M, D1)
async def get_package(pkg_id: str, request: Request = None, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": user["org_id"]}, {"_id": 0})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    lines = await tenant.subcontractor_package_lines.find({"package_id": pkg_id}, {"_id": 0}).sort("sort_order", 1).to_list(200)
    pkg["lines"] = lines
    if not await advance_visible(request, user):          # FG-128
        return _strip(pkg, ADVANCE_PKG_FIELDS)
    pkg["advance"] = advance_summary(pkg)                 # given / deducted / remaining
    return pkg


@router.post("/subcontractor-packages/{pkg_id}/confirm")
async def confirm_package(pkg_id: str, user: dict = Depends(require_m2)):
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": user["org_id"]})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await _require_sub_write(user, pkg["project_id"])
    if pkg["status"] != "draft":
        raise HTTPException(status_code=400, detail="Only draft packages can be confirmed")
    lines = await tenant.subcontractor_package_lines.count_documents({"package_id": pkg_id})
    if lines == 0:
        raise HTTPException(status_code=400, detail="Package has no lines")

    all_lines = await tenant.subcontractor_package_lines.find({"package_id": pkg_id}, {"_id": 0}).to_list(200)
    contract_total = sum(l.get("subcontract_total", 0) for l in all_lines)
    sale_total = sum(l.get("sale_total_for_assigned_qty", 0) for l in all_lines)
    planned_margin = round(sale_total - contract_total, 2)

    now = datetime.now(timezone.utc).isoformat()
    await tenant.subcontractor_packages.update_one({"id": pkg_id}, {"$set": {
        "status": "confirmed", "confirmed_at": now, "updated_at": now,
        "contract_total": round(contract_total, 2),
        "remaining_contract_total": round(contract_total, 2),
        "planned_margin": planned_margin,
    }})
    return await tenant.subcontractor_packages.find_one({"id": pkg_id}, {"_id": 0})


@router.post("/subcontractor-packages/{pkg_id}/close")
async def close_package(pkg_id: str, user: dict = Depends(require_m2)):
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": user["org_id"]})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await _require_sub_write(user, pkg["project_id"])
    if pkg["status"] in ["draft", "closed"]:
        raise HTTPException(status_code=400, detail=f"Cannot close package in {pkg['status']} status")
    now = datetime.now(timezone.utc).isoformat()
    await tenant.subcontractor_packages.update_one({"id": pkg_id}, {"$set": {"status": "closed", "closed_at": now, "updated_at": now}})
    return await tenant.subcontractor_packages.find_one({"id": pkg_id}, {"_id": 0})


# ═══════════════════════════════════════════════════════════════════
# PHASE 2 — PACKAGE LINES
# ═══════════════════════════════════════════════════════════════════

class PackageLineInput(BaseModel):
    offer_line_id: Optional[str] = None
    execution_package_id: Optional[str] = None
    activity_name: str
    unit: str = "m2"
    source_qty: float = 0
    assigned_qty: float = 0
    sale_unit_price: float = 0
    subcontract_unit_price: float = 0
    labor_unit_price: float = 0
    material_unit_price: float = 0
    material_by: str = "them"          # me | them | split — who buys the material
    material_my_share: float = 0       # 0..1, my share of the material cost


async def _get_assigned_qty(org_id: str, offer_line_id: str, exclude_pkg_id: str = None) -> float:
    """Get total already-assigned qty for an offer line across all packages"""
    tenant = TenantData.for_resolved_org(db, org_id)
    q = {"org_id": org_id, "offer_line_id": offer_line_id}
    if exclude_pkg_id:
        q["package_id"] = {"$ne": exclude_pkg_id}
    lines = await tenant.subcontractor_package_lines.find(q, {"_id": 0, "assigned_qty": 1}).to_list(100)
    return sum(l.get("assigned_qty", 0) for l in lines)


@router.post("/subcontractor-packages/{pkg_id}/lines", status_code=201)
async def add_package_lines(pkg_id: str, data: dict, user: dict = Depends(require_m2)):
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    org_id = user["org_id"]
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": org_id})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await _require_sub_write(user, pkg["project_id"])
    if pkg["status"] != "draft":
        raise HTTPException(status_code=400, detail="Can only add lines to draft packages")

    input_lines = data.get("lines", [])
    if not input_lines:
        raise HTTPException(status_code=400, detail="No lines provided")

    existing_count = await tenant.subcontractor_package_lines.count_documents({"package_id": pkg_id})
    now = datetime.now(timezone.utc).isoformat()
    created = []

    for i, il in enumerate(input_lines):
        assigned = float(il.get("assigned_qty", 0))
        source_qty = float(il.get("source_qty", 0))
        offer_line_id = il.get("offer_line_id")

        # Over-allocation check
        if offer_line_id and source_qty > 0:
            already = await _get_assigned_qty(org_id, offer_line_id, pkg_id)
            free = source_qty - already
            if assigned > free + 0.01:
                raise HTTPException(status_code=400, detail=f"Over-allocation: {il.get('activity_name','')} — free={free:.2f}, requested={assigned:.2f}")

        sale_up = float(il.get("sale_unit_price", 0))
        # Separated labour + material (труд и материал разделени)
        labor_up = float(il.get("labor_unit_price", 0) or 0)
        material_up = float(il.get("material_unit_price", 0) or 0)
        material_by = il.get("material_by", "them")
        if material_by == "me":
            my_share = 1.0
        elif material_by == "them":
            my_share = 0.0
        else:
            my_share = float(il.get("material_my_share", 0.5) or 0)
        # What I pay the brigade = labour + the part of the material they cover
        if labor_up or material_up:
            sub_up = round(labor_up + material_up * (1 - my_share), 2)
            cost_up = round(labor_up + material_up, 2)   # full cost (труд + целия материал)
        else:
            sub_up = float(il.get("subcontract_unit_price", 0))
            cost_up = sub_up

        line = {
            "id": str(uuid.uuid4()), "org_id": org_id,
            "package_id": pkg_id, "project_id": pkg["project_id"],
            "offer_line_id": offer_line_id,
            "execution_package_id": il.get("execution_package_id"),
            "activity_type": il.get("activity_type", ""),
            "activity_subtype": il.get("activity_subtype", ""),
            "activity_name": il.get("activity_name", ""),
            "unit": il.get("unit", "m2"),
            "source_qty": source_qty, "assigned_qty": assigned,
            "sale_unit_price": sale_up,
            "sale_total_for_assigned_qty": round(assigned * sale_up, 2),
            "labor_unit_price": labor_up,
            "material_unit_price": material_up,
            "material_by": material_by,
            "material_my_share": my_share,
            "cost_unit_price": cost_up,
            "subcontract_unit_price": sub_up,
            "subcontract_total": round(assigned * sub_up, 2),
            "planned_margin": round(assigned * (sale_up - cost_up), 2),
            "certified_qty": 0, "certified_total": 0, "paid_total": 0,
            "remaining_qty": assigned, "remaining_value": round(assigned * sub_up, 2),
            "status": "active", "sort_order": existing_count + i,
            "created_at": now,
        }
        await tenant.subcontractor_package_lines.insert_one(line)
        created.append({k: v for k, v in line.items() if k != "_id"})

    return {"ok": True, "count": len(created), "lines": created}


@router.post("/subcontractor-packages/{pkg_id}/lines-from-offer/{offer_id}", status_code=201)
async def add_lines_from_offer(pkg_id: str, offer_id: str, user: dict = Depends(require_m2)):
    """Populate package lines from offer lines with availability check"""
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    org_id = user["org_id"]
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": org_id})
    if pkg:
        await _require_sub_write(user, pkg["project_id"])
    if not pkg or pkg["status"] != "draft":
        raise HTTPException(status_code=400, detail="Package must be draft")

    offer = await tenant.offers.find_one({"id": offer_id, "org_id": org_id})
    if not offer:
        raise HTTPException(status_code=404, detail="Offer not found")

    # Load execution packages for linkage
    epkgs = {}
    for ep in await tenant.execution_packages.find({"org_id": org_id, "source_offer_id": offer_id}, {"_id": 0, "id": 1, "offer_line_id": 1}).to_list(200):
        if ep.get("offer_line_id"): epkgs[ep["offer_line_id"]] = ep["id"]

    lines_input = []
    for ol in offer.get("lines", []):
        qty = ol.get("qty", 0)
        mat_cost = ol.get("material_unit_cost", 0)
        lab_cost = ol.get("labor_unit_cost", 0)
        sale_up = round(mat_cost + lab_cost, 2)

        already = await _get_assigned_qty(org_id, ol["id"], pkg_id)
        free = qty - already
        if free <= 0:
            continue

        lines_input.append({
            "offer_line_id": ol["id"],
            "execution_package_id": epkgs.get(ol["id"]),
            "activity_type": ol.get("activity_type", ""),
            "activity_subtype": ol.get("activity_subtype", ""),
            "activity_name": ol.get("activity_name", ""),
            "unit": ol.get("unit", "m2"),
            "source_qty": qty, "assigned_qty": free,
            "sale_unit_price": sale_up, "subcontract_unit_price": 0,
        })

    return await add_package_lines(pkg_id, {"lines": lines_input}, user)


@router.delete("/subcontractor-package-lines/{line_id}")
async def remove_package_line(line_id: str, user: dict = Depends(require_m2)):
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    line = await tenant.subcontractor_package_lines.find_one({"id": line_id, "org_id": user["org_id"]})
    if not line:
        raise HTTPException(status_code=404, detail="Line not found")
    await _require_sub_write(user, line["project_id"])
    pkg = await tenant.subcontractor_packages.find_one({"id": line["package_id"]})
    if not pkg or pkg["status"] != "draft":
        raise HTTPException(status_code=400, detail="Can only remove lines from draft packages")
    await tenant.subcontractor_package_lines.delete_one({"id": line_id})
    return {"ok": True}


# ═══════════════════════════════════════════════════════════════════
# PHASE 3 — SUBCONTRACTOR ACTS (CERTIFIED EXPENSE)
# ═══════════════════════════════════════════════════════════════════

async def _get_next_act_no(org_id):
    tenant = TenantData.for_resolved_org(db, org_id)
    last = await tenant.subcontractor_acts.find_one({"org_id": org_id}, {"_id": 0, "act_no": 1}, sort=[("created_at", -1)])
    n = 1
    if last and last.get("act_no"):
        try: n = int(last["act_no"].split("-")[1]) + 1
        except Exception as e: logger.warning(f"subcontractors.py error: {e}")
    return f"SA-{n:04d}"


def _act_qty(value) -> float:
    """BOT4-23 (FLOW-021): a certified quantity is a finite number > 0; a correction of a
    confirmed act is its own reversal, never a minus line (422 before any write)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value <= 0:
        raise HTTPException(status_code=422, detail={
            "error_code": "ACT_QTY_INVALID", "field": "current_certified_qty",
            "message": "Актуваното количество е число > 0"})
    return float(value)


@router.post("/subcontractor-acts", status_code=201)
async def create_subcontractor_act(data: dict, user: dict = Depends(require_m2),
                                   idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """A draft act of the measured quantities. BOT4-28: Idempotency-Key required (R29) — the
    same request again returns the first act; one canonical AuditEvent per act."""
    await _require_sub_write(user)                       # BOT4-22
    tenant = _tenant(user)
    org_id = user["org_id"]
    pkg_id = data.get("package_id")
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": org_id})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await _require_sub_write(user, pkg["project_id"])
    mw = await MoneyWrite.begin(user, "subcontract.act.create", idempotency_key, data)
    if mw.replay_id:
        return await tenant.subcontractor_acts.find_one({"id": mw.replay_id}, {"_id": 0})
    async with mw:
        act = await _new_subcontractor_act(mw, tenant, user, pkg, data)
        mw.result_id = act["id"]
    return act


async def _new_subcontractor_act(mw: MoneyWrite, tenant, user: dict, pkg: dict, data: dict) -> dict:
    org_id, pkg_id = user["org_id"], pkg["id"]
    await refuse_if_closed(tenant, pkg["project_id"], "актове")                     # BOT4-10
    if pkg["status"] == "draft":
        raise HTTPException(status_code=400, detail="Package must be confirmed before creating acts")

    now = datetime.now(timezone.utc).isoformat()
    if not isinstance(data.get("lines"), list) or not data["lines"] \
            or not all(isinstance(al, dict) for al in data["lines"]):
        raise HTTPException(status_code=422, detail={
            "error_code": "ACT_LINES_REQUIRED", "message": "Актът има поне един ред"})
    act_lines = []
    in_this_act: dict = {}      # BOT4-26: the same line twice counts together
    for al in data["lines"]:
        pl_id = al.get("package_line_id")
        # BOT4-24 (FLOW-021): only a line of THIS package; an unknown or foreign line refuses
        # the act instead of silently leaving it out
        pl = await tenant.subcontractor_package_lines.find_one(
            {"id": pl_id, "package_id": pkg_id}, {"_id": 0}) if isinstance(pl_id, str) else None
        if not pl:
            raise HTTPException(status_code=404, detail={
                "error_code": "ACT_LINE_NOT_IN_PACKAGE", "package_line_id": pl_id,
                "message": "Редът не е от този пакет"})
        current_qty = _act_qty(al.get("current_certified_qty"))
        earlier = in_this_act.get(pl_id, 0.0)
        in_this_act[pl_id] = earlier + current_qty
        remaining = pl.get("remaining_qty", 0) - earlier
        if current_qty > remaining + 0.01:
            raise HTTPException(status_code=400, detail=f"Certification exceeds remaining: {pl.get('activity_name','')} remaining={remaining}, requested={current_qty}")

        act_lines.append({
            "id": str(uuid.uuid4()),
            "package_line_id": pl_id,
            "activity_name": pl.get("activity_name", ""),
            "unit": pl.get("unit", ""),
            "assigned_qty": pl.get("assigned_qty", 0),
            "previously_certified_qty": round(pl.get("certified_qty", 0) + earlier, 2),
            "current_certified_qty": current_qty,
            "total_certified_qty": round(pl.get("certified_qty", 0) + earlier + current_qty, 2),
            "subcontract_unit_price": pl.get("subcontract_unit_price", 0),
            "current_certified_total": round(current_qty * pl.get("subcontract_unit_price", 0), 2),
            "remaining_qty": round(remaining - current_qty, 2),
        })

    certified_total = sum(al["current_certified_total"] for al in act_lines)
    retention = _act_retention(data, certified_total)            # RC90 WP-12 (FLOW-021)
    act = {
        "id": mw.new_id("act"), "org_id": org_id,
        "package_id": pkg_id, "subcontractor_id": pkg["subcontractor_id"],
        "project_id": pkg["project_id"],
        "act_no": await _get_next_act_no(org_id),
        "act_date": data.get("act_date", now[:10]),
        "lines": act_lines,
        "certified_total": round(certified_total, 2),
        "notes": data.get("notes", ""),
        "status": "draft",
        "created_at": now, "updated_at": now,
        # RC90 WP-12 (FLOW-021 „измерил; потвърдил“, Р100): the author is kept, so a
        # different person confirms; the retention (задържане) of this act
        "created_by": user["id"],
        **retention,
    }
    async with mw.insert_once():
        await tenant.subcontractor_acts.insert_one(mw.unique(dict(act)))
    act = await tenant.subcontractor_acts.find_one({"id": act["id"]}, {"_id": 0})
    await mw.step("audit", lambda: _act_event(user, act, "subcontract.act_created", mw.key))
    return act


async def _act_event(user: dict, act: dict, action: str, key: Optional[str]) -> None:
    """The canonical AuditEvent (W0-04) of a subcontractor act (FLOW-021)."""
    from app.services import project_lifecycle as lifecycle
    await lifecycle.audit(None, user, action=action, entity_type="subcontractor_act",
                          entity_id=act["id"], reason=None, key=key, source_flow="FLOW-021",
                          diff={"act_no": act.get("act_no"), "package_id": act.get("package_id"),
                                "project_id": act.get("project_id"),
                                "certified_total": act.get("certified_total"),
                                "retention_amount": act.get("retention_amount"),
                                "lines": [{"package_line_id": ln.get("package_line_id"),
                                           "qty": ln.get("current_certified_qty")}
                                          for ln in act.get("lines") or []]})


@router.get("/subcontractor-acts")
async def list_subcontractor_acts(
    request: Request = None,                    # SUB-ADV-01 (FG-128); None = direct call
    _sec02: dict = Depends(require_finance_read(
        "finance.subcontractor_act.read", module="M2", resource_type="subcontractor_act")),  # SEC-02 (R20-1): before any read
    project_id: Optional[str] = None, package_id: Optional[str] = None, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    q = {"org_id": user["org_id"]}
    if project_id: q["project_id"] = project_id
    if package_id: q["package_id"] = package_id
    acts = await tenant.subcontractor_acts.find(q, {"_id": 0}).sort("created_at", -1).to_list(100)
    if not await advance_visible(request, user):          # FG-128
        return [_strip(a, ADVANCE_ACT_FIELDS) for a in acts]
    return acts


async def _certify_act_lines(tenant, act: dict) -> List[dict]:
    """BOT4-25 (FLOW-021 „плащане/актуване над измереното“): the act's quantities ADDED to the
    package lines as they are now — not the totals frozen in the draft, which another act may
    have changed since. ``certified_act_ids`` on the line (new field) counts an act once, so a
    repeated confirm changes nothing; the write is a compare-and-set on ``certified_qty``, so
    two acts confirmed together cannot both take the same remainder. Over the assigned
    quantity → 409 and the lines this call already moved are put back. Returns the act lines
    with the real „досега / общо / остатък“."""
    act_id, wanted, price = act["id"], {}, {}
    for al in act.get("lines") or []:
        wanted[al["package_line_id"]] = wanted.get(al["package_line_id"], 0.0) \
            + float(al.get("current_certified_qty") or 0)
        price[al["package_line_id"]] = float(al.get("subcontract_unit_price") or 0)
    before: dict = {}
    moved: List[str] = []

    async def shift(pl_id: str, qty: float, marker: dict) -> None:
        """certified_qty += qty (qty < 0 puts it back); retried while someone else writes."""
        for _ in range(20):
            pl = await tenant.subcontractor_package_lines.find_one({"id": pl_id}, {"_id": 0})
            if not pl:
                raise HTTPException(status_code=409, detail={
                    "error_code": "ACT_LINE_NOT_IN_PACKAGE", "package_line_id": pl_id,
                    "message": "Ред от акта вече не е в пакета"})
            counted = act_id in (pl.get("certified_act_ids") or [])
            done, assigned = float(pl.get("certified_qty") or 0), float(pl.get("assigned_qty") or 0)
            if qty > 0:
                before[pl_id] = done - (qty if counted else 0)
            if counted == (qty > 0):
                return                                     # already counted / already put back
            total = round(done + qty, 4)
            if qty > 0 and total > assigned + 0.01:
                raise HTTPException(status_code=409, detail={
                    "error_code": "ACT_EXCEEDS_REMAINING", "package_line_id": pl_id,
                    "message": "Актът надвишава остатъка по „%s“: остават %.2f, актът е за %.2f"
                               % (pl.get("activity_name") or "", assigned - done, qty)})
            left = round(assigned - total, 4)
            res = await tenant.subcontractor_package_lines.update_one(
                {"id": pl_id, "certified_qty": pl.get("certified_qty")},
                {"$set": {"certified_qty": total, "certified_total": round(total * price[pl_id], 2),
                          "remaining_qty": left, "remaining_value": round(left * price[pl_id], 2)},
                 **marker})
            if res.matched_count:
                return
        raise HTTPException(status_code=409, detail={
            "error_code": "ACT_LINE_BUSY", "message": "Редът се актува от друг акт — опитайте отново"})

    try:
        for pl_id, qty in wanted.items():
            await shift(pl_id, qty, {"$addToSet": {"certified_act_ids": act_id}})
            moved.append(pl_id)
    except HTTPException:
        for pl_id in moved:
            await shift(pl_id, -wanted[pl_id], {"$pull": {"certified_act_ids": act_id}})
        raise
    out, sofar = [], dict(before)
    for al in act.get("lines") or []:
        pl_id, qty = al["package_line_id"], float(al.get("current_certified_qty") or 0)
        prev = sofar[pl_id]
        sofar[pl_id] = prev + qty
        out.append({**al, "previously_certified_qty": round(prev, 2),
                    "total_certified_qty": round(prev + qty, 2),
                    "remaining_qty": round(float(al.get("assigned_qty") or 0) - prev - qty, 2)})
    return out


async def _package_certified_totals(tenant, pkg_id: str, now: str,
                                    confirming: Optional[dict] = None) -> None:
    """The certified side of the package from its rows (repeatable): certified / remaining from
    the lines, ``retention_held_total`` from the confirmed acts (+ the one being confirmed) —
    in ONE update, so the payment cap never sees a certified act without its retention."""
    all_pl = await tenant.subcontractor_package_lines.find({"package_id": pkg_id}, {"_id": 0}).to_list(None)
    total_cert = sum(l.get("certified_total", 0) for l in all_pl)
    contract_total = sum(l.get("subcontract_total", 0) for l in all_pl)
    pkg_status = "in_progress"
    if sum(l.get("remaining_qty", 0) for l in all_pl) <= 0:
        pkg_status = "completed"
    elif total_cert > 0:
        pkg_status = "partially_certified"
    held = {a["id"]: float(a.get("retention_amount") or 0)
            for a in await tenant.subcontractor_acts.find(
                {"package_id": pkg_id, "status": "confirmed"},
                {"_id": 0, "id": 1, "retention_amount": 1}).to_list(None)}
    if confirming is not None:
        held[confirming["id"]] = float(confirming.get("retention_amount") or 0)
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id}) or {}
    upd = {"certified_total": round(total_cert, 2),
           "remaining_contract_total": round(contract_total - total_cert, 2),
           "status": pkg_status, "updated_at": now}
    if sum(held.values()) > 0 or pkg.get("retention_held_total"):
        # RC90 WP-12: the retention of the acts is held on the package until it is released
        upd["retention_held_total"] = round(sum(held.values()), 2)
    # SUB-ADV-01: what is still owed = certified - paid - advance already deducted.
    upd["payable_total"] = _payable(total_cert, {**pkg, **upd},
                                    await _retention_matured(tenant, pkg_id))
    await tenant.subcontractor_packages.update_one({"id": pkg_id}, {"$set": upd})


@router.post("/subcontractor-acts/{act_id}/confirm")
async def confirm_subcontractor_act(
    act_id: str,
    _sec01: dict = Depends(require_money_write(
        "subcontract.act_confirm.execute", module="M2",
        resource_type="subcontractor_act")),  # SEC-01-C02 (R14, FG-30): before any read
    user: dict = Depends(require_m2),
):
    tenant = _tenant(user)
    act = await tenant.subcontractor_acts.find_one({"id": act_id, "org_id": user["org_id"]})
    if not act:
        raise HTTPException(status_code=404, detail="Act not found")
    if act["status"] != "draft":
        raise HTTPException(status_code=400, detail="Only draft acts can be confirmed")
    if act.get("created_by") and act["created_by"] == user["id"]:
        # RC90 WP-12 (FLOW-021 „измерил; потвърдил“; Р100 „Одобрява друг човек“; К1): the
        # author of a subcontractor act never confirms it. A pre-WP-12 act has no author.
        raise HTTPException(status_code=403, detail={
            "error_code": "ACT_AUTHOR_CANNOT_CONFIRM",
            "message": "Авторът на акта не може да го потвърди — потвърждава друг човек"})
    await refuse_if_closed(tenant, act.get("project_id"), "потвърдени актове")      # BOT4-10

    now = datetime.now(timezone.utc).isoformat()

    # BOT4-25: the lines first (each act counted once per line, over the assigned → 409), then
    # the package, then the act. Every step can be repeated after an interruption.
    act_lines = await _certify_act_lines(tenant, act)
    pkg_id = act["package_id"]
    await _package_certified_totals(tenant, pkg_id, now, confirming=act)
    await tenant.subcontractor_acts.update_one(
        {"id": act_id, "status": "draft"},
        {"$set": {"status": "confirmed", "confirmed_at": now, "confirmed_by": user["id"],
                  "lines": act_lines, "updated_at": now}})
    await _package_certified_totals(tenant, pkg_id, now)      # + an act confirmed meanwhile
    await _act_event(user, {**act, "lines": act_lines}, "subcontract.act_confirmed", None)
    await log_audit(user["org_id"], user["id"], user.get("email", ""), "confirmed",
                    "subcontractor_act", act_id,
                    {"created_by": act.get("created_by"), "confirmed_by": user["id"],
                     "certified_total": act.get("certified_total")})
    return await tenant.subcontractor_acts.find_one({"id": act_id}, {"_id": 0})


# ═══════════════════════════════════════════════════════════════════
# PHASE 4 — SUBCONTRACTOR PAYMENTS
# ═══════════════════════════════════════════════════════════════════

async def _get_next_pay_no(org_id):
    tenant = TenantData.for_resolved_org(db, org_id)
    last = await tenant.subcontractor_payments.find_one({"org_id": org_id}, {"_id": 0, "payment_no": 1}, sort=[("created_at", -1)])
    n = 1
    if last and last.get("payment_no"):
        try: n = int(last["payment_no"].split("-")[1]) + 1
        except Exception as e: logger.warning(f"subcontractors.py error: {e}")
    return f"SPAY-{n:04d}"


@router.post("/subcontractor-payments", status_code=201)
async def create_subcontractor_payment(
    data: dict,
    _sec01: dict = Depends(require_money_write(
        "finance.subcontractor_payment.create", module="M2",
        resource_type="subcontractor_payment")),  # SEC-01-C02 (R14, FG-27): before any read
    user: dict = Depends(require_m2),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """A real payment to a subcontractor (SEC-01-C02, FG-27).

    CLAUDE.md §2.5/§7: every real money movement is in the ONE payment ledger
    (FLOW-006). Until W0-05 builds the Payment Core, that ledger is ``finance_payments``
    (IMPLEMENTATION_WAVES.md W0-05: "един finance_payments write service"). So a payment
    is accepted ONLY when its cash/bank account resolves and the Outflow row is written
    to ``finance_payments``; otherwise 409 BEFORE any write — never a payment that
    exists only in ``subcontractor_payments``. ``subcontractor_payments`` stays the
    package's allocation record (the row points to its ledger row), not a second ledger.
    SEC-01-C03: ``amount`` must be a finite number > 0 and ``vat_amount`` finite >= 0
    (422 before any read or write); an ``Idempotency-Key`` replays the original payment
    instead of writing a second Outflow (``app/permissions/money_input.py``).
    П2 step 2 (Р117): the Outflow row is written by the Payment Core (``record_payment``,
    one canonical AuditEvent). Р118: above the firm's limit the payment waits for a second
    person — 202 with a pending approval, nothing else written; the same body again with
    ``approval_id`` (approved by another person) pays. Reversal:
    ``POST /subcontractor-payments/{payment_id}/reversal``.
    """
    amount = money_value(data.get("amount"))
    vat_raw = data.get("vat_amount")
    vat_amount = round(money_value(vat_raw, "vat_amount", allow_zero=True), 2) \
        if vat_raw is not None else 0.0  # input VAT (без ДДС amount stays in `amount`)
    # SUB-ADV-01 (R39): the advance is its own record (POST .../advances, Owner/Accountant);
    # an ordinary payment can never be booked as one.
    if data.get("payment_type") == ADVANCE_KIND:
        raise HTTPException(status_code=422, detail={
            "error_code": "ADVANCE_NOT_A_PAYMENT",
            "message": "Авансът се дава с отделния запис „Аванс към подизпълнител“"})
    # SUB-ADV-01 (FLOW-021, CLAUDE §7): the part of the act settled by an earlier advance is
    # deducted EXPLICITLY (``advance_deducted``), on a named act — never silently netted.
    ded_raw = data.get("advance_deducted")
    advance_deducted = round(money_value(ded_raw, "advance_deducted", allow_zero=True), 2) \
        if ded_raw is not None else 0.0
    if advance_deducted > 0 and data.get("act_id") is None:
        raise HTTPException(status_code=422, detail={
            "error_code": "ADVANCE_DEDUCTION_NEEDS_ACT",
            "message": "Авансът се приспада по конкретен потвърден акт (act_id)"})

    tenant = _tenant(user)
    org_id = user["org_id"]
    pkg_id = data.get("package_id")
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": org_id})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await project_in_tenant(tenant, pkg.get("project_id"))  # SEC-01-C03-B (FG-29)

    now = datetime.now(timezone.utc).isoformat()

    # Resolve cash/bank account for the outflow (default = first Cash account = Каса)
    req_account_id = data.get("account_id")
    if req_account_id:
        account = await tenant.financial_accounts.find_one({"id": req_account_id, "org_id": org_id})
        if not account:
            raise HTTPException(status_code=404, detail="Сметката не е намерена")
    else:
        account = await tenant.financial_accounts.find_one({"org_id": org_id, "account_type": "Cash"})
    if not account:
        # FG-27: no account -> no ledger row -> no payment (nothing is written).
        raise HTTPException(status_code=409, detail={
            "error_code": "PAYMENT_LEDGER_ACCOUNT_REQUIRED",
            "message": "Плащането трябва да мине през платежния регистър: изберете "
                       "сметка (Каса/Банка)"})
    account_id = account["id"]

    # SEC-01-C03-D (FG-90, FLOW-021 "плащане над измереното без Approval"): a named act must
    # be a CONFIRMED act of this package; the cap itself is reserved atomically below.
    act_id = data.get("act_id")
    act = None
    if act_id is not None:
        act = await _confirmed_act(tenant, act_id, pkg_id)

    # Р118 (FIXES_2026-11-16 Q3): the firm's limit — read-only, before the key is taken.
    ctx = _pay_ctx(user, tenant)
    request = _without_approval(data)
    gate = await payment_core.approval_gate(
        ctx, action=PAYMENT_ACTION, amount=amount, request=request,
        approval_id=data.get("approval_id"), idempotency_key=idempotency_key)

    mw = await MoneyWrite.begin(user, PAYMENT_ACTION, idempotency_key, data)
    if mw.replay_id:            # the same request again: the original payment, no new row
        return _replay_pending(mw) or await _paid_answer(ctx, mw.replay_id)
    key = idempotency_key.strip()
    if gate.must_ask:
        return await _ask_second_person(
            mw, ctx, gate, action=PAYMENT_ACTION, amount=amount,
            currency=pkg.get("currency", "EUR"), request=request, key=key, subject={
                "type": "subcontractor_payment", "package_id": pkg_id, "act_id": act_id,
                "project_id": pkg["project_id"], "subcontractor_id": pkg["subcontractor_id"],
                "account_id": account_id})

    payment = {
        "id": mw.new_id("subcontractor_payment"), "org_id": org_id,
        "project_id": pkg["project_id"], "subcontractor_id": pkg["subcontractor_id"],
        "package_id": pkg_id, "act_id": data.get("act_id"),
        "payment_no": await _get_next_pay_no(org_id),
        "payment_date": data.get("payment_date", now[:10]),
        "amount": amount, "vat_amount": vat_amount, "currency": pkg.get("currency", "EUR"),
        "payment_type": data.get("payment_type", "partial"),
        "payment_method": data.get("payment_method", "bank"),
        "notes": data.get("notes", ""),
        "status": "completed",
        "kind": PAYMENT_KIND,
        "advance_deducted": advance_deducted,
        "account_id": account_id,
        "created_at": now,
    }
    if gate.approval_id:
        payment["approval_id"] = gate.approval_id

    # The ledger row first (FG-27): the cash outflow from the chosen account (Каса/Банка)
    # in finance_payments; the package's allocation record points to it.
    ledger_id = mw.new_id("finance_payment")
    payment["finance_payment_id"] = ledger_id
    async with mw:
        await _write_subcontractor_payment(mw, tenant, user, pkg, account, payment, ledger_id, now,
                                           act=act, ctx=ctx, key=key,
                                           approval_id=gate.approval_id)
        mw.result_id = payment["id"]
    # F-69-01: the STORED allocation row — a concurrent retry of the same key that lost the
    # insert answers with the same payment (same payment_no) as the one that won it.
    return await _paid_answer(ctx, payment["id"])


_COMMITTED = {"$ifNull": ["$committed_paid_total", {"$ifNull": ["$paid_total", 0]}]}
_RESERVED_IDS = {"$ifNull": ["$cap_reservations", []]}   # F-69-03 (#69)
_ADV_TOTAL = {"$ifNull": ["$advance_total", 0]}
_ADV_DEDUCTED = {"$ifNull": ["$advance_deducted_total", 0]}
# SUB-ADV-01-B (FG-103): two phases. A reservation is PENDING until the rows it stands for
# exist; only then is it confirmed into the counters above (each confirmation recognised by
# its durable, key-derived id, so a retry never confirms twice). A crash in between leaves a
# pending amount — it holds headroom (cap) but is never deductible, never cost, never paid.
_ADV_PENDING = {"$ifNull": ["$advance_pending_total", 0]}
_DED_PENDING = {"$ifNull": ["$advance_deduction_pending_total", 0]}
_ADV_CONFIRMED_IDS = {"$ifNull": ["$advance_confirmed", []]}
_DED_CONFIRMED_IDS = {"$ifNull": ["$advance_deduction_confirmed", []]}
# П2 step 2: an advance being reversed is first HELD — taken out of ``advance_total`` (never
# deductible again) into this counter, which still counts as taken until the ledger row is
# reversed; then it is released.
_ADV_REV_PENDING = {"$ifNull": ["$advance_reversal_pending_total", 0]}
# F-76-01: the money already taken on for the package, counted once:
#   advances given or reserved, not yet deducted  (advance_total + pending - deducted - deduction pending)
# + committed_paid_total                          (ordinary payments + every deduction, pending or not)
# A deduction moves an amount from the first term to the second: the sum does not change.
_TAKEN = {"$add": [{"$subtract": [{"$add": [_ADV_TOTAL, _ADV_PENDING, _ADV_REV_PENDING]},
                                  {"$add": [_ADV_DEDUCTED, _DED_PENDING]}]}, _COMMITTED]}
_CONTRACT = {"$ifNull": ["$contract_total", 0]}


def _within_contract(extra) -> dict:
    """``_TAKEN + extra <= contract_total``; a package without a contract value has no
    advances (FG-114 refuses them) and keeps the certified cap only."""
    return {"$or": [{"$lte": [_CONTRACT, 0]},
                    {"$lte": [{"$add": [_TAKEN, extra]}, {"$add": [_CONTRACT, _CENT]}]}]}
_CENT = 0.005

# SUB-ADV-01 — kinds of rows in ``subcontractor_payments`` (the package's allocation record;
# the cash itself is ONE row in ``finance_payments``, FLOW-006). A row without ``kind`` is
# a legacy ordinary payment.
PAYMENT_KIND = "payment"
ADVANCE_KIND = "advance"
# П2 step 2: the actions (Permission Service + MoneyWrite key registry + approval binding)
PAYMENT_ACTION = "finance.subcontractor_payment.create"
ADVANCE_ACTION = "finance.subcontractor_advance.create"
PAYMENT_REVERSE_ACTION = "finance.subcontractor_payment_reversal.execute"
ADVANCE_REVERSE_ACTION = "finance.subcontractor_advance_reversal.execute"
NOT_ADVANCE = {"kind": {"$ne": ADVANCE_KIND}}


async def _retention_matured(tenant, pkg_id: str) -> float:
    """BOT4-27 (FLOW-004 „падеж“): the retention of the confirmed acts whose due date has
    come — payable like the rest. Without a due date it stays held."""
    today = datetime.now(timezone.utc).date().isoformat()
    rows = await tenant.subcontractor_acts.find(
        {"package_id": pkg_id, "status": "confirmed", "retention_due_date": {"$lte": today}},
        {"_id": 0, "retention_amount": 1}).to_list(None)
    return round(sum(float(r.get("retention_amount") or 0) for r in rows), 2)


def _retention_held(matured: float) -> dict:
    """The retention still held on the package, as an expression of ``retention_held_total``
    (read in the same atomic update as ``certified_total``)."""
    return {"$max": [0, {"$subtract": [{"$ifNull": ["$retention_held_total", 0]}, matured]}]}


def _payable(certified: float, pkg: Optional[dict], matured: float = 0.0) -> float:
    """What is still owed on the package: certified - paid - advance deducted (>= 0).
    RC90 WP-12: minus the retention held (FLOW-021 „ретенции“) — payable once it is due."""
    pkg = pkg or {}
    return max(0.0, round(float(certified or 0) - float(pkg.get("paid_total") or 0)
                          - float(pkg.get("advance_deducted_total") or 0)
                          - max(0.0, float(pkg.get("retention_held_total") or 0) - matured), 2))


def _act_retention(data: dict, certified_total: float) -> dict:
    """RC90 WP-12 (FLOW-021 „ретенции“, FLOW-004): ``retention_percent`` (0–100) or
    ``retention_amount`` (≤ the act value) and ``retention_due_date`` → the act's
    ``retention_*`` fields and ``net_payable`` (certified − retention). 422 on a bad value."""
    pct, amount, due = data.get("retention_percent"), data.get("retention_amount"), data.get("retention_due_date")
    out = {}
    for f, v in (("retention_percent", pct), ("retention_amount", amount)):
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0:
            raise HTTPException(status_code=422, detail={
                "error_code": "RETENTION_INVALID", "message": "Задържането е число ≥ 0", "field": f})
    if pct is not None and amount is not None:
        raise HTTPException(status_code=422, detail={
            "error_code": "RETENTION_INVALID", "message": "Задържане в % или сума, не и двете"})
    if pct is not None:
        if pct > 100:
            raise HTTPException(status_code=422, detail={
                "error_code": "RETENTION_INVALID", "message": "Задържането е между 0 и 100 %"})
        out["retention_percent"] = float(pct)
        out["retention_amount"] = round(float(certified_total) * float(pct) / 100, 2)
    elif amount is not None:
        if amount > float(certified_total) + 0.005:
            raise HTTPException(status_code=422, detail={
                "error_code": "RETENTION_EXCEEDS_ACT",
                "message": "Задържането е повече от стойността на акта"})
        out["retention_amount"] = round(float(amount), 2)
    if due is not None:
        try:
            datetime.strptime(str(due), "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=422, detail={
                "error_code": "RETENTION_INVALID", "message": "Падежът е ГГГГ-ММ-ДД",
                "field": "retention_due_date"})
        out["retention_due_date"] = str(due)
    if out:
        out["net_payable"] = round(float(certified_total) - float(out.get("retention_amount") or 0), 2)
    return out


async def _confirmed_act(tenant, act_id: str, pkg_id: str) -> dict:
    act = await tenant.subcontractor_acts.find_one(
        {"id": act_id, "package_id": pkg_id},
        {"_id": 0, "id": 1, "status": 1, "certified_total": 1, "act_no": 1, "package_id": 1})
    if not act:
        raise HTTPException(status_code=404, detail="Act not found in this package")
    if act.get("status") != "confirmed":
        raise HTTPException(status_code=409, detail={
            "error_code": "PAYMENT_ACT_NOT_CONFIRMED",
            "message": "Плаща се само по потвърден акт"})
    return act


async def _reserve_within_certified(tenant, pkg_id: str, amount: float, reservation_id: str,
                                    deducted: float = 0.0, act: Optional[dict] = None) -> None:
    """One atomic, conditional update of the package (R40: the cap is per package).

    ``committed_paid_total`` = ordinary payments + advance deducted on acts. It grows by
    ``amount + deducted`` only if ALL hold, in the same update (two requests under different
    keys can never both pass):

      * committed + amount + deducted <= certified_total   (FG-90, PAYMENT_EXCEEDS_CERTIFIED)
        minus the retention still held (BOT4-27)           (PAYMENT_EXCEEDS_RETENTION)
      * deducted <= advance_total (confirmed) - deducted - deductions pending
                                                         (ADVANCE_DEDUCTION_EXCEEDS_OUTSTANDING)
      * deducted + pending on this act + deducted <= the act's certified total
                                                         (ADVANCE_DEDUCTION_EXCEEDS_ACT)
      * F-76-01: outstanding advance (incl. pending) + committed + amount <= contract_total
                                                         (PAYMENT_EXCEEDS_PACKAGE_VALUE)

    FG-103: the deduction is reserved as PENDING (``advance_deduction_pending_total`` and
    ``advance_deduction_pending_by_act``); ``_confirm_deduction`` moves it into
    ``advance_deducted_total`` once it is written on the act. Only a CONFIRMED advance can be
    deducted (``advance_total``; a pending advance never).

    The advance itself never enters ``committed_paid_total``: it is not a payment for a
    measured quantity (R39) and is not an overpayment under FG-90.

    SEC-01-C03 addendum C (Codex F-69-03, #69): the reservation carries ``reservation_id``
    (``cap_reservations``); a retry of the same key that finds its id changes nothing."""
    already = {"$in": [reservation_id, _RESERVED_IDS]}

    def once(field_expr, new_value):        # unchanged when this id is already reserved
        return {"$cond": [already, field_expr, new_value]}
    matured = await _retention_matured(tenant, pkg_id)
    conds = [{"$lte": [{"$add": [_COMMITTED, amount + deducted]},
                       {"$add": [{"$subtract": [{"$ifNull": ["$certified_total", 0]},
                                                _retention_held(matured)]}, _CENT]}]},
             # F-76-01: the contract headroom holds for an ordinary payment too (the deducted
             # part only moves from the outstanding advance into committed).
             _within_contract(amount)]
    sets = {"committed_paid_total": once(_COMMITTED, {"$round": [
                {"$add": [_COMMITTED, amount + deducted]}, 2]}),
            "cap_reservations": once(_RESERVED_IDS, {"$concatArrays": [_RESERVED_IDS,
                                                                       [reservation_id]]})}
    if deducted > 0:
        by_act = {"$ifNull": ["$advance_deducted_by_act.%s" % act["id"], 0]}
        ppath = "advance_deduction_pending_by_act.%s" % act["id"]
        pend_act = {"$ifNull": ["$" + ppath, 0]}
        conds.append({"$lte": [deducted, {"$add": [{"$subtract": [
            {"$subtract": [_ADV_TOTAL, _ADV_DEDUCTED]}, _DED_PENDING]}, _CENT]}]})
        conds.append({"$lte": [{"$add": [by_act, pend_act, deducted]},
                               float(act.get("certified_total") or 0) + _CENT]})
        sets["advance_deduction_pending_total"] = once(_DED_PENDING, {"$round": [
            {"$add": [_DED_PENDING, deducted]}, 2]})
        sets[ppath] = once(pend_act, {"$round": [{"$add": [pend_act, deducted]}, 2]})
    res = await tenant.subcontractor_packages.update_one(
        {"id": pkg_id, "$or": [{"cap_reservations": reservation_id},
                               {"$expr": {"$and": conds}}]}, [{"$set": sets}])
    if res.matched_count:
        return
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id}, {"_id": 0}) or {}
    if deducted > 0:
        outstanding = (float(pkg.get("advance_total") or 0)
                       - float(pkg.get("advance_deducted_total") or 0)
                       - float(pkg.get("advance_deduction_pending_total") or 0))
        if deducted > outstanding + _CENT:
            raise HTTPException(status_code=409, detail={
                "error_code": "ADVANCE_DEDUCTION_EXCEEDS_OUTSTANDING",
                "message": "Приспаднатият аванс надвишава неприспаднатия остатък на аванса "
                           "(остатък %.2f)" % max(0.0, outstanding)})
        done = float((pkg.get("advance_deducted_by_act") or {}).get(act["id"]) or 0) \
            + float((pkg.get("advance_deduction_pending_by_act") or {}).get(act["id"]) or 0)
        if done + deducted > float(act.get("certified_total") or 0) + _CENT:
            raise HTTPException(status_code=409, detail={
                "error_code": "ADVANCE_DEDUCTION_EXCEEDS_ACT",
                "message": "Приспаднатият аванс надвишава удостовереното по акта"})
    taken = (float(pkg.get("advance_total") or 0) + float(pkg.get("advance_pending_total") or 0)
             + float(pkg.get("advance_reversal_pending_total") or 0)
             - float(pkg.get("advance_deducted_total") or 0)
             - float(pkg.get("advance_deduction_pending_total") or 0)
             + float(pkg.get("committed_paid_total") or pkg.get("paid_total") or 0))
    contract = float(pkg.get("contract_total") or 0)
    committed = float(pkg.get("committed_paid_total") or pkg.get("paid_total") or 0)
    over_certified = committed + amount + deducted > float(pkg.get("certified_total") or 0) + _CENT
    if contract > 0 and taken + amount > contract + _CENT and not over_certified:
        raise HTTPException(status_code=409, detail={
            "error_code": "PAYMENT_EXCEEDS_PACKAGE_VALUE",
            "message": "Плащането заедно с неприспаднатия аванс надвишава договорната стойност "
                       "на пакета; приспаднете аванса изрично по акта"})
    held = max(0.0, float(pkg.get("retention_held_total") or 0) - matured)
    if held > 0 and not over_certified \
            and committed + amount + deducted > float(pkg.get("certified_total") or 0) - held + _CENT:
        raise HTTPException(status_code=409, detail={
            "error_code": "PAYMENT_EXCEEDS_RETENTION",
            "message": "По пакета са задържани %.2f до падежа им; сега могат да се платят най-много "
                       "%.2f" % (held, max(0.0, float(pkg.get("certified_total") or 0) - held
                                           - committed))})
    raise HTTPException(status_code=409, detail={
        "error_code": "PAYMENT_EXCEEDS_CERTIFIED",
        "message": "Плащането надвишава актуваното (сертифицираното) по пакета; "
                   "над измереното се плаща само с одобрение (FLOW-021)"})


async def _confirm_deduction(tenant, pkg_id: str, act_id: str, deducted: float,
                             deduction_id: str) -> None:
    """FG-103 phase 2: the deduction is on the act -> move it from pending into
    ``advance_deducted_total`` / ``advance_deducted_by_act``. One conditional update keyed by
    the deduction's durable id (``advance_deduction_confirmed``): never twice."""
    path = "advance_deducted_by_act.%s" % act_id
    ppath = "advance_deduction_pending_by_act.%s" % act_id
    await tenant.subcontractor_packages.update_one(
        {"id": pkg_id, "advance_deduction_confirmed": {"$ne": deduction_id}},
        [{"$set": {
            "advance_deduction_pending_total": {"$round": [
                {"$max": [0, {"$subtract": [_DED_PENDING, deducted]}]}, 2]},
            ppath: {"$round": [{"$max": [0, {"$subtract": [
                {"$ifNull": ["$" + ppath, 0]}, deducted]}]}, 2]},
            "advance_deducted_total": {"$round": [{"$add": [_ADV_DEDUCTED, deducted]}, 2]},
            path: {"$round": [{"$add": [{"$ifNull": ["$" + path, 0]}, deducted]}, 2]},
            "advance_deduction_confirmed": {"$concatArrays": [_DED_CONFIRMED_IDS,
                                                              [deduction_id]]},
        }}])


async def _confirm_advance(tenant, pkg_id: str, amount: float, advance_id: str) -> None:
    """FG-103 phase 2: the ledger row, the advance row and the AuditEvent exist -> the advance
    becomes deductible (pending -> ``advance_total``). Keyed by the advance's durable id
    (``advance_confirmed``): never twice."""
    await tenant.subcontractor_packages.update_one(
        {"id": pkg_id, "advance_confirmed": {"$ne": advance_id}},
        [{"$set": {
            "advance_pending_total": {"$round": [
                {"$max": [0, {"$subtract": [_ADV_PENDING, amount]}]}, 2]},
            "advance_total": {"$round": [{"$add": [_ADV_TOTAL, amount]}, 2]},
            "advance_confirmed": {"$concatArrays": [_ADV_CONFIRMED_IDS, [advance_id]]},
        }}])


async def _refresh_package_totals(tenant, pkg_id: str, now: str) -> None:
    """The package's visible totals (SUB-ADV-01 §4) from its rows and its counters.

    paid_total        ordinary payments (cash), advances excluded;
    advance_total     advances given (cash) — counter, CONFIRMED advances only (FG-103);
    advance_deducted_total  advance deducted on acts — counter, CONFIRMED deductions only;
    advance_pending_total / advance_deduction_pending_total  reserved, not yet confirmed
                      (an interrupted request; its retry with the same key confirms it);
    advance_outstanding     advance_total - advance_deducted_total;
    payable_total     certified - paid - advance deducted - retention still held (>= 0);
    cash_out_total    the whole cash flow to the package: advances + ordinary payments
                      (= аванс + плащания по актове бруто − приспаднато)."""
    # FG-105 (#69): summed in the database — every payment of the package is counted.
    agg = await tenant.subcontractor_payments.aggregate([
        {"$match": {"package_id": pkg_id, "status": "completed", **NOT_ADVANCE}},
        {"$group": {"_id": None, "total": {"$sum": "$amount"}}},
    ]).to_list(1)
    paid = round(float(agg[0]["total"]) if agg else 0.0, 2)
    held = _retention_held(await _retention_matured(tenant, pkg_id))          # BOT4-27
    await tenant.subcontractor_packages.update_one({"id": pkg_id}, [{"$set": {
        "paid_total": paid,
        "advance_total": {"$round": [_ADV_TOTAL, 2]},
        "advance_deducted_total": {"$round": [_ADV_DEDUCTED, 2]},
        "advance_pending_total": {"$round": [_ADV_PENDING, 2]},
        "advance_deduction_pending_total": {"$round": [_DED_PENDING, 2]},
        "advance_outstanding": {"$round": [{"$subtract": [_ADV_TOTAL, _ADV_DEDUCTED]}, 2]},
        "payable_total": {"$max": [0, {"$round": [{"$subtract": [
            {"$subtract": [{"$ifNull": ["$certified_total", 0]}, paid]},
            {"$add": [_ADV_DEDUCTED, held]}]}, 2]}]},
        "cash_out_total": {"$round": [{"$add": [_ADV_TOTAL, paid]}, 2]},
        "updated_at": now,
    }}])


async def _record_act_deduction(mw, tenant, user, act: dict, deducted: float,
                                payment_id: Optional[str], now: str, reason: str = "", *,
                                reservation_id: str) -> None:
    """The deduction, visible ON the act (``advance_deducted`` + one entry in
    ``advance_deductions``) and as an AuditEvent; each done once per Idempotency-Key."""
    entry = {"id": mw.new_id("advance_deduction"), "amount": deducted,
             "subcontractor_payment_id": payment_id, "reason": reason,
             "by_user_id": user["id"], "at": now}
    # FG-103: conditional on the entry's durable id — a retry after a crash between this
    # update and its step bookkeeping never adds the deduction to the act twice.
    await mw.step("act_deduction", lambda: tenant.subcontractor_acts.update_one(
        {"id": act["id"], "advance_deductions.id": {"$ne": entry["id"]}},
        {"$inc": {"advance_deducted": deducted}, "$push": {"advance_deductions": entry},
         "$set": {"updated_at": now}}))
    await mw.step("audit_deduction", lambda: log_audit(
        user["org_id"], user["id"], user.get("email", ""), "subcontractor_advance_deducted",
        "subcontractor_act", act["id"], {"amount": deducted, "deduction_id": entry["id"],
                                         "subcontractor_payment_id": payment_id,
                                         "reason": reason},
        entry_id=mw.new_id("audit_advance_deduction")))      # F-76-02: exactly one row
    await mw.step("confirm_deduction", lambda: _confirm_deduction(
        tenant, act["package_id"], act["id"], deducted, reservation_id))


async def _write_subcontractor_payment(mw, tenant, user, pkg, account, payment, ledger_id, now,
                                       act: Optional[dict] = None, *, ctx, key: str,
                                       approval_id: Optional[str] = None):
    """The writes of one subcontractor payment; each one done once per Idempotency-Key.
    Р118: an approved request first uses its approval (atomic, once per key); a refusal of
    the cap before any money moved gives the approval back."""
    org_id, pkg_id, amount = user["org_id"], payment["package_id"], payment["amount"]
    deducted = float(payment.get("advance_deducted") or 0)
    account_id = account["id"]
    # SEC-01-C03-D (FG-90): the FIRST write reserves the amount against the package's
    # certified total, atomically (one conditional update: two payments under different keys
    # cannot both pass). Over the cap -> 409, nothing written. FLOW-021 allows more only with
    # an Approval (W0-07), which does not exist yet -> refused. Done once per key.
    # SUB-ADV-01: the advance deducted on the act is reserved in the SAME update; F-69-03: the
    # reservation carries the payment's key-derived id (a retry never reserves twice).
    if approval_id:
        await payment_core.use_approval(ctx, approval_id, key)
    try:
        await mw.step("reserve", lambda: _reserve_within_certified(tenant, pkg_id, amount,
                                                                   payment["id"], deducted, act))
    except HTTPException:
        if approval_id:
            await payment_core.release_approval(ctx, approval_id, key)
        raise
    # П2 step 2: the ledger row through the Payment Core — the same document as before,
    # one atomic insert with _id = the key-derived id (SEC-01-C03-C, F-69-01), + its event.
    await payment_core.record_payment(
        ctx, direction="Outflow", amount=amount, currency=pkg.get("currency", "EUR"),
        date=payment["payment_date"], method=account.get("account_type", "Cash"),
        account_id=account_id,
        counterparty_name=pkg.get("subcontractor_name") or "Подизпълнител",
        reference=payment["payment_no"], note="Подизпълнител/бригада плащане",
        extra={"project_id": pkg["project_id"], "subcontractor_payment_id": payment["id"]},
        payment_id=ledger_id, idempotency_key=key, source="subcontractor_payment",
        source_ref={"subcontractor_payment_id": payment["id"], "package_id": pkg_id,
                    "act_id": payment.get("act_id")},
        insert_once=True, now=now, approval_id=approval_id)
    async with mw.insert_once():
        await tenant.subcontractor_payments.insert_one(mw.unique(payment))
    await mw.step("audit", lambda: log_audit(
        org_id, user["id"], user.get("email", ""), "subcontractor_payment_created",
        "payment", ledger_id, {"amount": amount, "package_id": pkg_id,
                               "subcontractor_payment_id": payment["id"],
                               "account_id": account_id,
                               "advance_deducted": deducted},
        entry_id=mw.new_id("audit_payment")))      # F-76-02: exactly one row (as #69)
    if deducted > 0:
        await _record_act_deduction(mw, tenant, user, act, deducted, payment["id"], now,
                                    reservation_id=payment["id"])

    # Package totals (SUB-ADV-01: advances are not counted in paid_total)
    await _refresh_package_totals(tenant, pkg_id, now)


@router.get("/subcontractor-payments")
async def list_subcontractor_payments(
    request: Request = None,                    # SUB-ADV-01 (FG-128); None = direct call
    _sec02: dict = Depends(require_finance_read(
        "finance.subcontractor_payment.read", module="M2", resource_type="subcontractor_payment")),  # SEC-02 (R20-1): before any read
    project_id: Optional[str] = None, package_id: Optional[str] = None, user: dict = Depends(require_m2)):
    tenant = _tenant(user)
    q = {"org_id": user["org_id"]}
    if project_id: q["project_id"] = project_id
    if package_id: q["package_id"] = package_id
    if not await advance_visible(request, user):          # FG-128: no advance rows
        q.update(NOT_ADVANCE)
        rows = await tenant.subcontractor_payments.find(q, {"_id": 0}).sort("created_at", -1).to_list(200)
        return [_strip(r, {"advance_deducted"}) for r in rows]
    return await tenant.subcontractor_payments.find(q, {"_id": 0}).sort("created_at", -1).to_list(200)


# ═══════════════════════════════════════════════════════════════════
# SUB-ADV-01 — ADVANCE TO A SUBCONTRACTOR, DEDUCTED EXPLICITLY ON ACTS
# ═══════════════════════════════════════════════════════════════════
# R39 (Krum 07.11.2026): an advance is its own record, through the ONE payment ledger
# (FLOW-006), deducted from the following acts, its remainder tracked; only Owner or
# Accountant give it. R40: the payment cap is per package. FLOW-021 forbids "аванс без
# прихващане/остатък"; CLAUDE §7 forbids automatic netting — the deduction is an explicit
# action on an act (``advance_deducted`` on a payment, or the deduction endpoint below).

ADVANCE_ROLES = ("Owner", "Accountant")          # R39 — legacy role strings (off/shadow)
_REASON_MAX = 500
_FORBIDDEN_CHARS = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u061c",
                    "\u200e", "\u200f", *[chr(c) for c in range(0x202a, 0x202f)],
                    *[chr(c) for c in range(0x2066, 0x206a)]}


def _reason(value, field: str = "reason", required: bool = True) -> str:
    """A short human reason: text, at most 500 characters, no control/bidi/zero-width
    characters (the PAY-01 rule for reasons); else 422 before any write."""
    if value is None and not required:
        return ""
    text = value.strip() if isinstance(value, str) else None
    bad = (text is None or (required and not text) or len(text) > _REASON_MAX
           or any((ord(ch) < 32 and ch not in "\t") or ord(ch) == 127 or ch in _FORBIDDEN_CHARS
                  for ch in text))
    if bad:
        raise HTTPException(status_code=422, detail={
            "error_code": "REASON_INVALID",
            "message": "Причината е задължителна: текст до %d знака без контролни знаци"
                       % _REASON_MAX})
    return text


_ADV_RESERVED_IDS = {"$ifNull": ["$advance_reservations", []]}


async def _reserve_advance(tenant, pkg_id: str, amount: float, advance_id: str) -> None:
    """FG-114: add ``amount`` to ``advance_total`` only if, in the same update,

        (advance_total - advance_deducted_total)   advance not yet deducted
      + advance_pending_total                      advances reserved, not yet confirmed
      + committed_paid_total                       ordinary payments + advance deducted
      + amount                                     <= contract_total (cent tolerance).

    The deducted part of the advance is counted once (inside committed), so the left side is
    the whole money already taken on for the package. The reservation carries the advance's
    key-derived id (``advance_reservations``, as F-69-03): a retry of the same key that finds
    it changes nothing. Over the cap -> 409 ADVANCE_EXCEEDS_PACKAGE_VALUE, nothing written."""
    already = {"$in": [advance_id, _ADV_RESERVED_IDS]}
    taken = {"$add": [_TAKEN, amount]}        # F-76-01: the same headroom as the payments
    res = await tenant.subcontractor_packages.update_one(
        {"id": pkg_id, "$or": [
            {"advance_reservations": advance_id},
            {"$expr": {"$lte": [taken, {"$add": [{"$ifNull": ["$contract_total", 0]}, _CENT]}]}}]},
        [{"$set": {
            # FG-103: PENDING until the rows exist (``_confirm_advance``)
            "advance_pending_total": {"$cond": [already, _ADV_PENDING,
                                                {"$round": [{"$add": [_ADV_PENDING, amount]}, 2]}]},
            "advance_reservations": {"$cond": [already, _ADV_RESERVED_IDS, {"$concatArrays": [
                _ADV_RESERVED_IDS, [advance_id]]}]},
        }}])
    if res.matched_count == 0:
        raise HTTPException(status_code=409, detail={
            "error_code": "ADVANCE_EXCEEDS_PACKAGE_VALUE",
            "message": "Авансът заедно с поетите задължения по пакета надвишава договорната "
                       "стойност на пакета"})


@router.post("/subcontractor-packages/{pkg_id}/advances", status_code=201)
async def create_subcontractor_advance(
    pkg_id: str,
    data: dict,
    _adv: dict = Depends(require_money_write(
        "finance.subcontractor_advance.create", module="M2",
        resource_type="subcontractor_advance", roles=ADVANCE_ROLES)),  # R39: before any read
    user: dict = Depends(require_m2),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """An advance to the subcontractor of a package (SUB-ADV-01, R39).

    Body: ``amount`` (finite > 0), ``reason`` (required), ``advance_date``, ``account_id``
    (default: the first Cash account), ``notes``. The cash is ONE Outflow row in
    ``finance_payments`` (FLOW-006); the package's record is a ``subcontractor_payments`` row
    with ``kind = "advance"`` that points to it (``finance_payment_id``) and the ledger row
    points back (``subcontractor_payment_id``) — so a finance reversal of it is refused with
    409 SOURCE_MODULE_REVERSAL_REQUIRED (FG-45, PR #70) until the module reverses it.
    FG-114: the advance is first reserved against the package's contract value (atomic,
    ``_reserve_advance``); a package without a contract value -> 422. The advance is not
    an ordinary payment: it is not capped by the certified total (FG-90) and does not enter
    ``committed_paid_total``; it is deducted later, explicitly, on acts.
    Idempotency-Key required (R29); AuditEvent ``subcontractor_advance_created``.
    П2 step 2: the Outflow row through the Payment Core (+ canonical event). Р118
    (FIXES_2026-11-16 Q3): above the firm's limit the advance waits for a second person
    (202), as a payment. Reversal: ``POST .../advances/{advance_id}/reversal``.
    """
    amount = round(money_value(data.get("amount")), 2)
    reason = _reason(data.get("reason"))
    tenant = _tenant(user)
    org_id = user["org_id"]
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": org_id})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await project_in_tenant(tenant, pkg.get("project_id"))
    if pkg.get("status") in ("draft", "closed"):
        raise HTTPException(status_code=409, detail={
            "error_code": "ADVANCE_PACKAGE_NOT_ACTIVE",
            "message": "Аванс се дава само по потвърден, незатворен пакет"})
    contract_total = pkg.get("contract_total")
    if not isinstance(contract_total, (int, float)) or isinstance(contract_total, bool) \
            or not contract_total > 0:
        # FG-114: an advance is tied to a contract/scope (FLOW-006); with no contract value
        # there is nothing to deduct it from (FLOW-021) -> refused before any write.
        raise HTTPException(status_code=422, detail={
            "error_code": "ADVANCE_PACKAGE_VALUE_REQUIRED",
            "message": "Пакетът няма договорна стойност — авансът няма към какво да се прихване"})
    req_account_id = data.get("account_id")
    if req_account_id:
        account = await tenant.financial_accounts.find_one({"id": req_account_id, "org_id": org_id})
        if not account:
            raise HTTPException(status_code=404, detail="Сметката не е намерена")
    else:
        account = await tenant.financial_accounts.find_one({"org_id": org_id, "account_type": "Cash"})
    if not account:
        raise HTTPException(status_code=409, detail={
            "error_code": "PAYMENT_LEDGER_ACCOUNT_REQUIRED",
            "message": "Авансът трябва да мине през платежния регистър: изберете "
                       "сметка (Каса/Банка)"})

    ctx = _pay_ctx(user, tenant)
    request = {**_without_approval(data), "package_id": pkg_id}
    gate = await payment_core.approval_gate(
        ctx, action=ADVANCE_ACTION, amount=amount, request=request,
        approval_id=data.get("approval_id"), idempotency_key=idempotency_key)

    mw = await MoneyWrite.begin(user, ADVANCE_ACTION, idempotency_key,
                                {**data, "package_id": pkg_id})
    if mw.replay_id:
        return _replay_pending(mw) or await _paid_answer(ctx, mw.replay_id)
    key = idempotency_key.strip()
    if gate.must_ask:
        return await _ask_second_person(
            mw, ctx, gate, action=ADVANCE_ACTION, amount=amount,
            currency=pkg.get("currency", "EUR"), request=request, key=key, subject={
                "type": "subcontractor_advance", "package_id": pkg_id,
                "project_id": pkg["project_id"], "subcontractor_id": pkg["subcontractor_id"],
                "account_id": account["id"], "reason": reason})

    now = datetime.now(timezone.utc).isoformat()
    advance = {
        "id": mw.new_id("subcontractor_advance"), "org_id": org_id,
        "project_id": pkg["project_id"], "subcontractor_id": pkg["subcontractor_id"],
        "package_id": pkg_id, "act_id": None,
        "kind": ADVANCE_KIND, "payment_type": ADVANCE_KIND,
        "payment_no": await _get_next_pay_no(org_id),
        "payment_date": data.get("advance_date") or now[:10],
        "amount": amount, "vat_amount": 0.0, "currency": pkg.get("currency", "EUR"),
        "payment_method": data.get("payment_method", "bank"),
        "reason": reason, "notes": data.get("notes", ""),
        "status": "completed", "account_id": account["id"],
        "created_by": user["id"], "created_at": now,
    }
    if gate.approval_id:
        advance["approval_id"] = gate.approval_id
    ledger_id = mw.new_id("finance_payment")
    advance["finance_payment_id"] = ledger_id
    async with mw:
        # FG-114: the FIRST write reserves the advance against the package's contract value,
        # atomically (one conditional update; concurrent advances under different keys can
        # never together pass the cap). Over it -> 409, nothing written.
        if gate.approval_id:
            await payment_core.use_approval(ctx, gate.approval_id, key)
        try:
            await mw.step("advance_reserve", lambda: _reserve_advance(tenant, pkg_id, amount,
                                                                      advance["id"]))
        except HTTPException:
            if gate.approval_id:
                await payment_core.release_approval(ctx, gate.approval_id, key)
            raise
        # П2 step 2: through the Payment Core — the same row as before (+ canonical event)
        await payment_core.record_payment(
            ctx, direction="Outflow", amount=amount, currency=pkg.get("currency", "EUR"),
            date=advance["payment_date"], method=account.get("account_type", "Cash"),
            account_id=account["id"],
            counterparty_name=pkg.get("subcontractor_name") or "Подизпълнител",
            reference=advance["payment_no"], note="Аванс към подизпълнител: %s" % reason,
            extra={"project_id": pkg["project_id"],
                   "subcontractor_payment_id": advance["id"],   # FG-45 origin (PR #70)
                   "subcontractor_advance": True},
            payment_id=ledger_id, idempotency_key=key, source="subcontractor_advance",
            source_ref={"subcontractor_payment_id": advance["id"], "package_id": pkg_id},
            insert_once=True, now=now, approval_id=gate.approval_id)
        async with mw.insert_once():
            await tenant.subcontractor_payments.insert_one(mw.unique(advance))
        await mw.step("audit", lambda: log_audit(
            org_id, user["id"], user.get("email", ""), "subcontractor_advance_created",
            "payment", ledger_id, {"amount": amount, "package_id": pkg_id, "reason": reason,
                                   "subcontractor_payment_id": advance["id"],
                                   "account_id": account["id"]},
            entry_id=mw.new_id("audit_advance_created")))       # F-76-02: exactly one row
        # FG-103: only now — ledger row, advance row and AuditEvent exist — is it deductible
        await mw.step("advance_confirm", lambda: _confirm_advance(tenant, pkg_id, amount,
                                                                  advance["id"]))
        await _refresh_package_totals(tenant, pkg_id, now)
        mw.result_id = advance["id"]
    return await _paid_answer(ctx, advance["id"])


@router.post("/subcontractor-acts/{act_id}/advance-deduction", status_code=201)
async def deduct_advance_on_act(
    act_id: str,
    data: dict,
    _ded: dict = Depends(require_money_write(
        "subcontract.advance_deduction.execute", module="M2",
        resource_type="subcontractor_act")),     # Owner/Admin/Accountant: before any read
    user: dict = Depends(require_m2),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Deduct advance on a confirmed act WITHOUT a cash payment (SUB-ADV-01 §2) — e.g. an
    act fully covered by the advance. Body: ``amount`` (finite > 0), ``reason`` (optional).
    The same atomic package reservation as a payment with ``advance_deducted`` (the deducted
    part settles the act and counts against the certified total, R40); written on the act
    and as an AuditEvent. No ledger row: no money moves. Idempotency-Key required (R29)."""
    amount = round(money_value(data.get("amount")), 2)
    reason = _reason(data.get("reason"), required=False)
    tenant = _tenant(user)
    act_row = await tenant.subcontractor_acts.find_one({"id": act_id, "org_id": user["org_id"]},
                                                       {"_id": 0, "package_id": 1})
    if not act_row:
        raise HTTPException(status_code=404, detail="Act not found")
    pkg_id = act_row["package_id"]
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id, "org_id": user["org_id"]},
                                                       {"_id": 0, "project_id": 1})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await project_in_tenant(tenant, pkg.get("project_id"))
    act = await _confirmed_act(tenant, act_id, pkg_id)

    mw = await MoneyWrite.begin(user, "subcontract.advance_deduction.execute", idempotency_key,
                                {**data, "act_id": act_id})
    if mw.replay_id:
        return await tenant.subcontractor_acts.find_one({"id": mw.replay_id}, {"_id": 0})
    now = datetime.now(timezone.utc).isoformat()
    async with mw:
        reservation_id = mw.new_id("advance_deduction_reservation")
        await mw.step("reserve", lambda: _reserve_within_certified(
            tenant, pkg_id, 0.0, reservation_id, amount, act))
        await _record_act_deduction(mw, tenant, user, act, amount, None, now, reason,
                                    reservation_id=reservation_id)
        await _refresh_package_totals(tenant, pkg_id, now)
        mw.result_id = act_id
    return await tenant.subcontractor_acts.find_one({"id": act_id}, {"_id": 0})


# ═══════════════════════════════════════════════════════════════════
# П2 step 2 — REVERSAL OF A SUBCONTRACTOR PAYMENT / ADVANCE (FLOW-006 §Корекции, Р23)
# ═══════════════════════════════════════════════════════════════════
# The ledger row is reversed by the ONE mechanism of the Payment Core (``reverse_payment``
# with ``owner_module="subcontractor"``: the original becomes ``reversed`` + one reversal
# row + one canonical event); this module keeps its obligation in step around that call
# (the plan's ``on_reversed``, П2 §4.4). Nothing is deleted or edited in place: the
# module's row becomes ``reversed`` with who / when / why. A finance caller is still
# refused (409 SOURCE_MODULE_REVERSAL_REQUIRED, FG-45) — it points here.
#   ordinary payment  ledger row reversed → the package's committed amount is released.
#                     FIXES_2026-11-16 Q1: only the CASH is reversed; an advance deducted
#                     with it stays deducted on the act.
#   advance           Р131 (Krum, Q78): only the part NOT yet deducted on acts is reversed
#                     (min(advance, the package's undeducted advance)); the deducted part
#                     stays on the act. That part is FIRST held off the deductible advance
#                     (so the advance is closed for further deduction), then the ledger row
#                     is reversed — fully, or partially (``reverse_payment_part``: one
#                     counted opposite row for the part) — then the hold released. Nothing
#                     left to reverse (fully deducted) → 409 ADVANCE_FULLY_DEDUCTED.
# Р119: above the firm's limit (Р118) the reversal waits for a second person (202).

_REV_PENDING_IDS = {"$ifNull": ["$advance_reversal_holds", []]}
_REV_RELEASED_IDS = {"$ifNull": ["$advance_reversal_released", []]}
_CAP_RELEASES = {"$ifNull": ["$cap_releases", []]}


async def _release_committed(tenant, pkg_id: str, amount: float, payment_id: str) -> None:
    """The reversed cash leaves ``committed_paid_total`` (the cap of FG-90 / F-76-01);
    keyed by the payment id (``cap_releases``): never twice."""
    await tenant.subcontractor_packages.update_one(
        {"id": pkg_id, "cap_releases": {"$ne": payment_id}},
        [{"$set": {
            "committed_paid_total": {"$round": [{"$max": [0, {"$subtract": [_COMMITTED, amount]}]}, 2]},
            "cap_releases": {"$concatArrays": [_CAP_RELEASES, [payment_id]]},
        }}])


async def _hold_advance(tenant, pkg_id: str, amount: float, advance_id: str) -> None:
    """One atomic conditional update: the CONFIRMED advance leaves ``advance_total`` (so it
    can never be deducted any more) into ``advance_reversal_pending_total`` — only if the
    whole amount is still undeducted (advance - deducted - deductions pending). Keyed by the
    advance id (``advance_reversal_holds``)."""
    res = await tenant.subcontractor_packages.update_one(
        {"id": pkg_id, "advance_confirmed": advance_id, "advance_reversal_holds": {"$ne": advance_id},
         "$expr": {"$lte": [amount, {"$add": [{"$subtract": [
             {"$subtract": [_ADV_TOTAL, _ADV_DEDUCTED]}, _DED_PENDING]}, _CENT]}]}},
        [{"$set": {
            "advance_total": {"$round": [{"$subtract": [_ADV_TOTAL, amount]}, 2]},
            "advance_reversal_pending_total": {"$round": [{"$add": [_ADV_REV_PENDING, amount]}, 2]},
            "advance_reversal_holds": {"$concatArrays": [_REV_PENDING_IDS, [advance_id]]},
            # Р131: the part this reversal takes back — a retry of the key reuses it
            "advance_reversal_amounts.%s" % advance_id: amount,
        }}])
    if res.matched_count:
        return
    pkg = await tenant.subcontractor_packages.find_one({"id": pkg_id}, {"_id": 0}) or {}
    if advance_id in (pkg.get("advance_reversal_holds") or []):
        return                                         # this reversal's own hold (a retry)
    if advance_id not in (pkg.get("advance_confirmed") or []):
        raise HTTPException(status_code=409, detail={
            "error_code": "ADVANCE_NOT_CONFIRMED",
            "message": "Авансът не е довършен (прекъсната заявка) — повторете я със същия ключ"})
    outstanding = (float(pkg.get("advance_total") or 0) - float(pkg.get("advance_deducted_total") or 0)
                   - float(pkg.get("advance_deduction_pending_total") or 0))
    raise HTTPException(status_code=409, detail={     # a deduction came in between
        "error_code": "ADVANCE_CHANGED",
        "message": "Неприспаднатият аванс се промени (остатък %.2f) — опитайте отново"
                   % max(0.0, outstanding)})


def _advance_part(pkg: dict, row: dict) -> float:
    """Р131: how much of this advance a reversal takes back — the amount already held by
    its own (interrupted) reversal, else min(advance, the package's undeducted advance)."""
    held = (pkg.get("advance_reversal_amounts") or {}).get(row["id"])
    if held is not None:
        return round(float(held), 2)
    outstanding = (float(pkg.get("advance_total") or 0) - float(pkg.get("advance_deducted_total") or 0)
                   - float(pkg.get("advance_deduction_pending_total") or 0))
    return round(max(0.0, min(float(row.get("amount") or 0), outstanding)), 2)


async def _release_advance_hold(tenant, pkg_id: str, amount: float, advance_id: str) -> None:
    """The ledger row is reversed: the held amount stops counting as taken. Once."""
    await tenant.subcontractor_packages.update_one(
        {"id": pkg_id, "advance_reversal_holds": advance_id,
         "advance_reversal_released": {"$ne": advance_id}},
        [{"$set": {
            "advance_reversal_pending_total": {"$round": [
                {"$max": [0, {"$subtract": [_ADV_REV_PENDING, amount]}]}, 2]},
            "advance_reversal_released": {"$concatArrays": [_REV_RELEASED_IDS, [advance_id]]},
        }}])


async def _reverse_module_row(user: dict, row: dict, data: dict, idempotency_key: Optional[str],
                              *, action: str):
    """The reversal of ONE ``subcontractor_payments`` row (payment or advance)."""
    reason = _reason(data.get("reason"))
    tenant = _tenant(user)
    org_id, is_advance = user["org_id"], row.get("kind") == ADVANCE_KIND
    pkg = await tenant.subcontractor_packages.find_one({"id": row.get("package_id"), "org_id": org_id},
                                                       {"_id": 0})
    if not pkg:
        raise HTTPException(status_code=404, detail="Package not found")
    await project_in_tenant(tenant, pkg.get("project_id"))
    if row.get("status") not in ("completed", "reversed"):
        raise HTTPException(status_code=409, detail={
            "error_code": "SUBCONTRACTOR_PAYMENT_NOT_ACTIVE",
            "message": "Сторнира се само извършено плащане"})
    ledger_id = row.get("finance_payment_id")
    ledger = await tenant.finance_payments.get(ledger_id, {"_id": 0}) if ledger_id else None
    if not ledger or payment_core.source_module(ledger) != "subcontractor" \
            or ledger.get("subcontractor_payment_id") != row["id"]:   # AUDIT-2: its OWN row
        # a legacy row without its ledger row: nothing to reverse in the one ledger
        raise HTTPException(status_code=409, detail={
            "error_code": "PAYMENT_LEDGER_ROW_MISSING",
            "message": "Плащането няма ред в платежния регистър — сторно не е възможно"})
    if await tenant.payment_allocations.count(
            payment_core.active_allocations({"payment_id": ledger_id})):
        raise HTTPException(status_code=409, detail={
            "error_code": "PAYMENT_HAS_ALLOCATIONS",
            "message": "Плащането е разнесено по фактура — отменете разнасянето първо"})
    full = round(float(row.get("amount") or 0), 2)
    amount = full                       # what this reversal takes back
    if is_advance:
        amount = _advance_part(pkg, row)
        if amount <= 0 and row.get("status") == "completed":
            raise HTTPException(status_code=409, detail={
                "error_code": "ADVANCE_FULLY_DEDUCTED",
                "message": "Авансът е изцяло приспаднат по актове — няма какво да се сторнира"})
    partial = amount < full - _CENT     # Р131: the deducted rest stays on the act

    ctx = _pay_ctx(user, tenant)
    request = {"subcontractor_payment_id": row["id"], "reason": reason}
    gate = await payment_core.approval_gate(           # Р119: above the limit, two people
        ctx, action=action, amount=amount, request=request,
        approval_id=data.get("approval_id"), idempotency_key=idempotency_key)
    mw = await MoneyWrite.begin(user, action, idempotency_key,
                                {**data, "subcontractor_payment_id": row["id"]})
    if mw.replay_id:
        return _replay_pending(mw) or await tenant.subcontractor_payments.find_one(
            {"id": mw.replay_id}, {"_id": 0})
    key = idempotency_key.strip()
    already = HTTPException(status_code=409, detail={
        "error_code": "SUBCONTRACTOR_PAYMENT_ALREADY_REVERSED",
        "message": "Плащането вече е сторнирано"})
    if row.get("status") == "reversed" and row.get("reversal_key") != mw.key:
        async with mw:          # a new key on a reversed row: refused, the key marked failed
            raise already
    if gate.must_ask:
        return await _ask_second_person(
            mw, ctx, gate, action=action, amount=amount, currency=row.get("currency", "EUR"),
            request=request, key=key, subject={
                "type": "subcontractor_advance_reversal" if is_advance
                else "subcontractor_payment_reversal",
                "subcontractor_payment_id": row["id"], "finance_payment_id": ledger_id,
                "package_id": pkg["id"], "project_id": pkg.get("project_id"), "reason": reason,
                "advance_amount": full, "kept_on_acts": round(full - amount, 2)})
    now = datetime.now(timezone.utc).isoformat()
    async with mw:
        current = await tenant.subcontractor_payments.find_one({"id": row["id"]}, {"_id": 0})
        if current.get("status") == "reversed" and current.get("reversal_key") != mw.key:
            raise already       # (the same key may finish its own interrupted reversal)
        if gate.approval_id:
            await payment_core.use_approval(ctx, gate.approval_id, key)
        if is_advance:
            try:
                await _hold_advance(tenant, pkg["id"], amount, row["id"])
            except HTTPException:
                if gate.approval_id:
                    await payment_core.release_approval(ctx, gate.approval_id, key)
                raise
        async with payment_core.payment_lock(tenant, ledger_id):
            if partial:         # Р131: one counted opposite row for the undeducted part
                await payment_core.reverse_payment_part(
                    ctx, ledger_id, amount, reason, key, owner_module="subcontractor",
                    approval_id=gate.approval_id)
            else:
                done = await payment_core.reverse_payment(
                    ctx, ledger_id, reason, key, owner_module="subcontractor",
                    approval_id=gate.approval_id)
                if done is None:    # reversed by an interrupted attempt: complete it
                    original = await tenant.finance_payments.get(ledger_id, {"_id": 0})
                    await payment_core.repair_reversal(ctx, original, key)
        if is_advance:
            await _release_advance_hold(tenant, pkg["id"], amount, row["id"])
        else:
            await _release_committed(tenant, pkg["id"], amount, row["id"])
        reversal_ledger_id = (payment_core.partial_reversal_id(ledger_id) if partial
                              else payment_core.reversal_id(ledger_id))
        change = {"status": "reversed", "reversed_at": now, "reversed_by": user["id"],
                  "reversal_reason": reason, "reversal_finance_payment_id": reversal_ledger_id,
                  "reversed_amount": amount, "kept_amount": round(full - amount, 2),
                  "reversal_key": mw.key, "updated_at": now}
        if gate.approval_id:
            change["reversal_approval_id"] = gate.approval_id
        await tenant.subcontractor_payments.update_one({"id": row["id"], "status": "completed"},
                                                       {"$set": change})
        await mw.step("audit_reversal", lambda: log_audit(
            org_id, user["id"], user.get("email", ""),
            "subcontractor_advance_reversed" if is_advance else "subcontractor_payment_reversed",
            "payment", ledger_id, {"amount": amount, "kept_amount": round(full - amount, 2),
                                   "package_id": pkg["id"], "reason": reason,
                                   "subcontractor_payment_id": row["id"],
                                   "reversal_payment_id": reversal_ledger_id,
                                   "approval_id": gate.approval_id},
            entry_id=mw.new_id("audit_reversal")))
        await _refresh_package_totals(tenant, pkg["id"], now)
        mw.result_id = row["id"]
    return await tenant.subcontractor_payments.find_one({"id": row["id"]}, {"_id": 0})


@router.post("/subcontractor-payments/{payment_id}/reversal")
async def reverse_subcontractor_payment(
    payment_id: str,
    data: dict,
    _rev: dict = Depends(require_money_write(
        PAYMENT_REVERSE_ACTION, module="M2", resource_type="subcontractor_payment")),
    user: dict = Depends(require_m2),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Reverse an ordinary payment to a subcontractor (Owner/Admin/Accountant, as the
    payment). Body: ``reason`` (required), ``approval_id`` (over the limit). Idempotency-Key
    required. An advance → 409 (it has its own reversal, R39 holders)."""
    row = await _tenant(user).subcontractor_payments.find_one(
        {"id": payment_id, "org_id": user["org_id"]}, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="Payment not found")
    if row.get("kind") == ADVANCE_KIND:
        raise HTTPException(status_code=409, detail={
            "error_code": "ADVANCE_HAS_ITS_OWN_REVERSAL",
            "message": "Авансът се сторнира от записа „Аванс към подизпълнител“"})
    return await _reverse_module_row(user, row, data, idempotency_key, action=PAYMENT_REVERSE_ACTION)


@router.post("/subcontractor-packages/{pkg_id}/advances/{advance_id}/reversal")
async def reverse_subcontractor_advance(
    pkg_id: str,
    advance_id: str,
    data: dict,
    _rev: dict = Depends(require_money_write(
        ADVANCE_REVERSE_ACTION, module="M2", resource_type="subcontractor_advance",
        roles=ADVANCE_ROLES)),                  # R39: the advance's holders, before any read
    user: dict = Depends(require_m2),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Reverse an advance (Owner/Accountant, R39). Р131: only its part not yet deducted on
    acts is reversed (advance 1000, 400 deducted → 600 back; the 400 stay on the act); fully
    deducted → 409 ADVANCE_FULLY_DEDUCTED, nothing written. Р119: the limit applies to the
    part reversed. Body: ``reason`` (required), ``approval_id`` (over the limit).
    Idempotency-Key required."""
    row = await _tenant(user).subcontractor_payments.find_one(
        {"id": advance_id, "package_id": pkg_id, "org_id": user["org_id"], "kind": ADVANCE_KIND},
        {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="Advance not found")
    return await _reverse_module_row(user, row, data, idempotency_key, action=ADVANCE_REVERSE_ACTION)


# ═══════════════════════════════════════════════════════════════════
# PHASE 5 — PROFIT INTEGRATION HELPER
# ═══════════════════════════════════════════════════════════════════

async def get_advance_metrics(org_id: str, project_id: str) -> dict:
    """SUB-ADV-01-B (FG-128): given / deducted / remaining advance over the project's packages
    — a cash/settlement view, NOT a P&L line (FLOW-006). Callers show it to finance roles only."""
    tenant = TenantData.for_resolved_org(db, org_id)
    pkgs = await tenant.subcontractor_packages.find(
        {"org_id": org_id, "project_id": project_id},
        {"_id": 0, "advance_total": 1, "advance_deducted_total": 1,
         "advance_pending_total": 1}).to_list(1000)
    sums = [advance_summary(p) for p in pkgs]
    return {k: round(sum(x[k] for x in sums), 2)
            for k in ("given", "deducted", "outstanding", "pending")}


async def get_subcontract_metrics(org_id: str, project_id: str) -> dict:
    """Get aggregated subcontract metrics for a project"""
    tenant = TenantData.for_resolved_org(db, org_id)
    pkgs = await tenant.subcontractor_packages.find(
        {"org_id": org_id, "project_id": project_id, "status": {"$ne": "draft"}},
        {"_id": 0, "contract_total": 1, "certified_total": 1, "paid_total": 1, "payable_total": 1, "remaining_contract_total": 1}
    ).to_list(100)

    if not pkgs:
        return {"available": False}

    return {
        "available": True,
        "committed": round(sum(p.get("contract_total", 0) for p in pkgs), 2),
        "certified": round(sum(p.get("certified_total", 0) for p in pkgs), 2),
        "paid": round(sum(p.get("paid_total", 0) for p in pkgs), 2),
        "payable": round(sum(p.get("payable_total", 0) for p in pkgs), 2),
        "remaining_contract": round(sum(p.get("remaining_contract_total", 0) for p in pkgs), 2),
        "packages_count": len(pkgs),
    }
