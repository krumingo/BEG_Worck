"""
Service — Unified Report Normalizer.

Official report model: flat line with these fields:
  id, date, worker_id, worker_name, project_id, smr_type,
  hours, status, payroll_status, notes, source_type,
  submitted_by, approved_by, approved_at,
  entered_by_admin, entry_mode, created_at

Two raw formats exist in employee_daily_reports:
  NEW-STYLE: flat with worker_id, date, hours, smr_type, project_id, status
  OLD-STYLE: structured with employee_id, report_date, day_entries[]

This normalizer reads both and returns a unified flat list.
"""
from typing import Any, Dict, List
import app.db as _appdb   # PR 4 merge fix: read at call time — the database the app / a test points app.db.db at
from app.db import db  # noqa: F401  (kept: callers / tests address report_normalizer.db)
from app.services import paused_object
from app.tenancy.data_access import TenantData

NORMAL_DAY = 8


def old_line_id(doc: dict, entry: dict) -> str:
    """The line id of one ``day_entries`` item of an old-format report: ``<report>_<entry>``."""
    return (doc.get("id") or "") + "_" + (entry.get("id") or "")


async def fetch_normalized_report_lines(
    org_id: str,
    date_from: str = None,
    date_to: str = None,
    worker_id: str = None,
    project_id: str = None,
    smr_filter: str = None,
    status_filter: str = None,
    payroll_filter: list = None,
) -> list:
    """
    Fetch and normalize all report lines from both old and new style.
    Returns flat list of unified report line dicts.
    """
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    lines = []

    # ── A) New-style (flat with worker_id) ─────────────────────────
    q_new = {"org_id": org_id, "worker_id": {"$exists": True}}
    if date_from and date_to:
        q_new["date"] = {"$gte": date_from, "$lte": date_to}
    if worker_id:
        q_new["worker_id"] = worker_id
    if project_id:
        q_new["project_id"] = project_id
    if smr_filter:
        q_new["smr_type"] = {"$regex": smr_filter, "$options": "i"}
    if status_filter:
        upper = status_filter.upper()
        q_new["status"] = {"$in": [status_filter, upper, status_filter.capitalize()]}
    if payroll_filter:
        # payroll_filter can be ["!paid", "!batched"] to exclude, or ["paid"] to include
        if any(f.startswith("!") for f in payroll_filter):
            exclude = [f[1:] for f in payroll_filter if f.startswith("!")]
            q_new["payroll_status"] = {"$nin": exclude}
        else:
            q_new["payroll_status"] = {"$in": payroll_filter}

    # AUDIT-2 M3: every matching line — the former to_list(5000) cut the read silently, so a
    # large tenant / period under-counted P&L and the pay run. The query is already filtered.
    new_docs = await tenant.employee_daily_reports.find(q_new, {"_id": 0}).to_list(None)

    lines.extend(_normalize_new(new_docs))

    # ── B) Old-style (structured with employee_id + day_entries) ───
    q_old = {"org_id": org_id, "employee_id": {"$exists": True}}
    # Р171 review (PR #106): the worker and the period go INTO the query — the Python filter
    # below ran only after the silent cut at 5000 reports of the whole tenant. Same result for
    # every caller; PR 4 (AUDIT-2 M3) sets the same two filters.
    if worker_id:
        q_old["employee_id"] = worker_id
    if date_from and date_to:
        q_old["report_date"] = {"$gte": date_from, "$lte": date_to}
    if status_filter:
        upper = status_filter.upper()
        q_old["approval_status"] = {"$in": [status_filter, upper, status_filter.capitalize()]}
    # LAB-R96 step 4: an old-format report is paid PER LINE (``day_entries[i].payroll_status``,
    # written by payroll_sync); the report-level field is the fallback for rows marked before.
    # So the payroll filter is applied per line below, not on the report.
    def _payroll_ok(state: str) -> bool:
        if not payroll_filter:
            return True
        if any(f.startswith("!") for f in payroll_filter):
            return state not in [f[1:] for f in payroll_filter if f.startswith("!")]
        return state in payroll_filter

    # AUDIT-2 M3: the worker / date filters go into the query (they were applied in Python
    # AFTER a silent cut at 5000 reports of the whole tenant); no cap.
    if worker_id:
        q_old["employee_id"] = worker_id
    if date_from and date_to:
        q_old["report_date"] = {"$gte": date_from, "$lte": date_to}
    old_docs = await tenant.employee_daily_reports.find(q_old, {"_id": 0}).to_list(None)

    lines.extend(_normalize_old(old_docs, worker_id=worker_id, date_from=date_from, date_to=date_to,
                                project_id=project_id, smr_filter=smr_filter, payroll_ok=_payroll_ok))

    return lines


