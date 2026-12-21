"""
RC90 fix-03b — старите форми за отчет: въпросът „над 8 ч." (Р182), присъствие само за човек от
фирмата (както BOT1-05).

Същата рамка: истинските рутери, httpx ASGI, ``mongomock_motor``; измислени потребители.

    PYTHONPATH=. pytest tests/test_rc90_fix03b_old_forms.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.test_lab_r96_rules import A, GRP_A, P, P2, TODAY, W0, W1, WT_A, YESTERDAY, backend, headers, mark
from tests.test_rc90_bot1_scenarios import _bot1_harness, day_report, detail, lines, run
from tests.test_rc90_fix03_reports import e

__all__ = ["backend", "_bot1_harness"]
B = "Кофраж"


async def office_form(c, hours, day=TODAY, notes=None, **extra):
    return await c.post("/api/daily-reports", headers=headers("admin"), json=dict({
        "employee_id": W0, "report_date": day, "day_status": "WORKING", "notes": notes,
        "day_entries": [{"project_id": P, "work_description": A, "hours_worked": hours}]}, **extra))


async def object_form(c, hours, day=TODAY, **extra):
    return await c.post("/api/daily-reports/batch-save", headers=headers("admin"), json=dict({
        "project_id": P, "report_date": day,
        "entries": [{"employee_id": W0, "work_description": A, "hours_worked": hours}]}, **extra))


async def my_day(c, hours, **extra):
    r = await c.post("/api/work-reports/draft", headers=headers(W0), json={"project_id": P, "date": TODAY})
    assert r.status_code in (200, 201), r.text
    return await c.put("/api/work-reports/" + r.json()["id"], headers=headers(W0), json=dict({
        "lines": [{"activity_name": A, "hours": hours}]}, **extra))


async def log_form(c, hours, day=TODAY, notes=None, **extra):
    return await c.post("/api/daily-logs", headers=headers("admin"), json=dict({
        "site_id": P, "date": day, "work_type_id": WT_A, "notes": notes,
        "entries": [{"user_id": W0, "hours": hours}]}, **extra))


async def group_form(c, hours, day=TODAY, notes=None, **extra):
    return await c.post("/api/smr-groups/%s/report" % GRP_A, headers=headers("admin"), json=dict({
        "mode": "per_line", "notes": notes,
        "line_reports": [{"worker_id": W0, "date": day, "smr_type": A, "hours": hours}]}, **extra))


FORMS = {"daily_reports": office_form, "batch_save": object_form, "my_day": my_day,
         "daily_logs": log_form, "smr_group": group_form}


@pytest.mark.parametrize("form", list(FORMS))
def test_a_day_over_8_h_over_all_objects_is_asked_then_stamped(monkeypatch, backend, form):
    async def scenario(c, op):
        await mark(op, W0, "Present", P2)
        assert (await day_report(c, W0, [e(P2, 5)])).status_code == 201
        r = await FORMS[form](c, 4)
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert detail(r)["total_hours"] == 9 and not await lines(op, project_id=P)
        r = await FORMS[form](c, 4, over_8_confirmed=True)
        assert r.status_code in (200, 201), r.text
        got = await lines(op, project_id=P)
        assert [(d["hours"], d["over_8_confirmed"]) for d in got] == [(4, True)]
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("form", list(FORMS))
def test_8_h_are_not_asked_and_not_stamped(monkeypatch, backend, form):
    async def scenario(c, op):
        r = await FORMS[form](c, 8)
        assert r.status_code in (200, 201), r.text
        got = await lines(op, project_id=P)
        assert [d["hours"] for d in got] == [8] and "over_8_confirmed" not in got[0]
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("form", ["daily_reports", "batch_save", "my_day", "daily_logs"])
def test_changing_the_hours_in_the_old_form_asks_too_and_stamps_the_same_line(monkeypatch, backend, form):
    async def scenario(c, op):
        first = (await FORMS[form](c, 7)).json()
        ln = (await lines(op, project_id=P))[0]

        async def change(hours, **extra):
            entry = {"id": ln["id"], "line_id": ln["id"], "employee_id": W0, "project_id": P,
                     "work_description": A, "hours_worked": hours}
            if form == "daily_reports":
                return await c.put("/api/daily-reports/" + first["id"], headers=headers("admin"),
                                   json=dict({"day_entries": [entry]}, **extra))
            if form == "batch_save":
                return await c.post("/api/daily-reports/batch-save", headers=headers("admin"), json=dict(
                    {"project_id": P, "report_date": TODAY, "entries": [entry]}, **extra))
            if form == "my_day":
                return await c.put("/api/work-reports/" + first["id"], headers=headers(W0), json=dict(
                    {"lines": [{"activity_name": A, "hours": hours}]}, **extra))
            return await c.patch("/api/daily-logs/" + first["id"], headers=headers("admin"), json=dict(
                {"entries": [{"user_id": W0, "hours": hours}]}, **extra))
        r = await change(10)
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert (await lines(op, id=ln["id"]))[0]["hours"] == 7
        r = await change(10, over_8_confirmed=True)
        assert r.status_code == 200, r.text
        now = await lines(op, project_id=P)
        assert [(d["id"], d["hours"], d["over_8_confirmed"]) for d in now] == [(ln["id"], 10, True)]
        assert (await change(9)).status_code == 200              # fewer hours: nothing to confirm
    run(monkeypatch, backend, scenario)


def test_one_person_over_8_h_stops_the_whole_object_form(monkeypatch, backend):
    async def scenario(c, op):
        body = {"project_id": P, "report_date": TODAY, "entries": [
            {"employee_id": W1, "work_description": A, "hours_worked": 8},
            {"employee_id": W0, "work_description": A, "hours_worked": 6},
            {"employee_id": W0, "work_description": B, "hours_worked": 3}]}
        r = await c.post("/api/daily-reports/batch-save", headers=headers("admin"), json=body)
        assert r.status_code == 400 and detail(r)["worker_id"] == W0 and detail(r)["total_hours"] == 9, r.text
        assert await lines(op) == []
        r = await c.post("/api/daily-reports/batch-save", headers=headers("admin"),
                         json=dict(body, over_8_confirmed=True))
        assert r.status_code == 200, r.text
        assert {(d["worker_id"], bool(d.get("over_8_confirmed"))) for d in await lines(op)} == {(W0, True), (W1, False)}
    run(monkeypatch, backend, scenario)


def test_an_old_format_day_is_asked_too(monkeypatch, backend):
    async def scenario(c, op):
        org = (await op.users.find_one({"id": W0}))["org_id"]
        await op.employee_daily_reports.insert_one({
            "id": "old-1", "org_id": org, "employee_id": W0, "report_date": TODAY, "approval_status": "DRAFT",
            "day_entries": [{"id": "x", "project_id": P, "work_description": A, "hours_worked": 7}]})

        async def put(**extra):
            return await c.put("/api/daily-reports/old-1", headers=headers("admin"), json=dict({"day_entries": [
                {"id": "x", "project_id": P, "work_description": A, "hours_worked": 9}]}, **extra))
        r = await put()
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        r = await put(over_8_confirmed=True)
        assert r.status_code == 200 and r.json()["over_8_confirmed"] is True and r.json()["total_hours"] == 9, r.text
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("form", ["daily_reports", "batch_save", "daily_logs", "smr_group"])
def test_confirming_does_not_replace_the_reason_for_a_past_day(monkeypatch, backend, form):
    async def scenario(c, op):
        await mark(op, W0, "Present", P, day=YESTERDAY)
        r = await FORMS[form](c, 9, day=YESTERDAY, over_8_confirmed=True)
        assert r.status_code == 400 and detail(r)["error_code"] == "LABOR_BACKDATE_REASON_REQUIRED", r.text
        assert await lines(op) == []
        if form == "batch_save":                                  # this form has no reason field
            return
        r = await FORMS[form](c, 9, day=YESTERDAY, notes="забравен отчет")
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        r = await FORMS[form](c, 9, day=YESTERDAY, notes="забравен отчет", over_8_confirmed=True)
        assert r.status_code in (200, 201), r.text
        ln = (await lines(op))[0]
        assert ln["over_8_confirmed"] is True and ln["backdated"] is True
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════ присъствие — само за човек от фирмата
def test_site_attendance_refuses_a_person_who_does_not_exist(monkeypatch, backend):
    async def scenario(c, op):
        async def save(*workers, who="tech"):
            return await c.post("/api/technician/site/%s/attendance" % P, headers=headers(who), json={"workers": [
                {"worker_id": w, "worker_name": n} for w, n in workers]})
        for who in ("tech", "admin"):
            r = await save((W0, "W0"), ("ghost", "Няма Такъв"), who=who)
            assert r.status_code == 404 and detail(r)["error_code"] == "WORKER_NOT_FOUND", r.text
            assert detail(r)["worker_id"] == "ghost" and "Няма Такъв" in detail(r)["message"]
        assert await op.attendance_entries.count_documents({"user_id": {"$in": [W0, "ghost"]}, "date": TODAY}) == 0
        assert await op.site_daily_rosters.count_documents({"project_id": P, "date": TODAY}) == 0
        assert (await save((W0, "W0"), (W1, "W1"))).status_code == 200
        assert await op.attendance_entries.count_documents({"project_id": P, "date": TODAY}) == 2
    run(monkeypatch, backend, scenario, present=())


def test_an_old_list_with_such_a_person_can_be_cleaned(monkeypatch, backend):
    """He was saved before the rule: the list without him is accepted, his entry is voided."""
    async def scenario(c, op):
        org = (await op.users.find_one({"id": W0}))["org_id"]
        await mark(op, "ghost", "Present")
        await op.site_daily_rosters.insert_one({"id": "r1", "org_id": org, "project_id": P, "date": TODAY,
                                                "workers": [{"worker_id": "ghost", "worker_name": "Няма Такъв"}]})
        r = await c.post("/api/technician/site/%s/attendance" % P, headers=headers("tech"), json={
            "workers": [{"worker_id": W0, "worker_name": "W0"}], "removal_reason": "няма такъв човек"})
        assert r.status_code == 200, r.text
        assert [w["worker_id"] for w in (await op.site_daily_rosters.find_one({"id": "r1"}))["workers"]] == [W0]
    run(monkeypatch, backend, scenario, present=())
