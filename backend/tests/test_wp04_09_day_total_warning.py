"""
RC90 fix-04c / Р205 (допълва Р118; FLOW-006): няколко плащания към един човек за един ден
(българско време), заедно над лимита → последното минава веднага, с предупреждение в отговора и
едно събитие в одита. Лимитът за втори човек остава за всяко отделно плащане.

    PYTHONPATH=. pytest tests/test_wp04_09_day_total_warning.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    BANK_A, CARD_A, CASH_A, ORG_A, PRJ1, approve, backend, create_run, draft, hdr, mark_paid, mode, row,
    run as _run, set_limit, submit,
)

EVENT = "finance.payment.day_total_warning"
NAME = "w1 Тест"                                  # така се казва w1 в данните на теста


def run(monkeypatch, backend, mode, scenario, **kw):
    """Касата е пълна: тук се гледа само денят (каса на минус, Р206 — test_wp04_10)."""
    async def full(c, op):
        await op.financial_accounts.update_one({"id": CASH_A}, {"$set": {"opening_balance": 100000}})
        return await scenario(c, op)
    return _run(monkeypatch, backend, mode, full, **kw)


async def advance(c, amount=600, key=None, user_id="w1", expect=201, **kw):
    r = await c.post("/api/advances", headers=hdr("admin-a", key), json={
        "user_id": user_id, "type": "Advance", "amount": amount, "account_id": CASH_A,
        "issued_date": "2026-12-10", "currency": "EUR", **kw})
    assert r.status_code == expect, r.text
    return r.json()


async def manual(c, amount, name, key=None, expect=201, **kw):
    r = await c.post("/api/finance/payments", headers=hdr("acct-a", key), json={
        "direction": "Outflow", "amount": amount, "date": "2026-12-21", "method": "BankTransfer",
        "account_id": BANK_A, "counterparty_name": name, **kw})
    assert r.status_code == expect, r.text
    return r.json()


async def events(op):
    return await op.audit_events.find({"action": EVENT}, {"_id": 0}).to_list(None)


def the(body, count, total, limit=1000.0):
    (w,) = body["payment_warnings"]
    assert (w["code"], w["count"], w["total"], w["limit"]) == ("DAY_TOTAL_ABOVE_LIMIT", count, total, limit)
    assert "%d плащания" % count in w["message"] and "%.2f" % total in w["message"]
    return w


def test_01_600_and_600_the_second_passes_with_a_warning(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        assert "payment_warnings" not in await advance(c)
        second = await advance(c)
        w = the(second, 2, 1200.0)
        assert w["payee"] == NAME and w["payment_id"] == second["payment_id"]
        assert second["status"] == "Open" and await op.payment_approvals.count_documents({}) == 0
        rows = await op.finance_payments.find({"org_id": ORG_A}).to_list(None)
        assert [r["amount"] for r in rows] == [600, 600]
        assert [r["id"] for r in rows if r.get("payment_warnings")] == [second["payment_id"]]
        (e,) = await events(op)
        assert (e["entity_id"], e["actor_id"], e["source_flow"]) == (second["payment_id"], "admin-a", "FLOW-006")
        assert {k: e["structured_diff"][k] for k in ("count", "total", "limit", "amount", "payee_user_id")} == {
            "count": 2, "total": 1200.0, "limit": 1000.0, "amount": 600, "payee_user_id": "w1"}
        third = await advance(c, 100)                    # и следващото за деня предупреждава
        the(third, 3, 1300.0)
        assert len(await events(op)) == 2
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("second", [300, 400])           # 900 и точно на лимита
def test_02_together_within_the_limit_no_warning(monkeypatch, backend, mode, second):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await advance(c)
        assert "payment_warnings" not in await advance(c, second)
        assert await events(op) == []
    run(monkeypatch, backend, mode, scenario)


def test_03_a_reversed_payment_does_not_count(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        first = await manual(c, 600, "Фирма Тест")
        r = await c.request("DELETE", "/api/finance/payments/" + first["id"], headers=hdr("acct-a"),
                            json={"reason": "грешка"})
        assert r.status_code == 200, r.text
        assert "payment_warnings" not in await manual(c, 600, "Фирма Тест")
        the(await manual(c, 600, "Фирма Тест"), 2, 1200.0)
        assert len(await events(op)) == 1
    run(monkeypatch, backend, mode, scenario)


def test_04_two_people_are_counted_apart(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await advance(c)
        assert "payment_warnings" not in await advance(c, user_id="w2")
        await op.users.update_many({"id": {"$in": ["w1", "w2"]}}, {"$set": {"name": "Иван Тестов"}})
        await advance(c, 100)                             # същото име, но друг човек (user_id)
        assert "payment_warnings" not in await advance(c, 200, user_id="w2")
        assert "payment_warnings" not in await manual(c, 600, "Първа ЕООД")
        assert "payment_warnings" not in await manual(c, 600, "Втора ЕООД")
        assert "payment_warnings" not in await manual(c, 600, "")          # без име не е никой
        assert "payment_warnings" not in await manual(c, 600, "")
        assert await events(op) == []
    run(monkeypatch, backend, mode, scenario)


def test_05_the_day_is_the_bulgarian_one(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.services import payment_core as core
        from app.tenancy.data_access import TenantData
        await set_limit(op, 1000.0)

        async def pay(now, name):
            ctx = core.PaymentContext(user={"id": "admin-a", "org_id": ORG_A, "role": "Admin"}, db=op,
                                      tenant=TenantData.for_resolved_org(op, ORG_A))
            return await core.record_payment(
                ctx, direction="Outflow", amount=600, currency="EUR", date=now[:10], method="Cash",
                account_id=CASH_A, counterparty_name=name, reference="", note="", source="test",
                now=now + "+00:00")
        # зима (UTC+2): 23:59 и 00:01 българско време са два дни, макар и един ден по UTC
        await pay("2026-12-20T21:59:00.000001", "Зима")
        assert "payment_warnings" not in await pay("2026-12-20T22:01:00", "Зима")
        # 00:01 и 23:59 са един български ден, макар и два дни по UTC
        w = the(await pay("2026-12-21T21:59:59.999999", "Зима"), 2, 1200.0)
        assert w["day"] == "2026-12-21"
        # лято (UTC+3)
        await pay("2026-07-10T20:59:00", "Лято")
        assert "payment_warnings" not in await pay("2026-07-10T21:01:00", "Лято")
        assert core.pay_day("2026-12-20T22:00:00+00:00") == (
            "2026-12-21", "2026-12-20T22:00:00+00:00", "2026-12-21T22:00:00+00:00")
    run(monkeypatch, backend, mode, scenario)


def test_06_no_limit_no_warning(monkeypatch, backend, mode):
    async def scenario(c, op):
        for _ in range(3):
            assert "payment_warnings" not in await advance(c, 900)
        await set_limit(op, None)
        assert "payment_warnings" not in await advance(c, 900)
        assert await events(op) == []
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("give", [advance, lambda c, a, key: manual(c, a, NAME, key)], ids=["аванс", "ръчно"])
def test_07_the_same_key_again_one_payment_one_warning(monkeypatch, backend, mode, give):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await advance(c)
        first = await give(c, 600, key="same")
        the(first, 2, 1200.0)
        again = await give(c, 600, key="same")
        assert again["id"] == first["id"] and again["payment_warnings"] == first["payment_warnings"]
        assert await op.finance_payments.count_documents({"org_id": ORG_A}) == 2
        assert len(await events(op)) == 1
    run(monkeypatch, backend, mode, scenario)


def test_08_alone_above_the_limit_waits_as_before_and_does_not_warn(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await advance(c)
        waiting = await advance(c, 1500, expect=202)
        assert waiting["approval_required"] is True and "payment_warnings" not in waiting
        assert await op.finance_payments.count_documents({"org_id": ORG_A}) == 1
        aid = waiting["approval"]["id"]
        assert (await c.post("/api/payment-approvals/%s/approve" % aid, json={}, headers=hdr("owner-a"))).status_code == 200
        assert "payment_warnings" not in await advance(c, 1500, approval_id=aid)
        assert await events(op) == []
        the(await advance(c, 50), 3, 2150.0)             # одобреното е реално плащане за деня
    run(monkeypatch, backend, mode, scenario)


def test_09_salary_and_manual_payment_to_the_same_person_add_up(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await advance(c, 700)
        await advance(c, 100, user_id="w2")
        r = await create_run(c, [row("w1", 500), row("w2", 500)])
        assert r.status_code in (200, 201), r.text
        r = await mark_paid(c, r.json()["id"], account_id=CASH_A)
        assert r.status_code == 200, r.text
        assert the(r.json(), 2, 1200.0)["payee"] == NAME        # само w1: w2 е 600 €
        w = the(await manual(c, 10, "  W1   ТЕСТ "), 3, 1210.0)    # ръчно, по име
        assert w["count"] == 3
        assert len(await events(op)) == 2
    run(monkeypatch, backend, mode, scenario)


def test_10_transfers_accountable_money_and_receipts_do_not_count(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        for _ in range(2):                                 # Р194: подотчетни пари от Owner
            r = await c.post("/api/accountable/issue", headers=hdr("owner-a"), json={
                "holder_user_id": "w1", "amount": 900, "from_account_id": CASH_A})
            assert r.status_code == 201 and "payment_warnings" not in r.json(), r.text
            r = await c.post("/api/finance/transfers", headers=hdr("acct-a"), json={      # Р132
                "from_account_id": BANK_A, "to_account_id": CASH_A, "amount": 900})
            assert r.status_code == 201 and "payment_warnings" not in r.json(), r.text
        for _ in range(2):                                 # два бона с фирмената карта, парите вече са дадени
            d = await draft(c, "tech-a", paid_with="card", supplier_name="Магазин Тест")
            await submit(c, "tech-a", d["id"])
            r = await approve(c, d["id"], body={"account_id": CARD_A})
            assert r.status_code == 201, r.text
        assert "payment_warnings" not in await advance(c)
        assert await events(op) == []
    run(monkeypatch, backend, mode, scenario)


def test_11_a_failure_of_the_check_never_fails_the_payment(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.services import payment_core as core
        await set_limit(op, 1000.0)
        await advance(c)

        def boom(_):
            raise RuntimeError("no zone")
        monkeypatch.setattr(core, "pay_day", boom)
        assert "payment_warnings" not in await advance(c)
        assert await op.finance_payments.count_documents({"org_id": ORG_A}) == 2
    run(monkeypatch, backend, mode, scenario)


def test_12_tranches_subcontractors_expenses_and_supplier_invoices_carry_it_too(monkeypatch, backend, mode):
    from app.routes import subcontractors

    # Лимитът на пакета (резервация и сборове) иска $round — mongomock го няма; той си има тестове
    # на истинска Mongo (test_p2_02, test_sub_adv_01). Тук се гледат само плащането и отговорът.
    async def skip(*_a, **_k):
        return None
    for name in ("_reserve_within_certified", "_reserve_advance", "_confirm_advance", "_refresh_package_totals"):
        monkeypatch.setattr(subcontractors, name, skip)

    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await op.contract_payments.insert_one({
            "id": "cp-1", "org_id": ORG_A, "worker_id": "w1", "worker_name": NAME, "site_id": PRJ1,
            "status": "active", "tranches": [{"amount": 600, "status": "pending"} for _ in range(2)]})
        got = []
        for i in range(2):
            r = await c.post("/api/contract-payments/cp-1/pay-tranche", headers=hdr("admin-a", "t%d" % i),
                             json={"tranche_index": i, "account_id": CASH_A, "date": "2026-12-21"})
            assert r.status_code == 200, r.text
            got.append(r.json())
        assert "payment_warnings" not in got[0]
        the(got[1], 2, 1200.0)
        r = await c.post("/api/contract-payments/cp-1/pay-tranche", headers=hdr("admin-a", "t1"),
                         json={"tranche_index": 1, "account_id": CASH_A, "date": "2026-12-21"})
        assert r.json()["payment_warnings"] == got[1]["payment_warnings"]        # повторение

        await op.subcontractor_packages.insert_one({
            "id": "pkg", "org_id": ORG_A, "project_id": PRJ1, "subcontractor_id": "sub-1",
            "subcontractor_name": "Бригада Тест", "currency": "EUR", "status": "partially_certified",
            "contract_total": 5000, "certified_total": 3200, "paid_total": 0})
        r = await c.post("/api/subcontractor-packages/pkg/advances", headers=hdr("owner-a"),
                         json={"amount": 600, "reason": "материали", "account_id": CASH_A})
        assert r.status_code == 201 and "payment_warnings" not in r.json(), r.text
        for _ in range(2):                                  # второто е повторение със същия ключ
            r = await c.post("/api/subcontractor-payments", headers=hdr("acct-a", "sub"),
                             json={"package_id": "pkg", "amount": 600, "account_id": CASH_A})
            assert r.status_code == 201, r.text
            the(r.json(), 2, 1200.0)
        # записът на подизпълнителя го четат и роли без достъп до касата: без копие в него
        assert await op.subcontractor_payments.count_documents({"payment_warnings": {"$exists": True}}) == 0
        r = await c.post("/api/subcontractor-packages/pkg/advances", headers=hdr("owner-a"),
                         json={"amount": 100, "reason": "материали", "account_id": CASH_A})
        the(r.json(), 3, 1300.0)

        for i in range(2):
            r = await c.post("/api/finance/other-expense", headers=hdr("acct-a"), json={
                "project_id": PRJ1, "amount": 600, "method": "Cash", "counterparty_name": "Храна Тест"})
            assert r.status_code == 201 and ("payment_warnings" in r.json()) == (i == 1), r.text
        await op.invoices.insert_one({
            "id": "inv-s", "org_id": ORG_A, "invoice_no": "S1", "direction": "Received", "status": "Sent",
            "currency": "EUR", "counterparty_name": "Доставчик Тест", "lines": [], "subtotal": 1200.0,
            "vat_amount": 0.0, "total": 1200.0, "paid_amount": 0.0, "remaining_amount": 1200.0,
            "issue_date": "2026-12-20", "due_date": "2026-12-30"})
        for i in range(2):
            r = await c.post("/api/finance/invoices/inv-s/payments", headers=hdr("acct-a"),
                             json={"amount": 600, "method": "BankTransfer", "account_id": BANK_A})
            assert r.status_code == 201 and ("payment_warnings" in r.json()) == (i == 1), r.text
        assert len(await events(op)) == 5
    run(monkeypatch, backend, mode, scenario, extra_routers=(subcontractors,))
