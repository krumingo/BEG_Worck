"""
RC90 fix-14 — FLOW-034 „Решени“ and „Създадени от мен“: what was decided, by whom, when and why.

A read of the records themselves. The decision already lives on each record (``decided_by`` /
``approved_by`` / ``rejected_by``, the time and the reason); a refused LATE report is voided and
hidden from the ordinary reads, so its decision comes from the audit log. No new collection, no
new status, nothing is written.

Access is part of the query, never a filter over a page that is already cut (FLOW-034 §6):
  * the requester sees his own;
  * a role that decides the kind sees all of the kind (SiteManager: of his projects);
  * everybody sees what he decided himself;
  * Owner and Admin see everything.

Every reader returns the newest ``q.need`` rows — enough to cut the asked page after the merge.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.services import labor_quantity_service as quantities
from app.services import labor_report_service as labor
from app.services import payment_core, rate_history
from app.services import receipts as rc
from app.services.deliveries.constants import DECIDER_ROLES

APPROVED, REJECTED, WITHDRAWN, RETURNED = "approved", "rejected", "withdrawn", "returned"

OWNER_ADMIN = ("Owner", "Admin")
FINANCE = ("Owner", "Admin", "Accountant")
#: which roles decide a kind today (the constants of the queues' own routes)
DECIDERS = {
    "payment": FINANCE, "tranche_reversal": FINANCE, "rate": FINANCE, "receipt": FINANCE,
    "report": labor.APPROVER_ROLES, "late_report": labor.LATE_CONFIRM_ROLES,
    "quantity": quantities.APPROVER_ROLES, "material_request": DECIDER_ROLES, "asset_intake": OWNER_ADMIN,
}
_REVERSAL_ACTION = re.compile(r"reversal|\.reverse$|\.cancel$")      # = approvals_inbox._is_reversal
_ZONE = ZoneInfo("Europe/Sofia")


@dataclass
class HistoryQuery:
    mine: bool                          # „Моите заявки“: only what the caller asked for
    since: Optional[str] = None         # UTC ISO, inclusive
    until: Optional[str] = None         # UTC ISO, exclusive
    kind: Optional[str] = None
    record_id: Optional[str] = None     # one exact record; the period does not apply to it
    need: int = 26

    def when(self, field: str) -> dict:
        span = {k: x for k, x in (("$gte", self.since), ("$lt", self.until)) if x}
        return {field: {"$ne": None, **span}}

    def takes(self, record_id: Any, at: Any) -> bool:
        """The same for an entry that lives inside another document."""
        if self.record_id:
            return record_id == self.record_id
        at = str(at or "")
        return bool(at) and (not self.since or at >= self.since) and (not self.until or at < self.until)

    @property
    def one(self) -> dict:
        return {"id": self.record_id} if self.record_id else {}


def period(date_from: Optional[str], date_to: Optional[str]) -> Dict[str, Optional[str]]:
    """Whole days in Sofia → UTC bounds; an unreadable or reversed period is 422."""
    def bound(value: Optional[str], plus: int) -> Optional[str]:
        if not value:
            return None
        day = datetime.combine(date.fromisoformat(value) + timedelta(days=plus), time(), _ZONE)
        return day.astimezone(timezone.utc).isoformat()
    try:
        since, until = bound(date_from, 0), bound(date_to, 1)
        valid = not (since and until and since >= until)
    except (ValueError, OverflowError):
        valid = False
    if not valid:
        raise HTTPException(status_code=422, detail={
            "error_code": "PERIOD_INVALID", "message": "Периодът не е верен (ГГГГ-ММ-ДД, от — до)"})
    return {"since": since, "until": until}


# ═══════════════════════════════════════════════════════════════════ access
def _any(fields, value) -> dict:
    return {"$or": [{f: value} for f in fields]}


def _access(v, q: HistoryQuery, kind: str, asked: tuple, decided: tuple, scope: Optional[dict] = None) -> dict:
    if q.mine:
        return _any(asked, v.id)
    if v.role in OWNER_ADMIN:
        return {}
    rules = [_any(asked + decided, v.id)]
    if v.role in DECIDERS[kind]:
        if v.projects is None:
            return {}
        rules.append(scope or {"project_id": {"$in": sorted(v.projects)}})
    return {"$or": rules}


def _may(v, q: HistoryQuery, kind: str, asked: Any, decided: Any) -> bool:
    if q.mine:
        return asked == v.id
    return v.role in DECIDERS[kind] or v.id in (asked, decided)


async def _read(q: HistoryQuery, coll, flt: dict, access: dict, when: str, drop: tuple = ()) -> List[dict]:
    clauses = [c for c in (flt, access, q.one, q.when(when)) if c]
    return await coll.find({"$and": clauses}, {"_id": 0, **{f: 0 for f in drop}}
                           ).sort([(when, -1), ("id", -1)]).to_list(q.need)


def _done(kind: str, source_id: str, outcome: str, by: Any, at: Any, reason: Any, **kw) -> Dict[str, Any]:
    return {"kind": kind, "source_id": source_id, "status": outcome, "outcome": outcome, "decided_by": by,
            "decided_at": at, "decision_reason": (str(reason).strip() or None) if reason else None, **kw}


# ═══════════════════════════════════════════════════════════════════ money
async def payments(v, q: HistoryQuery, link) -> List[dict]:
    if not v.money or not await v.has("M5"):
        return []
    flt: Dict[str, Any] = {"status": {"$in": [payment_core.APPROVAL_APPROVED, payment_core.APPROVAL_USED,
                                              payment_core.APPROVAL_REJECTED]}}
    if q.kind == "reversal":
        flt["action"] = {"$regex": _REVERSAL_ACTION}
    elif q.kind == "payment":
        flt["action"] = {"$not": _REVERSAL_ACTION}
    out = []
    for a in await _read(q, v.tenant.payment_approvals, flt,
                         _access(v, q, "payment", ("requested_by",), ("decided_by",)), "decided_at"):
        s = a.get("subject") or {}
        refused = a["status"] == payment_core.APPROVAL_REJECTED
        own = a.get("decided_by") == a.get("requested_by")
        out.append(_done(
            "reversal" if _REVERSAL_ACTION.search(a.get("action") or "") else "payment", a["id"],
            WITHDRAWN if refused and own else REJECTED if refused else APPROVED,
            a.get("decided_by"), a.get("decided_at"), a.get("decision_reason"),
            # FLOW-034 §3: „Одобрено ≠ Изпълнено“
            execution=None if refused else "done" if a["status"] == payment_core.APPROVAL_USED else "waiting",
            action=a.get("action"), project_id=s.get("project_id"), requested_by=a.get("requested_by"),
            requested_at=a.get("requested_at"), amount=a.get("amount"), currency=a.get("currency") or "EUR",
            title=s.get("recipient_name") or s.get("counterparty_name") or s.get("invoice_no")
            or s.get("pay_run_number"),
            details={"advance_type": s.get("advance_type"), "invoice_no": s.get("invoice_no"),
                     "reason": s.get("reason") or (a.get("request") or {}).get("reason"),
                     "period_start": s.get("period_start"), "period_end": s.get("period_end"),
                     "employees": s.get("employees")},
            link=link(a), _person=s.get("user_id") or s.get("worker_id") or s.get("holder_user_id"),
            _subcontractor=s.get("subcontractor_id")))
    return out


async def tranche_reversals(v, q: HistoryQuery) -> List[dict]:
    if not v.money or not await v.has("M4"):
        return []
    docs = await v.tenant.contract_payments.find(
        {"org_id": v.org_id, "tranches.reversal_history.id": {"$exists": True}}, {"_id": 0}).to_list(None)
    out = []
    for d in docs:
        for i, tr in enumerate(d.get("tranches") or []):
            for h in tr.get("reversal_history") or []:
                if not q.takes(h.get("id"), h.get("decided_at")) \
                        or not _may(v, q, "tranche_reversal", h.get("requested_by"), h.get("decided_by")):
                    continue
                refused = h.get("status") == "rejected"
                out.append(_done(
                    "tranche_reversal", h["id"], REJECTED if refused else APPROVED, h.get("decided_by"),
                    h.get("decided_at"), h.get("decision_reason"), execution=None if refused else "done",
                    title=d.get("worker_name"), project_id=d.get("site_id"), requested_by=h.get("requested_by"),
                    requested_at=h.get("requested_at"), amount=tr.get("amount"),
                    currency=tr.get("currency") or "EUR", link="/contract-payments",
                    details={"reason": h.get("reason"), "tranche": i + 1, "description": d.get("description")}))
    return out


async def rates(v, q: HistoryQuery) -> List[dict]:
    if not v.money or not await v.has("M4"):
        return []
    outcome = {rate_history.APPROVED: APPROVED, rate_history.REJECTED: REJECTED, rate_history.CANCELLED: WITHDRAWN}
    docs = await v.tenant.employee_profiles.find(
        {"org_id": v.org_id, "rate_history.status": {"$in": list(outcome)}},
        {"_id": 0, "user_id": 1, "rate_history": 1}).to_list(None)
    out = []
    for p in docs:
        for h in p.get("rate_history") or []:
            if h.get("status") not in outcome or not q.takes(h.get("id"), h.get("decided_at")) \
                    or not _may(v, q, "rate", h.get("requested_by"), h.get("decided_by")):
                continue
            out.append(_done(
                "rate", h["id"], outcome[h["status"]], h.get("decided_by"), h.get("decided_at"),
                h.get("decision_reason"), requested_by=h.get("requested_by"), requested_at=h.get("requested_at"),
                link="/employees/%s" % p["user_id"], _person=p["user_id"],
                details={"reason": h.get("reason"), "effective_from": h.get("effective_from"),
                         "before": h.get("before"), "after": h.get("after")}))
    return out


async def receipts(v, q: HistoryQuery) -> List[dict]:
    office = v.role in DECIDERS["receipt"]
    if office and not v.money:
        return []
    out = []
    for statuses, by, at in (((rc.STATUS_APPROVED,), "approved_by", "approved_at"),
                             ((rc.STATUS_REJECTED, rc.STATUS_RETURNED), "decided_by", "decided_at")):
        for d in await _read(q, v.tenant.ocr_invoice_intake,
                             {"flow": rc.FLOW, "status": {"$in": list(statuses)}},
                             _access(v, q, "receipt", ("buyer_user_id",), (by,)), at):
            outcome, reason = {
                rc.STATUS_APPROVED: (APPROVED, None), rc.STATUS_REJECTED: (REJECTED, d.get("rejection_reason")),
                rc.STATUS_RETURNED: (RETURNED, d.get("return_reason"))}[d["status"]]
            out.append(_done(
                "receipt", d["id"], outcome, d.get(by), d.get(at), reason,
                title=d.get("supplier_name"), requested_by=d.get("buyer_user_id"),
                requested_at=d.get("submitted_at") or d.get("created_at"), amount=rc.receipt_total(d),
                currency=d.get("currency") or "EUR",
                link=("/finance/receipts?status=%s&id=%s" % (d["status"], d["id"])) if office
                else "/portal/receipts?id=%s" % d["id"],
                details={"receipt_no": d.get("receipt_no")}))
    return out


# ═══════════════════════════════════════════════════════════════════ people
def _report_scope(v) -> Optional[dict]:
    """Every project of the report is his (an old document may hold several)."""
    if v.projects is None:
        return None
    pids = sorted(v.projects)
    return {"$and": [{"$or": [{"project_id": {"$in": pids}}, {"day_entries.project_id": {"$in": pids}}]},
                     {"day_entries": {"$not": {"$elemMatch": {"project_id": {"$nin": pids}}}}}]}


_ASKED = ("submitted_by", "filed_by", "created_by", "worker_id", "employee_id")


async def reports(v, q: HistoryQuery, facts) -> List[dict]:
    if not await v.has("M4"):
        return []
    out = []
    # a refused report keeps no time of its own: the refusal is the last write on it
    for status, by, at in (("APPROVED", "approved_by", "approved_at"), ("REJECTED", "rejected_by", "updated_at")):
        rows = await _read(
            q, v.tenant.employee_daily_reports,
            {"$or": [{"approval_status": status}, {"approval_status": None, "status": {
                "$in": [status, status.capitalize()]}}]},
            _access(v, q, "report", _ASKED, (by,), _report_scope(v)), at)
        for d in rows:
            f = facts(d)
            pid = f["projects"][0] if f["projects"] else None
            out.append(_done(
                "report", d["id"], APPROVED if status == "APPROVED" else REJECTED, d.get(by), d.get(at),
                d.get("reject_reason") if status == "REJECTED" else None,
                title=d.get("worker_name"), project_id=pid, _person=f["worker"],
                requested_by=d.get("submitted_by") or d.get("filed_by") or d.get("created_by") or f["worker"],
                requested_at=d.get("submitted_at") or d.get("created_at") or f["date"],
                link="/all-reports?worker_id=%s&project_id=%s&report_status=%s" % (f["worker"] or "", pid or "", status),
                details={"date": f["date"], "hours": f["hours"], "activity": f["activity"]}))
    return out


async def late_reports(v, q: HistoryQuery, facts) -> List[dict]:
    """В4: confirmed — on the line itself; refused — the line is voided, so from the audit log."""
    if not await v.has("M4"):
        return []
    out = []
    for d in await _read(q, v.tenant.employee_daily_reports, {"late_confirmed_by": {"$ne": None}},
                         _access(v, q, "late_report", _ASKED, ("late_confirmed_by",)), "late_confirmed_at"):
        f = facts(d)
        pid = f["projects"][0] if f["projects"] else None
        out.append(_done(
            "late_report", d["id"], APPROVED, d.get("late_confirmed_by"), d.get("late_confirmed_at"),
            d.get("late_confirm_reason"), title=d.get("worker_name"), project_id=pid, _person=f["worker"],
            requested_by=d.get("filed_by") or d.get("submitted_by") or d.get("created_by") or f["worker"],
            requested_at=d.get("late_requested_at"),
            link="/all-reports?worker_id=%s&project_id=%s" % (f["worker"] or "", pid or ""),
            details={"date": f["date"], "hours": f["hours"], "activity": f["activity"],
                     "reason": d.get("late_reason")}))
    return out + await _late_refused(v, q)


async def _late_refused(v, q: HistoryQuery) -> List[dict]:
    db = v.tenant._db                                                # noqa: SLF001 — read by tenant_id
    asked, voided = "labor_line.late_requested", "daily_report.voided"
    rules: List[dict] = [{"entity_id": q.record_id} if q.record_id else q.when("occurred_at")]
    if q.mine or v.role not in DECIDERS["late_report"]:
        own = await db["audit_events"].find({"tenant_id": v.org_id, "action": asked, "$or": [
            {"actor_id": v.id}, {"structured_diff.after.worker_id": v.id}]},
            {"_id": 0, "entity_id": 1}).to_list(None)
        visible: List[dict] = [{"entity_id": {"$in": sorted({e["entity_id"] for e in own if e.get("entity_id")})}}]
        if not q.mine:
            visible.append({"actor_id": v.id})
        rules.append({"$or": visible})
    events = await db["audit_events"].find(
        {"tenant_id": v.org_id, "action": "labor_line.late_rejected", "$and": rules},
        {"_id": 0}).sort("occurred_at", -1).to_list(q.need)
    before: Dict[str, Dict[str, dict]] = {asked: {}, voided: {}}
    if events:
        for e in await db["audit_events"].find(
                {"tenant_id": v.org_id, "action": {"$in": [asked, voided]},
                 "entity_id": {"$in": [x["entity_id"] for x in events]}}, {"_id": 0}).to_list(None):
            before[e["action"]][e["entity_id"]] = e
    out = []
    for e in events:
        first, gone = before[asked].get(e["entity_id"]) or {}, before[voided].get(e["entity_id"]) or {}
        line = {**((first.get("structured_diff") or {}).get("after") or {}),
                **{k: x for k, x in (gone.get("structured_diff") or {}).items() if x is not None}}
        out.append(_done(
            "late_report", e["entity_id"], REJECTED, e.get("actor_id"), e.get("occurred_at"), e.get("reason"),
            project_id=line.get("project_id") or e.get("scope_id"), _person=line.get("worker_id"),
            requested_by=first.get("actor_id") or line.get("filed_by") or line.get("worker_id"),
            requested_at=first.get("occurred_at"), link=None,         # the line is voided: no screen lists it
            details={"date": line.get("date"), "hours": line.get("hours"), "activity": line.get("smr_type"),
                     "reason": first.get("reason")}))
    return out


async def quantity_records(v, q: HistoryQuery) -> List[dict]:
    if not await v.has("M4"):
        return []
    out = []
    for status, by, at in ((quantities.APPROVED, "approved_by", "approved_at"),
                           (quantities.REJECTED, "rejected_by", "rejected_at")):
        for r in await _read(q, v.tenant.labor_quantity_approvals, {"org_id": v.org_id, "status": status},
                             _access(v, q, "quantity", ("entered_by", "worker_id"), (by,)), at):
            refused = status == quantities.REJECTED
            out.append(_done(
                "quantity", r["id"], REJECTED if refused else APPROVED, r.get(by), r.get(at),
                r.get("reject_reason") if refused else r.get("approval_note"),
                project_id=r.get("project_id"), requested_by=r.get("entered_by"), requested_at=r.get("entered_at"),
                link="/labor-quantities?project_id=%s" % r.get("project_id"), _person=r.get("worker_id"),
                details={"date": r.get("date"), "activity": r.get("smr_type"), "unit": r.get("unit"),
                         "quantity": r.get("entered_quantity"), "reason": r.get("note")}))
    return out


# ═══════════════════════════════════════════════════════════════════ warehouse, assets, master data
async def requests(v, q: HistoryQuery) -> List[dict]:
    if not await v.has("M2"):
        return []
    out = []
    for refused, by, at in ((False, "approved_by", "approved_at"), (True, "rejected_by", "rejected_at")):
        for r in await _read(q, v.tenant.material_requests,
                             {"status": "rejected" if refused else {"$ne": "rejected"}},
                             _access(v, q, "material_request", ("requested_by", "created_by"), (by,)), at):
            items = [{"name": ln.get("material_name"), "qty": ln.get("qty_requested"), "unit": ln.get("unit")}
                     for ln in r.get("lines") or []]
            out.append(_done(
                "material_request", r["id"], REJECTED if refused else APPROVED, r.get(by), r.get(at),
                r.get("rejected_reason") if refused else None, title=r.get("request_number"),
                project_id=r.get("project_id"), requested_by=r.get("requested_by") or r.get("created_by"),
                requested_at=r.get("created_at"),
                link="/requests?tab=%s&id=%s" % ("refused" if refused else "progress", r["id"]),
                details={"items": items[:5], "lines": len(items), "reason": r.get("notes")}))
    return out


async def assets(v, q: HistoryQuery) -> List[dict]:
    out = []
    for r in await _read(q, v.tenant.asset_intake_pending,
                         {"org_id": v.org_id, "status": {"$in": ["approved", "rejected"]}},
                         _access(v, q, "asset_intake", ("submitted_by",), ("reviewed_by",)), "reviewed_at",
                         drop=("photo_b64",)):
        s, refused = r.get("suggestion") or {}, r["status"] == "rejected"
        out.append(_done(
            "asset_intake", r["id"], REJECTED if refused else APPROVED, r.get("reviewed_by"), r.get("reviewed_at"),
            r.get("reject_reason"), title=s.get("name") or s.get("type_label"),
            project_id=r.get("location_id") if r.get("location_type") == "project" else None,
            requested_by=r.get("submitted_by"), requested_by_name=r.get("submitted_by_name"),
            requested_at=r.get("submitted_at"), amount=s.get("estimated_price_eur"), currency="EUR", link=None,
            details={"brand": s.get("brand"), "model": s.get("model"), "serial_no": s.get("serial_no"),
                     "location": r.get("location_name")}))
    return out


async def master_data(v, q: HistoryQuery) -> List[dict]:
    """Through the Master Data guard, as in the inbox."""
    from app.master_data import review
    from app.master_data.deps import MODE_ENFORCE
    from app.master_data.pending import STATUS_REJECTED
    from app.routes import master_data as md
    actions = md._role_actions(v.user)                               # noqa: SLF001
    if md.ACTION_PENDING_READ not in actions:
        return []
    try:
        gate = await md._guard(md.ACTION_PENDING_READ)(v.request, v.user)          # noqa: SLF001
    except HTTPException:
        return []                                      # misconfigured / not allowed: no queue here
    if gate.off or gate.mode != MODE_ENFORCE:
        return []
    decides = md.ACTION_APPROVE in actions or md.ACTION_REJECT in actions
    own = {"created_by": v.id} if q.mine else {} if decides else _any(("created_by", "resolved_by"), v.id)
    rows = await review._repo(gate.ctx, None).list_decided(          # noqa: SLF001
        {"$and": [c for c in (own, q.one, q.when("resolved_at")) if c]}, limit=q.need)
    return [_done(
        "master_data", r["id"], REJECTED if r.get("status") == STATUS_REJECTED else APPROVED, r.get("resolved_by"),
        r.get("resolved_at"), r.get("rejection_reason"), title=r.get("raw_value"), requested_by=r.get("created_by"),
        requested_at=r.get("created_at"), link="/data/master-data",
        details={"entity_type": r.get("entity_type")}) for r in rows]


# ═══════════════════════════════════════════════════════════════════ all of them
async def decided(v, q: HistoryQuery, *, payment_link, report_facts) -> List[dict]:
    if q.record_id:
        q.since = q.until = None
    readers = (
        (("payment", "reversal"), lambda: payments(v, q, payment_link)),
        (("tranche_reversal",), lambda: tranche_reversals(v, q)), (("rate",), lambda: rates(v, q)),
        (("receipt",), lambda: receipts(v, q)), (("report",), lambda: reports(v, q, report_facts)),
        (("late_report",), lambda: late_reports(v, q, report_facts)),
        (("quantity",), lambda: quantity_records(v, q)), (("material_request",), lambda: requests(v, q)),
        (("asset_intake",), lambda: assets(v, q)), (("master_data",), lambda: master_data(v, q)))
    rows: List[dict] = []
    for kinds, read in readers:
        if not q.kind or q.kind in kinds:
            rows += await read()
    rows.sort(key=lambda r: (str(r["decided_at"] or ""), r["source_id"]), reverse=True)
    return rows
