"""
RC90 fix-03b — Р203 (Крум 21.12.2026): присъствие и отчет на временно спрян обект се приемат за
ден от спирането нататък само с причина; офлайн запис не се губи.

    PYTHONPATH=. pytest tests/test_rc90_fix03b_paused.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.test_lab_r96_rules import A, ORG, P, P2, TODAY, W0, W1, YESTERDAY, backend, headers
from tests.test_rc90_bot1_scenarios import (_bot1_harness, day_report, detail, legacy_tech, lines, run,
                                            team_report)
from tests.test_rc90_fix03_reports import e
from tests.test_rc90_fix03b_old_forms import FORMS

__all__ = ["backend", "_bot1_harness"]
WHY = "охрана на обекта"


async def pause(op, day=TODAY, project=P, **pause_doc):
    await op.projects.update_one({"id": project}, {"$set": {
        "status": "Paused", "pause": {"pause_date": day, **pause_doc} if day or pause_doc else None}})


def refused(r):
    assert r.status_code == 422, r.text
    d = detail(r)
    assert d["error_code"] == "PROJECT_PAUSED_REASON_REQUIRED" and "временно спрян" in d["message"], d
    return d


def marked(row, why=WHY):
    assert row["project_paused"] is True and row["pause_reason"] == why, row
    assert row["paused_from"] == TODAY and not row.get("pause_reason_missing")


async def audits(op, action):
    return await op.audit_events.find({"action": action}, {"_id": 0}).to_list(None)


@pytest.mark.parametrize("form", list(FORMS))
def test_old_forms_need_a_reason_on_a_paused_object(monkeypatch, backend, form):
    async def scenario(c, op):
        await pause(op)
        d = refused(await FORMS[form](c, 4))
        assert d["paused_from"] == TODAY and d["paused_from_known"] is True
        assert "%s.%s.%s" % (TODAY[8:], TODAY[5:7], TODAY[:4]) in d["message"]
        assert await lines(op) == []
        r = await FORMS[form](c, 4, pause_reason=WHY)
        assert r.status_code in (200, 201), r.text
        row, = await lines(op, worker_id=W0)
        marked(row)
        ev, = await audits(op, "labor_line.on_paused_object")
        assert ev["reason"] == WHY and ev["entity_id"] == row["id"]
        assert row["status"] in ("Draft", "Submitted")               # the usual approval
    run(monkeypatch, backend, scenario)


def test_the_common_paths_and_the_technician_panel(monkeypatch, backend):
    async def scenario(c, op):
        await pause(op)
        refused(await day_report(c, W0, [e(P, 4)]))
        refused(await team_report(c, [{"worker_id": W0}], hours=4))
        refused(await legacy_tech(c, [(W0, 4)]))
        refused(await day_report(c, W0, [e(P, 4)], pause_reason="   "))
        assert await lines(op) == []
        assert (await day_report(c, W0, [e(P, 4)], pause_reason=WHY)).status_code == 201
        r = await legacy_tech(c, [(W1, 4)], pause_reason=WHY)
        assert r.status_code == 200, r.text
        for w in (W0, W1):
            marked((await lines(op, worker_id=w))[0])
        # more hours on a marked line: already explained
        rid = r.json()["draft_report_ids"][0]
        assert (await c.put("/api/technician/draft/" + rid, headers=headers("tech"), json={"hours": 5})).status_code == 200
        # the review list shows the mark
        r = await c.get("/api/daily-reports/reports-table", headers=headers("admin"))
        assert r.status_code == 200, r.text
        rows = r.json()["rows"]
        assert len(rows) == 2 and all(x["project_paused"] and x["pause_reason"] == WHY for x in rows), rows
    run(monkeypatch, backend, scenario)


def test_the_days_before_the_pause_and_the_other_statuses_are_unchanged(monkeypatch, backend):
    async def scenario(c, op):
        await pause(op, day="2999-01-01")                             # paused from a later day
        assert (await day_report(c, W0, [e(P, 4)])).status_code == 201
        await op.projects.update_one({"id": P}, {"$set": {"status": "Active"}})     # resumed
        assert (await day_report(c, W1, [e(P, 4)])).status_code == 201
        assert not any(x.get("project_paused") for x in await lines(op))
        assert await audits(op, "labor_line.on_paused_object") == []
    run(monkeypatch, backend, scenario)


def test_more_hours_on_an_older_line_of_a_paused_object_ask_for_the_reason(monkeypatch, backend):
    async def scenario(c, op):
        rid = (await legacy_tech(c, [(W0, 4)])).json()["draft_report_ids"][0]
        await pause(op)

        async def put(**body):
            return await c.put("/api/technician/draft/" + rid, headers=headers("tech"), json=body)
        assert (await put(hours=3)).status_code == 200                # fewer: nothing new there
        refused(await put(hours=6))
        assert (await put(hours=6, pause_reason=WHY)).status_code == 200
        marked((await lines(op, id=rid))[0])
    run(monkeypatch, backend, scenario)


def test_the_pause_day_from_the_history_or_from_today(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import paused_object
        from app.tenancy.data_access import TenantData
        tenant = TenantData.for_user(op, {"id": "admin", "org_id": ORG, "role": "Admin"})
        await pause(op, day=None)
        d = refused(await day_report(c, W0, [e(P, 4)]))
        assert d["paused_from_known"] is False and d["paused_from"] == TODAY
        await op.audit_events.insert_one({
            "tenant_id": ORG, "entity_type": "project", "entity_id": P, "sequence": 7,
            "occurred_at": "2026-05-04T22:30:00+00:00", "structured_diff": {"after": {"status": "Paused"}}})
        since = await paused_object.paused_since(tenant, ORG, P)
        assert (since["from"], since["known"]) == ("2026-05-05", True)     # the local day
        await pause(op, day=None, paused_at=YESTERDAY + "T09:00:00+00:00")
        assert (await paused_object.paused_since(tenant, ORG, P))["from"] == YESTERDAY
        assert await paused_object.paused_since(tenant, ORG, P2) is None
    run(monkeypatch, backend, scenario)


def test_an_offline_report_without_a_reason_is_kept_and_marked(monkeypatch, backend):
    async def scenario(c, op):
        from app.routes.technician import DailyReportSubmit, submit_daily_report_core
        from app.services import invoice_line_lock

        async def no_transaction(_tenant, fn):       # mongomock has none
            return await fn(None)
        monkeypatch.setattr(invoice_line_lock, "run_transaction", no_transaction)
        await pause(op)
        user = await op.users.find_one({"id": "tech"}, {"_id": 0})
        data = DailyReportSubmit(project_id=P, date=TODAY, entries=[{"worker_id": W0, "smr_type": A, "hours": 4}])
        await submit_daily_report_core(data, user, sync_stamp={"sync_local_id": "loc-1"})
        row, = await lines(op, worker_id=W0)
        assert row["project_paused"] is True and row["pause_reason_missing"] is True and "pause_reason" not in row
    run(monkeypatch, backend, scenario)


def test_the_automatic_presence_takes_the_reason_of_the_report(monkeypatch, backend):
    async def scenario(c, op):
        await pause(op)
        assert (await day_report(c, W0, [e(P, 4)], pause_reason=WHY)).status_code == 201
        assert (await legacy_tech(c, [(W1, 4)], pause_reason=WHY)).status_code == 200
        for w in (W0, W1):
            marked(await op.attendance_entries.find_one({"user_id": w, "project_id": P}, {"_id": 0}))
        assert len(await audits(op, "attendance.on_paused_object")) == 2
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_presence_needs_the_reason_too(monkeypatch, backend):
    async def scenario(c, op):
        await pause(op)

        async def roster(status="Present", **extra):
            return await c.post("/api/technician/site/%s/attendance" % P, headers=headers("tech"), json=dict({
                "date": TODAY, "workers": [{"worker_id": W0, "worker_name": "W0", "status": status}]}, **extra))
        refused(await roster())
        assert await op.attendance_entries.count_documents({}) == 0
        assert await op.site_daily_rosters.count_documents({}) == 0
        r = await roster(pause_reason=WHY)
        assert r.status_code in (200, 201), r.text
        marked(await op.attendance_entries.find_one({"user_id": W0}, {"_id": 0}))
        assert (await roster()).status_code in (200, 201)             # the same list again asks nothing
        assert len(await audits(op, "attendance.on_paused_object")) == 1

        from app.routes import attendance
        monkeypatch.setattr(attendance, "is_past_deadline", _no)
        monkeypatch.setattr(attendance, "auto_resolve_reminders", _no)
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as ex:
            await attendance.create_attendance_entry(ORG, TODAY, P, W1, "Present", "", "sm", "Web")
        assert ex.value.status_code == 422
        await attendance.create_attendance_entry(ORG, TODAY, P, W1, "SickLeave", "", "sm", "Web")   # not a presence
        off = await attendance.create_attendance_entry(ORG, TODAY, P, "w2-monthly", "Present", "", "w2-monthly",
                                                       "offline_sync", offline=True)
        assert off["project_paused"] is True and off["pause_reason_missing"] is True
    run(monkeypatch, backend, scenario, present=())


async def _no(*_a, **_k):
    return False


def test_a_move_to_and_from_a_paused_object(monkeypatch, backend):
    async def scenario(c, op):
        lid = (await day_report(c, W0, [e(P, 4)])).json()["lines"][0]["id"]
        await op.attendance_entries.update_one({"user_id": W0}, {"$set": {"project_id": P2}})
        await pause(op, project=P2)

        async def move(to, reason):
            return await c.post("/api/labor/lines/%s/move" % lid, headers=headers("admin"),
                                json={"project_id": to, "reason": reason})
        r = await move(P2, "грешен обект")
        assert r.status_code == 200, r.text
        marked((await lines(op, id=lid))[0], "грешен обект")
        await op.attendance_entries.update_one({"user_id": W0}, {"$set": {"project_id": P}})
        assert (await move(P, "връщам го")).status_code == 200
        assert not (await lines(op, id=lid))[0].get("project_paused")
    run(monkeypatch, backend, scenario)
