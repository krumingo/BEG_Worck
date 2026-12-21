"""
RC90 BOT-1 „Терен" — проверка по FLOW-013 / 014 / 019 / 037 на пакет WP-03 (бекенд), на ниво код.

Тества и не поправя. Канонът: FLOW-013/014/019/037, DECISIONS Р61(3), Р100, Р182, Р183, Р188,
Р189, Р190, Р200 (В1–В12), Р202, О3, и част В на MASTER_PLAN_90.

Сценарий, който пада заради грешка в програмата, е ``xfail(strict=True, reason="BOT1-NN")``:
пакетът е зелен днес, а когато поправката излезе, тестът минава (XPASS) и ``strict`` го
превръща в грешка — поправящият commit маха маркера. Записът на всяка грешка е в
``docs/qa/rc90/BOT-1.md``.

Същата рамка като ``test_lab_r96_rules.py`` / ``test_wp03_01_reports_presence.py``:
FastAPI с истинските рутери, httpx ASGI, истински JWT, ``mongomock_motor``; без истински mongod.
Измислени потребители: owner, admin, acc (Accountant), sm (SiteManager на P), sm2 (SiteManager
без обект), tech (Technician на P), drv (Driver), три работника W0/W1/W2.

    PYTHONPATH=. pytest tests/test_rc90_bot1_scenarios.py -q --noconftest -p no:cacheprovider
"""
import uuid

import pytest

import tests.test_lab_r96_rules as h
from tests.test_lab_r96_rules import A, ORG, P, P2, TODAY, W0, W1, W2, YESTERDAY, backend, headers, mark

__all__ = ["backend"]

FUTURE = "2999-01-01"
B = "Боядисване"


@pytest.fixture(autouse=True)
def _bot1_harness(monkeypatch):
    monkeypatch.setattr(h, "ROUTERS", h.ROUTERS + ("labor_reports", "all_reports"))
    monkeypatch.setitem(h.STAFF, "acc", "Accountant")
    monkeypatch.setitem(h.STAFF, "drv", "Driver")
    monkeypatch.setitem(h.STAFF, "sm2", "SiteManager")      # SiteManager, member of no object


def run(monkeypatch, backend, scenario, present=(W0, W1, W2), auto_presence=False):
    async def wrapped(c, op):
        if auto_presence:
            await op.feature_flags.insert_one({"org_id": ORG, "module_code": "report_auto_presence", "enabled": True})
        return await scenario(c, op)
    return h.run(monkeypatch, backend, wrapped, present=present)


def _rows(body):
    if isinstance(body, list):
        return body
    for key in ("rows", "items", "reports", "lines", "data"):
        if isinstance(body.get(key), list):
            return body[key]
    return next((v for v in body.values() if isinstance(v, list)), [])


def detail(r):
    d = r.json().get("detail")
    return d if isinstance(d, dict) else {"message": d}


def ikey():
    return {"Idempotency-Key": "bot1-" + uuid.uuid4().hex}


async def lines(op, **flt):
    return await op.employee_daily_reports.find(dict(flt), {"_id": 0}).to_list(None)


async def att(op, **flt):
    return await op.attendance_entries.find(dict(flt), {"_id": 0}).to_list(None)


async def events(op, action):
    return await op.audit_events.find({"action": action}, {"_id": 0}).to_list(None)


async def day_report(c, who, entries, **extra):
    return await c.post("/api/labor/day-report", headers=dict(headers(who), **ikey()),
                        json=dict({"entries": entries}, **extra))


async def team_report(c, workers, who="tech", project=P, activity=A, hours=8, **extra):
    return await c.post("/api/labor/team-report", headers=dict(headers(who), **ikey()), json=dict({
        "project_id": project, "activity": activity, "hours": hours, "workers": workers}, **extra))


async def legacy_tech(c, entries, who="tech", project=P, day=TODAY, **extra):
    """The old technician path (the one the existing ``TechnicianDashboard`` calls)."""
    return await c.post("/api/technician/daily-report", headers=headers(who), json=dict({
        "project_id": project, "date": day,
        "entries": [{"worker_id": wid, "worker_name": wid.upper(), "smr_type": A, "hours": hrs}
                    for wid, hrs in entries]}, **extra))


async def approve(c, line_id, who="owner"):
    return await c.post("/api/daily-reports/%s/approve" % line_id, headers=headers(who), json={})


