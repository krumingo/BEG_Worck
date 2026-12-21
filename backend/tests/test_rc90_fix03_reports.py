"""
RC90 fix-03 — поправките на BOT-1 в отчетите, отвъд сценариите на бота (``test_rc90_bot1_*``).

Същата рамка: истинските рутери, httpx ASGI, ``mongomock_motor``; измислени потребители.

    PYTHONPATH=. pytest tests/test_rc90_fix03_reports.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.test_lab_r96_rules import A, P, P2, TODAY, W0, W1, W2, YESTERDAY, backend, headers, mark
from tests.test_rc90_bot1_scenarios import _bot1_harness, approve, day_report, detail, legacy_tech, lines, run

__all__ = ["backend", "_bot1_harness", "pytest", "W2", "YESTERDAY", "approve", "mark"]


def e(project, hours, activity=A, **extra):
    return dict({"project_id": project, "activity": activity, "hours": hours}, **extra)


# ═══════════════════════════════════════════════ BOT1-01 — „над 8 ч" на стария път
def test_01_old_technician_path_confirmed_is_stamped_and_the_day_is_summed_over_objects(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", P2)
        assert (await day_report(c, W0, [e(P2, 5)])).status_code == 201
        r = await legacy_tech(c, [(W0, 4)])
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert detail(r)["total_hours"] == 9 and not await lines(op, project_id=P)
        r = await legacy_tech(c, [(W0, 4), (W1, 8)], over_8_confirmed=True)
        assert r.status_code == 200, r.text
        got = {d["worker_id"]: d for d in await lines(op, project_id=P)}
        assert got[W0]["over_8_confirmed"] is True and "over_8_confirmed" not in got[W1]
    run(monkeypatch, backend, scenario)


def test_01_editing_the_hours_of_a_draft_asks_too(monkeypatch, backend):
    async def scenario(c, op):
        rid = (await legacy_tech(c, [(W0, 8)])).json()["draft_report_ids"][0]

        async def put(**body):
            return await c.put("/api/technician/draft/" + rid, headers=headers("tech"), json=body)
        r = await put(hours=11)
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert (await lines(op, id=rid))[0]["hours"] == 8
        r = await put(hours=11, over_8_confirmed=True)
        assert r.status_code == 200 and r.json()["over_8_confirmed"] is True, r.text
        assert (await put(hours=10)).status_code == 200          # fewer hours: nothing to confirm
        assert (await put(notes="бележка")).status_code == 200
    run(monkeypatch, backend, scenario)


def test_01_an_offline_record_is_never_lost_but_is_marked_unconfirmed(monkeypatch, backend):
    async def scenario(c, op):
        from app.routes.technician import DailyReportSubmit, submit_daily_report_core
        from app.services import invoice_line_lock

        async def no_transaction(_tenant, fn):       # mongomock has none
            return await fn(None)
        monkeypatch.setattr(invoice_line_lock, "run_transaction", no_transaction)
        user = await op.users.find_one({"id": "tech"}, {"_id": 0})
        data = DailyReportSubmit(project_id=P, date=TODAY, entries=[{"worker_id": W0, "smr_type": A, "hours": 10}])
        await submit_daily_report_core(data, user, sync_stamp={"sync_local_id": "loc-1"})
        ln = (await lines(op, worker_id=W0))[0]
        assert ln["over_8_unconfirmed"] is True and "over_8_confirmed" not in ln
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════ BOT1-03 — денонощието има 24 часа
def test_03_the_limit_holds_on_every_path_and_for_edits(monkeypatch, backend):
    async def scenario(c, op):
        rid = (await legacy_tech(c, [(W0, 20)], over_8_confirmed=True)).json()["draft_report_ids"][0]
        for r in (
            await legacy_tech(c, [(W0, 5)], project=P2, who="admin", over_8_confirmed=True),
            await c.put("/api/technician/draft/" + rid, headers=headers("tech"),
                        json={"hours": 25, "over_8_confirmed": True}),
            await c.post("/api/daily-reports", headers=headers("admin"), json={
                "employee_id": W0, "report_date": TODAY, "day_status": "WORKING",
                "day_entries": [{"project_id": P2, "work_description": "Кофраж", "hours_worked": 5}]}),
            await c.post("/api/daily-reports/batch-save", headers=headers("admin"), json={
                "project_id": P, "report_date": TODAY,
                "entries": [{"employee_id": W0, "work_description": "Кофраж", "hours_worked": 5}]}),
        ):
            assert r.status_code == 400 and detail(r)["error_code"] == "DAY_HOURS_LIMIT", r.text
            assert detail(r)["total_hours"] == 25
        assert [d["hours"] for d in await lines(op, worker_id=W0)] == [20]
        r = await legacy_tech(c, [(W0, 4)], project=P2, who="admin", over_8_confirmed=True)
        assert r.status_code == 200, r.text                      # exactly 24
    run(monkeypatch, backend, scenario, auto_presence=True)


def test_03_moving_hours_between_lines_in_one_save_is_not_refused(monkeypatch, backend):
    """The day after the request counts, not the steps in between (20 → 4 and a new 16)."""
    async def scenario(c, op):
        rid = (await legacy_tech(c, [(W0, 20)], over_8_confirmed=True)).json()["draft_report_ids"][0]

        async def put(kept, new):
            return await c.put("/api/daily-reports/" + rid, headers=headers("admin"), json={"day_entries": [
                {"id": rid, "project_id": P, "work_description": A, "hours_worked": kept},
                {"project_id": P, "work_description": "Кофраж", "hours_worked": new}]})
        r = await put(9, 16)
        assert r.status_code == 400 and detail(r)["error_code"] == "DAY_HOURS_LIMIT", r.text
        assert [d["hours"] for d in await lines(op, worker_id=W0)] == [20]
        r = await put(4, 16)
        assert r.status_code == 200, r.text
        assert sorted(d["hours"] for d in await lines(op, worker_id=W0)) == [4, 16]
    run(monkeypatch, backend, scenario)


def test_03_old_format_day_counts_and_a_wrong_old_day_can_be_lowered(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_daily_reports.insert_one({
            "id": "old-1", "org_id": "org-old", "employee_id": W0, "report_date": TODAY, "approval_status": "DRAFT",
            "day_entries": [{"id": "x", "project_id": P2, "work_description": "Кофраж", "hours_worked": 23}]})
        org = (await op.users.find_one({"id": W0}))["org_id"]
        await op.employee_daily_reports.update_one({"id": "old-1"}, {"$set": {"org_id": org}})
        r = await legacy_tech(c, [(W0, 2)], over_8_confirmed=True)
        assert r.status_code == 400 and detail(r)["total_hours"] == 25, r.text
        await op.employee_daily_reports.insert_one({
            "id": "flat-1", "org_id": org, "worker_id": W1, "date": TODAY, "project_id": P, "smr_type": A,
            "hours": 30, "status": "Draft", "submitted_by": "tech", "created_by": "tech"})
        r = await c.put("/api/technician/draft/flat-1", headers=headers("tech"), json={"hours": 26})
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════ BOT1-04 — бъдещ ден
def test_04_future_day_is_refused_for_the_office_too_and_leaves_no_presence(monkeypatch, backend):
    async def scenario(c, op):
        for r in (
            await day_report(c, "owner", [e(P, 2)], date="2999-01-01", reason="план"),
            await day_report(c, W0, [e(P, 2)], date="2999-01-01", late_request=True),
            await c.post("/api/daily-reports", headers=headers("admin"), json={
                "employee_id": W0, "report_date": "2999-01-01", "day_status": "WORKING", "notes": "план",
                "day_entries": [{"project_id": P, "work_description": A, "hours_worked": 5}]}),
            await c.post("/api/work-reports/draft", headers=headers(W0), json={
                "project_id": P, "date": "2999-01-01"}),
        ):
            assert r.status_code == 400 and detail(r)["error_code"] == "LABOR_FUTURE_DATE", r.text
        assert await lines(op) == []
        assert await op.attendance_entries.count_documents({"date": "2999-01-01"}) == 0
    run(monkeypatch, backend, scenario, auto_presence=True)


def test_04_the_day_of_the_tenant_or_utc_is_today(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import labor_report_service as labor

        async def ranges(_actor):
            return "2026-12-20", "2026-12-21"               # 01:00 in Sofia, 23:00 UTC the day before
        monkeypatch.setattr(labor, "today_range", ranges)
        tech = {"id": "tech", "role": "Technician"}
        for day in ("2026-12-20", "2026-12-21"):
            assert await labor.check_backdate(tech, day, None) is None
        for day in ("2026-12-19", "2026-12-22"):
            with pytest.raises(Exception):
                await labor.check_backdate(tech, day, None)
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════ BOT1-05 — човек, който го няма
def test_05_one_unknown_person_stops_the_whole_request_on_every_path(monkeypatch, backend):
    async def scenario(c, op):
        await op.users.insert_one({"id": "other-org", "org_id": "ORG-OTHER", "role": "Worker", "is_active": True})
        org = (await op.users.find_one({"id": W0}))["org_id"]
        await op.employee_profiles.insert_one({"id": "ep-1", "org_id": org, "user_id": "only-profile"})
        for r in (
            await legacy_tech(c, [(W0, 4), ("ghost", 4)]),
            await legacy_tech(c, [("other-org", 4)]),
            await c.post("/api/daily-reports", headers=headers("admin"), json={
                "employee_id": "ghost", "report_date": TODAY, "day_status": "WORKING",
                "day_entries": [{"project_id": P, "work_description": A, "hours_worked": 5}]}),
        ):
            assert r.status_code == 404 and detail(r)["error_code"] == "WORKER_NOT_FOUND", r.text
        assert await lines(op) == []
        assert await op.attendance_entries.count_documents({"user_id": {"$in": ["ghost", "other-org"]}}) == 0
        assert (await legacy_tech(c, [("only-profile", 4)])).status_code == 200
    run(monkeypatch, backend, scenario, auto_presence=True)


# ═══════════════════════════════════════════════ BOT1-06 — SiteManager само на своя обект
def test_06_site_manager_reviews_only_his_objects_on_every_review_path(monkeypatch, backend):
    async def scenario(c, op):
        ids = (await legacy_tech(c, [(W0, 4), (W1, 4), (W2, 4)])).json()["draft_report_ids"]
        rej = {"reason": "грешни часове"}
        for path, body in (("approve", {}), ("approve", {"scope": "day"}), ("reject", rej),
                           ("reject", dict(rej, scope="day"))):
            r = await c.post("/api/daily-reports/%s/%s" % (ids[0], path), headers=headers("sm2"), json=body)
            assert r.status_code == 403 and detail(r)["error_code"] == "NOT_PROJECT_SITE_MANAGER", r.text
        for path in ("bulk-approve", "bulk-reject"):
            r = await c.post("/api/daily-reports/" + path, headers=headers("sm2"), json=dict(rej, report_ids=ids))
            assert r.json()["succeeded"] == [] and \
                {f["reason"] for f in r.json()["failed"]} == {"not_project_site_manager"}, r.text
        assert {d["status"] for d in await lines(op)} == {"Draft"}
        # the SiteManager of the object — by the team, or set on the project — reviews as before
        assert (await approve(c, ids[0], "sm")).status_code == 200
        await op.projects.update_one({"id": P}, {"$set": {"default_site_manager_id": "sm2"}})
        assert (await approve(c, ids[1], "sm2")).status_code == 200
        r = await c.post("/api/daily-reports/%s/reject" % ids[2], headers=headers("sm2"), json=rej)
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════ BOT1-07 — изходният обект
def test_07_site_manager_of_both_objects_moves_the_line(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", P2)
        rid = (await legacy_tech(c, [(W0, 4)])).json()["draft_report_ids"][0]
        body = {"project_id": P2, "reason": "грешен обект"}

        async def move():
            return await c.post("/api/labor/lines/%s/move" % rid, headers=headers("sm"), json=body)
        assert (await move()).status_code == 403                      # not in the team of P2
        await op.projects.update_one({"id": P2}, {"$set": {"default_site_manager_id": "sm"}})
        r = await move()
        assert r.status_code == 200 and (await lines(op, id=rid))[0]["project_id"] == P2, r.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════ BOT1-08 — ⚡ на собственика
def test_08_owner_quick_management_yesterday_with_a_reason_is_checked_at_once(monkeypatch, backend):
    async def scenario(c, op):
        async def quick(hours, **extra):
            return await c.post("/api/labor/quick-management", headers=headers("owner"), json=dict({
                "date": YESTERDAY, "items": [{"project_id": P, "hours": hours}]}, **extra))
        assert detail(await quick(3))["error_code"] == "LABOR_BACKDATE_REASON_REQUIRED"
        r = await quick(9, reason="пропуснат вчера")
        assert detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED" and await lines(op) == [], r.text
        r = await quick(9, reason="пропуснат вчера", over_8_confirmed=True)
        assert r.status_code == 201, r.text
        ln = r.json()["lines"][0]
        assert (ln["status"], ln["date"], ln["backdated"], ln["over_8_confirmed"]) == ("APPROVED", YESTERDAY, True, True)
        assert await op.audit_events.count_documents({"action": "labor_line.backdated"}) == 1
    run(monkeypatch, backend, scenario, auto_presence=True)


# ═══════════════════════════════════════════════ BOT1-09 — странична дейност без вид
def test_09_blank_side_activity_type_is_refused_and_a_real_one_is_kept(monkeypatch, backend):
    async def scenario(c, op):
        for kind in ("", "   ", None):
            r = await day_report(c, W0, [e(P, 2, side_activity=True, side_activity_type=kind)])
            assert r.status_code == 400 and detail(r)["error_code"] == "SIDE_ACTIVITY_TYPE_REQUIRED", r.text
        assert await lines(op) == []
        r = await day_report(c, W0, [e(P, 2, side_activity=True, side_activity_type=" помощ  на друг екип ")])
        assert r.status_code == 201 and r.json()["lines"][0]["side_activity_type"] == "помощ на друг екип", r.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════ BOT2-11 — старата заявка от телефона
def test_b2_11_old_request_route_has_the_rights_of_the_new_one_and_is_repeatable(monkeypatch, backend):
    async def scenario(c, op):
        from app.services.deliveries import requests as rq  # noqa: F401
        body = {"project_id": P, "urgent": True, "items": [{"item_name": "пирони", "qty": 2, "unit": "кг"}]}

        async def send(who="tech", project=P, **hdr):
            return await c.post("/api/technician/material-request", headers=dict(headers(who), **hdr),
                                json=dict(body, project_id=project))
        assert (await send(project=P2)).status_code == 403              # not in the team of P2
        assert await op.material_requests.count_documents({}) == 0
        key = {"Idempotency-Key": "bot2-11-key"}
        a, again, other = await send(**key), await send(**key), await send()
        assert a.status_code == 201 and a.json() == again.json(), a.text
        assert a.json()["status"] == "wait" and a.json()["request_number"] != other.json()["request_number"]
        docs = await op.material_requests.find({}, {"_id": 0}).to_list(None)
        assert len(docs) == 2 and {d["flow"] for d in docs} == {"wp05"} and docs[0]["source_channel"] == "phone"
    run(monkeypatch, backend, scenario)
