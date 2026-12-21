"""
RC90 WP-13 — „Статистика“ for the manager (Р182) and the attention cards of the main dashboard.

Р182 „Управител: само статистика — фирма (хора, отчели/не, отпуска, болни), проект (ч.д.
отчетени/остават, прогноза за хора до срока, заявки, поръчки, машини, заплати и материали),
фирма-финанси (оборот ден/седмица/месец, фактури платени/неплатени, налични пари, заплати,
печалба)“; „пари вижда само управителят“ — the money part is a finance read (Owner / Admin /
Accountant), the attention cards carry counts only.

FLOW-015 cards: неотчетени дни / чакащи / неприети доставки / инструменти без място.

Who must report (Р96, Р183): the field roles (``constants.FIELD_ROLES``) — for themselves or by
their technician; a person on leave / sick / absent and a non-working day are not „неотчетени“,
unless on the day of rest the person was present (FLOW-014 „присъствие без отчет“).
A line counts as a report when it is Submitted or Approved (Р61(3): „Закъснял — чака офиса“ is
not a report yet — it has its own count). Read only; no new collection.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from app.constants import FIELD_ROLES
from app.services import schedule_calendar as cal

HOURS_PER_DAY = 8.0           # 1 ч.д. = 8 ч (activity_budgets, budget_formula)
UNREPORTED_DAYS = 7           # how far back the card looks (calendar days, today excluded)
MAX_UNREPORTED_DAYS = 31
OPEN_PROJECT_STATUSES = ("Active", "Paused", "Draft")
OFFICE_ROLES = ("Owner", "Admin", "Accountant")
_REPORTED = ("SUBMITTED", "APPROVED")
PRESENT = ("Present", "Late")           # attendance statuses „беше на работа“ (routes/attendance.py)


def today() -> date:
    return datetime.now(ZoneInfo("Europe/Sofia")).date()


def _r(v: Any) -> float:
    return round(float(v or 0), 2)


async def _day_kinds(tenant, start: date, end: date) -> Dict[tuple, str]:
    """{(worker, day): kind} from the worker calendar, through the one leave dictionary."""
    from app.services import leave_vocabulary as lv
    kind = {t["code"]: t["kind"] for t in lv.TYPES}
    out = {}
    async for c in tenant.worker_calendar.find(
            {"date": {"$gte": start.isoformat(), "$lte": end.isoformat()}},
            {"_id": 0, "worker_id": 1, "date": 1, "status": 1}):
        code = lv.canonical(c.get("status"))
        if code:
            out[(c.get("worker_id"), (c.get("date") or "")[:10])] = kind[code]
    return out


async def _present(tenant, start: date, end: date) -> set:
    """{(worker, day)} with a presence (FLOW-013; a voided entry is never returned)."""
    return {(e.get("user_id"), (e.get("date") or "")[:10]) async for e in tenant.attendance_entries.find(
        {"date": {"$gte": start.isoformat(), "$lte": end.isoformat()},
         "status": {"$in": list(PRESENT)}}, {"_id": 0, "user_id": 1, "date": 1})}


async def _reports(org_id: str, start: date, end: date) -> Dict[tuple, Dict[str, Any]]:
    """{(worker, day): {status set, hours, project ids}} — both stored formats."""
    from app.services.report_normalizer import fetch_normalized_report_lines
    out: Dict[tuple, Dict[str, Any]] = {}
    for ln in await fetch_normalized_report_lines(
            org_id=org_id, date_from=start.isoformat(), date_to=end.isoformat()):
        r = out.setdefault((ln["worker_id"], (ln["date"] or "")[:10]),
                           {"statuses": set(), "hours": 0.0, "projects": set()})
        r["statuses"].add(ln["status"])
        if ln["status"] in _REPORTED:
            r["hours"] += float(ln.get("hours") or 0)
        r["projects"].add(ln.get("project_id"))
    return out


async def _field_people(tenant) -> List[Dict[str, Any]]:
    from app.services.project_schedule import person_name
    rows = await tenant.users.find({"is_active": True, "role": {"$in": list(FIELD_ROLES)}},
                                   {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "name": 1,
                                    "role": 1, "created_at": 1}).to_list(None)
    return sorted(({"id": u["id"], "name": person_name(u), "role": u["role"],
                    "since": (u.get("created_at") or "")[:10]} for u in rows if u.get("id")),
                  key=lambda x: x["name"])


async def people_stats(tenant, org_id: str, day: Optional[date] = None) -> Dict[str, Any]:
    """Р182 „фирма (хора, отчели/не, отпуска, болни)“ for one day."""
    day = day or today()
    people = await _field_people(tenant)
    kinds = await _day_kinds(tenant, day, day)
    reports = await _reports(org_id, day, day)
    present = await _present(tenant, day, day)
    groups: Dict[str, List[dict]] = {k: [] for k in
                                     ("reported", "not_reported", "vacation", "sick", "absence", "rest")}
    iso = day.isoformat()
    for p in people:
        kind = kinds.get((p["id"], iso))
        rep = reports.get((p["id"], iso))
        row = {"id": p["id"], "name": p["name"], "role": p["role"], "hours": _r(rep["hours"]) if rep else 0}
        if rep and rep["statuses"] & set(_REPORTED):
            groups["reported"].append(row)
        elif kind in ("vacation", "sick", "absence"):
            groups[kind].append(row)
        elif (kind == "rest" or not cal.is_workday(day)) and (p["id"], iso) not in present:
            groups["rest"].append(row)
        else:
            groups["not_reported"].append(row)
    return {"date": iso, "workday": cal.is_workday(day), "people": len(people),
            **{k: {"count": len(v), "people": v} for k, v in groups.items()}}


async def unreported_days(tenant, org_id: str, *, days: int = UNREPORTED_DAYS,
                          user_ids: Optional[set] = None) -> List[Dict[str, Any]]:
    """Person × day of the last ``days`` days (today excluded) with no sent report: every working
    day, and a day of rest on which the person was present (FLOW-014 „присъствие без отчет“)."""
    days = max(1, min(int(days), MAX_UNREPORTED_DAYS))
    end = today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    people = [p for p in await _field_people(tenant) if user_ids is None or p["id"] in user_ids]
    if not people:
        return []
    kinds = await _day_kinds(tenant, start, end)
    reports = await _reports(org_id, start, end)
    present = await _present(tenant, start, end)
    out = []
    d = end
    while d >= start:
        iso = d.isoformat()
        for p in people:
            kind = kinds.get((p["id"], iso))
            if (p["since"] and p["since"] > iso) or kind in ("vacation", "sick", "absence"):
                continue
            rest = kind == "rest" or not cal.is_workday(d)
            if rest and (p["id"], iso) not in present:
                continue
            st = (reports.get((p["id"], iso)) or {}).get("statuses") or set()
            if st & set(_REPORTED):
                continue
            state = ("late_pending" if "LATEPENDING" in st else "returned" if "REJECTED" in st
                     else "draft" if st else "none")
            out.append({"user_id": p["id"], "name": p["name"], "role": p["role"], "date": iso,
                        "state": state, "rest_day": rest, "link": "/all-reports?worker_id=%s" % p["id"]})
        d -= timedelta(days=1)
    return out


async def attention(tenant, user: Dict[str, Any], *, days: int = UNREPORTED_DAYS) -> Dict[str, Any]:
    """FLOW-015 cards — counts only, no amount. The office sees the company; a SiteManager only
    the projects they are a member of. ``None`` = not this role's work (the card is hidden)."""
    from app.services.deliveries import trips
    from app.services.deliveries.constants import DECIDER_ROLES, LEGACY_WAIT, WAIT
    from app.services import receipts as rc
    from app.tenancy import project_team
    office = user.get("role") in OFFICE_ROLES
    org_id = tenant.org_id
    pids: Optional[List[str]] = None
    members: Optional[set] = None
    if not office:
        pids = list(await project_team.assigned_project_ids(tenant, user["id"]))
        members = set()
        for pid in pids:
            members.update(await project_team.project_member_ids(tenant, pid))
    scope = {} if pids is None else {"project_id": {"$in": pids}}
    missing = await unreported_days(tenant, org_id, days=days, user_ids=members)
    sent = {"status": {"$in": ["Submitted", "SUBMITTED"]}}
    cards: Dict[str, Any] = {
        "unreported_days": {"count": len(missing), "items": missing[:50], "days": days,
                            "link": "/all-reports"},
        "reports_to_approve": {
            "count": await tenant.employee_daily_reports.count_documents({**scope, **sent}),
            "link": "/all-reports?report_status=SUBMITTED"},
        "late_reports": {"count": await tenant.employee_daily_reports.count_documents(
            {"status": "LatePending"}), "link": "/all-reports"} if office else None,
        "requests_waiting": {"count": await tenant.material_requests.count_documents(
            {**scope, "status": {"$in": [WAIT, LEGACY_WAIT]}}), "link": "/procurement"},
        "receipts_waiting": {"count": await tenant.ocr_invoice_intake.count_documents(
            {"flow": rc.FLOW, "status": rc.STATUS_SUBMITTED}), "link": "/ocr-invoices"} if office else None,
        "tools_without_place": {"count": await tenant.asset_units.count_documents(
            {"location_id": {"$in": [None, ""]}, "status": {"$ne": "written_off"}}),
            "link": "/assets/units"} if office else None,
    }
    if user.get("role") in DECIDER_ROLES or not office:
        rows = await trips.to_accept(tenant, user)
        cards["deliveries_to_accept"] = {
            "count": len(rows), "link": "/procurement",
            "items": [{"trip_id": r.get("trip_id"), "number": r.get("trip_number") or r.get("request_number"),
                       "project_id": r["project_id"], "unloaded_at": r.get("unloaded_at"),
                       "lines": len(r["lines"])} for r in rows[:50]]}
    else:
        cards["deliveries_to_accept"] = None
    return {"cards": cards, "scope": "company" if office else "my_projects"}


