"""
RC90 fix-04 / BOT5-04 (К5, В8): след затварянето на авансите и фишовете Техникът още вижда своята
подотчетна сметка и сумите на собствените си бонове — те минават през други маршрути
(/accountable/my, /receipts/my), не през /advances и /payment-slips.

    PYTHONPATH=. pytest tests/test_wp04_07_field_own_receipts_stay.py -q --noconftest -p no:cacheprovider
"""
import json

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    CASH_A, account_of, backend, draft, hdr, mode, run,
)


def test_01_the_technician_keeps_his_receipts_and_accountable_account(monkeypatch, backend, mode):
    async def scenario(c, op):
        for who in ("tech-a", "worker-a"):
            for url in ("/api/advances", "/api/payslips", "/api/payment-slips"):
                assert (await c.get(url, headers=hdr(who))).status_code == 403, (who, url)
            rec = await draft(c, who)
            r = await c.get("/api/receipts/my", headers=hdr(who))
            assert r.status_code == 200, r.text
            mine = r.json()
            mine = mine if isinstance(mine, list) else mine["items"]
            row = next(x for x in mine if x["id"] == rec["id"])
            assert "144" in json.dumps(row), row                    # сумата на собствения му бон
            r = await c.post("/api/accountable/issue", headers=hdr("owner-a"), json={
                "holder_user_id": who, "amount": 300, "from_account_id": CASH_A})
            assert r.status_code == 201, r.text
            r = await c.get("/api/accountable/my", headers=hdr(who))
            assert r.status_code == 200 and "300" in r.text, r.text
            assert await account_of(op, who)
    run(monkeypatch, backend, mode, scenario)
