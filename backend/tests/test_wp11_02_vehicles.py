"""
RC90 WP-11 — company vehicles (Р193) and tools bought on a receipt (Р197).

Master plan WP-11 „Приемане“:
  3. a fuel receipt with 120 450 km → the vehicle card shows 120 450;
  4. less than 1 000 km to the oil change → „due soon“ (WP-16 raises the alarm).

Plus: a corrected / rejected receipt corrects its reading; km without a car; trips; the oil
receipt restarts the counter; unique plate; who writes and who sees costs; the drill from a
receipt → one draft → one asset → the buyer accepts (WP-07 + WP-11 = one path); no double
approval (SKLAD-14).

    PYTHONPATH=. pytest tests/test_wp11_02_vehicles.py -q --noconftest -p no:cacheprovider
"""
import asyncio

import pytest

from tests.test_pay_01_payment_reversal import ORG_A, ORG_B, backend  # noqa: F401  (fixture)
from tests.test_wp07_01_receipts_flow import PRJ1, approve, draft, hdr, line, proj, submit
from tests.test_wp11_01_custody import C, call, run, state

V = "/api/assets/vehicles"
CARD = {"name": "Бус тест", "plate": "те 0001 ст", "km": 119000, "oil_last_km": 112000,
        "oil_last_date": "2026-06-01", "oil_interval_km": 10000}


async def new_car(c, **kw):
    return await call(c, "admin-a", "POST", V, {**CARD, **kw}, expect=201)


async def fuel(c, car, km=120450, who="tech-a", **kw):
    return await draft(c, who, doc_kind="fuel", vehicle_id=car, odometer_km=km, receipt_date="2026-12-18",
                       lines=[line("Дизел", qty=50, price=1.2, unit="л")], **kw)


async def bought_tool(c, kind, desc, qty, price):
    """WP-07: the technician sends the receipt, the office marks the line as a tool / machine."""
    d = await draft(c, "tech-a", lines=[line(desc, qty=qty, price=price, allocations=[proj(PRJ1, qty)])])
    await submit(c, "tech-a", d["id"])
    r = await c.put(f"/api/receipts/{d['id']}", headers=hdr("acct-a"),
                    json={"lines": [dict(d["lines"][0], line_kind=kind)]})
    assert r.status_code == 200, r.text
    return d


# ═══════════════════════════════════════════════════════════ pure rules
def test_00_oil_state_plate_and_order():
    from app.services.assets.vehicles import derive, normalize_plate, oil_state
    oil = {"last_km": 100000, "interval_km": 10000}
    got = [(oil_state({"oil": oil, "km": km})["state"], oil_state({"oil": oil, "km": km})["remaining_km"])
           for km in (109000, 109001, 109999, 110000, 110500)]
    assert got == [("ok", 1000), ("due_soon", 999), ("due_soon", 1), ("overdue", 0), ("overdue", -500)]
    assert oil_state({"km": 5, "oil": {"last_km": None, "interval_km": 10000}})["state"] == "unknown"
    assert normalize_plate("те 0001-ст") == "TE0001CT"
    d = derive([{"id": "1", "km": 500, "date": "2026-01-02", "at": "a"},
                {"id": "2", "km": 400, "date": "2026-01-03", "at": "b"}], None)
    assert d["km"] == 500 and [x["out_of_order"] for x in d["km_readings"]] == [False, True]


