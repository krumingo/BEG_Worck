"""
Routes — Pay Runs (Payroll settlement with multi-pay-type earned engine + payment slips).
Formula: remaining = earned + bonuses - deductions + carry_in - previously_paid - paid_now
FIX-PAY-05 / Р113: paid_now in whole euros, at most that due amount rounded down; the remaining
cents are the worker's remainder (carry_in of his next pay run).
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from typing import Annotated, Dict, Optional, List
from datetime import datetime, timezone, timedelta
from pydantic import BaseModel, BeforeValidator, Field, ValidationInfo
import math
import uuid

from fastapi.responses import JSONResponse
from pymongo import ReturnDocument

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import require_finance_read
from app.services import payment_core, salary_payout
from app.services.payroll_sync import sync_on_confirm, sync_on_paid, sync_on_reopen
from app.services.slip_payment_state import effective_slip, effective_slip_one, effective_slips, slip_status_clause
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

router = APIRouter(tags=["Pay Runs"])


# ── Payroll package / payment safety helpers ─────────────────────────

def _money_float(value, default: float = 0.0) -> float:
    """Return a safe money float for optional DB/request values."""
    if value is None:
        return default
    try:
        if isinstance(value, str) and value.strip() == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _employee_name(row: dict) -> str:
    name = f"{row.get('first_name', '')} {row.get('last_name', '')}".strip()
    return name or row.get("employee_name") or row.get("name") or ""


# ── FIX-PAY-05 / Р113: wages in whole euros, the cents carried ──────
# Krum 28.11.2026: „Заплатите на работниците гледам винаги да са закръглени да няма стотинки"
# and „Плащаме на седмица така че на точни суми и най накрая остатък е най добре".
# Earned stays exact (Р110). A pay run proposes / allows at most (earned + bonuses −
# deductions + carry_in) rounded DOWN to a whole euro; what is left is the worker's
# remainder, carried into the next pay run. Not a second ledger: the remainder is derived
# from the pay run rows themselves (earned vs paid), see _carry_in. The money still leaves
# only through the salary Outflow of mark-paid (FLOW-006). Rows written before this rule
# (no payout_rule) carry nothing.
PAYOUT_RULE = "R113"

# ── FIX-PAY-06 / Р115: the month closes with remainder 0, rounded UP for the worker ──
# Krum 28.11.2026: „Закръгля се нагоре". In the pay run whose period ends on the last day of a
# calendar month (and starts in that month), the worker's sub-euro remainder is rounded UP to a
# whole euro: payable_now = the due amount rounded UP. When that is paid, the difference is the
# row's visible line „закръгляне" (``roundup_amount``) — labor cost, split over the run's lines
# (``roundup_line_amounts``, read by labor_cost_reader) — and the remainder carried out is 0, so
# the next month starts at 0.
# FIX-PAY-07 / Р116 (Krum 28.11.2026, „В тази седмица, цялата"): the month-closing run is the
# one whose period CONTAINS the last day of a calendar month — also a week across the month end
# (e.g. 29.11–05.12). It rounds UP the whole due amount (the whole week's earned + the carried
# remainder) in one payment, without splitting the week; a period containing two month ends
# still rounds up once (one row, one „закръгляне" under 1 €).
# Still one cash movement: the salary Outflow of mark-paid (FLOW-006) pays paid_now_amount.
ROUNDUP_RULE = "R115"
ROUNDUP_TITLE = "закръгляне"


def euros_up(amount) -> int:
    """``amount`` (euros, cents precision) rounded UP to a whole euro; never below 0."""
    cents = int(round(_money_float(amount) * 100))
    return max(-(-cents // 100), 0)


def closes_month(period_start: str, period_end: str) -> bool:
    """Р115 + Р116: does this pay run period contain the last day of a calendar month?
    True for a period ending on a month end (FIX-PAY-06) and for one crossing a month end
    (29.11–05.12, FIX-PAY-07): a period that starts in one month and ends in a later one
    contains the start month's last day."""
    try:
        start = datetime.strptime(period_start, "%Y-%m-%d")
        end = datetime.strptime(period_end, "%Y-%m-%d")
    except (TypeError, ValueError):
        return False
    if start > end:
        return False
    return ((start.year, start.month) != (end.year, end.month)
            or (end + timedelta(days=1)).month != end.month)


def _roundup_fields(row: dict, due: float, paid_now: float) -> dict:
    """Р115: the round-up line of a month-end row — paid_now above the due amount (at most the
    due rounded UP, see _validate_no_overpayment) is the „закръгляне", split over the row's
    lines by hours. Not a month-end row, or nothing above the due amount → no line."""
    if not row.get("month_end_roundup"):
        return {}
    out = {"roundup_rule": ROUNDUP_RULE, "roundup_amount": 0.0, "roundup_line_amounts": {}}
    extra = round(paid_now - due, 2)
    if paid_now > 0 and 0 < extra < 1:
        weights = [(ln["report_id"], ln.get("hours") or 0) for ln in _build_report_lines(row)
                   if ln.get("report_id")]
        foreign = not weights and bool(row.get("roundup_source_lines"))
        if foreign:
            # AUDIT-2 m4 / m5: no lines of its own — over the lines that left the remainder
            # (labor_cost_reader.foreign_roundups adds it to their cost)
            weights = [(lid, h) for lid, h in row["roundup_source_lines"]]
        out.update(roundup_amount=extra, roundup_line_amounts=allocate(extra, weights))
        if foreign:
            out["roundup_line_ids"] = sorted(out["roundup_line_amounts"])
    return out


def whole_euros(amount) -> int:
    """``amount`` (euros, cents precision) rounded DOWN to a whole euro; never below 0."""
    cents = int(round(_money_float(amount) * 100))
    return max(cents // 100, 0)


def row_carry_out(row: dict) -> float:
    """What one R113 row left unpaid of its OWN money (earned + bonuses − deductions −
    previously paid − paid now) — its carry_in excluded, so carries are never counted twice."""
    return round(_money_float(row.get("earned_amount")) + _money_float(row.get("bonuses_amount"))
                 - _money_float(row.get("deductions_amount")) - _money_float(row.get("previously_paid"))
                 + _money_float(row.get("roundup_amount"))           # FIX-PAY-06 / Р115
                 - _money_float(row.get("paid_now_amount")), 2)


async def _carry_in(tenant: TenantData, org_id: str, worker_ids) -> dict:
    """{worker_id: remainder carried in} = Σ row_carry_out over the worker's R113 rows of
    PAID pay runs whose payment locked their lines (paid_now > 0; a row paying 0 locks
    nothing — its lines come back in the next run, so its money is not carried twice)
    − Σ carry_in of his rows in CONFIRMED, not yet paid runs (AUDIT-2 B2: that remainder is
    already written into them and is paid with them — never a second time).
    Derived from the pay run records only; a run is paid once (R0-06), so a repeated
    mark-paid cannot add a remainder twice. Order-independent: Σ paid + carry = Σ earned."""
    ids = [w for w in set(worker_ids or []) if w]
    if not ids:
        return {}
    runs = await tenant.pay_runs.find(
        {"org_id": org_id, "status": {"$in": ["paid", *CARRY_RESERVED]},
         "employee_rows": {"$elemMatch": {"employee_id": {"$in": ids}, "payout_rule": PAYOUT_RULE}}},
        {"_id": 0, "id": 1, "status": 1, "employee_rows": 1}).to_list(None)
    out = {}
    for run in runs:
        for row in run.get("employee_rows") or []:
            eid = row.get("employee_id")
            if (eid not in ids or row.get("payout_rule") != PAYOUT_RULE
                    or _money_float(row.get("paid_now_amount")) <= 0):
                continue
            if run.get("status") == "paid":
                out[eid] = round(out.get(eid, 0.0) + row_carry_out(row), 2)
            elif row.get("row_status") != "reopened":
                # AUDIT-2 B2 (Р113 „остатъкът се прибавя към следващото плащане" — once): the
                # remainder this confirmed, not yet paid run already took in is reserved by it;
                # the next run does not take it again. Its own remainder carries once it is paid.
                out[eid] = round(out.get(eid, 0.0) - _money_float(row.get("carry_in")), 2)
    return out


# AUDIT-2 B2: the run statuses whose rows hold their lines and their carried-in remainder
# (confirmed, or a payment started that is not completed). Draft / reopened rows reserve nothing:
# their carry_in is recomputed when they are confirmed (PATCH regenerates the preview).
CARRY_RESERVED = ("confirmed", "paying", "payment_failed")


async def _roundup_sources(tenant: TenantData, org_id: str, worker_ids) -> dict:
    """AUDIT-2 m4 / m5: {worker_id: [(line id, hours)]} — the lines of the worker's latest PAID
    R113 row that paid something and holds lines: where his carried remainder came from. A
    month-closing row without lines of its own splits its round-up („закръгляне") over these,
    so the round-up enters the labor cost of real lines (P&L == paid)."""
    ids = [w for w in set(worker_ids or []) if w]
    if not ids:
        return {}
    runs = await tenant.pay_runs.find(
        {"org_id": org_id, "status": "paid",
         "employee_rows": {"$elemMatch": {"employee_id": {"$in": ids}, "payout_rule": PAYOUT_RULE}}},
        {"_id": 0, "id": 1, "created_at": 1, "employee_rows": 1}).to_list(None)
    runs.sort(key=lambda r: (str(r.get("created_at") or ""), r.get("id") or ""))
    out = {}
    for run in runs:                                  # the latest run wins
        for row in run.get("employee_rows") or []:
            eid = row.get("employee_id")
            if eid not in ids or _money_float(row.get("paid_now_amount")) <= 0:
                continue
            src = [(ln["report_id"], ln.get("hours") or 0) for ln in _build_report_lines(row)
                   if ln.get("report_id")]
            if src:
                out[eid] = src
    return out


def _validate_no_overpayment(row_or_rows):
    """
    Validate paid_now_amount against the remaining payable amount.

    Business rule:
    paid_now_amount <= earned_amount + bonuses_amount - deductions_amount - previously_paid + 0.01
    If old/stale data already makes remaining_before_payment negative, no positive payment is allowed.
    """
    if isinstance(row_or_rows, list):
        return [_validate_no_overpayment(row) for row in row_or_rows]

    row = row_or_rows or {}
    employee_id = row.get("employee_id", "")
    employee_name = _employee_name(row)

    earned = _money_float(row.get("earned_amount"))
    bonuses = _money_float(row.get("bonuses_amount"))
    deductions = _money_float(row.get("deductions_amount"))
    previously_paid = _money_float(row.get("previously_paid"))
    carry_in = _money_float(row.get("carry_in"))   # FIX-PAY-05 / Р113
    paid_now = round(_money_float(row.get("paid_now_amount")), 2)

    # R0-05-C01 (F-01): NaN/±Infinity compare False with everything, so the checks below
    # would let them through into the totals. Refuse them before any arithmetic.
    for field, value in (("earned_amount", earned), ("bonuses_amount", bonuses),
                         ("deductions_amount", deductions), ("previously_paid", previously_paid),
                         ("carry_in", carry_in), ("paid_now_amount", paid_now)):
        if not math.isfinite(value):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid money value: employee_id={employee_id}; {field} must be a finite number",
            )

    gross_payable = round(earned + bonuses - deductions, 2)
    remaining_before_payment = round(gross_payable + carry_in - previously_paid, 2)

    def _raise(reason: str) -> None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Overpayment is not allowed. "
                f"employee_id={employee_id}; "
                f"employee_name={employee_name}; "
                f"paid_now_amount={paid_now:.2f}; "
                f"remaining_before_payment={remaining_before_payment:.2f}; "
                f"reason={reason}"
            ),
        )

    if paid_now < 0:
        _raise("paid_now_amount cannot be negative")

    if remaining_before_payment < -0.01 and paid_now > 0:
        _raise("remaining_before_payment is already negative from existing data")

    if row.get("payout_rule") == PAYOUT_RULE:
        # FIX-PAY-05 / Р113: whole euros only, at most the due amount rounded DOWN —
        # the cents stay as the worker's remainder for the next pay run.
        if paid_now != math.floor(paid_now):
            _raise("Р113: заплатата се плаща в цели евро, без стотинки")
        if row.get("month_end_roundup"):
            # FIX-PAY-06 / Р115: the month-end run may round the remainder UP (for the worker)
            if paid_now > euros_up(remaining_before_payment):
                _raise("paid_now_amount exceeds the due amount rounded up to whole euros (Р115)")
        elif paid_now > whole_euros(remaining_before_payment):
            _raise("paid_now_amount exceeds the due amount rounded down to whole euros (Р113)")
    elif round(paid_now - remaining_before_payment, 2) > 0.01:
        _raise("paid_now_amount exceeds remaining_before_payment")

    return {
        "employee_id": employee_id,
        "employee_name": employee_name,
        "gross_payable": gross_payable,
        "remaining_before_payment": remaining_before_payment,
        "paid_now_amount": paid_now,
    }