# ══════════════════════════════════════════════════════════════════════════════════════════
# S1 — FLOW-013 / Р182: отчет на няколко обекта, „над 8 ч“
# ══════════════════════════════════════════════════════════════════════════════════════════
def test_s1_worker_6h_on_a_plus_3h_on_b_needs_the_over_8_confirmation(monkeypatch, backend):
    """Приемане WP-02/WP-03: 6 ч обект А + 3 ч обект Б → „над 8 ч“ → „Потвърждавам“ → два реда
    в „Проверка“ (Submitted), с печат self + over_8_confirmed."""
    async def scenario(c, op):
        body = [{"project_id": P, "activity": A, "hours": 6}, {"project_id": P2, "activity": B, "hours": 3}]
        r = await day_report(c, W0, body)
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert detail(r)["total_hours"] == 9
        assert await lines(op, worker_id=W0) == [] and await att(op, user_id=W0, project_id=P2) == []
        r = await day_report(c, W0, body, over_8_confirmed=True)
        assert r.status_code == 201, r.text
        got = sorted((x["project_id"], x["hours"], x["status"], x["source"], x["over_8_confirmed"])
                     for x in r.json()["lines"])
        assert got == [(P, 6, "Submitted", "self", True), (P2, 3, "Submitted", "self", True)]
        assert r.json()["total_hours"] == 9
    run(monkeypatch, backend, scenario, auto_presence=True)


def test_s1_two_separate_submissions_the_second_one_crosses_8_and_needs_confirmation(monkeypatch, backend):
    """Р182: „над 8 ч. за ДЕН“ — сборът е за деня, не за заявката."""
    async def scenario(c, op):
        first = await day_report(c, W0, [{"project_id": P, "activity": A, "hours": 6}])
        assert first.status_code == 201, first.text
        second = [{"project_id": P2, "activity": B, "hours": 3}]
        r = await day_report(c, W0, second)
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert detail(r)["total_hours"] == 9
        r = await day_report(c, W0, second, over_8_confirmed=True)
        assert r.status_code == 201 and r.json()["lines"][0]["over_8_confirmed"] is True, r.text
    run(monkeypatch, backend, scenario, auto_presence=True)


def test_s1_exactly_8_hours_needs_no_confirmation(monkeypatch, backend):
    async def scenario(c, op):
        r = await day_report(c, W0, [{"project_id": P, "activity": A, "hours": 5},
                                     {"project_id": P2, "activity": B, "hours": 3}])
        assert r.status_code == 201, r.text
        assert all(not x.get("over_8_confirmed") for x in r.json()["lines"])
    run(monkeypatch, backend, scenario, auto_presence=True)


def test_s1_side_activity_6_plus_2_equals_8_with_no_double_count(monkeypatch, backend):
    """FLOW-014 минимален тест: 6 ч основно + 2 ч странично = 8, без двойно броене; 8 + 2 = 10."""
    async def scenario(c, op):
        r = await day_report(c, W0, [
            {"project_id": P, "activity": A, "hours": 6},
            {"project_id": P, "activity": "Пренасяне на материал", "hours": 2, "side_activity": True,
             "side_activity_type": "логистика"}])
        assert r.status_code == 201 and r.json()["total_hours"] == 8, r.text
        assert [x["hours"] for x in r.json()["lines"] if x.get("side_activity")] == [2]
        again = await day_report(c, W1, [
            {"project_id": P, "activity": A, "hours": 8},
            {"project_id": P, "activity": "Почистване", "hours": 2, "side_activity": True,
             "side_activity_type": "почистване"}])
        assert again.status_code == 400 and detail(again)["error_code"] == "OVER_8_CONFIRM_REQUIRED", again.text
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-09 FLOW-014: странична дейност без вид/класификация се приема")
def test_s1_side_activity_needs_a_classification(monkeypatch, backend):
    """FLOW-014 §Странична работа: „Всяка странична дейност получава собствено време, място,
    причина и класификация“ — без вид (класификация) редът не се приема."""
    async def scenario(c, op):
        r = await day_report(c, W0, [{"project_id": P, "activity": "Пренасяне", "hours": 2,
                                      "side_activity": True}])
        assert r.status_code == 400, r.text
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-03 FLOW-013: 20 ч + 20 ч за един ден се приемат с потвърждение (няма горна граница за деня)")
def test_s1_the_day_can_never_exceed_24_hours_even_when_confirmed(monkeypatch, backend):
    """FLOW-013: „Системата събира общите часове и алармира при извънреден труд или конфликт“ —
    над 24 ч. в денонощието е невъзможно; потвърждението не го прави възможно."""
    async def scenario(c, op):
        r = await day_report(c, W0, [{"project_id": P, "activity": A, "hours": 20},
                                     {"project_id": P2, "activity": B, "hours": 20}], over_8_confirmed=True)
        assert r.status_code == 400, r.text
        assert await lines(op, worker_id=W0) == []
    run(monkeypatch, backend, scenario, auto_presence=True)


