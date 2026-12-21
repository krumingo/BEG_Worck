"""
RC90 WP-12 — pause / resume and financial close of a project (FLOW-001 P-04, P-04A, P-07, P-10).

Canon (FLOW-001, BUSINESS LOCK):

* P-04A „При временно спиране се изискват причина, кой го е поискал, отговорна страна,
  засегнат scope, дата, условие за възобновяване“; „При възобновяване се проверяват условията
  за продължаване, актуалните цени, материали, ресурси, риск, график, договорен/финансов
  ефект и необходимостта от анекс или допълнителна оферта. Спирането и възобновяването
  създават AuditEvent“.
* P-07 „Собственик / Управител и Администратор могат да … временно спират, възобновяват,
  приключват и архивират обекти“ — Owner / Admin only here (a project manager's right
  „зависи от RoleAssignment и Approval policy“, which has no model yet).
* P-10 „Обектът може да стане Приключен финансово само след проверка за незатворени
  финансови, складови, payroll, подизпълнителски, вземания/задължения … Ретенции и
  гаранционни задържания с бъдещ падеж не блокират приключването, но остават активни“.

Status names (the legacy codes stay; the UI labels follow P-04): ``Active`` = Активен,
``Paused`` = Временно спрян, ``Completed`` = Приключен технически, ``FinanciallyClosed``
(new) = Приключен финансово, ``Archived`` = Архивиран.

Fields on ``projects`` (no new collection): ``pause`` (the current pause, ``None`` when not
paused), ``pause_history`` (every pause with its resume), ``financial_close`` (who / when /
the check that allowed it). Every change: Idempotency-Key, one transaction with its canonical
AuditEvent (``project_lifecycle.keyed_transaction``), compare-and-set on the status.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from app.services import project_lifecycle as lifecycle
from app.services.client_acts import INVOICE_CLOSED

PAUSED = "Paused"
FIN_CLOSED = "FinanciallyClosed"
PAUSABLE = frozenset({"Active"})
RESUMABLE = frozenset({"Paused", "Stopped"})
#: P-04A „отговорна страна“.
RESPONSIBLE_PARTIES = ("client", "beg", "subcontractor", "supplier", "designer", "authority",
                       "weather", "other")
#: P-04A „засегнат scope“: the whole project or a named part of it.
PAUSE_SCOPES = ("whole", "part")
#: P-04A resume check — every point is answered (true = checked) before the project resumes.
RESUME_CHECKS = ("conditions", "prices", "materials", "resources", "risk", "schedule",
                 "contract_effect")
LIFECYCLE_ROLES = ("Owner", "Admin")
SMALL = 0.005


def require_lifecycle_role(user: Dict[str, Any]) -> None:
    if user.get("role") not in LIFECYCLE_ROLES:
        raise lifecycle.refuse(403, "LIFECYCLE_ROLE_REQUIRED",
                               "Активиране, спиране, възобновяване и приключване на обект — само "
                               "Собственик/Управител или Администратор (FLOW-001 P-07)")


def _text(body: Dict[str, Any], field: str, *, required: bool = True, limit: int = 500) -> Optional[str]:
    value = body.get(field)
    value = value.strip() if isinstance(value, str) else ""
    if not value:
        if required:
            raise lifecycle.refuse(400, "FIELD_REQUIRED", "Попълнете „%s“" % field, field=field)
        return None
    if len(value) > limit:
        raise lifecycle.refuse(422, "FIELD_TOO_LONG", "Най-много %d знака" % limit, field=field)
    return value


def validate_pause(body: Any) -> Dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    reason = lifecycle.require_reason(body.get("reason"))
    party = body.get("responsible_party")
    if party not in RESPONSIBLE_PARTIES:
        raise lifecycle.refuse(400, "RESPONSIBLE_PARTY_REQUIRED",
                               "Изберете отговорна страна", allowed=list(RESPONSIBLE_PARTIES))
    scope = body.get("scope") or "whole"
    if scope not in PAUSE_SCOPES:
        raise lifecycle.refuse(400, "PAUSE_SCOPE_INVALID", "Обхват: целият обект или част",
                               allowed=list(PAUSE_SCOPES))
    out = {
        "reason": reason,
        "requested_by": _text(body, "requested_by", limit=200),
        "responsible_party": party,
        "scope": scope,
        "scope_note": _text(body, "scope_note", required=(scope == "part")),
        "pause_date": _text(body, "pause_date", limit=10),
        "resume_condition": _text(body, "resume_condition"),
        "expected_resume_date": _text(body, "expected_resume_date", required=False, limit=10),
    }
    for f in ("pause_date", "expected_resume_date"):
        if out[f] and not _is_date(out[f]):
            raise lifecycle.refuse(422, "DATE_INVALID", "Датата е ГГГГ-ММ-ДД", field=f)
    return out


def validate_resume(body: Any) -> Dict[str, Any]:
    body = body if isinstance(body, dict) else {}
    reason = lifecycle.require_reason(body.get("reason"))
    checks = body.get("checks") if isinstance(body.get("checks"), dict) else {}
    missing = [c for c in RESUME_CHECKS if checks.get(c) is not True]
    if missing:
        raise lifecycle.refuse(409, "RESUME_CHECKS_INCOMPLETE",
                               "Преди възобновяване проверете: " + ", ".join(missing),
                               missing=missing)
    return {"reason": reason, "checks": {c: True for c in RESUME_CHECKS},
            "needs_annex_or_extra_offer": bool(body.get("needs_annex_or_extra_offer")),
            "note": _text(body, "note", required=False)}


def _is_date(value: str) -> bool:
    import datetime as _dt
    try:
        _dt.date.fromisoformat(value)
        return True
    except ValueError:
        return False


async def pause_project(tenant, user: Dict[str, Any], project: Dict[str, Any],
                        data: Dict[str, Any], key: str) -> Dict[str, Any]:
    project_id, current = project["id"], project.get("status", "Draft")

    async def precheck():
        # after the key lookup, so a replay of a done pause returns its answer, not a 409
        if current not in PAUSABLE:
            raise lifecycle.refuse(409, "PROJECT_NOT_PAUSABLE",
                                   "Временно спиране само на активен обект (сега: %s)" % current,
                                   current_status=current)
    now = lifecycle.now_iso()
    pause = {"id": str(uuid.uuid4()), **data, "paused_at": now, "paused_by": user["id"],
             "from_status": current, "resumed_at": None, "resumed_by": None}

    async def work(session):
        res = await tenant.projects.update_one(
            {"id": project_id, "status": current},
            {"$set": {"status": PAUSED, "status_reason": data["reason"], "pause": pause,
                      "updated_at": now},
             "$push": {"pause_history": pause}}, session=session)
        if res.matched_count != 1:
            raise lifecycle.refuse(409, "STATUS_CHANGED", "Статусът на обекта току-що се промени")
        await lifecycle.audit(session, user, action="project.paused", entity_type="project",
                              entity_id=project_id, reason=data["reason"], key=key,
                              diff={"before": {"status": current},
                                    "after": {"status": PAUSED}, "pause": pause})
        return await tenant.projects.find_one({"id": project_id}, {"_id": 0}, session=session)

    return await lifecycle.keyed_transaction(user, key, "project.pause",
                                             {"project_id": project_id, **data}, work,
                                             precheck=precheck)


async def resume_project(tenant, user: Dict[str, Any], project: Dict[str, Any],
                         data: Dict[str, Any], key: str) -> Dict[str, Any]:
    project_id, current = project["id"], project.get("status", "Draft")

    async def precheck():
        if current not in RESUMABLE:
            raise lifecycle.refuse(409, "PROJECT_NOT_PAUSED",
                                   "Възобновява се само временно спрян обект (сега: %s)" % current,
                                   current_status=current)
    now = lifecycle.now_iso()
    pause = project.get("pause") or {}
    resume = {**data, "resumed_at": now, "resumed_by": user["id"]}

    async def work(session):
        update: Dict[str, Any] = {"$set": {"status": "Active", "status_reason": data["reason"],
                                           "pause": None, "last_resume": resume,
                                           "updated_at": now}}
        kw: Dict[str, Any] = {}
        if pause.get("id"):
            update["$set"].update({"pause_history.$[p].resumed_at": now,
                                   "pause_history.$[p].resumed_by": user["id"],
                                   "pause_history.$[p].resume": resume})
            kw["array_filters"] = [{"p.id": pause["id"]}]
        res = await tenant.projects.update_one({"id": project_id, "status": current}, update,
                                               session=session, **kw)
        if res.matched_count != 1:
            raise lifecycle.refuse(409, "STATUS_CHANGED", "Статусът на обекта току-що се промени")
        await lifecycle.audit(session, user, action="project.resumed", entity_type="project",
                              entity_id=project_id, reason=data["reason"], key=key,
                              diff={"before": {"status": current}, "after": {"status": "Active"},
                                    "pause_id": pause.get("id"), "resume": resume})
        return await tenant.projects.find_one({"id": project_id}, {"_id": 0}, session=session)

    return await lifecycle.keyed_transaction(user, key, "project.resume",
                                             {"project_id": project_id, **data}, work,
                                             precheck=precheck)


# ═══════════════════════════════════════════════════════════════════ P-10 financial close
async def financial_close_check(tenant, project: Dict[str, Any]) -> Dict[str, Any]:
    """P-10: the open positions of one project (and its sub-projects). ``blockers`` stop the
    financial close; ``tracked`` (retentions with a future due date) do not."""
    pid = project["id"]
    children = await tenant.projects.find({"parent_project_id": pid}, {"_id": 0, "id": 1}).to_list(200)
    pids = [pid] + [c["id"] for c in children]
    in_p = {"project_id": {"$in": pids}}
    blockers: List[Dict[str, Any]] = []
    tracked: List[Dict[str, Any]] = []

    def add(kind: str, label: str, rows: List[Dict[str, Any]], amount_key: Optional[str] = None,
            target: List[Dict[str, Any]] = blockers):
        if not rows:
            return
        item = {"kind": kind, "label": label, "count": len(rows),
                "refs": [r.get("number") or r.get("id") for r in rows][:20]}
        if amount_key:
            item["amount"] = round(sum(float(r.get(amount_key) or 0) for r in rows), 2)
        target.append(item)

    if project.get("status") != "Completed":
        blockers.append({"kind": "status", "label": "Обектът първо е „Приключен технически“",
                         "count": 1, "refs": [project.get("status")]})
    acts = await tenant.client_acts.find({**in_p}, {"_id": 0}).to_list(2000)
    add("client_act_draft", "Чернови на актове към клиента",
        [{"id": a["id"], "number": a.get("act_number")} for a in acts if a.get("status") == "Draft"])
    # BOT4-04: a cancelled invoice frees the act (client_acts.invoice_act), so the act is again
    # accepted work nobody has billed; an invoice that no longer exists counts the same
    act_invoices = [a["invoice_id"] for a in acts if a.get("invoice_id")]
    live = {i["id"] for i in await tenant.invoices.find(
        {"id": {"$in": act_invoices}, "status": {"$nin": sorted(INVOICE_CLOSED)}},
        {"_id": 0, "id": 1}).to_list(None)} if act_invoices else set()
    add("client_act_not_invoiced", "Приети актове без фактура",
        [{"id": a["id"], "number": a.get("act_number"), "v": a.get("subtotal")} for a in acts
         if a.get("status") == "Accepted" and a.get("invoice_id") not in live
         and not a.get("reversed_by_act_id") and a.get("kind") != "reversal"], "v")
    invoices = await tenant.invoices.find(
        {**in_p, "status": {"$nin": ["Cancelled", "Paid", "Reversed"]}},
        {"_id": 0, "id": 1, "invoice_no": 1, "direction": 1, "status": 1,
         "remaining_amount": 1, "total": 1}).to_list(2000)
    open_inv = [i for i in invoices
                if i.get("status") == "Draft" or float(i.get("remaining_amount") or 0) > SMALL]
    add("receivable_open", "Неплатени / неиздадени фактури към клиента",
        [{"id": i["id"], "number": i.get("invoice_no"), "v": i.get("remaining_amount")}
         for i in open_inv if i.get("direction") == "Issued"], "v")
    add("payable_open", "Неплатени фактури на доставчици",
        [{"id": i["id"], "number": i.get("invoice_no"), "v": i.get("remaining_amount")}
         for i in open_inv if i.get("direction") == "Received"], "v")
    sub_acts = await tenant.subcontractor_acts.find({**in_p}, {"_id": 0}).to_list(2000)
    add("subcontractor_act_draft", "Непотвърдени актове на подизпълнители",
        [{"id": a["id"], "number": a.get("act_no")} for a in sub_acts if a.get("status") == "draft"])
    pkgs = await tenant.subcontractor_packages.find({**in_p}, {"_id": 0}).to_list(500)
    add("subcontractor_payable", "Дължимо на подизпълнители",
        [{"id": p["id"], "number": p.get("package_no"), "v": p.get("payable_total")}
         for p in pkgs if float(p.get("payable_total") or 0) > SMALL], "v")
    reports = await tenant.employee_daily_reports.find(
        {**in_p, "status": {"$in": ["SUBMITTED", "Submitted", "Draft", "DRAFT"]}},
        {"_id": 0, "id": 1, "date": 1}).to_list(2000)
    add("labor_unapproved", "Неодобрени дневни отчети",
        [{"id": r["id"], "number": r.get("date")} for r in reports])
    pend = await tenant.pending_expenses.find({**in_p, "status": "pending_approval"},
                                              {"_id": 0, "id": 1, "amount": 1}).to_list(2000)
    add("expense_pending", "Разходи, които чакат одобрение",
        [{"id": p["id"], "v": p.get("amount")} for p in pend], "v")
    # BOT4-05: a receipt (WP-07) sent to the office, or returned for correction, is an expense
    # nobody has closed. The object is on the line's allocation, not on the receipt.
    receipts = await tenant.ocr_invoice_intake.find(
        {"flow": "receipt", "status": {"$in": ["submitted", "returned"]},
         "lines.allocations": {"$elemMatch": {"type": "project", "ref_id": {"$in": pids}}}},
        {"_id": 0, "id": 1, "receipt_no": 1}).to_list(2000)
    add("receipt_pending", "Бонове за обекта, които чакат одобрение или корекция",
        [{"id": r["id"], "number": r.get("receipt_no")} for r in receipts])
    today = lifecycle.now_iso()[:10]
    ret_rows = [{"id": a["id"], "number": a.get("act_number"), "v": a.get("retention_amount"),
                 "due": a.get("retention_due_date")}
                for a in acts if float(a.get("retention_amount") or 0) > SMALL
                and not a.get("retention_released_at") and a.get("status") == "Accepted"
                and not a.get("reversed_by_act_id")]
    future = [r for r in ret_rows if (r.get("due") or "9999-12-31") > today]
    due = [r for r in ret_rows if r not in future]
    add("retention_due", "Задържания с изтекъл падеж (за освобождаване)", due, "v")
    add("retention_future", "Задържания с бъдещ падеж (следят се, не спират)", future, "v",
        target=tracked)
    for p in pkgs:
        if float(p.get("retention_held_total") or 0) > SMALL:
            tracked.append({"kind": "subcontractor_retention", "count": 1,
                            "label": "Задържано от подизпълнител", "refs": [p.get("package_no")],
                            "amount": round(float(p["retention_held_total"]), 2)})
    return {"project_id": pid, "project_ids": pids, "status": project.get("status"),
            "can_close": not blockers, "blockers": blockers, "tracked": tracked,
            "not_checked": ["warehouse_stock_on_site", "payroll_unpaid_rows"],
            "checked_at": lifecycle.now_iso()}


async def financial_close(tenant, user: Dict[str, Any], project: Dict[str, Any], reason: str,
                          key: str) -> Dict[str, Any]:
    project_id = project["id"]
    now = lifecycle.now_iso()
    seen: Dict[str, Any] = {}

    async def precheck():
        # after the key lookup: a replay of a done close returns its answer, not a 409
        check = await financial_close_check(tenant, project)
        if not check["can_close"]:
            raise lifecycle.refuse(409, "FINANCIAL_CLOSE_BLOCKED",
                                   "Има незатворени позиции — обектът не може да бъде приключен "
                                   "финансово", blockers=check["blockers"])
        seen["tracked"] = check["tracked"]

    async def work(session):
        record = {"closed_at": now, "closed_by": user["id"], "reason": reason,
                  "tracked": seen.get("tracked", [])}
        res = await tenant.projects.update_one(
            {"id": project_id, "status": "Completed"},
            {"$set": {"status": FIN_CLOSED, "status_reason": reason, "financial_close": record,
                      "updated_at": now}}, session=session)
        if res.matched_count != 1:
            raise lifecycle.refuse(409, "STATUS_CHANGED", "Статусът на обекта току-що се промени")
        await lifecycle.audit(session, user, action="project.financially_closed",
                              entity_type="project", entity_id=project_id, reason=reason, key=key,
                              diff={"before": {"status": "Completed"},
                                    "after": {"status": FIN_CLOSED}, "tracked": record["tracked"]})
        return await tenant.projects.find_one({"id": project_id}, {"_id": 0}, session=session)

    return await lifecycle.keyed_transaction(user, key, "project.financial_close",
                                             {"project_id": project_id, "reason": reason}, work,
                                             precheck=precheck)
