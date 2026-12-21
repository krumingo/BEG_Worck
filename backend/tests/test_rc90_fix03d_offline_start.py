"""
RC90 fix-03d — отчет, започнат без мрежа от запазени на телефона обекти: обектът може вече да е
затворен, изтрит или да не е мой. Сървърът отказва с ясна причина и офисът вижда отказа.

През истинския ``POST /api/sync/batch`` върху mongomock.

    PYTHONPATH=. pytest tests/test_rc90_fix03d_offline_start.py -q --noconftest -p no:cacheprovider
"""
import re

import pytest

from tests.test_lab_r96_rules import ORG, P, W0, W1, backend, headers
from tests.test_rc90_bot1_scenarios import _bot1_harness, lines
from tests.test_rc90_fix03_reports import e
from tests.test_rc90_fix03c_offline_reports import DAY, TEAM, _sync_harness, env, go, rejected, send

__all__ = ["backend", "_bot1_harness", "_sync_harness"]


async def console(c, who="owner"):
    r = await c.get("/api/sync/console", headers=headers(who))
    return r.status_code, (r.json() if r.status_code == 200 else None)


@pytest.mark.parametrize("status,word", [("Completed", "Приключен"), ("Archived", "Архивиран"), ("Cancelled", "Отменен")])
def test_an_object_closed_meanwhile_is_refused_with_its_name(monkeypatch, backend, status, word):
    async def scenario(c, op):
        await op.projects.update_one({"id": P}, {"$set": {"status": status, "name": "Къща Изток"}})
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 4)]}))
        rejected(res, res["result"]["error_code"], word)
        assert "Къща Изток" in res["result"]["message"] and res["received_at"], res
        assert not await lines(op)
        res = await send(c, "tech", env("tech", TEAM, {"project_id": P, "workers": [{"worker_id": W1, "hours": 4,
                                                                                    "activity": "Зидария"}]}))
        rejected(res, res["result"]["error_code"], word)
    go(monkeypatch, backend, scenario, auto_presence=True)


def test_an_object_that_is_gone_is_refused_in_bulgarian(monkeypatch, backend):
    async def scenario(c, op):
        await op.projects.delete_one({"id": P})
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 4)]}))
        assert res["status"] == "rejected" and res["result"]["error_code"], res
        assert re.search("[а-я]", res["result"]["message"]), res
    go(monkeypatch, backend, scenario, auto_presence=True)


def test_the_office_keeps_the_refusal_and_what_was_written(monkeypatch, backend):
    async def scenario(c, op):
        item = env(W0, DAY, {"entries": [e(P, 25)]})
        res = await send(c, W0, item)
        assert res["status"] == "rejected", res
        code, body = await console(c)
        assert code == 200 and body["counts"]["rejected"] == 1
        row, = body["rejected"]
        assert row["user_id"] == W0 and row["op_type"] == DAY and row["captured_at"] == item["captured_at"]
        assert row["result"] == res["result"] and row["payload"]["entries"][0]["hours"] == 25
        assert row["author_name"] and "fingerprint" not in row
        assert (await console(c, W0))[0] == 403 and (await console(c, "tech"))[0] == 403
        # what the office itself refused is a decision, not an open refusal
        await op.sync_receipts.update_one({"id": row["id"]}, {"$set": {"settled_by": "owner"}})
        assert (await console(c))[1]["rejected"] == []
        # another company's rows never show
        await op.sync_receipts.update_one({"id": row["id"]}, {"$unset": {"settled_by": ""}, "$set": {"org_id": "x"}})
        assert (await console(c))[1]["rejected"] == []
    go(monkeypatch, backend, scenario)


def test_an_accepted_report_keeps_no_payload_in_the_receipt(monkeypatch, backend):
    async def scenario(c, op):
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 4)]}))
        assert res["status"] == "synced", res
        rc = await op.sync_receipts.find_one({"org_id": ORG}, {"_id": 0})
        assert "payload" not in rc and (await console(c))[1]["rejected"] == []
    go(monkeypatch, backend, scenario, auto_presence=True)
