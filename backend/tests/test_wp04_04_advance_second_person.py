"""
RC90 fix-04 / BOT3-06 (Р118, В11, FLOW-006 / FLOW-028): аванс или заем над лимита на фирмата чака
втори човек през approval_gate на Payment Core — както транша на договор и общото плащане.
До одобрението няма аванс и няма движение на пари.

    PYTHONPATH=. pytest tests/test_wp04_04_advance_second_person.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    BANK_A, CASH_A, ORG_A, WORKERS, backend, create_run, hdr, mode, row, run, set_limit,
)

ACTION = "hr.advance.create"


def _body(**kw):
    return {"user_id": "w1", "type": "Advance", "amount": 2000, "account_id": CASH_A,
            "issued_date": "2026-12-10", "currency": "EUR", **kw}


async def _give(c, who="admin-a", key=None, **kw):
    return await c.post("/api/advances", json=_body(**kw), headers=hdr(who, key))


async def _decide(c, appr_id, who, verb="approve", **body):
    return await c.post("/api/payment-approvals/%s/%s" % (appr_id, verb), json=body, headers=hdr(who))


async def _nothing_paid(op):
    return (await op.advances.count_documents({"org_id": ORG_A}) == 0
            and await op.finance_payments.count_documents({"org_id": ORG_A}) == 0)


@pytest.mark.parametrize("second", ["owner-a", "acct-a"])
def test_01_over_the_limit_waits_and_the_second_person_releases_it(monkeypatch, backend, mode, second):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        r = await _give(c)
        assert r.status_code == 202, r.text
        body = r.json()
        appr = body["approval"]
        assert body["approval_required"] is True and "одобрение" in body["message"]
        assert appr["status"] == "pending" and appr["action"] == ACTION and appr["amount"] == 2000
        assert await _nothing_paid(op)
        assert (await c.get("/api/advances", headers=hdr("acct-a"))).json() == []   # не се брои за даден
        # още не е одобрено; същият човек не може да одобри (Р118)
        r = await _give(c, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_NOT_APPROVED"
        r = await _decide(c, appr["id"], "admin-a")
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_SAME_PERSON"
        for who in ("tech-a", "site-a", "viewer-a", "worker-a"):
            assert (await _decide(c, appr["id"], who)).status_code == 403, who
        assert (await _decide(c, appr["id"], second)).status_code == 200
        assert await _nothing_paid(op)                     # самото одобрение не мести пари
        r = await _give(c, key="pay-1", approval_id=appr["id"])
        assert r.status_code == 201, r.text
        adv = r.json()
        assert adv["amount"] == adv["remaining_amount"] == 2000 and adv["status"] == "Open"
        assert adv["payment_approval_id"] == appr["id"]
        pays = await op.finance_payments.find({"org_id": ORG_A}, {"_id": 0}).to_list(None)
        assert [(p["amount"], p["direction"], p["account_id"], p["advance_id"], p["approval_id"])
                for p in pays] == [(2000, "Outflow", CASH_A, adv["id"], appr["id"])]
        # повторение със същия ключ → същият аванс; друг ключ → одобрението е за една употреба
        assert (await _give(c, key="pay-1", approval_id=appr["id"])).json()["id"] == adv["id"]
        r = await _give(c, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_ALREADY_USED"
        assert await op.finance_payments.count_documents({"org_id": ORG_A}) == 1
        assert await op.advances.count_documents({"org_id": ORG_A}) == 1
    run(monkeypatch, backend, mode, scenario)


def test_02_at_or_under_the_limit_or_without_a_limit_pays_at_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        assert (await _give(c, amount=5000)).status_code == 201          # лимитът е изключен
        await set_limit(op, 1000.0)
        assert (await _give(c, amount=1000)).status_code == 201          # точно на лимита
        # всяко плащане се мери само (сборът за деня само предупреждава: Р205, test_wp04_09)
        assert (await _give(c, amount=900)).status_code == 201
        assert await op.payment_approvals.count_documents({}) == 0
        assert await op.finance_payments.count_documents({"org_id": ORG_A}) == 3
    run(monkeypatch, backend, mode, scenario)


def test_03_the_same_key_gives_the_same_waiting_request(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        a, b = await _give(c, key="same"), await _give(c, key="same")
        assert (a.status_code, b.status_code) == (202, 202)
        assert a.json()["approval"]["id"] == b.json()["approval"]["id"]
        assert await op.payment_approvals.count_documents({}) == 1
        assert await _nothing_paid(op)
        r = await c.post("/api/advances", json=_body(), headers=hdr("admin-a", False))
        assert r.status_code == 428 and await op.payment_approvals.count_documents({}) == 1
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("change", [{"amount": 2500}, {"account_id": BANK_A}, {"user_id": "w2"}])
def test_04_the_approval_is_for_this_exact_advance(monkeypatch, backend, mode, change):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        appr = (await _give(c)).json()["approval"]
        assert (await _decide(c, appr["id"], "owner-a")).status_code == 200
        r = await _give(c, approval_id=appr["id"], **change)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_MISMATCH"
        assert await _nothing_paid(op)
    run(monkeypatch, backend, mode, scenario)


def test_05_a_rejected_advance_is_never_given(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        appr = (await _give(c)).json()["approval"]
        assert (await _decide(c, appr["id"], "owner-a", "reject", reason="без основание")).status_code == 200
        r = await _give(c, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_NOT_APPROVED"
        assert await _nothing_paid(op)
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("kw", [{"type": "Loan"}, {"account_id": None},
                                {"type": "Loan", "user_id": None, "guest_name": "Външен Човек"}])
def test_06_loans_and_advances_without_an_account_follow_the_same_limit(monkeypatch, backend, mode, kw):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        assert (await _give(c, **kw)).status_code == 202
        assert await _nothing_paid(op)
    run(monkeypatch, backend, mode, scenario)


def test_07_a_waiting_advance_cannot_be_deducted_from_a_salary(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        appr = (await _give(c)).json()["approval"]
        r = await create_run(c, [{**row("w1", paid=100), "adjustments": [
            {"type": "advance", "amount": 50, "title": "Аванс", "ref_id": appr["id"]}]}])
        assert r.status_code == 422, r.text
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "1e309"])
def test_08_a_number_that_is_not_finite_never_slips_past_the_limit(monkeypatch, backend, mode, bad):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        raw = '{"user_id": "w1", "type": "Advance", "account_id": "%s", "amount": %s}' % (CASH_A, bad)
        r = await c.post("/api/advances", content=raw,
                         headers={**hdr("admin-a"), "Content-Type": "application/json"})
        assert 400 <= r.status_code < 500, r.status_code
        assert await _nothing_paid(op)
    run(monkeypatch, backend, mode, scenario)
