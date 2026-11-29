"""
Service - Subcontractor Performance summary.
Additive analytics layer on top of existing subcontractor data.
"""
from app.db import db
from app.services.payment_state import active_payments
from app.tenancy.data_access import TenantData

#: PRJ-01 / R54(2) (FG-240): where ``actual_paid_amount`` comes from.
PAID_SOURCE = "payment_ledger"


async def ledger_paid(tenant, subcontractor_id, project_id, package_id=None) -> float:
    """What was really paid to this subcontractor on this project (and package, when the
    record names one): the Outflow rows of the ONE Payment ledger (``finance_payments``,
    FLOW-006) created by subcontractor payments, without reversed pairs."""
    flt = {"subcontractor_id": subcontractor_id, "project_id": project_id}
    if package_id:
        flt["package_id"] = package_id
    sp_ids = await tenant.subcontractor_payments.distinct("id", flt)
    if not sp_ids:
        return 0.0
    rows = await tenant.finance_payments.find(
        active_payments({"subcontractor_payment_id": {"$in": sp_ids}, "direction": "Outflow"}),
        {"_id": 0, "amount": 1, "partially_reversed_amount": 1}).to_list(None)
    # AUDIT-2 (Р131): a partly reversed Outflow stays active; its reversed part came back
    # (one counted Inflow row) — what was really paid is the rest.
    return round(sum(float(r.get("amount") or 0) - float(r.get("partially_reversed_amount") or 0)
                     for r in rows), 2)


async def apply_ledger_paid(tenant, items) -> None:
    """Replace every typed-in ``actual_paid_amount`` with the ledger value. The old manual
    value is not used; it stays in the record (and its history) and is shown as
    ``legacy_manual_paid_amount``."""
    for it in items:
        if it.get("actual_paid_amount") is not None:
            it["legacy_manual_paid_amount"] = it["actual_paid_amount"]
        it["actual_paid_amount"] = await ledger_paid(
            tenant, it.get("subcontractor_id"), it.get("project_id"), it.get("package_id"))
        it["actual_paid_source"] = PAID_SOURCE


def _compute_status(entry: dict) -> str:
    delayed = False
    over = False
    pe = entry.get("promised_end_date")
    ae = entry.get("actual_end_date")
    if pe and ae and ae > pe:
        delayed = True
    pa = entry.get("promised_amount") or 0
    aa = entry.get("actual_paid_amount") or 0
    if pa > 0 and aa > pa:
        over = True
    if delayed and over:
        return "mixed"
    if delayed:
        return "delayed"
    if over:
        return "over_budget"
    if pe and ae:
        return "on_time"
    return "unknown"


async def build_subcontractor_performance(org_id: str, project_id: str = None, subcontractor_id: str = None) -> dict:
    tenant = TenantData.for_resolved_org(db, org_id)
    query = {"org_id": org_id}
    if project_id:
        query["project_id"] = project_id
    if subcontractor_id:
        query["subcontractor_id"] = subcontractor_id

    items = await tenant.subcontractor_performance.find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    await apply_ledger_paid(tenant, items)

    delayed = 0
    over_budget = 0
    mixed = 0
    on_time = 0
    biggest_delay = None
    biggest_over = None
    scores = []

    for it in items:
        st = _compute_status(it)
        it["status"] = st
        if st == "delayed":
            delayed += 1
        elif st == "over_budget":
            over_budget += 1
        elif st == "mixed":
            mixed += 1
        elif st == "on_time":
            on_time += 1

        # Variance
        pa = it.get("promised_amount") or 0
        aa = it.get("actual_paid_amount") or 0
        it["variance_amount"] = round(aa - pa, 2)

        pe = it.get("promised_end_date", "")
        ae = it.get("actual_end_date", "")
        if pe and ae and ae > pe:
            if not biggest_delay or ae > biggest_delay.get("actual_end_date", ""):
                biggest_delay = it
        if pa > 0 and aa > pa:
            if not biggest_over or (aa - pa) > biggest_over.get("variance_amount", 0):
                biggest_over = it

        qs = it.get("quality_score")
        if qs:
            scores.append(qs)

    subs = set(it.get("subcontractor_id") for it in items if it.get("subcontractor_id"))

    summary = {
        "subcontractors_count": len(subs),
        "total_records": len(items),
        "on_time": on_time,
        "delayed_count": delayed,
        "over_budget_count": over_budget,
        "mixed_count": mixed,
        "biggest_delay": biggest_delay.get("subcontractor_id", "")[:8] if biggest_delay else None,
        "biggest_over_budget": biggest_over.get("subcontractor_id", "")[:8] if biggest_over else None,
        "avg_quality": round(sum(scores) / len(scores), 1) if scores else None,
    }

    return {"summary": summary, "items": items}
