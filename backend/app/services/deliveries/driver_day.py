"""WP-05 — the driver's hours from the trips (Р188(5), Р189) and the adapter to WP-03.

* A trip's time is from "Натоварено — тръгвам" to the last "Разтоварих"; it is
  split EQUALLY between the projects of the trip, in whole minutes, the
  remainder on the last project (Р188(5), Крум: „Поравно").
* "🏁 Приключвам за днес" sums today's minutes per project and rounds the day to
  0.5 h with the largest-remainder method, so no time is lost (Р198), then hands
  the trips to WP-03's ``create_driver_day_report(driver, date, deliveries, *,
  total_hours, over_8_confirmed, idempotency_key, actor)`` (contract in the
  shared notes master-plan/wp-03.md): one entry per (trip, project), the day's
  rounded total as ``total_hours``; WP-03 splits it equally between the day's
  projects. The report goes for review (activity
  "Доставка (курс)", source ``auto_driver_trips``).

Until WP-03 is merged the adapter uses ``_stub`` with the SAME signature and
result shape: it returns the lines it would make and writes no labor record
(WP-03 owns ``employee_daily_reports``), status ``pending_wp03``.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from app.services.deliveries.common import err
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
                idempotency_key: Optional[str] = None, actor: Optional[Dict] = None) -> Dict:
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
                                   actor: Optional[Dict] = None) -> Dict[str, Any]:
    """The adapter with WP-03's exact signature; ``deliveries`` are already in
    WP-03's shape (``to_wp03_deliveries``)."""
    fn, impl = resolve()
    out = await fn(driver, date, deliveries, total_hours=total_hours,
                   over_8_confirmed=over_8_confirmed, idempotency_key=idempotency_key,
                   actor=actor)
    out = dict(out or {})
    out.setdefault("lines", [])
    out["impl"] = impl
    return out
