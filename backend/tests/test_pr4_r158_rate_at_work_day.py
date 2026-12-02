"""
PR 4 / Р158 (Krum 03.12.2026, „Ставката към деня на работа") — an approved line is valued at
the worker's rate when it was approved, also while it is still unpaid. A later change of the
profile rate does not change it (Krum: March at 10 €/h, from May 12 €/h → the March hours stay
at 10 €/h). Akord stays approved quantity × unit price (FIX-PAY-03 B, unchanged).

* approve at 10, change the profile to 12 → pay run preview, reader, P&L and the paid run: 10;
* a line approved after the change: 12 (one run holding both: two rate parts, each as approved);
* a reset + re-approval takes the rate at the new approval;
* a line approved before Р158 (no snapshot) falls back to today's profile — old-data debt (ОП-2).

Every pay type with a rate: Hourly, Daily, Monthly (Р110 per hour).

    PYTHONPATH=. pytest tests/test_pr4_r158_rate_at_work_day.py -v --noconftest -p no:cacheprovider
"""
import pytest

from tests.test_fix_pay_03_payrun_flow028 import flat_line, reader
from tests.test_lab_r96_money_rules import generate, pay, pnl, row_of
from tests.test_lab_r96_rules import (
    ORG, P, W0, W1, W2, YESTERDAY, approve, backend, headers, run)

__all__ = ["backend"]

# pay type: (worker, the rate field, the rate at approval, the rate after, 8 h then, 8 h after)
TYPES = {
    "hourly": (W0, {"hourly_rate": 10}, {"hourly_rate": 12}, 80, 96),
    "daily": (W1, {"daily_rate": 100}, {"daily_rate": 120}, 100, 120),
    "monthly": (W2, {"monthly_salary": 1760}, {"monthly_salary": 2112}, 80, 96),   # ÷ 22 ÷ 8 = 10 / 12
}


async def _approved(c, op, lid, wid, day=None):
    await flat_line(op, lid, wid, P, 8, status="Submitted")
    if day:
        await op.employee_daily_reports.update_one({"id": lid}, {"$set": {"date": day}})
    r = await approve(c, lid, who="admin")
    assert r.status_code == 200, r.text


async def _cost(wid):
    return {ln["line_id"]: ln["cost"] for ln in await reader().labor_lines(ORG, worker_id=wid)}


@pytest.mark.parametrize("ptype", list(TYPES))
def test_r158_approved_line_keeps_the_rate_of_its_approval(monkeypatch, backend, ptype):
    wid, before, after, then, now = TYPES[ptype]

    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": wid}, {"$set": before})
        await _approved(c, op, "ln-r158", wid)
        snap = (await op.employee_daily_reports.find_one({"id": "ln-r158"}, {"_id": 0}))["rate_snapshot"]
        assert snap["rule"] == "R158" and all(snap[k] == v for k, v in before.items())
        await op.employee_profiles.update_one({"user_id": wid}, {"$set": after})   # the rate changes
        w = row_of(await generate(c), wid)
        assert w["earned_amount"] == then, w["earned_formula"]           # pay run preview
        assert await _cost(wid) == {"ln-r158": then}                     # reader
        assert (await pnl(c))["labor_cost"] == then                      # P&L
        run_id = await pay(c, wid, then)
        fr = (await op.pay_runs.find_one({"id": run_id}, {"_id": 0}))["employee_rows"][0]
        assert (fr["earned_amount"], fr["rate_basis"]) == (then, "R158")
        assert await _cost(wid) == {"ln-r158": then}                     # paid: what was paid
        assert (await pnl(c))["labor_cost"] == then
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("ptype", list(TYPES))
def test_r158_a_line_approved_after_the_change_takes_the_new_rate(monkeypatch, backend, ptype):
    wid, before, after, then, now = TYPES[ptype]

    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": wid}, {"$set": before})
        await _approved(c, op, "ln-old", wid, day=YESTERDAY)
        await op.employee_profiles.update_one({"user_id": wid}, {"$set": after})
        await _approved(c, op, "ln-new", wid)
        w = row_of(await generate(c), wid)
        assert w["earned_amount"] == then + now, w["earned_formula"]     # two rate parts
        assert await _cost(wid) == {"ln-old": then, "ln-new": now}
        assert (await pnl(c))["labor_cost"] == then + now
        run_id = await pay(c, wid, then + now)
        fr = (await op.pay_runs.find_one({"id": run_id}, {"_id": 0}))["employee_rows"][0]
        assert fr["earned_amount"] == then + now
        assert sorted(tuple(p["line_ids"]) for p in fr["rate_parts"]) == [("ln-new",), ("ln-old",)]
        # the paid lines keep what each was paid with — even after one more change of the rate
        await op.employee_profiles.update_one({"user_id": wid}, {"$set": {k: v * 3 for k, v in after.items()}})
        assert await _cost(wid) == {"ln-old": then, "ln-new": now}
        assert (await pnl(c))["labor_cost"] == then + now
    run(monkeypatch, backend, scenario)


def test_r158_reapproval_takes_the_rate_of_the_new_approval(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": W0}, {"$set": {"hourly_rate": 10}})
        await _approved(c, op, "ln-re", W0)
        await op.employee_profiles.update_one({"user_id": W0}, {"$set": {"hourly_rate": 12}})
        assert await _cost(W0) == {"ln-re": 80}
        r = await c.post("/api/daily-reports/ln-re/reset", headers=headers("admin"))   # correction
        assert r.status_code == 200, r.text
        assert (await approve(c, "ln-re", who="admin")).status_code == 200
        assert await _cost(W0) == {"ln-re": 96}
        assert row_of(await generate(c), W0)["earned_amount"] == 96
    run(monkeypatch, backend, scenario)


def test_r158_line_approved_before_the_snapshot_falls_back_to_todays_profile(monkeypatch, backend):
    """ОП-2 debt (no migration): a line approved before Р158 has no ``rate_snapshot`` — it is
    costed with today's profile, as before."""
    async def scenario(c, op):
        await flat_line(op, "ln-legacy", W0, P, 8)                       # approved, no snapshot
        await op.employee_profiles.update_one({"user_id": W0}, {"$set": {"hourly_rate": 15}})
        assert await _cost(W0) == {"ln-legacy": 120}
        assert row_of(await generate(c), W0)["earned_amount"] == 120
    run(monkeypatch, backend, scenario)


def test_r158_a_changed_pay_type_falls_back_to_todays_profile(monkeypatch, backend):
    """The snapshot holds the rates of a pay type; when the worker's pay type itself changed,
    the line is costed with today's profile (no mixing of two formulas in one row)."""
    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": W0}, {"$set": {"hourly_rate": 10}})
        await _approved(c, op, "ln-pt", W0)
        await op.employee_profiles.update_one({"user_id": W0}, {"$set": {"pay_type": "Daily", "daily_rate": 110}})
        assert await _cost(W0) == {"ln-pt": 110}
    run(monkeypatch, backend, scenario)
