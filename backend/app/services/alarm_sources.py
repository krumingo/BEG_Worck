"""
RC90 WP-16 — what the built-in alarm rules look at. Reads only.

Every finding is one source event with its own ``entity_id``: the engine keeps ONE open alarm
per (rule, entity_id) and closes it when the finding is gone.

    delivery_unaccepted  a stop of a trip (``deliveries``) / a request the technician brings
    report_pending       an object with reports waiting too long (one alarm, not one per line)
    over_8               a person and a day, while a line of that day still waits for review
    tool_overdue         a custody record past its return date (``custody.overdue_returns``)
    oil                  a car near or past its oil change (``vehicles.oil_due``, Р193)
    cash_negative        a cash desk below zero (``accountable.balance_of``, Р206)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlencode

from app.services import alarm_rules as ar

#: how far back „над 8 ч. на ден“ looks; a waiting report itself has no age limit
OVER_8_DAYS = 60
WAITING = ("SUBMITTED", "LATEPENDING")
REVIEW_LINK = "/all-reports?report_status=SUBMITTED"


def moment(value: Any) -> Optional[datetime]:
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(
            str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def hours_since(value: Any, now: datetime) -> Optional[float]:
    dt = moment(value)
    return None if dt is None else (now - dt).total_seconds() / 3600


def num(value: float) -> str:
    return ("%.1f" % value).rstrip("0").rstrip(".")


def waited(hours: float) -> str:
    return "%d ч." % int(hours) if hours < 48 else "%d дни" % int(hours // 24)


def threshold_of(rule: Dict[str, Any]) -> float:
    """The rule's threshold; a broken stored value falls back to the built-in one."""
    raw = (rule.get("condition") or {}).get("threshold")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return raw
    return ar.DEFAULTS[rule["type"]]["condition"]["threshold"]


async def project_names(tenant, ids: Iterable[Any]) -> Dict[str, str]:
    rows = await tenant.projects.get_many([i for i in set(ids) if i], {"_id": 0, "id": 1, "name": 1, "code": 1})
    return {i: r.get("name") or r.get("code") or i for i, r in rows.items()}


def finding(entity_id: str, entity_type: str, message: str, value: float, *, site_id=None,
            site_name=None, **extra) -> Dict[str, Any]:
    return {"entity_id": entity_id, "entity_type": entity_type, "message": message,
            "metric_value": value, "site_id": site_id, "site_name": site_name, **extra}


