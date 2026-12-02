"""
FIX-PAY-07 / Р116 (Krum 28.11.2026, „В тази седмица, цялата") — the week across the month end.

The pay run whose period CONTAINS the last day of a calendar month (e.g. 29.11–05.12) is the
month-closing run: it rounds UP the whole due amount (the whole week's earned + the carried
remainder) to a whole euro, in one payment, without splitting the week. The difference is the
visible line „закръгляне" (as in FIX-PAY-06 / Р115); the remainder carried out is 0, so the next
month starts at 0. A period containing two month ends still rounds up once.

Hourly 10.13 €/h × 40 h = 405.20 a week (November / December 2026, weeks from Sunday):

* 22.11–28.11 (inside November)     → 405.20 → 405 paid, 0.20 carried (rounded DOWN, Р113);
* 29.11–05.12 (contains 30.11)      → 405.20 + 0.20 = 405.40 → 406 paid, „закръгляне" 0.60, carry 0;
* 06.12–12.12 (inside December)     → carries 0 in, 405.20 → 405 (rounded DOWN again);
* a second mark-paid → 409, no second round-up, no second Outflow.

Same harness as ``test_lab_r96_rules.py`` (mongomock and, with ``W0_03_REAL_MONGO_URL``, a
real disposable MongoDB).

    PYTHONPATH=. pytest tests/test_fix_pay_07_month_end_week.py -v --noconftest -p no:cacheprovider
"""
import uuid
from datetime import datetime, timedelta

from tests.test_fix_pay_06_exact_rate_roundup import cost, gen, mark_paid, outflows, pay
from tests.test_lab_r96_money_rules import pnl
from tests.test_lab_r96_rules import A, ORG, P, W0, backend, headers, run

__all__ = ["backend"]

RATE = 10.13                       # × 40 h = 405.20 a week


def week_from(sunday):
    """(period_start, period_end, Mon–Fri) of the week starting on ``sunday``."""
    start = datetime.strptime(sunday, "%Y-%m-%d")
    workdays = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(1, 6)]
    return start.strftime("%Y-%m-%d"), (start + timedelta(days=6)).strftime("%Y-%m-%d"), workdays


NOV = week_from("2026-11-22")       # 22.11–28.11, inside November
CROSS = week_from("2026-11-29")     # 29.11–05.12, contains 30.11
DEC = week_from("2026-12-06")       # 06.12–12.12, inside December


async def lines(op, days, tag, hours=8):
    for i, d in enumerate(days):
        await op.employee_daily_reports.insert_one({
            "id": "ln7-%s-%d" % (tag, i), "org_id": ORG, "worker_id": W0, "worker_name": W0,
            "date": d, "project_id": P, "smr_type": A, "hours": hours, "status": "APPROVED",
            "created_by": "tech", "approved_by": "admin", "created_at": d + "T10:00:00"})


async def hourly(op):
    await op.employee_profiles.update_one({"user_id": W0}, {"$set": {"hourly_rate": RATE}})


def test_week_across_month_end_rounds_up_the_whole_week(monkeypatch, backend):
    async def scenario(c, op):
        await hourly(op)
        await lines(op, NOV[2], "nov")
        await lines(op, CROSS[2], "cross")
        await lines(op, DEC[2], "dec")
        # inside November: rounded DOWN, 0.20 carried (as before)
        w, fr, _ = await pay(c, op, NOV[0], NOV[1], W0)
        assert (w["month_end_roundup"], w["payable_now"]) == (False, 405)
        assert (fr["paid_now_amount"], fr["remaining_after_payment"]) == (405, 0.2)
        assert not fr.get("roundup_amount")
        # 29.11–05.12: the whole week + 0.20 carried, rounded UP in one payment
        w, fr, rid = await pay(c, op, CROSS[0], CROSS[1], W0)
        assert (w["month_end_roundup"], w["carry_in"], w["earned_amount"]) == (True, 0.2, 405.2)
        assert (w["payable_now"], w["roundup_preview"]) == (406, 0.6)
        assert (fr["paid_now_amount"], fr["roundup_rule"], fr["roundup_amount"],
                fr["remaining_after_payment"]) == (406, "R115", 0.6, 0)
        assert round(sum(fr["roundup_line_amounts"].values()), 2) == 0.6   # the visible line
        doc = await op.pay_runs.find_one({"id": rid}, {"_id": 0})
        assert doc["totals"]["roundup"] == 0.6
        slip = await op.payment_slips.find_one({"pay_run_id": rid}, {"_id": 0})
        assert slip["roundup_amount"] == 0.6
        # December starts at 0 and rounds DOWN again
        w = await gen(c, DEC[0], DEC[1], W0)
        assert (w["carry_in"], w["month_end_roundup"], w["payable_now"]) == (0, False, 405)
        # money only through the mark-paid Outflows (FLOW-006); labor cost == paid
        assert sorted(await outflows(op)) == [405, 406]
        assert await cost(W0) == round(405 + 406 + 405.20, 2)    # Dec lines: unpaid forecast
        assert (await pnl(c))["labor_cost"] == round(405 + 406 + 405.20, 2)
    run(monkeypatch, backend, scenario)