def enrich_hours(line: dict) -> dict:
    """Add normal_hours / overtime_hours to a normalized line.
    NOTE: This is a fallback for single-line enrichment.
    For proper per-worker-per-day calculation, use enrich_hours_batch() instead."""
    h = line.get("hours", 0)
    line["normal_hours"] = min(h, NORMAL_DAY)
    line["overtime_hours"] = max(0, h - NORMAL_DAY)
    return line


def enrich_hours_batch(lines: list) -> list:
    """Compute normal/overtime by RUNNING TOTAL across same-day reports.

    Sort lines of the same worker+date by `created_at` (earliest first), then
    walk them allocating the first 8h of cumulative day total to "normal" and
    everything past 8h to "overtime". This matches how a manager thinks about
    a shift: the first report of the day is the normal shift, anything that
    comes after is extra work that needs an admin decision on premium pay.

    Examples:
      - First 8h + second 8h    → first: 8+0, second: 0+8
      - First 5h + second 6h    → first: 5+0, second: 3+3
      - Single 10h              → 8+2 on that single line
      - Four small 2+2+2+3      → 2+0, 2+0, 2+0, 2+1

    Frozen-aware: if a line has stored regular_hours/overtime_hours (from
    approval), those values are USED and the running counter is advanced by
    their sum — so newly-added drafts after an approval don't reshuffle the
    approved line.

    Adds aggregate fields on every line for UI:
      day_total_hours, day_normal_hours, day_overtime_hours,
      day_aggregate_overtime_hours, day_report_count,
      day_warnings, day_warning_level.
    """
    from collections import defaultdict
    groups = defaultdict(list)
    for ln in lines:
        key = (ln.get("worker_id", ""), ln.get("date", ""))
        groups[key].append(ln)

    for (wid, date), group_lines in groups.items():
        # Sort by created_at (earliest first); id as tiebreaker for stability
        group_lines.sort(key=lambda ln: (ln.get("created_at", "") or "", ln.get("id", "")))

        # Walk lines, allocating normal up to NORMAL_DAY, then overtime
        used_normal = 0.0
        for ln in group_lines:
            stored_reg = ln.get("regular_hours")
            stored_ot = ln.get("overtime_hours")
            if stored_reg is not None and stored_ot is not None:
                # Frozen at approval — respect stored values, advance counter
                ln["normal_hours"] = round(float(stored_reg), 2)
                ln["overtime_hours"] = round(float(stored_ot), 2)
                used_normal += float(stored_reg)
            else:
                h = float(ln.get("hours", 0) or 0)
                room = max(0.0, NORMAL_DAY - used_normal)
                allocated_normal = min(h, room)
                allocated_overtime = h - allocated_normal
                ln["normal_hours"] = round(allocated_normal, 2)
                ln["overtime_hours"] = round(allocated_overtime, 2)
                used_normal += allocated_normal

        # Day aggregates
        day_total = round(sum(float(ln.get("hours", 0) or 0) for ln in group_lines), 2)
        day_normal = round(sum(ln["normal_hours"] for ln in group_lines), 2)
        day_overtime = round(sum(ln["overtime_hours"] for ln in group_lines), 2)
        day_aggregate_overtime = round(max(0, day_total - NORMAL_DAY), 2)
        day_report_count = len(group_lines)

        # Warnings
        level = "ok"
        warnings = []
        if day_total > 12:
            level = "critical"
            warnings.append(f"Общо {day_total:.1f}ч за деня ({day_aggregate_overtime:.1f}ч над нормата).")
        elif day_total > NORMAL_DAY:
            level = "warning"
            warnings.append(f"Общо {day_total:.1f}ч за деня ({day_aggregate_overtime:.1f}ч над нормата).")
        if len(group_lines) > 1:
            projects = set(ln.get("project_id") for ln in group_lines if ln.get("project_id"))
            if len(projects) > 1:
                warnings.append(f"Работил на {len(projects)} обекта в деня.")

        for ln in group_lines:
            ln["day_total_hours"] = day_total
            ln["day_normal_hours"] = day_normal
            ln["day_overtime_hours"] = day_overtime
            ln["day_aggregate_overtime_hours"] = day_aggregate_overtime
            ln["day_report_count"] = day_report_count
            ln["day_warnings"] = warnings
            ln["day_warning_level"] = level

    return lines


