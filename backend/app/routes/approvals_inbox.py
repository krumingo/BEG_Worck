"""
RC90 WP-14 — „Одобрения“: one inbox as a VIEW over the approval queues that already exist.

Canon: FLOW-034 (Център за решения: „Чака мен“, просроченото най-отгоре, „Одобрено ≠ Изпълнено“),
FLOW-002 §Двустепенно одобрение (two people where the rule asks for two), CLAUDE.md §2.12 (a
projection, never a second source of truth), §8; decisions Р104 / Р118 / Р119 / Р132 / Р163 /
Р182 / Р198; MASTER_PLAN_90 WP-14.

  GET /approvals?tab=mine|all|approved&kind=   the waiting records of every queue the caller may see
  GET /approvals?tab=requests|decided&kind=&date_from=&date_to=&page=&record=
                                               fix-14: „Моите заявки“ / „Решени“ (approvals_history)
  GET /approvals/count                         how many wait for the caller (menu badge)

Nothing is written here and there is no new collection. Every row names the EXISTING route that
approves / rejects it (``approve`` / ``reject`` / ``execute``: method, path, body) and the screen
calls that route — its permission, second person, idempotency and AuditEvent stay the only ones.
``can_approve`` / ``can_reject`` only mirror those rules so the screen does not offer a button
the server would refuse; a wrong mirror here never widens a right.

Who sees what
  * Owner / Admin / Accountant — the whole firm, with amounts;
  * SiteManager — reports, akord quantities and material requests of the projects he is on, no
    amounts (Р182, R20);
  * everybody else → 403 (their decisions live in their own portal screens).

Approving a payment moves no money (Р118): the same saved request is sent again with
``approval_id``. ``tab=approved`` lists what is approved and still not executed, with that request
ready; an approval is used once and the key is derived from it, so a double click pays once.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.db import db
from app.deps.auth import get_current_user
from app.deps.modules import check_module_access_for_org
from app.permissions.money_write import money_values_visible
from app.services import approvals_history as history
from app.services import labor_quantity_service as quantities
from app.services import labor_report_service as labor
from app.services import payment_core, rate_history
from app.services import receipts as rc
from app.services.audit_view import _no_amount_text
from app.services.deliveries.constants import DECIDER_ROLES, LEGACY_WAIT, WAIT
from app.tenancy import project_team
from app.tenancy.data_access import TenantData

router = APIRouter(tags=["Approvals inbox"])

FINANCE_ROLES = ("Owner", "Admin", "Accountant")
OWNER_ADMIN = ("Owner", "Admin")
INBOX_ROLES = FINANCE_ROLES + ("SiteManager",)

PAYMENT, REVERSAL, TRANCHE_REVERSAL = "payment", "reversal", "tranche_reversal"
RATE, RECEIPT, REPORT, LATE = "rate", "receipt", "report", "late_report"
QUANTITY, REQUEST, ASSET, MASTER = "quantity", "material_request", "asset_intake", "master_data"
KINDS = (PAYMENT, REVERSAL, TRANCHE_REVERSAL, RATE, RECEIPT, REPORT, LATE, QUANTITY, REQUEST,
         ASSET, MASTER)
TABS = ("mine", "all", "approved")
#: fix-14 (FLOW-034 §2): read from the decided records, by period and page
HISTORY_TABS = ("requests", "decided")
PAGE, MAX_PAGE = 25, 40

#: at most this many rows are read per queue (``truncated`` tells the screen)
CAP = 300
#: FLOW-034 §Срокове: three days unless the record says otherwise; overdue decides nothing
DUE_DAYS = 3

_SAME_PERSON = {"code": "SAME_PERSON", "message": "Вие сте го поискали — одобрява друг човек"}
_SELF_WORK = {"code": "SAME_PERSON", "message": "Записът е ваш или сте го въвели — одобрява друг човек"}
_ROLE = {"code": "ROLE", "message": "Вашата роля не решава този запис"}


def _call(method: str, path: str, body: Optional[dict] = None, key: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"method": method, "path": path, "body": body or {}}
    if key:
        out["idempotency_key"] = key
    return out


# ═══════════════════════════════════════════════════════════════════ approved request → its route
def _execution(appr: dict) -> Optional[Dict[str, Any]]:
    """How the SAME request is sent again, and which roles its route accepts. The body must be
    the one the approval is bound to (``request_fingerprint``), or the gate answers 409."""
    action, req = appr.get("action"), appr.get("request") or {}
    subject, aid = appr.get("subject") or {}, appr["id"]
    flat = {**req, "approval_id": aid}
    body = {**(req.get("body") or {}), "approval_id": aid}
    reason = {"reason": req.get("reason"), "approval_id": aid}
    row_id = req.get("subcontractor_payment_id")

    def without(key):
        return {k: x for k, x in flat.items() if k != key}

    known = {
        "hr.advance.create": (FINANCE_ROLES, "POST", "/advances", flat),
        "finance.contract_tranche_payment.create": (
            FINANCE_ROLES, "POST", "/contract-payments/%s/pay-tranche" % req.get("contract_payment_id"),
            without("contract_payment_id")),
        "finance.subcontractor_payment.create": (FINANCE_ROLES, "POST", "/subcontractor-payments", flat),
        "finance.subcontractor_advance.create": (              # R39: the advance's own holders
            ("Owner", "Accountant"), "POST", "/subcontractor-packages/%s/advances" % req.get("package_id"),
            without("package_id")),
        "finance.subcontractor_payment_reversal.execute": (
            FINANCE_ROLES, "POST", "/subcontractor-payments/%s/reversal" % row_id, reason),
        "finance.subcontractor_advance_reversal.execute": (
            ("Owner", "Accountant"), "POST",
            "/subcontractor-packages/%s/advances/%s/reversal" % (subject.get("package_id"), row_id), reason),
        "finance.payment.create": (FINANCE_ROLES, "POST", "/finance/payments", body),
        "finance.other_expense.create": (FINANCE_ROLES, "POST", "/finance/other-expense", body),
        "finance.invoice_payment.create": (
            FINANCE_ROLES, "POST", "/finance/invoices/%s/payments" % req.get("invoice_id"), body),
        "finance.allocation.cancel": (
            FINANCE_ROLES, "DELETE", "/finance/invoices/%s/payments/%s" % (
                subject.get("invoice_id"), subject.get("allocation_id")), reason),
        "finance.payment.reverse": (
            FINANCE_ROLES, "DELETE", "/finance/payments/%s" % req.get("payment_id"), reason),
        "accountable.reimburse.create": (
            FINANCE_ROLES, "POST", "/accountable/accounts/%s/reimburse" % req.get("account_id"), body),
        "pay_run.mark_paid": (
            OWNER_ADMIN, "POST", "/pay-runs/%s/mark-paid" % req.get("pay_run_id"),
            {"accounts": {r[0]: r[2] for r in req.get("rows") or []}, "approval_id": aid}),
    }
    if action not in known:
        return None
    roles, method, path, payload = known[action]
    # „Аванси“ (components/AdvanceApprovals.js) sends the same approved advance: the same key
    key = ("advance-approved-" if action == "hr.advance.create" else "approved-") + aid
    return {"roles": roles, **_call(method, path, payload, key)}


def _payment_link(appr: dict) -> str:
    action, subject = appr.get("action") or "", appr.get("subject") or {}
    if action == "hr.advance.create":
        return "/advances"
    if action.startswith("finance.contract_tranche"):
        return "/contract-payments"
    if action == "pay_run.mark_paid":
        return "/pay-runs"
    if action.startswith("accountable."):
        return "/finance/accounts"
    if subject.get("invoice_id"):
        return "/finance/invoices/%s" % subject["invoice_id"]
    if action.startswith("finance.subcontractor") and subject.get("project_id"):
        return "/projects/%s" % subject["project_id"]
    return "/finance/payments"


def _is_reversal(action: str) -> bool:
    return "reversal" in action or action.endswith((".reverse", ".cancel"))


# ═══════════════════════════════════════════════════════════════════ the caller
class _Viewer:
    def __init__(self, request: Request, user: dict):
        self.request, self.user, self.id, self.role = request, user, user["id"], user.get("role")
        self.tenant = TenantData.for_user(db, user)
        self.org_id = user["org_id"]
        self.money = False
        self.projects: Optional[Set[str]] = None       # None = the whole firm
        self.truncated = False
        self.mine_only = False                         # fix-14 „Моите заявки“: what I asked for, any project
        self._modules: Dict[str, bool] = {}

    async def load(self) -> "_Viewer":
        if self.role not in INBOX_ROLES:
            raise HTTPException(status_code=403, detail={
                "error_code": "APPROVALS_FORBIDDEN", "message": "Нямате достъп до „Одобрения“"})
        self.money = self.role in FINANCE_ROLES and await money_values_visible(self.request, self.user)
        if self.role == "SiteManager":
            mine = set(await project_team.assigned_project_ids(self.tenant, self.id))
            led = await self.tenant.projects.find(
                {"org_id": self.org_id, "default_site_manager_id": self.id}, {"_id": 0, "id": 1}).to_list(1000)
            self.projects = mine | {p["id"] for p in led}
        return self

    async def has(self, module: str) -> bool:
        """The module gate of the queue's own routes (``require_m2`` / ``m4`` / ``m5``)."""
        if module not in self._modules:
            self._modules[module] = (await check_module_access_for_org(self.org_id, module))[0]
        return self._modules[module]

    @property
    def scope(self) -> dict:
        return {} if self.projects is None or self.mine_only else {"project_id": {"$in": sorted(self.projects)}}

    def own(self, *fields: str) -> dict:
        return {"$or": [{f: self.id} for f in fields]} if self.mine_only else {}

    async def read(self, cursor) -> List[dict]:
        rows = await cursor.to_list(CAP + 1)
        if len(rows) > CAP:
            self.truncated = True
        return rows[:CAP]