def _build_report_lines(employee_row: dict) -> list:
    """Freeze concrete report atoms from employee_row.day_cells into slip.report_lines[]."""
    if not employee_row:
        return []

    lines = []
    seen = set()
    day_cells = employee_row.get("day_cells") or []
    if not isinstance(day_cells, list):
        return []

    for day_index, cell in enumerate(day_cells):
        if not isinstance(cell, dict):
            continue
        cell_date = cell.get("date") or cell.get("day") or ""

        reports = cell.get("reports") or []
        if isinstance(reports, list):
            for report in reports:
                if not isinstance(report, dict):
                    continue
                report_id = report.get("report_id") or report.get("id")
                if not report_id or report_id in seen:
                    continue
                seen.add(report_id)
                value = _money_float(report.get("value"), None)
                amount = _money_float(report.get("amount"), value if value is not None else 0.0)
                line = {
                    "report_id": report_id,
                    "date": report.get("date") or cell_date,
                    "project_id": report.get("project_id", ""),
                    "project_name": report.get("project_name", ""),
                    "hours": round(_money_float(report.get("hours")), 2),
                    "value": round(value if value is not None else amount, 2),
                    "amount": round(amount, 2),
                    "report_status": report.get("report_status") or report.get("status") or "",
                    "payroll_status": report.get("payroll_status") or "none",
                    "payroll_source": report.get("payroll_source") or "",
                    "payroll_batch_id": report.get("payroll_batch_id") or "",
                    "source": "day_cells.reports",
                    "day_cell_index": day_index,
                }
                lines.append(line)

        report_ids = cell.get("report_ids") or []
        if isinstance(report_ids, list):
            for report_id in report_ids:
                if not report_id or report_id in seen:
                    continue
                seen.add(report_id)
                lines.append({
                    "report_id": report_id,
                    "date": cell_date,
                    "project_id": "",
                    "project_name": "",
                    "hours": 0,
                    "value": 0,
                    "amount": 0,
                    "report_status": "",
                    "payroll_status": "",
                    "payroll_source": "",
                    "payroll_batch_id": "",
                    "source": "day_cells.report_ids",
                    "day_cell_index": day_index,
                })

    return lines


# ── Earned Calculation Engine ──────────────────────────────────────

# LAB-R96 step 3 (Р100 "една формула"): the formula lives in labor_cost_reader so P&L,
# „Приходи/разходи", activity budgets and this pay run compute through ONE function.
from app.services.labor_cost_reader import calc_earned, pay_run_lines  # noqa: E402,F401
from app.services.labor_cost_reader import (  # noqa: E402  (FIX-PAY-03)
    AKORD, STATE_APPROVED, STATE_BATCHED, STATE_PAID, allocate, pay_type_of, run_earned)
from app.services.labor_cost_reader import COST_LABOR, downtime_split  # noqa: E402  (PR 4 / Р151)

# FIX-PAY-03: what a pay run row records so the reader costs its lines as it paid them.
FIX_PAY_03_ROW_FIELDS = ("day_rate_dates", "already_paid_dates", "akord_line_amounts", "blocked_lines",
                         "overtime_rule", "overtime_premium", "salary_rule",
                         # FIX-PAY-06 / Р113: the exact rate and its split over the lines
                         "rate_rule", "frozen_monthly_salary", "frozen_working_days",
                         "salary_line_amounts",
                         # PR 4 / Р151 (FLOW-019): the downtime part of the row, frozen
                         "downtime_hours", "downtime_amount", "downtime_line_ids",
                         # Р158: the rates each line was paid with (the rates of its work day)
                         "rate_basis", "rate_parts")


def _fix_pay_03_fields(e: dict, blocked: list) -> dict:
    out = {"day_rate_dates": e.get("day_rate_dates", []),
           "already_paid_dates": e.get("already_paid_dates", []),
           "blocked_lines": list(blocked),
           "overtime_rule": e.get("overtime_rule"),            # Р108
           "overtime_premium": e.get("overtime_premium", 0)}
    if "akord_line_amounts" in e:
        out["akord_line_amounts"] = e["akord_line_amounts"]
    if e.get("salary_rule"):                                # FIX-PAY-04 / Р110
        out["salary_rule"] = e["salary_rule"]
    for k in ("rate_rule", "frozen_monthly_salary", "frozen_working_days",
              "salary_line_amounts",                        # FIX-PAY-06 / Р113
              "rate_basis", "rate_parts"):                  # Р158
        if k in e:
            out[k] = e[k]
    return out


def _r113_fields(row: dict) -> dict:
    """FIX-PAY-05 / Р113: what a row written now records — the rule marker and the
    remainder it carried in (remaining_after_payment is then the remainder carried out)."""
    return {"payout_rule": PAYOUT_RULE, "carry_in": round(_money_float(row.get("carry_in")), 2)}


def _frozen_fix_pay_03(row: dict) -> dict:
    return {k: row[k] for k in FIX_PAY_03_ROW_FIELDS if k in row}
from app.services.report_normalizer import fetch_normalized_report_lines  # noqa: E402  (the report query, passed to the reader)


# ── Models ─────────────────────────────────────────────────────────

def _refuse_non_finite_money(value, info: ValidationInfo):
    """R0-05-C01 (F-01): request-side payroll money is finite-only. Raised as a 422 whose body
    does not echo the value: FastAPI's default validation response would try to JSON-encode
    the NaN/Infinity input and fail with a 500 instead of a 4xx."""
    detail = f"Invalid money value: {info.field_name} must be a finite number"
    try:
        number = float(value)
    except OverflowError:  # R0-05-C02 (F-01a): an integer too large for a float, e.g. 1e400 written out
        raise HTTPException(status_code=422, detail=detail)
    except (TypeError, ValueError):
        return value  # not a number at all: Pydantic's own float check reports it
    if not math.isfinite(number):
        raise HTTPException(status_code=422, detail=detail)
    return value


# allow_inf_nan=False stays as a second layer for any path that skips the validator above.
FiniteMoney = Annotated[float, BeforeValidator(_refuse_non_finite_money), Field(allow_inf_nan=False)]

# R0-05-C01 (F-02): technical maximum of selected_report_ids per employee per Pay Run.
# A report is one employee × project × day line; a weekly run has ≤ 7 days and even a
# monthly run (≤ 31 days) at an unusually dense 16 lines a day stays under 500. The
# preview itself reads at most 5000 lines for the whole tenant per period
# (fetch_normalized_report_lines), so 500 per employee never cuts a real selection while
# bounding the query and the size of the frozen row / slip documents.
MAX_SELECTED_REPORT_IDS = 500


class AdjustmentRow(BaseModel):
    type: str = "deduction"  # bonus | advance | loan | loan_repayment | deduction | manual_correction | rent | fine
    title: str = ""
    amount: FiniteMoney = 0
    note: str = ""
    ref_id: Optional[str] = None  # links an advance/loan deduction to a specific db.advances record
    # RC90 WP-04 (FLOW-028 §Управленски бонус): the kind of a bonus line
    bonus_kind: Optional[str] = None


# RC90 WP-04 — the adjustment lines of a pay run row (pay_runs.employee_rows[].adjustments).
ADJ_BONUS = "bonus"
ADJ_ADVANCE_TYPES = ("advance", "loan", "loan_repayment")   # reduce a db.advances balance (Р121)
ADJ_TYPES = (ADJ_BONUS, *ADJ_ADVANCE_TYPES, "deduction", "manual_correction", "rent", "fine")
BONUS_GENERAL = "general"
BONUS_KINDS = (BONUS_GENERAL, "management_bonus_fund", "management_improvement_bonus")


def _adj_error(code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=422, detail={"error_code": code, "message": message, **extra})


async def _validate_adjustments(tenant: TenantData, org_id: str, selected_rows: list) -> None:
    """RC90 WP-04 — every adjustment line of the run, before any write:
    * a known type, a finite amount ≥ 0 (a negative deduction would be a hidden bonus);
    * a bonus has a known ``bonus_kind`` (FLOW-028: MANAGEMENT_BONUS_FUND /
      MANAGEMENT_IMPROVEMENT_BONUS apart from the general bonus) and a title or note;
    * Р121: an advance / loan deduction names its advance (``ref_id``) — an OPEN advance of THIS
      worker in this tenant, and the run never deducts more than its remaining balance. Without
      it the pay was cut but the advance stayed open (the worker paid twice)."""
    per_adv: dict = {}
    for row, ovr, _ in selected_rows:
        eid = row["employee_id"]
        for a in ovr.adjustments:
            if a.type not in ADJ_TYPES:
                raise _adj_error("ADJUSTMENT_TYPE_INVALID", "Непознат вид корекция: %s" % a.type,
                                 employee_id=eid)
            if a.amount < 0:
                raise _adj_error("ADJUSTMENT_AMOUNT_NEGATIVE", "Сумата на корекцията не може да е отрицателна",
                                 employee_id=eid)
            if a.type == ADJ_BONUS:
                kind = a.bonus_kind or BONUS_GENERAL
                if kind not in BONUS_KINDS:
                    raise _adj_error("BONUS_KIND_INVALID", "Непознат вид бонус: %s" % kind, employee_id=eid)
                a.bonus_kind = kind
                if not (a.title or "").strip() and not (a.note or "").strip():
                    raise _adj_error("BONUS_REASON_REQUIRED", "Бонусът иска заглавие или бележка (за какво е)",
                                     employee_id=eid)
            elif a.type in ADJ_ADVANCE_TYPES and a.amount > 0:
                if not a.ref_id:
                    raise _adj_error("ADVANCE_REF_REQUIRED",
                                     "Удръжката за аванс/заем трябва да сочи конкретния аванс (Р121)",
                                     employee_id=eid)
                per_adv.setdefault(a.ref_id, {"employee_id": eid, "amount": 0.0})
                if per_adv[a.ref_id]["employee_id"] != eid:
                    raise _adj_error("ADVANCE_NOT_OF_EMPLOYEE", "Авансът е на друг служител", employee_id=eid)
                per_adv[a.ref_id]["amount"] = round(per_adv[a.ref_id]["amount"] + float(a.amount), 2)
    if not per_adv:
        return
    docs = {d["id"]: d for d in await tenant.advances.find(
        {"org_id": org_id, "id": {"$in": sorted(per_adv)}},
        {"_id": 0, "id": 1, "user_id": 1, "status": 1, "remaining_amount": 1}).to_list(len(per_adv) + 5)}
    for ref, want in per_adv.items():
        adv = docs.get(ref)
        if not adv or adv.get("user_id") != want["employee_id"]:
            raise _adj_error("ADVANCE_NOT_OF_EMPLOYEE", "Авансът не е намерен за този служител",
                             employee_id=want["employee_id"], ref_id=ref)
        if adv.get("status") == "Closed":
            raise _adj_error("ADVANCE_CLOSED", "Авансът вече е затворен", employee_id=want["employee_id"],
                             ref_id=ref)
        if want["amount"] > round(float(adv.get("remaining_amount") or 0), 2) + 0.005:
            raise _adj_error("ADVANCE_DEDUCTION_ABOVE_REMAINING",
                             "Удръжката е над остатъка на аванса (%.2f €)" % float(adv.get("remaining_amount") or 0),
                             employee_id=want["employee_id"], ref_id=ref)


def _adjustment_doc(a: "AdjustmentRow") -> dict:
    doc = {"type": a.type, "title": a.title, "amount": a.amount, "note": a.note, "ref_id": a.ref_id}
    if a.type == ADJ_BONUS:
        doc["bonus_kind"] = a.bonus_kind or BONUS_GENERAL
    return doc


class PayRunRowInput(BaseModel):
    employee_id: str
    paid_now_amount: FiniteMoney = 0
    adjustments: List[AdjustmentRow] = []
    notes: str = ""
    # P0-2A.2: optional list of explicit report_ids to pay for this employee.
    # If empty/missing → backend uses all unpaid approved reports for the period (old behavior).
    # If provided → backend filters to only these report_ids (precise per-report selection).
    # R0-05: every id must be an approved, not paid/batched report of THIS employee in this
    # tenant and period, else 400; earned is then computed from these reports only.
    # R0-05-C01: no duplicates and at most MAX_SELECTED_REPORT_IDS, else 400.
    selected_report_ids: List[str] = []


class PayRunCreateInput(BaseModel):
    run_type: str = "weekly"
    period_start: str
    period_end: str
    week_number: Optional[int] = None
    rows: List[PayRunRowInput] = []
    note: str = ""
    status: str = "draft"  # draft | confirmed


class PayRunReopenInput(BaseModel):
    employee_ids: List[str] = []  # empty = reopen all
    reason: str = ""


# ── R0-05 (AUD-023): selected employees / selected reports only ─────

async def _selected_pay_run_rows(tenant: TenantData, org_id: str, preview: dict, input_rows: list,
                                 fallback_report_ids: Optional[dict] = None) -> list:
    """
    Resolve the rows a Pay Run create/update may process: ONLY the employees sent in
    `input_rows` (never every employee of the preview). Validates everything before any
    write and returns [(effective_preview_row, input_row, selected_report_ids)] in preview order.

    - empty `input_rows` → 400 (empty is not "all");
    - an employee twice, or not in the preview for the period → 400;
    - `selected_report_ids` (from the input row, else `fallback_report_ids[eid]`) must all be
      eligible reports of THIS employee in THIS tenant and period, else 400; when given,
      earned / hours / days / day_cells are computed from those reports only.
    """
    if not input_rows:
        raise HTTPException(status_code=400, detail="No employees selected (rows is empty)")
    preview_map = {r["employee_id"]: r for r in preview.get("rows", [])}
    input_map = {}
    for ir in input_rows:
        eid = ir.employee_id
        if eid in input_map:
            raise HTTPException(status_code=400, detail=f"Duplicate employee_id in rows: {eid}")
        if eid not in preview_map:
            raise HTTPException(
                status_code=400,
                detail=(f"employee_id={eid} is not in the pay run preview for "
                        f"{preview.get('period_start')}..{preview.get('period_end')}"),
            )
        input_map[eid] = ir

    # R0-05-C01 (F-02): every selection is checked before ANY report query.
    picked = []
    for row in preview["rows"]:
        eid = row["employee_id"]
        ir = input_map.get(eid)
        if ir is None:
            continue
        report_ids = list(ir.selected_report_ids or (fallback_report_ids or {}).get(eid) or [])
        _check_selected_report_ids(eid, report_ids)
        picked.append((row, ir, report_ids))

    selected = []
    for row, ir, report_ids in picked:
        if report_ids:
            row = await _row_for_selected_reports(
                tenant, org_id, row, report_ids, preview["period_start"], preview["period_end"])
        selected.append((row, ir, report_ids))
    return selected


