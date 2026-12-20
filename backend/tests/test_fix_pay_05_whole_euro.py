"""
FIX-PAY-05 / Р113 (Krum 28.11.2026) — wages are paid in whole euros, the cents carry.

Krum: „Заплатите на работниците гледам винаги да са закръглени да няма стотинки" and
„Плащаме на седмица така че на точни суми и най накрая остатък е най добре".

* earned stays exact (Р110: 2000 € ÷ 22 ÷ 8 × hours) — the labor cost / P&L is that amount;
* a pay run pays at most (earned + remainder carried in) rounded DOWN to a whole euro;
  a payment with cents, or above that, is refused (400);
* the cents left are the worker's remainder (``remaining_after_payment``), carried into his
  next pay run (``carry_in``) — derived from the pay run rows (earned vs paid), not a ledger;
* Σ paid + the last remainder == Σ earned; a remainder crossing 1 € adds a euro;
* only a PAID run carries (R0-06: paid once — a second mark-paid is 409, no double remainder);
* rows written before Р113 (no ``payout_rule``) carry nothing;
* every pay type (Hourly, Daily, Monthly, Akord).

Same harness as ``test_lab_r96_rules.py`` (mongomock and, with ``W0_03_REAL_MONGO_URL``, a
real disposable MongoDB).

    PYTHONPATH=. pytest tests/test_fix_pay_05_whole_euro.py -v --noconftest -p no:cacheprovider
"""
import uuid
from datetime import datetime, timedelta

import pytest

from tests.test_fix_pay_03_payrun_flow028 import W3, akord_worker, reader
from tests.test_lab_r96_money_rules import pnl
from tests.test_lab_r96_rules import A, ORG, P, TODAY, W0, W1, W2, backend, headers, run

__all__ = ["backend"]

# FIX-PAY-06 / Р115: fixed weeks (Wed 2 Sep 2026 …) that never end on a month end — a run whose
# period closes a month rounds the remainder UP (test_fix_pay_06); these weeks test Р113 alone.
# (Was TODAY − 34 days: on 28.11.2026 week 0 ended on 31.10, a month end.)
DAY0 = datetime(2026, 9, 2)
assert DAY0.strftime("%Y-%m-%d") < TODAY


def week(k):
    """Week k (0..3): five working days of 8 h, all before today."""
    start = DAY0 + timedelta(days=7 * k)
    days = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(5)]
    return start.strftime("%Y-%m-%d"), (start + timedelta(days=6)).strftime("%Y-%m-%d"), days


async def week_lines(op, wid, k, hours=8, days=5):
    _, _, dates = week(k)
    for i, d in enumerate(dates[:days]):
        await op.employee_daily_reports.insert_one({
            "id": "ln-%s-%d-%d" % (wid, k, i), "org_id": ORG, "worker_id": wid, "worker_name": wid,
            "date": d, "project_id": P, "smr_type": A, "hours": hours, "status": "APPROVED",
            "created_by": "tech", "approved_by": "admin", "created_at": d + "T10:00:00"})


async def gen(c, k):
    ps, pe, _ = week(k)
    r = await c.get("/api/pay-runs/generate", headers=headers("admin"),
                    params={"period_start": ps, "period_end": pe})
    assert r.status_code == 200, r.text
    return r.json()


def row(g, wid):
    rows = [r for r in g["rows"] if r["employee_id"] == wid]
    return rows[0] if rows else None


async def create(c, k, wid, amount, status="confirmed"):
    ps, pe, _ = week(k)
    return await c.post("/api/pay-runs", headers={**headers("admin"), "Idempotency-Key": uuid.uuid4().hex}, json={
        "run_type": "weekly", "period_start": ps, "period_end": pe,
        "rows": [{"employee_id": wid, "paid_now_amount": amount}], "status": status})


async def mark_paid(c, run_id):
    return await c.post("/api/pay-runs/%s/mark-paid" % run_id, headers=headers("admin"),
                        json={"payment_method": "cash", "payment_reference": "", "payment_note": "",
                              "account_id": "acc-lab-cash"})   # RC90 WP-04 / Р120