def _row(kind: str, source_id: str, **kw) -> Dict[str, Any]:
    return {"key": "%s:%s" % (kind, source_id), "kind": kind, "source_id": source_id, "status": "pending",
            "title": None, "action": None, "project_id": None, "requested_by": None, "requested_at": None,
            "details": {}, "can_approve": False, "can_reject": False, "approve_in_source": False,
            "withdraw": False, "blocked": None, "approve": None, "reject": None, "execute": None, **kw}


# ═══════════════════════════════════════════════════════════════════ the queues
async def _payments(v: _Viewer, status: str) -> List[dict]:
    """Р118 / Р119: every payment and reversal above the firm's limit (Payment Core)."""
    if not v.money or not await v.has("M5"):
        return []
    rows = await v.read(v.tenant.payment_approvals.find(
        {"status": status, **v.own("requested_by")}, {"_id": 0}).sort("requested_at", 1))
    out = []
    for a in rows:
        s, own = a.get("subject") or {}, a.get("requested_by") == v.id
        path = "/payment-approvals/%s" % a["id"]
        row = _row(
            REVERSAL if _is_reversal(a.get("action") or "") else PAYMENT, a["id"], status=status,
            action=a.get("action"), project_id=s.get("project_id"), requested_by=a.get("requested_by"),
            requested_at=a.get("requested_at"), amount=a.get("amount"), currency=a.get("currency") or "EUR",
            title=s.get("recipient_name") or s.get("counterparty_name") or s.get("invoice_no")
            or s.get("pay_run_number"),
            details={"limit": a.get("limit"), "advance_type": s.get("advance_type"),
                     "reason": s.get("reason") or (a.get("request") or {}).get("reason"),
                     "invoice_no": s.get("invoice_no"), "period_start": s.get("period_start"),
                     "period_end": s.get("period_end"), "employees": s.get("employees"),
                     "decided_by": a.get("decided_by"), "decided_at": a.get("decided_at")},
            link=_payment_link(a),
            _person=s.get("user_id") or s.get("worker_id") or s.get("holder_user_id"),
            _subcontractor=s.get("subcontractor_id"))
        if status == payment_core.APPROVAL_PENDING:
            row.update(can_approve=not own, can_reject=True, withdraw=own, blocked=_SAME_PERSON if own else None,
                       approve=_call("POST", path + "/approve"), reject=_call("POST", path + "/reject"))
        else:
            run = _execution(a)
            if run and v.role in run.pop("roles"):
                row["execute"] = run
            else:
                row["blocked"] = _ROLE
        out.append(row)
    return out


