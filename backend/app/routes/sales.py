"""
Routes — Sales with FIFO consumption, margin protection, historical context.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timezone, timedelta
import uuid
import hashlib
import logging

from app.db import db
from app.deps.auth import get_current_user
from app.services.fifo_service import consume_fifo, get_current_stock, InsufficientStockError
from app.tenancy.data_access import TenantData
from app.permissions.money_write import require_money_write, require_finance_read


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Sales"])
logger = logging.getLogger(__name__)

DEFAULT_MARGINS = {"low": 20, "medium": 30, "high": 50, "minimum": 15}


# ── Helpers ──

async def _fifo_preview_calc(org_id, item_id, warehouse_id, quantity):
    """Read-only FIFO simulation — does NOT modify DB.

    LIVE-OPS-01 / TASK 5C — CODEX C13.6 — uncapped canonical/projection
    read. Any `.to_list(N)` cap here could silently truncate the FIFO
    simulation for items with >N active batches and produce an
    arithmetically wrong preview total.
    """
    tenant = TenantData.for_resolved_org(db, org_id)
    _cursor = tenant.warehouse_batches.find(
        {"org_id": org_id, "item_id": item_id, "warehouse_id": warehouse_id,
         "status": "active", "remaining_qty": {"$gt": 0}},
        {"_id": 0},
    ).sort("received_at", 1)
    batches = [row async for row in _cursor]

    available = sum(b["remaining_qty"] for b in batches)
    if available < quantity:
        return {
            "available": False,
            "total_qty_in_stock": round(available, 4),
            "shortage": round(quantity - available, 4),
            "fifo_breakdown": [],
            "total_cost": 0, "weighted_avg_cost": 0, "currency": "BGN",
            "snapshot_token": "",
        }

    breakdown = []
    remaining_need = quantity
    token_parts = []

    for b in batches:
        if remaining_need <= 0:
            break
        take = min(b["remaining_qty"], remaining_need)
        breakdown.append({
            "batch_id": b["id"],
            "batch_number": b["batch_number"],
            "qty_taken": round(take, 4),
            "unit_price": b["unit_cost"],
            "line_cost": round(take * b["unit_cost"], 2),
            "supplier": b.get("supplier_id") or "",
            "received_at": (b.get("received_at") or "")[:10],
        })
        token_parts.append(f"{b['id']}:{b['remaining_qty']}")
        remaining_need = round(remaining_need - take, 4)

    total_cost = round(sum(r["line_cost"] for r in breakdown), 2)
    avg_cost = round(total_cost / quantity, 4) if quantity > 0 else 0
    token = hashlib.md5("|".join(sorted(token_parts)).encode()).hexdigest()

    return {
        "available": True,
        "total_qty_in_stock": round(available, 4),
        "fifo_breakdown": breakdown,
        "total_cost": total_cost,
        "weighted_avg_cost": round(avg_cost, 2),
        "currency": "BGN",
        "snapshot_token": token,
    }


async def _get_margins(org_id):
    tenant = TenantData.for_resolved_org(db, org_id)
    doc = await tenant.settings.find_one({"_id": f"sales_margins_{org_id}"})
    if doc:
        return doc.get("margins", DEFAULT_MARGINS)
    return DEFAULT_MARGINS


# ── Endpoints ──

class PreviewRequest(BaseModel):
    item_id: str
    quantity: float
    warehouse_id: str


@router.post("/sales/fifo-preview")
async def fifo_preview(data: PreviewRequest, user: dict = Depends(get_current_user)):
    return await _fifo_preview_calc(user["org_id"], data.item_id, data.warehouse_id, data.quantity)


@router.get("/sales/historical-context")
async def historical_context(item_id: str, months: int = 12, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    org_id = user["org_id"]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=months * 30)).isoformat()

    # CODEX C13.6 — no silent cap on tenant-scoped reads that feed
    # pricing/sales analytics.
    _hist_cursor = tenant.sales.find(
        {"org_id": org_id, "item_id": item_id, "created_at": {"$gte": cutoff}},
        {"_id": 0, "unit_sale_price": 1, "quantity": 1, "created_at": 1},
    ).sort("created_at", 1)
    sales = [row async for row in _hist_cursor]

    if len(sales) < 3:
        return {"item_id": item_id, "period_months": months, "insufficient_data": True,
                "sales_count": len(sales)}

    prices = [s["unit_sale_price"] for s in sales if s.get("unit_sale_price")]
    if not prices:
        return {"item_id": item_id, "period_months": months, "insufficient_data": True, "sales_count": 0}

    sorted_prices = sorted(prices)
    mid = len(sorted_prices) // 2
    median = sorted_prices[mid] if len(sorted_prices) % 2 else round((sorted_prices[mid - 1] + sorted_prices[mid]) / 2, 2)

    # Simple trend: compare avg of first half vs second half
    half = len(prices) // 2
    if half > 0:
        first_avg = sum(prices[:half]) / half
        second_avg = sum(prices[half:]) / (len(prices) - half)
        if second_avg > first_avg * 1.05:
            trend = "rising"
        elif second_avg < first_avg * 0.95:
            trend = "falling"
        else:
            trend = "stable"
    else:
        trend = "stable"

    last = sales[-1]
    return {
        "item_id": item_id, "period_months": months, "insufficient_data": False,
        "sales_count": len(sales),
        "min_price": round(min(prices), 2),
        "max_price": round(max(prices), 2),
        "avg_price": round(sum(prices) / len(prices), 2),
        "median_price": median,
        "trend": trend,
        "last_sale": {
            "date": (last.get("created_at") or "")[:10],
            "price": last.get("unit_sale_price", 0),
            "quantity": last.get("quantity", 0),
        },
    }


@router.get("/settings/sales-margins")
async def get_sales_margins(
    _sec02: dict = Depends(require_finance_read(
        "finance.sales_margin.read", module=None, resource_type="sales_margin")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    return await _get_margins(user["org_id"])


@router.put("/settings/sales-margins")
async def set_sales_margins(data: dict, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Admin only")
    margins = {
        "low": data.get("low", 20),
        "medium": data.get("medium", 30),
        "high": data.get("high", 50),
        "minimum": data.get("minimum", 15),
    }
    await tenant.settings.update_one(
        {"_id": f"sales_margins_{user['org_id']}"},
        # W0-03E-A2B: the settings row carries its tenant, not only inside its _id.
        {"$set": {"org_id": user["org_id"], "margins": margins,
                  "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )
    return margins


class CommitRequest(BaseModel):
    item_id: str
    warehouse_id: str
    quantity: float
    unit_sale_price: float
    currency: str = "BGN"
    client_id: Optional[str] = None
    project_id: Optional[str] = None
    snapshot_token: str
    warning_acknowledged: bool = False
    warning_reason: str = ""
    # CODEX C13.3 — fields kept for backward-compat body-schema parity.
    # The route itself FAILS CLOSED; nothing is read from them.
    sale_receipt_file_ids: List[str] = []
    sale_reference: Optional[str] = None


@router.post("/sales/commit", status_code=410)
async def commit_sale(
    data: CommitRequest,
    _sec01: dict = Depends(require_money_write(
        "sales.sale_commit.execute", module=None,
        resource_type="sale")),  # SEC-01-C02 (R14, FG-30): before any read — kept on merge
    user: dict = Depends(get_current_user),
):
    """LIVE-OPS-01 / TASK 5C — CODEX C13.3 — **FAIL CLOSED**.

    The C12.4 canonical mapping routed every sale through `WRITE_OFF`.
    That was a business-rule invention: contract v6 §4.2 defines
    `WRITE_OFF` strictly as scrap/loss/theft. An ordinary sale is NOT
    a write-off. TASK 5C MUST NOT invent a new canonical action, and
    the frozen vocabulary does not yet carry an ordinary
    sale-depletion movement.

    Until the frozen contract adds a canonical sale-depletion
    movement (future owner decision, out of TASK 5C scope), this
    legacy route:
      * does NOT mutate stock,
      * does NOT create a sale row,
      * does NOT contact the canonical ledger,
      * does NOT touch the Permission Service.

    It returns HTTP 410 Gone with a pointer to the canonical endpoint
    that will take over once the extension ships. This closes the
    fake `Ctx(org_id)` call site, the non-atomic sale+stock pair, and
    the WRITE_OFF mis-mapping of sale receipts.
    """
    # Mark the arguments as explicitly unused — body is accepted so
    # the HTTP 410 is returned instead of a 422 schema failure.
    _unused = (data, user)
    raise HTTPException(
        status_code=410,
        detail={
            "error_code": "SALE_DEPLETION_PENDING_CANONICAL_ACTION",
            "message": (
                "Продажбата (намаление на складова наличност при обикновена "
                "продажба) чака канонично движение в замразения договор. "
                "Контракт v6 §4.2 дефинира WRITE_OFF само като брак/загуба/"
                "кражба; обикновена продажба не е WRITE_OFF. TASK 5C не "
                "може да въведе ново движение без решение на собственика "
                "(FLOW-043 D-решение)."
            ),
            "canonical_action_pending": "sale_depletion",
            "canonical_endpoint_pending": (
                "POST /api/warehouse/canonical/movements (when a canonical "
                "sale-depletion action ships; see FLOW-009 extension)"
            ),
            "ticket_reference": "LIVE-OPS-01 / TASK 5C / CODEX C13.3",
        },
    )
    # Unreachable — kept to preserve the lint-known identifiers used
    # by legacy call sites (none in production code).
    tenant = _tenant(user)
    org_id = user["org_id"]
    now = datetime.now(timezone.utc).isoformat()
    sale = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "item_id": data.item_id,
        "warehouse_id": data.warehouse_id,
        "quantity": data.quantity,
        "unit_sale_price": data.unit_sale_price,
        "created_at": now,
    }
    await tenant.sales.insert_one(sale)

    return {
        "sale_id": sale["id"],
        "total_sale": sale["total_sale_amount"],
        "total_cost": total_cost,
        "profit": profit,
        "margin_percent": margin_pct,
    }


# ── Sales History ──

@router.get("/sales/overview")
async def sales_overview(
    _sec02: dict = Depends(require_finance_read(
        "finance.sales_overview.read", module=None, resource_type="sales_overview")),
    user: dict = Depends(get_current_user),
):
    """RC90 WP-15 — „Продажби“ by client: offers → acts → invoiced → received → due.

    A projection over the official registers; nothing is stored or counted here a second
    time. Offers and acts are without VAT; invoiced / received / due are with VAT and come
    from the ONE revenue rule (``revenue_documents.received_revenue``, Р86/Р89/Р90)."""
    from app.services.revenue_documents import received_revenue
    tenant, org_id = _tenant(user), user["org_id"]
    projects = await tenant.projects.find(
        {"status": {"$ne": "Overhead"}},
        {"_id": 0, "id": 1, "name": 1, "owner_id": 1}).to_list(None)
    owner = {p["id"]: p.get("owner_id") or None for p in projects}
    names: dict = {}
    for coll in ("clients", "companies", "persons"):
        docs = await tenant.collection(coll).get_many(
            {o for o in owner.values() if o and o not in names}, {"_id": 0})
        for cid, d in docs.items():
            names[cid] = (d.get("companyName") or d.get("fullName") or d.get("name")
                          or " ".join(x for x in (d.get("first_name"), d.get("last_name")) if x) or cid)

    rows: dict = {}

    def row(pid):
        cid = owner[pid]
        return rows.setdefault(cid, {
            "client_id": cid, "client_name": names.get(cid) if cid else None, "project_ids": [],
            "offers_sent": 0, "offers_sent_net": 0.0, "offers_accepted": 0,
            "offers_accepted_net": 0.0, "acts": 0, "acts_net": 0.0})
    for p in projects:
        row(p["id"])["project_ids"].append(p["id"])
    async for o in tenant.offers.find({"status": {"$in": ["Sent", "Accepted"]}},
                                      {"_id": 0, "project_id": 1, "status": 1, "subtotal": 1}):
        if o.get("project_id") in owner:
            k = "offers_sent" if o["status"] == "Sent" else "offers_accepted"
            r = row(o["project_id"])
            r[k] += 1
            r[k + "_net"] += float(o.get("subtotal") or 0)
    async for a in tenant.client_acts.find({"status": "Accepted"},
                                           {"_id": 0, "project_id": 1, "subtotal": 1,
                                            "reversal_of_act_id": 1}):
        if a.get("project_id") in owner:
            r = row(a["project_id"])
            r["acts"] += 0 if a.get("reversal_of_act_id") else 1
            r["acts_net"] += float(a.get("subtotal") or 0)   # a reversal act carries negative sums

    out = []
    for r in rows.values():
        rev = await received_revenue(tenant, org_id, r["project_ids"])
        r.update(projects=len(r.pop("project_ids")), invoiced_gross=rev["invoiced_gross"],
                 received_gross=rev["received_gross"], due_gross=rev["awaiting_payment_gross"],
                 overdue_gross=rev["overdue_gross"])
        if any(r[k] for k in ("offers_sent", "offers_accepted", "acts", "invoiced_gross",
                              "received_gross", "due_gross")):
            out.append(r)
    keys = ("offers_sent", "offers_sent_net", "offers_accepted", "offers_accepted_net", "acts",
            "acts_net", "invoiced_gross", "received_gross", "due_gross", "overdue_gross")
    for r in out:
        r.update({k: round(r[k], 2) for k in keys})
    out.sort(key=lambda r: (-r["due_gross"], -r["invoiced_gross"], str(r["client_name"] or "")))
    return {"clients": out, "totals": {k: round(sum(r[k] for r in out), 2) for k in keys}}


@router.get("/sales/history")
async def sales_history(
    _sec02: dict = Depends(require_finance_read(
        "finance.sales_history.read", module=None, resource_type="sales_history")),  # SEC-02 (R20-1): before any read
    page: int = 1, page_size: int = 25,
    from_date: str = "", to_date: str = "",
    item_id: str = "", client_id: str = "", project_id: str = "", warehouse_id: str = "",
    has_warning: str = "",
    sort_by: str = "date", sort_dir: str = "desc",
    user: dict = Depends(get_current_user),
):
    tenant = _tenant(user)
    org_id = user["org_id"]
    query = {"org_id": org_id}
    if from_date:
        query["created_at"] = {"$gte": from_date}
    if to_date:
        query.setdefault("created_at", {})["$lte"] = to_date + "T23:59:59"
    if item_id:
        query["item_id"] = item_id
    if client_id:
        query["client_id"] = client_id
    if project_id:
        query["project_id"] = project_id
    if warehouse_id:
        query["warehouse_id"] = warehouse_id
    if has_warning == "true":
        query["warning_flag"] = True

    sort_map = {"date": "created_at", "profit": "profit_amount", "margin": "margin_percent"}
    sort_field = sort_map.get(sort_by, "created_at")
    sort_direction = -1 if sort_dir == "desc" else 1

    total_count = await tenant.sales.count_documents(query)
    sales = await tenant.sales.find(query, {"_id": 0}).sort(
        sort_field, sort_direction
    ).skip((page - 1) * page_size).limit(page_size).to_list(page_size)

    # Enrich with names
    item_ids = list(set(s.get("item_id") for s in sales if s.get("item_id")))
    items_map = {}
    if item_ids:
        # R0-02: only this tenant's items name a sale line; a foreign id stays unnamed.
        found = await tenant.items.get_many(item_ids, {"_id": 0, "id": 1, "name": 1})
        items_map = {i: d.get("name") for i, d in found.items()}

    wh_ids = list(set(s.get("warehouse_id") for s in sales if s.get("warehouse_id")))
    wh_map = {}
    if wh_ids:
        wh_list = await tenant.warehouses.find({"id": {"$in": wh_ids}}, {"_id": 0, "id": 1, "name": 1}).to_list(50)
        wh_map = {w["id"]: w["name"] for w in wh_list}

    user_ids = list(set(s.get("sold_by") for s in sales if s.get("sold_by")))
    user_map = {}
    if user_ids:
        users_list = await tenant.users.find({"id": {"$in": user_ids}}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1}).to_list(50)
        user_map = {u["id"]: f"{u.get('first_name','')} {u.get('last_name','')}".strip() for u in users_list}

    data = []
    for s in sales:
        data.append({
            "sale_id": s["id"],
            "date": s.get("created_at", ""),
            "item_id": s.get("item_id"),
            "item_name": items_map.get(s.get("item_id"), ""),
            "warehouse_name": wh_map.get(s.get("warehouse_id"), ""),
            "client_id": s.get("client_id"),
            "project_id": s.get("project_id"),
            "quantity": s.get("quantity", 0),
            "unit_sale_price": s.get("unit_sale_price", 0),
            "total_sale": s.get("total_sale_amount", 0),
            "total_cost": s.get("cost_at_sale", 0),
            "weighted_avg_cost": s.get("unit_cost_at_sale", 0),
            "profit_amount": s.get("profit_amount", 0),
            "margin_percent": s.get("margin_percent", 0),
            "currency": s.get("currency", "BGN"),
            "warning_flag": s.get("warning_flag", False),
            "warning_reason": s.get("warning_reason", ""),
            "user_name": user_map.get(s.get("sold_by"), ""),
            "fifo_breakdown_count": len(s.get("fifo_allocations", [])),
        })

    # Summary
    all_sales = await tenant.sales.find(query, {"_id": 0, "total_sale_amount": 1, "cost_at_sale": 1, "profit_amount": 1, "margin_percent": 1, "warning_flag": 1}).to_list(5000)
    total_revenue = round(sum(s.get("total_sale_amount", 0) for s in all_sales), 2)
    total_cost_sum = round(sum(s.get("cost_at_sale", 0) for s in all_sales), 2)
    total_profit = round(sum(s.get("profit_amount", 0) for s in all_sales), 2)
    margins = [s.get("margin_percent", 0) for s in all_sales if s.get("margin_percent") is not None]
    avg_margin = round(sum(margins) / len(margins), 1) if margins else 0
    warnings_count = sum(1 for s in all_sales if s.get("warning_flag"))

    return {
        "data": data,
        "total_count": total_count,
        "page": page,
        "page_size": page_size,
        "summary": {
            "total_revenue": total_revenue,
            "total_cost": total_cost_sum,
            "total_profit": total_profit,
            "avg_margin_percent": avg_margin,
            "warnings_count": warnings_count,
        },
    }


@router.get("/sales/{sale_id}/details")
async def sale_details(sale_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    sale = await tenant.sales.find_one({"id": sale_id, "org_id": user["org_id"]}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    # Enrich item name
    item = await tenant.items.get(sale.get("item_id"), {"_id": 0, "name": 1})
    sale["item_name"] = item["name"] if item else ""
    return sale