async def pay_week(c, op, k, wid):
    """Generate week k, pay the proposed whole euros, mark paid; returns the frozen row."""
    w = row(await gen(c, k), wid)
    r = await create(c, k, wid, w["payable_now"])
    assert r.status_code == 200, r.text
    rp = await mark_paid(c, r.json()["id"])
    assert rp.status_code == 200, rp.text
    doc = await op.pay_runs.find_one({"id": r.json()["id"]}, {"_id": 0})
    return w, doc["employee_rows"][0], r.json()["id"]


async def salary_outflows(op):
    return [p["amount"] async for p in op.finance_payments.find(
        {"org_id": ORG, "category": "Заплата"}, {"_id": 0, "amount": 1})]


async def monthly_2000(op):
    await op.employee_profiles.update_one({"user_id": W2}, {"$set": {"monthly_salary": 2000}})


# The 4-week example (Р113): 2000 €/month, 40 h a week → 454.55 € earned each week
FOUR_WEEKS = [
    # (earned, carry in, paid now, carry out)
    (454.55, 0.00, 454, 0.55),
    (454.55, 0.55, 455, 0.10),     # 0.55 + 0.55 crosses 1 € → one euro more
    (454.55, 0.10, 454, 0.65),
    (454.55, 0.65, 455, 0.20),
]