async def _tranche_reversals(v: _Viewer) -> List[dict]:
    """Р104: always two people, whatever the amount (hr.py ``reversal-approve``)."""
    if not v.money or not await v.has("M4"):
        return []
    waiting = ["pending", "approving"]           # an interrupted approval resumes from „approving“
    docs = await v.read(v.tenant.contract_payments.find(
        {"org_id": v.org_id, "tranches.reversal_request.status": {"$in": waiting}}, {"_id": 0}))
    out = []
    for d in docs:
        for i, tr in enumerate(d.get("tranches") or []):
            req = tr.get("reversal_request") or {}
            if req.get("status") not in waiting:
                continue
            own = req.get("requested_by") == v.id
            if v.mine_only and not own:
                continue
            path, body = "/contract-payments/%s/tranches/%d" % (d["id"], i), {"request_id": req["id"]}
            out.append(_row(
                TRANCHE_REVERSAL, req["id"], title=d.get("worker_name"), project_id=d.get("site_id"),
                requested_by=req.get("requested_by"), requested_at=req.get("requested_at"),
                amount=tr.get("amount"), currency=tr.get("currency") or "EUR", link="/contract-payments",
                details={"reason": req.get("reason"), "tranche": i + 1, "description": d.get("description")},
                can_approve=not own, can_reject=not own and req["status"] == "pending",
                blocked=_SAME_PERSON if own else None,
                approve=_call("POST", path + "/reversal-approve", body),
                reject=_call("POST", path + "/reversal-reject", body)))
    return out


