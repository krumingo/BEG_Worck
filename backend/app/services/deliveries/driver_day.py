"""WP-05 — the driver's hours from the trips (Р188(5), Р189) and the adapter to WP-03.

* A trip's time is from "Натоварено — тръгвам" to the last "Разтоварих"; it is
  split EQUALLY between the projects of the trip, in whole minutes, the
  remainder on the last project (Р188(5), Крум: „Поравно").
* "🏁 Приключвам за днес" sums today's minutes per project and rounds the day to
  0.5 h with the largest-remainder method, so no time is lost (Р198), then hands
  the trips to WP-03's ``create_driver_day_report(driver, date, deliveries, *,
  total_hours, over_8_confirmed, idempotency_key, actor, pause_reason)`` (contract in the
  shared notes master-plan/wp-03.md): one entry per (trip, project), the day's
  rounded total as ``total_hours``; WP-03 splits it equally between the day's
  projects. The report goes for review (activity
  "Доставка (курс)", source ``auto_driver_trips``).

Until WP-03 is merged the adapter uses ``_stub`` with the SAME signature and
result shape: it returns the lines it would make and writes no labor record
(WP-03 owns ``employee_daily_reports``), status ``pending_wp03``.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any, Dict, List, Optional

from app.services.deliveries.common import err, user_name
from app.services.deliveries.constants import DRIVER_ACTIVITY

HALF_HOUR_MIN = 30


def split_equally(minutes: int, project_ids: List[str]) -> List[Dict[str, Any]]:
    """Whole minutes per project, the remainder on the last one."""
    projects = [p for i, p in enumerate(project_ids) if p and p not in project_ids[:i]]
    if not projects:
        return []
    base, rest = divmod(max(int(minutes), 0), len(projects))
    out = [{"project_id": p, "minutes": base} for p in projects]
    out[-1]["minutes"] += rest
    return out


def day_minutes(deliveries: List[Dict[str, Any]]) -> Dict[str, int]:
    per: Dict[str, int] = {}
    for d in deliveries:
        for a in d.get("allocation") or []:
            per[a["project_id"]] = per.get(a["project_id"], 0) + int(a.get("minutes") or 0)
    return per


def round_day(per_project_minutes: Dict[str, int]) -> List[Dict[str, Any]]:
    """Hours per project in 0.5 h steps; the total is the day rounded to 0.5 h and
    the half-hours are handed out by largest remainder (ties: project order)."""
    items = [(p, m) for p, m in per_project_minutes.items() if m > 0]
    if not items:
        return []
    total = sum(m for _, m in items)
    slots = int(math.floor(total / HALF_HOUR_MIN + 0.5))
    floors = [(p, m // HALF_HOUR_MIN, m % HALF_HOUR_MIN) for p, m in items]
    used = sum(f for _, f, _ in floors)
    extra = max(slots - used, 0)
    order = sorted(range(len(floors)), key=lambda i: (-floors[i][2], i))
    alloc = [f for _, f, _ in floors]
    for i in order[:extra]:
        alloc[i] += 1
    return [{"project_id": p, "activity": DRIVER_ACTIVITY, "hours": alloc[i] * 0.5,
             "minutes": items[i][1]}
            for i, (p, _, _) in enumerate(floors) if alloc[i] > 0]


def to_wp03_deliveries(trips: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The trips in the shape WP-03 takes: one entry per (trip, project), the
    trip's start/end, ``hours`` = that project's equal share of the trip."""
    out: List[Dict[str, Any]] = []
    for t in trips:
        for a in t.get("allocation") or []:
            out.append({"delivery_id": t.get("id"), "project_id": a["project_id"],
                        "started_at": t.get("departed_at"), "ended_at": t.get("ended_at"),
                        "hours": round(int(a.get("minutes") or 0) / 60.0, 2)})
    return out


def day_total_hours(trips: List[Dict[str, Any]]) -> float:
    """The day's trip time rounded to 0.5 h (Р198: nothing lost, nothing added)."""
    return sum(ln["hours"] for ln in round_day(day_minutes(trips)))