@pytest.mark.xfail(strict=True, reason="BOT1-01 FLOW-013 Р182/Р183: POST /technician/daily-report не иска „над 8 ч“ потвърждение (12 ч без въпрос)")
def test_s1_technician_old_endpoint_over_8_also_needs_confirmation(monkeypatch, backend):
    """Р183: техникът отчита хората си — „важат същите правила (над 8 ч. → потвърждение)“.
    Старият ``POST /technician/daily-report`` е пътят на съществуващия екран на техника."""
    async def scenario(c, op):
        r = await legacy_tech(c, [(W0, 12)])
        assert r.status_code == 400 and detail(r).get("error_code") == "OVER_8_CONFIRM_REQUIRED", r.text
        assert await lines(op, worker_id=W0) == []
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-08 FLOW-013 Р190(1): ⚡ Управление на Owner над 8 ч се записва като проверен без потвърждение")
def test_s1_owner_quick_management_over_8_needs_confirmation_too(monkeypatch, backend):
    """Р190(1): бърз отчет ⚡ — „над 8 ч. — потвърждение, Р182“; за Owner няма изключение за часовете."""
    async def scenario(c, op):
        r = await c.post("/api/labor/quick-management", headers=headers("owner"), json={
            "items": [{"project_id": P, "hours": 6}, {"project_id": P2, "hours": 5}]})
        assert r.status_code == 400 and detail(r).get("error_code") == "OVER_8_CONFIRM_REQUIRED", r.text
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_s1_driver_and_worker_roles_can_file_their_own_day_over_http(monkeypatch, backend):
    """FLOW-037: Работник и Шофьор отчитват дена си; ролята Driver трябва да стига до API-то."""
    async def scenario(c, op):
        await mark(op, "drv", "Present")
        r = await day_report(c, "drv", [{"project_id": P, "activity": "Доставка (курс)", "hours": 5}])
        assert r.status_code == 201, r.text
        assert r.json()["lines"][0]["source"] == "self"
        w = await day_report(c, W1, [{"project_id": P, "activity": A, "hours": 8}])
        assert w.status_code == 201, w.text
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-04 FLOW-013/014: отчет за 2999-01-01 се приема (/labor/day-report)")
def test_s1_future_date_is_refused_on_the_day_report(monkeypatch, backend):
    """FLOW-013/014: отчет е за свършена работа — ден в бъдещето не се приема от никоя роля."""
    async def scenario(c, op):
        r = await day_report(c, W0, [{"project_id": P, "activity": A, "hours": 4}], date="2999-01-01")
        assert r.status_code == 400, r.text
        assert await lines(op, worker_id=W0) == []
    run(monkeypatch, backend, scenario, auto_presence=True)


@pytest.mark.xfail(strict=True, reason="BOT1-04 FLOW-013/014: отчет за 2999-01-01 се приема (/technician/daily-report)")
def test_s1_future_date_is_refused_on_the_technician_endpoint(monkeypatch, backend):
    async def scenario(c, op):
        r = await legacy_tech(c, [(W0, 4)], day="2999-01-01")
        assert r.status_code == 400, r.text
        assert await lines(op, worker_id=W0) == [] and await att(op, user_id=W0) == []
    run(monkeypatch, backend, scenario, auto_presence=True)


# ══════════════════════════════════════════════════════════════════════════════════════════
# S2 — Р183: техникът отчита хората си, „отчетен от техник <име>“
# ══════════════════════════════════════════════════════════════════════════════════════════
def test_s2_technician_three_people_at_once_every_line_is_stamped(monkeypatch, backend):
    async def scenario(c, op):
        r = await team_report(c, [{"worker_id": W0}, {"worker_id": W1}, {"worker_id": W2}])
        assert r.status_code == 201, r.text
        assert len(r.json()["lines"]) == 3
        for x in r.json()["lines"]:
            assert (x["source"], x["filed_by"], x["filed_by_name"], x["filed_by_role"], x["status"]) == \
                ("technician_bulk", "tech", "tech Staff", "Technician", "Submitted"), x
        listed = await c.get("/api/all-reports", headers=headers("owner"),
                             params={"date_from": TODAY, "date_to": TODAY})
        assert listed.status_code == 200, listed.text
        rows = _rows(listed.json())
        assert len(rows) == 3 and all(row.get("filed_by_name") == "tech Staff" for row in rows), rows[:1]
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-10 FLOW-013 Р183: /daily-reports/reports-table (ReportsModulePage) не връща filed_by_name — няма „отчетен от техник“")
def test_s2_the_second_report_table_shows_who_filed_the_line_too(monkeypatch, backend):
    """``/daily-reports/reports-table`` е таблицата на „Отчети“ (ReportsModulePage): „отчетен от
    техник <име>“ (Р183) трябва да се вижда и там, не само в „Всички отчети“."""
    async def scenario(c, op):
        assert (await team_report(c, [{"worker_id": W0}, {"worker_id": W1}])).status_code == 201
        listed = await c.get("/api/daily-reports/reports-table", headers=headers("owner"),
                             params={"date_from": TODAY, "date_to": TODAY})
        assert listed.status_code == 200, listed.text
        rows = _rows(listed.json())
        assert len(rows) == 2 and all(row.get("filed_by_name") == "tech Staff" for row in rows), rows[:1]
    run(monkeypatch, backend, scenario)