async def _rates(v: _Viewer) -> List[dict]:
    """FLOW-002: a changed pay rate waits for another person (services/rate_history.py)."""
    if not v.money or not await v.has("M4"):
        return []
    docs = await v.read(v.tenant.employee_profiles.find(
        {"org_id": v.org_id, "rate_history.status": rate_history.PENDING},
        {"_id": 0, "user_id": 1, "rate_history": 1}))
    out = []
    for p in docs:
        h = rate_history.pending_of(p)
        if not h:
            continue
        own = h.get("requested_by") == v.id
        if v.mine_only and not own:
            continue
        path = "/employees/%s/rate-changes/%s" % (p["user_id"], h["id"])
        out.append(_row(
            RATE, h["id"], requested_by=h.get("requested_by"), requested_at=h.get("requested_at"),
            link="/employees/%s" % p["user_id"], _person=p["user_id"],
            details={"reason": h.get("reason"), "effective_from": h.get("effective_from"),
                     "before": h.get("before"), "after": h.get("after")},
            can_approve=not own, can_reject=True, withdraw=own, blocked=_SAME_PERSON if own else None,
            approve=_call("POST", path + "/approve"), reject=_call("POST", path + "/reject")))
    return out


async def _receipts(v: _Viewer, light: bool) -> List[dict]:
    office = v.role in FINANCE_ROLES
    if not v.money and (office or not v.mine_only):
        return []
    docs = await v.read(v.tenant.ocr_invoice_intake.find(
        {"flow": rc.FLOW, "status": rc.STATUS_SUBMITTED, **v.own("buyer_user_id")}, {"_id": 0}).sort("submitted_at", 1))
    out = []
    for d in docs:
        mine = office and (d.get("buyer_user_id") != v.id or v.role == "Owner")     # Р198: the one exception
        path = "/receipts/%s" % d["id"]
        row = _row(
            RECEIPT, d["id"], title=d.get("supplier_name"), requested_by=d.get("buyer_user_id"),
            requested_at=d.get("submitted_at") or d.get("created_at"), amount=rc.receipt_total(d),
            currency=d.get("currency") or "EUR", link=("/finance/receipts?id=%s" if office else "/portal/receipts?id=%s") % d["id"],
            details={"receipt_no": d.get("receipt_no"), "paid_with": d.get("paid_with"),
                     "lines": len(d.get("lines") or [])},
            can_approve=mine, can_reject=mine, blocked=None if mine else _SELF_WORK,
            approve=_call("POST", path + "/approve"), reject=_call("POST", path + "/reject"))
        if mine and not light:
            ready = (await rc.approval_state(v.tenant, d))["can_approve"]
            needs_card = d.get("paid_with") == rc.PAID_CARD and not d.get("account_id")
            if not ready:
                row.update(can_approve=False, approve_in_source=True, blocked={
                    "code": "RECEIPT_CHECKS",
                    "message": "Бонът има непроверени или спорни редове — решава се в самия бон"})
            elif needs_card:
                row.update(can_approve=False, approve_in_source=True, blocked={
                    "code": "CARD_ACCOUNT", "message": "Изберете сметката на картата в самия бон"})
        out.append(row)
    return out