def split_hours_equally(total: float, project_ids: List[str]) -> Dict[str, float]:
    """WP-03's rule: equal shares to 2 decimals, the remainder on the last project."""
    projects = [p for i, p in enumerate(project_ids) if p and p not in project_ids[:i]]
    if not projects:
        return {}
    cents = int(round(total * 100))
    base, rest = divmod(cents, len(projects))
    out = {p: base / 100.0 for p in projects}
    out[projects[-1]] = (base + rest) / 100.0
    return out


async def _stub(driver: Dict[str, Any], date: str, deliveries: List[Dict[str, Any]], *,
                total_hours: Optional[float] = None, over_8_confirmed: bool = False,
                idempotency_key: Optional[str] = None, actor: Optional[Dict] = None,
                pause_reason: Optional[str] = None) -> Dict:
    """Same contract as WP-03 (notes master-plan/wp-03.md); writes NOTHING."""
    if total_hours is None:
        total_hours = sum(float(d.get("hours") or 0) for d in deliveries)
    if total_hours > 8 and not over_8_confirmed:
        raise err(400, "OVER_8_CONFIRM_REQUIRED", "Над 8 часа — потвърди изрично")
    split = split_hours_equally(total_hours, [d.get("project_id") for d in deliveries])
    lines = [{"project_id": p, "activity": DRIVER_ACTIVITY, "hours": h,
              "source": "auto_driver_trips", "status": "pending_wp03",
              "delivery_ids": sorted({d.get("delivery_id") for d in deliveries
                                      if d.get("project_id") == p and d.get("delivery_id")})}
             for p, h in split.items()]
    return {"status": "pending_wp03", "lines": lines, "date": date,
            "total_hours": total_hours, "split": split, "late_request": None,
            "report_ids": [], "driver_id": driver.get("id")}


def resolve():
    """WP-03's function if published, else the stub (same signature)."""
    try:
        from app.services.labor_report_service import create_driver_day_report  # type: ignore
        return create_driver_day_report, "wp03"
    except (ImportError, AttributeError):
        return _stub, "stub"


async def create_driver_day_report(driver: Dict[str, Any], date: str,
                                   deliveries: List[Dict[str, Any]], *,
                                   total_hours: Optional[float] = None,
                                   over_8_confirmed: bool = False,
                                   idempotency_key: Optional[str] = None,
                                   actor: Optional[Dict] = None,
                                   pause_reason: Optional[str] = None) -> Dict[str, Any]:
    """The adapter with WP-03's exact signature; ``deliveries`` are already in
    WP-03's shape (``to_wp03_deliveries``)."""
    fn, impl = resolve()
    out = await fn(driver, date, deliveries, total_hours=total_hours,
                   over_8_confirmed=over_8_confirmed, idempotency_key=idempotency_key,
                   actor=actor, pause_reason=pause_reason)
    out = dict(out or {})
    out.setdefault("lines", [])
    out["impl"] = impl
    return out


# ═══════════════════════════════════════════════════════════════════ the day close
SOURCE_DRIVER = "auto_driver_trips"          # labor_report_service.SOURCE_DRIVER (WP-03)


async def _driver_lines(tenant, driver_id: str, date: str) -> List[Dict[str, Any]]:
    """The live lines the trips of the day already made (voided ones are hidden)."""
    return await tenant.employee_daily_reports.find(
        {"worker_id": driver_id, "date": date, "source": SOURCE_DRIVER},
        {"_id": 0}).to_list(200)