# ─────────────────────────────────────────────────────────────── deliveries
async def deliveries(tenant, org_id: str, rule: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    from app.services.deliveries.trips import to_accept
    limit, rows = threshold_of(rule), await to_accept(tenant, {"id": "system", "role": "Owner"})
    own = [r["request_id"] for r in rows if not r.get("trip_id")]
    asked = await tenant.material_requests.get_many(
        own, {"_id": 0, "id": 1, "approved_at": 1, "updated_at": 1, "created_at": 1}) if own else {}
    names = await project_names(tenant, [r["project_id"] for r in rows])
    out = []
    for r in rows:
        rq = asked.get(r.get("request_id")) or {}
        # a request the technician brings himself has no unloading: it waits since the approval
        since = r.get("unloaded_at") or rq.get("approved_at") or rq.get("updated_at") or rq.get("created_at")
        hours = hours_since(since, now)
        if hours is None or hours <= limit:
            continue
        name = names.get(r["project_id"], r["project_id"])
        no = r.get("trip_number") or r.get("request_number")
        out.append(finding(
            "%s:%s" % (r.get("trip_id") or r["request_id"], r["project_id"]), "delivery",
            "%s: доставка%s чака приемане от %s" % (name, " %s" % no if no else "", waited(hours)),
            round(hours, 1), site_id=r["project_id"], site_name=name,
            # the exact delivery (WP-06): the screen reads trip | request and project
            link="/portal/delivery?" + urlencode({
                "trip" if r.get("trip_id") else "request": r.get("trip_id") or r["request_id"],
                "project": r["project_id"]})))
    return out


# ─────────────────────────────────────────────────────────────── reports
async def reports_waiting(tenant, org_id: str, rule: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    limit = threshold_of(rule)
    rows = await tenant.employee_daily_reports.find(
        {"$or": [{"status": {"$in": ["Submitted", "SUBMITTED", "LatePending"]}},
                 {"employee_id": {"$exists": True},
                  "approval_status": {"$in": ["Submitted", "SUBMITTED"]}}]},
        {"_id": 0, "project_id": 1, "day_entries.project_id": 1, "submitted_at": 1,
         "late_requested_at": 1, "created_at": 1}).to_list(None)
    late: Dict[str, List[float]] = {}
    for r in rows:
        hours = hours_since(r.get("submitted_at") or r.get("late_requested_at") or r.get("created_at"), now)
        if hours is None or hours <= limit:
            continue
        sites = [r["project_id"]] if r.get("project_id") else [
            e.get("project_id") for e in r.get("day_entries") or [] if isinstance(e, dict)]
        for s in {x for x in sites if x}:
            late.setdefault(s, []).append(hours)
    names = await project_names(tenant, late)
    out = []
    for site, hrs in late.items():
        name, n = names.get(site, site), len(hrs)
        out.append(finding(
            site, "project", "%s: %s от %s" % (
                name, "1 отчет чака проверка" if n == 1 else "%d отчета чакат проверка" % n, waited(max(hrs))),
            round(max(hrs), 1), site_id=site, site_name=name, link=REVIEW_LINK, details={"count": n}))
    return out


async def over_8(tenant, org_id: str, rule: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    from app.services.report_normalizer import fetch_normalized_report_lines
    limit = threshold_of(rule)
    lines = await fetch_normalized_report_lines(
        org_id, date_from=(now - timedelta(days=OVER_8_DAYS)).date().isoformat(),
        date_to=(now + timedelta(days=1)).date().isoformat())
    days: Dict[tuple, Dict[str, Any]] = {}
    for ln in lines:
        if not ln["worker_id"] or ln["status"] in ("REJECTED", "VOIDED", "DRAFT", ""):
            continue
        d = days.setdefault((ln["worker_id"], ln["date"]), {"hours": 0.0, "waits": False, "sites": [], "name": ""})
        d["hours"] += float(ln["hours"] or 0)
        d["waits"] = d["waits"] or ln["status"] in WAITING
        d["name"] = d["name"] or ln["worker_name"]
        if ln["project_id"] and ln["project_id"] not in d["sites"]:
            d["sites"].append(ln["project_id"])
    # approved → somebody has seen the day: nothing to warn about
    hot = {k: d for k, d in days.items() if d["waits"] and round(d["hours"], 2) > limit}
    names = await project_names(tenant, [s for d in hot.values() for s in d["sites"]])
    people = await tenant.users.get_many([k[0] for k, d in hot.items() if not d["name"]],
                                         {"_id": 0, "id": 1, "first_name": 1, "last_name": 1})
    out = []
    for (wid, day), d in hot.items():
        u = people.get(wid) or {}
        who = d["name"] or " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or "Работник"
        first = d["sites"][0] if d["sites"] else None
        out.append(finding(
            "%s:%s" % (wid, day), "worker_day",
            "%s: %s ч. за %s — над %s ч., чака проверка" % (who, num(d["hours"]), day, num(limit)),
            round(d["hours"], 2), site_id=first, site_name=names.get(first), site_ids=d["sites"],
            link=REVIEW_LINK))
    return out


# ─────────────────────────────────────────────────────────────── tools and cars
async def tools(tenant, org_id: str, rule: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    from app.services.assets.custody import overdue_returns, today
    limit, day, out = threshold_of(rule), today(), []
    for r in await overdue_returns(tenant, day):
        try:
            late = (date.fromisoformat(day) - date.fromisoformat(str(r["due_back_at"])[:10])).days
        except ValueError:
            continue
        if late <= limit:
            continue
        who = r.get("custodian_name") or r.get("project_name") or r.get("warehouse_name")
        out.append(finding(
            r["id"], "asset_custody", "%s: връщането е просрочено с %d %s%s" % (
                r["unit_name"], late, "ден" if late == 1 else "дни", " — у %s" % who if who else ""),
            late, site_id=r.get("project_id"), site_name=r.get("project_name"),
            link="/assets/units/%s" % r["unit_id"],
            # the holder must know, whatever his role: he is the one who brings it back
            direct={"user_ids": [r["custodian_user_id"]], "link": "/tech/tools"}
            if r.get("custodian_user_id") else None))
    return out


async def oil(tenant, org_id: str, rule: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    from app.services.assets.vehicles import OIL_OVERDUE, oil_due
    limit, out = threshold_of(rule), []
    for v in await oil_due(tenant):
        left, past = v["oil"]["remaining_km"], v["oil"]["state"] == OIL_OVERDUE
        if not past and left >= limit:
            continue
        name = v["name"] if not v.get("plate") or v["plate"] == v["name"] else "%s (%s)" % (v["name"], v["plate"])
        text = "смяната на масло е просрочена с %s км" % num(-left) if past else \
            "смяна на масло след %s км" % num(left)
        out.append(finding(
            v["id"], "vehicle", "%s: %s" % (name, text), left, link="/assets/vehicles",
            severity=max(rule.get("severity") or "warning", "problem", key=ar.rank) if past else None,
            # the driver of the car is told only when his role is chosen in the rule
            holder_ids=[v["holder_user_id"]] if v.get("holder_user_id") else []))
    return out


# ─────────────────────────────────────────────────────────────── cash (Р206)
def euro(value: float) -> str:
    return ("%.2f" % value).replace(".", ",")


async def cash(tenant, org_id: str, rule: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    """One finding per cash desk below zero, by the existing balance (the one of GET
    /finance/accounts: opening + active inflows − active outflows). Not the bank accounts, and
    not the personal accountable ones: there „below zero“ means the company owes the person
    (Р194, Р123), which is not a mistake."""
    from app.services.accountable import balance_of, is_accountable
    from app.services.payment_state import active_payments
    desks = [a for a in await tenant.financial_accounts.find({"type": "Cash"}, {"_id": 0}).to_list(None)
             if not is_accountable(a)]
    if not desks:
        return []
    moves: Dict[str, List[dict]] = {}
    for p in await tenant.finance_payments.find(
            active_payments({"account_id": {"$in": [a["id"] for a in desks]}}),
            {"_id": 0, "account_id": 1, "direction": 1, "amount": 1}).to_list(None):
        moves.setdefault(p["account_id"], []).append(p)
    out = []
    for a in desks:
        balance = balance_of(a, moves.get(a["id"], []))
        if balance < 0:
            out.append(finding(
                a["id"], "financial_account",
                "Каса „%s“ е на минус: %s €. Провери движенията ѝ." % (a.get("name") or "Каса", euro(balance)),
                balance, link="/finance/payments?" + urlencode({"accountId": a["id"]})))
    return out


SOURCES: Dict[str, Callable[..., Awaitable[List[Dict[str, Any]]]]] = {
    ar.DELIVERY: deliveries, ar.REPORT_PENDING: reports_waiting, ar.OVER_8: over_8,
    ar.TOOL_OVERDUE: tools, ar.OIL: oil, ar.CASH: cash}
