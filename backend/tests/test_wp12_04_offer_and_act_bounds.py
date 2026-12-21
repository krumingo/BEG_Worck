"""
RC90 WP-12, поправки по BOT-4: граници и слоеве на оферта и клиентски акт (FLOW-003/004) —
входовете, които сценариите на BOT-4 не минават. Харнесът е неговият.
"""
import pytest

from tests.rc90_bot4_support import PRJ, hdr, ok, refused, run

LINE = {"activity_name": "Мазилка", "unit": "m2", "qty": 10, "material_unit_cost": 4,
        "labor_unit_cost": 6}


# ───────────────────────────────────────────────────────── BOT4-19
def test_01_edit_and_import_of_an_offer_keep_the_same_bounds(monkeypatch):
    async def sc(c, op):
        h = hdr("acct-a")
        offer = ok(await c.post("/api/offers", headers=h, json={
            "project_id": PRJ, "title": "Проба", "lines": [LINE]}), 201)
        url = "/api/offers/%s" % offer["id"]
        refused(await c.put(url, headers=h, json={"vat_percent": -1}), 422)
        refused(await c.put(url, headers=h, json={"vat_percent": 101}), 422)
        refused(await c.put(url + "/lines", headers=h, json={"lines": [{**LINE, "qty": -1}]}), 422)
        before = await op.offers.count_documents({})
        row = {"description": "x", "qty": 1, "material_price": 1, "labor_price": 1}
        for bad in ({"vat_percent": 120, "lines": [row]}, {"lines": [{**row, "qty": -1}]},
                    {"lines": [{**row, "labor_price": -1}]}, {"lines": [{**row, "qty": "abc"}]}):
            refused(await c.post("/api/offers/import-confirm", headers=h,
                                 json={"project_id": PRJ, **bad}), 422)
        assert await op.offers.count_documents({}) == before
        ok(await c.post("/api/offers/import-confirm", headers=h,
                        json={"project_id": PRJ, "vat_percent": 0, "lines": [row]}), 201)
        # ред без цена още е позволен
        ok(await c.put(url + "/lines", headers=h, json={"lines": [
            {**LINE, "material_unit_cost": 0, "labor_unit_cost": 0}]}))
    run(monkeypatch, sc)
