"""
BOT-2 «Склад» — грешките. Всеки сценарий описва ОЧАКВАНОТО по FLOW и днес пада
(``xfail(strict=True, reason="BOT2-NN")``). Когато пакетът оправи грешката, сценарият
става XPASS и пада — сигнал да се махне маркерът. Описания: docs/qa/rc90/BOT-2.md.

``pytest --runxfail`` показва какво точно се получава днес.
"""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.rc90_bot2_support import (
    GLUE, P1, P2, SUP, TILE, WH, World, code,
)

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"


def bug(number):
    return pytest.mark.xfail(strict=True, reason="BOT2-%02d" % number)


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


# ═══════════════ BOT2-01 — the office cannot approve a field request from the screen
def test_approve_dialog_lets_the_boss_pick_the_item_from_a_list():
    src = (FRONTEND / "pages" / "ProcurementPage.js").read_text(encoding="utf-8")
    dialog = src[src.index('data-testid="req-decide-dialog"'):]
    dialog = dialog[:dialog.index("</Dialog>")]
    typed_by_hand = re.search(r"<Input[^>]*placeholder=\{t\(\"wp05\.decide\.item_id\"\)", dialog)
    # fix-06: the address is one constant for both screens (GET /items is the old register)
    shared = (FRONTEND / "lib" / "portal" / "deliveries.js").read_text(encoding="utf-8")
    loads_a_catalogue = (re.search(r"API\.get\(ITEMS_URL", src)
                         and 'ITEMS_URL = "/material-requests/items"' in shared)
    assert loads_a_catalogue and not typed_by_hand


# ═══════════════ BOT2-02 — a rest of a „техникът сам“ delivery is stuck for ever
@pytest.mark.parametrize("decision", ["next", "other"])
def test_rest_of_a_self_delivery_can_still_be_delivered(w, decision):
    req = w.approved(mode="technician_self")
    lid = req["lines"][0]["id"]
    accept = "/material-requests/%s/accept" % req["id"]
    _ok(w.post("tech", accept, {"lines": [{"line_id": lid, "qty": 6}]}))
    _ok(w.post("owner", "/material-requests/%s/lines/%s/rest-decision" % (req["id"], lid),
               {"decision": decision, "source": {"type": "supplier", "supplier_id": SUP}}))
    # somebody must be able to bring the 4 missing and have them accepted
    again = w.post("tech", accept, {"lines": [{"line_id": lid, "qty": 4}]})
    by_driver = w.take(req)
    assert again.status_code == 200 or by_driver.status_code == 200, (again.text, by_driver.text)


# ═══════════════ BOT2-03 — an empty trip is left behind and blocks the day
def test_giving_every_line_back_does_not_block_the_day_close(w):
    req = w.approved()
    tid = _ok(w.take(req))["trip"]["id"]
    _ok(w.post("drv", "/deliveries/%s/release" % tid,
               {"request_id": req["id"], "line_id": req["lines"][0]["id"]}))
    r = w.post("drv", "/deliveries/day-close")
    assert code(r) != "TRIP_UNFINISHED", r.text


def test_a_refused_take_leaves_no_trip_behind(w):
    req = w.approved()
    _ok(w.take(req, "drv"))
    r = w.take(req, "drv2", line_ids=[req["lines"][0]["id"]])
    assert code(r) == "LINE_TAKEN"
    assert w.db.deliveries.count_documents({"driver_user_id": "drv2"}) == 0


def test_taking_from_a_request_that_is_not_approved_opens_no_trip(w):
    req = w.new_request()
    w.take(req)
    assert w.db.deliveries.count_documents({}) == 0


# ═══════════════ BOT2-04 — a refused acceptance still moves part of the goods
def _two_lines_unloaded(w):
    req = w.approved([{"item_id": GLUE, "qty": 10}, {"item_id": TILE, "qty": 10}])
    return req, w.unloaded(req)


def test_refused_acceptance_writes_no_warehouse_movement(w):
    req, tid = _two_lines_unloaded(w)
    r = w.accept(tid, req, {0: 8, 1: 11})                 # second line: more than loaded
    assert code(r) == "QTY_EXCEEDS_LOADED"
    assert w.movements("accept_project_delivery") == []


def test_after_a_refused_acceptance_the_technician_can_recount(w):
    req, tid = _two_lines_unloaded(w)
    w.accept(tid, req, {0: 8, 1: 11})
    r = w.accept(tid, req, {0: 9, 1: 10})                 # counted again, correctly
    assert r.status_code == 200, r.text


# ═══════════════ BOT2-05 — departure fails half way (not enough stock for one line)
def _short_stock_trip(w):
    req = w.approved([{"item_id": GLUE, "qty": 10}, {"item_id": TILE, "qty": 500}])
    tid = _ok(w.take(req))["trip"]["id"]
    _ok(w.load_all(tid))
    r = w.depart(tid)
    assert r.status_code >= 400, r.text                    # only 100 м2 in the warehouse
    return req, tid


def test_failed_departure_leaves_nothing_in_transit(w):
    _short_stock_trip(w)
    assert w.movements("dispatch_warehouse_to_project") == []


