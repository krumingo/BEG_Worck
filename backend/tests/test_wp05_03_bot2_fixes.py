"""
RC90 WP-05 — the repairs of the BOT-2 findings (docs/qa/rc90/BOT-2.md), beyond the
bot's own scenarios (test_rc90_bot2_03_bugs.py). FastAPI TestClient on mongomock
(tests/rc90_bot2_support.py): real transactions and parallel writes are NOT proven here.
"""
from datetime import datetime, timedelta, timezone

import pytest

from tests.rc90_bot2_support import (
    GLUE, ITEM_OTHER, ORG, OTHER, P1, P2, SUP, TILE, WH, World, code, today,
)


@pytest.fixture
def w(monkeypatch):
    world = World(monkeypatch)
    world.stock(GLUE, 100)
    world.stock(TILE, 100)
    yield world
    world.close()


def _ok(r):
    assert r.status_code in (200, 201), r.text
    return r.json()


# ═══════════════ BOT2-01 — the articles the office picks from (Р186, FLOW-032)
def test_items_are_found_by_any_word_best_first_and_only_ours(w):
    w.db.md_item.insert_many([
        {"id": "it-real", "tenant_id": ORG, "display_name": "Лепило C2TE (гъвкаво)",
         "canonical_unit": "чувал", "status": "active"},
        {"id": "it-old", "tenant_id": ORG, "display_name": "Лепило старо",
         "canonical_unit": "чувал", "status": "merged", "merged_into": "it-real"},
        {"id": "it-arch", "tenant_id": ORG, "display_name": "Лепило архив", "status": "archived"}])
    res = _ok(w.get("owner", "/material-requests/items?q=ЛЕПИЛО за плочки"))
    ids = [i["id"] for i in res["items"]]
    assert ids[0] == GLUE and res["items"][0]["exact"] is True
    assert set(ids) == {GLUE, "it-real", TILE}                 # not merged / archived / foreign
    assert {i["id"]: i["name"] for i in res["items"]}["it-real"] == "Лепило C2TE (гъвкаво)"
    assert res["items"][0]["unit"] == "чувал" and res["more"] is False
    every = _ok(w.get("admin", "/material-requests/items"))["items"]
    assert ITEM_OTHER not in [i["id"] for i in every] and len(every) == 4
    assert len(_ok(w.get("owner", "/material-requests/items?limit=1"))["items"]) == 1
    assert _ok(w.get("owner", "/material-requests/items?limit=1"))["more"] is True
    assert _ok(w.get("owner", "/material-requests/items?q=.*"))["items"] == []    # text, never a pattern
    assert [i["id"] for i in _ok(w.get("owner-o", "/material-requests/items"))["items"]] == [ITEM_OTHER]


def test_only_the_roles_that_approve_read_the_items(w):
    for who in ("sm", "tech", "worker", "drv", "whk", "viewer"):
        assert code(w.get(who, "/material-requests/items")) == "DECIDER_ONLY", who


def test_a_field_text_line_is_approved_with_the_article_found_by_its_name(w):
    req = w.new_request(lines=[{"material_name": "профил ud", "qty": 5, "unit": "бр"}])
    [item] = [i for i in _ok(w.get("owner", "/material-requests/items?q=профил ud"))["items"] if i["exact"]]
    r = w.approve(req, items={req["lines"][0]["id"]: item["id"]})
    assert _ok(r)["lines"][0]["item_id"] == item["id"]


def test_the_name_of_a_master_item_comes_from_display_name(w):
    w.db.md_item.insert_one({"id": "it-dn", "tenant_id": ORG, "display_name": "Гипс 25 кг",
                             "canonical_unit": "чувал", "status": "active"})
    req = w.new_request(lines=[{"item_id": "it-dn", "qty": 1}])
    assert req["lines"][0]["material_name"] == "Гипс 25 кг"


# ═══════════════ BOT2-04 — a refused acceptance writes nothing (FLOW-009, Р180)
def _state(w):
    """Everything an acceptance or a departure may touch, for a before / after compare."""
    return {c: sorted((str({k: v for k, v in d.items() if k != "_id"})
                       for d in w.db[c].find()), key=str)
            for c in ("warehouse_transactions", "warehouse_in_transit", "material_requests",
                      "deliveries", "warehouse_ledger_counters")}