def _report_facts(d: dict) -> Dict[str, Any]:
    """The flat line (LAB-R96) and the old document with ``day_entries`` in one shape."""
    entries = d.get("day_entries") or []
    if entries:
        pids = [e.get("project_id") for e in entries]
        hours = sum(float(e.get("hours_worked") or 0) for e in entries)
        what = ", ".join(str(e["work_description"]) for e in entries if e.get("work_description"))
    else:
        pids, hours, what = [d.get("project_id")], float(d.get("hours") or 0), d.get("smr_type")
    return {"projects": [p for p in pids if p], "hours": round(hours, 2), "activity": what or None,
            "worker": d.get("worker_id") or d.get("employee_id"), "date": d.get("date") or d.get("report_date")}


def _report_row(v: _Viewer, d: dict, kind: str) -> Optional[dict]:
    f, late = _report_facts(d), kind == LATE
    if v.projects is not None and not v.mine_only and (not f["projects"] or not set(f["projects"]) <= v.projects):
        return None
    pid = f["projects"][0] if f["projects"] else None
    own = labor.is_self_approval(d, v.user)
    role_ok = v.role in (labor.LATE_CONFIRM_ROLES if late else labor.APPROVER_ROLES)
    base = ("/labor/lines/%s/%%s-late" if late else "/daily-reports/%s/%%s") % d["id"]
    row = _row(
        kind, d["id"], title=d.get("worker_name"), project_id=pid, _person=f["worker"],
        requested_by=d.get("submitted_by") or d.get("filed_by") or d.get("created_by") or f["worker"],
        requested_at=d.get("late_requested_at") or d.get("submitted_at") or d.get("created_at") or f["date"],
        link="/all-reports?worker_id=%s&project_id=%s%s" % (
            f["worker"] or "", pid or "", "" if late else "&report_status=SUBMITTED"),
        details={"date": f["date"], "hours": f["hours"], "activity": f["activity"],
                 "reason": d.get("late_reason") if late else None},
        can_approve=role_ok and not own, can_reject=role_ok and not own,
        blocked=_ROLE if not role_ok else _SELF_WORK if own else None,
        # В4: the office gives a reason for a late report also when it confirms it
        approve=dict(_call("POST", base % ("confirm" if late else "approve")), reason_required=late),
        reject=_call("POST", base % "reject"))
    if not late and row["can_approve"] and (f["hours"] > labor.OVER_8 or d.get("over_8_confirmed")):
        # the overtime split and its coefficient are chosen in the report screen, never silently
        row.update(can_approve=False, approve_in_source=True, blocked={
            "code": "OVER_8", "message": "Над 8 часа — извънредните се решават в отчета"})
    return row


async def _reports(v: _Viewer) -> List[dict]:
    if not await v.has("M4"):
        return []
    sent = {"$or": [{"status": {"$in": ["Submitted", "SUBMITTED"]}}, {"approval_status": "SUBMITTED"}]}
    clauses: List[dict] = [sent]
    mine = [v.own("submitted_by", "filed_by", "created_by", "worker_id", "employee_id")] if v.mine_only else []
    clauses += mine
    if v.projects is not None and not v.mine_only:
        pids = {"$in": sorted(v.projects)}
        clauses.append({"$or": [{"project_id": pids}, {"day_entries.project_id": pids}]})
    reports = v.tenant.employee_daily_reports
    out = [_report_row(v, d, REPORT) for d in await v.read(
        reports.find({"org_id": v.org_id, "$and": clauses}, {"_id": 0}).sort("date", 1))]
    if v.role in labor.LATE_CONFIRM_ROLES or v.mine_only:
        out += [_report_row(v, d, LATE) for d in await v.read(
            reports.find({"$and": [{"org_id": v.org_id, "status": labor.LATE_STATUS}, *mine]}, {"_id": 0}).sort("date", 1))]
    return [r for r in out if r]