def enrich_hours_batch_legacy_pro_rata(lines: list) -> list:
    """LEGACY: Compute normal/overtime by WORKER + DATE total, not per individual line.
    Rule: first 8h of the day = normal, everything above = overtime.
    Hours are distributed proportionally across lines for the same worker+date.

    KEPT FOR ROLLBACK ONLY — not called from anywhere.
    """
    from collections import defaultdict
    groups = defaultdict(list)
    for ln in lines:
        key = (ln.get("worker_id", ""), ln.get("date", ""))
        groups[key].append(ln)

    for (wid, date), group_lines in groups.items():
        day_total = sum(ln.get("hours", 0) for ln in group_lines)
        day_normal = min(day_total, NORMAL_DAY)
        day_overtime = max(0, day_total - NORMAL_DAY)

        for ln in group_lines:
            ln["day_total_hours"] = round(day_total, 2)
            ln["day_normal_hours"] = round(day_normal, 2)
            ln["day_overtime_hours"] = round(day_overtime, 2)

        if day_total == 0:
            for ln in group_lines:
                ln["normal_hours"] = 0
                ln["overtime_hours"] = 0
            continue

        allocated_normal = 0
        for i, ln in enumerate(group_lines):
            h = ln.get("hours", 0)
            ratio = h / day_total if day_total > 0 else 0
            if i < len(group_lines) - 1:
                ln_normal = round(day_normal * ratio, 2)
                ln_overtime = round(h - ln_normal, 2)
                allocated_normal += ln_normal
            else:
                ln_normal = round(day_normal - allocated_normal, 2)
                ln_overtime = round(h - ln_normal, 2)
            ln["normal_hours"] = max(0, ln_normal)
            ln["overtime_hours"] = max(0, ln_overtime)

        level = "ok"
        warnings = []
        if day_total > 12:
            level = "critical"
            warnings.append(f"Общо {day_total:.1f}ч за деня. Проверете за грешка.")
        elif day_total > 8:
            level = "warning"
            warnings.append(f"Общо {day_total:.1f}ч за деня ({day_overtime:.1f}ч извънредни).")
        if len(group_lines) > 1:
            projects = set(ln.get("project_id") for ln in group_lines if ln.get("project_id"))
            if len(projects) > 1:
                warnings.append(f"Работил на {len(projects)} обекта в деня.")

        for ln in group_lines:
            ln["day_warnings"] = warnings
            ln["day_warning_level"] = level

    return lines


async def fetch_worker_day_map(
    org_id: str,
    date_from: str,
    date_to: str,
    worker_ids: list = None,
    status_filter: str = None,
    payroll_filter: list = None,
) -> dict:
    """
    Fetch normalized lines and group by worker_id → date → [entries].
    Used by weekly_matrix and payroll_batch eligible.
    Returns: {worker_id: {date: [{report_id, smr, hours, project_id, project_name, status}]}}
    """
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    lines = await fetch_normalized_report_lines(
        org_id=org_id,
        date_from=date_from,
        date_to=date_to,
        status_filter=status_filter,
        payroll_filter=payroll_filter,
    )

    # Filter by worker_ids if provided
    if worker_ids:
        wset = set(worker_ids)
        lines = [ln for ln in lines if ln["worker_id"] in wset]

    # Group by worker → date → entries
    wd_map = {}
    project_ids = set()

    for ln in lines:
        wid = ln["worker_id"]
        d = ln["date"]
        if wid not in wd_map:
            wd_map[wid] = {}
        if d not in wd_map[wid]:
            wd_map[wid][d] = []
        wd_map[wid][d].append({
            "report_id": ln["id"].split("_")[0],
            "smr": ln["smr_type"],
            "hours": ln["hours"],
            "project_id": ln["project_id"],
            "project_name": "",
            "status": ln["status"],
            "notes": ln["notes"],
        })
        if ln["project_id"]:
            project_ids.add(ln["project_id"])

    # Enrich project names
    if project_ids:
        projects = await tenant.projects.find(
            {"id": {"$in": list(project_ids)}},
            {"_id": 0, "id": 1, "name": 1},
        ).to_list(200)
        proj_map = {p["id"]: p.get("name", "") for p in projects}
        for wid_data in wd_map.values():
            for day_entries in wid_data.values():
                for e in day_entries:
                    e["project_name"] = proj_map.get(e["project_id"], "")

    return wd_map, project_ids