def test_a_refusal_in_the_second_request_of_the_stop_writes_nothing(w):
    a = w.approved([{"item_id": GLUE, "qty": 10}])
    b = w.approved([{"item_id": TILE, "qty": 10}])
    tid = _ok(w.take(a))["trip"]["id"]
    _ok(w.take(b))
    _ok(w.load_all(tid))
    _ok(w.depart(tid))
    _ok(w.unload(tid))
    before = _state(w)
    lines = [{"request_id": a["id"], "line_id": a["lines"][0]["id"], "qty": 8},
             {"request_id": b["id"], "line_id": b["lines"][0]["id"], "qty": 11}]
    url = "/deliveries/%s/stops/%s/accept" % (tid, P1)
    assert code(w.post("tech", url, {"lines": lines})) == "QTY_EXCEEDS_LOADED"
    assert _state(w) == before
    lines[0]["qty"], lines[1]["qty"] = 9, 10
    _ok(w.post("tech", url, {"lines": lines}))
    assert w.req(a["id"])["lines"][0]["qty_fulfilled"] == 9
    assert w.req(b["id"])["lines"][0]["qty_fulfilled"] == 10


def test_an_acceptance_the_warehouse_refuses_half_way_leaves_nothing(w):
    """„Техникът сам“: the first article is in stock, the second is not."""
    req = w.approved([{"item_id": GLUE, "qty": 10}, {"item_id": TILE, "qty": 500}],
                     mode="technician_self")
    before = _state(w)
    url = "/material-requests/%s/accept" % req["id"]
    ids = [ln["id"] for ln in req["lines"]]
    r = w.post("tech", url, {"lines": [{"line_id": ids[0], "qty": 10},
                                       {"line_id": ids[1], "qty": 500}]})
    assert code(r) == "NEGATIVE_STOCK", r.text
    assert _state(w) == before
    _ok(w.post("tech", url, {"lines": [{"line_id": ids[0], "qty": 10}]}))
    assert w.req(req["id"])["lines"][0]["qty_fulfilled"] == 10


def test_a_request_changed_meanwhile_takes_the_movements_back(w, monkeypatch):
    """The movement and the request commit together: when the request can not be saved,
    the goods do not move either."""
    from app.services.deliveries import requests as rq
    req = w.approved()
    tid = w.unloaded(req)
    before = _state(w)
    real = rq.save

    async def lost(tenant, doc, fields, session=None):
        return await real(tenant, dict(doc, revision=999), fields, session)
    monkeypatch.setattr(rq, "save", lost)
    assert code(w.accept(tid, req, {0: 10})) == "REQUEST_CHANGED"
    assert _state(w) == before
    monkeypatch.setattr(rq, "save", real)
    _ok(w.accept(tid, req, {0: 10}))


# ═══════════════ BOT2-05 — a failed departure writes nothing (FLOW-009, FLOW-012 §8)
def test_a_departure_without_stock_changes_nothing_and_names_the_article(w):
    a = w.approved([{"item_id": GLUE, "qty": 10}])
    b = w.approved([{"item_id": TILE, "qty": 500}])
    tid = _ok(w.take(a))["trip"]["id"]
    _ok(w.take(b))
    _ok(w.load_all(tid))
    before = _state(w)
    r = w.depart(tid)
    assert code(r) == "NEGATIVE_STOCK" and TILE in r.text
    assert _state(w) == before
    _ok(w.load(tid, b, 0, status="part", qty=100))
    trip = _ok(w.depart(tid))["trip"]
    assert trip["status"] == "on_road"
    assert sorted(float(str(m["quantity"])) for m in
                  w.movements("dispatch_warehouse_to_project")) == [10, 100]
    line = w.req(b["id"])["lines"][0]
    assert line["stage"] == "road" and line["rest"]["qty"] == 400


def test_two_lines_of_one_article_share_the_stock_at_departure(w):
    """The second dispatch sees the first one of the same departure."""
    req = w.approved([{"item_id": GLUE, "qty": 60}, {"item_id": GLUE, "qty": 60}])
    tid = _ok(w.take(req))["trip"]["id"]
    _ok(w.load_all(tid))
    before = _state(w)
    assert code(w.depart(tid)) == "NEGATIVE_STOCK"
    assert _state(w) == before


