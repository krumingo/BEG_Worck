"""
RC90 WP-11 — who answers for a tool: the responsibility changes only on „Прието“ (FLOW-011).

Master plan WP-11 „Приемане“:
  1. A gives a drill to B; until B accepts, A stays responsible;
  2. B refuses (with a reason) — A is still responsible.

Plus: one responsible + one open handover per asset (index + transaction, parallel accepts on
a real MongoDB); nobody accepts for another; the scan „взимам“ and „предавам“; a return waits
for the store; a guest needs a phone and a return date; a place edit never drops the holder
(SKLAD-09 / 10 / 18); an old asset at a person without a record; tenants; prices.

    PYTHONPATH=. pytest tests/test_wp11_01_custody.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import json
from datetime import date, timedelta

import pytest

from tests.test_pay_01_payment_reversal import ORG_A, ORG_B, backend  # noqa: F401  (fixture)
from tests.test_wp07_01_receipts_flow import PRJ1, PRJA, hdr
import tests.test_wp07_01_receipts_flow as w7

DRILL, OLD, FOREIGN, STORE, STORE_B = "unit-drill", "unit-old", "unit-b", "wh-a", "wh-b"
SOON = (date.today() + timedelta(days=14)).isoformat()
GUEST = {"name": "Гост Тестов", "phone": "000 000 111", "company": "Измислена фирма"}
U, C = "/api/assets/units/", "/api/assets/custody/"


def run(monkeypatch, backend, scenario, mode="off"):
    async def wrapped(c, op):
        from app.routes import (asset_item_types, assets_custody, assets_intake_pending, assets_items,
                                assets_repairs, assets_units, assets_vehicles, assets_qr)
        from app.services.assets.indexes import INDEXES, ensure_asset_indexes
        app = c._transport.app
        for m in (assets_vehicles, assets_units, assets_items, assets_custody, assets_repairs,
                  assets_intake_pending, asset_item_types, assets_qr):
            monkeypatch.setattr(m, "db", op)
            app.include_router(m.router, prefix="/api")
        done = await ensure_asset_indexes(op, "t")
        assert len(done["created"]) == len(INDEXES) and not done["failed"]
        await op.asset_items.insert_many([
            {"id": "item-1", "org_id": ORG_A, "name": "Къртач", "type": "tool", "is_active": True,
             "purchase_price": 200.0},
            {"id": "item-b", "org_id": ORG_B, "name": "Чужд", "type": "tool", "is_active": True}])
        base = {"status": "available", "is_active": True, "created_at": "2026-01-01"}
        await op.asset_units.insert_many([
            {**base, "id": DRILL, "org_id": ORG_A, "item_id": "item-1", "qr_id": "QR-1",
             "location_type": "warehouse", "location_id": STORE, "purchase_price": 210.0},
            # at a person since before WP-11, no custody record
            {**base, "id": OLD, "org_id": ORG_A, "item_id": "item-1", "qr_id": "QR-2",
             "location_type": "employee", "location_id": "worker-a", "status": "in_use"},
            {**base, "id": FOREIGN, "org_id": ORG_B, "item_id": "item-b", "qr_id": "QR-1",
             "location_type": None, "location_id": None}])
        await op.warehouses.insert_many([{"id": STORE, "org_id": ORG_A, "name": "Склад", "active": True},
                                         {"id": STORE_B, "org_id": ORG_B, "name": "Чужд", "active": True}])
        return await scenario(c, op)
    return w7.run(monkeypatch, backend, mode, wrapped)


async def call(c, who, method, url, body=None, expect=200):
    r = await c.request(method, url, json=body, headers=hdr(who))
    assert r.status_code == expect, (method, url, r.status_code, r.text)
    return r.json()


async def state(c, unit=DRILL, who="admin-a"):
    return await call(c, who, "GET", C + "unit/" + unit)


async def held_by_a(c, op):
    """worker-a takes the drill himself — his own scan is his „Прието“."""
    out = await call(c, "worker-a", "POST", U + DRILL + "/move", {"action": "take"})
    assert out["location_id"] == "worker-a" and out["pending"] is None
    assert (await state(c))["holder_user_id"] == "worker-a"


# ═══════════════════════════════════════════════════════════ acceptance 1 and 2
@pytest.mark.parametrize("by", ["give", "scan"])
def test_01_a_gives_to_b_and_answers_until_accepted(monkeypatch, backend, by):
    async def scenario(c, op):
        await held_by_a(c, op)
        if by == "give":
            rec = await call(c, "worker-a", "POST", C + "give",
                             {"unit_id": DRILL, "custodian_user_id": "tech-a", "note": "за обекта"})
        else:
            rec = (await call(c, "worker-a", "POST", U + DRILL + "/move",
                              {"action": "handover", "to_id": "tech-a"}))["pending"]
        assert rec["status"] == "given" and rec["custodian_user_id"] == "tech-a"
        s = await state(c)
        assert s["holder_user_id"] == "worker-a" and s["pending"]["id"] == rec["id"]
        unit = await op.asset_units.find_one({"id": DRILL})
        assert unit["location_id"] == "worker-a"             # a scan moves nothing
        mine = await call(c, "worker-a", "GET", C + "my")
        assert {u["id"] for u in mine["items"]} == {DRILL, OLD}
        assert [r["id"] for r in mine["outgoing"]] == [rec["id"]]
        theirs = await call(c, "tech-a", "GET", C + "my")
        assert theirs["items"] == [] and [r["id"] for r in theirs["incoming"]] == [rec["id"]]
        # nobody else accepts for him — not the giver, not the office
        for who in ("worker-a", "admin-a", "tech2-a"):
            await call(c, who, "POST", C + rec["id"] + "/accept", expect=403)
        await call(c, "tech-a", "POST", C + rec["id"] + "/accept")
        s = await state(c)
        assert s["holder_user_id"] == "tech-a" and s["pending"] is None
        unit = await op.asset_units.find_one({"id": DRILL})
        assert (unit["location_type"], unit["location_id"]) == ("employee", "tech-a")
        await call(c, "tech-a", "POST", C + rec["id"] + "/accept")           # retry: no change
        rows = await op.asset_custody.find({"unit_id": DRILL}).to_list(None)
        assert sorted(r["status"] for r in rows) == ["accepted", "released"]
        assert await op.asset_movements.count_documents({"unit_id": DRILL}) == 2
        ev = [e["action"] async for e in op.audit_events.find({"entity_type": "asset_custody"})]
        assert sorted(ev) == ["asset_custody.accepted", "asset_custody.accepted", "asset_custody.given"]
    run(monkeypatch, backend, scenario)


def test_02_b_refuses_and_a_still_answers(monkeypatch, backend):
    async def scenario(c, op):
        await held_by_a(c, op)
        rec = await call(c, "worker-a", "POST", C + "give", {"unit_id": DRILL, "custodian_user_id": "tech-a"})
        await call(c, "tech-a", "POST", C + rec["id"] + "/decline", {}, expect=422)     # why?
        await call(c, "admin-a", "POST", C + rec["id"] + "/decline", {"reason": "x"}, expect=403)
        await call(c, "tech-a", "POST", C + rec["id"] + "/decline",
                   {"kind": "problem", "reason": "липсва батерия"})
        s = await state(c)
        assert s["holder_user_id"] == "worker-a" and s["pending"] is None
        assert (await op.asset_units.find_one({"id": DRILL}))["location_id"] == "worker-a"
        await call(c, "tech-a", "POST", C + rec["id"] + "/accept", expect=400)
        hist = (await call(c, "admin-a", "GET", C + "unit/" + DRILL + "/history"))["items"]
        assert {(h["status"], h.get("refusal_reason")) for h in hist} == \
            {("accepted", None), ("declined", "липсва батерия")}
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ one responsible
def test_03_one_open_handover_and_who_may_give(monkeypatch, backend):
    async def scenario(c, op):
        await held_by_a(c, op)
        give = {"unit_id": DRILL, "custodian_user_id": "tech-a"}
        await call(c, "admin-a", "POST", C + "give", {**give, "custodian_user_id": "worker-a"}, expect=409)
        await call(c, "tech2-a", "POST", C + "give", give, expect=403)      # not his to give
        rec = await call(c, "worker-a", "POST", C + "give", give)
        assert (await call(c, "worker-a", "POST", C + "give", give))["id"] == rec["id"]      # retry
        await call(c, "worker-a", "POST", C + "give", {**give, "custodian_user_id": "tech2-a"}, expect=409)
        await call(c, "tech2-a", "POST", C + rec["id"] + "/cancel", expect=403)
        await call(c, "worker-a", "POST", C + rec["id"] + "/cancel")
        await call(c, "tech-a", "POST", C + rec["id"] + "/accept", expect=400)
        # „взимам“ with somebody else's id is a handover, never his responsibility (SKLAD-09)
        out = await call(c, "worker-a", "POST", U + DRILL + "/move", {"action": "take", "to_id": "tech-a"})
        assert out["pending"]["status"] == "given" and out["location_id"] == "worker-a"
        assert (await state(c))["holder_user_id"] == "worker-a"
        await call(c, "admin-a", "POST", C + "give", {"unit_id": DRILL}, expect=422)
        await call(c, "admin-a", "POST", C + "give", {"unit_id": DRILL, "custodian_user_id": "nobody"}, expect=404)
    run(monkeypatch, backend, scenario)


def test_04_the_index_refuses_a_second_responsible(monkeypatch, backend):
    async def scenario(c, op):
        from pymongo.errors import DuplicateKeyError
        await held_by_a(c, op)
        row = {"org_id": ORG_A, "unit_id": DRILL, "custodian_user_id": "tech-a"}
        with pytest.raises(DuplicateKeyError):
            await op.asset_custody.insert_one({**row, "id": "dup-1", "status": "accepted"})
        await op.asset_custody.insert_one({**row, "id": "g-1", "status": "given"})
        with pytest.raises(DuplicateKeyError):
            await op.asset_custody.insert_one({**row, "id": "dup-2", "status": "given"})
        # the same unit id in another firm is another asset
        await op.asset_custody.insert_one({"id": "b1", "org_id": ORG_B, "unit_id": DRILL, "status": "accepted"})
    run(monkeypatch, backend, scenario)


def test_05_parallel_takes_and_accepts_leave_one_responsible(monkeypatch, backend):
    async def scenario(c, op):
        people = ["worker-a", "tech-a", "tech2-a", "admin-a", "acct-a"]
        rs = await asyncio.gather(*[c.post(U + DRILL + "/move", json={"action": "take"}, headers=hdr(p))
                                    for p in people])
        assert {r.status_code for r in rs} <= {200, 409} and 200 in {r.status_code for r in rs}
        assert await op.asset_custody.count_documents({"unit_id": DRILL, "status": "accepted"}) == 1
        holder = (await state(c))["holder_user_id"]
        if backend == "real":            # mongomock has no transactions: only the index holds there
            assert (await op.asset_units.find_one({"id": DRILL}))["location_id"] == holder
        to = next(p for p in people if p != holder)
        rec = await call(c, holder, "POST", C + "give", {"unit_id": DRILL, "custodian_user_id": to})
        # accept and cancel at the same moment: exactly one of them happens
        a, b = await asyncio.gather(c.post(C + rec["id"] + "/accept", headers=hdr(to)),
                                    c.post(C + rec["id"] + "/cancel", headers=hdr(holder)))
        assert sorted((a.status_code == 200, b.status_code == 200)) == [False, True], (a.text, b.text)
        s = await state(c)
        assert s["holder_user_id"] == (to if a.status_code == 200 else holder) and s["pending"] is None
        assert await op.asset_custody.count_documents({"unit_id": DRILL, "status": "accepted"}) == 1
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ store, project, repair
def test_06_a_return_waits_for_the_store(monkeypatch, backend):
    async def scenario(c, op):
        await held_by_a(c, op)
        own = await op.asset_custody.find_one({"unit_id": DRILL, "status": "accepted"})
        # the holder cannot drop his responsibility alone
        await call(c, "worker-a", "POST", C + own["id"] + "/release", expect=422)
        out = await call(c, "worker-a", "POST", U + DRILL + "/move", {"action": "return", "to_id": STORE})
        assert out["pending"]["warehouse_name"] == "Склад"
        assert (await state(c))["holder_user_id"] == "worker-a"
        pid = out["pending"]["id"]
        await call(c, "worker-a", "POST", C + pid + "/accept", expect=403)
        assert [r["id"] for r in (await call(c, "admin-a", "GET", C + "my-pending"))["items"]] == [pid]
        await call(c, "admin-a", "POST", C + pid + "/accept")
        s = await state(c)
        assert s["holder_user_id"] is None and s["custody"] is None
        unit = await op.asset_units.find_one({"id": DRILL})
        assert (unit["status"], unit["location_type"], unit["location_id"]) == ("available", "warehouse", STORE)
        # the store itself receives at once
        await held_by_a(c, op)
        await call(c, "admin-a", "POST", U + DRILL + "/move", {"action": "return", "to_id": STORE})
        assert (await state(c))["holder_user_id"] is None
        await call(c, "admin-a", "POST", U + DRILL + "/move", {"action": "return", "to_id": STORE_B}, expect=404)
    run(monkeypatch, backend, scenario)


def test_07_project_is_accepted_by_its_technician_and_drop_moves_only_the_place(monkeypatch, backend):
    async def scenario(c, op):
        await held_by_a(c, op)
        await call(c, "worker-a", "POST", U + DRILL + "/move", {"action": "drop", "to_id": PRJ1})
        unit = await op.asset_units.find_one({"id": DRILL})
        assert unit["location_id"] == PRJ1 and (await state(c))["holder_user_id"] == "worker-a"
        await call(c, "worker-a", "POST", U + DRILL + "/move", {"action": "drop", "to_id": "prj-b"}, expect=404)
        # the person's assets are what he answers for, not what lies at him
        got = await call(c, "admin-a", "GET", "/api/assets/units?holder_user_id=worker-a")
        assert {u["id"] for u in got["items"]} == {DRILL, OLD}
        # an old asset held only by its place keeps its person when it is left at a site
        await call(c, "worker-a", "POST", U + OLD + "/move", {"action": "drop", "to_id": PRJ1})
        assert (await state(c, OLD))["holder_user_id"] == "worker-a"
        # a site without a responsible person cannot receive (FLOW-011)
        await call(c, "worker-a", "POST", C + "give", {"unit_id": DRILL, "project_id": PRJA}, expect=422)
        rec = await call(c, "worker-a", "POST", C + "give", {"unit_id": DRILL, "project_id": PRJ1})
        assert (await state(c))["holder_user_id"] == "worker-a"
        await call(c, "tech2-a", "POST", C + rec["id"] + "/accept", expect=403)
        assert rec["id"] in [r["id"] for r in (await call(c, "tech-a", "GET", C + "my-pending"))["items"]]
        await call(c, "tech-a", "POST", C + rec["id"] + "/accept")
        assert (await state(c))["holder_user_id"] == "tech-a"
        assert (await op.asset_units.find_one({"id": DRILL}))["location_id"] == PRJ1
    run(monkeypatch, backend, scenario)


def test_08_repair_never_changes_the_responsible_and_prices_are_hidden(monkeypatch, backend):
    async def scenario(c, op):
        await held_by_a(c, op)
        rep = U + DRILL + "/repair"
        await call(c, "worker-a", "POST", rep + "/send", {"issue": "искри"})
        assert (await state(c))["holder_user_id"] == "worker-a"
        await call(c, "admin-a", "POST", rep + "/return", {"cost": 30, "return_location_id": "none"}, expect=404)
        await call(c, "worker-a", "POST", rep + "/return", {"cost": 30, "return_location_id": STORE})
        s = await state(c)
        assert s["holder_user_id"] == "worker-a" and s["pending"]["warehouse_id"] == STORE
        # R20 / Р182: no prices for the field
        r = await call(c, "worker-a", "GET", U + DRILL + "/repairs")
        assert r["total_paid"] is None and r["items"][0]["cost"] is None
        assert (await call(c, "admin-a", "GET", U + DRILL + "/repairs"))["total_paid"] == 30
        assert (await call(c, "tech-a", "GET", U + DRILL))["purchase_price"] is None
        assert (await call(c, "tech-a", "GET", "/api/assets/items/item-1"))["purchase_price"] is None
        assert (await call(c, "admin-a", "GET", U + DRILL))["purchase_price"] == 210.0
        rows = (await call(c, "tech-a", "GET", "/api/assets/units"))["items"]
        assert all(u["purchase_price"] is None for u in rows)
        assert {u["id"]: (u["holder_user_id"], u["pending_handover"]) for u in rows} == \
            {DRILL: ("worker-a", True), OLD: ("worker-a", False), "car-1": (None, False)}
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ guest
def test_09_a_guest_needs_a_phone_a_company_and_a_date(monkeypatch, backend):
    async def scenario(c, op):
        await held_by_a(c, op)
        body = {"unit_id": DRILL, "guest": GUEST, "due_back_at": SOON}
        for bad in ({"guest": {**GUEST, "phone": None}}, {"guest": {**GUEST, "phone": "няма"}},
                    {"guest": {**GUEST, "name": " "}}, {"guest": {**GUEST, "company": ""}},
                    {"due_back_at": None}, {"due_back_at": "2020-01-01"}, {"due_back_at": "утре"}):
            await call(c, "worker-a", "POST", C + "give", {**body, **bad}, expect=422)
        rec = await call(c, "worker-a", "POST", C + "give", body)
        assert (await state(c))["holder_user_id"] == "worker-a"      # until the guest confirmed
        acc = C + rec["id"] + "/accept"
        await call(c, "worker-a", "POST", acc, {}, expect=422)
        await call(c, "tech-a", "POST", acc, {"note": "x"}, expect=403)
        await call(c, "worker-a", "POST", acc, {"file_ids": ["media-b"]}, expect=404)
        await call(c, "worker-a", "POST", acc, {"note": "подписа приемането", "file_ids": ["media-1"]})
        s = await state(c)
        assert s["holder_user_id"] is None and s["holder_name"] == GUEST["name"]
        assert s["custody"]["external_phone"] == GUEST["phone"] and s["custody"]["due_back_at"] == SOON
        assert "external_phone" not in (await state(c, who="tech-a"))["custody"]
        unit = await call(c, "admin-a", "GET", U + DRILL)
        assert (unit["location_type"], unit["location_name"]) == ("guest", GUEST["name"])
        # the guest's data never enters the append-only audit
        events = json.dumps([e async for e in op.audit_events.find({}, {"_id": 0})], default=str, ensure_ascii=False)
        assert GUEST["phone"] not in events and GUEST["name"] not in events
        # late: the list WP-16 reads
        from app.services.assets.custody import overdue_returns
        from app.tenancy.data_access import TenantData
        t = TenantData.for_resolved_org(op, ORG_A)
        assert await overdue_returns(t) == []
        late = (date.today() + timedelta(days=15)).isoformat()
        assert [r["unit_id"] for r in await overdue_returns(t, late)] == [DRILL]
        # it comes back to the store
        await call(c, "admin-a", "POST", U + DRILL + "/move", {"action": "return", "to_id": STORE})
        assert "location_name_cached" not in await op.asset_units.find_one({"id": DRILL})
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ office edit
def test_10_the_edit_form_never_moves_a_held_asset(monkeypatch, backend):
    async def scenario(c, op):
        put = U + DRILL
        # free asset: a new place is a movement; nothing is erased silently (SKLAD-10)
        await call(c, "admin-a", "PUT", put, {"location_type": "warehouse", "location_id": None}, expect=422)
        await call(c, "admin-a", "PUT", put, {"location_type": "project", "location_id": "prj-b"}, expect=404)
        await call(c, "admin-a", "PUT", put, {"location_type": "employee", "location_id": "tech-a"}, expect=409)
        u = await call(c, "admin-a", "PUT", put, {"location_type": "project", "location_id": PRJ1, "serial_no": "S1"})
        assert u["location_id"] == PRJ1 and u["serial_no"] == "S1"
        [mv] = await op.asset_movements.find({"unit_id": DRILL}).to_list(None)
        assert (mv["action"], mv["from_id"], mv["to_id"]) == ("correct", STORE, PRJ1)
        await held_by_a(c, op)
        same = {"location_type": "employee", "location_id": "worker-a"}
        await call(c, "admin-a", "PUT", put, {**same, "notes": "ок"})        # the form sends it back
        await call(c, "admin-a", "PUT", put, same)
        store = {"location_type": "warehouse", "location_id": STORE}
        await call(c, "admin-a", "PUT", put, store, expect=409)
        await call(c, "admin-a", "PUT", U + OLD, store, expect=409)
        assert (await state(c))["holder_user_id"] == "worker-a"
        # a new asset „при човек“ waits for him
        new = await call(c, "admin-a", "POST", "/api/assets/units",
                         {"item_id": "item-1", "location_type": "employee", "location_id": "tech-a"}, expect=201)
        s = await state(c, new["id"])
        assert s["holder_user_id"] is None and s["pending"]["custodian_user_id"] == "tech-a"
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ tenants
def test_11_another_firm_sees_and_touches_nothing(monkeypatch, backend):
    async def scenario(c, op):
        await held_by_a(c, op)
        rec = await call(c, "worker-a", "POST", C + "give", {"unit_id": DRILL, "custodian_user_id": "tech-a"})
        for method, url, body in (
                ("GET", C + "unit/" + DRILL, None), ("GET", C + "unit/" + DRILL + "/history", None),
                ("POST", C + "give", {"unit_id": DRILL, "custodian_user_id": "admin-b"}),
                ("POST", C + rec["id"] + "/accept", None), ("POST", C + rec["id"] + "/cancel", None),
                ("POST", U + DRILL + "/move", {"action": "take"})):
            await call(c, "admin-b", method, url, body, expect=404)
        await call(c, "worker-a", "POST", C + "give", {"unit_id": FOREIGN, "custodian_user_id": "tech-a"}, expect=404)
        await call(c, "admin-a", "POST", C + "give", {"unit_id": OLD, "custodian_user_id": "admin-b"}, expect=404)
        targets = await call(c, "worker-a", "GET", C + "targets")
        assert "admin-b" not in {p["id"] for p in targets["people"]}
        assert {w["id"] for w in targets["warehouses"]} == {STORE}
        assert all(set(p) == {"id", "name"} for p in targets["people"])
        assert (await call(c, "admin-b", "GET", C + "my"))["items"] == []
        await call(c, "tech-a", "GET", C + "alerts", expect=403)
        assert (await call(c, "admin-a", "GET", C + "alerts"))["pending_old"] == []
    run(monkeypatch, backend, scenario)