def test_week_across_month_end_second_mark_paid_no_double_round_up(monkeypatch, backend):
    async def scenario(c, op):
        await hourly(op)
        await lines(op, NOV[2], "nov")
        await lines(op, CROSS[2], "cross")
        await pay(c, op, NOV[0], NOV[1], W0)
        _, fr, rid = await pay(c, op, CROSS[0], CROSS[1], W0)
        assert (fr["paid_now_amount"], fr["roundup_amount"]) == (406, 0.6)
        again = await mark_paid(c, rid)
        assert again.status_code == 409, again.text               # R0-06: paid once
        assert sorted(await outflows(op)) == [405, 406]
        doc = await op.pay_runs.find_one({"id": rid}, {"_id": 0})
        assert doc["employee_rows"][0]["roundup_amount"] == 0.6
        assert doc["totals"]["roundup"] == 0.6
        assert await cost(W0) == 811 and (await pnl(c))["labor_cost"] == 811
    run(monkeypatch, backend, scenario)


def test_week_across_month_end_rejects_more_than_rounded_up(monkeypatch, backend):
    async def scenario(c, op):
        await hourly(op)
        await lines(op, CROSS[2], "cross")
        body = {"run_type": "weekly", "period_start": CROSS[0], "period_end": CROSS[1],
                "status": "confirmed"}
        r = await c.post("/api/pay-runs", headers={**headers("admin"), "Idempotency-Key": uuid.uuid4().hex},
                         json=dict(body, rows=[{"employee_id": W0, "paid_now_amount": 407}]))
        assert r.status_code == 400 and "rounded up" in r.text, r.text
    run(monkeypatch, backend, scenario)


def test_run_with_two_month_ends_rounds_up_once(monkeypatch, backend):
    """23.11.2026–03.01.2027 contains 30.11 and 31.12 → one row, one „закръгляне" under 1 €."""
    async def scenario(c, op):
        await hourly(op)
        await lines(op, NOV[2][1:], "a")          # 4 days in November
        await lines(op, CROSS[2], "b")            # 30.11–04.12
        await lines(op, ["2026-12-30", "2026-12-31"], "c")
        await lines(op, ["2027-01-02"], "d")
        w, fr, rid = await pay(c, op, "2026-11-23", "2027-01-03", W0)
        # 12 days × 8 h × 10.13 = 972.48 → 973, „закръгляне" 0.52 (once)
        assert (w["month_end_roundup"], w["earned_amount"], w["payable_now"]) == (True, 972.48, 973)
        assert (fr["paid_now_amount"], fr["roundup_amount"], fr["remaining_after_payment"]) == (973, 0.52, 0)
        assert await outflows(op) == [973]
        assert await cost(W0) == 973
    run(monkeypatch, backend, scenario)


def test_closes_month_rule():
    from app.routes.pay_runs import closes_month
    assert closes_month("2026-11-29", "2026-12-05")          # Р116: across the month end
    assert closes_month("2026-02-01", "2026-02-28")          # Р115: ends on it
    assert closes_month("2026-02-22", "2026-02-28")
    assert closes_month("2026-11-23", "2027-01-03")          # two month ends: still True
    assert closes_month("2026-12-31", "2026-12-31")
    assert not closes_month("2026-11-22", "2026-11-28")      # inside the month
    assert not closes_month("2026-12-01", "2026-12-30")
    assert not closes_month("2026-12-05", "2026-11-29")      # inverted
    assert not closes_month("bad", "2026-11-30")