# ═══════════════ BOT2-02 — the rest of „техникът сам“ (Р186, Р188(1))
def test_the_rest_of_a_self_delivery_goes_back_to_the_technician(w):
    req = w.approved(mode="technician_self")
    lid = req["lines"][0]["id"]
    url = "/material-requests/%s/accept" % req["id"]
    _ok(w.post("tech", url, {"lines": [{"line_id": lid, "qty": 6}]}))
    # only what he brought left the warehouse — the rest is not „на път“
    assert [float(str(m["quantity"])) for m in w.movements("dispatch_warehouse_to_project")] == [6]
    _ok(w.post("owner", "/material-requests/%s/lines/%s/rest-decision" % (req["id"], lid),
               {"decision": "next"}))
    [waiting] = _ok(w.get("tech", "/deliveries/to-accept"))
    assert waiting["request_id"] == req["id"] and waiting["lines"][0]["qty_open"] == 4
    assert _ok(w.get("drv", "/deliveries/pool")) == []
    assert code(w.post("tech", url, {"lines": [{"line_id": lid, "qty": 5}]})) == \
        "QTY_EXCEEDS_LOADED"
    _ok(w.post("tech", url, {"lines": [{"line_id": lid, "qty": 4}]}))
    done = w.req(req["id"])
    assert done["status"] == "done" and done["lines"][0]["qty_fulfilled"] == 10
    assert sorted(float(str(m["quantity"])) for m in
                  w.movements("dispatch_warehouse_to_project")) == [4, 6]


def test_the_rest_of_a_self_delivery_from_another_supplier(w):
    req = w.approved(mode="technician_self")
    lid = req["lines"][0]["id"]
    url = "/material-requests/%s/accept" % req["id"]
    _ok(w.post("tech", url, {"lines": [{"line_id": lid, "qty": 6}]}))
    _ok(w.post("owner", "/material-requests/%s/lines/%s/rest-decision" % (req["id"], lid),
               {"decision": "other", "source": {"supplier_id": SUP}}))
    _ok(w.post("tech", url, {"lines": [{"line_id": lid, "qty": 4}]}))
    [mv] = w.movements("receive_from_supplier_to_project")
    assert float(str(mv["quantity"])) == 4
    assert len(w.movements("dispatch_warehouse_to_project")) == 1


# ═══════════════ BOT2-03 — an empty trip never stays behind (Р188(5))
def test_an_emptied_trip_is_cancelled_with_a_history_and_the_next_one_is_new(w):
    req = w.approved([{"item_id": GLUE, "qty": 5}, {"item_id": TILE, "qty": 5}])
    tid = _ok(w.take(req))["trip"]["id"]
    url = "/deliveries/%s/release" % tid
    ids = [ln["id"] for ln in req["lines"]]
    first = _ok(w.post("drv", url, {"request_id": req["id"], "line_id": ids[0]}))["trip"]
    assert first["status"] == "loading" and len(first["lines"]) == 1
    last = _ok(w.post("drv", url, {"request_id": req["id"], "line_id": ids[1]}))["trip"]
    assert last["status"] == "cancelled" and last["lines"] == []
    assert w.db.deliveries.count_documents({"id": tid}) == 1               # never deleted
    assert w.db.audit_events.count_documents({"action": "delivery_trip.cancelled",
                                              "entity_id": tid}) == 1
    my = _ok(w.get("drv", "/deliveries/my"))
    assert my["active"] is None
    assert _ok(w.take(req))["trip"]["id"] != tid


def test_an_empty_trip_left_from_before_does_not_hold_the_day(w):
    w.db.deliveries.insert_one({"id": "old-empty", "org_id": ORG, "kind": "trip",
                                "trip_number": "TR-0001", "driver_user_id": "drv",
                                "status": "loading", "lines": [], "stops": [], "revision": 1,
                                "work_date": "2026-12-01",
                                "created_at": "2026-12-01T08:00:00+00:00"})
    assert code(w.post("drv", "/deliveries/day-close")) != "TRIP_UNFINISHED"
    assert w.db.deliveries.find_one({"id": "old-empty"})["status"] == "cancelled"
    _ok(w.take(w.approved()))
    assert code(w.post("drv", "/deliveries/day-close")) == "TRIP_UNFINISHED"


