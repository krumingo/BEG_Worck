"""
RC90 fix-04b / BOT3-05 (CLAUDE.md §14, FLOW-024): сумата на режиен разход — липсваща, текстова,
безкрайна или отрицателна — се отказва с 422 и български текст, при запис и при редакция; нищо
не се записва. Същата проверка като при постоянните разходи (services/expense_amount.py).

    PYTHONPATH=. pytest tests/test_wp04_08_overhead_cost_amounts.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot3_support import backend, hdr, mode, run  # noqa: F401  (fixtures)

URL = "/api/overhead/costs"
BODY = {"category_id": "cat", "name": "Ток", "amount": 200, "date_incurred": "2026-12-05"}
JSON = {"Content-Type": "application/json"}
MISSING, TEXT, NEGATIVE = ("Въведете сума за „Ток“", "Сумата за „Ток“ трябва да е число",
                           "Сумата за „Ток“ не може да е отрицателна")
BAD = [("null", MISSING), ('""', TEXT), ('"200"', TEXT), ('"много"', TEXT), ("true", TEXT),
       ("[1]", TEXT), ("NaN", TEXT), ("1e999", TEXT), ("-200", NEGATIVE), ("-0.01", NEGATIVE)]


def _raw(literal):
    import json
    return json.dumps(dict(BODY, amount="@@"), ensure_ascii=False).replace('"@@"', literal).encode("utf-8")


@pytest.mark.parametrize("literal,text", BAD)
def test_01_a_bad_amount_is_refused_on_create_and_edit(monkeypatch, backend, mode, literal, text):
    async def scenario(c, op):
        r = await c.post(URL, content=_raw(literal), headers={**hdr("acct-a"), **JSON})
        assert (r.status_code, r.json()["detail"]) == (422, text)
        assert await op.overhead_costs.count_documents({}) == 0
        saved = (await c.post(URL, json=BODY, headers=hdr("acct-a"))).json()
        r = await c.put("%s/%s" % (URL, saved["id"]), headers={**hdr("acct-a"), **JSON},
                        content=('{"amount": %s}' % literal).encode("utf-8"))
        assert (r.status_code, r.json()["detail"]) == (422, text)
        row = await op.overhead_costs.find_one({"id": saved["id"]})
        assert row["amount"] == 200 and row["updated_at"] == saved["updated_at"]
    run(monkeypatch, backend, mode, scenario)


def test_02_no_amount_key_create_refused_edit_keeps_the_old_one(monkeypatch, backend, mode):
    async def scenario(c, op):
        body = {k: v for k, v in BODY.items() if k != "amount"}
        r = await c.post(URL, json=body, headers=hdr("acct-a"))
        assert (r.status_code, r.json()["detail"]) == (422, MISSING)
        saved = (await c.post(URL, json=BODY, headers=hdr("acct-a"))).json()
        r = await c.put("%s/%s" % (URL, saved["id"]), json={"note": "нова"}, headers=hdr("acct-a"))
        assert r.status_code == 200 and (r.json()["amount"], r.json()["note"]) == (200, "нова")
    run(monkeypatch, backend, mode, scenario)


def test_03_good_amounts_pass_for_the_finance_roles(monkeypatch, backend, mode):
    async def scenario(c, op):
        for who in ("owner-a", "admin-a", "acct-a"):
            r = await c.post(URL, json=dict(BODY, amount=120.55), headers=hdr(who))
            assert r.status_code == 200 and r.json()["amount"] == 120.55, r.text
            r = await c.put("%s/%s" % (URL, r.json()["id"]), json={"amount": 99.5}, headers=hdr(who))
            assert r.status_code == 200 and r.json()["amount"] == 99.5, r.text
    run(monkeypatch, backend, mode, scenario)


def test_04_an_old_wrong_amount_does_not_block_another_field_and_can_be_corrected(monkeypatch, backend, mode):
    async def scenario(c, op):
        from tests.rc90_bot3_support import ORG_A
        await op.overhead_costs.insert_one({"id": "old", "org_id": ORG_A, "name": "Стар", "amount": -200.0,
                                            "date_incurred": "2026-01-01"})
        r = await c.put(URL + "/old", json={"name": "Нов", "amount": -200.0}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        r = await c.put(URL + "/old", json={"amount": -150}, headers=hdr("acct-a"))
        assert (r.status_code, r.json()["detail"]) == (422, "Сумата за „Нов“ не може да е отрицателна")
        r = await c.put(URL + "/old", json={"amount": 200}, headers=hdr("acct-a"))
        assert r.status_code == 200 and r.json()["amount"] == 200
    run(monkeypatch, backend, mode, scenario)