def safe_hours(value) -> float:
    """Hours as a float. Junk in an old report (text, NaN, ∞) → 0.0, so one bad legacy row
    cannot turn the whole read into a 500 (Р171 review, PR #106); a 0-hour line counts nothing."""
    import math
    if isinstance(value, bool):
        return 0.0
    try:
        hours = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return hours if math.isfinite(hours) else 0.0


def _normalize_new(new_docs) -> list:
    """The unified lines of NEW-style reports (one per document)."""
    lines = []
    for d in new_docs:
        reg = d.get("regular_hours")
        ot = d.get("overtime_hours")
        lines.append({
            "id": d.get("id", ""),
            "source_type": "new",
            "date": d.get("date", ""),
            "worker_id": d.get("worker_id", ""),
            "worker_name": d.get("worker_name", ""),
            "project_id": d.get("project_id", ""),
            "smr_type": d.get("smr_type", ""),
            "hours": safe_hours(d.get("hours")),
            "status": (d.get("status") or "").upper(),
            "payroll_status": d.get("payroll_status") or "none",
            "payroll_source": d.get("payroll_source"),
            "payroll_batch_id": d.get("payroll_batch_id"),
            "notes": d.get("notes", ""),
            "submitted_by": d.get("submitted_by"),
            "approved_by": d.get("approved_by"),
            "approved_at": d.get("approved_at"),
            "entered_by_admin": d.get("entered_by_admin", False),
            "entry_mode": d.get("entry_mode", ""),
            "created_at": d.get("created_at", ""),
            "slip_number": d.get("slip_number"),
            "smr_id": d.get("smr_id"),            # LAB-R96 step 3b: package link (labor_smr)
            "regular_hours": float(reg) if reg is not None else None,
            "overtime_hours": float(ot) if ot is not None else None,
            "overtime_coefficient": d.get("overtime_coefficient"),
            "overtime_reason": d.get("overtime_reason"),   # Р108: the approver's override
            "report_version": int(d.get("report_version") or 0),   # FIX-PAY-03: approval binding
            "rate_snapshot": d.get("rate_snapshot"),   # Р158: the rates at approval
            # RC90 WP-03: who filed it, how, and the late / backdated / moved marks (display)
            "source": d.get("source"),
            "filed_by": d.get("filed_by"),
            "filed_by_name": d.get("filed_by_name"),
            "filed_by_role": d.get("filed_by_role"),
            "over_8_confirmed": bool(d.get("over_8_confirmed")),
            "over_8_unconfirmed": bool(d.get("over_8_unconfirmed")),
            "late_request": bool(d.get("late_request")),
            "backdated": bool(d.get("backdated")),
            **{k: d.get(k) for k in paused_object.FIELDS},   # Р203: the object is paused
            "moved_from_project_id": d.get("moved_from_project_id"),
            "file_ids": d.get("file_ids") or [],   # the photos of the line (File Registry ids)
        })
    return lines


