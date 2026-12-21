"""
RC90 fix-03e — Р203 for the driver's „🏁 Приключвам за днес": the FIRST line of a paused object is
refused without a reason too, one question for all paused objects of the day, nothing half-written,
and the reason stands only on the lines of the paused objects.

FastAPI TestClient on mongomock (tests/rc90_bot2_support.py): real transactions are NOT proven here.
"""
from datetime import datetime, timedelta, timezone

import pytest

from tests.rc90_bot2_support import GLUE, P1, P2, World, code, today

CLOSE = "/deliveries/day-close"
WHY = "довърших доставката преди спирането"
MARKS = ("project_paused", "paused_from", "pause_reason", "pause_reason_missing")


@pytest.fixture
def w(monkeypatch):
    world = World(monkeypatch)
    world.stock(GLUE, 100)
    yield world
    world.close()


def _ok(r):
    assert r.status_code in (200, 201), r.text
    return r.json()


def _pause(w, *projects):
    w.db.projects.update_many({"id": {"$in": list(projects)}}, {"$set": {
        "status": "Paused", "pause": {"pause_date": today()}}})


def _driven(w, *projects, minutes=120):
    """ONE trip to all the ``projects``."""
    reqs = [w.approved(project=p, who="tech" if p == P1 else "tech2") for p in projects]
    tids = {_ok(w.take(r))["trip"]["id"] for r in reqs}
    assert len(tids) == 1
    tid, = tids
    _ok(w.load_all(tid))
    _ok(w.depart(tid))
    w.db.deliveries.update_one({"id": tid}, {"$set": {"departed_at": (
        datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()}})
    for p in projects:
        _ok(w.unload(tid, p))
    return tid


def _lines(w):
    return {x["project_id"]: x for x in w.db.employee_daily_reports.find({"worker_id": "drv"})}


def _refused(w, body, *projects):
    """422, every paused object named, and nothing is written — no line, presence, audit or day."""
    kept = ("employee_daily_reports", "attendance_entries", "activity_catalog", "audit_events")
    before = {c: w.db[c].count_documents({}) for c in kept}
    r = w.post("drv", CLOSE, body)
    assert r.status_code == 422 and code(r) == "PROJECT_PAUSED_REASON_REQUIRED", r.text
    detail = r.json()["detail"]
    assert [p["project_id"] for p in detail["paused_projects"]] == list(projects)
    assert detail["project_id"] == projects[0] and "временно спрян" in detail["message"]
    assert {c: w.db[c].count_documents({}) for c in kept} == before
    assert w.db.deliveries.count_documents({"day_closed_at": {"$ne": None}}) == 0


def test_the_first_line_of_a_paused_object_needs_a_reason(w):
    w.presence("drv", P1)
    _driven(w, P1)
    _pause(w, P1)
    for body in ({}, {"pause_reason": "   "}, {"pause_reason": "x" * 501},
                 {"over_8_confirmed": True}):
        _refused(w, body, P1)
    _ok(w.post("drv", CLOSE, {"pause_reason": " %s " % WHY}))
    line = _lines(w)[P1]
    assert line["hours"] == 2 and line["status"] == "Submitted" and line["project_paused"] is True
    assert line["pause_reason"] == WHY and line["paused_from"] == today()
    assert not line.get("pause_reason_missing")


def test_one_trip_to_two_objects_only_the_paused_one_keeps_the_reason(w):
    w.presence("drv", P1, P2)
    _driven(w, P1, P2)
    _pause(w, P2)
    _refused(w, {}, P2)
    _ok(w.post("drv", CLOSE, {"pause_reason": WHY}))
    lines = _lines(w)
    assert {p: x["hours"] for p, x in lines.items()} == {P1: 1, P2: 1}
    assert lines[P2]["pause_reason"] == WHY
    assert not [k for k in MARKS if lines[P1].get(k)]


def test_two_paused_objects_are_asked_once(w):
    w.presence("drv", P1, P2)
    _driven(w, P1, P2)
    _pause(w, P1, P2)
    _refused(w, {}, P1, P2)
    _ok(w.post("drv", CLOSE, {"pause_reason": WHY}))
    assert {x["pause_reason"] for x in _lines(w).values()} == {WHY} and len(_lines(w)) == 2


def test_a_changed_and_a_new_line_are_asked_together(w):
    w.presence("drv", P1, P2)
    _driven(w, P1)
    _ok(w.post("drv", CLOSE))
    _driven(w, P1, P2)
    _pause(w, P1, P2)
    before = _lines(w)
    r = w.post("drv", CLOSE)
    assert [p["project_id"] for p in r.json()["detail"]["paused_projects"]] == [P1, P2], r.text
    assert _lines(w) == before
    _ok(w.post("drv", CLOSE, {"pause_reason": WHY}))
    assert {p: (x["hours"], x["pause_reason"]) for p, x in _lines(w).items()} == {
        P1: (3, WHY), P2: (1, WHY)}


def test_no_paused_object_nothing_is_asked_and_a_reason_leaves_no_mark(w):
    w.presence("drv", P1, P2)
    _driven(w, P1, P2)
    _ok(w.post("drv", CLOSE, {"pause_reason": WHY}))
    assert not [k for x in _lines(w).values() for k in MARKS if x.get(k)]


def test_the_reason_and_over_8_are_both_kept_through_the_questions(w):
    w.presence("drv", P1, P2)
    _driven(w, P1, P2, minutes=540)
    _pause(w, P1)
    _refused(w, {}, P1)
    assert code(w.post("drv", CLOSE, {"pause_reason": WHY})) == "OVER_8_CONFIRM_REQUIRED"
    assert _lines(w) == {}
    _ok(w.post("drv", CLOSE, {"pause_reason": WHY, "over_8_confirmed": True}))
    assert {p: x["hours"] for p, x in _lines(w).items()} == {P1: 4.5, P2: 4.5}


@pytest.mark.parametrize("key", ["same-key", None])
def test_a_write_cut_in_the_middle_is_finished_by_a_repeat(w, monkeypatch, key):
    """The connection drops between the lines of the two objects: the same tap (or a new one) adds
    the missing line once and both go for review."""
    from app.services import labor_report_service as lab
    w.presence("drv", P1, P2)
    _driven(w, P1, P2)
    _pause(w, P2)
    real = lab.write_lines

    async def cut(actor, plans, project_id, *a, **kw):
        if project_id == P2:
            raise RuntimeError("the connection dropped")
        return await real(actor, plans, project_id, *a, **kw)
    monkeypatch.setattr(lab, "write_lines", cut)
    assert w.post("drv", CLOSE, {"pause_reason": WHY}, key).status_code == 500
    assert set(_lines(w)) == {P1}
    monkeypatch.setattr(lab, "write_lines", real)
    _ok(w.post("drv", CLOSE, {"pause_reason": WHY}, key))
    lines = _lines(w)
    assert {p: (x["hours"], x["status"]) for p, x in lines.items()} == {
        P1: (1, "Submitted"), P2: (1, "Submitted")}
    assert w.db.employee_daily_reports.count_documents({}) == 2
    assert lines[P2]["pause_reason"] == WHY and not lines[P1].get("pause_reason")