def test_line_given_back_after_a_failed_departure_can_be_carried_by_another(w):
    req, tid = _short_stock_trip(w)
    _ok(w.post("drv", "/deliveries/%s/release" % tid,
               {"request_id": req["id"], "line_id": req["lines"][0]["id"]}))
    tid2 = _ok(w.take(req, "drv2", line_ids=[req["lines"][0]["id"]]))["trip"]["id"]
    _ok(w.load_all(tid2, "drv2"))
    r = w.depart(tid2, "drv2")
    assert r.status_code == 200, r.text


# ═══════════════ BOT2-06 — a trip taken yesterday is missing from today's day
def test_trip_taken_the_evening_before_counts_on_the_day_it_is_driven(w):
    req = w.approved()
    tid = _ok(w.take(req))["trip"]["id"]
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    w.db.deliveries.update_one({"id": tid}, {"$set": {"work_date": yesterday}})   # ✋ last night
    _ok(w.load_all(tid))
    _ok(w.depart(tid))                                                          # today
    started = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    w.db.deliveries.update_one({"id": tid}, {"$set": {"departed_at": started}})
    _ok(w.unload(tid))
    w.presence("drv", P1)
    r = w.post("drv", "/deliveries/day-close")
    assert r.status_code == 200 and r.json()["trips"] == 1, r.text


# ═══════════════ BOT2-07 — a trip after „Приключвам за днес“ never gets hours
def _drive(w, project, hours=2, who="tech"):
    req = w.approved(project=project, who=who)
    tid = _ok(w.take(req))["trip"]["id"]
    _ok(w.load_all(tid))
    _ok(w.depart(tid))
    started = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    w.db.deliveries.update_one({"id": tid}, {"$set": {"departed_at": started}})
    _ok(w.unload(tid, project))
    return tid


def test_a_second_trip_after_the_day_close_is_not_lost(w):
    w.presence("drv", P1, P2)
    _drive(w, P1)
    _ok(w.post("drv", "/deliveries/day-close"))
    _drive(w, P2, who="tech2")          # an urgent run in the evening — accepted by „✋“
    r = w.post("drv", "/deliveries/day-close")
    assert r.status_code == 200, r.text
    hours = sum(x["hours"] for x in w.db.employee_daily_reports.find({"worker_id": "drv"}))
    assert hours == 4


# ═══════════════ BOT2-08 — „снимка задължителна“ accepts any text as a photo
def test_damage_photo_must_be_a_file_of_the_company(w):
    w.db.media_files.insert_one({"id": "media-foreign", "org_id": "ORG-BOT2-OTHER",
                                 "url": "/x"})
    req = w.approved()
    tid = _ok(w.take(req))["trip"]["id"]
    for file_id in ("no-such-file", "media-foreign"):
        r = w.load(tid, req, 0, status="dmg", qty_bad=1, qty_loaded=9, file_ids=[file_id])
        assert r.status_code in (403, 404, 422), (file_id, r.status_code)


# ═══════════════ BOT2-09 — with the flag on, the driver moves stock without any request
def test_driver_cannot_dispatch_stock_outside_an_approved_request(w):
    r = w.post("drv", "/warehouse/canonical/movements", {
        "action": "dispatch_warehouse_to_project", "item_id": GLUE, "unit": "чувал",
        "quantity": "50", "idempotency_key": "bot2-09",
        "source": {"location_type": "central_warehouse", "location_id": WH},
        "project_id": P2})
    assert r.status_code == 403, r.text


# ═══════════════ BOT2-10 — a technician can put a price on a site receipt (Р128)
@bug(10)
def test_site_receipt_by_a_technician_carries_no_price(w):
    r = w.post("tech", "/warehouse/canonical/movements", {
        "action": "receive_from_supplier_to_project", "item_id": GLUE, "unit": "чувал",
        "quantity": "4", "unit_value": "100", "idempotency_key": "bot2-10",
        "source": {"location_type": "supplier", "location_id": SUP},
        "destination": {"location_type": "project", "location_id": P1}})
    if r.status_code == 200:
        [mv] = w.movements("receive_from_supplier_to_project")
        assert float(str(mv.get("unit_value") or 0)) == 0, mv.get("unit_value")
    else:
        assert r.status_code == 422, r.text


# ═══════════════ BOT2-11 — the old phone route still writes a numberless draft (Р181)
def _old_route(w):
    import importlib
    import app.db as appdb
    module = importlib.import_module("app.routes.technician")
    w.monkeypatch.setattr(module, "db", appdb.db, raising=False)
    w.http.app.include_router(module.router, prefix="/api")
    r = w.post("tech", "/technician/material-request",
               {"project_id": P1, "items": [{"item_name": "пирони", "qty": 2, "unit": "кг"}]})
    assert r.status_code == 201, r.text
    return w.db.material_requests.find_one({"id": r.json()["request_id"]})


@bug(11)
def test_old_technician_request_route_gets_number_and_wait(w):
    old = _old_route(w)
    assert old.get("request_number") and old["status"] == "wait", old


@bug(11)
def test_request_numbers_stay_unique_after_the_old_route(w):
    first = w.new_request()
    _old_route(w)
    assert w.new_request()["request_number"] != first["request_number"]


# ═══════════════ BOT2-12 — a malformed body answers 500 instead of 422
@pytest.mark.parametrize("lines", ["лепило", [["лепило", 2]], [{"material_name": 5, "qty": 1}]])
def test_malformed_lines_answer_422(w, lines):
    r = w.create(lines=lines)
    assert r.status_code == 422, r.status_code