def test_a_take_that_can_not_be_saved_takes_nothing(w, monkeypatch):
    from app.services.deliveries import trips
    a, b = w.approved(), w.approved([{"item_id": TILE, "qty": 5}])
    tid = _ok(w.take(a))["trip"]["id"]
    before = _state(w)
    real = trips.save_trip

    async def lost(tenant, trip, fields, session=None):
        return await real(tenant, dict(trip, revision=999), fields, session)
    monkeypatch.setattr(trips, "save_trip", lost)
    assert code(w.take(b)) == "TRIP_CHANGED"
    assert _state(w) == before                                # the line is still free
    monkeypatch.setattr(trips, "save_trip", real)
    assert _ok(w.take(b))["trip"]["id"] == tid
    assert _ok(w.take(b))["taken"] == 0                       # a second tap
    assert code(w.take(b, "drv2")) == "LINE_TAKEN"


# ═══════════════ BOT2-06 — the day of a trip is the day it is driven (Р188(5))
def test_a_trip_over_midnight_belongs_to_the_day_it_ends(w):
    req = w.approved()
    tid = w.to_the_road(req)
    assert w.db.deliveries.find_one({"id": tid})["work_date"] == today()
    w.db.deliveries.update_one({"id": tid}, {"$set": {
        "work_date": "2026-12-01",
        "departed_at": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()}})
    assert _ok(w.unload(tid))["trip"]["work_date"] == today()
    w.presence("drv", P1)
    assert _ok(w.post("drv", "/deliveries/day-close"))["report"]["total_hours"] == 3