# ═══════════════════════════════════════════════════════════════════ money (finance read)
async def finance_stats(tenant, org_id: str, day: Optional[date] = None) -> Dict[str, Any]:
    """Р182 „фирма-финанси“: оборот ден / седмица / месец (фактурирано и получено — two columns,
    Р89), фактури платени / неплатени, налични пари, заплати."""
    from app.services.project_dashboard import _ledger
    from app.services.revenue_documents import received_revenue
    day = day or today()
    detail: Dict[str, Any] = {}
    await received_revenue(tenant, org_id, None, detail=detail)
    docs = [d for d in detail.get("documents") or [] if d["kind"] != "Proforma"]
    pays = detail.get("payments") or []
    starts = {"day": day, "week": day - timedelta(days=day.weekday()), "month": day.replace(day=1)}
    iso = day.isoformat()
    turnover = {}
    for name, start in starts.items():
        lo = start.isoformat()
        inv = [d for d in docs if lo <= (d.get("issue_date") or "")[:10] <= iso]
        got = [p for p in pays if lo <= p["date"] <= iso]
        turnover[name] = {
            "from": lo, "to": iso, "invoices": len(inv), "payments": len(got),
            "invoiced": _r(sum(-d["total"] if d["kind"] == "CreditNote" else d["total"] for d in inv)),
            "received": _r(sum(p["gross"] for p in got))}
    bills = [d for d in docs if d["kind"] != "CreditNote"]
    unpaid = [d for d in bills if d["left"] > 0.005]
    paid = [d for d in bills if d["left"] <= 0.005 and d["total"] > 0]
    overdue = [d for d in unpaid if (d.get("due_date") or "9999")[:10] < iso]
    ledger, _info, accounts = await _ledger(tenant, org_id)
    lo = starts["month"].isoformat()
    from app.services.payment_state import active_payments, source_module
    out = await tenant.finance_payments.find(
        active_payments({"org_id": org_id, "direction": "Outflow", "date": {"$gte": lo, "$lte": iso}}),
        {"_id": 0}).to_list(None)
    salaries = [p for p in out if source_module(p) == "pay_run"]
    from app.services.labor_cost_reader import labor_lines, summarize
    totals = summarize(await labor_lines(org_id))
    return {"date": iso, "turnover": turnover, "vat_basis": "gross",
            "invoices": {"paid": {"count": len(paid), "amount": _r(sum(d["total"] for d in paid))},
                         "unpaid": {"count": len(unpaid), "amount": _r(sum(d["left"] for d in unpaid))},
                         "overdue": {"count": len(overdue), "amount": _r(sum(d["left"] for d in overdue))},
                         "link": "/finance/invoices?direction=Issued"},
            "cash": {"balance": _r(sum(a["current_balance"] for a in accounts)), "link": "/finance/accounts",
                     "accounts": [{"id": a["id"], "name": a.get("name"), "type": a.get("type"),
                                   "kind": a.get("kind"), "balance": a["current_balance"]} for a in accounts]},
            "salaries": {"paid_month": _r(sum(float(p.get("amount") or 0) for p in salaries)),
                         "payments": len(salaries), "unpaid": totals["unpaid_cost"],
                         "reported": totals["forecast_cost"], "link": "/pay-runs"}}


