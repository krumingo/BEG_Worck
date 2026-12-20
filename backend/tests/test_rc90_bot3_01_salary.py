"""
BOT-3 «Пари» — FLOW-028 / FLOW-006: заплати, аванси, фишове, втори човек (WP-04).
Канон: Р117, Р118, Р120, Р121, Р122, Р132, Р200 (В11 = 1 000 €); MASTER_PLAN_90 WP-04 «Приемане».
Сценарий, който пада заради грешка в програмата: xfail(strict=True, reason="BOT3-NN").

    PYTHONPATH=. pytest tests/test_rc90_bot3_01_salary.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    BANK_A, CASH_A, ORG_A, ORG_B, WORKERS, backend, create_run, hdr, mode, mark_paid, row,
    run, set_limit,
)


async def _salaries(op):
    return await op.finance_payments.find({"org_id": ORG_A, "category": "Заплата"},
                                          {"_id": 0}).to_list(None)


async def _preview_rows(c, who="admin-a"):
    from tests.rc90_bot3_support import P_START, P_END
    r = await c.get("/api/pay-runs/generate", params={"period_start": P_START, "period_end": P_END},
                    headers=hdr(who))
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def _three_rows(rows):
    return [row(x["employee_id"], paid=x["earned_amount"]) for x in rows
            if x["employee_id"] in WORKERS]


# ═══════════════════════════════════════════ WP-04 «Приемане» (основният сценарий)
def test_01_three_workers_run_paid_from_cash_three_payments_and_slip_opens(monkeypatch, backend, mode):
    """Одобрени отчети за 3 души → ведомост → «платено от каса» → 3 записа във
    finance_payments; без сметка → отказ; фишът се отваря."""
    async def scenario(c, op):
        rows = await _preview_rows(c)
        assert sorted(r["employee_id"] for r in rows if r["employee_id"] in WORKERS) == sorted(WORKERS)
        assert all(r["earned_amount"] == 500.0 for r in rows if r["employee_id"] in WORKERS)
        r = await create_run(c, _three_rows(rows))
        assert r.status_code == 200, r.text
        run_id = r.json()["id"]
        # без сметка → отказ, нищо не е записано (Р120)
        before = await op.finance_payments.count_documents({})
        r = await mark_paid(c, run_id)
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "PAY_ACCOUNT_REQUIRED"
        assert await op.finance_payments.count_documents({}) == before
        # платено от каса
        r = await mark_paid(c, run_id, account_id=CASH_A)
        assert r.status_code == 200, r.text
        pays = await _salaries(op)
        assert sorted(p["user_id"] for p in pays) == sorted(WORKERS)
        assert all(p["amount"] == 500.0 and p["account_id"] == CASH_A and p["direction"] == "Outflow"
                   for p in pays)
        assert {p.get("pay_run_id") for p in pays} == {run_id}
        # парите наистина са излезли от касата (един регистър, FLOW-006)
        # фишът се отваря: списък + един по адреса, който ползва екранът (/payment-slips/{id})
        lst = await c.get("/api/payment-slips", headers=hdr("admin-a"))
        assert lst.status_code == 200 and lst.json()["total"] == 3, lst.text
        one = lst.json()["items"][0]
        r = await c.get("/api/payment-slips/" + one["id"], headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        slip = r.json()
        assert slip["id"] == one["id"] and slip["employee_id"] in WORKERS
        assert slip.get("paid_account_id") == CASH_A
        # втори опит → 409, нищо ново
        assert (await mark_paid(c, run_id, account_id=CASH_A)).status_code == 409
        assert len(await _salaries(op)) == 3
    run(monkeypatch, backend, mode, scenario)


def test_02_worker_sees_only_own_slip_and_the_old_payslip_path_is_gone(monkeypatch, backend, mode):
    """К5/Р182: работникът не вижда чужди заплати. FLOW-028: фишът е /payment-slips/{id}."""
    async def scenario(c, op):
        rows = await _preview_rows(c)
        run_id = (await create_run(c, _three_rows(rows))).json()["id"]
        assert (await mark_paid(c, run_id, account_id=CASH_A)).status_code == 200
        slips = (await c.get("/api/payment-slips", headers=hdr("admin-a"))).json()["items"]
        w1 = next(s for s in slips if s["employee_id"] == "w1")
        r = await c.get("/api/payment-slips/" + w1["id"], headers=hdr("w2"))
        assert r.status_code in (403, 404), "работник w2 вижда фиша на w1: %s" % r.text
        r = await c.get("/api/payment-slips", headers=hdr("w2"))
        assert r.status_code in (403, 404) or all(s["employee_id"] == "w2" for s in r.json()["items"]), \
            "работник вижда чужди фишове"
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р118 / В11 — втори човек
def test_03_over_1000_waits_for_second_person_same_person_refused_other_passes(monkeypatch, backend, mode):
    """Изплащане над 1 000 € → чака втори човек; същият човек → отказ; друг човек → минава."""
    async def scenario(c, op):
        await set_limit(op, 1000.0)                                   # В11
        run_id = (await create_run(c, [row("wb", paid=1500)])).json()["id"]
        r = await mark_paid(c, run_id, account_id=CASH_A)
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert appr["status"] == "pending" and await _salaries(op) == []
        # същият човек (поискал плащането) → отказ
        r = await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={}, headers=hdr("admin-a"))
        assert r.status_code == 409 and "APPROVAL_SAME_PERSON" in r.text, r.text
        # нито ролята без право (техник), нито другата фирма
        assert (await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={},
                             headers=hdr("tech-a"))).status_code == 403
        assert (await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={},
                             headers=hdr("admin-b"))).status_code in (403, 404)
        assert await _salaries(op) == []
        # друг човек (Owner) одобрява
        r = await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={}, headers=hdr("owner-a"))
        assert r.status_code == 200, r.text
        assert await _salaries(op) == []                              # одобрено ≠ изпълнено
        r = await mark_paid(c, run_id, account_id=CASH_A, approval_id=appr["id"])
        assert r.status_code == 200, r.text
        [p] = await _salaries(op)
        assert p["amount"] == 1500.0 and p["user_id"] == "wb"
        # одобрението е използвано — не може да плати втори път
        assert (await mark_paid(c, run_id, account_id=CASH_A, approval_id=appr["id"])).status_code == 409
    run(monkeypatch, backend, mode, scenario)


def test_04_exactly_at_limit_and_below_pay_at_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        run_id = (await create_run(c, [row("wb", paid=1000), row("w2", paid=400)])).json()["id"]
        r = await mark_paid(c, run_id, account_id=CASH_A)
        assert r.status_code == 200, r.text
        assert sorted(p["amount"] for p in await _salaries(op)) == [400.0, 1000.0]
        assert await op.payment_approvals.count_documents({}) == 0
    run(monkeypatch, backend, mode, scenario)


def test_05_limit_off_by_default_nothing_waits(monkeypatch, backend, mode):
    """Р118: «По подразбиране настройката е изключена»."""
    async def scenario(c, op):
        run_id = (await create_run(c, [row("wb", paid=2000)])).json()["id"]
        r = await mark_paid(c, run_id, account_id=CASH_A)
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, mode, scenario)


def test_06_approved_amount_cannot_be_used_for_a_bigger_run_or_other_account(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        run_id = (await create_run(c, [row("wb", paid=1500)])).json()["id"]
        appr = (await mark_paid(c, run_id, account_id=CASH_A)).json()["approval"]
        assert (await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={},
                             headers=hdr("owner-a"))).status_code == 200
        r = await mark_paid(c, run_id, account_id=BANK_A, approval_id=appr["id"])   # друга сметка
        assert r.status_code == 409, r.text
        assert await _salaries(op) == []
    run(monkeypatch, backend, mode, scenario)


def test_07_each_salary_is_its_own_payment_three_400_do_not_wait(monkeypatch, backend, mode):
    """Р120: «всяка заплата е отделно движение» → 3 × 400 при лимит 1 000 минават без втори човек,
    дори сборът (1 200) е над лимита. Записано като наблюдение; поведението е по решение на
    екипа на WP-04 (salary_payout.needs_second_person — «най-голямата от редовете»)."""
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        run_id = (await create_run(c, [row("wb", paid=400), row("w2", paid=400),
                                        row("w3", paid=400)])).json()["id"]
        r = await mark_paid(c, run_id, account_id=CASH_A)
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р121 / Р122 — авансът
def test_08_apply_deduction_is_gone_410_old_deductions_stay_as_history(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.advances.insert_one({"id": "adv-1", "org_id": ORG_A, "user_id": "w1", "type": "advance",
                                      "amount": 200, "remaining_amount": 200, "status": "Open",
                                      "deductions": [], "manual_deductions": [{"id": "old", "amount": 10}]})
        before = await op.advances.find_one({"id": "adv-1"}, {"_id": 0})
        for who in ("admin-a", "owner-a", "acct-a"):
            r = await c.post("/api/advances/adv-1/apply-deduction", headers=hdr(who))
            assert r.status_code in (403, 410), (who, r.status_code, r.text)
            if r.status_code == 410:
                assert r.json()["detail"]["error_code"] == "ADVANCE_MANUAL_DEDUCTION_REMOVED"
        assert (await c.post("/api/advances/adv-1/apply-deduction", headers=hdr("admin-a"))).status_code == 410
        assert (await c.post("/api/advances/adv-1/apply-deduction", headers=hdr("tech-a"))).status_code == 403
        assert await op.advances.find_one({"id": "adv-1"}, {"_id": 0}) == before     # нищо не е пипнато
    run(monkeypatch, backend, mode, scenario)


def test_09_advance_is_deducted_through_the_run_and_repay_above_remainder_refused(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.advances.insert_one({"id": "adv-2", "org_id": ORG_A, "user_id": "w1", "type": "advance",
                                      "amount": 200, "remaining_amount": 200, "status": "Open",
                                      "deductions": []})
        r1 = row("w1", paid=450)
        r1["adjustments"] = [{"type": "advance", "title": "Аванс", "amount": 50, "ref_id": "adv-2"}]
        run_id = (await create_run(c, [r1])).json()["id"]
        assert (await mark_paid(c, run_id, account_id=CASH_A)).status_code == 200
        assert (await op.advances.find_one({"id": "adv-2"}))["remaining_amount"] == 150
        # Р122: връща повече от остатъка → отказ, записва се нищо
        before = await op.finance_payments.count_documents({})
        r = await c.post("/api/advances/adv-2/repay", params={"amount": 300, "account_id": CASH_A},
                         headers=hdr("admin-a"))
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "REPAY_ABOVE_REMAINING", r.text
        assert "150" in r.json()["detail"]["message"]
        assert await op.finance_payments.count_documents({}) == before
        assert (await op.advances.find_one({"id": "adv-2"}))["remaining_amount"] == 150
        # точната сума се записва
        r = await c.post("/api/advances/adv-2/repay", params={"amount": 150, "account_id": CASH_A},
                         headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        adv = await op.advances.find_one({"id": "adv-2"})
        assert adv["remaining_amount"] == 0 and adv["status"] == "Closed"
    run(monkeypatch, backend, mode, scenario)


def test_10_advance_given_from_cash_goes_through_payment_core(monkeypatch, backend, mode):
    """FLOW-006: авансът дава реално движение на пари през общото място (Р117)."""
    async def scenario(c, op):
        r = await c.post("/api/advances", headers=hdr("admin-a"), json={
            "user_id": "w1", "type": "advance", "amount": 120, "account_id": CASH_A,
            "date": "2026-12-10", "currency": "EUR"})
        assert r.status_code in (200, 201), r.text
        pays = await op.finance_payments.find({"org_id": ORG_A, "account_id": CASH_A,
                                               "direction": "Outflow"}, {"_id": 0}).to_list(None)
        assert len(pays) == 1 and pays[0]["amount"] == 120.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ роли
def test_11_roles_on_money_actions(monkeypatch, backend, mode):
    async def scenario(c, op):
        run_id = (await create_run(c, [row("w1", paid=100)])).json()["id"]
        for who in ("tech-a", "viewer-a", "site-a", "w1"):
            r = await mark_paid(c, run_id, who=who, account_id=CASH_A)
            assert r.status_code == 403, (who, r.status_code, r.text)
            r = await create_run(c, [row("w2", paid=50)], who=who)
            assert r.status_code == 403, (who, r.status_code, r.text)
        assert await _salaries(op) == []
        assert (await create_run(c, [row("w2", paid=50)], who="admin-b")).status_code in (400, 403, 404, 422)
        assert (await mark_paid(c, run_id, who="admin-b", account_id=CASH_A)).status_code == 404
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ допълнителни проби
def test_12_accountant_is_a_valid_second_person_r118(monkeypatch, backend, mode):
    """Р118: втори човек = Owner, Admin или счетоводител."""
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        run_id = (await create_run(c, [row("wb", paid=1500)])).json()["id"]
        appr = (await mark_paid(c, run_id, account_id=CASH_A)).json()["approval"]
        r = await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        assert (await mark_paid(c, run_id, account_id=CASH_A, approval_id=appr["id"])).status_code == 200
    run(monkeypatch, backend, mode, scenario)


def test_13_same_idempotency_key_twice_pays_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        run_id = (await create_run(c, [row("w1", paid=300), row("w2", paid=300)])).json()["id"]
        key = "same-key-1"
        a = await c.post("/api/pay-runs/%s/mark-paid" % run_id, json={"account_id": CASH_A},
                         headers=hdr("admin-a", key))
        b = await c.post("/api/pay-runs/%s/mark-paid" % run_id, json={"account_id": CASH_A},
                         headers=hdr("admin-a", key))
        assert a.status_code == 200, a.text
        assert b.status_code in (200, 409), b.text
        assert len(await _salaries(op)) == 2
    run(monkeypatch, backend, mode, scenario)


def test_14_rate_change_needs_second_person_flow002(monkeypatch, backend, mode):
    """WP-04: промяна на ставка = заявка, чака друг човек; същият не може да одобри."""
    async def scenario(c, op):
        r = await c.put("/api/employees/w1", json={"daily_rate": 130, "rate_change_reason": "повишение"},
                        headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        pend = r.json().get("rate_change_pending")
        assert pend and pend["status"] == "pending"
        prof = await op.employee_profiles.find_one({"user_id": "w1"})
        assert prof["daily_rate"] == 100                                    # старата стои
        r = await c.post("/api/employees/w1/rate-changes/%s/approve" % pend["id"], headers=hdr("admin-a"))
        assert r.status_code == 409
        r = await c.post("/api/employees/w1/rate-changes/%s/approve" % pend["id"], headers=hdr("owner-a"))
        assert r.status_code == 200, r.text
        assert (await op.employee_profiles.find_one({"user_id": "w1"}))["daily_rate"] == 130
        for who in ("tech-a", "viewer-a", "w2"):
            r = await c.get("/api/employees/w1/rate-history", headers=hdr(who))
            assert r.status_code == 403, (who, r.status_code)
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.xfail(strict=True, reason="BOT3-06")
def test_15_advance_above_limit_waits_for_second_person_r118(monkeypatch, backend, mode):
    """Р118: «всяко плащане» над лимита чака друг човек. Авансът е плащане от каса към човек
    (WP-04: «аванси през Payment Core»). POST /advances 2 000 € при лимит 1 000 € → трябва 202;
    днес минава с 201 (hr.py:412 няма approval_gate, а траншът на договор и общото плащане имат)."""
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        r = await c.post("/api/advances", headers=hdr("admin-a"), json={
            "user_id": "w1", "type": "advance", "amount": 2000, "account_id": CASH_A,
            "date": "2026-12-10", "currency": "EUR"})
        assert r.status_code == 202, r.status_code
        assert await op.finance_payments.count_documents({"category": {"$ne": "Заплата"}}) == 0
    run(monkeypatch, backend, mode, scenario)


def test_16_limit_setting_owner_admin_only_with_reason_and_audit(monkeypatch, backend, mode):
    """Р118: промяната на лимита е важно действие — Owner/Admin, с причина, с одит."""
    async def scenario(c, op):
        url = "/api/settings/payment-approval-limit"
        for who in ("acct-a", "tech-a", "worker-a", "viewer-a"):
            r = await c.put(url, json={"limit": 1000, "reason": "тест"}, headers=hdr(who))
            assert r.status_code == 403, (who, r.status_code)
        r = await c.put(url, json={"limit": 1000}, headers=hdr("owner-a"))
        assert r.status_code == 422                                   # без причина
        before = await op.audit_events.count_documents({})
        r = await c.put(url, json={"limit": 1000, "reason": "лимит за теста (В11)"}, headers=hdr("owner-a"))
        assert r.status_code == 200, r.text
        assert await op.audit_events.count_documents({}) > before
        got = await c.get(url, headers=hdr("acct-a"))
        assert got.status_code == 200 and got.json().get("limit") == 1000
        r = await c.put(url, json={"limit": -5, "reason": "x"}, headers=hdr("owner-a"))
        assert r.status_code in (400, 422)
    run(monkeypatch, backend, mode, scenario)
