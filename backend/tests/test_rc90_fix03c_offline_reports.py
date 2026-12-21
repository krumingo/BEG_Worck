"""
RC90 fix-03c — отчетите от портала (собствен, екип, ⚡) в съществуващата офлайн опашка (PWA-02).

През истинския ``POST /api/sync/batch`` върху mongomock. Транзакцията (всички редове или нищо)
и едновременните заявки искат истинска Mongo — тук не се доказват.

    PYTHONPATH=. pytest tests/test_rc90_fix03c_offline_reports.py -q --noconftest -p no:cacheprovider
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import tests.test_lab_r96_rules as h
from tests.test_lab_r96_rules import A, ORG, P, P2, TODAY, W0, W1, YESTERDAY, backend, headers
from tests.test_rc90_bot1_scenarios import B, FUTURE, _bot1_harness, day_report, lines, run
from tests.test_rc90_fix03_reports import e

__all__ = ["backend", "_bot1_harness"]
DEVICE = "0d6f6a2e-7b1c-4c55-9d1e-1a2b3c4d5e6f"
DAY, TEAM, QUICK = "labor.day_report", "labor.team_report", "labor.quick_management"


@pytest.fixture(autouse=True)
def _sync_harness(monkeypatch, _bot1_harness):
    from app.services import invoice_line_lock

    async def no_transaction(_tenant, fn):                   # mongomock has none
        return await fn(None)
    monkeypatch.setattr(invoice_line_lock, "run_transaction", no_transaction)
    monkeypatch.setattr(h, "ROUTERS", h.ROUTERS + ("sync",))


def go(monkeypatch, backend, scenario, **kw):
    async def wrapped(c, op):
        await op.feature_flags.insert_one({"org_id": ORG, "module_code": "offline_queue", "enabled": True})
        await op.sync_receipts.create_index([("org_id", 1), ("user_id", 1), ("idempotency_key", 1)], unique=True)
        return await scenario(c, op)
    return run(monkeypatch, backend, wrapped, **kw)


def env(who, op_type, payload, *, at=None, key=None):
    return {"local_id": str(uuid.uuid4()), "idempotency_key": key or str(uuid.uuid4()), "op_type": op_type,
            "captured_at": (at or datetime.now(timezone.utc)).isoformat(), "captured_tz": "Europe/Sofia",
            "device_clock_offset_ms": 0, "user_id": who, "tenant_id": ORG, "device_id": DEVICE,
            "payload": payload, "base_version": None, "project_id": None}


async def send(c, who, item):
    r = await c.post("/api/sync/devices/register", headers=headers(who), json={"device_id": DEVICE, "label": "т"})
    assert r.status_code == 200, r.text
    r = await c.post("/api/sync/batch", headers=headers(who), json={"device_id": DEVICE, "items": [item]})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]


def rejected(res, code, words=""):
    assert res["status"] == "rejected" and res["result"]["error_code"] == code, res
    assert words in res["result"]["message"], res


def test_my_report_on_two_objects_is_written_once(monkeypatch, backend):
    async def scenario(c, op):
        item = env(W0, DAY, {"entries": [e(P, 4), dict(e(P2, 3), activity=B)]})
        first = await send(c, W0, item)
        assert first["status"] == "synced" and first["result"]["total_hours"] == 7, first
        rows = await lines(op, worker_id=W0)
        assert len(rows) == 2 and {x["project_id"] for x in rows} == {P, P2}
        for i, x in enumerate(sorted(rows, key=lambda x: x["sync_entry_index"])):
            assert x["status"] == "Submitted" and x["submitted_at"] and x["date"] == TODAY
            assert x["sync_local_id"] == item["local_id"] and x["sync_entry_index"] == i
            assert x["captured_at"] == item["captured_at"] and x["source"] == "self" and x["filed_by"] == W0
            assert not x.get("over_8_unconfirmed") and not x.get("late_request")
        again = await send(c, W0, item)
        assert again["replay"] is True and again["result"] == first["result"]
        assert len(await lines(op)) == 2
        ev = await op.audit_events.find({"action": "labor_line.created"}, {"_id": 0}).to_list(None)
        assert len(ev) == 2 and all(x["source_channel"] == "offline" for x in ev)
    go(monkeypatch, backend, scenario, auto_presence=True)


def test_the_online_attempt_whose_answer_was_lost_is_not_written_again(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.post("/api/labor/day-report", json={"entries": [e(P, 4)]},
                         headers=dict(headers(W0), **{"Idempotency-Key": "lost-1"}))
        assert r.status_code == 201, r.text
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 4)], "request_key": "lost-1"}))
        assert res["status"] == "synced" and res["result"]["already"] is True, res
        assert res["result"]["draft_report_ids"] == [r.json()["lines"][0]["id"]]
        assert len(await lines(op)) == 1
        # the key of another person means nothing
        res = await send(c, W1, env(W1, DAY, {"entries": [e(P, 5)], "request_key": "lost-1"}))
        assert res["status"] == "synced" and not res["result"].get("already")
        assert len(await lines(op, worker_id=W1)) == 1
    go(monkeypatch, backend, scenario)


def test_the_technician_files_for_his_people_only(monkeypatch, backend):
    async def scenario(c, op):
        body = {"project_id": P, "workers": [{"worker_id": W0, "hours": 8, "activity": A},
                                             {"worker_id": W1, "hours": 6, "activity": B}]}
        res = await send(c, "tech", env("tech", TEAM, body))
        assert res["status"] == "synced", res
        rows = await lines(op)
        assert {(x["worker_id"], x["hours"], x["source"], x["filed_by"], x["status"]) for x in rows} == {
            (W0, 8, "technician_bulk", "tech", "Submitted"), (W1, 6, "technician_bulk", "tech", "Submitted")}
        rejected(await send(c, W0, env(W0, TEAM, {"project_id": P, "workers": [{"worker_id": W1, "hours": 1,
                                                                                 "activity": "Чужд"}]})),
                 "LABOR_REPORT_FORBIDDEN")
        assert len(await lines(op)) == 2
    go(monkeypatch, backend, scenario)


def test_quick_management_the_owner_is_checked_unless_a_mark_is_left(monkeypatch, backend):
    async def scenario(c, op):
        res = await send(c, "owner", env("owner", QUICK, {"items": [{"project_id": P, "hours": 3}]}))
        assert res["status"] == "synced", res
        row, = await lines(op, worker_id="owner")
        assert row["status"] == "APPROVED" and row["r190_self_approved"] is True
        # over 8 h for the day, not confirmed → waits for another person
        res = await send(c, "owner", env("owner", QUICK, {"items": [{"project_id": P2, "hours": 7}]}))
        assert res["status"] == "synced" and res["result"]["over_8_unconfirmed"] is True, res
        row, = await lines(op, worker_id="owner", project_id=P2)
        assert row["status"] == "Submitted" and not row.get("r190_self_approved")
        res = await send(c, "tech", env("tech", QUICK, {"items": [{"project_id": P, "hours": 2}]}))
        assert res["status"] == "synced", res
        row, = await lines(op, worker_id="tech")
        assert row["status"] == "Submitted" and row["smr_type"] == "Управление"
    go(monkeypatch, backend, scenario, auto_presence=True)


def test_a_stopped_attempt_of_the_owner_is_finished_by_the_next(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import labor_report_service as labor
        item = env("owner", QUICK, {"items": [{"project_id": P, "hours": 3}]})
        real = labor.approve_report_one

        async def crash(*_a, **_kw):
            raise RuntimeError("stopped before the approval")
        monkeypatch.setattr(labor, "approve_report_one", crash)
        assert (await send(c, "owner", item))["status"] == "retry"
        monkeypatch.setattr(labor, "approve_report_one", real)
        assert (await send(c, "owner", item))["status"] == "synced"
        row, = await lines(op, worker_id="owner")
        assert row["status"] == "APPROVED"
    go(monkeypatch, backend, scenario, auto_presence=True)


def test_over_8_and_a_paused_object_are_kept_with_a_mark(monkeypatch, backend):
    async def scenario(c, op):
        await op.projects.update_one({"id": P}, {"$set": {"status": "Paused", "pause": {"pause_date": TODAY}}})
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 10)]}))
        assert res["status"] == "synced" and res["result"]["over_8_unconfirmed"] and res["result"]["pause_reason_missing"], res
        row, = await lines(op, worker_id=W0)
        assert row["over_8_unconfirmed"] is True and "over_8_confirmed" not in row
        assert row["pause_reason_missing"] is True and row["project_paused"] is True
        res = await send(c, W1, env(W1, DAY, {"entries": [e(P, 10)], "over_8_confirmed": True, "pause_reason": "охрана"}))
        assert res["status"] == "synced", res
        row, = await lines(op, worker_id=W1)
        assert row["over_8_confirmed"] is True and "over_8_unconfirmed" not in row
        assert row["pause_reason"] == "охрана" and not row.get("pause_reason_missing")
    go(monkeypatch, backend, scenario)


def test_over_24_a_future_day_no_presence_and_bad_data_are_refused_with_a_reason(monkeypatch, backend):
    async def scenario(c, op):
        assert (await day_report(c, W0, [e(P, 8)])).status_code == 201
        rejected(await send(c, W0, env(W0, DAY, {"entries": [e(P, 17, activity=B)], "over_8_confirmed": True})),
                 "DAY_HOURS_LIMIT", "24 часа")
        rejected(await send(c, W0, env(W0, DAY, {"date": FUTURE, "entries": [e(P, 1, activity=B)]})),
                 "LABOR_FUTURE_DATE", "бъдеща дата")
        rejected(await send(c, W0, env(W0, DAY, {"entries": [e(P2, 1)]})), "PRESENCE_REQUIRED_ON_OBJECT")
        rejected(await send(c, W0, env(W0, DAY, {"entries": "x"})), "PAYLOAD_INVALID")
        rejected(await send(c, W0, env(W0, DAY, {"date": "2026-02-31", "entries": [e(P, 1)]})), "PAYLOAD_INVALID")
        assert len(await lines(op)) == 1
        # the phone sees the refusal and its reason again
        r = await c.get("/api/sync/receipts", headers=headers(W0), params={"device_id": DEVICE})
        assert {x["result"]["error_code"] for x in r.json() if x["status"] == "rejected"} >= {"DAY_HOURS_LIMIT"}
        await op.subscriptions.delete_many({"org_id": ORG})
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 1, activity=B)]}))
        assert res["status"] == "rejected" and res["result"]["http_status"] == 403, res
    go(monkeypatch, backend, scenario)


def test_a_report_synced_on_a_later_day_waits_for_the_office(monkeypatch, backend):
    """The solution of ``technician.daily_report``: sync_late → Owner / Admin decides."""
    async def scenario(c, op):
        at = datetime.fromisoformat(YESTERDAY + "T10:00:00+00:00")
        await op.attendance_entries.insert_one({"id": "att-y", "org_id": ORG, "user_id": W0, "project_id": P,
                                                "date": YESTERDAY, "status": "Present"})
        res = await send(c, "tech", env("tech", TEAM, {"project_id": P, "workers": [
            {"worker_id": W0, "hours": 10, "activity": A}]}, at=at))
        assert res["status"] == "late" and await lines(op) == [], res
        url = "/api/sync/late/%s/decide" % res["result"]["late_id"]
        body = {"decision": "confirm", "reason": "нямаше обхват"}
        r = await c.post(url, headers=dict(headers("tech"), **{"Idempotency-Key": "d0"}), json=body)
        assert r.status_code == 403 and await lines(op) == []
        r = await c.post(url, headers=dict(headers("owner"), **{"Idempotency-Key": "d1"}), json=body)
        assert r.status_code == 200, r.text
        row, = await lines(op)
        assert row["date"] == YESTERDAY and row["captured_at"] == at.isoformat() and row["status"] == "Submitted"
        assert row["filed_by"] == "tech" and row["late_confirmed_by"] == "owner" and row["over_8_unconfirmed"] is True
        r = await c.post(url, headers=dict(headers("owner"), **{"Idempotency-Key": "d1"}), json=body)
        assert r.status_code == 200 and len(await lines(op)) == 1
    go(monkeypatch, backend, scenario)


def test_offline_is_no_way_round_the_backdate_rule(monkeypatch, backend):
    async def scenario(c, op):
        entry = {"entries": [e(P, 4)], "date": YESTERDAY}
        rejected(await send(c, "tech", env("tech", DAY, entry)), "LABOR_BACKDATE_FORBIDDEN")
        res = await send(c, "tech", env("tech", DAY, dict(entry, late_request=True, reason="забравих")))
        assert res["status"] == "synced" and res["result"]["late_request"] is True, res
        row, = await lines(op)
        assert row["status"] == "LatePending" and row["late_reason"] == "забравих" and row["date"] == YESTERDAY
        rejected(await send(c, "acc", env("acc", DAY, entry)), "LABOR_BACKDATE_REASON_REQUIRED")
    go(monkeypatch, backend, scenario)


def test_the_same_activity_is_a_conflict_and_another_one_is_not(monkeypatch, backend):
    async def scenario(c, op):
        assert (await day_report(c, W0, [e(P, 4)])).status_code == 201
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 2)]}))
        assert res["status"] == "conflict" and res["result"]["kind"] == "already_recorded", res
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 2, activity=B)]}))
        assert res["status"] == "synced", res
        assert sorted(x["hours"] for x in await lines(op)) == [2, 4]
        rejected(await send(c, W0, env(W0, DAY, {"entries": [e(P, 1, activity="Х"), e(P, 1, activity="Х")]})),
                 "LABOR_LINE_EXISTS")
    go(monkeypatch, backend, scenario)


def test_a_day_in_the_payroll_is_a_conflict(monkeypatch, backend):
    async def scenario(c, op):
        await op.pay_runs.insert_one({"id": "pr", "org_id": ORG, "status": "paid", "period_start": YESTERDAY,
                                      "period_end": TODAY, "employee_rows": [{"employee_id": W0}]})
        res = await send(c, W0, env(W0, DAY, {"entries": [e(P, 2)]}))
        assert res["status"] == "conflict" and res["result"]["kind"] == "paid" and await lines(op) == [], res
    go(monkeypatch, backend, scenario)
