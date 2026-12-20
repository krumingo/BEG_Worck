"""
Service - Site Pulse Generator.
Aggregates daily snapshot from all data sources per project.
"""
from datetime import datetime, timezone
from collections import defaultdict
from app.db import db
from app.tenancy.data_access import TenantData


async def generate_pulse(org_id: str, site_id: str, date: str) -> dict:
    """Generate a daily pulse snapshot for a site/project."""
    tenant = TenantData.for_resolved_org(db, org_id)
    now = datetime.now(timezone.utc).isoformat()
    ds = f"{date}T00:00:00"
    de = f"{date}T23:59:59"

    # a. Workers + hours of the day — LAB-R96 step 3b (Р100): the APPROVED labor lines of the
    # day (labor_cost_reader, the pay run's formula, normal/overtime over the worker's whole
    # day) + the old clock sessions as before (Р101, their own component). The approval
    # work_sessions are the same approved lines and are not added on top. A reported line
    # (not approved) is a forecast (Р102): shown in forecast_labor_cost, not in the day.
    from app.services.labor_cost_reader import (clock_sessions, components, counted,
                                                labor_lines, project_labor, summarize)
    day_lines = await labor_lines(org_id, project_id=site_id, date_from=date, date_to=date)
    day_clock = await clock_sessions(org_id, project_id=site_id, started_from=ds,
                                     started_before=de + ".999999")
    day_totals = summarize(day_lines, day_clock)
    sessions = [{"worker_id": ln["worker_id"], "worker_name": ln["worker_name"],
                 "duration_hours": ln["hours"], "labor_cost": ln["cost"],
                 "overtime_hours": ln["overtime_hours"], "smr_type_id": ln["activity"]}
                for ln in day_lines if ln["state"] != "reported"]
    sessions += [{"worker_id": cs["worker_id"], "worker_name": cs["worker_name"],
                  "duration_hours": cs["hours"], "labor_cost": cs["cost"],
                  "overtime_hours": cs["hours"] if cs["is_overtime"] else 0,
                  "smr_type_id": cs["activity"], "clock_legacy": True} for cs in day_clock]

    by_worker = defaultdict(lambda: {"hours": 0, "sessions": 0, "smr_types": set(), "ot": 0,
                                     "cost": 0, "clock_cost": 0})
    for s in sessions:
        wid = s["worker_id"]
        by_worker[wid]["hours"] += s.get("duration_hours", 0)
        by_worker[wid]["sessions"] += 1
        by_worker[wid]["cost"] += s.get("labor_cost", 0)
        by_worker[wid]["ot"] += s.get("overtime_hours", 0)
        if s.get("clock_legacy"):
            by_worker[wid]["clock_cost"] += s.get("labor_cost", 0)
        if s.get("smr_type_id"):
            by_worker[wid]["smr_types"].add(s["smr_type_id"])
        if s.get("worker_name") or not by_worker[wid].get("name"):
            by_worker[wid]["name"] = s.get("worker_name", "")

    workers = []
    for wid, d in by_worker.items():
        workers.append({
            "worker_id": wid, "worker_name": d["name"],
            "hours": round(d["hours"], 2), "sessions_count": d["sessions"],
            "smr_types": list(d["smr_types"]), "overtime_hours": round(d["ot"], 2),
            "labor_cost": round(d["cost"], 2),
            "clock_legacy_cost": round(d["clock_cost"], 2),   # LAB-R96 step 3b (Р101)
        })

    total_hours = round(sum(w["hours"] for w in workers), 2)
    total_labor = round(sum(w["labor_cost"] for w in workers), 2)
    overtime_hours = round(sum(w["overtime_hours"] for w in workers), 2)

    # b. SMR breakdown
    smr_map = defaultdict(lambda: {"hours": 0, "cost": 0, "workers": set()})
    for s in sessions:
        st = s.get("smr_type_id") or "general"
        smr_map[st]["hours"] += s.get("duration_hours", 0)
        smr_map[st]["cost"] += s.get("labor_cost", 0)
        smr_map[st]["workers"].add(s["worker_id"])
    smr_summary = [{"smr_type": k, "total_hours": round(v["hours"], 2), "total_cost": round(v["cost"], 2), "workers_count": len(v["workers"])} for k, v in smr_map.items()]

    # c. Materials of the day — 5C-C22: the counted cost lines of the ONE
    # shared helper (canonical consumption + „фира" + legacy issues dated
    # before the tenant cutover, Р13) whose moment falls on this day.
    from app.services.canonical_material_cost import project_material_cost, cost_lines_between
    _mat = await project_material_cost(tenant, org_id, site_id)
    materials = []
    mat_cost = 0
    for ln in cost_lines_between(_mat, ds, de + ".999999"):
        cost = round(ln["value"] or 0.0, 2)
        materials.append({"item_name": ln["material_name"], "qty": ln["qty"],
                          "unit": ln.get("unit") or "", "cost": cost,
                          "source": "warehouse",
                          "kind": "фира" if ln["waste"] else ln["kind"],
                          "ledger": ln["source"]})
        mat_cost += cost
    mat_cost = round(mat_cost, 2)

    # d. Budget snapshot
    budgets = await tenant.activity_budgets.find(
        {"org_id": org_id, "project_id": site_id}, {"_id": 0, "labor_budget": 1}
    ).to_list(100)
    total_budget = sum(b.get("labor_budget", 0) for b in budgets)
    # LAB-R96 step 3b: spent = the approved lines + the old clock sessions (the burn figure)
    all_sessions_cost = counted((await project_labor(org_id, site_id))["totals"])["cost"]
    burn_pct = round(all_sessions_cost / total_budget * 100, 1) if total_budget > 0 else 0
    budget_status = "on_track" if burn_pct <= 80 else ("warning" if burn_pct <= 100 else "over_budget")
    budget_snapshot = {
        "total_budget": round(total_budget, 2), "total_spent": round(all_sessions_cost, 2),
        "remaining": round(total_budget - all_sessions_cost, 2), "burn_pct": burn_pct, "status": budget_status,
    }

    # e. Calendar summary
    cal_entries = await tenant.worker_calendar.find(
        {"org_id": org_id, "date": date, "site_id": site_id},
        {"_id": 0, "status": 1},
    ).to_list(200)
    cal = {"working": 0, "sick": 0, "vacation": 0, "absent": 0}
    for e in cal_entries:
        st = e.get("status", "")
        if st == "working": cal["working"] += 1
        elif st in ("sick_paid", "sick_unpaid"): cal["sick"] += 1
        elif st in ("vacation_paid", "vacation_unpaid"): cal["vacation"] += 1
        elif st == "absent_unauthorized": cal["absent"] += 1

    # f. Missing SMR count
    missing_count = await tenant.missing_smr.count_documents(
        {"org_id": org_id, "project_id": site_id, "created_at": {"$gte": ds, "$lte": de}}
    )

    # g. Daily report
    report = await tenant.work_reports.find_one(
        {"org_id": org_id, "project_id": site_id, "date": date, "status": {"$in": ["Submitted", "Approved"]}},
    )
    report_submitted = report is not None

    # Alerts
    alerts = []
    if len(workers) == 0:
        alerts.append({"type": "no_workers", "message": "Няма хора на обекта", "severity": "warning"})
    if overtime_hours > 0:
        alerts.append({"type": "overtime", "message": f"Извънреден труд: {overtime_hours}ч", "severity": "info"})
    if burn_pct > 100:
        alerts.append({"type": "budget_warning", "message": f"Надхвърлен бюджет! ({burn_pct}%)", "severity": "critical"})
    elif burn_pct > 80:
        alerts.append({"type": "budget_warning", "message": f"Бюджетът е {burn_pct}% изхарчен", "severity": "warning"})
    if not report_submitted:
        alerts.append({"type": "no_report", "message": "Липсва дневен отчет", "severity": "info"})
    if cal["sick"] >= 2:
        alerts.append({"type": "sick_spike", "message": f"{cal['sick']} болни на обекта", "severity": "warning"})

    # Get project info
    project = await tenant.projects.find_one({"id": site_id, "org_id": org_id}, {"_id": 0, "name": 1, "code": 1})

    pulse = {
        "id": None,  # set below
        "org_id": org_id,
        "site_id": site_id,
        "site_name": (project or {}).get("name", ""),
        "site_code": (project or {}).get("code", ""),
        "date": date,
        "generated_at": now,
        "generation_method": "auto",
        "workers": workers,
        "total_workers": len(workers),
        "total_hours": total_hours,
        "total_labor_cost": total_labor,
        "labor_components": components(day_totals),     # LAB-R96 step 3b (finance view only)
        "forecast_labor_cost": day_totals["forecast_cost"],   # Р102: reported, not counted
        "overtime_hours": overtime_hours,
        "smr_summary": smr_summary,
        "materials_used": materials,
        "total_material_cost": mat_cost,
        "budget_snapshot": budget_snapshot,
        "calendar_summary": cal,
        "missing_smr_count": missing_count,
        "daily_report_submitted": report_submitted,
        "alerts": alerts,
        "notes": None,
    }

    # Upsert — one atomic write per (site, date): a pulse is a projection of the
    # day's records (CLAUDE.md §2.12), regenerated in place, never a second row.
    # Р169 / Етап А №11: /pulse/today now regenerates during the day, so an
    # existing pulse is always rewritten in place (one atomic write, no
    # find-then-insert window). Two FIRST generations of the same site at the
    # same instant can still both insert — there is no unique index on
    # (org_id, site_id, date) (debt: existing data may hold duplicates);
    # /pulse/today returns one pulse per site.
    import uuid
    from pymongo import ReturnDocument
    pulse.pop("id", None)
    stored = await tenant.site_pulses.find_one_and_update(
        {"org_id": org_id, "site_id": site_id, "date": date},
        {"$set": pulse, "$setOnInsert": {"id": str(uuid.uuid4())}},
        upsert=True, projection={"_id": 0}, return_document=ReturnDocument.AFTER,
    )
    return stored


async def active_pulse_project_ids(org_id: str) -> list:
    """The projects a daily pulse is generated for (Active / Draft)."""
    tenant = TenantData.for_resolved_org(db, org_id)
    projects = await tenant.projects.find(
        {"org_id": org_id, "status": {"$in": ["Active", "Draft"]}},
        {"_id": 0, "id": 1},
    ).to_list(200)
    return [p["id"] for p in projects]


async def generate_all_pulses(org_id: str, date: str) -> list:
    """Generate pulses for all active projects."""
    results = []
    for pid in await active_pulse_project_ids(org_id):
        pulse = await generate_pulse(org_id, pid, date)
        results.append(pulse)
    return results