def test_s2_technician_three_people_through_the_old_endpoint_is_stamped_too(monkeypatch, backend):
    """Екранът на техника днес вика ``/technician/daily-report`` — и тук всеки ред иска печат."""
    async def scenario(c, op):
        r = await legacy_tech(c, [(W0, 8), (W1, 8), (W2, 8)])
        assert r.status_code == 200, r.text
        rows = await lines(op)
        assert len(rows) == 3
        for x in rows:
            assert (x["filed_by"], x["filed_by_name"], x["source"]) == ("tech", "tech Staff", "technician"), x
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-05 FLOW-013 Р183: техник отчита несъществуващ човек; с В1 се създават и присъствие, и труд")
def test_s2_technician_cannot_file_for_a_person_that_does_not_exist(monkeypatch, backend):
    """FLOW-013: отчет се прави за човек, който е в системата; „хората, за които отговаря“ (Р183).
    С включен В1 несъществуващ ``worker_id`` не бива да създава присъствие и труд."""
    async def scenario(c, op):
        r = await team_report(c, [{"worker_id": "ghost-no-such-user"}])
        assert r.status_code in (400, 404), r.text
        assert await lines(op, worker_id="ghost-no-such-user") == []
        assert await att(op, user_id="ghost-no-such-user") == []
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_s2_worker_role_cannot_file_for_other_people(monkeypatch, backend):
    async def scenario(c, op):
        r = await team_report(c, [{"worker_id": W1}], who=W0)
        assert r.status_code == 403, r.text
        assert await lines(op) == []
    run(monkeypatch, backend, scenario)


def test_s2_technician_of_another_object_cannot_file_here(monkeypatch, backend):
    async def scenario(c, op):
        r = await team_report(c, [{"worker_id": W0}], project=P2)
        assert r.status_code == 403, r.text
    run(monkeypatch, backend, scenario)


def test_s2_same_person_twice_is_a_visible_conflict(monkeypatch, backend):
    """Р100: един ред = човек × ден × обект × дейност; вторият вход → „Вече има отчет“."""
    async def scenario(c, op):
        assert (await team_report(c, [{"worker_id": W0}])).status_code == 201
        r = await team_report(c, [{"worker_id": W0}])
        assert r.status_code == 409 and detail(r)["error_code"] == "LABOR_LINE_EXISTS", r.text
        r = await legacy_tech(c, [(W0, 2)])
        assert r.status_code in (400, 409), r.text
        assert len(await lines(op, worker_id=W0)) == 1
    run(monkeypatch, backend, scenario)


