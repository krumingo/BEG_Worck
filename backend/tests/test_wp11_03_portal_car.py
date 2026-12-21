"""
RC90 FIX-11 — „Колата“ on the phone (Р193, Р182): what ``/portal/car`` relies on.

  1. an oil change without kilometres → 422 with a plain text, by hand and on a receipt;
  2. a field role sees the amounts of its OWN receipts only, also for the car it holds;
  3. a car handed over is recognisable among the waiting handovers (``unit_kind``) and
     becomes „my car“ only after „Прието“;
  4. the worker gets no list of cars; the manager does.

    PYTHONPATH=. pytest tests/test_wp11_03_portal_car.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.test_pay_01_payment_reversal import backend  # noqa: F401  (fixture)
from tests.test_wp07_01_receipts_flow import approve, draft, hdr, line, submit
from tests.test_wp11_01_custody import C, DRILL, call, run
from tests.test_wp11_02_vehicles import V, fuel, new_car


def test_00_the_first_month_does_not_count_from_the_old_oil_change():
    from app.services.assets.vehicles import _month_km
    rows = [{"km": 112000, "date": "2026-06-01", "source": "initial", "oil_change": True},
            {"km": 119000, "date": "2026-12-01", "source": "initial"},
            {"km": 119800, "date": "2026-12-18", "source": "receipt"},
            {"km": 120300, "date": "2027-01-10", "source": "manual", "oil_change": True}]
    assert [_month_km({"km_readings": rows}, m) for m in ("2026-06", "2026-12", "2027-01")] == [0, 800, 500]


async def oil_receipt(c, car, **kw):
    return await draft(c, "tech-a", doc_kind="vehicle", doc_subkind="oil", vehicle_id=car,
                       lines=[line("Смяна масло", qty=1, price=60)], **kw)


async def hand_over(c, car, to="tech-a"):
    rec = await call(c, "admin-a", "POST", C + "give", {"unit_id": car, "custodian_user_id": to})
    return rec["id"] if "id" in rec else (await call(c, "admin-a", "GET", C + "unit/" + car))["pending"]["id"]


@pytest.mark.parametrize("mode", ["off", "enforce"])
def test_01_oil_change_needs_kilometres(monkeypatch, backend, mode):
    async def scenario(c, op):
        car = await new_car(c)
        url = V + "/" + car["id"]
        for body in ({}, {"km": None}, {"date": "2026-12-18"}):
            got = await call(c, "admin-a", "POST", url + "/oil-change", body, expect=422)
            assert "километрите" in got["detail"], got                    # a text, not a schema error
        got = await call(c, "admin-a", "POST", url + "/km", {}, expect=422)
        assert isinstance(got["detail"], str)
        d = await oil_receipt(c, car["id"])
        got = await submit(c, "tech-a", d["id"], expect=422)
        assert "километрите" in got["detail"]
        assert (await op.ocr_invoice_intake.find_one({"id": d["id"]}))["status"] == "draft"
        assert (await call(c, "admin-a", "GET", url))["oil"]["last_km"] == 112000        # nothing moved
        r = await c.put(f"/api/receipts/{d['id']}", json={"odometer_km": 120450}, headers=hdr("tech-a"))
        assert r.status_code == 200, r.text
        await submit(c, "tech-a", d["id"])
        assert (await call(c, "admin-a", "GET", url))["oil"]["last_km"] == 120450
        # the kilometres stay optional on every other receipt of the car (canon: „не спира“)
        d = await fuel(c, car["id"], km=None)
        await submit(c, "tech-a", d["id"])
    run(monkeypatch, backend, scenario, mode)


def test_02_a_field_role_sees_only_its_own_receipts(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c)
        url = V + "/" + car["id"] + "/stats?month=2026-12"
        await call(c, "tech-a", "POST", C + await hand_over(c, car["id"]) + "/accept")
        mine = await fuel(c, car["id"], km=119500)
        other = await fuel(c, car["id"], km=119800, who="tech2-a")
        for who, d in (("tech-a", mine), ("tech2-a", other)):
            await submit(c, who, d["id"])
            r = await approve(c, d["id"])
            assert r.status_code == 201, r.text
        s = await call(c, "tech-a", "GET", url)
        assert s["scope"] == "own" and s["total"] == 72.0 and s["by_kind"] == {"fuel": 72.0}
        assert [x["receipt_id"] for x in s["documents"]] == [mine["id"]]
        assert s["cost_per_km"] is None                 # € of a part over all kilometres says nothing
        km = s["km"]
        assert s["litres"] == 100 and 0 < km <= 800     # not money: the consumption of the car
        assert s["litres_per_100km"] == round(10000 / km, 1)
        s = await call(c, "admin-a", "GET", url)
        assert s["scope"] == "all" and s["total"] == 144.0 and len(s["documents"]) == 2
        assert s["km"] == km and s["cost_per_km"] == round(144 / km, 2)
        await call(c, "tech2-a", "GET", url, expect=403)                 # his receipt, not his car
    run(monkeypatch, backend, scenario)


def test_03_my_car_only_after_accepting(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c)
        await call(c, "admin-a", "POST", C + "give", {"unit_id": DRILL, "custodian_user_id": "tech-a"})
        rid = await hand_over(c, car["id"])
        waiting = (await call(c, "tech-a", "GET", C + "my-pending"))["items"]
        assert sorted((r["unit_id"], r["unit_kind"]) for r in waiting) == \
            sorted([(car["id"], "vehicle"), (DRILL, None)])
        assert (await call(c, "tech-a", "GET", V + "/my"))["items"] == []
        await call(c, "tech-a", "POST", V + "/" + car["id"] + "/km", {"km": 119100}, expect=403)
        await call(c, "tech-a", "POST", C + rid + "/accept")
        assert [v["id"] for v in (await call(c, "tech-a", "GET", V + "/my"))["items"]] == [car["id"]]
        card = await call(c, "tech-a", "POST", V + "/" + car["id"] + "/km", {"km": 119100})
        assert card["km"] == 119100 and "warranty_months" in card and "purchase_price" not in card
        assert (await call(c, "worker-a", "GET", V))["items"] == []
        assert [v["id"] for v in (await call(c, "site-a", "GET", V))["items"]] == [car["id"]]
    run(monkeypatch, backend, scenario)
