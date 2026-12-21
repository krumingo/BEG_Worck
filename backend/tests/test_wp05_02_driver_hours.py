"""
RC90 WP-05 — the driver's hours from the trips (Р188(5) "поравно", Р198 no lost time)
and the adapter to WP-03's ``create_driver_day_report(driver, date, deliveries)``.
DB-free.

    PYTHONPATH=. pytest tests/test_wp05_02_driver_hours.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import inspect

import pytest
from fastapi import HTTPException

from app.services.deliveries import driver_day as dd


def test_split_equally_whole_minutes_remainder_on_last():
    assert dd.split_equally(121, ["A", "B"]) == [{"project_id": "A", "minutes": 60},
                                                 {"project_id": "B", "minutes": 61}]
    assert dd.split_equally(100, ["A", "B", "C"]) == [
        {"project_id": "A", "minutes": 33}, {"project_id": "B", "minutes": 33},
        {"project_id": "C", "minutes": 34}]
    assert dd.split_equally(90, ["A", "A", "B"]) == [{"project_id": "A", "minutes": 45},
                                                     {"project_id": "B", "minutes": 45}]
    assert dd.split_equally(30, []) == []
    assert dd.split_equally(-5, ["A"]) == [{"project_id": "A", "minutes": 0}]


def test_round_day_half_hours_largest_remainder_no_time_lost():
    lines = dd.round_day({"A": 50, "B": 50, "C": 50})        # 150 min = 2.5 h
    assert sum(ln["hours"] for ln in lines) == 2.5
    assert [ln["hours"] for ln in lines] == [1.0, 1.0, 0.5]
    lines = dd.round_day({"A": 61, "B": 60})
    assert {ln["project_id"]: ln["hours"] for ln in lines} == {"A": 1.0, "B": 1.0}
    lines = dd.round_day({"A": 10})                          # < 15 min rounds to nothing
    assert lines == []
    lines = dd.round_day({"A": 20})
    assert lines == [{"project_id": "A", "activity": "Доставка (курс)", "hours": 0.5,
                      "minutes": 20}]


def test_day_minutes_sums_trip_allocations():
    trips = [{"allocation": [{"project_id": "A", "minutes": 40},
                             {"project_id": "B", "minutes": 41}]},
             {"allocation": [{"project_id": "A", "minutes": 20}]}, {"allocation": None}]
    assert dd.day_minutes(trips) == {"A": 60, "B": 41}


def test_adapter_signature_and_stub_writes_nothing(monkeypatch):
    """The adapter has WP-03's exact signature (notes master-plan/wp-03.md)."""
    params = inspect.signature(dd.create_driver_day_report).parameters
    assert list(params) == ["driver", "date", "deliveries", "total_hours",
                            "over_8_confirmed", "idempotency_key", "actor", "pause_reason"]
    assert all(params[n].kind is inspect.Parameter.KEYWORD_ONLY
               for n in ("total_hours", "over_8_confirmed", "idempotency_key", "actor",
                         "pause_reason"))
    monkeypatch.setattr(dd, "resolve", lambda: (dd._stub, "stub"))
    trips = [{"id": "TR-1", "departed_at": "t0", "ended_at": "t1",
              "allocation": [{"project_id": "A", "minutes": 61},
                             {"project_id": "B", "minutes": 60}]}]
    shaped = dd.to_wp03_deliveries(trips)
    assert shaped == [
        {"delivery_id": "TR-1", "project_id": "A", "started_at": "t0", "ended_at": "t1",
         "hours": 1.02},
        {"delivery_id": "TR-1", "project_id": "B", "started_at": "t0", "ended_at": "t1",
         "hours": 1.0}]
    assert dd.day_total_hours(trips) == 2.0
    out = asyncio.run(dd.create_driver_day_report(
        {"id": "drv1"}, "2026-12-20", shaped, total_hours=dd.day_total_hours(trips)))
    assert out["impl"] == "stub" and out["status"] == "pending_wp03"
    assert out["report_ids"] == [] and out["total_hours"] == 2.0
    assert out["split"] == {"A": 1.0, "B": 1.0}
    assert {ln["source"] for ln in out["lines"]} == {"auto_driver_trips"}
    assert out["lines"][0]["delivery_ids"] == ["TR-1"]


def test_stub_mirrors_wp03_over_8_rule(monkeypatch):
    monkeypatch.setattr(dd, "resolve", lambda: (dd._stub, "stub"))
    shaped = [{"delivery_id": "T", "project_id": "A", "hours": 5},
              {"delivery_id": "T", "project_id": "B", "hours": 5}]
    with pytest.raises(HTTPException) as e:
        asyncio.run(dd.create_driver_day_report({"id": "d"}, "2026-12-20", shaped))
    assert e.value.status_code == 400
    assert e.value.detail["error_code"] == "OVER_8_CONFIRM_REQUIRED"
    out = asyncio.run(dd.create_driver_day_report({"id": "d"}, "2026-12-20", shaped,
                                                  over_8_confirmed=True))
    assert out["total_hours"] == 10 and out["split"] == {"A": 5.0, "B": 5.0}
    assert dd.split_hours_equally(1.0, ["A", "B", "C"]) == {"A": 0.33, "B": 0.33, "C": 0.34}


def test_adapter_prefers_wp03_function(monkeypatch):
    seen = {}

    async def wp03(driver, date, deliveries, *, total_hours=None, over_8_confirmed=False,
                   idempotency_key=None, actor=None, pause_reason=None):
        seen["args"] = (driver["id"], date, len(deliveries), total_hours, idempotency_key,
                        pause_reason)
        return {"lines": [{"id": "l1"}], "split": {"A": 1.5}, "total_hours": 1.5}
    monkeypatch.setattr(dd, "resolve", lambda: (wp03, "wp03"))
    out = asyncio.run(dd.create_driver_day_report(
        {"id": "d"}, "2026-12-20", [{"project_id": "A"}], total_hours=1.5,
        idempotency_key="k", pause_reason="why"))
    assert seen["args"] == ("d", "2026-12-20", 1, 1.5, "k", "why")
    assert out["impl"] == "wp03" and out["lines"] == [{"id": "l1"}]