async def close_day(tenant, driver: Dict[str, Any], date: str, new: List[Dict[str, Any]],
                    closed: List[Dict[str, Any]], *, over_8_confirmed: bool,
                    idempotency_key: str, actor: Dict[str, Any],
                    pause_reason: Optional[str] = None) -> Dict[str, Any]:
    """Hands the trips that are not reported yet to WP-03; ``closed`` are the trips of an
    earlier close of the same day (BOT2-07: an urgent run after „🏁").

    * The new hours are the rounded WHOLE day minus what the earlier close reported, so
      the day is right however many times it is closed (Р198).
    * A project that has a line of this driver from the earlier close gets the hours
      added to it (one line per person, day, project and activity — FLOW-014); a new
      project gets a new line. An approved or paid line is the office's → 409.
    * A new line or more hours on a paused object need a reason, as in any report (Р203): 422
      ``PROJECT_PAUSED_REASON_REQUIRED``, asked once for all paused objects of the day and
      sent again with ``pause_reason``; only their lines keep it. A line already marked is
      not asked twice.
    * A repeat after a failure adds nothing twice and loses nothing: the line remembers its
      trips, and what is still missing is written under a key of its own.

    Everything that can be refused is refused before the first write: the checks of
    ``update_line`` run here, the new lines (which have more checks of their own, all before
    their first write) are written first, the changed lines last."""
    from app.services import labor_report_service as lab, paused_object
    total = day_total_hours(new + closed)
    fresh = round(total - day_total_hours(closed), 2)
    deliveries = to_wp03_deliveries(new)
    split = split_hours_equally(fresh, [d["project_id"] for d in deliveries])
    lines = {ln["project_id"]: ln for ln in await _driver_lines(tenant, driver["id"], date)}
    add, rest = [], []
    for pid, hours in split.items():
        ids = sorted({d["delivery_id"] for d in deliveries if d["project_id"] == pid})
        line = lines.get(pid)
        if line is None:
            rest += [d for d in deliveries if d["project_id"] == pid]
        elif hours > 0 and not set(ids) <= set(line.get("delivery_ids") or []):
            if line.get("status") not in ("Draft", "Submitted"):
                raise err(409, "DAY_LINE_APPROVED", "Часовете за този обект за днес вече са "
                          "прегледани — кажи на офиса да ги коригира", project_id=pid)
            lab.check_not_paid(line)
            await lab.check_may_report(tenant, actor, driver["id"], pid)
            add.append((line, hours, ids))
    new_hours = round(sum(h for p, h in split.items() if p not in lines), 2)
    write_new = bool(rest) and (fresh > 0 or not closed)
    ask = [ln["project_id"] for ln, _, _ in add if not ln.get("project_paused")]
    if write_new:
        ask += [p for p, h in split.items() if p not in lines and h > 0]
    await paused_object.check_all(tenant, driver["org_id"], ask, date, pause_reason)
    over_8 = False
    if add:
        # what is not written yet, on top of the recorded day (Р182: asked once for the day)
        over_8 = await lab.check_person_day(
            tenant, driver["org_id"], driver["id"], user_name(driver), date,
            new_hours + sum(h for _, h, _ in add), over_8_confirmed)
    out: Dict[str, Any] = {"lines": [], "date": date, "impl": "wp03", "late_request": False}
    if write_new:
        missing = ",".join(sorted({d["project_id"] for d in rest}))
        out = await create_driver_day_report(
            driver, date, rest, total_hours=new_hours, over_8_confirmed=over_8_confirmed,
            idempotency_key=hashlib.sha256(("%s:%s" % (idempotency_key, missing)).encode()).hexdigest()[:32],
            actor=actor, pause_reason=pause_reason)
    for line, hours, ids in add:
        changes = {"hours": round(float(line.get("hours") or 0) + hours, 2),
                   "delivery_ids": list(line.get("delivery_ids") or []) + ids}
        await lab.update_line(actor, line, changes, reason="Още курсове след приключен ден",
                              day_checked=True, over_8_confirmed=over_8,
                              pause_reason=pause_reason)
    if out.get("impl") != "stub":
        rows = await _driver_lines(tenant, driver["id"], date)
        left = [r for r in rows if r.get("status") == "Draft"]   # a write cut before the submit
        if left:
            await lab.submit_lines(actor, left)
            rows = await _driver_lines(tenant, driver["id"], date)
        out.update(lines=rows, split={r["project_id"]: float(r.get("hours") or 0)
                                      for r in rows},
                   total_hours=round(sum(float(r.get("hours") or 0) for r in rows), 2))
    return out