def _check_selected_report_ids(eid: str, report_ids: list) -> None:
    """R0-05-C01 (F-02): the selection is canonical and bounded BEFORE any database work, so
    the list used for earned is exactly the list that is persisted."""
    if len(report_ids) > MAX_SELECTED_REPORT_IDS:
        raise HTTPException(
            status_code=400,
            detail=(f"selected_report_ids for employee_id={eid} has {len(report_ids)} ids; "
                    f"the maximum is {MAX_SELECTED_REPORT_IDS}"),
        )
    if len(set(report_ids)) != len(report_ids):
        dupes = sorted({rid for rid in report_ids if report_ids.count(rid) > 1})
        raise HTTPException(
            status_code=400,
            detail=f"selected_report_ids for employee_id={eid} contains duplicates: {dupes}",
        )


async def _row_for_selected_reports(tenant: TenantData, org_id: str, row: dict, report_ids: list,
                                    period_start: str, period_end: str) -> dict:
    """Copy of a preview row whose earned/hours/days/day_cells cover only `report_ids`.
    Same lines and calc_earned as generate_pay_run, restricted to the selected reports."""
    eid = row["employee_id"]
    wanted = list(report_ids)  # canonical: _check_selected_report_ids ran first
    all_lines = await pay_run_lines(org_id, period_start, period_end, worker_id=eid,   # LAB-R96 step 3
                                    include_locked=True, fetch=fetch_normalized_report_lines)
    all_lines = [ln for ln in all_lines if ln.get("worker_id") == eid]
    prof = await tenant.employee_profiles.find_one({"org_id": org_id, "user_id": eid}, {"_id": 0}) or {}
    locked_hours = {}
    for ln in all_lines:   # FIX-PAY-03 (A): days whose day rate another pay run already holds
        if ln["state"] in (STATE_BATCHED, STATE_PAID):
            locked_hours[ln["date"]] = locked_hours.get(ln["date"], 0.0) + ln["hours"]
    lines = [ln for ln in all_lines if ln["state"] == STATE_APPROVED]
    if pay_type_of(prof) == AKORD:   # FIX-PAY-03 (B): a blocked akord line is never payable
        blocked = {ln["id"]: ln["akord_blocked"] for ln in lines if ln.get("akord_blocked")}
        refused = [(rid, blocked[rid]) for rid in wanted if rid in blocked]
        if refused:
            raise HTTPException(status_code=400, detail=(
                f"selected_report_ids of employee_id={eid} are not payable: "
                + "; ".join(f"{rid}: {why}" for rid, why in refused)))
    by_id = {ln["id"]: ln for ln in lines if ln.get("id")}
    missing = [rid for rid in wanted if rid not in by_id]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(f"selected_report_ids are not eligible approved reports of employee_id={eid} "
                    f"for {period_start}..{period_end}: {missing}"),
        )
    sel = [by_id[rid] for rid in wanted]

    period_days = (datetime.strptime(period_end, "%Y-%m-%d") - datetime.strptime(period_start, "%Y-%m-%d")).days + 1
    # AUDIT-2 B1: display only (the formula takes the exact hours, run_earned) — 2 decimals,
    # so 7.25 h is shown as 7.25, not 7.2
    total_hours = round(sum(ln["hours"] for ln in sel), 2)
    e = run_earned(prof, sel, period_days, locked_hours)   # FIX-PAY-03
    approved_days = e["approved_days"]
    down = downtime_split(sel, e["earned"])                # PR 4 / Р151

    keep = set(wanted)
    day_cells = []
    for dc in row.get("day_cells") or []:
        reports = [r for r in (dc.get("reports") or []) if r.get("report_id") in keep]
        if not reports:
            continue
        hours = sum(by_id[r["report_id"]]["hours"] for r in reports)
        rids = [r["report_id"] for r in reports]
        sites = []
        for r in reports:
            if r.get("project_name") and r["project_name"] not in sites:
                sites.append(r["project_name"])
        cell = dict(dc)
        cell.update({
            "hours": round(hours, 1),
            "value": round(hours * e["hourly_rate"], 2),
            "sites": sites,
            "report_ids": rids,
            "report_count": len(rids),
            "reports": reports,
            "selectable_report_ids": rids,
            "locked_report_ids": [],
            "selectable_hours": round(sum(r.get("hours", 0) for r in reports), 1),
            "selectable_value": round(sum(r.get("value", 0) for r in reports), 2),
        })
        day_cells.append(cell)

    prev_paid = row.get("previously_paid", 0)
    out = dict(row)
    out.update({
        "hourly_rate": e["hourly_rate"],
        "daily_rate": e["daily_rate"],
        "rate_type": e["rate_type"],
        "approved_days": approved_days,
        "approved_hours": total_hours,
        "normal_hours": down["normal_hours"],                 # PR 4 / Р151: without downtime
        "overtime_hours": down["overtime_hours"],
        "downtime_hours": down["downtime_hours"],
        "downtime_amount": down["downtime_amount"],
        "downtime_line_ids": down["downtime_line_ids"],
        "earned_amount": e["earned"],
        "earned_formula": e.get("formula", ""),
        "remaining_after_payment": round(e["earned"] + row.get("carry_in", 0) - prev_paid, 2),
        "payable_now": (euros_up if row.get("month_end_roundup") else whole_euros)(   # Р113 / Р115
            e["earned"] + row.get("carry_in", 0) - prev_paid),
        "sites": sorted({s for dc in day_cells for s in dc["sites"]}),
        "day_cells": day_cells,
    })
    out.pop("akord_line_amounts", None)
    out.pop("salary_line_amounts", None)   # FIX-PAY-06: recomputed for the selection below
    out.update(_fix_pay_03_fields(e, row.get("blocked_lines", [])))
    return out


# ── Generate Pay Run (preview) ─────────────────────────────────────

