"""
Service - Morning Briefing (rule-based, v1).
Aggregates critical data from existing modules into a management summary.
"""
from datetime import datetime, timezone, timedelta
from app.db import db
from app.services import alarm_rules as ar
from app.tenancy.data_access import TenantData


async def build_morning_briefing(org_id: str, date: str = None, *,
                                 band_user: dict = None, viewer: dict = None) -> dict:
    """``band_user`` (SEC-02-G, audit SEC71-05; R31): the session user of a caller WITHOUT
    the finance right. For him, a site whose cumulative labor cost comes from fewer than
    2 paid workers has no budget band here — no burn reason / severity, and its money
    alarms are not counted or listed (the same rule as the pulse and /alarms).

    ``viewer`` (RC90 WP-16): the reader — the alarms here are the ones he sees in /alarms
    (services/alarm_access.py). Without him: every open alarm of the company."""
    tenant = TenantData.for_resolved_org(db, org_id)
    now = datetime.now(timezone.utc)
    today = date or now.strftime("%Y-%m-%d")
    excl, hidden_sites = {}, set()
    if band_user is not None:
        from app.permissions.money_write import money_alarm_exclusion
        excl = await money_alarm_exclusion(band_user)
    scope = None
    if viewer is not None:
        from app.services.alarm_access import scope_of
        scope = await scope_of(tenant, viewer)
        excl = {**excl, **scope.filter}

    # ── A. Open Alarms (RC90 WP-16) ─────────────────────────────
    # open = new + seen: „видяна“ is not „решена“ (FLOW-026), so a seen alarm stays here
    rows = await tenant.alarm_events.find(
        {"org_id": org_id, "status": {"$in": list(ar.OPEN_STATUSES)}, **excl}, {"_id": 0},
    ).sort("triggered_at", -1).to_list(None)
    rows.sort(key=lambda e: -ar.rank(e.get("severity")))       # by level, newest first inside it
    by_level = {code: 0 for code in ar.LEVELS}
    for e in rows:
        by_level[ar.level(e.get("severity"))] += 1
    critical, warning = by_level["critical"] + by_level["blocking"], by_level["warning"]
    # the shape of an alarm (type, rule_id, context) stays, so the SEC-02 text rules apply
    top_alarms = [scope.view(e) if scope else {k: v for k, v in e.items() if k != "recipient_ids"}
                  for e in rows[:5]]
    from app.services.alarm_owner import is_overdue
    overdue = sum(1 for e in rows if is_overdue(e, now))
    site_critical_count = {}
    for e in rows:
        if e.get("site_id") and ar.rank(e.get("severity")) >= ar.rank("critical"):
            site_critical_count[e["site_id"]] = site_critical_count.get(e["site_id"], 0) + 1

    # ── B. Risky Projects ───────────────────────────────────────
    projects = await tenant.projects.find(
        {"org_id": org_id, "status": {"$in": ["Active", "Draft"]}},
        {"_id": 0, "id": 1, "name": 1},
    ).to_list(100)
    if band_user is not None:
        from app.permissions.money_write import single_paid_sites
        hidden_sites = await single_paid_sites(band_user, [p["id"] for p in projects])

    top_risks = []
    for p in projects:
        pid = p["id"]
        reasons = []
        severity = "info"

        # Budget burn
        budgets = await tenant.activity_budgets.find({"org_id": org_id, "project_id": pid}, {"_id": 0, "labor_budget": 1}).to_list(50)
        total_budget = sum(b.get("labor_budget", 0) for b in budgets)
        if total_budget > 0 and pid not in hidden_sites:   # SEC-02-G (SEC71-05): no band
            # LAB-R96 step 3b: spent = the approved labor lines + the old clock sessions
            # (Р101) — the burn figure; approval work_sessions are not added on top
            from app.services.labor_cost_reader import counted, project_labor
            sessions_cost = counted((await project_labor(org_id, pid))["totals"])["cost"]
            burn = sessions_cost / total_budget * 100
            if burn > 100:
                reasons.append("Бюджетът е надхвърлен")
                severity = "critical"
            elif burn > 80:
                reasons.append(f"Бюджет {round(burn)}% изхарчен")
                severity = "warning"

        # Pulse check (no workers, missing report)
        pulse = await tenant.site_pulses.find_one(
            {"org_id": org_id, "site_id": pid, "date": today}, {"_id": 0, "total_workers": 1, "daily_report_submitted": 1}
        )
        if pulse:
            if pulse.get("total_workers", 0) == 0:
                reasons.append("Без работници")
                severity = max(severity, "warning", key=lambda x: {"info": 0, "warning": 1, "critical": 2}[x])
            if not pulse.get("daily_report_submitted"):
                reasons.append("Липсва отчет")

        # Site alarms
        site_critical = site_critical_count.get(pid, 0)
        if site_critical > 0:
            reasons.append(f"{site_critical} критични аларми")
            severity = "critical"

        if reasons:
            top_risks.append({"project_id": pid, "project_name": p["name"], "reasons": reasons, "severity": severity})

    top_risks.sort(key=lambda x: {"critical": 0, "warning": 1, "info": 2}[x["severity"]])
    top_risks = top_risks[:3]

    # ── C. Payment Priorities ───────────────────────────────────
    today_dt = datetime.strptime(today, "%Y-%m-%d")
    soon = (today_dt + timedelta(days=3)).strftime("%Y-%m-%d")

    invoices = await tenant.invoices.find(
        {"org_id": org_id, "status": {"$in": ["Sent", "PartiallyPaid"]}},
        {"_id": 0, "id": 1, "invoice_number": 1, "counterparty_name": 1, "project_id": 1, "due_date": 1, "total": 1, "paid_amount": 1, "advance_offset_amount": 1},
    ).to_list(200)

    payments = []
    for inv in invoices:
        due = inv.get("due_date", "")
        from app.services.advance_offset import amount_due   # FIX-INV-01
        unpaid = amount_due(inv)
        if unpaid <= 0:
            continue
        if due and due < today:
            payments.append({**inv, "unpaid": unpaid, "urgency": "overdue"})
        elif due and due <= soon:
            payments.append({**inv, "unpaid": unpaid, "urgency": "due_soon"})

    payments.sort(key=lambda x: (0 if x["urgency"] == "overdue" else 1, x.get("due_date", "")))
    payments = payments[:3]

    # ── D. Missing Reports / Approvals ──────────────────────────
    missing = []
    for p in projects[:10]:
        pulse = await tenant.site_pulses.find_one(
            {"org_id": org_id, "site_id": p["id"], "date": today}, {"_id": 0, "daily_report_submitted": 1}
        )
        if pulse and not pulse.get("daily_report_submitted"):
            missing.append({"project": p["name"], "issue_type": "missing_report", "reason": "Липсва дневен отчет"})

    pending_expenses = await tenant.pending_expenses.count_documents({"org_id": org_id, "status": "pending_approval"})
    if pending_expenses > 0:
        missing.append({"project": "Фирма", "issue_type": "pending_approval", "reason": f"{pending_expenses} разхода чакат одобрение"})

    pending_smr = await tenant.missing_smr.count_documents({"org_id": org_id, "client_approval.status": "pending"})
    if pending_smr > 0:
        missing.append({"project": "Клиенти", "issue_type": "pending_approval", "reason": f"{pending_smr} СМР чакат одобрение от клиент"})

    missing = missing[:5]

    # ── E. Overhead Pressure ────────────────────────────────────
    overhead = {"overhead_per_person_day": 0, "working_today": 0, "total_employees": 0, "sick_today": 0, "alert": None}
    try:
        from app.services.overhead_realtime import compute_realtime_overhead
        month = today[:7]
        oh = await compute_realtime_overhead(org_id, month)
        overhead["overhead_per_person_day"] = oh.get("overhead_per_person_day", 0)
        overhead["working_today"] = round(oh.get("avg_working_per_day", 0))
        overhead["total_employees"] = oh.get("total_employees", 0)
        # Count sick from calendar for today
        sick = await tenant.worker_calendar.count_documents(
            {"org_id": org_id, "date": today, "status": {"$in": ["sick_paid", "sick_unpaid"]}}
        )
        overhead["sick_today"] = sick
        if oh.get("alerts"):
            overhead["alert"] = oh["alerts"][0]
    except Exception:
        pass

    # ── F. Quick Totals ─────────────────────────────────────────
    active_projects = len(projects)
    # LAB-R96 step 3b: the people with labor today — their labor lines (reported or
    # approved, both stored formats) + the old clock sessions (Р101)
    from app.services.labor_cost_reader import clock_sessions, labor_lines
    workers_today = {ln["worker_id"] for ln in await labor_lines(org_id, date_from=today,
                                                                 date_to=today) if ln["worker_id"]}
    workers_today |= {cs["worker_id"] for cs in await clock_sessions(
        org_id, started_from=f"{today}T00:00:00", started_before=f"{today}T23:59:59.999")
        if cs["worker_id"]}
    workers_today = sorted(workers_today)

    summary = {
        "active_projects": active_projects,
        "workers_today": len(workers_today) if isinstance(workers_today, list) else 0,
        "critical_alarms": critical,
        "warning_alarms": warning,
        "problem_alarms": by_level["problem"],
        "open_alarms_count": len(rows),
        "due_payments_count": len(payments),
        "overdue_count": len([p for p in payments if p["urgency"] == "overdue"]),
        "missing_reports_count": len([m for m in missing if m["issue_type"] == "missing_report"]),
    }

    # ── Headline ────────────────────────────────────────────────
    headline = _build_headline(critical, warning, len(top_risks), len(payments), len(missing), by_level["problem"])

    return {
        "date": today,
        "headline": headline,
        "summary": summary,
        "top_alarms": top_alarms,
        "open_alarms": {"open_count": len(rows), "new_count": sum(1 for e in rows if e["status"] == ar.ACTIVE),
                        "overdue_count": overdue, "by_level": by_level, "items": top_alarms},
        "top_risks": top_risks,
        "payments": [{k: v for k, v in p.items() if k != "_id"} for p in payments],
        "missing_reports": missing,
        "overhead": overhead,
    }


def _build_headline(critical: int, warning: int, risks: int, payments: int, missing: int,
                    problems: int = 0) -> str:
    parts = []
    if critical > 0:
        parts.append(f"{critical} критичн{'а' if critical == 1 else 'и'} аларм{'а' if critical == 1 else 'и'}")
    if problems > 0:
        parts.append(f"{problems} отворен{' проблем' if problems == 1 else 'и проблема'}")
    if risks > 0:
        parts.append(f"{risks} обект{'а' if risks < 5 else 'а'} с висок риск")
    if payments > 0:
        parts.append(f"{payments} важн{'о' if payments == 1 else 'и'} плащан{'е' if payments == 1 else 'ия'}")
    if missing > 0:
        parts.append(f"{missing} липсващ{'ия' if missing < 5 else 'и'} елемент{'а' if missing < 5 else 'а'}")

    if not parts:
        return "Няма важни сигнали за днес."
    if critical > 0:
        return "Внимание: " + " и ".join(parts[:2]) + "."
    return "Днес: " + ", ".join(parts) + "."
