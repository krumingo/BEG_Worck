"""RC90 WP-12 / BOT4-06 — задържането и финансовото приключване (FLOW-001 P-10, FLOW-004, FLOW-021).

Бъдещ падеж не спира и не се брои като неплатена фактура; изтекъл падеж спира, докато парите
не дойдат; без падеж приключването първо иска дата. Данните са измислени.
    TX: виж tests/rc90_bot4_support.py (real = replica set)
"""
import pytest

from tests.rc90_bot4_support import (PRJ, accepted_act, close_check, code_of, events, hdr, invoice_of,
                                     ok, real, run, sub_body)


async def _paid(c, paid, **layers):
    """Акт за 500 + ДДС = 600, издадена фактура и платено ``paid``."""
    act = await accepted_act(c, 40, retention_percent=10, **layers)
    inv = ok(await invoice_of(c, act), 201)
    ok(await c.post("/api/finance/invoices/%s/send" % inv["id"], headers=hdr("acct-a")))
    if paid:
        ok(await c.post("/api/finance/invoices/%s/payments" % inv["id"], headers=hdr("acct-a"), json={
            "amount": paid, "payment_method": "BankTransfer", "date": "2026-12-21"}), 201)
    return act, inv


async def _set_date(c, act_id, due, act_type="client_act", who="owner-a", key=None):
    return await c.post("/api/projects/%s/retention-due-date" % PRJ, headers=hdr(who, key), json={
        "act_type": act_type, "act_id": act_id, "due_date": due})


def _rows(chk, side="blockers"):
    return {b["kind"]: b.get("amount") for b in chk[side]}


async def _complete(op):
    await op.projects.update_one({"id": PRJ}, {"$set": {"status": "Completed"}})


@real
def test_01_only_the_really_unpaid_part_is_an_open_invoice(monkeypatch):
    async def sc(c, op):
        await _paid(c, 500.0, retention_due_date="2099-12-31")
        await _complete(op)
        chk = await close_check(c)
        assert _rows(chk) == {"receivable_open": 50.0}                # 600 − 500 − 50 задържане
        assert _rows(chk, "tracked") == {"retention_future": 50.0}
    run(monkeypatch, sc, backend="real")


@real
def test_02_a_draft_invoice_stays_open_with_its_whole_sum(monkeypatch):
    async def sc(c, op):
        act = await accepted_act(c, 40, retention_percent=10, retention_due_date="2099-12-31")
        ok(await invoice_of(c, act), 201)
        await _complete(op)
        assert _rows(await close_check(c)) == {"receivable_open": 600.0}
    run(monkeypatch, sc, backend="real")


@real
def test_03_a_due_retention_blocks_until_it_is_paid(monkeypatch):
    async def sc(c, op):
        _, inv = await _paid(c, 550.0, retention_due_date="2026-01-01")
        await _complete(op)
        assert _rows(await close_check(c)) == {"retention_due": 50.0}      # веднъж, не и като фактура
        ok(await c.post("/api/finance/invoices/%s/payments" % inv["id"], headers=hdr("acct-a"), json={
            "amount": 50.0, "payment_method": "BankTransfer", "date": "2026-12-21"}), 201)
        assert (await close_check(c))["can_close"] is True
    run(monkeypatch, sc, backend="real")


@real
def test_04_without_a_date_the_close_asks_for_it_first(monkeypatch):
    async def sc(c, op):
        act, _ = await _paid(c, 550.0)
        await _complete(op)
        chk = await close_check(c)
        assert _rows(chk) == {"retention_no_date": 50.0}
        assert "впишете дата" in chk["blockers"][0]["label"]
        assert chk["blockers"][0]["items"] == [{"act_type": "client_act", "act_id": act["id"],
                                                "number": act["act_number"], "amount": 50.0}]
        r = await c.post("/api/projects/%s/financial-close" % PRJ, headers=hdr("owner-a"),
                         json={"reason": "край"})
        assert r.status_code == 409 and code_of(r) == "FINANCIAL_CLOSE_BLOCKED"
        # забранени и грешни
        for who, status in (("acct-a", 403), ("site-a", 403), ("worker-a", 403), ("owner-b", 404)):
            assert (await _set_date(c, act["id"], "2099-12-31", who=who)).status_code == status, who
        assert (await _set_date(c, act["id"], "2099-12-31", key=False)).status_code == 428
        for due in (None, "31.12.2099", "2099-13-01", 20991231):
            assert (await _set_date(c, act["id"], due)).status_code == 422, due
        assert (await _set_date(c, "няма", "2099-12-31")).status_code == 404
        assert (await _set_date(c, act["id"], "2099-12-31", act_type="invoice")).status_code == 422
        assert await events(op, "client_act.retention_due_date_set") == 0
        # датата се вписва веднъж
        a = ok(await _set_date(c, act["id"], "2099-12-31", key="d1"))
        assert ok(await _set_date(c, act["id"], "2099-12-31", key="d1")) == a
        assert await events(op, "client_act.retention_due_date_set") == 1
        r = await _set_date(c, act["id"], "2030-01-01")                # уговорена дата не се мести
        assert r.status_code == 409 and code_of(r) == "RETENTION_DATE_SET"
        chk = await close_check(c)
        assert chk["can_close"] is True and _rows(chk, "tracked") == {"retention_future": 50.0}
        ok(await c.post("/api/projects/%s/financial-close" % PRJ, headers=hdr("owner-a"),
                        json={"reason": "край"}))
    run(monkeypatch, sc, backend="real")


@real
def test_05_the_same_for_a_subcontractor(monkeypatch):
    async def sc(c, op):
        async def act(**kw):
            a = ok(await c.post("/api/subcontractor-acts", headers=hdr("acct-a"),
                                json=sub_body(40, retention_percent=10, **kw)), 201)
            ok(await c.post("/api/subcontractor-acts/%s/confirm" % a["id"], headers=hdr("owner-a")))
            return a
        a = await act()                                                 # 200, задържани 20
        await _complete(op)
        assert _rows(await close_check(c)) == {"subcontractor_payable": 180.0, "retention_no_date": 20.0}
        ok(await c.post("/api/subcontractor-payments", headers=hdr("owner-a"), json={
            "package_id": "bot4-pkg", "act_id": a["id"], "amount": 180, "account_id": "acc-bank-a"}), 201)
        assert _rows(await close_check(c)) == {"retention_no_date": 20.0}
        ok(await _set_date(c, a["id"], "2099-12-31", act_type="subcontractor_act"))
        chk = await close_check(c)
        assert chk["can_close"] is True and _rows(chk, "tracked") == {"subcontractor_retention": 20.0}
        # падежът дойде: дължи се днес, без друг запис по пакета
        await op.subcontractor_acts.update_one({"id": a["id"]},
                                               {"$set": {"retention_due_date": "2026-01-01"}})
        assert _rows(await close_check(c)) == {"subcontractor_payable": 20.0}
    run(monkeypatch, sc, backend="real")
