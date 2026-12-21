"""
FIX-PAY-06 / Р113 + Р115 (Krum 28.11.2026) — the exact hourly rate and the month-end round-up.

Р113: „ставката не се закръгля" — 2 000 € ÷ 22 ÷ 8 × hours, rounded once (the earned amount):
160 h → 1 818,18 (FIX-PAY-04 rounded the day rate to 90,91 first → 1 818,20).

Р115: „Закръгля се нагоре" — the pay run whose period ends on the last day of the month (and
starts in it) pays the worker's due amount rounded UP to a whole euro; the difference is a
visible line „закръгляне" (``roundup_amount``) that is labor cost (P&L == paid); the month
closes with remainder 0, so the next month starts at 0.

* 4 weekly runs of February 2026 (40 h × 2 000 €/month): 454 / 455 / 454 / 456 — the last
  carries 0,65 + 454,55 = 455,20 → 456, round-up 0,80; Σ paid 1 819 == P&L; remainder 0;
* a remainder of exactly 0 → no round-up line;
* a second mark-paid → 409, no second round-up, no second Outflow;
* a period crossing the month end (23.02–01.03) → rounded up too since FIX-PAY-07 / Р116
  (it was „no round-up, open question" in FIX-PAY-06);
* a FIX-PAY-04 row (``salary_rule = "R110"``, no ``rate_rule``) keeps its 1 818,20.

Same harness as ``test_lab_r96_rules.py`` (mongomock and, with ``W0_03_REAL_MONGO_URL``, a
real disposable MongoDB).

    PYTHONPATH=. pytest tests/test_fix_pay_06_exact_rate_roundup.py -v --noconftest -p no:cacheprovider
"""
import uuid
from datetime import datetime, timedelta

from tests.test_fix_pay_03_payrun_flow028 import reader
from tests.test_lab_r96_money_rules import pnl
from tests.test_lab_r96_rules import A, ORG, P, W0, W2, backend, headers, run

__all__ = ["backend"]

FEB = ("2026-02-01", "2026-02-28")          # 1 Feb 2026 is a Sunday: 4 full weeks, 20 work days


def week(k):
    """Week k (0..4) from Sunday 1 Feb 2026; week 3 ends on 28 Feb (the month end)."""
    start = datetime.strptime(FEB[0], "%Y-%m-%d") + timedelta(days=7 * k)
    workdays = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(1, 6)]
    return start.strftime("%Y-%m-%d"), (start + timedelta(days=6)).strftime("%Y-%m-%d"), workdays


async def lines(op, wid, k, hours=8):
    for i, d in enumerate(week(k)[2]):
        await op.employee_daily_reports.insert_one({
            "id": "ln-%s-%d-%d" % (wid, k, i), "org_id": ORG, "worker_id": wid, "worker_name": wid,
            "date": d, "project_id": P, "smr_type": A, "hours": hours, "status": "APPROVED",
            "created_by": "tech", "approved_by": "admin", "created_at": d + "T10:00:00"})


async def gen(c, ps, pe, wid):
    r = await c.get("/api/pay-runs/generate", headers=headers("admin"),
                    params={"period_start": ps, "period_end": pe})
    assert r.status_code == 200, r.text
    rows = [x for x in r.json()["rows"] if x["employee_id"] == wid]
    return rows[0] if rows else None


async def mark_paid(c, run_id):
    return await c.post("/api/pay-runs/%s/mark-paid" % run_id, headers=headers("admin"),
                        json={"payment_method": "cash", "payment_reference": "", "payment_note": "",
                              "account_id": "acc-lab-cash"})   # RC90 WP-04 / Р120


async def pay(c, op, ps, pe, wid, amount=None):
    """Generate, pay the proposed amount (or ``amount``), mark paid; (preview, frozen row, id)."""
    w = await gen(c, ps, pe, wid)
    r = await c.post("/api/pay-runs", headers={**headers("admin"), "Idempotency-Key": uuid.uuid4().hex}, json={
        "run_type": "weekly", "period_start": ps, "period_end": pe, "status": "confirmed",
        "rows": [{"employee_id": wid, "paid_now_amount": w["payable_now"] if amount is None else amount}]})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert (await mark_paid(c, rid)).status_code == 200
    doc = await op.pay_runs.find_one({"id": rid}, {"_id": 0})
    return w, doc["employee_rows"][0], rid


async def outflows(op):
    return [p["amount"] async for p in op.finance_payments.find(
        {"org_id": ORG, "category": "Заплата"}, {"_id": 0, "amount": 1})]


async def salary_2000(op):
    await op.employee_profiles.update_one({"user_id": W2}, {"$set": {"monthly_salary": 2000}})