@router.get("/pay-runs/generate")
async def generate_pay_run(
    user: dict = Depends(get_current_user),
    period_start: str = "",
    period_end: str = "",
    review_mode: bool = False,  # P0-2A: when True, include paid/batched reports for visual calendar
):
    tenant = _tenant(user)
    # FIX-PERM-03 (R20): the Accountant READS the preview; POST /pay-runs (create) and
    # every pay-run write stay Admin/Owner (create_pay_run checks before calling this).
    if user["role"] not in ["Admin", "Owner", "Accountant"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner/Accountant")
    org_id = user["org_id"]

    if not period_start or not period_end:
        today = datetime.now(timezone.utc)
        period_end = today.strftime("%Y-%m-%d")
        period_start = (today - timedelta(days=6)).strftime("%Y-%m-%d")

    # P0-2A: In review mode, return ALL approved reports (including paid/batched)
    # for visual calendar display. In normal mode (default), keep FIX 1 behavior
    # so real pay-run creation only sees unpaid reports.
    if review_mode:
        payroll_filter_arg = None  # include all payroll statuses for review
    else:
        payroll_filter_arg = ["!paid", "!batched"]  # FIX 1 — selection mode

    # LAB-R96 step 3: the one labor read (both stored formats, one normal/overtime split).
    # FIX-PAY-03 (A): the locked (batched / paid) lines are read too — a day that already
    # holds a paid line already earned its day rate.
    all_lines = await pay_run_lines(org_id, period_start, period_end, include_locked=True,
                                    fetch=fetch_normalized_report_lines)
    lines = all_lines if payroll_filter_arg is None else [ln for ln in all_lines if ln["state"] == STATE_APPROVED]
    locked_hours = {}
    if payroll_filter_arg is not None:
        for ln in all_lines:
            if ln["state"] in (STATE_BATCHED, STATE_PAID):
                per = locked_hours.setdefault(ln["worker_id"], {})
                per[ln["date"]] = per.get(ln["date"], 0.0) + ln["hours"]

    employees = await tenant.users.find(
        {"org_id": org_id, "is_active": True},
        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "avatar_url": 1, "email": 1},
    ).to_list(None)   # AUDIT-2 M3: was 200 — the 201st worker silently left out of the pay run
    employees = [e for e in employees if not e.get("email", "").startswith("test_")]
    emp_map = {e["id"]: e for e in employees}
    emp_ids = [e["id"] for e in employees]

    profiles = await tenant.employee_profiles.find(
        {"org_id": org_id, "user_id": {"$in": emp_ids}},
        {"_id": 0},
    ).to_list(None)   # AUDIT-2 M3
    prof_map = {p["user_id"]: p for p in profiles}

    # FIX-PAY-03 (B): an unpaid akord line without an approved quantity / unit price is not
    # payable — it is shown as blocked with its reason and never enters the pay run.
    blocked_by_emp = {}
    payable = []
    for ln in lines:
        if (ln["state"] == STATE_APPROVED and ln.get("akord_blocked")
                and pay_type_of(prof_map.get(ln["worker_id"], {})) == AKORD):
            blocked_by_emp.setdefault(ln["worker_id"], []).append({
                "report_id": ln["id"], "date": ln["date"], "project_id": ln.get("project_id", ""),
                "hours": round(float(ln.get("hours") or 0), 1), "reason": ln["akord_blocked"]})
        else:
            payable.append(ln)
    lines = payable

    by_emp = {wid: [] for wid in blocked_by_emp}
    for ln in lines:
        wid = ln["worker_id"]
        if wid not in by_emp:
            by_emp[wid] = []
        by_emp[wid].append(ln)

    pids = list({ln["project_id"] for ln in lines if ln["project_id"]})
    proj_map = {}
    if pids:
        projects = await tenant.projects.find({"id": {"$in": pids}}, {"_id": 0, "id": 1, "name": 1}).to_list(200)
        proj_map = {p["id"]: p.get("name", "") for p in projects}

    # LAB-R96 step 4 (Р100 "плащането заключва реда"): "previously paid" comes from the
    # lines' OWN payment state across ALL pay runs — what was paid in the runs that hold the
    # lines shown here (none in selection mode: those lines are unpaid). The former "latest
    # pay run of the week" sum subtracted another run's payment from new, unpaid lines.
    runs_by_emp = {}
    for ln in lines:
        if ln.get("pay_run_id"):
            runs_by_emp.setdefault(ln["worker_id"], set()).add(ln["pay_run_id"])
    already_paid = {}
    held = sorted({r for ids in runs_by_emp.values() for r in ids})
    if held:
        held_runs = await tenant.pay_runs.find(
            {"org_id": org_id, "id": {"$in": held}, "status": {"$in": ["confirmed", "paid"]}},
            {"_id": 0, "id": 1, "employee_rows": 1}).to_list(len(held) + 10)
        for run in held_runs:
            for row in run.get("employee_rows", []):
                eid = row.get("employee_id", "")
                if run["id"] in runs_by_emp.get(eid, ()):
                    already_paid[eid] = already_paid.get(eid, 0) + row.get("paid_now_amount", 0)
    # Count overlapping runs for warning
    overlap_count = await tenant.pay_runs.count_documents(
        {"org_id": org_id, "status": {"$in": ["confirmed", "paid"]},
         "period_start": {"$lte": period_end}, "period_end": {"$gte": period_start}})

    period_days = (datetime.strptime(period_end, "%Y-%m-%d") - datetime.strptime(period_start, "%Y-%m-%d")).days + 1
    month_end = closes_month(period_start, period_end)       # FIX-PAY-06 / Р115
    # FIX-PAY-05 / Р113; AUDIT-2 m4: the month-closing run also lists a worker with a remainder
    # but no lines in its period — Р115 „Всеки месец започва с остатък 0" holds for him too.
    carry = await _carry_in(tenant, org_id, list(by_emp) + (emp_ids if month_end else []))
    roundup_sources = {}
    if month_end:
        # only a worker with NO line in the period (paid or not): one whose lines of this week
        # were already paid in a run for it is not the m4 case
        in_period = {ln["worker_id"] for ln in all_lines}
        idle = [w for w in emp_ids if w not in by_emp and w not in in_period and carry.get(w, 0) > 0]
        for w in idle:
            by_emp[w] = []
        roundup_sources = await _roundup_sources(tenant, org_id, idle)

    rows = []
    # Open advances per employee → surfaced so Корекции can auto-suggest the deduction
    _adv_docs = await tenant.advances.find(
        {"org_id": org_id, "status": "Open"},
        {"_id": 0, "id": 1, "user_id": 1, "type": 1, "remaining_amount": 1, "installment_amount": 1},
    ).to_list(1000)
    adv_by_user = {}
    for _a in _adv_docs:
        if (_a.get("remaining_amount") or 0) > 0 and _a.get("user_id"):
            adv_by_user.setdefault(_a["user_id"], []).append({
                "id": _a["id"],
                "type": _a.get("type", "Advance"),
                "remaining_amount": round(_a.get("remaining_amount", 0), 2),
                "installment_amount": _a.get("installment_amount"),
            })
    for wid, emp_lines in by_emp.items():
        emp = emp_map.get(wid)
        if not emp:
            continue
        prof = prof_map.get(wid, {})

        total_hours = round(sum(ln["hours"] for ln in emp_lines), 2)   # AUDIT-2 B1: display only
        # FIX-PAY-03: the day rate once per worker × day across pay runs; akord by quantity
        e = run_earned(prof, emp_lines, period_days, locked_hours.get(wid))
        # PR 4 / Р151 (FLOW-019): downtime lines are their own part, not normal / overtime time
        down = downtime_split(emp_lines, e["earned"])
        normal_hours, overtime_hours = down["normal_hours"], down["overtime_hours"]
        approved_days = e["approved_days"]
        prev_paid = round(already_paid.get(wid, 0), 2)
        carry_in = carry.get(wid, 0.0)
        remaining = round(e["earned"] + carry_in - prev_paid, 2)
        sites = list({proj_map.get(ln["project_id"], ln["project_id"]) for ln in emp_lines if ln["project_id"]})

        # Per-day breakdown
        # P0-2A: aggregate payroll_status per day so calendar cells know their status.
        # P0-2A.2: also collect reports[] — full per-report detail for click-through popup.
        # Status precedence (mixed reports in same day): paid > batched > none (highest reflects locked state).
        by_day = {}
        for ln in emp_lines:
            d = ln["date"]
            if d not in by_day:
                by_day[d] = {
                    "date": d, "hours": 0, "sites": [],
                    "report_ids": [], "report_count": 0,
                    "payroll_statuses": [], "payroll_batch_ids": [],
                    "report_statuses": [],
                    "reports": [],  # P0-2A.2: full per-report records for popup
                }
            by_day[d]["hours"] += ln["hours"]
            site_name = proj_map.get(ln["project_id"], "")
            if site_name and site_name not in by_day[d]["sites"]:
                by_day[d]["sites"].append(site_name)
            # Collect report-level info
            rid = ln.get("id", "")
            if rid:
                by_day[d]["report_ids"].append(rid)
                by_day[d]["report_count"] += 1
            ln_payroll_status = ln.get("payroll_status") or "none"
            ln_batch_id = ln.get("payroll_batch_id")
            ln_report_status = ln.get("status") or ""
            by_day[d]["payroll_statuses"].append(ln_payroll_status)
            if ln_batch_id and ln_batch_id not in by_day[d]["payroll_batch_ids"]:
                by_day[d]["payroll_batch_ids"].append(ln_batch_id)
            by_day[d]["report_statuses"].append(ln_report_status)
            # P0-2A.2: build per-report record for popup detail view.
            # selectable = approved + not paid/batched (matches FIX 1 backend filter).
            is_approved = ln_report_status.upper() == "APPROVED"
            is_locked_by_payroll = ln_payroll_status in ("paid", "batched")
            is_rejected = ln_report_status.upper() == "REJECTED"
            ln_hours = float(ln.get("hours") or 0)
            ln_value = round(ln_hours * e["hourly_rate"], 2)
            by_day[d]["reports"].append({
                "report_id": rid,
                "project_id": ln.get("project_id", ""),
                "project_name": site_name,
                "hours": round(ln_hours, 1),
                "value": ln_value,
                "report_status": ln_report_status,        # APPROVED / REJECTED / DRAFT
                "payroll_status": ln_payroll_status,      # none / batched / paid
                "payroll_batch_id": ln_batch_id,          # PR-XXXX if locked
                **({"akord_amount": ln.get("akord_amount", 0),          # FIX-PAY-03 (B)
                    "approved_quantity": ln.get("approved_quantity"),
                    "piece_rate": ln.get("piece_rate"), "unit": ln.get("unit") or ""}
                   if pay_type_of(prof) == AKORD else {}),
                "day_rate_paid_elsewhere": d in e["already_paid_dates"],   # FIX-PAY-03 (A)
                "cost_type": ln.get("cost_type") or COST_LABOR,            # PR 4 / Р151
                **({"downtime_reason": (ln.get("downtime") or {}).get("reason", "")}
                   if ln.get("downtime") else {}),
                "selectable": is_approved and not is_locked_by_payroll and not is_rejected,
                "locked_reason": (
                    f"Платен в {ln_batch_id}" if ln_payroll_status == "paid" else
                    f"В пакет {ln_batch_id}" if ln_payroll_status == "batched" else
                    "Отхвърлен" if is_rejected else
                    None
                ),
            })
        # Compute day values using rate
        day_cells = []
        for d in sorted(by_day.keys()):
            dd = by_day[d]
            day_val = round(dd["hours"] * e["hourly_rate"], 2)
            # P0-2A: compute aggregate cell status.
            # Mixed-status precedence: if all paid → "paid"; if any paid + any not → "partially_paid";
            # else if any batched → "batched"; else "none" (unpaid/eligible).
            statuses = dd["payroll_statuses"]
            unique_statuses = set(statuses)
            if unique_statuses == {"paid"}:
                cell_status = "paid"
            elif "paid" in unique_statuses and len(unique_statuses) > 1:
                cell_status = "partially_paid"
            elif "batched" in unique_statuses:
                cell_status = "batched"
            else:
                cell_status = "none"
            # Aggregate report-level status (Approved/Draft/Rejected) — if all same, use that; else "mixed"
            report_statuses_unique = set(dd["report_statuses"])
            if len(report_statuses_unique) == 1:
                cell_report_status = next(iter(report_statuses_unique))
            else:
                cell_report_status = "mixed"
            day_cells.append({
                "date": d,
                "hours": round(dd["hours"], 1),
                "value": day_val,
                "sites": dd["sites"],
                # P0-2A enrichments:
                "payroll_status": cell_status,
                "payroll_batch_ids": dd["payroll_batch_ids"],
                "report_ids": dd["report_ids"],
                "report_count": dd["report_count"],
                "report_status": cell_report_status,
                # P0-2A.2 enrichments: per-report detail for popup + selection
                "reports": dd["reports"],
                "selectable_report_ids": [r["report_id"] for r in dd["reports"] if r["selectable"]],
                "locked_report_ids": [r["report_id"] for r in dd["reports"] if not r["selectable"]],
                "selectable_hours": round(sum(r["hours"] for r in dd["reports"] if r["selectable"]), 1),
                "selectable_value": round(sum(r["value"] for r in dd["reports"] if r["selectable"]), 2),
                "has_rejected": any(r["report_status"].upper() == "REJECTED" for r in dd["reports"]),
            })

        rows.append({
            "employee_id": wid,
            "first_name": emp.get("first_name", ""),
            "last_name": emp.get("last_name", ""),
            "avatar_url": emp.get("avatar_url"),
            "position": prof.get("position", ""),
            "pay_type": prof.get("pay_type", ""),
            "payment_schedule": prof.get("pay_schedule", ""),
            "hourly_rate": e["hourly_rate"],
            "daily_rate": e["daily_rate"],
            "rate_type": e["rate_type"],
            "approved_days": approved_days,
            "approved_hours": total_hours,
            "normal_hours": normal_hours,
            "overtime_hours": overtime_hours,
            "earned_amount": e["earned"],
            "earned_formula": e.get("formula", ""),
            "adjustments": [],
            "bonuses_amount": 0,
            "deductions_amount": 0,
            "previously_paid": prev_paid,
            "paid_now_amount": 0,
            "remaining_after_payment": remaining,
            # FIX-PAY-05 / Р113: the remainder carried in and the whole-euro payout it allows
            # (before bonuses / deductions, which the create / update adds)
            "payout_rule": PAYOUT_RULE,
            "carry_in": carry_in,
            "payable_now": euros_up(remaining) if month_end else whole_euros(remaining),
            # FIX-PAY-06 / Р115: the month-end run rounds the remainder UP; the line it adds
            "month_end_roundup": month_end,
            "roundup_preview": (round(euros_up(remaining) - max(remaining, 0), 2)
                                if month_end and remaining > 0 else 0.0),
            **({"roundup_source_lines": roundup_sources[wid]}            # AUDIT-2 m4 / m5
               if not emp_lines and wid in roundup_sources else {}),
            "open_advances": adv_by_user.get(wid, []),
            "sites": sites,
            "day_cells": day_cells,
            **_fix_pay_03_fields(e, blocked_by_emp.get(wid, [])),
            "downtime_hours": down["downtime_hours"],            # PR 4 / Р151 (FLOW-019)
            "downtime_amount": down["downtime_amount"],
            "downtime_line_ids": down["downtime_line_ids"],
        })

    rows.sort(key=lambda r: (0 if r["earned_amount"] > 0 else 1, r["last_name"]))

    # Build full date range
    all_dates = []
    d = datetime.strptime(period_start, "%Y-%m-%d")
    end = datetime.strptime(period_end, "%Y-%m-%d")
    while d <= end:
        all_dates.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)

    return {
        "period_start": period_start,
        "period_end": period_end,
        "dates": all_dates,
        "rows": rows,
        "totals": {
            "employees": len(rows),
            "hours": round(sum(r["approved_hours"] for r in rows), 1),
            "earned": round(sum(r["earned_amount"] for r in rows), 2),
            "remaining": round(sum(r["remaining_after_payment"] for r in rows), 2),
        },
        "warnings": [f"Има {overlap_count} съществуващи плащания за този период"] if overlap_count > 0 else [],
    }


# ── Create / Confirm Pay Run + Generate Slips ──────────────────────

PAY_RUN_CREATE_ACTION = "pay_run.create"


