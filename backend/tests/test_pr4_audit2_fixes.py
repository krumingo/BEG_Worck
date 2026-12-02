"""
PR 4 (Р152, Р157) — the AUDIT-2 correction package on ``claude/pr4-labor-pay`` (``da939c72``).

One test (or more) per finding, positive + forbidden / correction:

* B1  — hours are never rounded before the formula (Р100 P&L = pay run, Р113 „изработеното се
        смята точно"): 20 €/h × 7.25 h = 145 € in the pay run, the reader and P&L, before and
        after payment (was 144 € in the pay run: round(7.25, 1) = 7.2).
* B2  — a remainder already written into a confirmed, not yet paid run is not written again
        (Р113: the remainder is added to the next payment once). Both paths: A paid then B;
        A unpaid then B; plus A reopened (its reservation is released).
* M1  — an approved akord quantity is bound to the line it was approved on (fingerprint, as the
        downtime of Р151): a reset voids it (kept, AuditEvent), the reader refuses a stale one.
* M2  — downtime and an akord quantity never sit on one line (FLOW-019): 409 both ways.
* M3  — the readers do not cut silently at 5 000 lines (flat and old format).
* m1  — a create that fails after the run was written replays that run under the same key.
* m4/m5 — a worker with a remainder but no lines in the month-closing week is rounded up
        (Р115) and the round-up enters the labor cost of the lines that left it (P&L == paid).
* m6  — the labor quantity / downtime routes need module M4 (403 without it, nothing written).

Same harness as ``test_lab_r96_rules.py`` (mongomock and, with ``W0_03_REAL_MONGO_URL``, a real
disposable MongoDB).

    PYTHONPATH=. pytest tests/test_pr4_audit2_fixes.py -v --noconftest -p no:cacheprovider
"""
import uuid
from datetime import datetime, timedelta

import pytest

import tests.test_lab_akord_01_quantity_approval as ak
from tests.test_fix_pay_03_payrun_flow028 import W3, flat_line, reader
from tests.test_fix_pay_05_whole_euro import (
    create, gen, mark_paid, monthly_2000, pay_week, row, salary_outflows, week, week_lines)
from tests.test_lab_r96_money_rules import generate, pay, pnl, row_of
from tests.test_lab_r96_rules import A, ORG, P, TODAY, W0, W2, approve, backend, headers, run

__all__ = ["backend"]


def ikey():
    return {"Idempotency-Key": "a2-" + uuid.uuid4().hex}


# ═══════════════════════════════════════════════════════════════════ B1 — exact hours
async def _rate(op, wid, **fields):
    await op.employee_profiles.update_one({"user_id": wid}, {"$set": fields})


@pytest.mark.parametrize("wid, fields, hours, expected", [
    (W0, {"hourly_rate": 20}, 7.25, 145.0),                    # was 144 (7.2 h × 20)
    (W2, {"monthly_salary": 2200}, 7.25, 90.63),               # 12.50 €/h × 7.25 (was 90.00)
    (W0, {"hourly_rate": 12.37}, 7.33, 90.67),                 # 90.6721 → 90.67 (was 7.3 h → 90.30)
])
def test_b1_hours_are_not_rounded_before_the_formula(monkeypatch, backend, wid, fields, hours, expected):
    async def scenario(c, op):
        await _rate(op, wid, **fields)
        await flat_line(op, "ln-b1", wid, P, hours)
        w = row_of(await generate(c), wid)
        assert w["earned_amount"] == expected, w["earned_formula"]
        assert w["approved_hours"] == hours                     # shown with its quarter hour
        ln = (await reader().labor_lines(ORG, worker_id=wid))[0]
        assert ln["cost"] == expected                           # reader == pay run
        assert (await pnl(c))["labor_cost"] == expected         # P&L == pay run (Р100)
        run_id = await pay(c, wid, expected)
        doc = await op.pay_runs.find_one({"id": run_id}, {"_id": 0})
        assert doc["employee_rows"][0]["earned_amount"] == expected
        ln = (await reader().labor_lines(ORG, worker_id=wid))[0]
        assert (ln["state"], ln["cost"] - (ln.get("roundup_cost") or 0)) == ("paid", expected)
        assert round((await pnl(c))["labor_cost"] - (ln.get("roundup_cost") or 0), 2) == expected
    run(monkeypatch, backend, scenario)