async def project_stats(tenant, org_id: str, project: Dict[str, Any], day: Optional[date] = None
                        ) -> Dict[str, Any]:
    """Р182 „проект“: ч.д. отчетени / остават, прогноза за хора до срока, заявки, поръчки,
    машини, заплати и материали."""
    from app.services.deliveries.constants import (APPROVED, IN_PROGRESS, LEGACY_WAIT, PART,
                                                   SOURCE_SUPPLIER, WAIT)
    from app.services.project_dashboard import object_figures
    from app.services.project_schedule import deadline_of
    day = day or today()
    pid = project["id"]
    data = await object_figures(tenant, org_id, project)
    a = {k: v["amount"] for k, v in data["figs"].items()}
    hours = sum(float(ln["hours"]) for ln in data["labor_lines"])
    done = _r(hours / HOURS_PER_DAY)
    # planned person-days = the schedule's own (days × people, FLOW-027); without a schedule
    # the program does not know what is left — null, never a guess
    tasks = await tenant.schedule_tasks.find({"project_id": pid}, {"_id": 0}).to_list(None)
    live = [t for t in tasks if t.get("active", True)]
    planned = _r(sum(float(t.get("person_days") or 0) for t in live)) if live else None
    left = _r(max(0.0, planned - done)) if planned is not None else None
    deadline = deadline_of(project)
    workdays = cal.workdays_between(day, deadline) if deadline else None
    need = (math.ceil(left / workdays) if left and workdays else 0 if left == 0 else None) \
        if left is not None and workdays is not None else None
    reqs = await tenant.material_requests.find({"project_id": pid}, {"_id": 0}).to_list(None)
    orders = [ln for r in reqs if r.get("status") in (APPROVED, IN_PROGRESS, PART)
              for ln in r.get("lines") or []
              if (ln.get("source") or r.get("source") or {}).get("type") == SOURCE_SUPPLIER
              and float(ln.get("qty_fulfilled") or 0) < float(ln.get("qty_requested") or 0)]
    return {
        "id": pid, "name": project.get("name"), "code": project.get("code"), "status": project.get("status"),
        "link": "/projects/%s" % pid,
        "person_days": {"reported": done, "hours": _r(hours), "planned": planned, "left": left,
                        "source": "schedule" if live else None},
        "deadline": deadline.isoformat() if deadline else None, "workdays_left": workdays,
        "people_needed": need, "overdue": bool(deadline and deadline < day),
        "requests": {"waiting": sum(1 for r in reqs if r.get("status") in (WAIT, LEGACY_WAIT)),
                     "open": sum(1 for r in reqs if r.get("status") in (APPROVED, IN_PROGRESS, PART))},
        "orders_open_lines": len(orders),
        "machines": await tenant.asset_units.count_documents({"location_type": "project", "location_id": pid}),
        "salaries": {"paid": a["labor_paid"], "unpaid": a["labor_unpaid"], "reported": a["labor_reported"]},
        "materials": {"paid": a["materials_paid"], "delivered_unpaid": a["materials_delivered_unpaid"],
                      "waiting_unpaid": a["materials_waiting_unpaid"]},
        "available": a["available"], "left_after_all": a["left_after_all"], "is_negative": data["negative"],
    }


async def projects_stats(tenant, org_id: str, day: Optional[date] = None) -> List[Dict[str, Any]]:
    rows = await tenant.projects.find({"org_id": org_id, "status": {"$in": ["Active", "Paused"]}},
                                      {"_id": 0}).sort("code", 1).to_list(None)
    return [await project_stats(tenant, org_id, p, day) for p in rows]