async def _quantities(v: _Viewer) -> List[dict]:
    """Акорд (Р100): the measured quantity; never its unit price here (R31)."""
    if not await v.has("M4"):
        return []
    recs = await v.read(v.tenant.labor_quantity_approvals.find(
        {"org_id": v.org_id, "status": quantities.PENDING, **v.scope,
         **v.own("entered_by", "worker_id")}, {"_id": 0}).sort("entered_at", 1))
    lines = {d["id"]: d for d in await v.tenant.employee_daily_reports.find(
        {"id": {"$in": [r.get("report_id") for r in recs]}}, {"_id": 0}).to_list(CAP)} if recs else {}
    out = []
    for r in recs:
        line = lines.get(r.get("report_id")) or {}
        role_ok = v.role in quantities.APPROVER_ROLES
        own = v.id in {r.get("worker_id"), r.get("entered_by")} | labor.self_approval_ids(line)
        path = "/labor-quantities/%s" % r["id"]
        row = _row(
            QUANTITY, r["id"], project_id=r.get("project_id"), requested_by=r.get("entered_by"),
            requested_at=r.get("entered_at"), link="/labor-quantities?project_id=%s" % r.get("project_id"),
            _person=r.get("worker_id"),
            details={"date": r.get("date"), "activity": r.get("smr_type"), "quantity": r.get("entered_quantity"),
                     "unit": r.get("unit"), "reason": r.get("note")},
            can_approve=role_ok and not own, can_reject=role_ok and not own,
            blocked=_ROLE if not role_ok else _SELF_WORK if own else None,
            approve=_call("POST", path + "/approve"), reject=_call("POST", path + "/reject"))
        if row["can_approve"] and quantities.line_status(line) != "APPROVED":
            row.update(can_approve=False, blocked={
                "code": "HOURS_FIRST", "message": "Първо се одобряват часовете на реда, после количеството"})
        out.append(row)
    return out


async def _requests(v: _Viewer) -> List[dict]:
    if not await v.has("M2"):
        return []
    rows = await v.read(v.tenant.material_requests.find(
        {"status": {"$in": [WAIT, LEGACY_WAIT]}, **v.scope, **v.own("requested_by", "created_by")}, {"_id": 0}).sort("created_at", 1))
    decides = v.role in DECIDER_ROLES
    out = []
    for r in rows:
        items = [{"name": ln.get("material_name"), "qty": ln.get("qty_requested"), "unit": ln.get("unit")}
                 for ln in r.get("lines") or []]
        out.append(_row(
            REQUEST, r["id"], title=r.get("request_number"), project_id=r.get("project_id"),
            requested_by=r.get("requested_by") or r.get("created_by"), requested_at=r.get("created_at"),
            link="/requests?tab=wait&id=%s" % r["id"],
            details={"items": items[:5], "lines": len(items), "needed_date": r.get("needed_date"),
                     "reason": r.get("notes")},
            # Р186: the approval names where from, who brings it and the Master items → its own screen
            approve_in_source=decides, can_reject=decides, blocked=None if decides else _ROLE,
            reject=_call("POST", "/material-requests/%s/reject" % r["id"])))
    return out


async def _assets(v: _Viewer) -> List[dict]:
    decides = v.role in OWNER_ADMIN                    # GET /assets/intake/pending: require_admin
    if not decides and not v.mine_only:
        return []
    rows = await v.read(v.tenant.asset_intake_pending.find(
        {"org_id": v.org_id, "status": "pending", **v.own("submitted_by")}, {"_id": 0, "photo_b64": 0}).sort("submitted_at", 1))
    out = []
    for r in rows:
        s, path = r.get("suggestion") or {}, "/assets/intake/%s" % r["id"]
        out.append(_row(
            ASSET, r["id"], title=s.get("name") or s.get("type_label"),
            project_id=r.get("location_id") if r.get("location_type") == "project" else None,
            requested_by=r.get("submitted_by"), requested_by_name=r.get("submitted_by_name"),
            requested_at=r.get("submitted_at"), amount=s.get("estimated_price_eur"), currency="EUR",
            link="/assets/intake-review" if decides else None,
            details={"brand": s.get("brand"), "model": s.get("model"), "serial_no": s.get("serial_no"),
                     "location": r.get("location_name")},
            can_approve=decides, can_reject=decides, blocked=None if decides else _ROLE,
            approve=_call("POST", path + "/approve"), reject=_call("POST", path + "/reject")))
    return out