def test_b1_hourly_paid_lines_cost_exactly_what_the_run_earned(monkeypatch, backend):
    """Two days of 7.25 h at 12.37 €/h: the run rounds ONCE (14.5 h × 12.37); the paid lines'
    cost is that amount split over them (``salary_line_amounts``), not two daily roundings."""
    async def scenario(c, op):
        await _rate(op, W0, hourly_rate=12.37)
        yday = (datetime.strptime(TODAY, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        await flat_line(op, "ln-b1a", W0, P, 7.25)
        await flat_line(op, "ln-b1b", W0, P, 7.25)
        await op.employee_daily_reports.update_one({"id": "ln-b1b"}, {"$set": {"date": yday}})
        w = row_of(await generate(c), W0)
        assert w["approved_hours"] == 14.5
        run_id = await pay(c, W0, w["earned_amount"])
        fr = (await op.pay_runs.find_one({"id": run_id}, {"_id": 0}))["employee_rows"][0]
        assert fr["rate_rule"] == "R113"
        assert round(sum(fr["salary_line_amounts"].values()), 2) == fr["earned_amount"]
        lines = await reader().labor_lines(ORG, worker_id=W0)
        earned_cost = round(sum(ln["cost"] - (ln.get("roundup_cost") or 0) for ln in lines), 2)
        assert earned_cost == fr["earned_amount"]
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ B2 — remainder once
def test_b2_a_paid_then_b_carries_once(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        for k in range(3):
            await week_lines(op, W2, k)
        _, z, _ = await pay_week(c, op, 0, W2)                 # 454 paid, 0.55 left
        _, a, _ = await pay_week(c, op, 1, W2)                 # takes 0.55 → 455, 0.10 left
        assert (a["carry_in"], a["paid_now_amount"]) == (0.55, 455)
        b = row(await gen(c, 2), W2)
        assert (b["carry_in"], b["payable_now"]) == (0.1, 454)
    run(monkeypatch, backend, scenario)


def test_b2_a_confirmed_unpaid_then_b_does_not_take_the_remainder_again(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        for k in range(4):
            await week_lines(op, W2, k)
        await pay_week(c, op, 0, W2)                            # Z: 454 paid, 0.55 left
        a = row(await gen(c, 1), W2)
        assert (a["carry_in"], a["payable_now"]) == (0.55, 455)
        ra = await create(c, 1, W2, 455)                        # A: confirmed, NOT paid
        assert ra.status_code == 200, ra.text
        b = row(await gen(c, 2), W2)
        # was 0.55 / 455 — the same 0.55 a second time
        assert (b["carry_in"], b["payable_now"]) == (0, 454)
        over = await create(c, 2, W2, 455)
        assert over.status_code == 400 and "rounded down" in over.text, over.text
        rb = await create(c, 2, W2, 454)
        assert rb.status_code == 200, rb.text
        assert (await mark_paid(c, rb.json()["id"])).status_code == 200
        assert (await mark_paid(c, ra.json()["id"])).status_code == 200
        d = row(await gen(c, 3), W2)
        paid = sorted(await salary_outflows(op))
        assert paid == [454, 454, 455]
        # Σ paid + the remainder carried == Σ earned — nothing paid twice, nothing lost
        assert round(sum(paid) + d["carry_in"], 2) == round(3 * 454.55, 2)
        assert d["carry_in"] == 0.65
    run(monkeypatch, backend, scenario)


def test_b2_a_reopened_releases_the_remainder(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        for k in range(3):
            await week_lines(op, W2, k)
        await pay_week(c, op, 0, W2)
        ra = await create(c, 1, W2, 455)
        assert ra.status_code == 200, ra.text
        assert row(await gen(c, 2), W2)["carry_in"] == 0
        r = await c.post("/api/pay-runs/%s/reopen" % ra.json()["id"], headers=headers("admin"),
                         json={"employee_ids": [], "reason": "грешка"})
        assert r.status_code == 200, r.text
        assert row(await gen(c, 2), W2)["carry_in"] == 0.55     # A no longer holds it
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ M1 — akord bound to the line
async def _approved_quantity(c, qty=20):
    assert (await ak.set_price(c)).status_code == 200
    r = await ak.enter(c, qty)
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    a = await ak.approve(c, rid)
    assert a.status_code == 200, a.text
    return rid


def test_m1_reset_voids_the_akord_quantity_and_a_new_one_is_needed(monkeypatch, backend):
    async def scenario(c, op):
        rid = await _approved_quantity(c)
        assert (await ak.earned(c))["earned_amount"] == 240
        r = await c.post("/api/daily-reports/%s/reset" % ak.LINE, headers=ak.ADMIN)
        assert r.status_code == 200, r.text
        rec = await op.labor_quantity_approvals.find_one({"id": rid}, {"_id": 0})
        assert (rec["status"], rec["status_before_void"], rec["void_reason"]) == ("voided", "approved", "line_reset")
        assert "approved_slot" not in rec
        ev = await op.audit_events.find_one({"tenant_id": ORG, "action": "labor_quantity.voided"}, {"_id": 0})
        assert ev and ev["entity_id"] == rid
        # the line is edited (4 h) and approved again — the old 20 m² × 12 € is NOT paid
        await op.employee_daily_reports.update_one({"id": ak.LINE}, {"$set": {"hours": 4}})
        assert (await approve(c, ak.LINE, who="admin")).status_code == 200
        assert [why for _, why in await ak.blocked_reason(c)] == [ak.NO_QTY]
        assert await ak.reader_cost() == [(ak.LINE, 0)]
        # a new quantity on the changed line is paid
        r = await ak.enter(c, 10)
        assert r.status_code == 200, r.text
        assert (await ak.approve(c, r.json()["id"])).status_code == 200
        assert (await ak.earned(c))["earned_amount"] == 120
        assert await ak.reader_cost() == [(ak.LINE, 120)]
    ak.run(monkeypatch, backend, scenario)


def test_m1_reader_refuses_a_stale_approval_even_if_no_writer_voided_it(monkeypatch, backend):
    async def scenario(c, op):
        rid = await _approved_quantity(c)
        rec = await op.labor_quantity_approvals.find_one({"id": rid}, {"_id": 0})
        assert rec.get("line_fingerprint")                       # bound at approval
        r = await c.get("/api/labor-quantities", headers=ak.ACC, params={"project_id": P})
        assert "line_fingerprint" not in str(r.json())          # internal, not shown
        # a writer changes the hours of the approved line without the reset path
        await op.employee_daily_reports.update_one({"id": ak.LINE}, {"$set": {"hours": 2}})
        why = [w for _, w in await ak.blocked_reason(c)]
        assert why == [ak.NO_QTY + reader().AKORD_LINE_CHANGED]
        assert await ak.reader_cost() == [(ak.LINE, 0)]
        # back as it was approved → it holds again
        await op.employee_daily_reports.update_one({"id": ak.LINE}, {"$set": {"hours": 8}})
        assert (await ak.earned(c))["earned_amount"] == 240
    ak.run(monkeypatch, backend, scenario)


def test_m1_record_without_fingerprint_holds_only_until_the_line_is_approved_again(monkeypatch, backend):
    """A record of the LAB-02 data model (no ``line_fingerprint``) — fail closed once the line
    was approved after it."""
    async def scenario(c, op):
        await op.labor_quantity_approvals.insert_one({
            "id": "lqa-old", "org_id": ORG, "report_id": ak.LINE, "entry_id": None, "report_version": 0,
            "worker_id": W3, "project_id": P, "date": TODAY, "approved_quantity": 20, "unit": "m2",
            "piece_rate": 12, "status": "approved", "approved_by": "sm", "approved_at": TODAY + "T18:00:00"})
        assert (await ak.earned(c))["earned_amount"] == 240
        await op.employee_daily_reports.update_one({"id": ak.LINE}, {"$set": {"approved_at": TODAY + "T19:00:00"}})
        assert (await ak.earned(c))["earned_amount"] == 0
    ak.run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ M2 — downtime xor quantity
async def classify(c, line=None, who=None):
    return await c.post("/api/labor-quantities/classify", headers={**(who or ak.SM), **ikey()},
                        json={"line_id": line or ak.LINE, "reason": "Липса на фронт", "responsible_party": "client"})


@pytest.mark.parametrize("state", ["approved", "pending"])
def test_m2_no_downtime_on_a_line_with_an_akord_quantity(monkeypatch, backend, state):
    async def scenario(c, op):
        if state == "approved":
            await _approved_quantity(c)
        else:
            assert (await ak.enter(c, 20)).status_code == 200
        r = await classify(c)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "LINE_HAS_AKORD_QUANTITY", r.text
        assert await op.labor_line_classifications.count_documents({}) == 0
        assert (await reader().line_by_id(ORG, ak.LINE))["cost_type"] == "LABOR"
    ak.run(monkeypatch, backend, scenario)


def test_m2_no_akord_quantity_on_a_downtime_line_until_it_is_voided(monkeypatch, backend):
    async def scenario(c, op):
        d = await classify(c)
        assert d.status_code == 200, d.text
        assert (await ak.set_price(c)).status_code == 200
        r = await ak.enter(c, 20)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "LINE_IS_DOWNTIME", r.text
        assert await op.labor_quantity_approvals.count_documents({}) == 0
        # correction: void the downtime → the quantity may be entered and approved
        v = await c.post("/api/labor-quantities/classifications/%s/void" % d.json()["id"],
                         headers={**ak.SM, **ikey()}, json={"reason": "грешно отбелязан"})
        assert v.status_code == 200, v.text
        r = await ak.enter(c, 20)
        assert r.status_code == 200, r.text
        assert (await ak.approve(c, r.json()["id"])).status_code == 200
        assert (await ak.earned(c))["earned_amount"] == 240
    ak.run(monkeypatch, backend, scenario)


def test_m2_approval_of_a_pending_quantity_is_refused_on_a_downtime_line(monkeypatch, backend):
    """A pending record written before the guard existed (or by a race) is not approved once
    the line is downtime."""
    async def scenario(c, op):
        assert (await ak.set_price(c)).status_code == 200
        r = await ak.enter(c, 20)
        assert r.status_code == 200, r.text
        await op.labor_line_classifications.insert_one({
            "id": "cls-1", "org_id": ORG, "line_id": ak.LINE, "status": "active", "cost_type": "DOWNTIME",
            "worker_id": W3, "classified_by": "sm", "classified_at": TODAY + "T12:00:00"})
        a = await ak.approve(c, r.json()["id"])
        assert a.status_code == 409 and a.json()["detail"]["error_code"] == "LINE_IS_DOWNTIME", a.text
        rec = await op.labor_quantity_approvals.find_one({"id": r.json()["id"]}, {"_id": 0})
        assert rec["status"] == "pending"
    ak.run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ M3 — no silent cap
N_ABOVE = 5001


def test_m3_reader_reads_more_than_5000_flat_lines(monkeypatch, backend):
    async def scenario(c, op):
        base = datetime(2010, 1, 1)
        await op.employee_daily_reports.insert_many([{
            "id": "ln-m3-%d" % i, "org_id": ORG, "worker_id": W0, "worker_name": W0,
            "date": (base + timedelta(days=i)).strftime("%Y-%m-%d"), "project_id": P, "smr_type": A,
            "hours": 1, "status": "APPROVED", "created_by": "tech", "approved_by": "admin",
            "created_at": "2010-01-01T10:00:00"} for i in range(N_ABOVE)])
        lines = await reader().labor_lines(ORG, project_id=P)
        assert len(lines) == N_ABOVE
        assert reader().summarize(lines)["cost"] == N_ABOVE * 12       # 1 h × 12 €/h each
    run(monkeypatch, backend, scenario)


def test_m3_old_format_worker_filter_is_in_the_query(monkeypatch, backend):
    """5 000 old-format reports of other workers first, then one of W0: W0's line is read
    (it was beyond the former silent cut, the worker filter ran in Python after it)."""
    async def scenario(c, op):
        docs = [{"id": "old-m3-%d" % i, "org_id": ORG, "employee_id": "w-other-%d" % (i % 7),
                 "report_date": TODAY, "day_entries": [{"id": "e1", "project_id": P, "work_description": A,
                                                        "hours_worked": 1}],
                 "approval_status": "APPROVED", "status": "APPROVED"} for i in range(5000)]
        docs.append({"id": "old-m3-w0", "org_id": ORG, "employee_id": W0, "report_date": TODAY,
                     "day_entries": [{"id": "e1", "project_id": P, "work_description": A, "hours_worked": 3}],
                     "approval_status": "APPROVED", "status": "APPROVED"})
        await op.employee_daily_reports.insert_many(docs)
        from app.services.report_normalizer import fetch_normalized_report_lines
        mine = await fetch_normalized_report_lines(org_id=ORG, worker_id=W0, date_from=TODAY, date_to=TODAY)
        assert [(ln["id"], ln["hours"]) for ln in mine] == [("old-m3-w0_e1", 3.0)]
        every = await fetch_normalized_report_lines(org_id=ORG)
        assert len(every) == 5001
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ m1 — recoverable create
def test_m1_create_that_failed_after_writing_the_run_replays_it(monkeypatch, backend):
    async def scenario(c, op):
        await flat_line(op, "ln-i1", W0, P, 8)
        import app.routes.pay_runs as pr
        real = pr.sync_on_confirm

        async def boom(*a, **k):
            raise RuntimeError("downstream failed after the run was written")
        monkeypatch.setattr(pr, "sync_on_confirm", boom)
        body = {"run_type": "weekly", "period_start": generate.__globals__["WEEK"][0],
                "period_end": TODAY, "rows": [{"employee_id": W0, "paid_now_amount": 96}],
                "status": "confirmed"}
        k = ikey()
        try:
            r = await c.post("/api/pay-runs", headers={**headers("admin"), **k}, json=body)
            assert r.status_code == 500, r.text
        except RuntimeError:
            pass
        first = await op.pay_runs.find({}, {"_id": 0, "id": 1}).to_list(10)
        assert len(first) == 1                                     # written before the failure
        monkeypatch.setattr(pr, "sync_on_confirm", real)
        again = await c.post("/api/pay-runs", headers={**headers("admin"), **k}, json=body)
        assert again.status_code == 200, again.text
        assert (again.json()["id"], again.json()["idempotent_replay"]) == (first[0]["id"], True)
        assert await op.pay_runs.count_documents({}) == 1          # never a second run
        # a crash that left the reservation "started": the retry replays it as well
        await op.audit_idempotency.update_many({}, {"$set": {"status": "started", "result_reference": None}})
        third = await c.post("/api/pay-runs", headers={**headers("admin"), **k}, json=body)
        assert third.status_code == 200 and third.json()["id"] == first[0]["id"], third.text
        assert await op.pay_runs.count_documents({}) == 1
        # the replayed run keeps its operation lock (fail closed: mark-paid refuses it, the
        # audit-check flags it) — recovery is visible, never silent
        stuck = await op.pay_runs.find_one({"id": first[0]["id"]}, {"_id": 0})
        assert stuck["op_lock"] is not None
        paid = await mark_paid(c, first[0]["id"])
        assert paid.status_code == 409, paid.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ m4 / m5 — month-end, no lines
CLOSING = 4          # week 4 of test_fix_pay_05 = 30.09–06.10: contains the month end 30.09


def test_m4_remainder_without_lines_is_rounded_up_and_costed(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        await week_lines(op, W2, 0)
        _, z, _ = await pay_week(c, op, 0, W2)                  # 454 paid, 0.55 left
        assert z["remaining_after_payment"] == 0.55
        w = row(await gen(c, CLOSING), W2)                      # no lines of W2 this week
        assert w is not None, "a worker with a remainder is listed in the month-closing run"
        assert (w["earned_amount"], w["carry_in"], w["payable_now"], w["month_end_roundup"]) == (0, 0.55, 1, True)
        assert w["roundup_preview"] == 0.45
        r = await create(c, CLOSING, W2, 1)
        assert r.status_code == 200, r.text
        fr = r.json()["employee_rows"][0]
        assert (fr["roundup_amount"], fr["remaining_after_payment"]) == (0.45, 0)
        assert sorted(fr["roundup_line_ids"]) == sorted("ln-%s-0-%d" % (W2, i) for i in range(5))
        alloc = await op.pay_run_allocations.find_one({"pay_run_id": r.json()["id"]}, {"_id": 0})
        assert alloc["validation"]["match"] is True and alloc["allocation_method_day"] == "carried_remainder"
        assert (await mark_paid(c, r.json()["id"])).status_code == 200
        # m5: the round-up is labor cost of the lines that left the remainder — P&L == paid
        lines = await reader().labor_lines(ORG, worker_id=W2)
        assert round(sum(ln["cost"] for ln in lines), 2) == 455.0 == sum(await salary_outflows(op))
        assert (await pnl(c))["labor_cost"] == 455.0
        assert row(await gen(c, CLOSING), W2) is None             # the month closed at 0
        assert row(await gen(c, CLOSING + 1), W2) is None
    run(monkeypatch, backend, scenario)


def test_m4_not_listed_outside_the_month_end_or_without_a_remainder(monkeypatch, backend):
    async def scenario(c, op):
        await monthly_2000(op)
        await week_lines(op, W2, 0)
        await pay_week(c, op, 0, W2)
        assert row(await gen(c, 2), W2) is None                    # 16.09–22.09: no month end
        await week_lines(op, W0, 1)                                # W0: no remainder at all
        assert row(await gen(c, CLOSING), W0) is None
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ m6 — module M4
@pytest.mark.parametrize("call", ["list", "downtime", "enter", "classify", "terms"])
def test_m6_labor_quantity_routes_need_module_m4(monkeypatch, backend, call):
    async def scenario(c, op):
        await op.subscriptions.update_one({"org_id": ORG}, {"$set": {"plan_id": "free"}})   # no M4
        r = await {
            "list": lambda: c.get("/api/labor-quantities", headers=ak.ADMIN, params={"project_id": P}),
            "downtime": lambda: c.get("/api/labor-quantities/downtime", headers=ak.ADMIN, params={"project_id": P}),
            "enter": lambda: ak.enter(c, 20, who=ak.ADMIN),
            "classify": lambda: classify(c),
            "terms": lambda: ak.set_price(c),
        }[call]()
        assert r.status_code == 403, r.text
        assert await op.labor_quantity_approvals.count_documents({}) == 0
        assert await op.labor_line_classifications.count_documents({}) == 0
        assert await op.labor_terms_history.count_documents({}) == 0
        await op.subscriptions.update_one({"org_id": ORG}, {"$set": {"plan_id": "enterprise"}})
        ok = await c.get("/api/labor-quantities", headers=ak.ADMIN, params={"project_id": P})
        assert ok.status_code == 200, ok.text
    ak.run(monkeypatch, backend, scenario)
