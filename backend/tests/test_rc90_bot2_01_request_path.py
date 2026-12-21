"""
BOT-2 «Склад» — пътят на заявката от край до край (Р186, Р187, Р188, Р180, Р181),
FLOW-012 / FLOW-020 / FLOW-037 §3.2. Само сценарии, които МИНАВАТ; грешките са в
test_rc90_bot2_03_bugs.py. Фикстурите са в rc90_bot2_support.py.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.rc90_bot2_support import (
    GLUE, ITEM_OTHER, P1, P2, P_OTHER, PROF, SUP, TILE, WH, WH_OTHER, World, code,
)

ALLOWLIST = Path(__file__).resolve().parents[2] / "docs" / "ops" / "COLLECTIONS_ALLOWLIST.txt"


@pytest.fixture
def w(monkeypatch):
    world = World(monkeypatch)
    for item, qty in ((GLUE, 100), (TILE, 100), (PROF, 100)):
        world.stock(item, qty)
    yield world
    world.close()


THREE = [{"item_id": GLUE, "qty": 10}, {"item_id": TILE, "qty": 20},
         {"material_name": "ъглова лайсна", "qty": 5, "unit": "бр"}]


# ═══════════════════════════════════════════════════════ create (Р181, Р186)
def test_request_has_number_object_items_and_needed_when(w):
    req = w.new_request("worker", lines=THREE)
    assert req["request_number"] == "MR-0001" and req["status"] == "wait"
    assert req["project_id"] == P1 and req["needed_when"] == "tomorrow"
    assert [ln["qty_requested"] for ln in req["lines"]] == [10, 20, 5]
    assert [ln["qty_fulfilled"] for ln in req["lines"]] == [0, 0, 0]
    assert w.new_request("tech")["request_number"] == "MR-0002"
    hist = w.history(req["id"])
    assert hist and hist[0]["by"] == "worker" and "Създадена от" in hist[0]["text"]


@pytest.mark.parametrize("who,expected", [
    ("owner", 201), ("admin", 201), ("sm", 201), ("tech", 201), ("worker", 201),
    ("drv", 403), ("whk", 403), ("viewer", 403)])
def test_who_may_create(w, who, expected):
    assert w.create(who).status_code == expected


@pytest.mark.parametrize("lines,error", [
    ([{"item_id": GLUE, "qty": 0}], "QTY_INVALID"),
    ([{"item_id": GLUE, "qty": -3}], "QTY_INVALID"),
    ([{"item_id": GLUE, "qty": "10"}], "QTY_INVALID"),
    ([{"item_id": "it-nope", "qty": 1}], "ITEM_NOT_FOUND"),
    ([{"item_id": ITEM_OTHER, "qty": 1}], "ITEM_NOT_FOUND"),
    ([{"qty": 1}], "LINE_NAME_REQUIRED"),
    ([], "LINES_REQUIRED"),
])
def test_bad_lines_are_refused_and_nothing_is_written(w, lines, error):
    r = w.create(lines=lines)
    assert r.status_code == 422 and code(r) == error, r.text
    assert w.db.material_requests.count_documents({}) == 0


def test_foreign_object_and_foreign_team_are_refused(w):
    assert w.create("owner", project=P_OTHER).status_code == 404     # another company
    assert w.create("tech", project=P_OTHER).status_code == 403
    assert w.create("tech", project=P2).status_code == 403           # not my team
    assert w.create("tech", needed_when="someday").status_code == 422
    assert w.db.material_requests.count_documents({}) == 0


def test_other_company_sees_nothing(w):
    req = w.new_request()
    assert w.get("owner-o", "/material-requests/" + req["id"]).status_code == 404
    assert w.get("owner-o", "/material-requests/%s/history" % req["id"]).status_code == 404
    assert w.approve(req, who="owner-o").status_code == 404
    assert w.get("owner-o", "/material-requests").json() == []


# ═══════════════════════════════════════════════════════ idempotency
def test_every_write_needs_a_key_and_a_retry_writes_once(w):
    assert w.create(key=False).status_code == 428
    a, b = w.create(key="same"), w.create(key="same")
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    assert w.db.material_requests.count_documents({}) == 1
    assert w.create(key="same", lines=[{"item_id": TILE, "qty": 1}]).status_code == 409

    req = w.req(a.json()["id"])
    w.approve(req)
    req = w.req(req["id"])
    tid = w.to_the_road(req)
    assert w.depart(tid).status_code == 200                          # second „тръгвам“
    assert len(w.movements("dispatch_warehouse_to_project")) == 1
    w.unload(tid)
    one = w.accept(tid, req, {0: 10}, key="acc")
    two = w.accept(tid, req, {0: 10}, key="acc")
    three = w.accept(tid, req, {0: 10})                              # new key, same stop
    assert one.status_code == two.status_code == 200 and three.status_code == 200
    assert len(w.movements("accept_project_delivery")) == 1
    assert w.req(req["id"])["lines"][0]["qty_fulfilled"] == 10


# ═══════════════════════════════════════════════════════ approve / reject
@pytest.mark.parametrize("who", ["sm", "tech", "worker", "drv", "whk", "viewer"])
def test_only_the_boss_approves_or_rejects(w, who):
    req = w.new_request()
    assert w.approve(req, who=who).status_code in (403, 404)
    r = w.post(who, "/material-requests/%s/reject" % req["id"], {"reason": "не"})
    assert r.status_code in (403, 404)
    assert w.req(req["id"])["status"] == "wait"


def test_reject_needs_a_reason_and_the_author_sees_it(w):
    req = w.new_request()
    url = "/material-requests/%s/reject" % req["id"]
    assert w.post("owner", url, {"reason": "  "}).status_code == 422
    r = w.post("owner", url, {"reason": "Има на обекта"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    mine = w.get("tech", "/material-requests?mine=true").json()
    assert mine[0]["rejected_reason"] == "Има на обекта"
    assert "Отказана" in w.history(req["id"])[-1]["text"]
    assert w.approve(w.req(req["id"])).status_code == 409


@pytest.mark.parametrize("source,error", [
    ({"type": "warehouse", "warehouse_id": WH_OTHER}, "WAREHOUSE_NOT_FOUND"),
    ({"type": "warehouse"}, "WAREHOUSE_NOT_FOUND"),
    ({"type": "supplier", "supplier_id": "cp-nope"}, "SUPPLIER_NOT_FOUND"),
    ({"type": "supplier"}, "SUPPLIER_REQUIRED"),
    ({"type": "shop"}, "SOURCE_REQUIRED"),
])
def test_source_is_a_real_warehouse_or_supplier(w, source, error):
    r = w.approve(w.new_request(), source=source)
    assert r.status_code == 422 and code(r) == error, r.text


def test_who_delivers_must_be_a_real_driver_and_items_must_be_ours(w):
    req = w.new_request(lines=THREE)
    assert code(w.approve(req, mode="driver")) == "DRIVER_NOT_FOUND"
    assert code(w.approve(req, mode="driver", driver="worker")) == "DRIVER_NOT_FOUND"
    r = w.approve(req, items={})                                   # free text stays unmapped
    assert code(r) == "ITEM_ID_REQUIRED" and len(r.json()["detail"]["line_ids"]) == 1
    free = req["lines"][2]["id"]
    assert code(w.approve(req, items={free: ITEM_OTHER})) == "ITEM_ID_REQUIRED"
    r = w.approve(req, mode="driver", driver="drv2")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert {ln["assigned_driver_id"] for ln in r.json()["lines"]} == {"drv2"}
    assert "Одобрена" in w.history(req["id"])[-1]["text"]
    taken = w.take(r.json(), "drv", line_ids=[free])               # assigned to another
    assert code(taken) == "LINE_TAKEN"


# ═══════════════════════════════════════════════════════ driver: FLOW-037 §3.2
def test_driver_marks_every_article_and_nothing_leaves_unmarked(w):
    lines = [{"item_id": GLUE, "qty": 10}, {"item_id": TILE, "qty": 10},
             {"item_id": PROF, "qty": 10}, {"item_id": GLUE, "qty": 10},
             {"item_id": TILE, "qty": 10}]
    req = w.approved(lines)
    tid = w.take(req).json()["trip"]["id"]
    assert code(w.depart(tid)) == "LINES_NOT_MARKED"
    assert w.load(tid, req, 0, status="ok").status_code == 200
    assert w.load(tid, req, 1, status="part", qty=4).status_code == 200
    assert w.load(tid, req, 2, status="miss").status_code == 200
    assert code(w.load(tid, req, 3, status="dmg", qty_bad=2, qty_loaded=8)) == "PHOTO_REQUIRED"
    assert w.load(tid, req, 3, status="dmg", qty_bad=2, qty_loaded=8,
                  file_ids=["ph-1"]).status_code == 200
    assert w.load(tid, req, 4, status="wrong", qty_bad=10, qty_loaded=0).status_code == 200
    for bad in ({"status": "ok", "qty": 0}, {"status": "ok", "qty": -1},
                {"status": "ok", "qty": 11}, {"status": "dmg", "qty_bad": 0},
                {"status": "nope"}):
        assert w.load(tid, req, 0, **bad).status_code == 422, bad
    r = w.depart(tid)
    assert r.status_code == 200, r.text
    after = w.req(req["id"])["lines"]
    assert [ln["stage"] for ln in after] == ["road", "road", "rest", "road", "rest"]
    assert [ln["rest"]["qty"] if ln.get("rest") else 0 for ln in after] == [0, 6, 10, 2, 10]
    assert after[3]["claims"][0]["qty"] == 2 and after[3]["claims"][0]["file_ids"] == ["ph-1"]


def test_only_the_trip_driver_works_on_the_trip(w):
    req = w.approved()
    tid = w.take(req).json()["trip"]["id"]
    for who in ("drv2", "owner", "tech", "whk", "viewer"):
        assert w.load_all(tid, who).status_code == 403, who
        assert w.depart(tid, who).status_code == 403, who
    for who in ("owner", "admin", "sm", "tech", "worker", "whk", "viewer"):
        assert code(w.take(req, who)) == "DRIVER_ONLY", who


# ═══════════════════════════════════════════════════════ full path
def test_end_to_end_warehouse_driver_technician_with_history(w):
    req = w.approved(THREE, who="worker")
    tid = w.to_the_road(req)
    assert w.req(req["id"])["status"] == "in_progress"
    assert w.movements("accept_project_delivery") == []
    assert w.req(req["id"])["lines"][0]["qty_fulfilled"] == 0     # Р180: loading is not delivery
    assert w.unload(tid).status_code == 200                       # „предал на техника“
    assert w.req(req["id"])["lines"][0]["stage"] == "arrived"
    pending = w.get("tech", "/deliveries/to-accept").json()
    assert pending and len(pending[0]["lines"]) == 3
    assert w.get("tech2", "/deliveries/to-accept").json() == []
    assert w.db.notifications.count_documents(
        {"type": "delivery_to_accept", "user_id": "tech"}) == 1
    r = w.accept(tid, req, {0: 10, 1: 20, 2: 5})
    assert r.status_code == 200, r.text
    done = w.req(req["id"])
    assert done["status"] == "done"
    assert [ln["qty_fulfilled"] for ln in done["lines"]] == [10, 20, 5]
    assert {m["actor_id"] for m in w.movements("accept_project_delivery")} == {"tech"}
    texts = [h["text"] for h in w.history(req["id"])]
    for part in ("Създадена", "Одобрена", "взе", "Натоварено", "Разтоварено", "Приета"):
        assert any(part in t for t in texts), (part, texts)


@pytest.mark.parametrize("who,expected", [
    ("owner", 200), ("admin", 200), ("sm", 200), ("tech", 200), ("tech2", 403),
    ("worker", 403), ("drv", 403), ("drv2", 403), ("whk", 403), ("viewer", 403)])
def test_who_may_accept_on_the_object(w, who, expected):
    req = w.approved()
    tid = w.unloaded(req)
    r = w.accept(tid, req, {0: 10}, who=who)
    assert r.status_code == expected, r.text
    assert bool(w.movements("accept_project_delivery")) == (expected == 200)


def test_the_driver_never_accepts_on_any_route(w):
    req = w.approved()
    tid = w.unloaded(req)
    assert code(w.accept(tid, req, {0: 10}, who="drv")) == "DRIVER_CANNOT_ACCEPT"
    assert w.get("drv", "/deliveries/to-accept").status_code == 403
    r = w.post("drv", "/material-requests/%s/accept" % req["id"],
               {"lines": [{"line_id": req["lines"][0]["id"], "qty": 10}]})
    assert code(r) == "DRIVER_CANNOT_ACCEPT"
    assert w.req(req["id"])["lines"][0]["qty_fulfilled"] == 0


def test_accept_needs_the_unload_first_and_sane_quantities(w):
    req = w.approved()
    tid = w.to_the_road(req)
    assert code(w.accept(tid, req, {0: 10})) == "STOP_NOT_UNLOADED"
    w.unload(tid)
    assert code(w.accept(tid, req, {0: -1})) == "QTY_INVALID"
    assert code(w.accept(tid, req, {0: 11})) == "QTY_EXCEEDS_LOADED"
    assert code(w.accept(tid, req, {})) == "LINES_REQUIRED"
    assert w.movements("accept_project_delivery") == []


# ═══════════════════════════════════════════════════════ partial delivery
def test_partial_delivery_shows_what_is_missing_and_the_boss_decides(w):
    req = w.approved()
    tid = w.to_the_road(req)
    w.unload(tid)
    assert w.accept(tid, req, {0: 6}).status_code == 200
    part = w.req(req["id"])
    line = part["lines"][0]
    assert part["status"] == "part" and line["qty_fulfilled"] == 6
    assert line["rest"]["qty"] == 4 and "липса" in line["rest"]["reason"]
    assert part["summary"]["open_rests"] == 1
    assert any("липсват 4" in h["text"] for h in w.history(req["id"]))
    over = w.get("owner", "/material-requests/overview").json()
    assert over["counts"]["open_rests"] == 1
    assert over["per_project"][0]["requested"] == 10 and over["per_project"][0]["fulfilled"] == 6
    url = "/material-requests/%s/lines/%s/rest-decision" % (req["id"], line["id"])
    for who in ("tech", "sm", "drv", "worker"):
        assert w.post(who, url, {"decision": "next"}).status_code == 403, who
    assert w.post("owner", url, {"decision": "next"}).status_code == 200
    again = w.req(req["id"])
    assert again["lines"][0]["stage"] == "pick" and again["lines"][0]["qty_open"] == 4
    tid2 = w.unloaded(again, who="drv2")
    assert w.accept(tid2, again, {0: 4}).status_code == 200
    done = w.req(req["id"])
    assert done["status"] == "done" and done["lines"][0]["qty_fulfilled"] == 10


def test_technician_brings_it_himself_and_accepts_in_full(w):
    req = w.approved(mode="technician_self")
    assert req["lines"][0]["stage"] == "arrived"
    assert code(w.take(req)) == "NOT_FOR_DRIVERS"
    r = w.post("tech", "/material-requests/%s/accept" % req["id"],
               {"lines": [{"line_id": req["lines"][0]["id"], "qty": 10}]})
    assert r.status_code == 200, r.text
    assert w.req(req["id"])["status"] == "done"
    assert len(w.movements("dispatch_warehouse_to_project")) == 1
    assert len(w.movements("accept_project_delivery")) == 1


# ═══════════════════════════════════════════════════════ assign / damaged (Р188)
def test_the_boss_assigns_an_untaken_line_to_a_driver(w):
    req = w.approved()
    lid = req["lines"][0]["id"]
    url = "/material-requests/%s/lines/%s/assign" % (req["id"], lid)
    assert w.req(req["id"])["summary"]["untaken"] == 1
    for who in ("sm", "tech", "drv", "worker", "whk", "viewer"):
        assert w.post(who, url, {"driver_id": "drv2"}).status_code in (403, 404), who
    assert code(w.post("owner", url, {"driver_id": "tech"})) == "DRIVER_NOT_FOUND"
    assert w.post("owner", url, {"driver_id": "drv2"}).status_code == 200
    assert code(w.take(req, "drv", line_ids=[lid])) == "LINE_TAKEN"
    assert w.take(req, "drv2", line_ids=[lid]).json()["taken"] == 1


def test_damaged_goods_become_a_claim_only_the_boss_decides(w):
    req = w.approved()
    tid = w.take(req).json()["trip"]["id"]
    w.load(tid, req, 0, status="dmg", qty_bad=3, qty_loaded=7, file_ids=["ph-1"])
    w.depart(tid)
    line = w.req(req["id"])["lines"][0]
    url = "/material-requests/%s/lines/%s/claim-decision" % (req["id"], line["id"])
    for who in ("sm", "tech", "drv", "worker", "whk", "viewer"):
        assert w.post(who, url, {"decision": "scrap"}).status_code in (403, 404), who
    assert w.post("owner", url, {"decision": "return"}).status_code == 200
    assert w.req(req["id"])["lines"][0]["claims"][0]["decision"] == "return"
    assert code(w.post("owner", url, {"decision": "scrap"})) == "NO_OPEN_CLAIM"


# ═══════════════════════════════════════════════════════ workarounds (BOT2-04, BOT2-05)
def test_after_a_failed_departure_marking_the_line_missing_gets_the_trip_out(w):
    req = w.approved([{"item_id": GLUE, "qty": 10}, {"item_id": TILE, "qty": 500}])
    tid = w.take(req).json()["trip"]["id"]
    w.load_all(tid)
    assert w.depart(tid).status_code >= 400                  # only 100 м2 in the warehouse
    assert w.load(tid, req, 1, status="miss").status_code == 200
    r = w.depart(tid)
    assert r.status_code == 200, r.text
    assert len(w.movements("dispatch_warehouse_to_project")) == 1     # no double dispatch


def test_after_a_refused_acceptance_the_same_first_count_goes_through(w):
    req = w.approved([{"item_id": GLUE, "qty": 10}, {"item_id": TILE, "qty": 10}])
    tid = w.unloaded(req)
    assert code(w.accept(tid, req, {0: 8, 1: 11})) == "QTY_EXCEEDS_LOADED"
    r = w.accept(tid, req, {0: 8, 1: 10})                    # line 1 unchanged
    assert r.status_code == 200, r.text
    assert len(w.movements("accept_project_delivery")) == 2
    assert [ln["qty_fulfilled"] for ln in w.req(req["id"])["lines"]] == [8, 10]


# ═══════════════════════════════════════════════════════ driver day close
def _drive_two_objects(w, hours=4):
    a = w.approved()
    b = w.approved(project=P2, who="tech2")
    tid = w.take(a).json()["trip"]["id"]
    assert w.take(b).status_code == 200
    w.load_all(tid)
    assert w.depart(tid).status_code == 200
    started = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    w.db.deliveries.update_one({"id": tid}, {"$set": {"departed_at": started}})
    assert w.unload(tid, P1).status_code == 200
    assert code(w.post("drv", "/deliveries/day-close")) == "TRIP_UNFINISHED"
    assert w.unload(tid, P2).status_code == 200
    return tid


def test_day_close_requires_presence_on_each_object(w):
    _drive_two_objects(w)
    r = w.post("drv", "/deliveries/day-close")
    assert r.status_code == 400 and "PRESENCE_REQUIRED" in r.text, r.text
    w.presence("drv", P1)                                   # only one of the two
    r = w.post("drv", "/deliveries/day-close")
    assert r.status_code == 400 and "PRESENCE_REQUIRED" in r.text, r.text
    assert w.db.employee_daily_reports.count_documents({}) == 0
    w.presence("drv", P2)
    r = w.post("drv", "/deliveries/day-close")
    assert r.status_code == 200, r.text
    assert r.json()["report"]["split"] == {P1: 2.0, P2: 2.0}
    rows = list(w.db.employee_daily_reports.find({}))
    assert sorted((x["project_id"], x["worker_id"]) for x in rows) == [(P1, "drv"), (P2, "drv")]
    again = w.post("drv", "/deliveries/day-close")
    assert again.status_code == 200 and again.json()["replay"] is True
    assert w.db.employee_daily_reports.count_documents({}) == 2


def test_only_a_driver_closes_a_day_and_only_today(w):
    for who in ("owner", "admin", "sm", "tech", "worker", "whk", "viewer"):
        assert code(w.post(who, "/deliveries/day-close")) == "DRIVER_ONLY", who
    r = w.post("drv", "/deliveries/day-close", {"date": "2020-01-01"})
    assert code(r) == "DAY_CLOSE_TODAY_ONLY"


# ═══════════════════════════════════════════════════════ no new collections
def test_the_whole_path_creates_no_collection_outside_the_allow_list(w):
    req = w.approved(THREE)
    tid = w.take(req).json()["trip"]["id"]
    w.load(tid, req, 0, status="dmg", qty_bad=1, qty_loaded=9, file_ids=["ph"])
    w.load(tid, req, 1, status="miss")
    w.load(tid, req, 2, status="ok")
    w.depart(tid)
    w.unload(tid)
    w.accept(tid, req, {0: 8, 2: 5})
    sup = w.approved(source="supplier")
    w.unloaded(sup, who="drv2", without_invoice=True)
    allowed = {x.strip() for x in ALLOWLIST.read_text(encoding="utf-8").splitlines()
               if x.strip() and not x.startswith("#")}
    used = set(w.db.list_collection_names())
    assert used - allowed == set(), used - allowed