def _normalize_old(old_docs, *, worker_id=None, date_from=None, date_to=None, project_id=None,
                   smr_filter=None, payroll_ok=None) -> list:
    """The unified lines of OLD-style reports (one per ``day_entries`` item), with the Python
    filters of ``fetch_normalized_report_lines``."""
    _payroll_ok = payroll_ok or (lambda _state: True)
    lines = []
    for d in old_docs:
        emp_id = d.get("employee_id", "")
        if worker_id and emp_id != worker_id:
            continue
        report_date = d.get("report_date", "")
        if date_from and date_to and (report_date < date_from or report_date > date_to):
            continue

        for entry in (d.get("day_entries") or []):       # Р171 review: null day_entries
            if not isinstance(entry, dict):
                continue
            pid = entry.get("project_id", "")
            if project_id and pid != project_id:
                continue
            desc = entry.get("work_description", "")
            if smr_filter and smr_filter.lower() not in desc.lower():
                continue

            line_payroll = entry.get("payroll_status") or d.get("payroll_status") or "none"
            if not _payroll_ok(line_payroll):
                continue

            lines.append({
                "id": old_line_id(d, entry),
                "source_type": "old",
                "report_id": d.get("id", ""),
                "entry_id": entry.get("id", ""),
                "date": report_date,
                "worker_id": emp_id,
                "worker_name": "",
                "project_id": pid,
                "smr_type": desc,
                "hours": safe_hours(entry.get("hours_worked")),
                "status": (d.get("approval_status") or "").upper(),
                "payroll_status": line_payroll,
                "payroll_source": entry.get("payroll_source") or d.get("payroll_source"),
                "payroll_batch_id": d.get("payroll_batch_id"),
                "notes": d.get("notes", ""),
                "submitted_by": d.get("submitted_by"),
                "approved_by": d.get("approved_by"),
                "approved_at": d.get("approved_at"),
                "entered_by_admin": False,
                "entry_mode": "",
                "created_at": d.get("created_at", ""),
                "slip_number": d.get("slip_number"),
                "smr_id": entry.get("smr_id"),    # LAB-R96 step 3b: package link (labor_smr)
                "regular_hours": None,
                "overtime_hours": None,
                "overtime_coefficient": None,
                "report_version": int(d.get("report_version") or 0),   # FIX-PAY-03: approval binding
                "rate_snapshot": d.get("rate_snapshot"),   # Р158 (one per stored report)
                **{k: d.get(k) for k in paused_object.FIELDS},
            })
    return lines