# ══════════════════════════════════════════════════════════════════════════════════════════
# S3 — Р61(3), В4: вчерашен отчет от техник = „Закъснял — чака офиса“, задна дата = отказ
# ══════════════════════════════════════════════════════════════════════════════════════════
def test_s3_technician_yesterday_is_late_pending_and_backdating_is_refused(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        # задна дата без да каже „закъснял“ → отказ, нищо не се записва
        for call in (lambda: team_report(c, [{"worker_id": W0}], date=YESTERDAY),
                     lambda: legacy_tech(c, [(W0, 8)], day=YESTERDAY)):
            r = await call()
            assert r.status_code == 400 and detail(r)["error_code"] == "LABOR_BACKDATE_FORBIDDEN", r.text
        assert await lines(op) == []
        # със „закъснял — чака офиса“ → ред LatePending, още не е отчет
        r = await team_report(c, [{"worker_id": W0}], date=YESTERDAY, late_request=True, reason="забравих")
        assert r.status_code == 201, r.text
        ln = r.json()["lines"][0]
        assert (ln["status"], ln["late_request"], ln["source"], ln["filed_by"]) == ("LatePending", True, "technician", "tech")
        assert await op.work_sessions.count_documents({}) == 0
        assert (await approve(c, ln["id"], "owner")).status_code == 400          # не е одобряем
        # офисът (Admin, Owner, Accountant) го потвърждава, а не техникът
        assert (await c.post("/api/labor/lines/%s/confirm-late" % ln["id"], headers=headers("tech"),
                             json={"reason": "x"})).status_code == 403
        assert (await c.post("/api/labor/lines/%s/confirm-late" % ln["id"], headers=headers("sm"),
                             json={"reason": "x"})).status_code == 403
        ok = await c.post("/api/labor/lines/%s/confirm-late" % ln["id"], headers=headers("acc"),
                          json={"reason": "потвърдено по телефона"})
        assert ok.status_code == 200 and ok.json()["status"] == "Submitted", ok.text
    run(monkeypatch, backend, scenario)


def test_s3_worker_for_himself_yesterday_is_the_same(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        body = [{"project_id": P, "activity": A, "hours": 8}]
        r = await day_report(c, W0, body, date=YESTERDAY)
        assert r.status_code == 400 and detail(r)["error_code"] == "LABOR_BACKDATE_FORBIDDEN", r.text
        r = await day_report(c, W0, body, date=YESTERDAY, late_request=True)
        assert r.status_code == 201 and r.json()["lines"][0]["status"] == "LatePending", r.text
    run(monkeypatch, backend, scenario)


def test_s3_a_technician_cannot_move_a_todays_line_to_yesterday_by_editing(monkeypatch, backend):
    """FLOW-014 §Backdated: техникът не може да създава отчет за минала дата — и не през поправка."""
    async def scenario(c, op):
        r = await team_report(c, [{"worker_id": W0}])
        lid = r.json()["lines"][0]["id"]
        put = await c.put("/api/daily-reports/%s" % lid, headers=headers("tech"), json={
            "report_date": YESTERDAY, "date": YESTERDAY, "day_status": "WORKING",
            "day_entries": [{"line_id": lid, "project_id": P, "work_description": A, "hours_worked": 8}]})
        assert put.status_code in (200, 400, 403), put.text
        row = (await lines(op, id=lid))[0]
        assert row["date"] == TODAY, row
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("who", ["admin", "owner", "acc"])
def test_s3_office_backdates_only_with_a_reason_and_an_audit_event(monkeypatch, backend, who):
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        body = [{"project_id": P, "activity": A, "hours": 8}]
        # офисът отчита за ДРУГ човек чрез team-report (Admin/Owner/Accountant са офис роли)
        no = await team_report(c, [{"worker_id": W0}], who=who, date=YESTERDAY)
        assert no.status_code == 400 and detail(no)["error_code"] == "LABOR_BACKDATE_REASON_REQUIRED", no.text
        ok = await team_report(c, [{"worker_id": W0}], who=who, date=YESTERDAY, reason="Пропуснат отчет")
        assert ok.status_code == 201, ok.text
        ln = ok.json()["lines"][0]
        assert (ln["backdated"], ln["backdate_reason"], ln["status"]) == (True, "Пропуснат отчет", "Submitted")
        assert len(await events(op, "labor_line.backdated")) == 1
        assert body
    run(monkeypatch, backend, scenario)


def test_s3_site_manager_is_not_the_office_and_does_not_backdate(monkeypatch, backend):
    """В4: назад във времето само офисът (Admin / Owner / Accountant) — не SiteManager."""
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        r = await team_report(c, [{"worker_id": W0}], who="sm", date=YESTERDAY, reason="забравих")
        assert r.status_code == 400 and detail(r)["error_code"] == "LABOR_BACKDATE_FORBIDDEN", r.text
        assert await lines(op) == []
    run(monkeypatch, backend, scenario)


def test_s3_late_line_confirmation_checks_presence_flag_off(monkeypatch, backend):
    """Потвърждаването на „Закъснял“ минава през присъствието (FLOW-013): без присъствие и без В1 → отказ."""
    async def scenario(c, op):
        r = await team_report(c, [{"worker_id": W0}], date=YESTERDAY, late_request=True)
        assert r.status_code == 201, r.text
        lid = r.json()["lines"][0]["id"]
        ok = await c.post("/api/labor/lines/%s/confirm-late" % lid, headers=headers("owner"), json={"reason": "да"})
        assert ok.status_code == 400 and detail(ok)["error_code"] == "PRESENCE_REQUIRED_ON_OBJECT", ok.text
    run(monkeypatch, backend, scenario, present=())


# ══════════════════════════════════════════════════════════════════════════════════════════
# S4 — В1 / Р200: флагът ``report_auto_presence``
# ══════════════════════════════════════════════════════════════════════════════════════════
def test_s4_flag_on_presence_is_created_on_the_same_object_only(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", project=P2)
        r = await team_report(c, [{"worker_id": W0}], hours=4)
        assert r.status_code == 201, r.text
        rows = sorted((x["project_id"], x.get("source") or "") for x in await att(op, user_id=W0))
        assert rows == [(P, "report"), (P2, "")], rows
        assert [x["status"] for x in await att(op, user_id=W0, project_id=P)] == ["Present"]
        assert len(await events(op, "attendance.auto_from_report")) == 1
        # същият отчет втори път — няма нов запис за присъствие
        await team_report(c, [{"worker_id": W0}], activity=B, hours=2)
        assert len(await att(op, user_id=W0, project_id=P)) == 1
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_s4_flag_off_nothing_is_created(monkeypatch, backend):
    async def scenario(c, op):
        r = await team_report(c, [{"worker_id": W0}])
        assert r.status_code == 400 and detail(r)["error_code"] == "PRESENCE_REQUIRED_ON_OBJECT", r.text
        # присъствие само на ДРУГ обект не важи за този
        await mark(op, W0, "Present", project=P2)
        r = await team_report(c, [{"worker_id": W0}])
        assert r.status_code == 400 and detail(r)["error_code"] == "PRESENCE_REQUIRED_ON_OBJECT", r.text
        assert [x["project_id"] for x in await att(op, user_id=W0)] == [P2]
        assert await lines(op) == []
        for who in (W0,):                                 # и за собствения отчет на работника
            r = await day_report(c, who, [{"project_id": P, "activity": A, "hours": 4}])
            assert r.status_code == 400, r.text
    run(monkeypatch, backend, scenario, present=())


def test_s4_flag_explicitly_disabled_is_the_same_as_off(monkeypatch, backend):
    async def scenario(c, op):
        await op.feature_flags.insert_one({"org_id": ORG, "module_code": "report_auto_presence", "enabled": False})
        r = await team_report(c, [{"worker_id": W0}])
        assert r.status_code == 400, r.text
        assert await att(op) == []
    run(monkeypatch, backend, scenario, present=())


@pytest.mark.parametrize("status", ["SickLeave", "Vacation", "Unexcused"])
def test_s4_flag_on_an_absent_person_is_still_refused(monkeypatch, backend, status):
    async def scenario(c, op):
        await mark(op, W0, status, project=P2)
        r = await team_report(c, [{"worker_id": W0}])
        assert r.status_code == 400, r.text
        assert [x["project_id"] for x in await att(op, user_id=W0)] == [P2]
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_s4_flag_on_a_failed_request_leaves_no_presence_behind(monkeypatch, backend):
    """Всичко или нищо: ако втората част на заявката падне („Вече има отчет“), първата не оставя
    присъствие на обекта си."""
    async def scenario(c, op):
        assert (await day_report(c, W0, [{"project_id": P2, "activity": B, "hours": 2}])).status_code == 201
        r = await day_report(c, W0, [{"project_id": P, "activity": A, "hours": 3},
                                     {"project_id": P2, "activity": B, "hours": 2}])
        assert r.status_code == 409, r.text
        assert [x["project_id"] for x in await att(op, user_id=W0)] == [P2]
        assert [x["project_id"] for x in await lines(op, worker_id=W0)] == [P2]
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_s4_flag_on_is_tenant_scoped(monkeypatch, backend):
    """Флагът на ДРУГА фирма не включва В1 за тази (D-tenant)."""
    async def scenario(c, op):
        await op.feature_flags.insert_one({"org_id": "OTHER-ORG", "module_code": "report_auto_presence", "enabled": True})
        r = await team_report(c, [{"worker_id": W0}])
        assert r.status_code == 400, r.text
    run(monkeypatch, backend, scenario, present=())


# ══════════════════════════════════════════════════════════════════════════════════════════
# S5 — четири очи и изключението на Р190
# ══════════════════════════════════════════════════════════════════════════════════════════
def test_s5_author_cannot_approve_own_line_filed_for_somebody_else(monkeypatch, backend):
    """Р100: одобрява друг човек. Техникът/ръководителят, подал реда, и работникът не го одобряват."""
    async def scenario(c, op):
        lid = (await team_report(c, [{"worker_id": W0}], who="sm")).json()["lines"][0]["id"]
        own = await approve(c, lid, "sm")
        assert own.status_code == 403 and detail(own)["error_code"] == "FOUR_EYES", own.text
        tech_line = (await team_report(c, [{"worker_id": W1}], who="tech")).json()["lines"][0]["id"]
        assert (await approve(c, tech_line, "tech")).status_code == 403
        assert (await approve(c, tech_line, W1)).status_code == 403              # нито работникът
        assert (await approve(c, tech_line, "admin")).status_code == 200
        assert (await approve(c, lid, "owner")).status_code == 200
    run(monkeypatch, backend, scenario)


def test_s5_owner_own_ordinary_report_is_still_four_eyes_everywhere(monkeypatch, backend):
    """Изключението е само за ⚡ Управление: обикновеният отчет на Owner не се самоодобрява — нито
    единично, нито групово, нито за целия ден."""
    async def scenario(c, op):
        r = await day_report(c, "owner", [{"project_id": P, "activity": A, "hours": 2},
                                          {"project_id": P2, "activity": "Управление", "hours": 1}])
        assert r.status_code == 201, r.text
        ids = [x["id"] for x in r.json()["lines"]]
        assert (await approve(c, ids[0], "owner")).status_code == 403
        day = await c.post("/api/daily-reports/%s/approve" % ids[0], headers=headers("owner"), json={"scope": "day"})
        assert day.status_code == 403, day.text
        bulk = await c.post("/api/daily-reports/bulk-approve", headers=headers("owner"), json={"report_ids": ids})
        assert bulk.status_code == 200 and bulk.json()["succeeded"] == [], bulk.text
        assert all(x["status"] == "Submitted" for x in await lines(op, worker_id="owner"))
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_s5_owner_quick_management_is_saved_as_checked_with_audit(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.post("/api/labor/quick-management", headers=headers("owner"), json={
            "items": [{"project_id": P, "hours": 4}, {"project_id": P2, "hours": 3}]})
        assert r.status_code == 201, r.text
        for x in r.json()["lines"]:
            assert (x["status"], x["source"], x["approved_by"], x["r190_self_approved"], x["review_required"]) == \
                ("APPROVED", "quick_mgmt", "owner", True, False), x
        assert len(await events(op, "labor_line.approved")) == 2
        assert await op.work_sessions.count_documents({"worker_id": "owner"}) == 2
        assert (await approve(c, r.json()["lines"][0]["id"], "admin")).status_code == 400   # вече е одобрен
        # одобреният ред е заключен
        put = await c.put("/api/daily-reports/%s" % r.json()["lines"][0]["id"], headers=headers("admin"), json={
            "day_status": "WORKING", "day_entries": [{"line_id": r.json()["lines"][0]["id"], "project_id": P,
                                                      "work_description": "Управление", "hours_worked": 1}]})
        assert put.status_code == 400, put.text
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


@pytest.mark.parametrize("who", ["admin", "acc", "sm", "tech"])
def test_s5_quick_management_of_anyone_else_is_a_normal_review_with_four_eyes(monkeypatch, backend, who):
    """Управител = Owner (Р57). Изключението не е за Admin / SiteManager / Technician."""
    async def scenario(c, op):
        r = await c.post("/api/labor/quick-management", headers=headers(who), json={
            "items": [{"project_id": P, "hours": 4}]})
        assert r.status_code == 201, r.text
        ln = r.json()["lines"][0]
        assert ln["status"] == "Submitted" and not ln.get("r190_self_approved"), ln
        assert (await approve(c, ln["id"], who)).status_code in (403,), "own ⚡ must stay four-eyes"
        other = "owner"
        assert (await approve(c, ln["id"], other)).status_code == 200
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_s5_owner_quick_management_cannot_be_used_to_file_for_somebody_else(monkeypatch, backend):
    """⚡ е „за себе си“: ``worker_id`` винаги е Owner; не може да се подаде чужд."""
    async def scenario(c, op):
        r = await c.post("/api/labor/quick-management", headers=headers("owner"), json={
            "items": [{"project_id": P, "hours": 4, "worker_id": W0}]})
        assert r.status_code == 201, r.text
        assert [x["worker_id"] for x in r.json()["lines"]] == ["owner"]
        assert await lines(op, worker_id=W0) == []
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


@pytest.mark.xfail(strict=True, reason="BOT1-06 FLOW-002/037: SiteManager без обекта одобрява редове на обекта (одобряването проверява само ролята)")
def test_s5_site_manager_without_the_object_cannot_approve_its_lines(monkeypatch, backend):
    """FLOW-002 / FLOW-037: правата са по обект. SiteManager без обекта P не одобрява редове на P."""
    async def scenario(c, op):
        lid = (await team_report(c, [{"worker_id": W0}])).json()["lines"][0]["id"]
        r = await approve(c, lid, "sm2")
        assert r.status_code == 403, r.text
    run(monkeypatch, backend, scenario)


# ══════════════════════════════════════════════════════════════════════════════════════════
# S6 — О3: преместване на ред на друг обект → ново одобрение
# ══════════════════════════════════════════════════════════════════════════════════════════
def test_s6_moving_an_approved_line_resets_the_approval(monkeypatch, backend):
    async def scenario(c, op):
        lid = (await team_report(c, [{"worker_id": W0}], who="admin")).json()["lines"][0]["id"]
        assert (await approve(c, lid, "owner")).status_code == 200
        assert await op.work_sessions.count_documents({"approved_report_id": lid, "is_flagged": False}) == 1
        r = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("admin"),
                         json={"project_id": P2, "reason": "грешен обект"})
        assert r.status_code == 400, r.text                                    # няма присъствие на P2
        await mark(op, W0, "Present", project=P2)
        r = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("admin"),
                         json={"project_id": P2, "reason": "грешен обект"})
        assert r.status_code == 200, r.text
        b = r.json()
        assert (b["project_id"], b["status"], b["approved_by"]) == (P2, "Submitted", None)
        assert b["payroll_ready"] is False
        ws = await op.work_sessions.find_one({"approved_report_id": lid}, {"_id": 0})
        assert ws["is_flagged"] is True
        assert len(await events(op, "labor_line.moved")) == 1
        again = await approve(c, lid, "owner")
        assert again.status_code == 200 and again.json()["project_id"] == P2, again.text
        fresh = await op.work_sessions.find({"approved_report_id": lid, "is_flagged": False}).to_list(None)
        assert len(fresh) == 1 and fresh[0]["site_id"] == P2
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-02 FLOW-013 Р100/О3: променилият (преместилият) реда го одобрява сам — move_line не го вписва в correctors")
def test_s6_the_one_who_moved_the_line_cannot_approve_it_again(monkeypatch, backend):
    """Р100 четири очи + О3 „ново одобрение“: променилият реда (прехвърлил го на друг обект) не
    го одобрява сам — както авторът и поправящият (``correctors``)."""
    async def scenario(c, op):
        lid = (await team_report(c, [{"worker_id": W0}], who="tech")).json()["lines"][0]["id"]
        await mark(op, W0, "Present", project=P2)
        mv = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("admin"),
                          json={"project_id": P2, "reason": "грешен обект"})
        assert mv.status_code == 200, mv.text
        own = await approve(c, lid, "admin")
        assert own.status_code == 403 and detail(own)["error_code"] == "FOUR_EYES", own.text
        assert (await approve(c, lid, "owner")).status_code == 200
    run(monkeypatch, backend, scenario)


def test_s6_a_submitted_line_moved_goes_back_for_a_new_approval(monkeypatch, backend):
    async def scenario(c, op):
        lid = (await team_report(c, [{"worker_id": W0}], who="tech")).json()["lines"][0]["id"]
        await mark(op, W0, "Present", project=P2)
        mv = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("owner"),
                          json={"project_id": P2, "reason": "грешен обект"})
        assert mv.status_code == 200 and mv.json()["status"] == "Submitted", mv.text
        assert mv.json()["move_history"][0]["from_project_id"] == P
    run(monkeypatch, backend, scenario)