def test_monthly_2000_four_weeks_whole_euros_remainder_carried(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        for k in range(4):
            await week_lines(op, W2, k)
        got = []
        for k in range(4):
            w, fr, _ = await pay_week(c, op, k, W2)
            assert w["earned_amount"] == FOUR_WEEKS[k][0], w["earned_formula"]
            got.append((fr["earned_amount"], fr["carry_in"], fr["paid_now_amount"],
                        fr["remaining_after_payment"]))
            assert fr["payout_rule"] == "R113"
        assert got == FOUR_WEEKS
        earned = round(sum(g[0] for g in got), 2)
        paid = sum(g[2] for g in got)
        assert (earned, paid, got[-1][3]) == (1818.20, 1818, 0.20)
        assert round(paid + got[-1][3], 2) == earned                 # nothing lost, nothing extra
        # the money left only through the salary Outflows (FLOW-006), in whole euros
        assert sorted(await salary_outflows(op)) == sorted(g[2] for g in got)
        # P&L / labor cost: the exact earned amount, not what was paid
        assert (await pnl(c))["labor_cost"] == 1818.20
        lines = await reader().labor_lines(ORG, worker_id=W2)
        assert round(sum(ln["cost"] for ln in lines), 2) == 1818.20
        # the next run shows the 0.20 carried in; week 4 (30.09–06.10) contains the month end
        # 30.09, so since FIX-PAY-07 / Р116 it rounds the whole due UP: 0.20 + 91.11 → 92
        await week_lines(op, W2, 4, days=1)
        w5 = row(await gen(c, 4), W2)
        assert (w5["carry_in"], w5["remaining_after_payment"], w5["payable_now"]) == (0.2, 91.11, 92)
        assert w5["month_end_roundup"] is True
    run(monkeypatch, backend, scenario)


def test_paid_twice_does_not_double_the_remainder(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        await week_lines(op, W2, 0)
        await week_lines(op, W2, 1)
        _, fr, run_id = await pay_week(c, op, 0, W2)
        assert fr["remaining_after_payment"] == 0.55
        again = await mark_paid(c, run_id)
        assert again.status_code == 409, again.text                   # R0-06: paid once
        assert await salary_outflows(op) == [454]
        w = row(await gen(c, 1), W2)
        assert (w["carry_in"], w["payable_now"]) == (0.55, 455)        # not 1.10 / 456
    run(monkeypatch, backend, scenario)


def test_cents_or_more_than_rounded_down_are_refused(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        await week_lines(op, W2, 0)
        r = await create(c, 0, W2, 454.55)
        assert r.status_code == 400 and "цели евро" in r.text, r.text
        r = await create(c, 0, W2, 455)
        assert r.status_code == 400 and "rounded down" in r.text, r.text
        assert await op.pay_runs.count_documents({}) == 0
        r = await create(c, 0, W2, 400)                               # a partial payment: allowed
        assert r.status_code == 200, r.text
        assert r.json()["employee_rows"][0]["remaining_after_payment"] == 54.55
    run(monkeypatch, backend, scenario)


def test_only_a_paid_run_carries(monkeypatch, backend):
    """A confirmed (not yet paid) run carries nothing yet; once paid, the next run gets it."""
    async def scenario(c, op):
        await monthly_2000(op)
        for k in range(3):
            await week_lines(op, W2, k)
        r1 = await create(c, 0, W2, 454)
        assert r1.status_code == 200, r1.text
        w = row(await gen(c, 1), W2)
        assert w["carry_in"] == 0                                    # run 1 not paid yet
        _, fr2, _ = await pay_week(c, op, 1, W2)
        assert (fr2["carry_in"], fr2["paid_now_amount"]) == (0, 454)
        assert (await mark_paid(c, r1.json()["id"])).status_code == 200
        w3 = row(await gen(c, 2), W2)
        assert (w3["carry_in"], w3["payable_now"]) == (1.1, 455)     # both runs' 0.55
    run(monkeypatch, backend, scenario)


def test_row_before_r113_carries_nothing(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        await week_lines(op, W2, 0)
        await week_lines(op, W2, 1)
        _, _, run_id = await pay_week(c, op, 0, W2)
        await op.pay_runs.update_one({"id": run_id}, {"$unset": {
            "employee_rows.0.payout_rule": "", "employee_rows.0.carry_in": ""}})
        w = row(await gen(c, 1), W2)
        assert (w["carry_in"], w["payable_now"]) == (0, 454)
    run(monkeypatch, backend, scenario)


async def akord_line(op, k):
    """One approved akord line in week k: 13 m² × 6.87 €/m² = 89.31 € (FIX-PAY-03 (B))."""
    d = week(k)[2][0]
    lid = "ln-ak-%d" % k
    await op.employee_daily_reports.insert_one({
        "id": lid, "org_id": ORG, "worker_id": W3, "worker_name": W3, "date": d,
        "project_id": P, "smr_type": A, "hours": 8, "status": "APPROVED",
        "created_by": "tech", "approved_by": "admin", "created_at": d + "T10:00:00"})
    await op.labor_quantity_approvals.insert_one({
        "id": "lqa-%d" % k, "org_id": ORG, "report_id": lid, "entry_id": None,
        "report_version": 0, "worker_id": W3, "project_id": P, "date": d,
        "approved_quantity": 13, "unit": "m2", "execution_package_id": None,
        "labor_pay_type": "Akord", "piece_rate": 6.87, "status": "approved",
        "approved_by": "sm", "approved_at": d + "T18:00:00"})


PAY_TYPES = {
    # pay type: (worker, profile change, two weeks of (earned, carry in, paid, carry out))
    "hourly": (W0, {"hourly_rate": 12.37}, [(494.8, 0, 494, 0.8), (494.8, 0.8, 495, 0.6)]),
    "daily": (W1, {"daily_rate": 110.55}, [(552.75, 0, 552, 0.75), (552.75, 0.75, 553, 0.5)]),
    "monthly": (W2, {"monthly_salary": 2000}, [(454.55, 0, 454, 0.55), (454.55, 0.55, 455, 0.1)]),
}


@pytest.mark.parametrize("ptype", list(PAY_TYPES))
def test_every_pay_type_pays_whole_euros(monkeypatch, backend, ptype):
    wid, change, expected = PAY_TYPES[ptype]

    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": wid}, {"$set": change})
        for k in range(2):
            await week_lines(op, wid, k)
        got = []
        for k in range(2):
            _, fr, _ = await pay_week(c, op, k, wid)
            got.append((fr["earned_amount"], fr["carry_in"], fr["paid_now_amount"],
                        fr["remaining_after_payment"]))
        assert got == expected
        exact = round(sum(e[0] for e in expected), 2)
        assert (await pnl(c))["labor_cost"] == exact                 # P&L: exact earned
    run(monkeypatch, backend, scenario)


def test_akord_pays_whole_euros(monkeypatch, backend):
    """13 m² × 6.87 €/m² = 89.31 a week → 89 + 0.31, then 89.62 → 89 + 0.62."""
    async def scenario(c, op):
        await akord_worker(op)
        await akord_line(op, 0)
        await akord_line(op, 1)
        got = []
        for k in range(2):
            _, fr, _ = await pay_week(c, op, k, W3)
            got.append((fr["earned_amount"], fr["carry_in"], fr["paid_now_amount"],
                        fr["remaining_after_payment"]))
        assert got == [(89.31, 0, 89, 0.31), (89.31, 0.31, 89, 0.62)]
        assert (await pnl(c))["labor_cost"] == 178.62
    run(monkeypatch, backend, scenario)