@router.post("/pay-runs")
async def create_pay_run(data: PayRunCreateInput, user: dict = Depends(get_current_user),
                         idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
    """PR 4 (Р152, ported from #73 LAB-01-E / FG-80, R29): a Pay Run is created only under an
    ``Idempotency-Key`` (W0-04 registry, per tenant). No key → 428. The same key with the same
    body returns the run created the first time (``idempotent_replay``, no second run); the same
    key with another body → 409; a key still in progress → 409. A failed attempt may be retried
    under the same key. The role check runs before the key is reserved."""
    from app.audit.idempotency import (
        IDEMPOTENCY_COMPLETED, IDEMPOTENCY_DUPLICATE, IDEMPOTENCY_STARTED, IdempotencyConflict,
        IdempotencyUnprotected, begin_idempotent, complete_idempotent, fail_idempotent,
        request_fingerprint)
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner")
    org_id = user["org_id"]
    key = (idempotency_key or "").strip()
    if not key:
        raise HTTPException(status_code=428, detail="Idempotency-Key header is required (R29)")
    if len(key) > 200:
        raise HTTPException(status_code=400, detail="Idempotency-Key is too long (max 200)")
    try:
        state = await begin_idempotent(db, tenant_id=org_id, key=key, action=PAY_RUN_CREATE_ACTION,
                                       request_fingerprint=request_fingerprint(data.model_dump()))
    except IdempotencyConflict:
        raise HTTPException(status_code=409, detail="Idempotency-Key was already used for another Pay Run request")
    except IdempotencyUnprotected:
        # fail closed: without the unique reservation index no money write is made
        raise HTTPException(status_code=503, detail="Idempotency registry is not protected; nothing written")
    async def _written_under_key():
        """AUDIT-2 m1: the run an earlier attempt under this key already wrote (the key is
        stored on the run in the same insert), or None."""
        return await _tenant(user).pay_runs.find_one(
            {"org_id": org_id, "create_idempotency_key": key}, {"_id": 0})

    async def _recover(run):
        await complete_idempotent(db, tenant_id=org_id, key=key, action=PAY_RUN_CREATE_ACTION,
                                  result_reference=run["id"])
        return dict(run, idempotent_replay=True)

    if state.get("status") == IDEMPOTENCY_DUPLICATE:
        if state.get("prior_status") == IDEMPOTENCY_COMPLETED and state.get("result_reference"):
            run = await _tenant(user).pay_runs.find_one(
                {"org_id": org_id, "id": state["result_reference"]}, {"_id": 0})
            if run:
                return dict(run, idempotent_replay=True)
        # AUDIT-2 m1: a reservation left "started" by a crash after the run was written →
        # the retry replays that run (never a second one)
        run = await _written_under_key()
        if run:
            return await _recover(run)
        raise HTTPException(status_code=409, detail="A Pay Run with this Idempotency-Key is in progress")
    if state.get("status") != IDEMPOTENCY_STARTED:
        # only an explicit STARTED reservation writes
        raise HTTPException(status_code=409, detail="A Pay Run with this Idempotency-Key is in progress")
    # AUDIT-2 m1: a FAILED attempt that had already written its run (a later step failed) —
    # the retry replays it instead of creating a second run with the same key
    run = await _written_under_key()
    if run:
        return await _recover(run)
    try:
        result = await _create_pay_run(data, user, key)
    except HTTPException as exc:
        await fail_idempotent(db, tenant_id=org_id, key=key, action=PAY_RUN_CREATE_ACTION,
                              error_code=f"http_{exc.status_code}")
        raise
    except Exception as exc:
        await fail_idempotent(db, tenant_id=org_id, key=key, action=PAY_RUN_CREATE_ACTION,
                              error_code=type(exc).__name__)
        raise
    await complete_idempotent(db, tenant_id=org_id, key=key, action=PAY_RUN_CREATE_ACTION,
                              result_reference=result["id"])
    return result


async def _create_pay_run(data: PayRunCreateInput, user: dict, idem_key: Optional[str] = None):
    tenant = _tenant(user)
    org_id = user["org_id"]
    now = datetime.now(timezone.utc).isoformat()

    preview = await generate_pay_run(user, period_start=data.period_start, period_end=data.period_end)
    # R0-05 (AUD-023): only the selected employees; validated before any write.
    selected_rows = await _selected_pay_run_rows(tenant, org_id, preview, data.rows)
    await _validate_adjustments(tenant, org_id, selected_rows)     # RC90 WP-04, before any write

    employee_rows = []
    slips = []
    grand = {"earned": 0, "bonuses": 0, "deductions": 0, "paid": 0, "remaining": 0}

    # Auto-number
    run_count = await tenant.pay_runs.count_documents({"org_id": org_id})
    run_number = f"PR-{run_count + 1:04d}"
    slip_counter = await tenant.payment_slips.count_documents({"org_id": org_id})

    week_num = data.week_number
    if not week_num:
        week_num = datetime.strptime(data.period_start, "%Y-%m-%d").isocalendar()[1]

    run_id = str(uuid.uuid4())

    for row, ovr, selected_report_ids in selected_rows:
        eid = row["employee_id"]

        # Adjustments from input
        adj_list = []
        total_bonuses = 0
        total_deductions = 0
        for a in ovr.adjustments:
            adj_list.append(_adjustment_doc(a))   # RC90 WP-04: + bonus_kind
            if a.type == "bonus":
                total_bonuses += a.amount
            else:
                total_deductions += a.amount

        # R0-05: no amount sent → 0 (never the whole remaining amount).
        paid_now = round(_money_float(ovr.paid_now_amount), 2)
        notes = ovr.notes

        _validate_no_overpayment({
            "employee_id": eid,
            "first_name": row.get("first_name", ""),
            "last_name": row.get("last_name", ""),
            "earned_amount": row.get("earned_amount", 0),
            "bonuses_amount": total_bonuses,
            "deductions_amount": total_deductions,
            "previously_paid": row.get("previously_paid", 0),
            "carry_in": row.get("carry_in", 0),          # FIX-PAY-05 / Р113
            "payout_rule": PAYOUT_RULE,
            "month_end_roundup": row.get("month_end_roundup"),   # FIX-PAY-06 / Р115
            "paid_now_amount": paid_now,
        })

        # FIX-PAY-05 / Р113: remaining = the worker's remainder carried out (incl. carry_in)
        due = round(row["earned_amount"] + total_bonuses - total_deductions + row.get("carry_in", 0)
                    - row["previously_paid"], 2)
        roundup = _roundup_fields(row, due, paid_now)             # FIX-PAY-06 / Р115
        remaining = round(due + roundup.get("roundup_amount", 0) - paid_now, 2)

        frozen_row = {
            "employee_id": eid,
            "row_status": "included",
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "position": row.get("position", ""),
            "pay_type": row.get("pay_type", ""),
            "payment_schedule": row.get("payment_schedule", ""),
            "rate_type": row.get("rate_type", ""),
            "frozen_hourly_rate": row["hourly_rate"],
            "frozen_daily_rate": row.get("daily_rate", 0),
            "approved_days": row["approved_days"],
            "approved_hours": row["approved_hours"],
            "normal_hours": row.get("normal_hours", 0),
            "overtime_hours": row.get("overtime_hours", 0),
            "earned_amount": row["earned_amount"],
            "adjustments": adj_list,
            "bonuses_amount": round(total_bonuses, 2),
            "deductions_amount": round(total_deductions, 2),
            "previously_paid": row["previously_paid"],
            "paid_now_amount": round(paid_now, 2),
            "remaining_after_payment": remaining,
            **_r113_fields(row),
            **roundup,                                     # FIX-PAY-06 / Р115
            "sites": row.get("sites", []),
            "day_cells": row.get("day_cells", []),
            "notes": notes,
            # P0-2A.2: explicit per-report selection. Empty means "use day-level fallback" (old behavior).
            "selected_report_ids": selected_report_ids,
            **_frozen_fix_pay_03(row),   # FIX-PAY-03: day-rate dates / akord amounts / blocked
        }
        employee_rows.append(frozen_row)

        grand["earned"] += row["earned_amount"]
        grand["bonuses"] += total_bonuses
        grand["deductions"] += total_deductions
        grand["paid"] += paid_now
        grand["remaining"] += remaining
        grand["roundup"] = grand.get("roundup", 0) + roundup.get("roundup_amount", 0)

        # Generate payment slip
        report_lines = _build_report_lines(frozen_row)
        slip_counter += 1
        slip = {
            "id": str(uuid.uuid4()),
            "org_id": org_id,
            "slip_number": f"SL-{slip_counter:05d}",
            "pay_run_id": run_id,
            "pay_run_number": run_number,
            "employee_id": eid,
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "position": row.get("position", ""),
            "pay_type": row.get("pay_type", ""),
            "payment_schedule": row.get("payment_schedule", ""),
            "period_start": data.period_start,
            "period_end": data.period_end,
            "week_number": week_num,
            "approved_days": row["approved_days"],
            "approved_hours": row["approved_hours"],
            "normal_hours": row.get("normal_hours", 0),
            "overtime_hours": row.get("overtime_hours", 0),
            "downtime_hours": row.get("downtime_hours", 0),       # PR 4 / Р151 (FLOW-019)
            "downtime_amount": row.get("downtime_amount", 0),
            "frozen_hourly_rate": row["hourly_rate"],
            "earned_amount": row["earned_amount"],
            "adjustments": adj_list,
            "bonuses_amount": round(total_bonuses, 2),
            "deductions_amount": round(total_deductions, 2),
            "previously_paid": row["previously_paid"],
            "paid_now_amount": round(paid_now, 2),
            "remaining_after_payment": remaining,
            **_r113_fields(row),
            **{k: v for k, v in roundup.items() if k != "roundup_line_amounts"},   # Р115
            "sites": row.get("sites", []),
            "selected_report_ids": frozen_row.get("selected_report_ids", []),
            "report_lines": report_lines,
            "report_line_count": len(report_lines),
            "status": "confirmed",
            "paid_at": None,
            "created_at": now,
        }
        slips.append(slip)

    pay_run = {
        "id": run_id,
        "org_id": org_id,
        "number": run_number,
        "run_type": data.run_type,
        "period_start": data.period_start,
        "period_end": data.period_end,
        "week_number": week_num,
        "status": data.status if data.status in ("draft", "confirmed") else "draft",
        "version": 1,
        "employee_rows": employee_rows,
        "totals": {
            "employees": len(employee_rows),
            "hours": round(sum(r["approved_hours"] for r in employee_rows), 1),
            "earned": round(grand["earned"], 2),
            "bonuses": round(grand["bonuses"], 2),
            "deductions": round(grand["deductions"], 2),
            "paid": round(grand["paid"], 2),
            "remaining": round(grand["remaining"], 2),
            "roundup": round(grand.get("roundup", 0), 2),        # FIX-PAY-06 / Р115
        },
        "note": data.note,
        "created_by": user["id"],
        "created_at": now,
        # AUDIT-2 m1: the create Idempotency-Key, written in the same insert as the run — a
        # retry after a failure / crash finds this run and replays it
        "create_idempotency_key": idem_key,
        "confirmed_at": now if data.status == "confirmed" else None,
        "paid_at": None,
        # R0-06-C01: held until slips/allocations/sync below are written (see _op_lock).
        "op_lock": _op_lock("create", user, now),
        "history": [{
            "version": 1,
            "action": "created" if data.status == "draft" else "created_confirmed",
            "changed_by": user["id"],
            "changed_at": now,
            "reason": "",
            "totals_snapshot": {
                "earned": round(grand["earned"], 2),
                "paid": round(grand["paid"], 2),
                "remaining": round(grand["remaining"], 2),
            },
        }],
    }

    await tenant.pay_runs.insert_one(pay_run)
    # Only generate slips for confirmed runs
    if data.status == "confirmed" and slips:
        await tenant.payment_slips.insert_many(slips)

    # Generate allocations for confirmed runs
    # ═══════════════════════════════════════════════════════════════
    # DEFINITIVE ALLOCATION RULE:
    # Level 1 (Days): paid_now proportional to day source_value
    # Level 2 (Sites): day_paid proportional to per-site value
    # Fallback: equal split ONLY when all source_values = 0
    # Rounding: last row absorbs remainder to guarantee exact totals
    # ═══════════════════════════════════════════════════════════════
    if data.status == "confirmed":
        allocations = []
        for er in employee_rows:
            eid = er["employee_id"]
            paid_total = er["paid_now_amount"]
            cells = er.get("day_cells", [])
            total_cell_value = sum(c.get("value", 0) for c in cells)
            use_value_method = total_cell_value > 0

            # Level 1: allocate paid_total across days
            day_allocs = []
            running_paid = 0.0

            for idx, dc in enumerate(cells):
                is_last_day = idx == len(cells) - 1
                day_value = dc.get("value", 0)

                if use_value_method:
                    if is_last_day:
                        day_paid = round(paid_total - running_paid, 2)
                    else:
                        day_paid = round(paid_total * day_value / total_cell_value, 2)
                    method_day = "proportional_value"
                else:
                    if is_last_day:
                        day_paid = round(paid_total - running_paid, 2)
                    else:
                        day_paid = round(paid_total / max(len(cells), 1), 2)
                    method_day = "equal_split_fallback"

                running_paid += day_paid
                day_remaining = round(day_value - day_paid, 2)

                # Level 2: allocate day_paid across sites
                sites = dc.get("sites", [])
                if len(sites) <= 1:
                    site_allocs = [{
                        "site_name": sites[0] if sites else "",
                        "hours": dc.get("hours", 0),
                        "source_value": day_value,
                        "paid": day_paid,
                        "remaining": day_remaining,
                        "method": "single_site",
                    }]
                else:
                    # Need per-site source values — currently we only have site names
                    # Proportional by equal value assumption (no per-site value in day_cells)
                    site_allocs = []
                    site_running = 0.0
                    site_count = len(sites)
                    for si, s in enumerate(sites):
                        is_last_site = si == site_count - 1
                        site_val = round(day_value / site_count, 2)
                        site_hrs = round(dc.get("hours", 0) / site_count, 1)
                        if is_last_site:
                            site_paid = round(day_paid - site_running, 2)
                            site_val_adj = round(day_value - sum(sa["source_value"] for sa in site_allocs), 2)
                        else:
                            site_paid = round(day_paid / site_count, 2)
                            site_val_adj = site_val
                        site_running += site_paid
                        site_allocs.append({
                            "site_name": s,
                            "hours": site_hrs,
                            "source_value": site_val_adj,
                            "paid": site_paid,
                            "remaining": round(site_val_adj - site_paid, 2),
                            "method": "proportional_equal" if si < site_count - 1 else "proportional_equal_remainder",
                        })

                day_allocs.append({
                    "date": dc.get("date", ""),
                    "hours": dc.get("hours", 0),
                    "source_value": day_value,
                    "allocated_paid": day_paid,
                    "allocated_remaining": day_remaining,
                    "allocation_method": method_day,
                    "sites": site_allocs,
                })

            # Validation: sum must match
            sum_day_paid = round(sum(d["allocated_paid"] for d in day_allocs), 2)
            rounding_adj = round(paid_total - sum_day_paid, 2)
            # AUDIT-2 m4: a month-closing row without days pays only the carried remainder
            # (+ its round-up, costed on the lines that left it) — nothing to split over days
            carried_only = not cells and bool(er.get("roundup_line_ids"))

            allocations.append({
                "id": str(uuid.uuid4()),
                "org_id": org_id,
                "pay_run_id": run_id,
                "pay_run_number": run_number,
                "employee_id": eid,
                "first_name": er["first_name"],
                "last_name": er["last_name"],
                "period_start": data.period_start,
                "period_end": data.period_end,
                "week_number": week_num,
                "paid_now_amount": paid_total,
                "remaining_carry_forward": er["remaining_after_payment"],
                "allocation_method_day": ("carried_remainder" if carried_only else
                                          "proportional_value" if use_value_method else "equal_split_fallback"),
                "rounding_adjustment": rounding_adj,
                "validation": {
                    "sum_day_paid": sum_day_paid,
                    "expected_paid": paid_total,
                    "match": sum_day_paid == paid_total or carried_only,
                },
                "day_allocations": day_allocs,
                "created_at": now,
            })

        if allocations:
            await tenant.pay_run_allocations.insert_many(allocations)

        # Store allocation summary on the pay_run
        site_summary = {}
        for alloc in allocations:
            for da in alloc.get("day_allocations", []):
                for sa in da.get("sites", []):
                    sn = sa["site_name"] or "Без обект"
                    if sn not in site_summary:
                        site_summary[sn] = {"site_name": sn, "paid": 0, "remaining": 0, "hours": 0}
                    site_summary[sn]["paid"] += sa["paid"]
                    site_summary[sn]["remaining"] += sa["remaining"]
                    site_summary[sn]["hours"] += sa["hours"]
        for v in site_summary.values():
            v["paid"] = round(v["paid"], 2)
            v["remaining"] = round(v["remaining"], 2)
            v["hours"] = round(v["hours"], 1)

        await tenant.pay_runs.update_one({"id": run_id}, {"$set": {
            "allocation_summary": list(site_summary.values()),
        }})

    # ── Sync to downstream v2/v1 consumers ────────────────────────
    if data.status == "confirmed":
        await sync_on_confirm(pay_run, org_id, user["id"])

    await _release_op_lock(tenant, org_id, run_id, pay_run["op_lock"])
    pay_run["op_lock"] = None
    return {k: v for k, v in pay_run.items() if k != "_id"}


# ── List Pay Runs ──────────────────────────────────────────────────

@router.get("/pay-runs")
async def list_pay_runs(
    _sec02: dict = Depends(require_finance_read(
        "finance.pay_run.read", module=None, resource_type="pay_run")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user),
    status: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    tenant = _tenant(user)
    org_id = user["org_id"]
    q = {"org_id": org_id, "archived": {"$ne": True}}
    if status:
        q["status"] = status
    total = await tenant.pay_runs.count_documents(q)
    runs = await tenant.pay_runs.find(
        q, {"_id": 0, "id": 1, "number": 1, "run_type": 1,
            "period_start": 1, "period_end": 1, "week_number": 1,
            "status": 1, "totals": 1, "created_at": 1, "paid_at": 1,
            "paid_effects": 1, "paid_effects_error": 1, "op_lock.op": 1, "op_lock.at": 1},
    ).sort("created_at", -1).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    return {"items": runs, "total": total, "page": page, "page_size": page_size}


# ── Payroll Audit Check (must be before /{run_id} parametric route) ──

@router.get("/pay-runs/audit-check")
async def audit_check(
    _sec02: dict = Depends(require_finance_read(
        "finance.pay_run_audit_check.read", module=None, resource_type="pay_run_audit_check")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    """Automated payroll data integrity check."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    issues = []

    profiles = await tenant.employee_profiles.find(
        {"org_id": org_id, "active": True}, {"_id": 0, "user_id": 1, "hourly_rate": 1, "daily_rate": 1, "monthly_salary": 1}
    ).to_list(500)
    users_map = {}
    if profiles:
        uids = [p["user_id"] for p in profiles]
        users_list = await tenant.users.find({"id": {"$in": uids}}, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1}).to_list(500)
        users_map = {u["id"]: f"{u.get('first_name','')} {u.get('last_name','')}".strip() for u in users_list}

    for p in profiles:
        if not p.get("hourly_rate") and not p.get("daily_rate") and not p.get("monthly_salary"):
            name = users_map.get(p["user_id"], p["user_id"][:8])
            issues.append({"type": "missing_rate", "severity": "critical",
                "message": f"{name} няма зададена ставка/заплата"})

    recent_runs = await tenant.pay_runs.find(
        {"org_id": org_id}, {"_id": 0, "id": 1, "number": 1, "employee_rows": 1, "status": 1}
    ).sort("created_at", -1).to_list(5)
    for run in recent_runs:
        for row in run.get("employee_rows", []):
            if (row.get("approved_hours", 0) or 0) > 0 and (row.get("earned_amount", 0) or 0) == 0:
                issues.append({"type": "zero_earned", "severity": "warning",
                    "message": f"{row.get('first_name','')} {row.get('last_name','')}: {row['approved_hours']}ч но заработка=0 в {run.get('number','?')}"})

    for run in recent_runs:
        allocs = await tenant.pay_run_allocations.find(
            {"pay_run_id": run["id"]}, {"_id": 0, "validation": 1, "employee_id": 1}
        ).to_list(200)
        for alloc in allocs:
            if not alloc.get("validation", {}).get("match", True):
                ename = users_map.get(alloc.get("employee_id", ""), "?")
                issues.append({"type": "allocation_mismatch", "severity": "critical",
                    "message": f"Разминаване в {run.get('number','?')} за {ename}"})

    # R0-06-C01: a payment that did not complete, or an operation that never released its lock.
    stuck = await tenant.pay_runs.find(
        {"org_id": org_id, "$or": [{"status": {"$in": ["paying", "payment_failed"]}},
                                   {"op_lock": {"$ne": None}}]},
        {"_id": 0, "id": 1, "number": 1, "status": 1, "op_lock.op": 1, "op_lock.at": 1},
    ).to_list(50)
    for run in stuck:
        if run.get("status") in ("paying", "payment_failed"):
            issues.append({"type": "payment_incomplete", "severity": "critical",
                "message": f"Плащането на {run.get('number','?')} НЕ е завършено ({run['status']}) — нужна е проверка"})
        else:
            op = (run.get("op_lock") or {}).get("op", "?")
            issues.append({"type": "operation_stuck", "severity": "critical",
                "message": f"{run.get('number','?')} е блокиран от незавършена операция ({op}) — нужна е проверка"})

    confirmed = await tenant.pay_runs.find(
        {"org_id": org_id, "status": "confirmed"}, {"_id": 0, "id": 1, "number": 1}
    ).to_list(50)
    for run in confirmed:
        sync_count = await tenant.payroll_payment_allocations.count_documents(
            {"source_pay_run_id": run["id"], "status": {"$in": ["provisional", "active"]}})
        if sync_count == 0:
            issues.append({"type": "sync_missing", "severity": "critical",
                "message": f"{run.get('number','?')} е потвърден, но няма sync allocations"})

    return {
        "issues": issues, "total": len(issues),
        "critical": len([i for i in issues if i["severity"] == "critical"]),
        "warnings": len([i for i in issues if i["severity"] == "warning"]),
        "status": "pass" if len(issues) == 0 else "fail",
    }


@router.get("/pay-runs/{run_id}")
async def get_pay_run(
    run_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.pay_run_detail.read", module=None, resource_type="pay_run_detail")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    run = await tenant.pay_runs.find_one({"id": run_id, "org_id": user["org_id"]},
                                         {"_id": 0, "op_lock.token": 0})
    if not run:
        raise HTTPException(status_code=404, detail="Pay run not found")
    return run


# ── Mark Paid + update slips ───────────────────────────────────────

class MarkPaidInput(BaseModel):
    payment_method: str = ""  # legacy label; WP-04: derived from the accounts (cash | bank_transfer | mixed)
    payment_reference: str = ""  # e.g. bank transfer number
    payment_note: str = ""
    # RC90 WP-04 / Р120: the account every row is paid from — accounts[employee_id] → account_id
    # → the worker's employee_profiles.pay_account_id; none of them → 422 PAY_ACCOUNT_REQUIRED.
    account_id: Optional[str] = None
    accounts: Dict[str, str] = {}
    # Р118: the approval of another person, when a payment of the run is above the firm's limit
    approval_id: Optional[str] = None


# R0-06 (AUD-043): a Pay Run is paid at most once.
# R0-06-C01: only a confirmed run is paid — a draft has no slips/allocations and a
# reopened run has superseded slips and reversed allocations; paying either leaves a
# "paid" run whose downstream state does not match the money (re-confirm first).
MARK_PAID_FROM = ("confirmed",)
# paying → paid | payment_failed. "paid" is written only after every effect completed,
# so each `status == "paid"` consumer sees completed payments only.
PAYMENT_STARTED = ("paying", "paid", "payment_failed")
PAID_RUN_LOCKED = ("Платен Pay Run не се отваря и не се променя — "
                   "корекцията е reversal + Approval (W0-07/FLOW-033), още не е налична")


def _ever_paid(run: dict) -> bool:
    """Payment started (money may be out): any payment status, or a paid_at left behind
    by a reopen-after-paid on main before R0-06."""
    return run.get("status") in PAYMENT_STARTED or bool(run.get("paid_at"))


def _op_lock(op: str, user: dict, now: str) -> dict:
    """R0-06-C01: one operation per run at a time. Claimed in the same conditional write
    as the operation's first change, released with the same token after its last
    downstream effect. A crashed operation keeps it (fail closed, visible in audit-check)."""
    return {"token": str(uuid.uuid4()), "op": op, "by": user["id"], "at": now}


async def _release_op_lock(tenant: TenantData, org_id: str, run_id: str, lock: dict, update: Optional[dict] = None):
    update = dict(update or {})
    update["$set"] = dict(update.get("$set") or {}, op_lock=None)
    return await tenant.pay_runs.update_one(
        {"id": run_id, "org_id": org_id, "op_lock.token": lock["token"]}, update)


def _busy_detail(run: dict) -> str:
    lock = run.get("op_lock") or {}
    return ("Друга операция по този Pay Run е в ход или е прекъсната (%s от %s) — "
            "опитайте отново; ако остане, нужна е проверка" % (lock.get("op", "?"), lock.get("at", "?")))


async def _conflict(tenant: TenantData, org_id: str, run_id: str, paid_detail: str) -> HTTPException:
    """409 for a conditional write that matched nothing — say why, from the current state."""
    cur = await tenant.pay_runs.find_one({"id": run_id, "org_id": org_id}) or {}
    if _ever_paid(cur):
        return HTTPException(status_code=409, detail=paid_detail)
    if cur.get("op_lock"):
        return HTTPException(status_code=409, detail=_busy_detail(cur))
    return HTTPException(status_code=409, detail="Pay run changed meanwhile (status %s) — reload" % cur.get("status"))


def _salary_payment_id(run_id: str, employee_id) -> str:
    """Deterministic id of the one salary Outflow per (run, employee) — idempotency key."""
    return salary_payout.salary_payment_id(run_id, employee_id)


@router.post("/pay-runs/{run_id}/mark-paid")
async def mark_pay_run_paid(run_id: str, body: Optional[MarkPaidInput] = None, user: dict = Depends(get_current_user),
                            idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")):
    """Pay a confirmed run — the real money moves in FLOW-006 (RC90 WP-04).

    * Р120: every row with money now is paid from ITS account (request ``accounts`` →
      ``account_id`` → the worker's ``pay_account_id``); none → 422 ``PAY_ACCOUNT_REQUIRED``,
      nothing written (no silent "first Cash account" any more).
    * Р118 (В11: the test firm's limit 1 000 €): a row above the firm's limit → 202, ONE pending
      approval bound to this exact payment (amounts, accounts, run version); another person
      approves it (``/payment-approvals``), the same request is sent again with ``approval_id``.
    * Р117: the Outflows are written by the Payment Core (``record_payment``, one per worker,
      deterministic id, one canonical AuditEvent each).
    """
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner")
    org_id = user["org_id"]
    body = body or MarkPaidInput()
    run = await tenant.pay_runs.find_one({"id": run_id, "org_id": org_id})
    if not run:
        raise HTTPException(status_code=404, detail="Not found")
    if _ever_paid(run):
        raise HTTPException(status_code=409, detail="Already paid")
    if run.get("op_lock"):
        raise HTTPException(status_code=409, detail=_busy_detail(run))
    if run.get("status") not in MARK_PAID_FROM:
        raise HTTPException(status_code=409, detail="Only a confirmed pay run can be marked paid (status %s)"
                            % run.get("status"))

    # ── read-only checks: accounts (Р120) and the firm's limit (Р118) ──
    accounts = await salary_payout.resolve_accounts(tenant, org_id, run, account_id=body.account_id,
                                                    per_row=body.accounts)
    request = salary_payout.payout_request(run, accounts)
    key = (idempotency_key or "").strip() or salary_payout.derived_key(request)
    ctx = payment_core.PaymentContext(user=user, db=db, tenant=tenant)
    required, limit = await salary_payout.needs_second_person(tenant, run)
    total = salary_payout.total_of(run)
    approval_id = None
    if required or body.approval_id:
        gate = await payment_core.approval_gate(ctx, action=salary_payout.PAYOUT_ACTION, amount=total,
                                                request=request, approval_id=body.approval_id,
                                                idempotency_key=key)
        if gate.approval is None:
            appr_id = payment_core.approval_request_id(ctx, salary_payout.PAYOUT_ACTION, key)
            # the same request again → the approval it already made (no second insert attempt)
            appr = await tenant.payment_approvals.find_one({"id": appr_id, "org_id": org_id}, {"_id": 0})
            if appr is None:
                appr = await payment_core.request_approval(
                    ctx, approval_id=appr_id,
                    action=salary_payout.PAYOUT_ACTION, amount=total, currency="EUR", request=request,
                    subject=salary_payout.payout_subject(run, accounts), limit=limit, idempotency_key=key)
            return JSONResponse(status_code=202, content=dict(
                payment_core.pending_approval_response(appr), pay_run_id=run_id))
        approval_id = gate.approval_id

    now = datetime.now(timezone.utc).isoformat()
    payment_info = {
        "status": "paying",
        "paid_at": now,
        "paid_by": user["id"],
        "payment_method": salary_payout.payment_method_label(accounts) or body.payment_method or "",
        "payment_reference": body.payment_reference or "",
        "payment_note": body.payment_note or "",
        "paid_accounts": {eid: acc["id"] for eid, acc in accounts.items()},   # Р120
        "payment_approval_id": approval_id,                                    # Р118
    }
    if approval_id:             # Р118: the approval becomes "used" by THIS payment, once
        await payment_core.use_approval(ctx, approval_id, key)
    lock = _op_lock("mark_paid", user, now)
    # R0-06: ONE atomic conditional transition confirmed → paying, which also takes the
    # run's operation lock. Only the request that wins it runs the side effects below; a
    # repeated or concurrent request, or one racing a reopen/PATCH still running, → 409.
    # WP-04: the version is part of the condition — the accounts / approval were checked
    # against exactly this run.
    run = await tenant.pay_runs.find_one_and_update(
        {"id": run_id, "org_id": org_id, "status": {"$in": list(MARK_PAID_FROM)},
         "paid_at": None, "op_lock": None, "version": run.get("version")},
        {"$set": dict(payment_info, paid_effects="pending", op_lock=lock)},
        projection={"_id": 0},
        # the document exactly as it was transitioned — its rows are what gets paid
        return_document=ReturnDocument.BEFORE,
    )
    if not run:
        if approval_id:         # nothing moved for this request: the approval back
            await payment_core.release_approval(ctx, approval_id, key)
        raise await _conflict(tenant, org_id, run_id, "Already paid")

    history = {
        "version": (run.get("version") or 1) + 1,
        "changed_by": user["id"],
        "changed_at": now,
        "reason": payment_info["payment_note"],
        "payment_method": payment_info["payment_method"],
        "payment_reference": payment_info["payment_reference"],
        "paid_accounts": payment_info["paid_accounts"],
        "payment_approval_id": approval_id,
        "totals_snapshot": run.get("totals", {}),
    }
    payout = {"ctx": ctx, "accounts": accounts, "key": key, "approval_id": approval_id}
    # No multi-document transaction in the tenant layer. The run is claimed first, so a
    # failure below can never lead to a second payment: it ends as payment_failed with the
    # lock kept (fail closed, never retried automatically, flagged by audit-check). Every
    # effect is keyed by run (+ employee / adjustment), so a later resume cannot double.
    try:
        await _apply_paid_effects(tenant, org_id, run, payment_info, now, payout)
    except Exception as exc:
        await tenant.pay_runs.update_one(
            {"id": run_id, "org_id": org_id, "op_lock.token": lock["token"]},
            {"$set": {"status": "payment_failed", "paid_effects": "failed",
                      "paid_effects_error": type(exc).__name__},
             "$push": {"history": dict(history, action="payment_failed", error=type(exc).__name__)}})
        raise
    await _release_op_lock(tenant, org_id, run_id, lock, {
        "$set": {"status": "paid", "paid_effects": "done"},
        "$push": {"history": dict(history, action="marked_paid")}})

    return {"ok": True, "status": "paid", "paid_at": now,
            "payment_method": payment_info["payment_method"],
            "payment_reference": payment_info["payment_reference"],
            "paid_accounts": payment_info["paid_accounts"],
            "payment_approval_id": approval_id}


async def _apply_paid_effects(tenant: TenantData, org_id: str, run: dict, payment_info: dict, now: str,
                              payout: Optional[dict] = None):
    """Side effects of the paid transition; called only by the request that won it.
    The slips go last: payment_slips.status == "paid" is what paid-labor reads."""
    await _reduce_advances(tenant, org_id, run, now)
    await _write_salary_outflows(tenant, org_id, run, payment_info, now, payout)
    await sync_on_paid(run, org_id, now)
    await _mark_slips_paid(tenant, org_id, run, payment_info, now)


async def _reduce_advances(tenant: TenantData, org_id: str, run: dict, now: str):
    # Reduce advance/loan balances for deductions linked to a specific advance (ref_id).
    # Only adjustments that carry a ref_id are touched, so runs without linked advances are unaffected.
    run_id = run["id"]
    for er in run.get("employee_rows", []):
        for idx, adj in enumerate(er.get("adjustments", []) or []):
            # RC90 WP-04: loan_repayment reduces its loan too (it used to cut the pay only)
            if adj.get("type") in ADJ_ADVANCE_TYPES and adj.get("ref_id") and (adj.get("amount") or 0) > 0:
                adv = await tenant.advances.find_one({"id": adj["ref_id"], "org_id": org_id})
                if adv and adv.get("status") != "Closed":
                    new_remaining = round((adv.get("remaining_amount") or 0) - adj["amount"], 2)
                    if new_remaining < 0:
                        new_remaining = 0
                    deduction_key = "%s:%s:%d" % (run_id, er.get("employee_id"), idx)
                    await tenant.advances.update_one(
                        {"id": adj["ref_id"], "org_id": org_id, "deductions.key": {"$ne": deduction_key}},
                        {"$set": {"remaining_amount": new_remaining,
                                  "status": "Closed" if new_remaining <= 0 else "Open",
                                  "updated_at": now},
                         "$push": {"deductions": {"amount": adj["amount"], "date": now[:10],
                                                  "pay_run_id": run_id, "at": now,
                                                  "key": deduction_key}}},
                    )


async def _write_salary_outflows(tenant: TenantData, org_id: str, run: dict, payment_info: dict, now: str,
                                 payout: Optional[dict] = None):
    """Р117/Р120: salary leaves each worker's account (Каса/Банка) — one Outflow per (run,
    employee) through the Payment Core (with name in the register, one AuditEvent each)."""
    if not payout or not payout.get("accounts"):
        return                     # nothing is paid now (no row with paid_now > 0)
    await salary_payout.write_salary_outflows(
        payout["ctx"], run, payout["accounts"], now,
        idempotency_key=payout.get("key"), approval_id=payout.get("approval_id"))


async def _mark_slips_paid(tenant: TenantData, org_id: str, run: dict, payment_info: dict, now: str):
    paid_accounts = payment_info.get("paid_accounts") or {}
    await tenant.payment_slips.update_many(
        {"pay_run_id": run["id"], "org_id": org_id},
        {"$set": {"status": "paid", "paid_at": now,
                  "payment_method": payment_info["payment_method"],
                  "payment_reference": payment_info["payment_reference"]}},
    )
    for eid, acc in paid_accounts.items():        # Р120: the slip shows its account
        await tenant.payment_slips.update_many(
            {"pay_run_id": run["id"], "org_id": org_id, "employee_id": eid},
            {"$set": {"paid_account_id": acc}})


# ── Update Draft ───────────────────────────────────────────────────

@router.patch("/pay-runs/{run_id}")
async def update_pay_run(run_id: str, data: PayRunCreateInput, user: dict = Depends(get_current_user)):
    """Update a draft or reopened pay run. Increments version."""
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner")
    org_id = user["org_id"]
    run = await tenant.pay_runs.find_one({"id": run_id, "org_id": org_id})
    if not run:
        raise HTTPException(status_code=404, detail="Not found")
    if _ever_paid(run):
        raise HTTPException(status_code=409, detail=PAID_RUN_LOCKED)
    if run.get("op_lock"):
        raise HTTPException(status_code=409, detail=_busy_detail(run))
    if run.get("status") not in ("draft", "reopened"):
        raise HTTPException(status_code=400, detail="Can only edit draft or reopened pay runs")

    now = datetime.now(timezone.utc).isoformat()
    preview = await generate_pay_run(user, period_start=data.period_start, period_end=data.period_end)
    existing_row_map = {er.get("employee_id"): er for er in run.get("employee_rows", [])}
    # R0-05 (AUD-023): only the selected employees; validated before any write.
    # A row without selected_report_ids keeps the ones already stored on the run (as before).
    selected_rows = await _selected_pay_run_rows(
        tenant, org_id, preview, data.rows,
        fallback_report_ids={eid: er.get("selected_report_ids") for eid, er in existing_row_map.items()},
    )
    await _validate_adjustments(tenant, org_id, selected_rows)     # RC90 WP-04, before any write

    employee_rows = []
    grand = {"earned": 0, "bonuses": 0, "deductions": 0, "paid": 0, "remaining": 0}

    for row, ovr, selected_report_ids in selected_rows:
        eid = row["employee_id"]
        adj_list, total_bonuses, total_deductions = [], 0, 0
        for a in ovr.adjustments:
            adj_list.append(_adjustment_doc(a))   # RC90 WP-04: + bonus_kind
            if a.type == "bonus":
                total_bonuses += a.amount
            else:
                total_deductions += a.amount
        # R0-05: no amount sent → 0 (never the whole remaining amount).
        paid_now = round(_money_float(ovr.paid_now_amount), 2)
        due = round(row["earned_amount"] + total_bonuses - total_deductions + row.get("carry_in", 0)
                    - row["previously_paid"], 2)                    # FIX-PAY-05 / Р113
        existing_row = existing_row_map.get(eid, {}) or {}
        roundup = _roundup_fields(dict(row, day_cells=row.get("day_cells") or existing_row.get("day_cells") or []),
                                  due, paid_now)                    # FIX-PAY-06 / Р115
        remaining = round(due + roundup.get("roundup_amount", 0) - paid_now, 2)
        day_cells = row.get("day_cells") or existing_row.get("day_cells") or []

        frozen_row = {
            "employee_id": eid, "row_status": "included",
            "first_name": row["first_name"], "last_name": row["last_name"],
            "position": row.get("position", ""), "pay_type": row.get("pay_type", ""),
            "payment_schedule": row.get("payment_schedule", ""),
            "rate_type": row.get("rate_type", ""),
            "frozen_hourly_rate": row["hourly_rate"],
            "frozen_daily_rate": row.get("daily_rate", 0),
            "approved_days": row["approved_days"], "approved_hours": row["approved_hours"],
            "normal_hours": row.get("normal_hours", 0), "overtime_hours": row.get("overtime_hours", 0),
            "earned_amount": row["earned_amount"],
            "adjustments": adj_list,
            "bonuses_amount": round(total_bonuses, 2),
            "deductions_amount": round(total_deductions, 2),
            "previously_paid": row["previously_paid"],
            "paid_now_amount": round(paid_now, 2),
            "remaining_after_payment": remaining,
            **_r113_fields(row),
            "month_end_roundup": bool(row.get("month_end_roundup")),   # for the validation below
            **roundup,                                     # FIX-PAY-06 / Р115
            "sites": row.get("sites", []), "notes": ovr.notes,
            "day_cells": day_cells,
            "selected_report_ids": selected_report_ids,
            **_frozen_fix_pay_03(row),   # FIX-PAY-03: day-rate dates / akord amounts / blocked
        }
        _validate_no_overpayment(frozen_row)
        frozen_row.pop("month_end_roundup", None)
        employee_rows.append(frozen_row)
        grand["earned"] += row["earned_amount"]
        grand["bonuses"] += total_bonuses
        grand["deductions"] += total_deductions
        grand["paid"] += paid_now
        grand["remaining"] += remaining
        grand["roundup"] = grand.get("roundup", 0) + roundup.get("roundup_amount", 0)

    new_version = (run.get("version") or 1) + 1
    history_entry = {
        "version": new_version,
        "action": "updated",
        "changed_by": user["id"],
        "changed_at": now,
        "reason": data.note or "",
        "totals_snapshot": {
            "earned": round(grand["earned"], 2),
            "paid": round(grand["paid"], 2),
            "remaining": round(grand["remaining"], 2),
        },
    }

    # R0-06: written only while still editable, unpaid and free; takes the op lock
    # (R0-06-C01) until the slips and sync_on_confirm below are done.
    lock = _op_lock("update", user, now)
    res = await tenant.pay_runs.update_one(
        {"id": run_id, "org_id": org_id, "status": {"$in": ["draft", "reopened"]}, "paid_at": None,
         "op_lock": None}, {
        "$set": {
            "op_lock": lock,
            "employee_rows": employee_rows,
            "version": new_version,
            "status": data.status if data.status in ("draft", "confirmed") else run["status"],
            "confirmed_at": now if data.status == "confirmed" else run.get("confirmed_at"),
            "totals": {
                "employees": len(employee_rows),
                "hours": round(sum(r["approved_hours"] for r in employee_rows), 1),
                "earned": round(grand["earned"], 2),
                "bonuses": round(grand["bonuses"], 2),
                "deductions": round(grand["deductions"], 2),
                "paid": round(grand["paid"], 2),
                "remaining": round(grand["remaining"], 2),
                "roundup": round(grand.get("roundup", 0), 2),    # FIX-PAY-06 / Р115
            },
            "note": data.note,
            "updated_at": now,
        },
        "$push": {"history": history_entry},
    })
    if res.matched_count == 0:
        raise await _conflict(tenant, org_id, run_id, PAID_RUN_LOCKED)

    # Generate slips if confirming
    if data.status == "confirmed":
        # Delete old slips for this run
        await tenant.payment_slips.delete_many({"pay_run_id": run_id, "org_id": org_id})
        slip_counter = await tenant.payment_slips.count_documents({"org_id": org_id})
        slips = []
        week_num = run.get("week_number", 0)
        for er in employee_rows:
            report_lines = _build_report_lines(er)
            slip_counter += 1
            slips.append({
                "id": str(uuid.uuid4()), "org_id": org_id,
                "slip_number": f"SL-{slip_counter:05d}",
                "pay_run_id": run_id, "pay_run_number": run.get("number", ""),
                "employee_id": er["employee_id"],
                "first_name": er["first_name"], "last_name": er["last_name"],
                "position": er.get("position", ""), "pay_type": er.get("pay_type", ""),
                "payment_schedule": er.get("payment_schedule", ""),
                "period_start": data.period_start, "period_end": data.period_end,
                "week_number": week_num,
                "approved_days": er["approved_days"], "approved_hours": er["approved_hours"],
                "normal_hours": er.get("normal_hours", 0), "overtime_hours": er.get("overtime_hours", 0),
                "downtime_hours": er.get("downtime_hours", 0),       # PR 4 / Р151
                "downtime_amount": er.get("downtime_amount", 0),
                "frozen_hourly_rate": er["frozen_hourly_rate"],
                "earned_amount": er["earned_amount"],
                "adjustments": er.get("adjustments", []),
                "bonuses_amount": er.get("bonuses_amount", 0),
                "deductions_amount": er.get("deductions_amount", 0),
                "previously_paid": er.get("previously_paid", 0),
                "paid_now_amount": er["paid_now_amount"],
                "remaining_after_payment": er["remaining_after_payment"],
                **{k: er[k] for k in ("payout_rule", "carry_in", "roundup_rule", "roundup_amount")
                   if k in er},   # Р113 / Р115
                "sites": er.get("sites", []),
                "selected_report_ids": er.get("selected_report_ids", []),
                "report_lines": report_lines,
                "report_line_count": len(report_lines),
                "status": "confirmed", "paid_at": None, "created_at": now,
            })
        if slips:
            await tenant.payment_slips.insert_many(slips)

    # Sync downstream on re-confirm
    if data.status == "confirmed":
        updated_run = await tenant.pay_runs.find_one({"id": run_id}, {"_id": 0})
        await sync_on_confirm(updated_run, org_id, user["id"])

    await _release_op_lock(tenant, org_id, run_id, lock)
    updated = await tenant.pay_runs.find_one({"id": run_id}, {"_id": 0})
    return updated


# ── Reopen ─────────────────────────────────────────────────────────

@router.post("/pay-runs/{run_id}/reopen")
async def reopen_pay_run(run_id: str, data: PayRunReopenInput, user: dict = Depends(get_current_user)):
    """Reopen entire batch or specific employee rows."""
    tenant = _tenant(user)
    if user["role"] not in ["Admin", "Owner"]:
        raise HTTPException(status_code=403, detail="Only Admin/Owner")
    org_id = user["org_id"]
    run = await tenant.pay_runs.find_one({"id": run_id, "org_id": org_id})
    if not run:
        raise HTTPException(status_code=404, detail="Not found")
    if _ever_paid(run):
        raise HTTPException(status_code=409, detail=PAID_RUN_LOCKED)
    if run.get("status") == "cancelled":
        raise HTTPException(status_code=400, detail="Cannot reopen cancelled batch")
    if run.get("op_lock"):
        raise HTTPException(status_code=409, detail=_busy_detail(run))

    now = datetime.now(timezone.utc).isoformat()
    new_version = (run.get("version") or 1) + 1
    reopen_all = len(data.employee_ids) == 0

    employee_rows = run.get("employee_rows", [])
    reopened_count = 0
    for er in employee_rows:
        if reopen_all or er["employee_id"] in data.employee_ids:
            er["row_status"] = "reopened"
            reopened_count += 1

    history_entry = {
        "version": new_version,
        "action": "reopened_all" if reopen_all else "reopened_rows",
        "changed_by": user["id"],
        "changed_at": now,
        "reason": data.reason,
        "reopened_employees": data.employee_ids if not reopen_all else ["ALL"],
        "totals_snapshot": run.get("totals", {}),
    }

    new_status = "reopened" if reopen_all else run.get("status", "confirmed")

    # R0-06: written only while unpaid, not cancelled and free; takes the op lock
    # (R0-06-C01) until the slips and sync_on_reopen below are done.
    lock = _op_lock("reopen", user, now)
    res = await tenant.pay_runs.update_one(
        {"id": run_id, "org_id": org_id, "status": {"$nin": ["cancelled", *PAYMENT_STARTED]},
         "paid_at": None, "op_lock": None}, {
        "$set": {
            "op_lock": lock,
            "status": new_status,
            "version": new_version,
            "employee_rows": employee_rows,
            "updated_at": now,
        },
        "$push": {"history": history_entry},
    })
    if res.matched_count == 0:
        raise await _conflict(tenant, org_id, run_id, PAID_RUN_LOCKED)

    # Mark affected slips as superseded
    if reopen_all:
        await tenant.payment_slips.update_many(
            {"pay_run_id": run_id, "org_id": org_id},
            {"$set": {"status": "superseded"}},
        )
    elif data.employee_ids:
        await tenant.payment_slips.update_many(
            {"pay_run_id": run_id, "org_id": org_id, "employee_id": {"$in": data.employee_ids}},
            {"$set": {"status": "superseded"}},
        )

    # Sync reopen downstream
    await sync_on_reopen(run, org_id, data.employee_ids if not reopen_all else None)

    await _release_op_lock(tenant, org_id, run_id, lock)
    return {"ok": True, "status": new_status, "reopened_count": reopened_count, "version": new_version}


# ── History ────────────────────────────────────────────────────────

@router.get("/pay-runs/{run_id}/history")
async def get_pay_run_history(
    run_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.pay_run_history.read", module=None, resource_type="pay_run_history")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    run = await tenant.pay_runs.find_one(
        {"id": run_id, "org_id": user["org_id"]},
        {"_id": 0, "id": 1, "number": 1, "version": 1, "status": 1, "history": 1},
    )
    if not run:
        raise HTTPException(status_code=404, detail="Not found")
    return {"id": run["id"], "number": run.get("number"), "version": run.get("version", 1),
            "status": run.get("status"), "history": run.get("history", [])}



# ── Allocations ────────────────────────────────────────────────────

@router.get("/pay-runs/{run_id}/allocations")
async def get_pay_run_allocations(
    run_id: str,
    _sec02: dict = Depends(require_finance_read(
        "finance.pay_run_allocation.read", module=None, resource_type="pay_run_allocation")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    """Get allocation breakdown for a pay run — by employee, day, site."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    allocs = await tenant.pay_run_allocations.find(
        {"org_id": org_id, "pay_run_id": run_id}, {"_id": 0}
    ).to_list(200)

    # Also get allocation_summary from the run itself
    run = await tenant.pay_runs.find_one(
        {"id": run_id, "org_id": org_id},
        {"_id": 0, "allocation_summary": 1},
    )

    total_paid = round(sum(a.get("paid_now_amount", 0) for a in allocs), 2)
    total_remaining = round(sum(a.get("remaining_carry_forward", 0) for a in allocs), 2)

    return {
        "pay_run_id": run_id,
        "employees": allocs,
        "site_summary": (run or {}).get("allocation_summary", []),
        "total_paid": total_paid,
        "total_remaining": total_remaining,
    }


# ── Payment Slips ──────────────────────────────────────────────────

@router.get("/payment-slips")
async def list_payment_slips(
    user: dict = Depends(get_current_user),
    employee_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    tenant = _tenant(user)
    org_id = user["org_id"]
    # Сигурност: техникът вижда само своите фишове; платежни роли (Admin/Owner/Accountant) — всички; други — забранено.
    if user["role"] == "Technician":
        employee_id = user["id"]
    elif user["role"] not in ("Admin", "Owner", "Accountant"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    q = {"org_id": org_id, "archived": {"$ne": True}}
    if employee_id:
        q["employee_id"] = employee_id
    if status:
        # R0-06-C02: filter on the EFFECTIVE status (paid only with a completed Pay Run).
        q.update(await slip_status_clause(tenant, [status]))
    total = await tenant.payment_slips.count_documents(q)
    slips = await tenant.payment_slips.find(
        q, {"_id": 0},
    ).sort("created_at", -1).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    slips = await effective_slips(tenant, slips)
    return {"items": slips, "total": total, "page": page, "page_size": page_size}


@router.get("/payment-slips/{slip_id}")
async def get_payment_slip(slip_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    slip = await tenant.payment_slips.find_one(
        {"id": slip_id, "org_id": user["org_id"]}, {"_id": 0}
    )
    if not slip:
        raise HTTPException(status_code=404, detail="Slip not found")
    # Сигурност: техникът вижда само своя фиш; невалидни роли — забранено.
    if user["role"] == "Technician":
        if slip.get("employee_id") != user["id"]:
            raise HTTPException(status_code=404, detail="Slip not found")
    elif user["role"] not in ("Admin", "Owner", "Accountant"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    return await effective_slip_one(tenant, slip)


@router.get("/payment-slips/{slip_id}/pdf")
async def export_slip_pdf(slip_id: str, user: dict = Depends(get_current_user)):
    """Generate printable PDF payment slip."""
    tenant = _tenant(user)
    from fastapi.responses import StreamingResponse
    import io

    org_id = user["org_id"]
    slip = await tenant.payment_slips.find_one({"id": slip_id, "org_id": org_id}, {"_id": 0})
    if not slip:
        raise HTTPException(status_code=404, detail="Slip not found")
    slip = await effective_slip_one(tenant, slip)   # R0-06-C02: no paid date unless completed

    org = await tenant.own_organization({"_id": 0, "name": 1, "eik": 1, "address": 1, "city": 1})
    org_name = (org or {}).get("name", "")

    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        # Register Cyrillic font
        import os
        font_path = os.path.join(os.path.dirname(__file__), "..", "..", "artifacts", "DejaVuSans.ttf")
        if not os.path.exists(font_path):
            font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        if os.path.exists(font_path):
            pdfmetrics.registerFont(TTFont("DejaVu", font_path))
            font_name = "DejaVu"
        else:
            font_name = "Helvetica"

        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=A4)
        w, h = A4

        def t(x, y, text, size=10, bold=False):
            fn = font_name
            c.setFont(fn, size)
            c.drawString(x * mm, (h - y * mm), str(text))

        def line(y):
            c.setStrokeColorRGB(0.3, 0.3, 0.3)
            c.line(15 * mm, h - y * mm, (w - 15 * mm), h - y * mm)

        # Header
        t(15, 20, org_name, 14)
        t(15, 27, f"ФИШ ЗА ЗАПЛАТА  №{slip.get('slip_number', '')}", 12)
        t(w / mm - 60, 27, f"Дата: {(slip.get('paid_at') or slip.get('created_at', ''))[:10]}", 9)

        line(32)

        # Employee info
        t(15, 40, f"Служител: {slip.get('first_name', '')} {slip.get('last_name', '')}", 11)
        t(15, 47, f"Длъжност: {slip.get('position', '—')}", 9)
        t(100, 40, f"Тип: {slip.get('pay_type', '')}", 9)
        t(100, 47, f"График: {slip.get('payment_schedule', '—')}", 9)

        line(52)

        # Period
        t(15, 58, f"Период: {slip.get('period_start', '')} — {slip.get('period_end', '')}", 10)
        t(100, 58, f"Седмица №: {slip.get('week_number', '—')}", 10)

        # Work summary
        t(15, 68, f"Работни дни: {slip.get('approved_days', 0)}", 10)
        t(70, 68, f"Часове: {slip.get('approved_hours', 0)}", 10)
        t(120, 68, f"Ставка: {slip.get('frozen_hourly_rate', 0)} EUR/ч", 10)

        line(73)

        # Calculation
        y = 82
        t(15, y, "ИЗЧИСЛЕНИЕ:", 10)
        y += 8
        t(20, y, "Изработено:", 10)
        t(120, y, f"{slip.get('earned_amount', 0):.2f} EUR", 10)

        if slip.get("adjustments"):
            for adj in slip["adjustments"]:
                y += 7
                prefix = "+" if adj.get("type") == "bonus" else "-"
                t(20, y, f"  {adj.get('title', adj.get('type', ''))}: {adj.get('note', '')}", 9)
                t(120, y, f"{prefix}{adj.get('amount', 0):.2f} EUR", 9)

        if slip.get("bonuses_amount", 0) > 0:
            y += 7
            t(20, y, "Бонуси:", 10)
            t(120, y, f"+{slip['bonuses_amount']:.2f} EUR", 10)

        if slip.get("deductions_amount", 0) > 0:
            y += 7
            t(20, y, "Удръжки:", 10)
            t(120, y, f"-{slip['deductions_amount']:.2f} EUR", 10)

        if slip.get("previously_paid", 0) > 0:
            y += 7
            t(20, y, "Вече платено:", 10)
            t(120, y, f"-{slip['previously_paid']:.2f} EUR", 10)

        y += 3
        line(y)
        y += 8
        t(20, y, "ПЛАТЕНО С ТОЗИ ФИШ:", 11)
        t(120, y, f"{slip.get('paid_now_amount', 0):.2f} EUR", 11)
        y += 8
        t(20, y, "ОСТАТЪК СЛЕД ПЛАЩАНЕТО:", 10)
        t(120, y, f"{slip.get('remaining_after_payment', 0):.2f} EUR", 10)

        # Sites
        if slip.get("sites"):
            y += 12
            t(15, y, f"Обекти: {', '.join(slip['sites'])}", 9)

        # Signatures
        y += 25
        line(y)
        y += 10
        t(20, y, "Работодател: _______________", 10)
        t(110, y, "Служител: _______________", 10)

        y += 15
        t(15, y, "Формула: Остатък = Изработено + Бонуси - Удръжки - Вече платено - Платено сега", 8)

        c.save()
        buf.seek(0)

        filename = f"fish_{slip.get('slip_number', 'unknown')}.pdf"
        return StreamingResponse(buf, media_type="application/pdf",
                                 headers={"Content-Disposition": f"inline; filename={filename}"})

    except ImportError:
        raise HTTPException(status_code=500, detail="PDF library not available")


# ── Payroll Weeks (calendar view) ──────────────────────────────────

@router.get("/payroll-weeks")
async def get_payroll_weeks(
    _sec02: dict = Depends(require_finance_read(
        "finance.payroll_week.read", module=None, resource_type="payroll_week")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user),
    employee_id: Optional[str] = None,
    month: Optional[str] = None,
    status: Optional[str] = None,
    only_unpaid: bool = False,
):
    """
    Payroll weeks view: all pay run rows grouped by week + unmatched approved weeks.
    """
    tenant = _tenant(user)
    org_id = user["org_id"]

    q = {"org_id": org_id, "archived": {"$ne": True}}
    if status:
        q["status"] = status
    runs = await tenant.pay_runs.find(q, {"_id": 0}).sort("period_start", -1).to_list(200)

    # Flatten: one row per employee per pay run
    rows = []
    for run in runs:
        for er in run.get("employee_rows", []):
            if employee_id and er.get("employee_id") != employee_id:
                continue
            if month:
                ps = run.get("period_start", "")
                pe = run.get("period_end", "")
                month_start = month + "-01"
                # Last day of month
                y, m = int(month[:4]), int(month[5:7])
                import calendar as cal_mod
                month_end = f"{month}-{cal_mod.monthrange(y, m)[1]:02d}"
                # Check overlap: period overlaps month
                if pe < month_start or ps > month_end:
                    continue

            row = {
                "pay_run_id": run["id"],
                "pay_run_number": run.get("number", ""),
                "run_type": run.get("run_type", ""),
                "period_start": run.get("period_start", ""),
                "period_end": run.get("period_end", ""),
                "week_number": run.get("week_number"),
                "run_status": run.get("status", ""),
                "paid_at": run.get("paid_at"),
                "employee_id": er.get("employee_id", ""),
                "first_name": er.get("first_name", ""),
                "last_name": er.get("last_name", ""),
                "position": er.get("position", ""),
                "pay_type": er.get("pay_type", ""),
                "approved_days": er.get("approved_days", 0),
                "approved_hours": er.get("approved_hours", 0),
                "earned_amount": er.get("earned_amount", 0),
                "bonuses_amount": er.get("bonuses_amount", 0),
                "deductions_amount": er.get("deductions_amount", 0),
                "previously_paid": er.get("previously_paid", 0),
                "paid_now_amount": er.get("paid_now_amount", 0),
                "remaining_after_payment": er.get("remaining_after_payment", 0),
                "adjustments": er.get("adjustments", []),
                "sites": er.get("sites", []),
            }

            if only_unpaid and row["run_status"] == "paid":
                continue

            # Find associated slip
            slip = await tenant.payment_slips.find_one(
                {"org_id": org_id, "pay_run_id": run["id"], "employee_id": er["employee_id"]},
                {"_id": 0, "id": 1, "slip_number": 1, "status": 1, "pay_run_id": 1},
            )
            # R0-06-C02: the parent run is this row's run — same effective-status rule.
            slip = effective_slip(slip, run.get("status")) if slip else None
            row["slip_id"] = slip["id"] if slip else None
            row["slip_number"] = slip["slip_number"] if slip else None
            row["slip_status"] = slip["status"] if slip else None

            rows.append(row)

    return {
        "items": rows,
        "total": len(rows),
    }
