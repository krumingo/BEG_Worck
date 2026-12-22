"""
SUB-ADV-01 addendum A (FLOW Guard FG-115) — subcontractor money: cash vs cost.

FLOW-006: "Каса + банка + печалба/резултат не се смесват". An advance to a subcontractor
(``subcontractor_payments`` row with ``kind = "advance"``) is a cash movement, NOT a cost:

  * cash reports keep it as an outflow (``subcontractor_cash_out``);
  * P&L / result recognise the subcontractor cost only when the advance is deducted on an
    act (the earned part): ordinary payments + advance deducted on acts
    (``subcontractor_cost_recognized``; the deducted amounts live on the packages,
    ``advance_deducted_total``, reserved atomically with the act).

Statuses as the callers used before: ``confirmed``, ``paid``, ``completed``.
"""
from typing import Any

PAID_STATUSES = ["confirmed", "paid", "completed"]
ADVANCE_KIND = "advance"


async def _sum(tenant: Any, coll: str, match: dict, field: str) -> float:
    if "project_id" in match:                 # fix-r4: one $group for the company in an org batch
        from app.services import org_batch
        return await org_batch.aggregate_sum_by(
            tenant, coll, match, field, base={k: v for k, v in match.items() if k != "project_id"},
            path="project_id", value=match["project_id"])
    rows = await getattr(tenant, coll).aggregate([
        {"$match": match},
        {"$group": {"_id": None, "total": {"$sum": "$" + field}}},
    ]).to_list(1)
    return round(float(rows[0]["total"]) if rows else 0.0, 2)


async def subcontractor_cash_out(tenant: Any, org_id: str, project_id: str) -> float:
    """Every subcontractor payment that left the cash/bank, advances included.

    AUDIT-2 (Р131): a reversed row counts its ``kept_amount`` — the part that stayed paid
    (a partly deducted advance reversed for its rest: 1000 given, 600 back → 400). A full
    reversal keeps 0; a legacy reversed row without the field counts 0, as before."""
    paid = await _sum(tenant, "subcontractor_payments",
                      {"org_id": org_id, "project_id": project_id,
                       "status": {"$in": PAID_STATUSES}}, "amount")
    kept = await _sum(tenant, "subcontractor_payments",
                      {"org_id": org_id, "project_id": project_id, "status": "reversed",
                       "kept_amount": {"$gt": 0}}, "kept_amount")
    return round(paid + kept, 2)


async def subcontractor_cost_recognized(tenant: Any, org_id: str, project_id: str) -> float:
    """Subcontractor cost for P&L: ordinary payments + advance deducted on acts."""
    ordinary = await _sum(tenant, "subcontractor_payments",
                          {"org_id": org_id, "project_id": project_id,
                           "status": {"$in": PAID_STATUSES}, "kind": {"$ne": ADVANCE_KIND}},
                          "amount")
    deducted = await _sum(tenant, "subcontractor_packages",
                          {"org_id": org_id, "project_id": project_id},
                          "advance_deducted_total")
    return round(ordinary + deducted, 2)


# ── FIX-PNL-01 (PARI-03 / SKLAD-03) ────────────────────────────────────────────
# CLAUDE.md §7: a cost is recognised ONCE. A supplier invoice line with
# ``cost_category = "Subcontract"`` allocated to the project is the invoice of a
# subcontractor; it is no longer project material
# (``canonical_material_cost.project_material_cost`` keeps it apart as
# ``subcontract_invoice_cost``). ONE rule decides where it goes:
#
#   * the project HAS a subcontractor package (non-draft, the same test as
#     ``routes.subcontractors.get_subcontract_metrics`` / ``available``) →
#     FLOW-021 governs: the subcontract cost is the package / act / payment
#     figure of each reader; the invoice is the document of that same cost and
#     adds nothing (``excluded`` — shown, never silently dropped);
#   * the project has NO subcontractor package → the invoice is the only record
#     of that cost and it is the project's subcontract cost (``counted``) — the
#     rule ``routes.revenue_expense`` already applied to supplier invoices
#     without packages. The project total is the same as before; only the
#     bucket changes (subcontract, not material).
#
# Read time only: nothing is stored, no document is changed, no migration.
SUBCONTRACT_INVOICE_RULE = "FIX_PNL_01_subcontract_invoice_once"


async def project_has_subcontract_packages(tenant: Any, org_id: str, project_id: str) -> bool:
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    row = await org_batch.find_one_eq(
        tenant, "subcontractor_packages", {"org_id": org_id, "project_id": project_id, "status": {"$ne": "draft"}},
        {"_id": 0, "id": 1}, base={"org_id": org_id, "status": {"$ne": "draft"}},
        path="project_id", value=project_id)
    return bool(row)


async def subcontract_invoice_fallback(tenant: Any, org_id: str, project_id: str,
                                       mat: dict = None) -> dict:
    """{counted, excluded, has_packages, lines, rule} — see the rule above.

    ``mat`` is a ``project_material_cost`` result (read again when omitted)."""
    if mat is None:
        from app.services.canonical_material_cost import project_material_cost
        mat = await project_material_cost(tenant, org_id, project_id)
    amount = round(float(mat.get("subcontract_invoice_cost") or 0.0), 2)
    lines = mat.get("subcontract_invoice_lines") or []
    has_packages = await project_has_subcontract_packages(tenant, org_id, project_id)
    return {"counted": 0.0 if has_packages else amount,
            "excluded": amount if has_packages else 0.0,
            "has_packages": has_packages,
            "lines": [] if has_packages else lines,
            "rule": SUBCONTRACT_INVOICE_RULE}
