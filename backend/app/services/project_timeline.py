"""
RC90 WP-15 — FLOW-036 „Хронология на обекта“: a READ-ONLY projection in date order.

Nothing is stored and nothing is a second source of truth (CLAUDE.md §2 rule 12): every
row is read from the record it names (``source``) at the moment of the request:

  status       the project's AuditEvents (created / paused / resumed / closed …)
  offers       ``offers`` — sent, accepted
  acts         ``client_acts`` — accepted ones and their reversals (a Draft is not official)
  invoices     ``invoices`` that are not Draft                         finance roles only
  payments     active allocations of ``finance_payments`` to them      finance roles only
  deliveries   what was ACCEPTED on the site: one row per trip stop, and one per
               canonical site receipt that no trip covers

Order = the business date (act date, issue date, payment date, moment of acceptance). For a
date without an hour the hour of its record is used when both are the same day, else the
start of the day.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.tenancy.data_access import TenantData

#: FLOW-036 §8 — the filters used here.
CATEGORIES = ("general", "client", "materials", "finance", "pause")
#: Who opens it: the project's people without the field workers (their screens are „Днес“).
READ_ROLES = ("Owner", "Admin", "Accountant", "SiteManager", "Technician")

_PROJECT_ACTIONS = {
    "project.status_change": "general", "project.paused": "pause", "project.resumed": "pause",
    "project.financially_closed": "general", "project.reopen": "general",
    "project.archive": "general", "project.cancel": "general",
}


def _moment(day: Any, recorded: Any = None) -> str:
    """A sortable moment: ``day`` itself when it has an hour, else the hour of
    ``recorded`` when that is the same day."""
    day, recorded = str(day or ""), str(recorded or "")
    if len(day) > 10:
        return day
    if day and recorded[:10] == day and len(recorded) > 10:
        return recorded
    return (day + "T00:00:00") if day else recorded


def _row(kind: str, category: str, source_type: str, source_id: Any, *, day: Any, recorded: Any = None,
         title: Dict[str, Any], money: Optional[Dict[str, Any]] = None, link: Optional[str] = None,
         by: Any = None) -> Dict[str, Any]:
    at = _moment(day, recorded)
    return {"id": "%s:%s" % (kind, source_id), "kind": kind, "category": category, "at": at,
            "date": at[:10], "params": title, "amount": money, "link": link, "by": by,
            "source": {"type": source_type, "id": source_id}}


async def _status(tenant: TenantData, pid: str) -> List[Dict[str, Any]]:
    rows = await tenant._db["audit_events"].find(                    # noqa: SLF001
        {"tenant_id": tenant.org_id, "entity_type": "project", "entity_id": pid,
         "result": "success", "action": {"$in": list(_PROJECT_ACTIONS)}},
        {"_id": 0, "event_id": 1, "action": 1, "occurred_at": 1, "actor_id": 1, "reason": 1,
         "structured_diff": 1}).to_list(None)
    out = []
    for r in rows:
        st = (r.get("structured_diff") or {}).get("status")
        after = st.get("after") if isinstance(st, dict) else (st[-1] if isinstance(st, list) and st else None)
        out.append(_row(r["action"], _PROJECT_ACTIONS[r["action"]], "audit_event", r["event_id"],
                        day=r["occurred_at"], by=r.get("actor_id"),
                        title={"reason": r.get("reason"), "status": after}))
    return out


async def _offers(tenant: TenantData, pid: str) -> List[Dict[str, Any]]:
    out = []
    async for o in tenant.offers.find(
            {"project_id": pid}, {"_id": 0, "id": 1, "offer_no": 1, "title": 1, "sent_at": 1,
                                  "accepted_at": 1, "sent_by": 1, "accepted_by": 1, "status": 1}):
        t = {"no": o.get("offer_no"), "title": o.get("title")}
        link = "/offers/%s" % o["id"]
        if o.get("sent_at"):
            out.append(_row("offer.sent", "client", "offer", o["id"], day=o["sent_at"], title=t,
                            link=link, by=o.get("sent_by")))
        if o.get("accepted_at") and o.get("status") == "Accepted":
            out.append(_row("offer.accepted", "client", "offer", o["id"], day=o["accepted_at"],
                            title=t, link=link, by=o.get("accepted_by")))
    return out


async def _acts(tenant: TenantData, pid: str, finance: bool) -> List[Dict[str, Any]]:
    out = []
    async for a in tenant.client_acts.find({"project_id": pid, "status": "Accepted"},
                                           {"_id": 0, "lines": 0}):
        kind = "act.reversal" if a.get("reversal_of_act_id") else "act.accepted"
        out.append(_row(kind, "client", "client_act", a["id"], day=a.get("act_date"),
                        recorded=a.get("accepted_at") or a.get("created_at"),
                        title={"no": a.get("act_number"), "period_from": a.get("period_from"),
                               "period_to": a.get("period_to")},
                        money={"value": a.get("total"), "currency": a.get("currency") or "EUR"}
                        if finance else None, by=a.get("accepted_by")))
    return out


async def _finance(tenant: TenantData, pid: str) -> List[Dict[str, Any]]:
    from app.services.payment_state import active_allocations, active_payments
    invoices = {i["id"]: i async for i in tenant.invoices.find(
        {"project_id": pid, "status": {"$nin": ["Draft", "Cancelled"]}},
        {"_id": 0, "id": 1, "invoice_no": 1, "direction": 1, "issue_date": 1, "created_at": 1,
         "total": 1, "currency": 1, "counterparty_name": 1, "kind": 1})}
    out = [_row("invoice.issued" if i.get("direction") == "Issued" else "invoice.received",
                "finance", "invoice", i["id"], day=i.get("issue_date"), recorded=i.get("created_at"),
                title={"no": i.get("invoice_no"), "party": i.get("counterparty_name")},
                money={"value": i.get("total"), "currency": i.get("currency") or "EUR"},
                link="/finance/invoices/%s" % i["id"]) for i in invoices.values()]
    if not invoices:
        return out
    allocs = await tenant.payment_allocations.find(
        active_allocations({"invoice_id": {"$in": list(invoices)}}), {"_id": 0}).to_list(None)
    pays = {p["id"]: p for p in await tenant.finance_payments.find(
        active_payments({"id": {"$in": sorted({a["payment_id"] for a in allocs if a.get("payment_id")})}}),
        {"_id": 0, "id": 1, "date": 1, "direction": 1, "currency": 1, "created_at": 1,
         "counterparty_name": 1}).to_list(None)}
    for a in allocs:
        p, i = pays.get(a.get("payment_id")), invoices.get(a.get("invoice_id"))
        if not p or not i:
            continue
        out.append(_row("payment.in" if p.get("direction") == "Inflow" else "payment.out", "finance",
                        "payment", a["id"], day=p.get("date"), recorded=p.get("created_at"),
                        title={"no": i.get("invoice_no"),
                               "party": p.get("counterparty_name") or i.get("counterparty_name")},
                        money={"value": a.get("amount_allocated"), "currency": p.get("currency") or "EUR"},
                        link="/finance/invoices/%s" % i["id"]))
    return out


async def _deliveries(tenant: TenantData, pid: str) -> List[Dict[str, Any]]:
    from app.services.site_receipt_match import ACCEPT, DIRECT_RECEIPT, receipt_names
    out, covered = [], set()
    async for t in tenant.deliveries.find({"kind": "trip", "stops.project_id": pid},
                                          {"_id": 0, "id": 1, "trip_number": 1, "stops": 1, "lines": 1}):
        lines = [ln for ln in t.get("lines") or []
                 if ln.get("project_id") == pid and ln.get("acceptance_movement_id")]
        covered |= {ln["acceptance_movement_id"] for ln in lines}
        for s in t.get("stops") or []:
            if s.get("project_id") == pid and s.get("accepted_at"):
                out.append(_row("delivery.accepted", "materials", "delivery", t["id"],
                                day=s["accepted_at"], by=s.get("accepted_by"),
                                title={"no": t.get("trip_number"), "count": len(lines),
                                       "items": [{"name": ln.get("material_name") or ln.get("name"),
                                                  "qty": ln.get("qty_accepted"), "unit": ln.get("unit")}
                                                 for ln in lines]}))
    rows = await tenant.warehouse_transactions.find(
        {"project_id": pid, "action": {"$in": [DIRECT_RECEIPT, ACCEPT]}},
        {"_id": 0, "movement_id": 1, "item_id": 1, "quantity": 1, "unit": 1, "recorded_at": 1,
         "actor_id": 1, "action": 1}).to_list(None)
    rows = [r for r in rows if r.get("movement_id") and r["movement_id"] not in covered]
    names = await receipt_names(tenant, tenant.org_id, [r.get("item_id") for r in rows], pid) if rows else {}
    for r in rows:
        out.append(_row("site.receipt" if r["action"] == DIRECT_RECEIPT else "warehouse.accepted",
                        "materials", "warehouse_movement", r["movement_id"], day=r.get("recorded_at"),
                        by=r.get("actor_id"),
                        title={"count": 1, "items": [{
                            "name": (names.get(r.get("item_id")) or [r.get("item_id")])[0],
                            "qty": r.get("quantity"), "unit": r.get("unit")}]}))
    return out


async def _names(tenant: TenantData, rows: Iterable[Dict[str, Any]]) -> None:
    rows = list(rows)
    users = await tenant.users.get_many({r["by"] for r in rows},
                                        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1})
    for r in rows:
        u = users.get(r.pop("by")) or {}
        r["by_name"] = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or None


async def timeline(tenant: TenantData, project_id: str, *, finance: bool) -> Dict[str, Any]:
    rows = (await _status(tenant, project_id) + await _offers(tenant, project_id)
            + await _acts(tenant, project_id, finance) + await _deliveries(tenant, project_id))
    if finance:
        rows += await _finance(tenant, project_id)
    rows = [r for r in rows if r["at"]]
    # the same moment written with "Z", "+00:00" or no zone must not change the order
    rows.sort(key=lambda r: (r["at"][:19], r["id"]))
    await _names(tenant, rows)
    if not finance:
        for r in rows:
            r.pop("amount", None)
    return {"project_id": project_id, "events": rows, "categories": list(CATEGORIES),
            "finance": finance}