def test_s6_move_is_refused_for_a_taken_slot_a_paid_line_and_a_technician(monkeypatch, backend):
    async def scenario(c, op):
        a = (await team_report(c, [{"worker_id": W0}], who="admin")).json()["lines"][0]["id"]
        await mark(op, W0, "Present", project=P2)
        assert (await team_report(c, [{"worker_id": W0}], project=P2, who="admin",
                                  over_8_confirmed=True)).status_code == 201
        busy = await c.post("/api/labor/lines/%s/move" % a, headers=headers("admin"),
                            json={"project_id": P2, "reason": "x"})
        assert busy.status_code == 409 and detail(busy)["error_code"] == "LABOR_LINE_EXISTS", busy.text
        assert (await c.post("/api/labor/lines/%s/move" % a, headers=headers("tech"),
                             json={"project_id": P2, "reason": "x"})).status_code == 403
        assert (await c.post("/api/labor/lines/%s/move" % a, headers=headers(W0),
                             json={"project_id": P2, "reason": "x"})).status_code == 403
        await op.employee_daily_reports.update_one({"id": a}, {"$set": {"payroll_status": "paid"}})
        paid = await c.post("/api/labor/lines/%s/move" % a, headers=headers("owner"),
                            json={"project_id": P, "activity": "Друга", "reason": "x"})
        assert paid.status_code == 409 and detail(paid)["error_code"] == "LABOR_LINE_PAID", paid.text
    run(monkeypatch, backend, scenario)