async def cost(wid):
    return round(sum(ln["cost"] for ln in await reader().labor_lines(ORG, worker_id=wid)), 2)


def test_160h_at_2000_is_1818_18_exact_rate(monkeypatch, backend):
    """Р113: 2000 × 160 ÷ (22 × 8) = 1818.1818… → 1818.18 (not 90.91 ÷ 8 × 160 = 1818.20);
    the month run pays 1819 (Р115 round-up 0.82); reader / P&L == paid."""
    async def scenario(c, op):
        await salary_2000(op)
        for k in range(4):
            await lines(op, W2, k)
        w = await gen(c, FEB[0], FEB[1], W2)
        assert (w["approved_hours"], w["earned_amount"]) == (160, 1818.18), w["earned_formula"]
        assert (w["payable_now"], w["roundup_preview"]) == (1819, 0.82)
        # unpaid lines: the reader still estimates per day (20 × 90.91 = 1818.20) until a run
        # holds them — debt FIX-PAY-06-D1; once batched / paid it is the run's exact split
        assert await cost(W2) == 1818.20
        _, fr, _ = await pay(c, op, FEB[0], FEB[1], W2)
        assert fr["rate_rule"] == "R113" and fr["salary_rule"] == "R110"
        assert (fr["frozen_monthly_salary"], fr["frozen_working_days"]) == (2000, 22)
        assert round(sum(fr["salary_line_amounts"].values()), 2) == 1818.18
        assert (fr["paid_now_amount"], fr["roundup_amount"], fr["remaining_after_payment"]) == (1819, 0.82, 0)
        assert await cost(W2) == 1819                          # earned + закръгляне == paid
        assert (await pnl(c))["labor_cost"] == 1819
        assert await outflows(op) == [1819]
    run(monkeypatch, backend, scenario)


# (earned, carry in, paid now, round-up, carry out) — February 2026, 40 h a week, 2 000 €
FOUR_WEEKS = [
    (454.55, 0.00, 454, None, 0.55),
    (454.55, 0.55, 455, None, 0.10),
    (454.55, 0.10, 454, None, 0.65),
    (454.55, 0.65, 456, 0.80, 0.00),      # 28.02 = month end: 455.20 → 456, „закръгляне" 0.80
]


def test_four_weeks_month_end_round_up_closes_the_month(monkeypatch, backend):
    async def scenario(c, op):
        await salary_2000(op)
        for k in range(4):
            await lines(op, W2, k)
        got = []
        for k in range(4):
            ps, pe, _ = week(k)
            w, fr, _ = await pay(c, op, ps, pe, W2)
            assert w["month_end_roundup"] is (k == 3)
            got.append((fr["earned_amount"], fr["carry_in"], fr["paid_now_amount"],
                        fr.get("roundup_amount"), fr["remaining_after_payment"]))
        assert got == FOUR_WEEKS
        last = (await op.pay_runs.find_one({"period_end": FEB[1]}, {"_id": 0}))
        er = last["employee_rows"][0]
        assert er["roundup_rule"] == "R115" and last["totals"]["roundup"] == 0.8
        assert round(sum(er["roundup_line_amounts"].values()), 2) == 0.8   # the visible line
        slip = await op.payment_slips.find_one({"pay_run_id": last["id"]}, {"_id": 0})
        assert slip["roundup_amount"] == 0.8
        paid = sum(g[2] for g in got)
        assert paid == 1819 and sorted(await outflows(op)) == sorted(g[2] for g in got)
        # labor cost == paid: 1818.20 earned + 0.80 закръгляне (one Outflow per run, FLOW-006)
        assert await cost(W2) == 1819
        assert (await pnl(c))["labor_cost"] == 1819
        # March starts at 0 (01.03–07.03 crosses no month end; carries nothing in)
        await lines(op, W2, 4)
        ps, pe, _ = week(4)
        w = await gen(c, ps, pe, W2)
        assert (w["carry_in"], w["month_end_roundup"]) == (0, False)
    run(monkeypatch, backend, scenario)


def test_remainder_exactly_zero_no_round_up_line(monkeypatch, backend):
    """Hourly 12.50 × 40 h = 500.00 in the month-end week → paid 500, no „закръгляне"."""
    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": W0}, {"$set": {"hourly_rate": 12.5}})
        await lines(op, W0, 3)
        ps, pe, _ = week(3)
        w, fr, run_id = await pay(c, op, ps, pe, W0)
        assert (w["payable_now"], w["roundup_preview"]) == (500, 0)
        assert (fr["roundup_rule"], fr["roundup_amount"], fr["roundup_line_amounts"]) == ("R115", 0, {})
        assert fr["remaining_after_payment"] == 0
        doc = await op.pay_runs.find_one({"id": run_id}, {"_id": 0})
        assert doc["totals"]["roundup"] == 0
        assert await cost(W0) == 500 and (await pnl(c))["labor_cost"] == 500
    run(monkeypatch, backend, scenario)