# ═══════════════════════════════════════════════════════════════════ fix-r4 (org batch)
class _ReportIndex:
    """Every report line of the company, normalized ONCE (both formats, no filter), with the
    stored values the ``labor_lines`` filters compare — so a screen over every object reads
    ``employee_daily_reports`` twice, not four times per object (fix-r4)."""

    def __init__(self, lines, keys):
        import bisect
        from app.services.org_batch import _hashable
        self.lines, self.keys = lines, keys
        self._bisect = bisect
        # candidates only (each one is checked in full by ``select``): by worker, by object, by date
        self.by_worker: Dict[Any, List[int]] = {}
        self.by_project: Dict[Any, List[int]] = {}
        dated = []
        for i, (ln, (fmt, dates, workers, projects)) in enumerate(zip(lines, keys)):
            for w in set(map(_hashable, workers)) | ({_hashable(ln.get("worker_id"))} if fmt == "old" else set()):
                self.by_worker.setdefault(w, []).append(i)
            for p in (set(map(_hashable, projects)) if fmt == "new" else {_hashable(ln.get("project_id"))}):
                self.by_project.setdefault(p, []).append(i)
            for d in {v for v in dates if isinstance(v, str)}:
                dated.append((d, i))
        self.by_day: Dict[Any, List[int]] = {}
        for i, ln in enumerate(lines):
            self.by_day.setdefault((_hashable(ln.get("worker_id")), _hashable(ln.get("date"))), []).append(i)
        dated.sort()
        self.dates = [d for d, _ in dated]
        self.dated = [i for _, i in dated]

    def _candidates(self, date_from, date_to, worker_id, project_id):
        from app.services.org_batch import _hashable
        if worker_id:
            return self.by_worker.get(_hashable(worker_id), [])
        if project_id:
            return self.by_project.get(_hashable(project_id), [])
        if date_from and date_to:
            lo = self._bisect.bisect_left(self.dates, date_from)
            hi = self._bisect.bisect_right(self.dates, date_to)
            return sorted(set(self.dated[lo:hi]))
        return range(len(self.lines))

    @classmethod
    async def load(cls, org_id: str) -> "_ReportIndex":
        from app.services.org_batch import path_values
        tenant = TenantData.for_resolved_org(_appdb.db, org_id)
        new_docs = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "worker_id": {"$exists": True}}, {"_id": 0}).to_list(None)
        old_docs = await tenant.employee_daily_reports.find(
            {"org_id": org_id, "employee_id": {"$exists": True}}, {"_id": 0}).to_list(None)
        lines, keys = [], []
        for d in new_docs:
            for ln in _normalize_new([d]):
                lines.append(ln)
                keys.append(("new", path_values(d, "date"), path_values(d, "worker_id"),
                             path_values(d, "project_id")))
        for d in old_docs:
            for ln in _normalize_old([d]):
                lines.append(ln)
                keys.append(("old", path_values(d, "report_date"), path_values(d, "employee_id"), None))
        return cls(lines, keys)

    def select(self, date_from, date_to, worker_id, project_id) -> list:
        """The lines ``fetch_normalized_report_lines`` returns for these filters: the query's
        conditions on the stored values, then (old format) its Python filters."""
        return self._pick(self._candidates(date_from, date_to, worker_id, project_id),
                          date_from, date_to, worker_id, project_id)

    def select_days(self, date_from, date_to, worker_id, days) -> list:
        """``select(date_from, date_to, worker_id, None)`` restricted to the lines whose
        (worker_id, date) is in ``days`` — the same lines in the same order."""
        from app.services.org_batch import _hashable
        cands = sorted({i for w, d in days for i in self.by_day.get((_hashable(w), _hashable(d)), [])})
        return self._pick(cands, date_from, date_to, worker_id, None)

    def _pick(self, cands, date_from, date_to, worker_id, project_id) -> list:
        ranged = bool(date_from and date_to)
        out_new, out_old = [], []
        for i in cands:
            ln, (fmt, dates, workers, projects) = self.lines[i], self.keys[i]
            if ranged and not any(isinstance(v, str) and date_from <= v <= date_to for v in dates):
                continue
            if worker_id and worker_id not in workers:
                continue
            if fmt == "new":
                if project_id and project_id not in projects:
                    continue
                out_new.append(dict(ln))
                continue
            if worker_id and ln["worker_id"] != worker_id:
                continue
            if ranged and (ln["date"] < date_from or ln["date"] > date_to):
                continue
            if project_id and ln["project_id"] != project_id:
                continue
            out_old.append(dict(ln))
        return out_new + out_old


async def batched_report_lines(org_id: str, date_from: str = None, date_to: str = None,
                               worker_id: str = None, project_id: str = None) -> list:
    """``fetch_normalized_report_lines`` with the filters ``labor_lines`` passes. In an open
    ``org_batch`` of the company the lines come from one company-wide read; outside it this IS
    ``fetch_normalized_report_lines``."""
    from app.services import org_batch
    b = org_batch.current(org_id)
    if b is None:
        return await fetch_normalized_report_lines(org_id=org_id, date_from=date_from, date_to=date_to,
                                                   worker_id=worker_id, project_id=project_id)
    idx = await b.memo(("report_lines", org_id), lambda: _ReportIndex.load(org_id))
    return idx.select(date_from, date_to, worker_id, project_id)


async def batched_day_lines(org_id: str, days, date_from: str = None, date_to: str = None,
                            worker_id: str = None) -> list:
    """``[ln for ln in await batched_report_lines(org_id, date_from, date_to, worker_id)
    if (ln["worker_id"], ln["date"]) in days]`` — found by (worker, day) in an org batch."""
    from app.services import org_batch
    b = org_batch.current(org_id)
    if b is None:
        return [ln for ln in await fetch_normalized_report_lines(
            org_id=org_id, date_from=date_from, date_to=date_to, worker_id=worker_id)
            if (ln.get("worker_id"), ln.get("date")) in days]
    idx = await b.memo(("report_lines", org_id), lambda: _ReportIndex.load(org_id))
    return idx.select_days(date_from, date_to, worker_id, days)