# ═══════════════ BOT2-07 — „Приключвам за днес“ again after one more trip (Р188(5), Р198)
def _driven(w, project=P1, minutes=120, who="tech"):
    req = w.approved(project=project, who=who)
    tid = w.to_the_road(req)
    w.db.deliveries.update_one({"id": tid}, {"$set": {"departed_at": (
        datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()}})
    _ok(w.unload(tid, project))
    return tid


def _day_hours(w):
    return {x["project_id"]: x["hours"]
            for x in w.db.employee_daily_reports.find({"worker_id": "drv"})}


def test_a_second_trip_to_the_same_project_adds_to_its_line(w):
    w.presence("drv", P1, P2)
    first = _driven(w)
    _ok(w.post("drv", "/deliveries/day-close"))
    second = _driven(w, minutes=60)
    third = _driven(w, P2, 60, who="tech2")
    res = _ok(w.post("drv", "/deliveries/day-close"))
    assert _day_hours(w) == {P1: 3, P2: 1}
    line = w.db.employee_daily_reports.find_one({"worker_id": "drv", "project_id": P1})
    assert line["status"] == "Submitted" and line["delivery_ids"] == [first, second]
    assert res["report"]["total_hours"] == 4 and res["report"]["split"] == {P1: 3, P2: 1}
    assert _ok(w.post("drv", "/deliveries/day-close"))["replay"] is True     # nothing new
    assert _day_hours(w) == {P1: 3, P2: 1}
    for tid in (first, second, third):
        trip = w.db.deliveries.find_one({"id": tid})
        assert trip["day_closed_at"] and trip["day_report"]["total_hours"] == 4


def test_two_short_trips_round_once_for_the_whole_day(w):
    w.presence("drv", P1)
    _driven(w, minutes=70)                                    # 1.0 h
    _ok(w.post("drv", "/deliveries/day-close"))
    _driven(w, minutes=10)                                    # 80 min → 1.5 h for the day
    _ok(w.post("drv", "/deliveries/day-close"))
    assert _day_hours(w) == {P1: 1.5}
    _driven(w, minutes=5)                                     # 85 min → still 1.5 h
    _ok(w.post("drv", "/deliveries/day-close"))
    assert _day_hours(w) == {P1: 1.5}
    assert w.db.deliveries.count_documents({"day_closed_at": None}) == 0


def test_a_reviewed_line_is_not_changed_and_over_8_asks_again(w):
    w.presence("drv", P1, P2)
    _driven(w, minutes=300)
    _ok(w.post("drv", "/deliveries/day-close"))
    late = _driven(w, minutes=240)
    before = _day_hours(w)
    assert code(w.post("drv", "/deliveries/day-close")) == "OVER_8_CONFIRM_REQUIRED"
    assert _day_hours(w) == before
    w.db.employee_daily_reports.update_one({"worker_id": "drv"}, {"$set": {"status": "APPROVED"}})
    r = w.post("drv", "/deliveries/day-close", {"over_8_confirmed": True})
    assert code(r) == "DAY_LINE_APPROVED" and _day_hours(w) == before
    assert not w.db.deliveries.find_one({"id": late}).get("day_closed_at")
    w.db.employee_daily_reports.update_one({"worker_id": "drv"}, {"$set": {"status": "Submitted"}})
    _ok(w.post("drv", "/deliveries/day-close", {"over_8_confirmed": True}))
    assert _day_hours(w) == {P1: 9}


def test_a_day_close_repeated_after_a_failure_adds_nothing_twice(w, monkeypatch):
    from app.services.deliveries import trips
    w.presence("drv", P1, P2)
    _driven(w)
    _ok(w.post("drv", "/deliveries/day-close"))
    _driven(w, minutes=60)
    _driven(w, P2, 60, who="tech2")
    real = trips.save_trip

    async def down(*_a, **_kw):
        raise RuntimeError("the connection dropped")
    monkeypatch.setattr(trips, "save_trip", down)
    assert w.post("drv", "/deliveries/day-close").status_code == 500
    monkeypatch.setattr(trips, "save_trip", real)
    _ok(w.post("drv", "/deliveries/day-close"))               # another tap, another key
    assert _day_hours(w) == {P1: 3, P2: 1}


# ═══════════════ fix-05b — the second close with the rules of fix-03b (Р182, Р203)
def _pause(w, project):
    w.db.projects.update_one({"id": project}, {"$set": {
        "status": "Paused", "pause": {"pause_date": today()}}})


def _two_trips_after_the_close(w):
    """P1 has a reported line; then one more trip to P1 and one to P2 (a new line)."""
    w.presence("drv", P1, P2)
    _driven(w)
    _ok(w.post("drv", "/deliveries/day-close"))
    return _driven(w, minutes=60), _driven(w, P2, 60, who="tech2")


def _report_rows(w):
    return sorted(str({k: v for k, v in d.items() if k != "_id"})
                  for d in w.db.employee_daily_reports.find())


def test_a_paused_object_asks_for_the_reason_before_anything_is_written(w):
    trips = _two_trips_after_the_close(w)
    _pause(w, P1)                                             # stopped after the first close
    before = _report_rows(w)
    r = w.post("drv", "/deliveries/day-close")
    assert r.status_code == 422 and code(r) == "PROJECT_PAUSED_REASON_REQUIRED", r.text
    assert r.json()["detail"]["project_id"] == P1
    assert _report_rows(w) == before                          # P2 is not written either
    assert w.db.deliveries.count_documents({"id": {"$in": list(trips)},
                                            "day_closed_at": None}) == 2
    assert w.post("drv", "/deliveries/day-close", {"pause_reason": 5}).status_code == 422
    _ok(w.post("drv", "/deliveries/day-close", {"pause_reason": "връщане на материал"}))
    assert _day_hours(w) == {P1: 3, P2: 1}
    line = w.db.employee_daily_reports.find_one({"worker_id": "drv", "project_id": P1})
    assert line["project_paused"] and line["pause_reason"] == "връщане на материал"
    _driven(w, P2, 60, who="tech2")
    _ok(w.post("drv", "/deliveries/day-close"))               # P1 is not touched → not asked
    assert _day_hours(w) == {P1: 3, P2: 2}


def test_over_8_is_asked_once_for_the_whole_day_and_a_day_has_24_hours(w):
    w.presence("drv", P1, P2)
    _driven(w, minutes=300)
    _ok(w.post("drv", "/deliveries/day-close"))
    _driven(w, minutes=120)                                   # 5 + 2 — still under 8 …
    _driven(w, P2, 120, who="tech2")                          # … 9 with the new line
    before = _report_rows(w)
    r = w.post("drv", "/deliveries/day-close")
    assert code(r) == "OVER_8_CONFIRM_REQUIRED" and r.json()["detail"]["total_hours"] == 9
    assert _report_rows(w) == before
    _ok(w.post("drv", "/deliveries/day-close", {"over_8_confirmed": True}))
    assert _day_hours(w) == {P1: 7, P2: 2}
    line = w.db.employee_daily_reports.find_one({"worker_id": "drv", "project_id": P1})
    assert line["over_8_confirmed"] is True and line["over_8_confirmed_at"]
    w.db.employee_daily_reports.update_one({"project_id": P2}, {"$set": {"hours": 16}})
    _driven(w, minutes=120)                                   # 7 + 16 + 2 = 25
    before = _report_rows(w)
    r = w.post("drv", "/deliveries/day-close", {"over_8_confirmed": True})
    assert r.status_code == 400 and r.json()["detail"]["total_hours"] == 25, r.text
    assert _report_rows(w) == before


@pytest.mark.parametrize("step", ["create_driver_day_report", "update_line"])
def test_a_refusal_in_either_write_is_finished_by_a_repeat(w, monkeypatch, step):
    """The new line refused → the old one is untouched. The change of the old line refused all
    the same (the office was faster) → the trips stay open and a repeat adds only what is
    missing, even when the day is at the limit of 8 hours."""
    from fastapi import HTTPException
    from app.services import labor_report_service as lab
    w.presence("drv", P1, P2)
    _driven(w, minutes=240)
    _ok(w.post("drv", "/deliveries/day-close"))
    late = [_driven(w, minutes=120), _driven(w, P2, 120, who="tech2")]        # 4 + 4 = 8
    before, real = _day_hours(w), getattr(lab, step)

    async def refused(*_a, **_kw):
        raise HTTPException(status_code=409, detail={"error_code": "REFUSED"})
    monkeypatch.setattr(lab, step, refused)
    assert code(w.post("drv", "/deliveries/day-close")) == "REFUSED"
    assert _day_hours(w) == (before if step == "create_driver_day_report"
                             else dict(before, **{P2: 2}))
    assert w.db.deliveries.count_documents({"id": {"$in": late}, "day_closed_at": None}) == 2
    monkeypatch.setattr(lab, step, real)
    _ok(w.post("drv", "/deliveries/day-close"))
    assert _day_hours(w) == {P1: 6, P2: 2}


# ═══════════════ BOT2-09 — the driver dispatches only with his trip (Р186)
def _raw_dispatch(w, who, **extra):
    return w.post(who, "/warehouse/canonical/movements", dict({
        "action": "dispatch_warehouse_to_project", "item_id": GLUE, "unit": "чувал",
        "quantity": "5", "idempotency_key": "raw-%s" % who, "project_id": P1,
        "source": {"location_type": "central_warehouse", "location_id": WH}}, **extra))


def test_naming_a_request_or_a_trip_does_not_open_the_raw_route(w):
    req = w.approved()
    tid = _ok(w.take(req))["trip"]["id"]
    r = _raw_dispatch(w, "drv", request_id=req["id"], delivery_id=tid)
    assert r.status_code == 403
    assert r.json()["detail"]["context"]["reason_code"] == "R186_DRIVER_ONLY_WITH_TRIP"
    assert w.movements("dispatch_warehouse_to_project") == []
    _ok(w.load_all(tid))
    _ok(w.depart(tid))                                        # with the trip he may
    assert len(w.movements("dispatch_warehouse_to_project")) == 1
    _ok(_raw_dispatch(w, "whk"))                              # the storekeeper is untouched


def test_under_enforce_only_a_person_who_is_just_a_driver_is_refused(w):
    import asyncio
    from types import SimpleNamespace
    from app.services.warehouse_movements import CanonicalAction, PermissionDeniedError
    from app.services.warehouse_movements.legacy_gate import refuse_trip_only_role

    def check(*roles):
        async def load(_user, _tenant):
            return [{"role_id": r, "status": "active"} for r in roles]
        ctx = SimpleNamespace(mode="enforce", user_id="u", tenant_id=ORG, user={})
        return asyncio.run(refuse_trip_only_role(
            ctx, CanonicalAction.DISPATCH_WAREHOUSE_TO_PROJECT, load_assignments=load))
    with pytest.raises(PermissionDeniedError):
        check("driver")
    check("driver", "warehouse")
    check("warehouse")


# ═══════════════ BOT2-08 — a photo is a file of the company (Р187, FLOW-016)
def test_only_live_files_of_the_company_are_photos_everywhere(w):
    w.db.media_files.insert_many([
        {"id": "f-foreign", "org_id": OTHER, "url": "/x"},
        {"id": "f-archived", "org_id": ORG, "url": "/y", "status": "archived"}])
    req = w.approved(source="supplier")
    tid = _ok(w.take(req))["trip"]["id"]
    before = _state(w)
    for bad in ("няма такъв", "f-foreign", "f-archived"):
        r = w.post("drv", "/deliveries/%s/invoice" % tid, {"file_ids": ["file-inv-1", bad]})
        assert code(r) == "FILE_NOT_FOUND" and r.json()["detail"]["file_ids"] == [bad]
        assert code(w.load(tid, req, 0, status="ok", file_ids=[bad])) == "FILE_NOT_FOUND"
    assert _state(w) == before
    _ok(w.post("drv", "/deliveries/%s/invoice" % tid, {"file_ids": ["file-inv-1"]}))
    _ok(w.load_all(tid))
    _ok(w.depart(tid))
    _ok(w.unload(tid))
    assert code(w.accept(tid, req, {0: 10}, file_ids=["f-foreign"])) == "FILE_NOT_FOUND"
    assert w.movements("receive_from_supplier_to_project") == []
    _ok(w.accept(tid, req, {0: 10}, file_ids=["ph-1"]))
    mine = w.approved(mode="technician_self")
    url = "/material-requests/%s/accept" % mine["id"]
    line = {"line_id": mine["lines"][0]["id"], "qty": 10}
    assert code(w.post("tech", url, {"lines": [line], "file_ids": ["f-foreign"]})) == \
        "FILE_NOT_FOUND"
    _ok(w.post("tech", url, {"lines": [line], "file_ids": ["ph-1"]}))


# ═══════════════ BOT2-12 — a malformed body is 422 with the field, never 500
BAD_BODIES = [
    ({"lines": "лепило"}, "lines"), ({"lines": [["лепило", 2]]}, "lines"),
    ({"lines": [{"material_name": 5, "qty": 1}]}, "lines[0].material_name"),
    ({"lines": [{"material_name": "x", "qty": 1, "unit": ["бр"]}]}, "lines[0].unit"),
    ({"project_id": {"$ne": None}}, "project_id"), ({"needed_when": ["today"]}, "needed_when")]


@pytest.mark.parametrize("extra,field", BAD_BODIES)
def test_a_malformed_request_names_the_field(w, extra, field):
    r = w.post("tech", "/material-requests", dict(
        {"project_id": P1, "lines": [{"item_id": GLUE, "qty": 1}]}, **extra))
    assert r.status_code == 422 and r.json()["detail"]["field"] == field, r.text
    assert w.db.material_requests.count_documents({}) == 0


def test_no_decision_or_trip_step_answers_500_to_a_malformed_body(w):
    req = w.new_request()
    base = "/material-requests/%s" % req["id"]
    lid = req["lines"][0]["id"]
    for who, url, body in [
            ("owner", base + "/approve", {"source": "склад"}),
            ("owner", base + "/approve", {"source": {"type": ["warehouse"]}}),
            ("owner", base + "/approve", {"items": [["a", "b"]]}),
            ("owner", base + "/approve", {"items": {lid: {"$ne": 1}}}),
            ("owner", base + "/reject", {"reason": 5}),
            ("tech", base + "/accept", {"lines": "всичко"})]:
        r = w.post(who, url, body)
        assert r.status_code == 422, (url, body, r.status_code)
    r = w.http.put("/api" + base, headers=w.auth("tech"), json={"lines": [5]})
    assert r.status_code == 422
    _ok(w.approve(req))
    tid = _ok(w.take(req))["trip"]["id"]
    trip = "/deliveries/%s" % tid
    for url, body in [
            ("/deliveries/take", {"request_id": ["x"], "all": True}),
            ("/deliveries/take", {"request_id": req["id"], "line_ids": [{"a": 1}]}),
            (trip + "/release", {"request_id": 5, "line_id": 6}),
            (trip + "/load", {"lines": ["x"]}),
            (trip + "/load", {"request_id": req["id"], "line_id": lid, "status": {}}),
            (trip + "/load", {"request_id": req["id"], "line_id": lid, "status": "ok",
                              "qty": 10 ** 400}),
            (trip + "/load", {"request_id": req["id"], "line_id": lid, "status": "dmg",
                              "qty_bad": 1, "file_ids": "ph-1"}),
            (trip + "/invoice", {"file_ids": [5]}),
            ("/deliveries/day-close", {"date": 20261221})]:
        r = w.post("drv", url, body)
        assert r.status_code == 422, (url, body, r.status_code, r.text)
    _ok(w.load_all(tid))
    _ok(w.depart(tid))
    _ok(w.unload(tid))
    r = w.post("tech", "%s/stops/%s/accept" % (trip, P1), {"lines": {"0": 1}, "note": ["x"]})
    assert r.status_code == 422
    _ok(w.accept(tid, req, {0: 10}))
