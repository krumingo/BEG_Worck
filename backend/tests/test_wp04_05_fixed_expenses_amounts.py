"""
RC90 fix-04 / BOT3-03, BOT3-04 (FLOW-024, CLAUDE.md §14): сумите на постоянните разходи.
Невалидна, липсваща или отрицателна сума → 422 с ясен български текст; записът за месеца остава
какъвто е бил.

    PYTHONPATH=. pytest tests/test_wp04_05_fixed_expenses_amounts.py -q --noconftest -p no:cacheprovider
"""
import json

import pytest

from tests.rc90_bot3_support import ORG_A, backend, hdr, mode, run  # noqa: F401  (fixtures)

URL, MONTH = "/api/fixed-expenses", "2026-12"
GOOD = {"month": MONTH, "categories": [{"name": "Офис", "amount": 800}]}

BAD = [('"abc"', "трябва да е число"), ('"50"', "трябва да е число"), ("true", "трябва да е число"),
       ("[]", "трябва да е число"), ("NaN", "трябва да е число"), ("1e309", "трябва да е число"),
       ("-50", "отрицателна"), ("-0.01", "отрицателна"),
       ("null", "Въведете сума"), (None, "Въведете сума")]


def _run(monkeypatch, backend, mode, scenario):
    from app.routes import overhead_realtime
    run(monkeypatch, backend, mode, scenario, extra_routers=(overhead_realtime,))


@pytest.mark.parametrize("raw,text", BAD)
def test_01_a_bad_amount_is_422_with_a_clear_text_and_the_month_stays(monkeypatch, backend, mode, raw, text):
    async def scenario(c, op):
        assert (await c.put(URL, json=GOOD, headers=hdr("acct-a"))).status_code == 200
        row = '{"name": "Наем"%s}' % ("" if raw is None else ', "amount": ' + raw)
        r = await c.put(URL, content=('{"month": "%s", "categories": [%s, %s]}' % (
            MONTH, json.dumps(GOOD["categories"][0]), row)).encode(),
            headers={**hdr("acct-a"), "Content-Type": "application/json"})
        assert r.status_code == 422, r.text
        assert text in r.json()["detail"] and "Наем" in r.json()["detail"]
        doc = await op.fixed_expenses.find_one({"org_id": ORG_A, "month": MONTH})
        assert doc["total"] == 800 and doc["categories"] == GOOD["categories"]
    _run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("who", ["owner-a", "admin-a", "acct-a"])
def test_02_valid_amounts_are_saved_as_before(monkeypatch, backend, mode, who):
    async def scenario(c, op):
        cats = [{"name": "Наем", "amount": 800}, {"category": "Софтуер", "amount": 120.55},
                {"name": "Телефони", "amount": 0}]
        r = await c.put(URL, json={"month": MONTH, "categories": cats}, headers=hdr(who))
        assert r.status_code == 200 and r.json()["total"] == 920.55, r.text
        assert r.json()["categories"] == cats
        r = await c.put(URL, json={"month": MONTH, "categories": []}, headers=hdr(who))
        assert r.status_code == 200 and r.json()["total"] == 0
    _run(monkeypatch, backend, mode, scenario)


def test_03_a_row_that_is_not_an_object_is_422(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await c.put(URL, json={"month": MONTH, "categories": ["Наем"]}, headers=hdr("acct-a"))
        assert r.status_code == 422 and "ред 1" in r.json()["detail"]
        assert await op.fixed_expenses.count_documents({}) == 0
    _run(monkeypatch, backend, mode, scenario)
