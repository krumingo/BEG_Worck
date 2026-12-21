"""
RC90 fix-04c / Р206 (FLOW-006, „Запис + предупреждение“): пари от каса, след които салдото ѝ е
под нула, се записват, а отговорът и одитът носят предупреждение. Салдото е това от екрана.

    PYTHONPATH=. pytest tests/test_wp04_10_cash_below_zero.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    BANK_A, CASH_A, ORG_A, PRJ1, backend, create_run, hdr, mark_paid, mode, row, run, set_limit,
)
from tests.test_wp04_09_day_total_warning import EVENT as DAY_EVENT, advance

EVENT = "finance.payment.cash_negative_warning"
DAY, CASH = "DAY_TOTAL_ABOVE_LIMIT", "CASH_BALANCE_NEGATIVE"


async def opening(op, amount, account=CASH_A):
    await op.financial_accounts.update_one({"id": account}, {"$set": {"opening_balance": amount}})


async def post(c, url, who="acct-a", key=None, expect=201, **body):
    r = await c.post("/api" + url, headers=hdr(who, key), json=body)
    assert r.status_code == expect, r.text
    return r.json()


async def pay(c, amount, account=CASH_A, key=None, name="Доставчик Тест", direction="Outflow"):
    return await post(c, "/finance/payments", key=key, direction=direction, amount=amount, date="2026-12-21",
                      method="Cash" if account == CASH_A else "BankTransfer", account_id=account,
                      counterparty_name=name)


async def on_screen(c, account=CASH_A):
    accounts = (await c.get("/api/finance/accounts", headers=hdr("acct-a"))).json()
    return next(a["current_balance"] for a in accounts if a["id"] == account)


async def events(op, action=EVENT):
    return await op.audit_events.find({"action": action}, {"_id": 0}).to_list(None)


def cash(body, balance):
    (w,) = [w for w in body["payment_warnings"] if w["code"] == CASH]
    assert w["balance"] == balance and "%.2f" % balance in w["message"] and w["account_id"] == CASH_A
    return w


def test_01_exactly_zero_is_fine_below_zero_is_recorded_and_warns(monkeypatch, backend, mode):
    async def scenario(c, op):
        await opening(op, 100.10)
        assert "payment_warnings" not in await pay(c, 60.05)
        assert "payment_warnings" not in await pay(c, 40.05)          # точно до нула
        assert await on_screen(c) == 0
        assert await events(op) == []
        p = await pay(c, 0.01)
        w = cash(p, -0.01)
        assert w["account_name"] in w["message"] and w["payment_id"] == p["id"]
        assert await on_screen(c) == -0.01                            # същото число като на екрана
        from app.services.accountable import balance_of               # и като в алармата на WP-16
        desk = await op.financial_accounts.find_one({"id": CASH_A})
        rows = await op.finance_payments.find({"account_id": CASH_A}).to_list(None)
        assert balance_of(desk, rows) == -0.01
        assert await op.finance_payments.count_documents({"org_id": ORG_A}) == 3
        (e,) = await events(op)
        assert (e["entity_id"], e["actor_id"], e["source_flow"]) == (p["id"], "acct-a", "FLOW-006")
        assert {k: e["structured_diff"][k] for k in ("account_id", "balance", "amount")} == {
            "account_id": CASH_A, "balance": -0.01, "amount": 0.01}
    run(monkeypatch, backend, mode, scenario)


def test_02_a_desk_already_below_zero_warns_every_time_until_it_is_filled(monkeypatch, backend, mode):
    async def scenario(c, op):
        await opening(op, -50)
        cash(await pay(c, 10), -60.0)
        cash(await pay(c, 5), -65.0)
        assert "payment_warnings" not in await pay(c, 20, direction="Inflow")     # приход не е плащане
        cash(await pay(c, 1), -46.0)
        assert len(await events(op)) == 3
        await pay(c, 100, direction="Inflow")
        assert "payment_warnings" not in await pay(c, 1)
        assert len(await events(op)) == 3
    run(monkeypatch, backend, mode, scenario)


def test_03_a_bank_account_does_not_warn(monkeypatch, backend, mode):
    async def scenario(c, op):
        await opening(op, 0, BANK_A)
        assert "payment_warnings" not in await pay(c, 500, BANK_A)
        assert await on_screen(c, BANK_A) == -500
        assert await events(op) == []
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("kind", ["ръчно", "аванс"])
def test_04_the_same_key_again_one_payment_one_event(monkeypatch, backend, mode, kind):
    async def scenario(c, op):
        await opening(op, 0)

        async def give():
            return await (pay(c, 30, key="same") if kind == "ръчно" else advance(c, 30, key="same"))
        first = await give()
        cash(first, -30.0)
        await pay(c, 5)                                   # между двете касата се мести
        again = await give()
        assert again["id"] == first["id"] and again["payment_warnings"] == first["payment_warnings"]
        assert await op.finance_payments.count_documents({"org_id": ORG_A}) == 2
        assert len(await events(op)) == 2                 # едно за повторената, едно за другата
    run(monkeypatch, backend, mode, scenario)


def test_05_both_warnings_for_one_payment(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await opening(op, 1000)
        assert "payment_warnings" not in await advance(c, 600)
        p = await advance(c, 600)
        assert [w["code"] for w in p["payment_warnings"]] == [DAY, CASH]
        cash(p, -200.0)
        assert len(await events(op)) == 1 and len(await events(op, DAY_EVENT)) == 1
        # записите на модула не пазят копие: тях ги четат и роли, които не виждат касата
        assert await op.advances.count_documents({"payment_warnings": {"$exists": True}}) == 0
    run(monkeypatch, backend, mode, scenario)


def test_06_a_payment_waiting_for_the_second_person_warns_only_when_paid(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        await opening(op, 0)
        waiting = await advance(c, 1500, expect=202)
        assert "payment_warnings" not in waiting and await events(op) == []
        aid = waiting["approval"]["id"]
        await post(c, "/payment-approvals/%s/approve" % aid, who="owner-a", expect=200)
        cash(await advance(c, 1500, approval_id=aid), -1500.0)
    run(monkeypatch, backend, mode, scenario)


def test_07_a_pay_run_a_transfer_and_accountable_money(monkeypatch, backend, mode):
    async def scenario(c, op):
        await opening(op, 700)
        r = await create_run(c, [row("w1", 500), row("w2", 500)])
        r = await mark_paid(c, r.json()["id"], account_id=CASH_A)
        assert r.status_code == 200, r.text
        cash(r.json(), -300.0)                            # само вторият работник минава под нула
        t = await post(c, "/finance/transfers", key="t", from_account_id=CASH_A, to_account_id=BANK_A, amount=10)
        cash(t, -310.0)
        assert await post(c, "/finance/transfers", key="t", from_account_id=CASH_A, to_account_id=BANK_A,
                          amount=10) == t
        cash(await post(c, "/accountable/issue", who="owner-a", holder_user_id="w1", amount=20,
                        from_account_id=CASH_A), -330.0)
        assert len(await events(op)) == 3
        assert "payment_warnings" not in await post(c, "/finance/transfers", from_account_id=BANK_A,
                                                    to_account_id=CASH_A, amount=5)       # към касата
    run(monkeypatch, backend, mode, scenario)


def test_08_a_persons_accountable_cash_below_zero_is_not_a_desk(monkeypatch, backend, mode):
    async def scenario(c, op):
        issued = await post(c, "/accountable/issue", who="owner-a", holder_user_id="w1", amount=20,
                            from_account_id=BANK_A)
        # Р123: под нула = фирмата дължи на човека; не е каса на минус
        assert "payment_warnings" not in await post(
            c, "/finance/payments", direction="Outflow", amount=50, date="2026-12-21", method="BankTransfer",
            account_id=issued["account_id"], counterparty_name="Магазин Тест")
        assert await on_screen(c, issued["account_id"]) == -30
        # и „вече на минус“ не предупреждава
        assert "payment_warnings" not in await pay(c, 5, issued["account_id"])
        assert await events(op) == []
    run(monkeypatch, backend, mode, scenario)


def test_09_the_balance_only_for_a_role_that_sees_the_desk(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.routes.finance import finance_permission
        from app.services import payment_core as core
        from app.tenancy.data_access import TenantData
        await opening(op, 0)
        for i, role in enumerate(("Owner", "Admin", "Accountant", "SiteManager", "Technician", "Worker", "Viewer")):
            ctx = core.PaymentContext(user={"id": "admin-a", "org_id": ORG_A, "role": role}, db=op,
                                      tenant=TenantData.for_resolved_org(op, ORG_A))
            p = await core.record_payment(
                ctx, direction="Outflow", amount=10, currency="EUR", date="2026-12-21", method="Cash",
                account_id=CASH_A, counterparty_name="", reference="", note="", source="test")
            for body in (p, core.warnings_of(ctx), await core.replayed_warnings(ctx, p["id"])):
                (w,) = body["payment_warnings"]
                assert ("balance" in w) == finance_permission({"role": role}) == ("-%d.00" % (10 * (i + 1)) in w["message"])
                assert "е на минус" in w["message"]
        assert len(await events(op)) == 7                # одитът пази салдото за всички
        assert all(e["structured_diff"]["balance"] < 0 for e in await events(op))
    run(monkeypatch, backend, mode, scenario)