def test_second_mark_paid_adds_no_second_round_up(monkeypatch, backend):
    async def scenario(c, op):
        await salary_2000(op)
        await lines(op, W2, 3)
        ps, pe, _ = week(3)
        _, fr, run_id = await pay(c, op, ps, pe, W2)
        assert (fr["paid_now_amount"], fr["roundup_amount"]) == (455, 0.45)
        again = await mark_paid(c, run_id)
        assert again.status_code == 409, again.text              # R0-06: paid once
        assert await outflows(op) == [455]
        doc = await op.pay_runs.find_one({"id": run_id}, {"_id": 0})
        assert doc["employee_rows"][0]["roundup_amount"] == 0.45
        assert await cost(W2) == 455 and (await pnl(c))["labor_cost"] == 455
        # a later run in the same month end carries 0 in — the month is closed
        await op.employee_daily_reports.insert_one({
            "id": "ln-late", "org_id": ORG, "worker_id": W2, "worker_name": W2, "date": "2026-02-27",
            "project_id": P, "smr_type": A, "hours": 1, "status": "APPROVED",
            "created_by": "tech", "approved_by": "admin", "created_at": "2026-02-28T10:00:00"})
        w = await gen(c, ps, pe, W2)
        assert (w["carry_in"], w["earned_amount"], w["payable_now"]) == (0, 11.36, 12)
    run(monkeypatch, backend, scenario)


def test_round_up_is_at_most_one_euro_up_and_partial_pays_carry(monkeypatch, backend):
    """Month-end: above the due rounded UP → 400; a partial (lower) payment adds no round-up."""
    async def scenario(c, op):
        await salary_2000(op)
        await lines(op, W2, 3)
        ps, pe, _ = week(3)
        body = {"run_type": "weekly", "period_start": ps, "period_end": pe, "status": "confirmed"}
        r = await c.post("/api/pay-runs", headers={**headers("admin"), "Idempotency-Key": uuid.uuid4().hex},
                         json=dict(body, rows=[{"employee_id": W2, "paid_now_amount": 456}]))
        assert r.status_code == 400 and "rounded up" in r.text, r.text
        r = await c.post("/api/pay-runs", headers={**headers("admin"), "Idempotency-Key": uuid.uuid4().hex},
                         json=dict(body, rows=[{"employee_id": W2, "paid_now_amount": 454}]))
        assert r.status_code == 200, r.text
        er = r.json()["employee_rows"][0]
        assert (er["roundup_amount"], er["remaining_after_payment"]) == (0, 0.55)
    run(monkeypatch, backend, scenario)


def test_period_crossing_the_month_end_rounds_up(monkeypatch, backend):
    """23.02–01.03 contains 28.02 → Р116 (FIX-PAY-07): the whole due rounded UP (was: Р113 only)."""
    async def scenario(c, op):
        await salary_2000(op)
        await lines(op, W2, 3)
        w = await gen(c, "2026-02-23", "2026-03-01", W2)
        assert (w["month_end_roundup"], w["payable_now"], w["roundup_preview"]) == (True, 455, 0.45)
    run(monkeypatch, backend, scenario)


def test_fix_pay_04_row_keeps_the_rounded_day_rate(monkeypatch, backend):
    """A row written by FIX-PAY-04 (salary_rule R110, no rate_rule): 160 h paid 1818.20 with
    90.91 ÷ 8 — the reader still costs 1818.20, nothing paid changes."""
    async def scenario(c, op):
        await salary_2000(op)
        for k in range(4):
            await lines(op, W2, k)
        _, _, rid = await pay(c, op, FEB[0], FEB[1], W2, amount=1818)
        await op.pay_runs.update_one({"id": rid}, {
            "$set": {"employee_rows.0.earned_amount": 1818.20,
                     "employee_rows.0.frozen_daily_rate": 90.91},
            "$unset": {"employee_rows.0.rate_rule": "", "employee_rows.0.frozen_monthly_salary": "",
                       "employee_rows.0.frozen_working_days": "",
                       "employee_rows.0.salary_line_amounts": "",
                       "employee_rows.0.roundup_rule": "", "employee_rows.0.roundup_amount": "",
                       "employee_rows.0.roundup_line_amounts": ""}})
        assert await cost(W2) == 1818.20
        assert (await pnl(c))["labor_cost"] == 1818.20
    run(monkeypatch, backend, scenario)