# ═══════════════════════════════════════════════════════════ acceptance 3 and 4
def test_01_fuel_receipt_shows_its_km_and_oil_due_soon(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c)
        url = V + "/" + car["id"]
        assert car["plate"] == "TE0001CT" and car["km"] == 119000 and car["oil"]["state"] == "ok"
        assert car["oil"]["next_km"] == 122000
        d = await fuel(c, car["id"])
        assert (await call(c, "admin-a", "GET", url))["km"] == 119000     # a draft is nothing
        await submit(c, "tech-a", d["id"])
        card = await call(c, "admin-a", "GET", url)
        assert card["km"] == 120450 and card["km_date"] == "2026-12-18"
        assert card["km_readings"][0]["km"] == 119000 or card["km_readings"][0]["ref_id"] == d["id"]
        assert card["oil"]["state"] == "ok" and card["oil"]["remaining_km"] == 1550
        assert (await call(c, "admin-a", "GET", V + "/oil-due"))["items"] == []
        # the office corrects the km on the receipt → the same reading, 950 km left
        r = await c.put(f"/api/receipts/{d['id']}", json={"odometer_km": 121050}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        card = await call(c, "admin-a", "GET", url)
        assert card["km"] == 121050 and card["oil"]["state"] == "due_soon" and card["oil"]["remaining_km"] == 950
        assert len([x for x in card["km_readings"] if x["source"] == "receipt" and not x.get("void")]) == 1
        due = await call(c, "admin-a", "GET", V + "/oil-due")
        assert [v["id"] for v in due["items"]] == [car["id"]] and due["warn_km"] == 1000
        await call(c, "tech-a", "GET", V + "/oil-due", expect=403)
        # what WP-16 calls
        from app.services.assets.vehicles import oil_due
        from app.tenancy.data_access import TenantData
        assert [v["id"] for v in await oil_due(TenantData.for_resolved_org(op, ORG_A))] == [car["id"]]
        assert await oil_due(TenantData.for_resolved_org(op, ORG_B)) == []
        # approval changes nothing; a rejected receipt takes its km back
        r = await approve(c, d["id"])
        assert r.status_code == 201, r.text
        assert (await call(c, "admin-a", "GET", url))["km"] == 121050
        d2 = await fuel(c, car["id"], km=125000)
        await submit(c, "tech-a", d2["id"])
        assert (await call(c, "admin-a", "GET", url))["oil"]["state"] == "overdue"
        r = await c.post(f"/api/receipts/{d2['id']}/reject", json={"reason": "грешен бон"}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        assert (await call(c, "admin-a", "GET", url))["km"] == 121050
    run(monkeypatch, backend, scenario)


def test_02_km_needs_a_real_car(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c)
        for bad in (-1, 12.5, "много"):
            r = await c.post("/api/receipts", headers=hdr("tech-a"), json={
                "document_type": "cash_receipt", "paid_with": "own", "doc_kind": "fuel",
                "vehicle_id": car["id"], "odometer_km": bad})
            assert r.status_code == 422, r.text
        d = await draft(c, "tech-a", odometer_km=5000)                 # no car chosen
        await submit(c, "tech-a", d["id"], expect=422)
        assert (await op.ocr_invoice_intake.find_one({"id": d["id"]}))["status"] == "draft"
        d = await fuel(c, "unit-drill")                                # a drill has no odometer
        await submit(c, "tech-a", d["id"], expect=404)
    run(monkeypatch, backend, scenario)


def test_03_oil_change_on_a_receipt_restarts_the_counter(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c, km=121500)
        url = V + "/" + car["id"]
        assert car["oil"]["state"] == "due_soon"
        d = await draft(c, "tech-a", doc_kind="vehicle", doc_subkind="oil", vehicle_id=car["id"],
                        odometer_km=121600, receipt_date="2026-12-18", lines=[line("Смяна масло", qty=1, price=60)])
        await submit(c, "tech-a", d["id"])
        card = await call(c, "admin-a", "GET", url)
        assert card["oil"] == {"last_km": 121600, "last_date": "2026-12-18", "interval_km": 10000,
                               "state": "ok", "next_km": 131600, "remaining_km": card["oil"]["next_km"] - card["km"]}
        await call(c, "admin-a", "PUT", url, {"oil_interval_km": 500}, expect=422)
        card = await call(c, "admin-a", "PUT", url, {"oil_interval_km": 15000})
        assert card["oil"]["next_km"] == 136600 and card["oil"]["last_km"] == 121600
        card = await call(c, "admin-a", "POST", url + "/oil-change", {"km": 130000})
        assert card["oil"]["last_km"] == 130000
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ trips, by hand, rights
def test_04_trip_km_and_manual_readings(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c)
        url = V + "/" + car["id"]
        await op.deliveries.insert_one({"id": "trip-1", "org_id": ORG_A, "kind": "trip",
                                        "driver_user_id": "tech-a", "work_date": "2026-12-18"})
        trip = {"trip_id": "trip-1", "moment": "start", "km": 119100}
        await call(c, "tech2-a", "POST", url + "/km", trip, expect=403)
        await call(c, "tech-a", "POST", url + "/km", {**trip, "moment": None}, expect=422)
        await call(c, "tech-a", "POST", url + "/km", trip)
        await call(c, "tech-a", "POST", url + "/km", {**trip, "moment": "end", "km": 119000}, expect=422)
        await call(c, "tech-a", "POST", url + "/km", {**trip, "moment": "end", "km": 119180})
        row = await op.deliveries.find_one({"id": "trip-1"})
        assert (row["km_start"], row["km_end"], row["vehicle_unit_id"]) == (119100, 119180, car["id"])
        assert (await op.asset_units.find_one({"id": car["id"]}))["km"] == 119180
        other = await new_car(c, name="Друга", plate="TE0002CT")
        await call(c, "tech-a", "POST", V + "/" + other["id"] + "/km", {**trip, "moment": "end"}, expect=409)
        # by hand: the holder or the office
        await call(c, "tech-a", "POST", url + "/km", {"km": 119200}, expect=403)
        rec = await call(c, "admin-a", "POST", C + "give", {"unit_id": car["id"], "custodian_user_id": "tech-a"})
        await call(c, "tech-a", "POST", url + "/km", {"km": 119200}, expect=403)          # not accepted yet
        await call(c, "tech-a", "POST", C + rec["id"] + "/accept")
        card = await call(c, "tech-a", "POST", url + "/km", {"km": 199200})
        assert card["holder_user_id"] == "tech-a" and card["km"] == 199200
        assert [v["id"] for v in (await call(c, "tech-a", "GET", V + "/my"))["items"]] == [car["id"]]
        # a mistaken reading is taken back by the office, with a reason, and stays in history
        void = url + "/km/" + next(r["id"] for r in card["km_readings"] if r["km"] == 199200) + "/void"
        await call(c, "tech-a", "POST", void, {"reason": "грешка"}, expect=403)
        await call(c, "admin-a", "POST", void, {}, expect=422)
        card = await call(c, "admin-a", "POST", void, {"reason": "грешка"})
        assert card["km"] == 119180 and any(r.get("void") for r in card["km_readings"])
        await call(c, "admin-a", "POST", url + "/km", {"km": 119500, "date": "2099-01-01"}, expect=422)
    run(monkeypatch, backend, scenario)


def test_05_plate_unique_roles_and_tenants(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c)
        url = V + "/" + car["id"]
        await call(c, "admin-a", "POST", V, {**CARD, "plate": "TE 0001 CT"}, expect=409)
        await call(c, "admin-a", "POST", V, {**CARD, "plate": " "}, expect=422)
        await call(c, "tech-a", "POST", V, {**CARD, "plate": "TE0009CT"}, expect=403)
        assert (await call(c, "admin-b", "POST", V, CARD, expect=201))["plate"] == car["plate"]   # another firm
        assert (await call(c, "worker-a", "GET", V))["items"] == []             # Р193: no car for a worker
        await call(c, "worker-a", "GET", url, expect=403)
        for m, u, b in (("GET", "", None), ("PUT", "", {"notes": "x"}), ("GET", "/stats", None),
                        ("POST", "/km", {"km": 1})):
            await call(c, "admin-b", m, url + u, b, expect=404)
        # a tool never appears among the cars; a car made from the assets screen does
        await call(c, "admin-a", "GET", V + "/unit-drill", expect=404)
        item = await call(c, "admin-a", "POST", "/api/assets/items", {"name": "Пикап", "type": "vehicle"}, expect=201)
        u = await call(c, "admin-a", "POST", "/api/assets/units", {"item_id": item["id"]}, expect=201)
        assert "km_readings" not in u
        two = await call(c, "admin-a", "PUT", V + "/" + u["id"], {"plate": "TE0003CT"})
        assert two["plate"] == "TE0003CT"
        await call(c, "admin-a", "PUT", V + "/" + u["id"], {"plate": "TE0001CT"}, expect=409)
        assert len((await call(c, "admin-a", "GET", V))["items"]) == 2
    run(monkeypatch, backend, scenario)


def test_06_costs_per_month(monkeypatch, backend):
    async def scenario(c, op):
        car = await new_car(c)
        d = await fuel(c, car["id"], km=119500)
        await submit(c, "tech-a", d["id"])
        url = V + "/" + car["id"] + "/stats?month=2026-12"
        assert (await call(c, "acct-a", "GET", url))["total"] == 0        # not approved = no cost (Р99)
        r = await approve(c, d["id"])
        assert r.status_code == 201, r.text
        s = await call(c, "acct-a", "GET", url)
        assert s["by_kind"] == {"fuel": 72.0} and s["litres"] == 50 and s["total"] == 72.0
        assert s["documents"][0]["ex_vat"] == 60.0 and s["documents"][0]["receipt_id"] == d["id"]
        for who in ("tech-a", "worker-a"):                                # not their car
            await call(c, who, "GET", url, expect=403)
        await call(c, "acct-a", "GET", V + "/" + car["id"] + "/stats?month=2026-13", expect=422)
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ tool on a receipt (WP-07 → WP-11)
@pytest.mark.parametrize("mode", ["off", "enforce"])
def test_07_drill_on_a_receipt_becomes_one_asset_after_acceptance(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await bought_tool(c, "tool", "Къртач тест", 2, 100)
        assert await op.asset_intake_pending.count_documents({}) == 0             # not approved yet
        r = await approve(c, d["id"])
        assert r.status_code == 201, r.text
        drafts = await op.asset_intake_pending.find({}, {"_id": 0}).to_list(None)
        assert len(drafts) == 2 and {x["status"] for x in drafts} == {"pending"}
        assert {x["source_receipt_id"] for x in drafts} == {d["id"]} and drafts[0]["holder_user_id"] == "tech-a"
        assert drafts[0]["suggestion"]["estimated_price_eur"] == 100
        # the catch-up finds nothing new
        assert (await call(c, "admin-a", "POST", "/api/assets/intake/sync-receipts"))["created"] == 0
        await call(c, "tech-a", "POST", "/api/assets/intake/sync-receipts", expect=403)
        pend = await call(c, "admin-a", "GET", "/api/assets/intake/pending")
        assert pend["count"] == 2 and pend["items"][0]["source"] == "receipt"
        # two approvals of the same draft at the same moment → one asset (SKLAD-14)
        url = "/api/assets/intake/" + drafts[0]["id"] + "/approve"
        rs = await asyncio.gather(*[c.post(url, headers=hdr("admin-a")) for _ in range(3)])
        assert sorted(r.status_code for r in rs) == [200, 400, 400], [r.text for r in rs]
        ok = next(r for r in rs if r.status_code == 200).json()
        units = await op.asset_units.find({"from_intake": drafts[0]["id"]}, {"_id": 0}).to_list(None)
        assert len(units) == 1 and units[0]["qr_id"] and units[0]["source_receipt_id"] == d["id"]
        # the buyer answers for it only after his own „Прието“
        s = await state(c, ok["unit_id"])
        assert s["holder_user_id"] is None and s["pending"]["custodian_user_id"] == "tech-a"
        await call(c, "tech-a", "POST", C + s["pending"]["id"] + "/accept")
        assert (await state(c, ok["unit_id"]))["holder_user_id"] == "tech-a"
        r = await call(c, "admin-a", "POST", "/api/assets/intake/approve-bulk",
                       {"ids": [drafts[1]["id"], drafts[1]["id"], drafts[0]["id"]]})
        assert r == {"approved": [drafts[1]["id"]], "failed": [drafts[0]["id"]]}
        assert await op.asset_units.count_documents({"from_intake": {"$exists": True}}) == 2
    run(monkeypatch, backend, scenario, mode=mode)


def test_08_catch_up_and_failed_approval(monkeypatch, backend):
    async def scenario(c, op):
        d = await bought_tool(c, "machine", "Лазер тест", 1, 50)
        r = await approve(c, d["id"])
        assert r.status_code == 201, r.text
        await op.asset_intake_pending.delete_many({})                    # approved before WP-11
        assert (await call(c, "admin-a", "POST", "/api/assets/intake/sync-receipts"))["created"] == 1
        [x] = await op.asset_intake_pending.find({}).to_list(None)
        # a failure half-way gives the draft back; the next try makes exactly one asset
        from app.routes import assets_intake_pending as route
        real = route._hand_to

        async def boom(*a, **k):
            raise RuntimeError("x")
        monkeypatch.setattr(route, "_hand_to", boom)
        assert (await call(c, "admin-a", "POST", "/api/assets/intake/approve-bulk", {"ids": [x["id"]]}))["failed"]
        assert (await op.asset_intake_pending.find_one({"id": x["id"]}))["status"] == "pending"
        monkeypatch.setattr(route, "_hand_to", real)
        await call(c, "admin-a", "POST", "/api/assets/intake/" + x["id"] + "/approve")
        assert await op.asset_units.count_documents({"from_intake": x["id"]}) == 1
        await call(c, "admin-a", "POST", "/api/assets/intake/" + x["id"] + "/reject", expect=404)
        # a guest is never a place without a phone and a date
        await call(c, "admin-a", "POST", "/api/assets/intake/submit",
                   {"location_type": "guest", "location_name": "Гост", "suggestion": {"name": "x"}}, expect=422)
    run(monkeypatch, backend, scenario)