async def _master_data(v: _Viewer) -> List[dict]:
    """Through the Master Data guard itself (its mode, catalog action and tenant context)."""
    from app.master_data import review
    from app.routes import master_data as md
    actions = md._role_actions(v.user)
    if md.ACTION_PENDING_READ not in actions:
        return []
    try:
        gate = await md._guard(md.ACTION_PENDING_READ)(v.request, v.user)
        rows = [] if gate.off else await review.list_pending(gate.ctx, mode=gate.mode, limit=200)
    except HTTPException:
        return []                                      # misconfigured / not allowed: no queue here
    decides, rejects = md.ACTION_APPROVE in actions, md.ACTION_REJECT in actions
    return [_row(
        MASTER, r["id"], title=r.get("raw_value"), requested_by=r.get("created_by"),
        requested_at=r.get("created_at"), link="/data/master-data",
        details={"entity_type": r.get("entity_type"), "source": r.get("source_channel")},
        # FLOW-032: a person maps it to a record or creates one → the review screen
        approve_in_source=decides, can_reject=rejects, blocked=None if decides or rejects else _ROLE,
        reject=_call("POST", "/master-data/pending/%s/reject" % r["id"])) for r in rows
        if not v.mine_only or r.get("created_by") == v.id]


async def _waiting(v: _Viewer, light: bool = False) -> List[dict]:
    return [*await _payments(v, payment_core.APPROVAL_PENDING), *await _tranche_reversals(v),
            *await _rates(v), *await _receipts(v, light), *await _reports(v), *await _quantities(v),
            *await _requests(v), *await _assets(v), *await _master_data(v)]


def _mine(row: dict) -> bool:
    """Waits for ME: I may decide it (a withdrawal of my own request is not a decision)."""
    return bool((row["can_approve"] or row["can_reject"] or row["approve_in_source"]) and not row["withdraw"])


# ═══════════════════════════════════════════════════════════════════ the answer
async def _names(coll, ids: Iterable[Optional[str]], *fields: str) -> Dict[str, str]:
    wanted = sorted({i for i in ids if i})
    if not wanted:
        return {}
    rows = await coll.find({"id": {"$in": wanted}},
                           {"_id": 0, "id": 1, **{f: 1 for f in fields}}).to_list(len(wanted))
    return {r["id"]: " ".join(str(r[f]) for f in fields if r.get(f)).strip() for r in rows}


def _due(row: dict, now: datetime) -> None:
    try:
        at = datetime.fromisoformat(str(row.get("requested_at") or "").replace("Z", "+00:00"))
    except ValueError:
        row.update(due_at=None, overdue=False)
        return
    due = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) + timedelta(days=DUE_DAYS)
    row.update(due_at=due.isoformat(), overdue=due < now)


async def _finish(v: _Viewer, rows: List[dict]) -> List[dict]:
    """Names, due date, order; without the money right no amount leaves the server."""
    users = await _names(v.tenant.users, [x for r in rows for x in (
        r["requested_by"], r.get("_person"), r.get("decided_by"), r["details"].get("decided_by"))], "first_name", "last_name")
    subs = await _names(v.tenant.subcontractors, [r.get("_subcontractor") for r in rows], "name")
    projects = await _names(v.tenant.projects, [r["project_id"] for r in rows], "name")
    now = datetime.now(timezone.utc)
    for r in rows:
        person, sub = users.get(r.pop("_person", None) or ""), subs.get(r.pop("_subcontractor", None) or "")
        r["title"] = str(r["title"] or person or sub or "") or None
        if person and person != r["title"]:
            r["details"]["person"] = person
        r["requested_by_name"] = users.get(r["requested_by"] or "") or r.get("requested_by_name")
        if r.get("decided_by"):
            r["decided_by_name"] = users.get(r["decided_by"])
        r["project_name"] = projects.get(r["project_id"] or "")
        if r["details"].get("decided_by"):
            r["details"]["decided_by"] = users.get(r["details"]["decided_by"])
        r["details"] = {k: x for k, x in r["details"].items() if x not in (None, "", [])}
        if not v.money:
            r.pop("amount", None)
            r.pop("currency", None)
        if not r.get("outcome"):                       # what is decided has no deadline
            _due(r, now)
    if any(r.get("outcome") for r in rows):
        return rows                                    # „Решени“ keep their own order
    rows.sort(key=lambda r: (not r["overdue"], str(r["requested_at"] or "")))
    return rows


