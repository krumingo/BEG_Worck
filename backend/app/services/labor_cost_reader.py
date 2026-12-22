"""
Service — the ONE read of labor (LAB-R96 step 3, Р100 "едно четене, една формула").

Decisions: Р100 (P&L, ведомост, бюджет по дейност и „Приходи/разходи" четат едните одобрени
редове; една формула за ставка и извънреден труд), Р101 (старите записи от часовника остават,
дали се броят — след ОП-2), Р102 (отчетен / одобрен / платен), Р105 (разходът е платеното и
дължимото).

Design note
-----------
* Source: the labor lines in ``employee_daily_reports``, BOTH stored formats, through
  ``report_normalizer.fetch_normalized_report_lines`` (flat ``worker_id/date/hours`` and old
  ``employee_id/report_date/day_entries[]``, line id ``<report>_<entry>``). Nothing else is a
  labor source: ``work_sessions`` written by an approval (``source_method == APPROVED_REPORT``)
  are a derived record of that approval and are never added on top (no double count);
  ``labor_entries`` are not read (Р96); ``daily_work_logs`` / ``work_reports`` headers carry no
  hours since step 2.
* Old clock sessions (``work_sessions`` with any other ``source_method``, Р101): kept as today
  (their stored ``labor_cost`` / ``duration_hours``) but returned as a SEPARATE component
  ``clock`` labelled ``CLOCK_LABEL`` — callers that counted them keep counting them, visibly,
  never merged into the line totals. Whether they keep counting is decided after ОП-2.
* ONE formula = the pay run's ``calc_earned`` (moved here verbatim from ``routes/pay_runs.py``,
  which imports it back): it is what is actually paid (Р105). A line's cost is that formula
  applied per worker × day × payment batch, split over the day's lines by hours (cents to the
  last line). For Hourly / Daily / Monthly / Akord the pay run's formula is additive over days,
  so the per-line costs of the lines a pay run holds sum to its ``earned_amount``; a "batch" is
  one pay run (``payroll_source``) or "not yet paid" — exactly the groups the pay runs pay.
* Rates: a batched / paid line is costed with the rates frozen on its pay run's employee row
  (``frozen_hourly_rate`` / ``frozen_daily_rate`` / ``pay_type``) — what was paid; an unpaid or
  reported line with the employee profile of today — what the next pay run would pay.
* Normal / overtime: ``report_normalizer.enrich_hours_batch`` over the worker's whole day (all
  objects, frozen at approval when stored). Hours split only — the pay run applies no overtime
  coefficient to Hourly / Daily / Monthly pay (see ``calc_earned``); ``overtime_cost`` is the
  overtime hours' share of the line cost.
* States per line (Р102): ``reported`` (Submitted, not approved — a FORECAST, never in cost
  totals), ``approved_unpaid``, ``batched`` (in a confirmed pay run, not yet paid), ``paid``.
  A reported line's forecast is the increment it would add to its worker's unpaid day.
* Tenant: every read goes through ``TenantData.for_resolved_org`` (Tenant Guard).

FIX-PAY-03 (FLOW-028 "един отчетен ред не може да бъде платен два пъти", "Pay Run използва
само одобрени и неплатени source records", "заработка = одобрено измерено количество ×
договорена единична цена труд")
* A. The day rate (Daily; Monthly ÷ working days) is earned ONCE per worker × calendar day
  across all pay runs. A later pay run that holds more lines of a day already batched / paid
  adds only what the rule genuinely adds (``_increment``: nothing for Daily / Monthly; the
  extra over the day for mixed; Hourly is additive and unchanged). A pay run row written
  after this fix records the dates it paid the day rate for (``day_rate_dates``); the reader
  costs each batch exactly as its run paid it, so a row WITHOUT that field (written before)
  keeps its full day (what was paid — existing paid data is not changed).
* B. Akord: a line's earned = the approved quantity × the agreed unit labor price from a
  ``labor_quantity_approvals`` record (the LAB-02 data model: status "approved", bound to the
  line's report + entry + report_version, approver ≠ worker; price = the record's
  ``piece_rate`` snapshot, else the approver-named ``execution_packages.labor_piece_rate`` of
  the line's project). No such record / no price → amount 0 and ``akord_blocked`` (the reason);
  never hours × rate. A paid / batched akord line keeps what its run paid
  (``akord_line_amounts`` on the row; a row written before keeps hours × frozen rate).

FIX-PAY-04 / Р110 (Krum 28.11.2026: „деля я на 22 работни дни … после деля на 8 … после всичко
се отчита на час")
* Monthly salary is paid PER HOUR: hourly rate = salary ÷ working days (the profile's
  ``working_days_per_month``, default 22) ÷ 8; earned = approved hours × that rate (cents half
  up); Р108 overtime on that rate — hours over 8 with an approved coefficient are paid × rate ×
  coefficient, without one × rate. Additive like Hourly, so FIX-PAY-03 (A) "day rate once" no
  longer applies to Monthly (a line is locked once batched / paid, it cannot be paid twice).
  The same for the monthly-salary part of a mixed profile. Daily (надница) and a mixed profile
  without a salary keep "day once" exactly as FIX-PAY-03 built it.
* A pay run row written after this fix records ``salary_rule = "R110"``; a Monthly / mixed row
  without it (written before) is costed by the day rule it was paid with — existing paid data
  is not changed.

FIX-PAY-06 / Р113 + Р115 (Krum 28.11.2026: „ставката не се закръгля"; „Закръгля се нагоре")
* The hourly rate of a monthly salary is EXACT: earned = salary × hours ÷ (working days × 8),
  rounded once, to the cent (half up) — 160 h at 2 000 € / 22 d → 1 818,18 (FIX-PAY-04 rounded
  the day rate first: 90,91 ÷ 8 × 160 = 1 818,20). A row written now records
  ``rate_rule = "R113"``, the salary and working days it used (``frozen_monthly_salary``,
  ``frozen_working_days``) and ``salary_line_amounts`` — the run's earned amount split over its
  lines (cumulative, by exact value), so the reader / P&L of the paid lines is exactly what the
  run earned. A row without ``rate_rule`` (FIX-PAY-04, ``salary_rule = "R110"``) keeps the
  rounded day rate it was paid with; a row before Р110 keeps the day rule.
* Р115 / Р116: the month-closing pay run (its period contains a month's last day, also a week
  across the month end) rounds the worker's sub-euro remainder UP (pay_runs.py); the
  difference is the row's ``roundup_amount`` line „закръгляне", split over the run's lines
  (``roundup_line_amounts``) and added to their cost — it is labor cost, so P&L == paid.

PR 4 / Р151 — downtime (FLOW-019 "Престой — отделен трудов и финансов слой")
* An approver may classify an APPROVED flat labor line as ``DOWNTIME``
  (``labor_downtime_service``, record ``labor_line_classifications``). The reader marks each
  line ``cost_type`` = ``DOWNTIME`` | ``LABOR`` (``downtime_terms``) — read here only, no second
  calculator: the line's cost stays exactly what the pay run's formula gives (FLOW-019:
  "Класификацията на престоя не решава автоматично дали часовете се плащат на човека;
  възнаграждението се определя от трудовите правила и FLOW-028").
* A classification counts only while the line is what was classified: its fingerprint
  (worker, date, project, activity, hours, approved_at) must still match, the line must still
  be approved. A later change of the line (reset → edit → re-approval) voids it — also when a
  writer forgot to void it (read-time check, fail closed: the line is plain labor again).
* Totals (``summarize``): ``hours`` / ``cost`` still hold ALL approved lines (downtime never
  disappears as a cost, FLOW-019); ``downtime`` is its own component and ``normal_hours`` /
  ``overtime_hours`` / ``overtime_cost`` are the productive (non-downtime) lines only.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, Iterable, List, Optional

import app.db as _appdb   # read at call time: the database the app (or a test) points app.db.db at
from app.services.labor_report_service import norm_activity
from app.services import org_batch
from app.services.report_normalizer import (batched_day_lines, batched_report_lines, enrich_hours_batch,
                                            fetch_normalized_report_lines)
from app.tenancy.data_access import TenantData

STATE_REPORTED = "reported"
STATE_APPROVED = "approved_unpaid"
STATE_BATCHED = "batched"
STATE_PAID = "paid"
COST_STATES = (STATE_APPROVED, STATE_BATCHED, STATE_PAID)       # what is owed or paid (Р105)
ALL_STATES = (STATE_REPORTED,) + COST_STATES
CLOCK_LABEL = "часовник (стар)"
APPROVED_SESSION = "APPROVED_REPORT"
AKORD = "Akord"
DAY_RATE_TYPES = ("Daily", "Monthly")
AKORD_NO_QTY = "Акорд: няма одобрено количество"
AKORD_NO_PRICE = "Акорд: няма договорена единична цена труд"
AKORD_PENDING = " — количеството чака одобрение"      # LAB-AKORD-01
AKORD_REJECTED = " — количеството е отказано: "
AKORD_LINE_CHANGED = " — редът е променен след одобрението на количеството, въведете го отново"   # M1
COST_LABOR = "LABOR"            # PR 4 / Р151 (FLOW-019): the cost type of a labor line
COST_DOWNTIME = "DOWNTIME"      # approved line classified as downtime by an approver
DOWNTIME_LABEL = "престой"


# ═══════════════════════════════════════════════════════════════════ the formula
OT_DAY_HOURS = 8   # Р108: the day-rate premium hour = day rate ÷ 8
OT_RULE = "R108"   # marks a pay run row paid with the approved-coefficient premium
SALARY_RULE = "R110"          # marks a pay run row whose monthly salary was paid per hour
LEGACY_DAY_RULE = "_legacy_day_rule"   # profile key: a pre-Р110 row, monthly paid per day
HOURS_PER_DAY = 8             # Р110: salary ÷ working days ÷ 8
RATE_RULE = "R113"            # FIX-PAY-06: marks a row paid with the EXACT hourly rate
ROUNDED_DAY_RATE = "_rounded_day_rate"   # profile key: a FIX-PAY-04 row, day rate rounded first


def _cents_half_up(value) -> float:
    """Р108 premium only: to the cent, half up (0.625 → 0.63). Base pay keeps ``round``."""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def approved_coefficient(line: dict) -> Optional[float]:
    """Р108: the overtime coefficient the APPROVER put on the line — stored with the approval
    override (``overtime_coefficient`` with its ``overtime_reason``, approve_report_one). The
    default split of an approval without an override (coefficient 1.0, no reason) is not an
    approved coefficient: no premium."""
    coef = line.get("overtime_coefficient")
    if coef is None or not (line.get("overtime_reason") or "").strip():
        return None
    try:
        coef = float(coef)
    except (TypeError, ValueError):
        return None
    return coef if coef >= 1 and coef == coef and coef != float("inf") else None


def overtime_of(lines: Iterable[dict]) -> List[tuple]:
    """(overtime hours, approved coefficient) of the lines that carry an approved coefficient."""
    out = []
    for ln in lines:
        coef = approved_coefficient(ln)
        ot = float(ln.get("overtime_hours") or 0)
        if coef is not None and ot > 0:
            out.append((ot, coef))
    return out


def overtime_premium(pay: str, hourly, day_rate: float, overtime, shown=None) -> tuple:
    """Р108 (Krum 16.11.2026): (premium, overtime hours, formula part). Only lines with an
    approved coefficient: Hourly — the hours over the norm are already paid × rate, the
    premium adds × (coefficient − 1), so they are paid × rate × coefficient; Daily / Monthly /
    mixed — hours over 8 in the day × (day rate ÷ 8) × coefficient. Akord: none."""
    if pay == AKORD or not overtime:
        return 0.0, 0.0, ""
    total, hours, parts = Decimal(0), 0.0, []
    for ot, coef in overtime:
        if pay == "Hourly":
            total += Decimal(str(ot)) * Decimal(str(hourly)) * (Decimal(str(coef)) - 1)
            parts.append(f"{ot}ч × {hourly if shown is None else shown} × {coef}")
        else:
            total += Decimal(str(ot)) * Decimal(str(day_rate)) / OT_DAY_HOURS * Decimal(str(coef))
            parts.append(f"{ot}ч × ({day_rate}/{OT_DAY_HOURS}) × {coef}")
        hours += ot
    premium = _cents_half_up(total)
    return premium, round(hours, 2), (" + извънреден " + " + ".join(parts) + f" = {premium} EUR"
                                      if premium else "")


def monthly_by_hours(profile: dict) -> bool:
    """Р110: is this profile's monthly salary paid per hour? Monthly — yes; mixed — when it has
    a salary (its monthly part); never for a pay run row written before Р110 (``LEGACY_DAY_RULE``)."""
    profile = profile or {}
    if profile.get(LEGACY_DAY_RULE):
        return False
    pay = pay_type_of(profile)
    if pay == "Monthly":
        return True
    if pay in ("Hourly", "Daily", AKORD):
        return False
    return float(profile.get("monthly_salary") or 0) > 0


def additive(profile: dict) -> bool:
    """Earned per hour, additive over lines / days / pay runs: Hourly and (Р110) Monthly."""
    return pay_type_of(profile) == "Hourly" or monthly_by_hours(profile)


def exact_hourly(ms: float, wd: int) -> Decimal:
    """FIX-PAY-06 / Р113: the exact hourly rate of a monthly salary — salary ÷ (days × 8), not
    rounded (Decimal, 28 significant digits)."""
    return Decimal(str(ms)) / (Decimal(max(int(wd), 1)) * HOURS_PER_DAY)


def _salary_by_hours(ms: float, wd: int, approved_hours: float, overtime, rate_type: str,
                     exact: bool = True) -> tuple:
    """Р110: salary ÷ working days ÷ 8 = the hourly rate; earned = hours × rate; Р108 premium as
    for Hourly (hours over 8 with an approved coefficient: × rate × (coefficient − 1) on top).
    FIX-PAY-06 / Р113: the rate is exact, only the earned amount is rounded (to the cent);
    ``exact=False`` — a FIX-PAY-04 row, paid with the day rate rounded to the cent first."""
    daily = round(ms / max(wd, 1), 2)
    hourly = exact_hourly(ms, wd) if exact else Decimal(str(daily)) / HOURS_PER_DAY
    earned = _cents_half_up(Decimal(str(approved_hours)) * hourly)
    shown = round(float(hourly), 4)
    head = (f"{ms} EUR/мес ÷ ({wd}д × {HOURS_PER_DAY}ч) = {shown}… EUR/ч" if exact else
            f"{ms} EUR/мес ÷ {wd}д = {daily} EUR/д ÷ {HOURS_PER_DAY}ч = {shown} EUR/ч")
    out = {"earned": earned, "rate": ms, "rate_type": rate_type,
           "daily_rate": daily, "hourly_rate": round(float(hourly), 2),
           "formula": f"{head} × {approved_hours}ч"}
    return out, overtime_premium("Hourly", hourly if exact else float(hourly), 0, overtime,
                                 shown=shown if exact else None)


def calc_earned(profile: dict, approved_hours: float, approved_days: int,
                period_days: int = 7, approved_value: float = 0, overtime=None) -> dict:
    """
    Multi pay-type earned engine (the pay run's formula — canonical, LAB-R96 step 3).
    ``overtime`` = [(overtime hours, approved coefficient)] of the lines (``overtime_of``) —
    Р108: a premium only where the approver put a coefficient.
    Returns: {earned, rate, rate_type, daily_rate, hourly_rate, formula, overtime_premium}
    """
    pay = (profile.get("pay_type") or "Monthly").strip()
    hr = float(profile.get("hourly_rate") or 0)
    dr = float(profile.get("daily_rate") or 0)
    ms = float(profile.get("monthly_salary") or 0)
    wd = int(profile.get("working_days_per_month") or 22)
    hd = int(profile.get("standard_hours_per_day") or 8)

    if pay == "Hourly":
        earned = round(approved_hours * hr, 2)
        out = {"earned": earned, "rate": hr, "rate_type": "hourly",
               "daily_rate": round(hr * hd, 2), "hourly_rate": hr,
               "formula": f"{approved_hours}ч × {hr} EUR/ч"}
        prem = overtime_premium(pay, hr, 0, overtime)

    elif pay == "Daily":
        earned = round(approved_days * dr, 2)
        effective_hr = round(dr / max(hd, 1), 2)
        out = {"earned": earned, "rate": dr, "rate_type": "daily",
               "daily_rate": dr, "hourly_rate": effective_hr,
               "formula": f"{approved_days}д × {dr} EUR/д"}
        prem = overtime_premium(pay, hr, dr, overtime)

    elif monthly_by_hours(profile):
        # FIX-PAY-04 / Р110: Monthly (and the monthly part of mixed) — per hour
        out, prem = _salary_by_hours(ms, wd, approved_hours, overtime,
                                     "monthly" if pay == "Monthly" else "mixed",
                                     exact=not profile.get(ROUNDED_DAY_RATE))   # FIX-PAY-06

    elif pay == "Monthly":
        # a pay run row written before Р110: per day, as it was paid
        # Pro-rated: (monthly / working_days) × approved_days
        daily = round(ms / max(wd, 1), 2)
        earned = round(daily * approved_days, 2)
        effective_hr = round(daily / max(hd, 1), 2)
        out = {"earned": earned, "rate": ms, "rate_type": "monthly",
               "daily_rate": daily, "hourly_rate": effective_hr,
               "formula": f"{ms} EUR/мес ÷ {wd}д = {daily} EUR/д × {approved_days}д"}
        prem = overtime_premium(pay, hr, daily, overtime)

    elif pay == "Akord":
        # FIX-PAY-03 (FLOW-028): akord = approved quantity × agreed unit labor price
        # (``approved_value``, see ``akord_terms``). Without it there is no payable amount —
        # hours × rate is never an akord earning.
        if approved_value > 0:
            earned = round(approved_value, 2)
            formula = f"Одобрено количество × ед. цена труд: {earned} EUR"
        else:
            earned = 0
            formula = "Няма одобрено количество / ед. цена труд — няма задължение"
        out = {"earned": earned, "rate": hr, "rate_type": "piecework",
               "daily_rate": 0, "hourly_rate": hr, "formula": formula}
        prem = (0.0, 0.0, "")

    else:  # mixed
        # Р108: the day part + the approved-coefficient premium per line (the former
        # automatic ×1.5 over the period's hours is gone)
        daily = round(ms / max(wd, 1), 2) if ms > 0 else dr
        base_earned = round(daily * approved_days, 2) if daily > 0 else 0
        effective_hr = round(daily / max(hd, 1), 2) if daily > 0 else hr
        out = {"earned": base_earned, "rate": daily, "rate_type": "mixed",
               "daily_rate": daily, "hourly_rate": effective_hr,
               "formula": f"{approved_days}д × {daily} EUR/д"}
        prem = overtime_premium(pay, hr, daily, overtime)

    premium, _ot_h, text = prem
    out["overtime_premium"] = premium
    if premium:
        out["earned"] = round(out["earned"] + premium, 2)
        out["formula"] += text
    return out


def frozen_profile(row: dict, current: dict) -> dict:
    """The profile a pay run's employee row was paid with (its frozen rates)."""
    p = dict(current or {})
    pay = row.get("pay_type") or p.get("pay_type") or "Monthly"
    p["pay_type"] = pay
    if pay in ("Hourly", "Akord"):
        if row.get("frozen_hourly_rate") is not None:
            p["hourly_rate"] = row["frozen_hourly_rate"]
    elif pay == "Daily":
        if row.get("frozen_daily_rate") is not None:
            p["daily_rate"] = row["frozen_daily_rate"]
    elif row.get("rate_rule") == RATE_RULE and row.get("frozen_monthly_salary"):
        # FIX-PAY-06 / Р113: the salary and working days the exact rate was computed from
        p["monthly_salary"] = row["frozen_monthly_salary"]
        p["working_days_per_month"] = row.get("frozen_working_days") or 22
    elif row.get("frozen_daily_rate"):
        # Monthly / mixed: the frozen row holds the day rate (salary ÷ working days)
        p["monthly_salary"], p["working_days_per_month"] = row["frozen_daily_rate"], 1
    if pay not in ("Hourly", "Daily", AKORD):
        # Р110: a row written before it paid the monthly salary per day — cost it as paid
        p[LEGACY_DAY_RULE] = row.get("salary_rule") != SALARY_RULE
        # FIX-PAY-06: a FIX-PAY-04 row (no rate_rule) paid with the day rate rounded first
        p[ROUNDED_DAY_RATE] = row.get("rate_rule") != RATE_RULE
    return p


def day_cost(profile: dict, hours: float, overtime=None) -> float:
    """One worker-day of one payment batch, through the pay run's formula (Р108: with the
    approved-coefficient overtime of its lines)."""
    return calc_earned(profile, round(hours, 2), 1, 1, overtime=overtime)["earned"]


def pay_type_of(profile: dict) -> str:
    return ((profile or {}).get("pay_type") or "Monthly").strip()


def _increment(profile: dict, prior_hours: float, hours: float, overtime=None) -> float:
    """FIX-PAY-03 (A): what ``hours`` more add to a worker-day whose day rate was already
    earned with ``prior_hours`` (in another pay run). Hourly and (Р110) Monthly are additive
    (their own hours); Daily / mixed without a salary / a pre-Р110 Monthly row add no day
    rate — only (Р108) the approved-coefficient premium of these lines (``overtime``)."""
    if additive(profile):
        return day_cost(profile, hours, overtime)
    return round(day_cost(profile, prior_hours + hours, overtime) - day_cost(profile, prior_hours), 2)


def exact_hours(lines: Iterable[dict]) -> float:
    """AUDIT-2 B1 (Р100, Р113 „изработеното се смята точно"): the EXACT sum of the lines' hours
    (Decimal, so 0.1 + 0.2 is 0.3) — never rounded before the formula. Hours are rounded for
    display only; money is rounded once, by ``calc_earned``."""
    return float(sum((Decimal(str(ln.get("hours") or 0)) for ln in lines), Decimal(0)))


# ═══════════════════════════════════════════════════════════════════ Р158 — the rate of the work day
RATE_BASIS = "R158"
SNAPSHOT_FIELDS = ("hourly_rate", "daily_rate", "monthly_salary", "working_days_per_month",
                   "standard_hours_per_day")


def rate_snapshot(profile: dict, at: Optional[str] = None) -> dict:
    """Р158 (Krum 03.12.2026 „Ставката към деня на работа"): the worker's pay type and rates
    as they are when his line is approved — stored on the line (``rate_snapshot``); a later
    change of the profile does not change them."""
    profile = profile or {}
    snap = {"pay_type": pay_type_of(profile), "rule": RATE_BASIS, "at": at}
    snap.update({k: profile.get(k) for k in SNAPSHOT_FIELDS})
    return snap


def with_rates(current: dict, snap: Optional[dict], force: bool = False) -> dict:
    """The profile a line is costed with: today's profile with the rates of ``snap``. Р158: only
    while the pay type is the same (a changed pay type falls back to today's profile);
    ``force`` — the rates a pay run recorded it paid with (pay type included)."""
    p = dict(current or {})
    if not snap or (not force and (snap.get("pay_type") or "") != pay_type_of(p)):
        return p
    if force and snap.get("pay_type"):
        p["pay_type"] = snap["pay_type"]
    for k in SNAPSHOT_FIELDS:
        if k in snap:
            p[k] = snap[k]
    return p


def day_snapshot(lines: Iterable[dict]) -> Optional[dict]:
    """Р158: the rates of one worker-day — the snapshot of its earliest approved line (one rate
    per work day: a day rate is earned once). Lines approved before Р158 carry none (ОП-2)."""
    snaps = sorted(((str(ln.get("approved_at") or ""), str(ln.get("line_id") or ln.get("id") or ""),
                     ln["rate_snapshot"]) for ln in lines if ln.get("rate_snapshot")),
                   key=lambda t: (t[0], t[1]))
    return snaps[0][2] if snaps else None


def rates_of(profile: dict) -> dict:
    return dict({"pay_type": pay_type_of(profile)}, **{k: (profile or {}).get(k) for k in SNAPSHOT_FIELDS})


def _merge_parts(results: List[dict]) -> dict:
    """Р158: one row's earned amount when its lines carry different rates — the parts are
    computed separately (each by the one formula) and summed; display fields of the latest."""
    out = dict(results[-1])
    out["earned"] = round(sum(r["earned"] for r in results), 2)
    out["approved_days"] = sum(r.get("approved_days", 0) for r in results)
    out["day_rate_dates"] = sorted({d for r in results for d in r.get("day_rate_dates", [])})
    out["already_paid_dates"] = sorted({d for r in results for d in r.get("already_paid_dates", [])})
    out["overtime_premium"] = round(sum(r.get("overtime_premium", 0) for r in results), 2)
    out["formula"] = " + ".join("(%s)" % r.get("formula", "") for r in results)
    for k in ("akord_line_amounts", "salary_line_amounts"):
        if all(k in r for r in results):
            out[k] = {lid: v for r in results for lid, v in r[k].items()}
        else:
            out.pop(k, None)
    if not all(r.get("rate_rule") == RATE_RULE for r in results):
        out.pop("rate_rule", None)
        out.pop("salary_line_amounts", None)
    if not all(r.get("salary_rule") for r in results):
        out.pop("salary_rule", None)
    return out


def run_earned(profile: dict, lines: List[dict], period_days: int = 7,
               locked_hours: Optional[Dict[str, float]] = None) -> dict:
    """Р158: ``run_earned_at`` over the rate parts of the lines — each work day with the rates
    stored at its approval (``day_snapshot``, else today's ``profile``). The row records the
    parts (``rate_basis`` / ``rate_parts``) so the reader costs its lines as they were paid."""
    by_date: Dict[str, List[dict]] = defaultdict(list)
    for ln in lines:
        by_date[ln["date"]].append(ln)
    parts: Dict[tuple, tuple] = {}
    for d in sorted(by_date):
        prof = with_rates(profile, day_snapshot(by_date[d]))
        key = tuple(sorted((k, str(v)) for k, v in rates_of(prof).items()))
        parts.setdefault(key, (prof, []))[1].extend(by_date[d])
    if not parts:
        e = run_earned_at(profile, lines, period_days, locked_hours)
        e.update(rate_basis=RATE_BASIS, rate_parts=[])
        return e
    results = [run_earned_at(prof, part, period_days, locked_hours) for prof, part in parts.values()]
    e = results[0] if len(results) == 1 else _merge_parts(results)
    e.update(rate_basis=RATE_BASIS, rate_parts=[
        {"rates": rates_of(prof), "line_ids": [ln["id"] for ln in part]} for prof, part in parts.values()])
    return e


def run_earned_at(profile: dict, lines: List[dict], period_days: int = 7,
                  locked_hours: Optional[Dict[str, float]] = None) -> dict:
    """FIX-PAY-03: the earned amount of ONE worker's ``lines`` in ONE pay run.

    ``locked_hours`` = {date: hours of that worker's lines already batched / paid by another
    pay run}. Those dates already earned the day rate: Daily earns nothing more for them
    (Р108: only the approved-coefficient premium of the new lines); Hourly and (Р110) Monthly
    are per hour and ignore them. Akord lines carry their
    ``akord_amount`` (approved quantity × unit price; blocked lines are not passed in).
    Returns ``calc_earned``'s dict plus ``approved_days`` (the days this run pays the day rate
    for), ``day_rate_dates``, ``already_paid_dates`` and, for akord, ``akord_line_amounts``."""
    locked_hours = locked_hours or {}
    pay = pay_type_of(profile)
    total_hours = exact_hours(lines)   # AUDIT-2 B1: was round(Σ, 1) — 7.25 h paid as 7.2 h
    dates = sorted({ln["date"] for ln in lines})
    fresh = [d for d in dates if d not in locked_hours]
    topup = [d for d in dates if d in locked_hours]
    extra = {}
    if pay == AKORD:
        amounts = {ln["id"]: round(float(ln.get("akord_amount") or 0), 2) for ln in lines}
        e = calc_earned(profile, total_hours, len(dates), period_days,
                        approved_value=round(sum(amounts.values()), 2))
        e.update(approved_days=len(dates), day_rate_dates=dates)
        extra["akord_line_amounts"] = amounts
    elif additive(profile):   # Hourly; FIX-PAY-04 / Р110: Monthly per hour
        e = calc_earned(profile, total_hours, len(dates), period_days, overtime=overtime_of(lines))
        e.update(approved_days=len(dates), day_rate_dates=dates)
        if pay == "Hourly":
            # AUDIT-2 B1: the run's earned amount (rounded ONCE over all its hours) split over
            # its lines by exact value, so the P&L of the paid lines is exactly what was paid
            # (per-day rounding could differ by a cent)
            e.update(rate_rule=RATE_RULE, salary_line_amounts=salary_line_amounts(
                e["earned"], lines, Decimal(str(float(profile.get("hourly_rate") or 0)))))
        else:
            e["salary_rule"] = SALARY_RULE
            topup = []   # Р110: no day rate to be "paid elsewhere" — every hour is its own
            if not profile.get(ROUNDED_DAY_RATE):   # FIX-PAY-06 / Р113: the exact rate
                ms = float(profile.get("monthly_salary") or 0)
                wd = int(profile.get("working_days_per_month") or 22)
                e.update(rate_rule=RATE_RULE, frozen_monthly_salary=ms, frozen_working_days=wd,
                         salary_line_amounts=salary_line_amounts(e["earned"], lines,
                                                                 exact_hourly(ms, wd)))
    else:
        # Daily / mixed without a salary / a pre-Р110 Monthly row: the day rate for the
        # fresh days only; Р108: the
        # approved-coefficient premium of every line of the run (a premium is per line, not
        # per day rate, so a line of an already-paid day still earns its own premium)
        e = calc_earned(profile, total_hours, len(fresh), period_days, overtime=overtime_of(lines))
        e.update(approved_days=len(fresh), day_rate_dates=fresh)
    if topup and pay != AKORD and not additive(profile):
        e["formula"] += f" ({len(topup)}д вече платени — надницата се плаща веднъж)"
    e["already_paid_dates"] = topup
    e["overtime_rule"] = OT_RULE
    e.update(extra)
    return e


def allocate(total: float, weights: List[tuple]) -> Dict[str, float]:
    """``total`` (cents) over [(key, weight)] cumulatively: key i gets round(total × W_i / W) −
    round(total × W_(i−1) / W) (W_i = the running weight) — the parts sum to ``total`` exactly
    and each is its share, rounded once. No weight → the last key takes it all."""
    out: Dict[str, float] = {}
    if not weights:
        return out
    whole = sum((Decimal(str(w)) for _, w in weights), Decimal(0))
    tot = Decimal(str(total))
    run, prev = Decimal(0), Decimal(0)
    for i, (key, w) in enumerate(weights):
        run += Decimal(str(w))
        if whole > 0:
            cur = (tot * run / whole).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            cur = tot if i == len(weights) - 1 else Decimal(0)
        out[key] = out.get(key, 0.0) + float(cur - prev)
        out[key] = round(out[key], 2)
        prev = cur
    return out


def salary_line_amounts(earned: float, lines: List[dict], hourly: Decimal) -> Dict[str, float]:
    """FIX-PAY-06: a run's exact-rate earned amount over its lines (date, created, id order),
    weighted by each line's exact value — hours × rate (+ Р108 its approved-coefficient premium
    hours × rate × (coefficient − 1)). Σ == earned, to the cent."""
    weights = []
    for ln in sorted(lines, key=lambda x: (x.get("date") or "", x.get("created_at") or "", x["id"])):
        w = Decimal(str(ln["hours"])) * hourly
        for ot, coef in overtime_of([ln]):
            w += Decimal(str(ot)) * hourly * (Decimal(str(coef)) - 1)
        weights.append((ln["id"], w))
    return allocate(earned, weights)


def _split(total: float, lines: List[dict], field: str = "cost") -> None:
    """Split ``total`` over ``lines`` by hours; the last line takes the cents."""
    if not lines:
        return
    hours = sum(ln["hours"] for ln in lines)
    running = 0.0
    for i, ln in enumerate(lines):
        if i == len(lines) - 1:
            share = round(total - running, 2)
        elif hours > 0:
            share = round(total * ln["hours"] / hours, 2)
        else:
            share = round(total / len(lines), 2)
        running += share
        ln[field] = share


# ═══════════════════════════════════════════════════════════════════ states
def run_id_of(line: dict) -> Optional[str]:
    src = line.get("payroll_source") or ""
    return src[len("pay_run:"):] if src.startswith("pay_run:") else None


def state_of(line: dict) -> Optional[str]:
    st = (line.get("status") or "").upper()
    if st == "APPROVED":
        ps = line.get("payroll_status") or "none"
        return STATE_PAID if ps == "paid" else STATE_BATCHED if ps == "batched" else STATE_APPROVED
    if st == "SUBMITTED":
        return STATE_REPORTED
    return None


# ═══════════════════════════════════════════════════════════════════ the read
async def _profiles(tenant: TenantData, org_id: str, worker_ids: Iterable[str]) -> Dict[str, dict]:
    ids = [w for w in set(worker_ids) if w]
    if not ids:
        return {}
    rows = await org_batch.find_many(   # fix-r4: one company-wide read in an org batch
        tenant, "employee_profiles", {"org_id": org_id, "user_id": {"$in": ids}}, {"_id": 0},
        base={"org_id": org_id}, path="user_id", values=ids, limit=len(ids) + 50)
    return {p["user_id"]: p for p in rows}


async def _run_rows(tenant: TenantData, org_id: str, run_ids: Iterable[str]) -> Dict[tuple, dict]:
    ids = [r for r in set(run_ids) if r]
    if not ids:
        return {}
    proj = {"_id": 0, "id": 1, "number": 1, "status": 1, "created_at": 1, "employee_rows": 1}
    runs = await org_batch.find_many(tenant, "pay_runs", {"org_id": org_id, "id": {"$in": ids}}, proj,
                                     base={"org_id": org_id}, path="id", values=ids,
                                     limit=len(ids) + 10)
    out = {}
    for run in runs:
        for row in run.get("employee_rows") or []:
            out[(run["id"], row.get("employee_id"))] = dict(row, _run_number=run.get("number"),
                                                            _run_status=run.get("status"),
                                                            _run_created_at=run.get("created_at") or "")
    return out


def _num(value) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


async def akord_terms(tenant: TenantData, org_id: str, lines: List[dict]) -> Dict[str, dict]:
    """FIX-PAY-03 (B): per line id, the akord terms from records the worker cannot write —
    ``{approval_id, approved_quantity, unit, piece_rate, amount, blocked}``.

    Source: ``labor_quantity_approvals`` (LAB-02 data model, read only here): status
    "approved", same tenant, bound to the line's (report_id, entry_id, report_version), an
    ``approved_by`` who is not the line's worker; the earliest such record wins. Price: the
    record's ``piece_rate`` snapshot, else ``execution_packages.labor_piece_rate`` of the
    package the approver named, of the line's own project. amount = quantity × price
    (rounded to the cent); without either → amount 0 and ``blocked`` = the reason."""
    by_key = {}
    for ln in lines:
        by_key[(ln["report_id"], ln.get("entry_id") or "", int(ln.get("report_version") or 0))] = ln
    report_ids = sorted({k[0] for k in by_key if k[0]})
    chosen: Dict[str, dict] = {}
    changed: set = set()
    open_by_line: Dict[str, List[dict]] = {}
    if report_ids:
        _base = {"org_id": org_id, "status": {"$in": ["approved", "pending", "rejected"]}}
        recs = await org_batch.find_many(                 # AUDIT-2 M3: no silent cap
            tenant, "labor_quantity_approvals", {**_base, "report_id": {"$in": report_ids}},
            {"_id": 0}, base=_base, path="report_id", values=report_ids)
        # LAB-AKORD-01: an open (pending) or rejected record only explains the block
        for r in sorted((r for r in recs if r.get("status") != "approved"),
                        key=lambda r: (int(r.get("quantity_version") or 0), str(r.get("entered_at") or ""))):
            ln = by_key.get((r.get("report_id"), r.get("entry_id") or "", int(r.get("report_version") or 0)))
            if ln is not None:
                open_by_line.setdefault(ln["line_id"], []).append(r)
        recs = [r for r in recs if r.get("status") == "approved"]
        recs.sort(key=lambda r: (str(r.get("approved_at") or ""), str(r.get("id") or "")))
        for r in recs:
            ln = by_key.get((r.get("report_id"), r.get("entry_id") or "", int(r.get("report_version") or 0)))
            if ln is None:
                continue
            by = r.get("approved_by")
            if not by or by == ln["worker_id"]:          # no self-approval
                continue
            if r.get("worker_id") and r["worker_id"] != ln["worker_id"]:
                continue
            if not akord_approval_holds(r, ln):            # AUDIT-2 M1: the line changed since
                changed.add(ln["line_id"])
                continue
            chosen.setdefault(ln["line_id"], r)
    pkg_ids = sorted({r.get("execution_package_id") for r in chosen.values()
                      if r.get("execution_package_id") and not ((_num(r.get("piece_rate")) or 0) > 0)})
    packages = {}
    if pkg_ids:
        rows = await org_batch.find_many(
            tenant, "execution_packages", {"org_id": org_id, "id": {"$in": pkg_ids}},
            {"_id": 0, "id": 1, "project_id": 1, "labor_piece_rate": 1},
            base={"org_id": org_id}, path="id", values=pkg_ids, limit=len(pkg_ids) + 5)
        packages = {p["id"]: p for p in rows}
    out = {}
    for ln in lines:
        r = chosen.get(ln["line_id"])
        qty = _num((r or {}).get("approved_quantity"))
        t = {"approval_id": (r or {}).get("id"), "approved_quantity": qty,
             "unit": (r or {}).get("unit") or "", "piece_rate": None, "amount": 0.0, "blocked": None}
        if r is None or qty is None or qty <= 0:
            t["blocked"] = AKORD_NO_QTY + (AKORD_LINE_CHANGED if r is None and ln["line_id"] in changed
                                           else _open_note(open_by_line.get(ln["line_id"])))
            out[ln["line_id"]] = t
            continue
        rate = _num(r.get("piece_rate"))
        if not (rate and rate > 0):
            pkg = packages.get(r.get("execution_package_id") or "") or {}
            rate = _num(pkg.get("labor_piece_rate")) if pkg.get("project_id") == ln["project_id"] else None
        if not (rate and rate > 0):
            t["blocked"] = AKORD_NO_PRICE
            out[ln["line_id"]] = t
            continue
        t.update(piece_rate=rate, amount=round(qty * rate, 2))
        out[ln["line_id"]] = t
    return out


def akord_approval_holds(rec: dict, ln: dict) -> bool:
    """AUDIT-2 M1 (FLOW-028, CLAUDE.md §8 „Approval винаги сочи към exact version"): an approved
    akord quantity counts only for the line it was approved on. The record keeps the line's
    ``line_fingerprint`` (worker, day, project, activity, hours, line approval — as the
    downtime classification, Р151); a line returned (reset), edited and approved again no longer
    matches → the old quantity × old price is not paid (fail closed: blocked, enter it again).
    A record without the fingerprint (the LAB-02 data model, written before LAB-AKORD-01's write
    side) holds only while the line was not approved again after it."""
    fp = rec.get("line_fingerprint")
    if fp:
        return fp == view_fingerprint(ln)
    line_at = str(ln.get("approved_at") or "")
    return not line_at or str(rec.get("approved_at") or "") >= line_at


def line_fingerprint(worker_id: Any, date: Any, project_id: Any, activity: Any, hours: Any,
                     approved_at: Any) -> str:
    """PR 4 / Р151: what a downtime classification was made on — the line's worker, day,
    project, activity, hours and approval. Any change of these voids the classification."""
    try:
        h = "%.2f" % round(float(hours or 0), 2)
    except (TypeError, ValueError):
        h = str(hours)
    return "|".join([str(worker_id or ""), str(date or ""), str(project_id or ""),
                     norm_activity(activity), h, str(approved_at or "")])


def view_fingerprint(ln: dict) -> str:
    """``line_fingerprint`` of a reader line (``_view`` shape)."""
    return line_fingerprint(ln.get("worker_id"), ln.get("date"), ln.get("project_id"),
                            ln.get("activity"), ln.get("hours"), ln.get("approved_at"))


async def downtime_terms(tenant: TenantData, org_id: str, lines: List[dict]) -> Dict[str, dict]:
    """PR 4 / Р151: per line id, the ACTIVE downtime classification that still holds —
    ``{classification_id, reason, responsible_party, classified_by, classified_at}`` — or
    ``{"void": "line_changed", "classification_id": ...}`` when an active record no longer
    matches the line (read-time void). Records the worker wrote for himself never count."""
    ids = sorted({ln["line_id"] for ln in lines if ln.get("format") == "flat" and ln.get("line_id")})
    if not ids:
        return {}
    _base = {"org_id": org_id, "status": "active"}
    recs = await org_batch.find_many(
        tenant, "labor_line_classifications", {"org_id": org_id, "line_id": {"$in": ids}, "status": "active"},
        {"_id": 0}, base=_base, path="line_id", values=ids)
    by_line: Dict[str, List[dict]] = defaultdict(list)
    for r in recs:
        by_line[r.get("line_id")].append(r)
    out: Dict[str, dict] = {}
    for ln in lines:
        found = by_line.get(ln.get("line_id"))
        if not found:
            continue
        found.sort(key=lambda r: (str(r.get("classified_at") or ""), str(r.get("id") or "")))
        r = found[-1]
        ok = (r.get("cost_type") == COST_DOWNTIME and ln.get("state") in COST_STATES
              and r.get("worker_id") == ln.get("worker_id")
              and r.get("classified_by") and r.get("classified_by") != ln.get("worker_id")
              and r.get("fingerprint") == view_fingerprint(ln))
        if ok:
            out[ln["line_id"]] = {"classification_id": r.get("id"), "reason": r.get("reason") or "",
                                  "responsible_party": r.get("responsible_party"),
                                  "classified_by": r.get("classified_by"),
                                  "classified_at": r.get("classified_at")}
        else:
            out[ln["line_id"]] = {"void": "line_changed", "classification_id": r.get("id")}
    return out


def _mark_cost_types(lines: List[dict], terms: Dict[str, dict]) -> None:
    for ln in lines:
        t = terms.get(ln.get("line_id")) or {}
        if t and not t.get("void"):
            ln["cost_type"], ln["downtime"] = COST_DOWNTIME, t
        else:
            ln["cost_type"] = COST_LABOR
            if t.get("void"):
                ln["downtime_void"] = {"reason": t["void"], "classification_id": t.get("classification_id")}


def downtime_split(lines: List[dict], earned: float) -> dict:
    """PR 4 / Р151 — the pay run row's downtime part: the run's ``earned`` amount over its
    lines by their reader cost (``allocate``, exact to the cent), summed over the DOWNTIME
    lines; normal / overtime hours of the productive lines only. Not a second formula."""
    down = [ln for ln in lines if ln.get("cost_type") == COST_DOWNTIME]
    prod = [ln for ln in lines if ln.get("cost_type") != COST_DOWNTIME]
    amount = 0.0
    weights = [(ln["id"], float(ln.get("cost") or 0)) for ln in lines]
    if down and sum(w for _, w in weights) > 0:
        parts = allocate(earned, weights)
        amount = round(sum(parts.get(ln["id"], 0.0) for ln in down), 2)
    return {"downtime_hours": round(sum(ln["hours"] for ln in down), 1),
            "downtime_amount": amount,
            "downtime_line_ids": [ln["id"] for ln in down],
            "normal_hours": round(sum(ln.get("normal_hours", 0) for ln in prod), 1),
            "overtime_hours": round(sum(ln.get("overtime_hours", 0) for ln in prod), 1)}


def _open_note(recs: Optional[List[dict]]) -> str:
    """LAB-AKORD-01: why there is no approved quantity — waiting, or rejected with its reason."""
    if not recs:
        return ""
    if any(r.get("status") == "pending" for r in recs):
        return AKORD_PENDING
    last = recs[-1]
    return AKORD_REJECTED + (last.get("reject_reason") or "") if last.get("status") == "rejected" else ""


def _view(ln: dict) -> dict:
    return {
        "line_id": ln.get("id"), "report_id": ln.get("report_id") or ln.get("id"),
        "entry_id": ln.get("entry_id") or None, "report_version": int(ln.get("report_version") or 0),
        "format": "old" if ln.get("source_type") == "old" else "flat",
        "worker_id": ln.get("worker_id"), "worker_name": ln.get("worker_name") or "",
        "date": ln.get("date"), "project_id": ln.get("project_id") or "",
        "activity": ln.get("smr_type") or "", "activity_key": norm_activity(ln.get("smr_type")),
        "hours": round(float(ln.get("hours") or 0), 2),
        "status": (ln.get("status") or "").upper(),
        "payroll_status": ln.get("payroll_status") or "none",
        "payroll_source": ln.get("payroll_source"), "pay_run_id": run_id_of(ln),
        "payroll_batch_id": ln.get("payroll_batch_id"), "notes": ln.get("notes") or "",
        "created_at": ln.get("created_at") or "",
        "smr_id": ln.get("smr_id"), "slip_number": ln.get("slip_number"),
        "submitted_by": ln.get("submitted_by"), "approved_by": ln.get("approved_by"),
        "approved_at": ln.get("approved_at"),
        "regular_hours": ln.get("regular_hours"), "overtime_hours": ln.get("overtime_hours"),
        "overtime_coefficient": ln.get("overtime_coefficient"),
        "overtime_reason": ln.get("overtime_reason"),
        "rate_snapshot": ln.get("rate_snapshot"),          # Р158: the rates at approval
        "state": state_of(ln),
    }


async def labor_lines(org_id: str, *, project_id: Optional[str] = None,
                      worker_id: Optional[str] = None, activity: Optional[str] = None,
                      date_from: Optional[str] = None, date_to: Optional[str] = None,
                      include_reported: bool = True, fetch=None) -> List[dict]:
    """Every APPROVED labor line (both formats) matching the filters — plus the reported
    (Submitted) ones when ``include_reported`` — each with ``hours, normal_hours,
    overtime_hours, cost, overtime_cost, state, pay_run_id, cost_basis``."""
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    # the caller's (pay run) query function; fix-r4: in an org batch one company-wide read
    fetch = fetch or (batched_report_lines if org_batch.current(org_id) else fetch_normalized_report_lines)
    raw = await fetch(
        org_id=org_id, date_from=date_from if date_to else None, date_to=date_to if date_from else None,
        worker_id=worker_id, project_id=project_id)
    wanted = STATE_REPORTED if include_reported else None
    picked = [_view(ln) for ln in raw]
    picked = [v for v in picked if v["state"] in COST_STATES or (wanted and v["state"] == wanted)]
    if date_from and not date_to:
        picked = [v for v in picked if (v["date"] or "") >= date_from]
    if date_to and not date_from:
        picked = [v for v in picked if (v["date"] or "") <= date_to]
    if activity is not None:
        key = norm_activity(activity)
        picked = [v for v in picked if v["activity_key"] == key]
    if not picked:
        return []

    # The worker's whole day (every object) — a day rate is split over all its lines.
    ids = {v["line_id"] for v in picked}
    if project_id or activity is not None:
        days = {(v["worker_id"], v["date"]) for v in picked}
        workers = {w for w, _ in days}
        dates = sorted(d for _, d in days)
        if fetch is batched_report_lines:      # fix-r4: in an org batch, by (worker, day)
            more = await batched_day_lines(org_id, days, date_from=dates[0], date_to=dates[-1],
                                           worker_id=worker_id if len(workers) == 1 else None)
        else:
            more = await fetch(org_id=org_id, date_from=dates[0], date_to=dates[-1],
                               worker_id=worker_id if len(workers) == 1 else None)
        mates = [_view(ln) for ln in more if (ln.get("worker_id"), ln.get("date")) in days]
        mates = [v for v in mates if v["state"] in ALL_STATES and v["line_id"] not in ids]
        everything = picked + mates
    else:
        everything = picked

    profiles = await _profiles(tenant, org_id, (v["worker_id"] for v in everything))
    runs = await _run_rows(tenant, org_id, (v["pay_run_id"] for v in everything))
    akord = await akord_terms(tenant, org_id, everything)
    down = await downtime_terms(tenant, org_id, everything)                            # Р151
    from app.services import akord_downtime_pay                                       # RC90 WP-04 / В6
    akord_downtime_pay.apply(akord, down, everything, profiles, is_akord=lambda p: pay_type_of(p) == AKORD,
                             with_rates=with_rates, day_snapshot=day_snapshot)
    _cost(everything, profiles, runs, akord, await foreign_roundups(tenant, org_id, everything))
    _mark_cost_types(everything, down)                                                 # Р151
    return [v for v in everything if v["line_id"] in ids]


def _akord_cost(group: List[dict], row: Optional[dict], prof: dict, akord: Dict[str, dict]) -> None:
    """FIX-PAY-03 (B): akord lines are costed per line — what their run paid when batched /
    paid (``akord_line_amounts``; a row written before this fix: hours × its frozen rate, as
    it was paid), else approved quantity × unit price, else 0 and blocked."""
    paid = (row or {}).get("akord_line_amounts")
    if row is not None and paid is None:
        _split(day_cost(prof, sum(g["hours"] for g in group)), group)   # legacy row: as paid
        return
    for g in group:
        t = akord.get(g["line_id"]) or {}
        g["approved_quantity"], g["piece_rate"], g["unit"] = (
            t.get("approved_quantity"), t.get("piece_rate"), t.get("unit") or "")
        if paid is not None and g["line_id"] in paid:
            g["cost"] = round(float(paid[g["line_id"]] or 0), 2)
        else:
            g["cost"] = round(float(t.get("amount") or 0), 2)
            g["akord_blocked"] = t.get("blocked")


def _batch_profile(row: Optional[dict], current: dict, group: List[dict]) -> dict:
    """Р158: the profile one worker-day batch is costed with —
    * not in a pay run: today's profile with the rates stored at the day's approval
      (``day_snapshot``); a line approved before Р158 has none → today's profile (ОП-2 debt);
    * in a run written with ``rate_basis`` R158: the rates the run recorded for these lines;
    * in a run written before: its frozen rates (``frozen_profile``), as before."""
    if row is None:
        return with_rates(current, day_snapshot(group))
    if row.get("rate_basis") == RATE_BASIS:
        ids = {g["line_id"] for g in group}
        p = next((with_rates(current, part.get("rates"), force=True) for part in row.get("rate_parts") or []
                  if ids & set(part.get("line_ids") or [])), None) or with_rates(current, day_snapshot(group))
        if pay_type_of(p) not in ("Hourly", "Daily", AKORD):
            # the salary rules the row was paid by, exactly as frozen_profile reads them
            p[LEGACY_DAY_RULE] = row.get("salary_rule") != SALARY_RULE
            p[ROUNDED_DAY_RATE] = row.get("rate_rule") != RATE_RULE
        return p
    return frozen_profile(row, current)


def _cost(lines: List[dict], profiles: Dict[str, dict], runs: Dict[tuple, dict],
          akord: Optional[Dict[str, dict]] = None,
          foreign_roundup: Optional[Dict[str, float]] = None) -> None:
    akord = akord or {}
    # normal / overtime per worker-day over every line of the day (frozen at approval)
    split = [dict(ln, id=ln["line_id"]) for ln in lines]
    enrich_hours_batch(split)
    for ln, s in zip(lines, split):
        ln["normal_hours"], ln["overtime_hours"] = s["normal_hours"], s["overtime_hours"]
    for ln in lines:   # FIX-PAY-03 (B): the akord terms of every line, for the pay run
        t = akord.get(ln["line_id"]) or {}
        ln["akord_amount"], ln["akord_blocked"] = round(float(t.get("amount") or 0), 2), t.get("blocked")

    groups = defaultdict(list)
    for ln in lines:
        if ln["state"] == STATE_REPORTED:
            continue
        batch = ln["pay_run_id"] if ln["state"] in (STATE_BATCHED, STATE_PAID) else None
        groups[(ln["worker_id"], ln["date"], batch)].append(ln)

    # FIX-PAY-03 (A): the day rate once per worker × day — the batches of a day in the order
    # they were paid (the runs by creation, the unpaid lines last); each batch costs what its
    # run paid (``day_rate_dates`` on the row; a row without it, written before, paid its
    # own full day), the unpaid lines only what they add to the day.
    days = defaultdict(list)
    for (wid, d, batch) in groups:
        days[(wid, d)].append(batch)
    for (wid, d), batches in days.items():
        locked = sorted((b for b in batches if b),
                        key=lambda b: ((runs.get((b, wid)) or {}).get("_run_created_at") or "", b))
        prior_h, claimed = 0.0, False
        day_total, day_lines = 0.0, []    # the day amount of the day-rate types, re-split below
        for batch in locked + ([None] if None in batches else []):
            group = sorted(groups[(wid, d, batch)], key=lambda x: (x["created_at"], x["line_id"]))
            current = profiles.get(wid, {})
            row = runs.get((batch, wid)) if batch else None
            prof = _batch_profile(row, current, groups[(wid, d, batch)])   # Р158
            hours = sum(g["hours"] for g in group)
            if pay_type_of(prof) == AKORD:
                _akord_cost(group, row, prof, akord)
            else:
                # Р108: the approved-coefficient premium — for a paid / batched batch only when
                # its run paid by that rule (``overtime_rule``): what was paid stays what was paid
                ot = overtime_of(group) if (row is None or row.get("overtime_rule") == OT_RULE) else None
                fixed = (row or {}).get("salary_line_amounts") if (
                    monthly_by_hours(prof) or pay_type_of(prof) == "Hourly") \
                    and (row or {}).get("rate_rule") == RATE_RULE else None   # AUDIT-2 B1: Hourly too
                if fixed is not None and all(g["line_id"] in fixed for g in group):
                    # FIX-PAY-06 / Р113: the exact-rate run's earned amount, as it split it
                    for g in group:
                        g["cost"] = round(float(fixed[g["line_id"]] or 0), 2)
                    total = None
                elif additive(prof):   # Hourly; Р110 Monthly: per hour, additive
                    total = day_cost(prof, hours, ot)
                elif row is not None and "day_rate_dates" in row:
                    total = day_cost(prof, hours, ot) if d in (row.get("day_rate_dates") or []) \
                        else _increment(prof, prior_h, hours, ot)
                elif row is not None or not claimed:
                    total = day_cost(prof, hours, ot)
                else:
                    total = _increment(prof, prior_h, hours, ot)
                if total is not None:
                    _split(total, group)
                if total is not None and not additive(prof):
                    day_total += total
                    day_lines += group
            for g in group:
                g["cost_basis"] = "pay_run_frozen" if row else "profile"
                g["pay_run_number"] = (row or {}).get("_run_number")
            prior_h, claimed = prior_h + hours, True
        if len(locked) + (None in batches) > 1 and day_lines:
            # FIX-PAY-03 (A): ONE day amount (what the runs paid + what the unpaid lines add),
            # split over ALL the day's lines / projects by hours — project cost by hours.
            _split(round(day_total, 2), sorted(day_lines, key=lambda x: (x["created_at"], x["line_id"])))

    # Р102 forecast: what a reported line would ADD to its worker's day
    reported = defaultdict(list)
    for ln in lines:
        if ln["state"] == STATE_REPORTED:
            reported[(ln["worker_id"], ln["date"])].append(ln)
    for (wid, d), group in reported.items():
        prof = profiles.get(wid, {})
        group = sorted(group, key=lambda x: (x["created_at"], x["line_id"]))
        if pay_type_of(prof) == AKORD:
            _akord_cost(group, None, prof, akord)
        else:
            if additive(prof):   # Hourly / Р110 Monthly: over the unpaid lines of the day
                held = groups.get((wid, d, None)) or []
            else:                               # FIX-PAY-03: over every approved line of the day
                held = [g for b in days.get((wid, d), []) for g in groups[(wid, d, b)]]
            base = sum(g["hours"] for g in held)
            base_cost = day_cost(prof, base, overtime_of(held)) if held else 0.0
            inc = day_cost(prof, base + sum(g["hours"] for g in group),
                           overtime_of(held) + overtime_of(group)) - base_cost
            _split(round(inc, 2), group)
        for g in group:
            g["cost_basis"] = "forecast"
            g["pay_run_number"] = None

    for ln in lines:
        h = ln["hours"]
        ln["overtime_cost"] = round(ln["cost"] * ln["overtime_hours"] / h, 2) if h > 0 else 0.0

    # FIX-PAY-06 / Р115: the month-end round-up („закръгляне") of a batched / paid run is labor
    # cost — its row split it over the run's lines (``roundup_line_amounts``); added on top of
    # the earned cost (not overtime), so the labor cost of the lines == what was paid.
    for ln in lines:
        if ln["state"] not in (STATE_BATCHED, STATE_PAID) or not ln.get("pay_run_id"):
            continue
        extra = ((runs.get((ln["pay_run_id"], ln["worker_id"])) or {}).get("roundup_line_amounts")
                 or {}).get(ln["line_id"])
        if extra:
            ln["roundup_cost"] = round(float(extra), 2)
            ln["cost"] = round(ln["cost"] + ln["roundup_cost"], 2)
    # AUDIT-2 m4 / m5: the round-up of a month-closing row WITHOUT lines of its own (the worker
    # had no lines in that week) is split over the lines that left the remainder — labor cost
    # of those lines, so P&L == what was paid.
    for ln in lines:
        extra = (foreign_roundup or {}).get(ln["line_id"])
        if extra and ln["state"] in (STATE_BATCHED, STATE_PAID):
            ln["roundup_cost"] = round(float(ln.get("roundup_cost") or 0) + float(extra), 2)
            ln["cost"] = round(ln["cost"] + float(extra), 2)


ROUNDUP_COUNTED = ("confirmed", "paying", "paid", "payment_failed")   # the run holds its money


async def foreign_roundups(tenant: TenantData, org_id: str, lines: List[dict]) -> Dict[str, float]:
    """AUDIT-2 m4 / m5: {line id: round-up} written by month-closing rows of OTHER pay runs
    (``roundup_line_ids`` / ``roundup_line_amounts`` of a row without lines of its own)."""
    ids = sorted({ln["line_id"] for ln in lines if ln.get("state") in (STATE_BATCHED, STATE_PAID)})
    if not ids:
        return {}
    _base = {"org_id": org_id, "status": {"$in": list(ROUNDUP_COUNTED)}}
    runs = await org_batch.find_many(
        tenant, "pay_runs", {**_base, "employee_rows.roundup_line_ids": {"$in": ids}},
        {"_id": 0, "id": 1, "employee_rows": 1},
        base=_base, path="employee_rows.roundup_line_ids", values=ids)
    wanted, out = set(ids), {}
    own = {ln["line_id"]: ln.get("pay_run_id") for ln in lines}
    for run in runs:
        for row in run.get("employee_rows") or []:
            if row.get("row_status") == "reopened" or not row.get("roundup_line_ids"):
                continue
            for lid, amount in (row.get("roundup_line_amounts") or {}).items():
                if lid in wanted and own.get(lid) != run["id"]:   # own run: counted above
                    out[lid] = round(out.get(lid, 0.0) + float(amount or 0), 2)
    return out


async def pay_run_lines(org_id: str, date_from: str, date_to: str, *, worker_id: Optional[str] = None,
                        include_locked: bool = False, fetch=None) -> List[dict]:
    """The approved lines a pay run reads — the SAME read and split as every report, in the
    shape the pay run code uses (``id, worker_id, date, project_id, hours, normal_hours,
    overtime_hours, status, payroll_status, payroll_batch_id, notes``) plus ``cost`` /
    ``pay_run_id``. Without ``include_locked`` only lines not batched / paid (the selection)."""
    lines = await labor_lines(org_id, worker_id=worker_id, date_from=date_from, date_to=date_to,
                              include_reported=False, fetch=fetch)
    if not include_locked:
        lines = [ln for ln in lines if ln["state"] == STATE_APPROVED]
    return [dict(ln, id=ln["line_id"], smr_type=ln["activity"]) for ln in lines]


async def clock_sessions(org_id: str, *, project_id: Optional[str] = None,
                         activity: Optional[str] = None, worker_id: Optional[str] = None,
                         started_from: Optional[str] = None, started_before: Optional[str] = None
                         ) -> List[dict]:
    """Old clock records (Р101) — ended ``work_sessions`` NOT written by an approval, with
    their stored cost (today's behaviour). Never merged into the line totals."""
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    q: Dict[str, Any] = {"org_id": org_id, "ended_at": {"$ne": None},
                         "source_method": {"$ne": APPROVED_SESSION}}
    if project_id:
        q["site_id"] = project_id
    if worker_id:
        q["worker_id"] = worker_id
    if started_from or started_before:
        q["started_at"] = {}
        if started_from:
            q["started_at"]["$gte"] = started_from
        if started_before:
            q["started_at"]["$lt"] = started_before
    if project_id and not (worker_id or started_from or started_before):
        base = {k: v for k, v in q.items() if k != "site_id"}       # fix-r4: org batch
        rows = await org_batch.find_eq(tenant, "work_sessions", q, {"_id": 0}, base=base,
                                       path="site_id", value=project_id)
    else:
        rows = await tenant.work_sessions.find(q, {"_id": 0}).to_list(None)   # AUDIT-2 M3: no silent cap
    if activity is not None:
        key = norm_activity(activity)
        rows = [s for s in rows if norm_activity(s.get("smr_type_id")) == key]
    return [{"session_id": s.get("id"), "label": CLOCK_LABEL, "worker_id": s.get("worker_id"),
             "worker_name": s.get("worker_name") or "", "date": (s.get("started_at") or "")[:10],
             "project_id": s.get("site_id"), "activity": s.get("smr_type_id") or "",
             "activity_key": norm_activity(s.get("smr_type_id")),
             "source_method": s.get("source_method"), "is_flagged": bool(s.get("is_flagged")),
             "is_overtime": bool(s.get("is_overtime")),
             "hours": float(s.get("duration_hours") or 0), "cost": float(s.get("labor_cost") or 0),
             "hourly_rate_at_date": s.get("hourly_rate_at_date") or 0} for s in rows]


# ═══════════════════════════════════════════════════════════════════ totals
def _empty() -> dict:
    return {"hours": 0.0, "cost": 0.0, "lines": 0}


def summarize(lines: List[dict], clock: Optional[List[dict]] = None) -> dict:
    """Totals of a read. ``hours / cost / normal_hours / overtime_hours / overtime_cost`` are
    the APPROVED lines (approved_unpaid + batched + paid); ``by_state`` adds the reported
    forecast; ``clock`` is the old clock component, NOT inside the line totals."""
    by_state = {s: _empty() for s in ALL_STATES}
    tot = {"hours": 0.0, "cost": 0.0, "normal_hours": 0.0, "overtime_hours": 0.0, "overtime_cost": 0.0}
    down = _empty()
    down.update(unpaid_cost=0.0, paid_cost=0.0)
    for ln in lines:
        b = by_state[ln["state"]]
        b["hours"] += ln["hours"]
        b["cost"] += ln["cost"]
        b["lines"] += 1
        if ln["state"] in COST_STATES:
            tot["hours"] += ln["hours"]
            tot["cost"] += ln["cost"]
            if ln.get("cost_type") == COST_DOWNTIME:
                # PR 4 / Р151 (FLOW-019): downtime is its own cost type, not normal time
                down["hours"] += ln["hours"]
                down["cost"] += ln["cost"]
                down["lines"] += 1
                down["paid_cost" if ln["state"] == STATE_PAID else "unpaid_cost"] += ln["cost"]
                continue
            tot["normal_hours"] += ln["normal_hours"]
            tot["overtime_hours"] += ln["overtime_hours"]
            tot["overtime_cost"] += ln["overtime_cost"]
    for b in by_state.values():
        b["hours"], b["cost"] = round(b["hours"], 2), round(b["cost"], 2)
    out = {k: round(v, 2) for k, v in tot.items()}
    out["downtime"] = dict({k: round(v, 2) if isinstance(v, float) else v for k, v in down.items()},
                           label=DOWNTIME_LABEL)
    out["by_state"] = by_state
    out["unpaid_cost"] = round(by_state[STATE_APPROVED]["cost"] + by_state[STATE_BATCHED]["cost"], 2)
    out["paid_cost"] = by_state[STATE_PAID]["cost"]
    out["forecast_cost"] = by_state[STATE_REPORTED]["cost"]
    c = clock or []
    out["clock"] = {"label": CLOCK_LABEL, "sessions": len(c),
                    "hours": round(sum(s["hours"] for s in c), 2),
                    "cost": round(sum(s["cost"] for s in c), 2),
                    "overtime_cost": round(sum(s["cost"] for s in c if s["is_overtime"]), 2)}
    return out


def group_by(lines: List[dict], key: str) -> Dict[Any, dict]:
    """Per project / activity_key / worker_id / date summaries of a read."""
    groups = defaultdict(list)
    for ln in lines:
        groups[ln.get(key)].append(ln)
    return {k: summarize(v) for k, v in groups.items()}


async def project_labor(org_id: str, project_id: str, *, include_clock: bool = True,
                        date_from: Optional[str] = None, date_to: Optional[str] = None) -> dict:
    """The read every project report uses: lines + clock component + totals."""
    lines = await labor_lines(org_id, project_id=project_id, date_from=date_from, date_to=date_to)
    clock = []
    if include_clock:
        clock = await clock_sessions(
            org_id, project_id=project_id,
            started_from=("%sT00:00:00" % date_from) if date_from else None,
            started_before=("%sT23:59:59.999" % date_to) if date_to else None)
    return {"project_id": project_id, "lines": lines, "clock": clock, "totals": summarize(lines, clock)}


# ═══════════════════════════════════════════════════════════════════ step 3b helpers
def counted(totals: dict) -> dict:
    """What a screen that used to sum EVERY ended work session now counts: the approved lines
    + the old clock component (Р101: kept, visibly, until ОП-2) — never the approval sessions
    (they are the same approved lines). ``{"hours", "cost"}``."""
    return {"hours": round(totals["hours"] + totals["clock"]["hours"], 2),
            "cost": round(totals["cost"] + totals["clock"]["cost"], 2)}


def components(totals: dict) -> dict:
    """The visible split of a labor figure (the P&L ``labor_components`` shape, short)."""
    return {"approved_lines": {"hours": totals["hours"], "cost": totals["cost"],
                               "unpaid_cost": totals["unpaid_cost"],
                               "paid_cost": totals["paid_cost"]},
            "clock_legacy": totals["clock"],
            "downtime": totals.get("downtime"),           # PR 4 / Р151: part of approved_lines
            "forecast_cost": totals["forecast_cost"],     # reported, not approved — not counted
            "source": "labor_cost_reader"}


async def line_by_id(org_id: str, line_id: str) -> Optional[dict]:
    """One labor line (any of the four states) by its id — flat ``<report id>`` or old format
    ``<report>_<entry>`` — costed like every report (the worker's whole day)."""
    if not line_id:
        return None
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    doc = await tenant.employee_daily_reports.find_one({"org_id": org_id, "id": line_id}, {"_id": 0})
    if doc is None and "_" in line_id:
        doc = await tenant.employee_daily_reports.find_one(
            {"org_id": org_id, "id": line_id.rsplit("_", 1)[0]}, {"_id": 0})
    if doc is None:
        return None
    wid = doc.get("worker_id") or doc.get("employee_id")
    day = doc.get("date") or doc.get("report_date")
    if not wid or not day:
        return None
    for ln in await labor_lines(org_id, worker_id=wid, date_from=day, date_to=day):
        if ln["line_id"] == line_id:
            return ln
    return None


async def package_labor(org_id: str, project_id: str, packages: List[dict]) -> dict:
    """The approved labor lines of a project attributed to its execution packages: the line's
    own ``smr_id`` (the package chosen in the report), else its activity when exactly one
    package of the project has that activity name. ``labor_entries`` ("ръчни редове") are NOT
    a source (Р96). ``{"by_package": {pkg_id: [lines]}, "unmapped": [lines], "lines": [...]}``
    — approved lines only (cost states)."""
    lines = await labor_lines(org_id, project_id=project_id, include_reported=False)
    ids = {p.get("id") for p in packages if p.get("id")}
    names = defaultdict(list)
    for p in packages:
        names[norm_activity(p.get("activity_name"))].append(p.get("id"))
    by_pkg: Dict[str, List[dict]] = defaultdict(list)
    unmapped = []
    for ln in lines:
        pid = ln.get("smr_id") if ln.get("smr_id") in ids else None
        if pid is None and len(names.get(ln["activity_key"], [])) == 1:
            pid = names[ln["activity_key"]][0]
        (by_pkg[pid] if pid else unmapped).append(ln)
    return {"by_package": dict(by_pkg), "unmapped": unmapped, "lines": lines}


async def manual_entries(org_id: str, *, project_id: Optional[str] = None,
                         package_id: Optional[str] = None) -> dict:
    """``labor_entries`` ("ръчни редове", no screen) — NOT labor cost (Р96). Shown only, as
    ``manual_entries_not_counted``, where a screen counted them before (read-only, for the
    ОП-2 check). Net of reversals (a reversal row cancels the row it reverses)."""
    tenant = TenantData.for_resolved_org(_appdb.db, org_id)
    q: Dict[str, Any] = {"org_id": org_id}
    if project_id:
        q["project_id"] = project_id
    if package_id:
        q["execution_package_id"] = package_id
    rows = await tenant.labor_entries.find(q, {"_id": 0, "hours": 1, "labor_cost": 1, "date": 1,
                                               "execution_package_id": 1}).to_list(None)   # AUDIT-2 M3
    return {"counted": False, "entries": len(rows),
            "hours": round(sum(float(r.get("hours") or 0) for r in rows), 2),
            "cost": round(sum(float(r.get("labor_cost") or 0) for r in rows), 2),
            "rows": rows}