@pytest.mark.xfail(strict=True, reason="BOT1-07 FLOW-013 О3: SiteManager мести ред от обект, на който не е член (move_line не проверява изходния обект)")
def test_s6_site_manager_cannot_pull_in_a_line_from_an_object_he_has_no_access_to(monkeypatch, backend):
    """FLOW-002 / О3: „местят Админ/офис и одобряващият“ — одобряващият на ОБЕКТА. SiteManager
    (член само на P) не бива да издърпва ред от P2, на който не е член."""
    async def scenario(c, op):
        await mark(op, W0, "Present", project=P2)
        lid = (await team_report(c, [{"worker_id": W0}], project=P2, who="admin")).json()["lines"][0]["id"]
        r = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("sm"),
                         json={"project_id": P, "reason": "мой е"})
        assert r.status_code == 403, r.text
        assert (await lines(op, id=lid))[0]["project_id"] == P2
    run(monkeypatch, backend, scenario, present=(W0,), auto_presence=False)


# ══════════════════════════════════════════════════════════════════════════════════════════
# S7 — FLOW-014 / 013: пътищата през които се пише труд (адаптерите) пазят същите правила
# ══════════════════════════════════════════════════════════════════════════════════════════
def test_s7_every_old_path_keeps_presence_and_the_one_line_rule(monkeypatch, backend):
    async def scenario(c, op):
        r = await h.daily_report(c, who="admin")
        assert r.status_code == 201, r.text
        for name, path in h.SECOND_PATHS.items():
            res = await path(c)
            assert res.status_code >= 400, (name, res.status_code)
        assert len(await lines(op, worker_id=W0)) == 1
    run(monkeypatch, backend, scenario)


def test_s7_late_request_line_does_not_count_for_the_day_hours_of_the_approved_work(monkeypatch, backend):
    """„Закъснял“ ред е заявка, не труд: не прави work_session, не вдига бюджета, не влиза в календара."""
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        r = await team_report(c, [{"worker_id": W0}], date=YESTERDAY, late_request=True)
        assert r.status_code == 201
        assert await op.work_sessions.count_documents({}) == 0
        assert await op.worker_calendar.count_documents({}) == 0
    run(monkeypatch, backend, scenario)