@router.get("/approvals")
async def list_approvals(request: Request, tab: str = "mine", kind: Optional[str] = None,
                         date_from: Optional[str] = None, date_to: Optional[str] = None,
                         page: int = Query(1, ge=1, le=MAX_PAGE), record: Optional[str] = None,
                         user: dict = Depends(get_current_user)):
    """The inbox. ``counts`` and ``kinds`` ignore ``kind`` so the filter can show them all.
    ``date_from`` / ``date_to`` / ``page`` / ``record`` belong to „Моите заявки“ and „Решени“."""
    if tab not in TABS + HISTORY_TABS or (kind and kind not in KINDS):
        raise HTTPException(status_code=422, detail={
            "error_code": "FILTER_INVALID", "message": "Непознат раздел или вид"})
    v = await _Viewer(request, user).load()
    waiting = await _waiting(v)
    lists = {"mine": [r for r in waiting if _mine(r)], "all": waiting,
             "approved": await _payments(v, payment_core.APPROVAL_APPROVED)}
    if tab in HISTORY_TABS:
        return {"tab": tab, "counts": {k: len(x) for k, x in lists.items()}, "all_kinds": list(KINDS),
                "shows_money": v.money, **await _history(v, tab, kind, date_from, date_to, page, record)}
    kinds: Dict[str, int] = {}
    for r in lists[tab]:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    rows = [r for r in lists[tab] if not kind or r["kind"] == kind]
    return {"tab": tab, "counts": {k: len(x) for k, x in lists.items()}, "kinds": kinds,
            "items": await _finish(v, rows), "shows_money": v.money, "truncated": v.truncated}


async def _history(v: _Viewer, tab: str, kind: Optional[str], date_from: Optional[str],
                   date_to: Optional[str], page: int, record: Optional[str]) -> Dict[str, Any]:
    """FLOW-034 „Създадени от мен“ / „Решени“. ``record`` = ``kind:id`` — that one record, whatever
    the period (the address in a notice). What still waits stands before the decided, on page 1."""
    q = history.HistoryQuery(mine=tab == "requests", kind=kind, **history.period(date_from, date_to))
    if record:
        q.kind, _, q.record_id = record.partition(":")
        if q.kind not in KINDS or not q.record_id:
            raise HTTPException(status_code=422, detail={
                "error_code": "FILTER_INVALID", "message": "Непознат запис"})
        page = 1
    q.need = page * PAGE + 1
    rows = await history.decided(v, q, payment_link=_payment_link, report_facts=_report_facts)
    cut = [_row(r.pop("kind"), r.pop("source_id"), **r) for r in rows[(page - 1) * PAGE:page * PAGE]]
    waiting: List[dict] = []
    v.truncated = False
    if q.mine and page == 1:
        v.mine_only = True
        waiting = [r for r in await _waiting(v) if (not q.kind or r["kind"] == q.kind)
                   and (not q.record_id or r["source_id"] == q.record_id)]
    out = {"waiting": await _finish(v, waiting), "items": await _finish(v, cut), "page": page,
           "has_more": len(rows) > page * PAGE and page < MAX_PAGE, "truncated": v.truncated}
    if not v.money:                                    # a free text may name an amount (Р182)
        for r in out["waiting"] + out["items"]:
            for box, key in ((r, "decision_reason"), (r["details"], "reason")):
                if box.get(key):
                    box[key] = _no_amount_text(box[key])
    return out


@router.get("/approvals/count")
async def count_approvals(request: Request, user: dict = Depends(get_current_user)):
    """The menu badge. A role without the inbox gets 0 (the menu does not ask for it anyway)."""
    if user.get("role") not in INBOX_ROLES:
        return {"count": 0, "approved": 0}
    v = await _Viewer(request, user).load()
    return {"count": sum(1 for r in await _waiting(v, light=True) if _mine(r)),
            "approved": sum(1 for r in await _payments(v, payment_core.APPROVAL_APPROVED) if r["execute"])}
