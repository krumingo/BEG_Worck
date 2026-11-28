"""
FIX-PAY-04 / Р110 (Krum 28.11.2026) — a monthly salary is accounted PER HOUR.

Krum: „При започване на работа определям заплатата, деля я на 22 работни дни, така определям
заплата на ден, после деля на 8 и определям на час, после всичко се отчита на час."

* hourly rate = salary ÷ working days (``working_days_per_month``, 22) ÷ 8 — 2200 → 100 €/day →
  12.50 €/h; earned = approved hours × 12.50, not "a full day for any hours";
* overtime per Р108 on that rate: 9 h without an approved coefficient → 9 × 12.50 = 112.50; with
  an approved 1.5 → 8 × 12.50 + 1 × 12.50 × 1.5 = 118.75;
* two pay runs on one day (4 h + 4 h) → 50 + 50 (no double, no loss);
* the pay run == the reader == P&L in every case, before and after payment;
* daily wage (надница) unchanged: 110 once per day; hourly unchanged;
* a monthly row paid BEFORE Р110 (no ``salary_rule``) keeps what it paid.

Same harness as ``test_lab_r96_rules.py`` (W0 hourly 12, W1 daily 110, W2 monthly 2200 / 22 d;
mongomock and, with ``W0_03_REAL_MONGO_URL``, a real disposable MongoDB).

    PYTHONPATH=. pytest tests/test_fix_pay_04_monthly_hourly.py -v --noconftest -p no:cacheprovider
"""
import pytest

from tests.test_fix_pay_03_payrun_flow028 import by_project, flat_line
from tests.test_lab_r96_money_rules import generate, pay, pnl, row_of
from tests.test_lab_r96_rules import P, P2, TODAY, W0, W1, W2, backend, run

__all__ = ["backend"]

COEF = {"overtime_coefficient": 1.5, "overtime_reason": "извънреден труд, одобрен",
        "regular_hours": 8, "overtime_hours": 1}

CASES = {
    # case: (hours, approved coefficient fields, expected)
    "8h": (8, None, 100.0),                 # 8 × 12.50
    "4h": (4, None, 50.0),                  # 4 × 12.50 (was 100: a full day)
    "9h_no_coefficient": (9, None, 112.5),  # 9 × 12.50 (was 100)
    "9h_coefficient_1.5": (9, COEF, 118.75),   # 8 × 12.50 + 1 × 12.50 × 1.5
}


@pytest.mark.parametrize("case", list(CASES))
def test_monthly_salary_is_paid_per_hour(monkeypatch, backend, case):
    hours, coef, expected = CASES[case]

    async def scenario(c, op):
        await flat_line(op, "ln-m", W2, P, hours)
        if coef:
            await op.employee_daily_reports.update_one({"id": "ln-m"}, {"$set": coef})
        w = row_of(await generate(c), W2)
        assert (w["approved_hours"], w["earned_amount"]) == (hours, expected), w["earned_formula"]
        assert w["hourly_rate"] == 12.5
        assert await by_project(W2) == {P: expected}              # reader == pay run
        assert (await pnl(c))["labor_cost"] == expected           # P&L == pay run
        await pay(c, W2, expected)
        assert await by_project(W2) == {P: expected}              # paid: what was paid
        assert (await pnl(c))["labor_cost"] == expected
        assert row_of(await generate(c), W2) is None
    run(monkeypatch, backend, scenario)


def test_monthly_two_pay_runs_same_day_four_plus_four(monkeypatch, backend):
    """4 h on P paid in run 1 (50), then 4 h on P2 the same day → run 2 earns 50 (not 0, not
    100); the day costs 100 in total, P 50 / P2 50; the run 2 row is marked ``salary_rule``."""
    async def scenario(c, op):
        await flat_line(op, "ln-p", W2, P, 4)
        assert row_of(await generate(c), W2)["earned_amount"] == 50
        await pay(c, W2, 50)
        await flat_line(op, "ln-p2", W2, P2, 4, created="T15:00:00")
        w = row_of(await generate(c), W2)
        assert (w["approved_hours"], w["earned_amount"], w["already_paid_dates"]) == (4, 50, [])
        run2 = await pay(c, W2, 50)
        doc = await op.pay_runs.find_one({"id": run2}, {"_id": 0})
        assert doc["employee_rows"][0]["salary_rule"] == "R110"
        cost = await by_project(W2)
        assert cost == {P: 50, P2: 50} and round(sum(cost.values()), 2) == 100
        assert (await pnl(c))["labor_cost"] == 50                 # P&L of P == reader
        assert row_of(await generate(c), W2) is None              # nothing left, no double
    run(monkeypatch, backend, scenario)


def test_daily_wage_unchanged_day_once(monkeypatch, backend):
    """Надница 110: 4 h paid 110 in run 1; 4 h more the same day → run 2 earns 0; 110 in total."""
    async def scenario(c, op):
        await flat_line(op, "ln-p", W1, P, 4)
        assert row_of(await generate(c), W1)["earned_amount"] == 110
        await pay(c, W1, 110)
        await flat_line(op, "ln-p2", W1, P2, 4, created="T15:00:00")
        w = row_of(await generate(c), W1)
        assert (w["earned_amount"], w["already_paid_dates"]) == (0, [TODAY])
        assert round(sum((await by_project(W1)).values()), 2) == 110
    run(monkeypatch, backend, scenario)


def test_hourly_unchanged(monkeypatch, backend):
    """Hourly 12: 4 h + 4 h in two runs → 48 + 48."""
    async def scenario(c, op):
        await flat_line(op, "ln-p", W0, P, 4)
        await pay(c, W0, 48)
        await flat_line(op, "ln-p2", W0, P2, 4, created="T15:00:00")
        assert row_of(await generate(c), W0)["earned_amount"] == 48
        await pay(c, W0, 48)
        assert await by_project(W0) == {P: 48, P2: 48}
    run(monkeypatch, backend, scenario)


def test_monthly_row_paid_before_r110_keeps_what_it_paid(monkeypatch, backend):
    """A monthly pay run row written before Р110 (no ``salary_rule``) that paid a full day 100
    for 4 h: the reader still costs 100 — existing paid data is not changed."""
    async def scenario(c, op):
        await flat_line(op, "ln-p", W2, P, 4)
        rid = await pay(c, W2, 50)
        await op.pay_runs.update_one({"id": rid}, {
            "$set": {"employee_rows.0.earned_amount": 100, "employee_rows.0.paid_now_amount": 100},
            "$unset": {"employee_rows.0.salary_rule": ""}})
        assert await by_project(W2) == {P: 100}
        assert (await pnl(c))["labor_cost"] == 100
    run(monkeypatch, backend, scenario)


def test_mixed_with_salary_is_paid_per_hour(monkeypatch, backend):
    """Mixed profile with a monthly salary 2200 / 22: its monthly part per hour — 4 h → 50."""
    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": W2}, {"$set": {"pay_type": "Mixed"}})
        await flat_line(op, "ln-m", W2, P, 4)
        assert row_of(await generate(c), W2)["earned_amount"] == 50
        assert await by_project(W2) == {P: 50}
        await pay(c, W2, 50)
        assert await by_project(W2) == {P: 50}
    run(monkeypatch, backend, scenario)
