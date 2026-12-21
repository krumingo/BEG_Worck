"""
RC90 WP-03 — „Труд: отчети и присъствие" (MASTER_PLAN_90, 20.12.2026), backend.

Decisions under test: В1 (presence from the report, flag ``report_auto_presence``, THIS object
only), В4 (backdate: Admin / Owner / Accountant, reason + AuditEvent), Р61(3) („Закъснял — чака
офиса"; the technician never backdates), Р182/Р183 (over 8 h → confirm; the technician files
for his people, „отчетен от техник"), Р188(5) (driver hours split equally), Р190 (⚡
„Управление"; the Owner's own is saved as checked — the ONE four-eyes exception), О3 (move to
another object → presence there + new approval), FLOW-013 (12 day statuses; the technician's
site list: role + member + today), the ``technician.py:81`` fix, the deprecated old routes.

Same harness as ``test_lab_r96_rules.py`` (mongomock and, with ``W0_03_REAL_MONGO_URL``, a real
disposable MongoDB replica set). Staff added here: ``acc`` (Accountant), ``drv`` (Driver).

    PYTHONPATH=. pytest tests/test_wp03_01_reports_presence.py -q --noconftest -p no:cacheprovider
"""
import uuid

import pytest

import tests.test_lab_r96_rules as h
from tests.test_lab_r96_rules import A, ORG, P, P2, TODAY, W0, W1, YESTERDAY, backend, headers, mark

__all__ = ["backend"]

FUTURE = "2999-01-01"


@pytest.fixture(autouse=True)
def _wp03_harness(monkeypatch):
    monkeypatch.setattr(h, "ROUTERS", h.ROUTERS + ("labor_reports",))
    monkeypatch.setitem(h.STAFF, "acc", "Accountant")
    monkeypatch.setitem(h.STAFF, "drv", "Driver")


def run(monkeypatch, backend, scenario, present=(W0, W1, h.W2), auto_presence=False):
    async def wrapped(c, op):
        if auto_presence:
            await op.feature_flags.insert_one({"org_id": ORG, "module_code": "report_auto_presence", "enabled": True})
        return await scenario(c, op)
    return h.run(monkeypatch, backend, wrapped, present=present)


def detail(r):
    d = r.json().get("detail")
    return d if isinstance(d, dict) else {"message": d}


def ikey():
    return {"Idempotency-Key": "wp03-" + uuid.uuid4().hex}


async def lines(op, **flt):
    return await op.employee_daily_reports.find(dict(flt), {"_id": 0}).to_list(None)


async def att(op, **flt):
    return await op.attendance_entries.find(dict(flt), {"_id": 0}).to_list(None)


async def events(op, action):
    return await op.audit_events.find({"action": action}, {"_id": 0}).to_list(None)


async def tech_report(c, wid=W0, hours=8, day=TODAY, who="tech", project=P, **extra):
    return await c.post("/api/technician/daily-report", headers=headers(who), json=dict({
        "project_id": project, "date": day,
        "entries": [{"worker_id": wid, "worker_name": wid.upper(), "smr_type": A, "hours": hours}]}, **extra))


async def approve(c, line_id, who="owner"):
    return await c.post("/api/daily-reports/%s/approve" % line_id, headers=headers(who), json={})


# ═══════════════════════════════════════════════════════════════════ В1 — presence from the report
def test_v1_flag_on_report_without_presence_creates_it_on_this_object(monkeypatch, backend):
    """Acceptance (MASTER_PLAN_90 WP-03): technician reports W0 who has no presence → the
    presence is created by the report: ``source=report``, on P only, with its AuditEvent."""
    async def scenario(c, op):
        r = await tech_report(c)
        assert r.status_code == 200, r.text
        rows = await att(op, user_id=W0)
        assert [(x["project_id"], x["status"], x["source"], x["auto_from_report"]) for x in rows] == \
            [(P, "Present", "report", True)]
        assert len(await events(op, "attendance.auto_from_report")) == 1
        ln = (await lines(op, worker_id=W0))[0]
        assert (ln["source"], ln["filed_by"], ln["filed_by_role"]) == ("technician", "tech", "Technician")
    run(monkeypatch, backend, scenario, present=(W1,), auto_presence=True)


def test_v1_flag_off_report_without_presence_is_still_refused(monkeypatch, backend):
    async def scenario(c, op):
        r = await tech_report(c)
        assert r.status_code == 400 and detail(r)["error_code"] == "PRESENCE_REQUIRED_ON_OBJECT", r.text
        assert await lines(op, worker_id=W0) == [] and await att(op, user_id=W0) == []
    run(monkeypatch, backend, scenario, present=(W1,))


def test_v1_same_object_only_presence_elsewhere_never_counts_and_is_not_touched(monkeypatch, backend):
    """FLOW-013 §Забрана / Р166: presence on P2 does not count for P; with В1 ON the report on P
    creates P's own entry, P2's entry stays as it was (4 h + 4 h = two entries)."""
    async def scenario(c, op):
        await mark(op, W0, "Present", project=P2)
        r = await tech_report(c, hours=4)
        assert r.status_code == 200, r.text
        rows = sorted((x["project_id"], x.get("source") or "") for x in await att(op, user_id=W0))
        assert rows == [(P, "report"), (P2, "")]
    run(monkeypatch, backend, scenario, present=(W1,), auto_presence=True)


@pytest.mark.parametrize("status", ["SickLeave", "Vacation", "Unexcused"])
def test_v1_absent_that_day_is_refused_even_with_the_flag(monkeypatch, backend, status):
    async def scenario(c, op):
        await mark(op, W0, status, project=P2)
        r = await tech_report(c)
        assert r.status_code == 400, r.text
        assert await lines(op, worker_id=W0) == []
        assert [x["project_id"] for x in await att(op, user_id=W0)] == [P2]
    run(monkeypatch, backend, scenario, present=(W1,), auto_presence=True)


def test_v1_every_path_creates_the_presence_daily_reports_form(monkeypatch, backend):
    """The office form (``POST /daily-reports``) goes through the same service: with В1 ON the
    presence is written with the lines."""
    async def scenario(c, op):
        r = await h.daily_report(c, who="admin")
        assert r.status_code == 201, r.text
        assert [(x["project_id"], x["source"]) for x in await att(op, user_id=W0)] == [(P, "report")]
        assert (await lines(op, worker_id=W0))[0]["source"] == "owner"
    run(monkeypatch, backend, scenario, present=(W1,), auto_presence=True)


# ═══════════════════════════════════════════════════════════════════ Р61(3) — late request
def test_r61_technician_yesterday_is_refused_but_may_be_sent_as_late(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        r = await tech_report(c, day=YESTERDAY)
        assert r.status_code == 400 and detail(r)["error_code"] == "LABOR_BACKDATE_FORBIDDEN", r.text
        assert detail(r)["late_request_allowed"] is True
        assert await lines(op) == []
        r = await tech_report(c, day=YESTERDAY, late_request=True, general_notes="забравих")
        assert r.status_code == 200 and r.json()["late_request"] is True, r.text
        ln = (await lines(op, worker_id=W0))[0]
        assert (ln["status"], ln["late_request"], ln["late_reason"]) == ("LatePending", True, "забравих")
        assert await op.work_reports.count_documents({}) == 0          # no side effects yet
        assert len(await events(op, "labor_line.late_requested")) == 1
        a = await approve(c, ln["id"])                                 # not a report yet
        assert a.status_code == 400 and "Закъснял" in a.text, a.text
    run(monkeypatch, backend, scenario)


def test_r61_office_confirms_then_another_person_approves_and_the_line_is_locked(monkeypatch, backend):
    """Acceptance: late → „Закъснял — чака офиса"; the office confirms (reason, AuditEvent),
    the Owner approves → APPROVED and locked."""
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        r = await tech_report(c, day=YESTERDAY, late_request=True)
        lid = r.json()["draft_report_ids"][0]
        q = await c.get("/api/labor/late-pending", headers=headers("acc"))
        assert q.status_code == 200 and [x["id"] for x in q.json()["items"]] == [lid], q.text
        assert (await c.get("/api/labor/late-pending", headers=headers("tech"))).status_code == 403
        assert (await c.post("/api/labor/lines/%s/confirm-late" % lid, headers=headers("tech"),
                             json={"reason": "x"})).status_code == 403
        nr = await c.post("/api/labor/lines/%s/confirm-late" % lid, headers=headers("acc"), json={"reason": ""})
        assert nr.status_code == 400, nr.text
        ok = await c.post("/api/labor/lines/%s/confirm-late" % lid, headers=headers("acc"),
                          json={"reason": "човекът беше на обекта — потвърдено по телефона"})
        assert ok.status_code == 200, ok.text
        assert (ok.json()["status"], ok.json()["backdated"], ok.json()["late_confirmed_by"]) == ("Submitted", True, "acc")
        assert len(await events(op, "labor_line.late_confirmed")) == 1
        ap = await approve(c, lid)
        assert ap.status_code == 200 and ap.json()["status"] == "APPROVED", ap.text
        put = await c.put("/api/daily-reports/%s" % lid, headers=headers("admin"), json={"hours": 5})
        assert put.status_code == 400, put.text                          # approved = locked
    run(monkeypatch, backend, scenario)


def test_r61_office_rejects_a_late_request_line_is_voided_and_the_slot_freed(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        lid = (await tech_report(c, day=YESTERDAY, late_request=True)).json()["draft_report_ids"][0]
        r = await c.post("/api/labor/lines/%s/reject-late" % lid, headers=headers("owner"), json={"reason": "не е бил"})
        assert r.status_code == 200 and r.json()["status"] == "voided", r.text
        raw = await op.employee_daily_reports.find_one({"id": lid}, {"_id": 0})
        assert raw["status"] == "voided" and "labor_key" not in raw
        again = await h.daily_report(c, day=YESTERDAY, who="admin", notes="правилният отчет")
        assert again.status_code == 201, again.text                     # the slot is free
    run(monkeypatch, backend, scenario)


def test_r61_the_requester_cannot_confirm_his_own_late_request(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, "acc", "Present", day=YESTERDAY)
        # an accountant may backdate directly — but a late request he filed for himself as a
        # worker is still confirmed by someone else
        r = await c.post("/api/labor/day-report", headers=headers("tech"), json={
            "date": YESTERDAY, "late_request": True,
            "entries": [{"project_id": P, "activity": A, "hours": 4}]})
        assert r.status_code == 201, r.text
        lid = r.json()["lines"][0]["id"]
        assert r.json()["lines"][0]["status"] == "LatePending"
        await op.employee_daily_reports.update_one({"id": lid}, {"$set": {"filed_by": "acc"}})
        own = await c.post("/api/labor/lines/%s/confirm-late" % lid, headers=headers("acc"), json={"reason": "мое"})
        assert own.status_code == 403 and detail(own)["error_code"] == "FOUR_EYES", own.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ В4 — backdate by the office
def test_v4_accountant_backdates_with_a_reason_and_an_audit_event(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", day=YESTERDAY)
        no = await h.daily_report(c, day=YESTERDAY, who="acc", notes=None)
        assert no.status_code == 400 and detail(no)["error_code"] == "LABOR_BACKDATE_REASON_REQUIRED", no.text
        r = await h.daily_report(c, day=YESTERDAY, who="acc", notes="Пропуснат отчет — по наряда")
        assert r.status_code == 201, r.text
        ln = (await lines(op, worker_id=W0))[0]
        assert (ln["backdated"], ln["backdate_reason"], ln["source"]) == (True, "Пропуснат отчет — по наряда", "owner")
        ev = await events(op, "labor_line.backdated")
        assert len(ev) == 1 and ev[0]["reason"] == "Пропуснат отчет — по наряда"
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ Р182 / Р183 — reports
def test_r182_worker_day_on_two_objects_over_8_needs_confirmation(monkeypatch, backend):
    """Acceptance (WP-02 / WP-03): a worker reports 6 h on P + 3 h on P2 → „над 8 ч" → he
    confirms → two Submitted lines (they go to „Проверка"), stamped self / over_8_confirmed."""
    async def scenario(c, op):
        body = {"entries": [{"project_id": P, "activity": A, "hours": 6},
                            {"project_id": P2, "activity": "Боядисване", "hours": 3, "side_activity": True,
                             "side_activity_type": "логистика", "file_ids": ["file-1"]}]}
        r = await c.post("/api/labor/day-report", headers=headers(W0), json=body)
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert detail(r)["total_hours"] == 9 and await lines(op, worker_id=W0) == []
        r = await c.post("/api/labor/day-report", headers=dict(headers(W0), **ikey()),
                         json=dict(body, over_8_confirmed=True))
        assert r.status_code == 201, r.text
        got = sorted((x["project_id"], x["hours"], x["status"], x["source"], x["filed_by"], x["over_8_confirmed"])
                     for x in r.json()["lines"])
        assert got == [(P, 6, "Submitted", "self", W0, True), (P2, 3, "Submitted", "self", W0, True)]
        side = [x for x in r.json()["lines"] if x["project_id"] == P2][0]
        assert (side["side_activity"], side["side_activity_type"], side["file_ids"]) == (True, "логистика", ["file-1"])
        assert r.json()["total_hours"] == 9                       # 6 + 3, no double count
    run(monkeypatch, backend, scenario, auto_presence=True)


def test_r182_day_report_is_idempotent(monkeypatch, backend):
    async def scenario(c, op):
        hd = dict(headers(W0), **ikey())
        body = {"entries": [{"project_id": P, "activity": A, "hours": 4}]}
        a = await c.post("/api/labor/day-report", headers=hd, json=body)
        b = await c.post("/api/labor/day-report", headers=hd, json=body)
        assert a.status_code == 201 and b.status_code == 201, (a.text, b.text)
        assert b.json()["idempotent_replay"] is True and len(await lines(op, worker_id=W0)) == 1
    run(monkeypatch, backend, scenario)


def test_r183_technician_files_three_people_at_once_stamped(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.post("/api/labor/team-report", headers=headers("tech"), json={
            "project_id": P, "activity": A, "hours": 8,
            "workers": [{"worker_id": W0}, {"worker_id": W1}, {"worker_id": h.W2, "hours": 4}]})
        assert r.status_code == 201, r.text
        got = sorted((x["worker_id"], x["hours"], x["source"], x["filed_by"], x["filed_by_name"], x["status"])
                     for x in r.json()["lines"])
        assert got == sorted([(h.W2, 4, "technician_bulk", "tech", "tech Staff", "Submitted"),
                              (W0, 8, "technician_bulk", "tech", "tech Staff", "Submitted"),
                              (W1, 8, "technician_bulk", "tech", "tech Staff", "Submitted")])
        one = await c.post("/api/labor/team-report", headers=headers("tech"), json={
            "project_id": P, "activity": "Почистване", "hours": 1, "workers": [{"worker_id": W1}],
            "over_8_confirmed": True})
        assert one.status_code == 201 and one.json()["lines"][0]["source"] == "technician", one.text
    run(monkeypatch, backend, scenario)


def test_r183_technician_cannot_file_for_people_of_another_object_or_yesterday(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.post("/api/labor/team-report", headers=headers("tech"), json={
            "project_id": P2, "activity": A, "hours": 8, "workers": [{"worker_id": W0}]})
        assert r.status_code == 403, r.text
        await mark(op, W0, "Present", day=YESTERDAY)
        r = await c.post("/api/labor/team-report", headers=headers("tech"), json={
            "date": YESTERDAY, "project_id": P, "activity": A, "hours": 8, "workers": [{"worker_id": W0}]})
        assert r.status_code == 400 and detail(r)["error_code"] == "LABOR_BACKDATE_FORBIDDEN", r.text
        assert await lines(op) == []
    run(monkeypatch, backend, scenario)


def test_author_cannot_approve_own_line(monkeypatch, backend):
    """Acceptance: the author never approves his own line (four-eyes) — except ⚡ of the Owner."""
    async def scenario(c, op):
        r = await c.post("/api/labor/team-report", headers=headers("owner"), json={
            "project_id": P, "activity": A, "hours": 8, "workers": [{"worker_id": W0}]})
        assert r.status_code == 201, r.text
        ln = r.json()["lines"][0]
        assert ln["source"] == "owner"
        own = await approve(c, ln["id"], who="owner")
        assert own.status_code == 403 and detail(own)["error_code"] == "FOUR_EYES", own.text
        other = await approve(c, ln["id"], who="admin")
        assert other.status_code == 200 and other.json()["status"] == "APPROVED", other.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ Р190 — ⚡ „Управление"
def test_r190_owner_quick_management_is_saved_as_checked_with_audit(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.post("/api/labor/quick-management", headers=headers("owner"), json={
            "over_8_confirmed": True,                   # 11 h: the Owner confirms too (BOT1-08)
            "items": [{"project_id": P, "hours": 6}, {"project_id": P2, "hours": 5}]})
        assert r.status_code == 201, r.text
        assert all(x["over_8_confirmed"] for x in r.json()["lines"])
        assert r.json()["r190_self_approved"] is True
        got = sorted((x["project_id"], x["smr_type"], x["status"], x["source"], x["r190_self_approved"],
                      x["approved_by"]) for x in r.json()["lines"])
        assert got == [(P, "Управление", "APPROVED", "quick_mgmt", True, "owner"),
                       (P2, "Управление", "APPROVED", "quick_mgmt", True, "owner")]
        ev = await events(op, "labor_line.approved")
        assert len(ev) == 2 and all(e["reason"].startswith("Р190") for e in ev)
        cat = await op.activity_catalog.find({"system": True}, {"_id": 0, "name": 1}).to_list(None)
        assert sorted(x["name"] for x in cat) == ["Доставка (курс)", "Управление"]
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_r190_exception_is_only_for_the_owners_own_quick_management(monkeypatch, backend):
    async def scenario(c, op):
        # the Owner's ordinary own report: still four-eyes
        r = await c.post("/api/labor/day-report", headers=headers("owner"), json={
            "entries": [{"project_id": P, "activity": A, "hours": 2}]})
        assert r.status_code == 201, r.text
        own = await approve(c, r.json()["lines"][0]["id"], who="owner")
        assert own.status_code == 403, own.text
        # a technician's ⚡: normal review (Submitted), over 8 h needs the confirmation
        t = await c.post("/api/labor/quick-management", headers=headers("tech"), json={
            "items": [{"project_id": P, "hours": 9}]})
        assert t.status_code == 400 and detail(t)["error_code"] == "OVER_8_CONFIRM_REQUIRED", t.text
        t = await c.post("/api/labor/quick-management", headers=headers("tech"), json={
            "items": [{"project_id": P, "hours": 3}]})
        assert t.status_code == 201 and t.json()["lines"][0]["status"] == "Submitted", t.text
        assert (await approve(c, t.json()["lines"][0]["id"], who="tech")).status_code == 403
        # an Owner line changed by someone else loses the exception
        from app.services import labor_report_service as labor
        ln = dict(t.json()["lines"][0], worker_id="owner", filed_by="owner", correctors=["admin"])
        assert labor.r190_exception(ln, {"id": "owner", "role": "Owner"}) is False
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


# ═══════════════════════════════════════════════════════════════════ О3 — move
def test_o3_move_an_approved_line_needs_presence_and_a_new_approval(monkeypatch, backend):
    async def scenario(c, op):
        r = await h.daily_report(c, who="admin")
        lid = r.json()["line_ids"][0]
        assert (await approve(c, lid, who="owner")).status_code == 200
        assert await op.work_sessions.count_documents({"approved_report_id": lid}) == 1
        no_reason = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("admin"), json={"project_id": P2})
        assert no_reason.status_code == 400, no_reason.text
        no_presence = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("admin"),
                                   json={"project_id": P2, "reason": "грешен обект"})
        assert no_presence.status_code == 400 and "присъстващ" in no_presence.text, no_presence.text
        assert (await c.post("/api/labor/lines/%s/move" % lid, headers=headers("tech"),
                             json={"project_id": P2, "reason": "x"})).status_code == 403
        await mark(op, W0, "Present", project=P2)
        ok = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("admin"),
                          json={"project_id": P2, "reason": "грешен обект"})
        assert ok.status_code == 200, ok.text
        b = ok.json()
        assert (b["project_id"], b["status"], b["approved_by"], b["moved_from_project_id"]) == (P2, "Submitted", None, P)
        assert b["labor_key"].split("|")[2] == P2 and len(b["move_history"]) == 1
        ws = await op.work_sessions.find_one({"approved_report_id": lid}, {"_id": 0})
        assert ws["is_flagged"] is True and ws["flag_reason"] == "voided_by_move"
        assert len(await events(op, "labor_line.moved")) == 1
        again = await approve(c, lid, who="owner")                          # a NEW approval
        assert again.status_code == 200 and again.json()["project_id"] == P2, again.text
    run(monkeypatch, backend, scenario)


def test_o3_a_paid_line_is_never_moved(monkeypatch, backend):
    async def scenario(c, op):
        lid = (await h.daily_report(c, who="admin")).json()["line_ids"][0]
        await op.employee_daily_reports.update_one({"id": lid}, {"$set": {"payroll_status": "paid"}})
        await mark(op, W0, "Present", project=P2)
        r = await c.post("/api/labor/lines/%s/move" % lid, headers=headers("owner"),
                         json={"project_id": P2, "reason": "x"})
        assert r.status_code == 409 and detail(r)["error_code"] == "LABOR_LINE_PAID", r.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ Р188(5) — driver day (WP-05 contract)
def _driver():
    return {"id": "drv", "org_id": ORG, "role": "Driver", "first_name": "drv", "last_name": "Staff"}


def test_r188_driver_day_split_equally_over_the_objects(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import labor_report_service as labor
        dels = [{"delivery_id": "d1", "project_id": P}, {"delivery_id": "d2", "project_id": P2},
                {"delivery_id": "d3", "project_id": P}]
        with pytest.raises(Exception) as over:
            await labor.create_driver_day_report(_driver(), TODAY, dels, total_hours=9)
        assert over.value.status_code == 400 and over.value.detail["error_code"] == "OVER_8_CONFIRM_REQUIRED"
        res = await labor.create_driver_day_report(_driver(), TODAY, dels, total_hours=9, over_8_confirmed=True)
        assert res["split"] == {P: 4.5, P2: 4.5}
        got = sorted((x["project_id"], x["hours"], x["smr_type"], x["source"], x["status"], tuple(x["delivery_ids"]))
                     for x in res["lines"])
        assert got == [(P, 4.5, "Доставка (курс)", "auto_driver_trips", "Submitted", ("d1", "d3")),
                       (P2, 4.5, "Доставка (курс)", "auto_driver_trips", "Submitted", ("d2",))]
        assert sorted(x["project_id"] for x in await att(op, user_id="drv")) == [P, P2]   # В1
        with pytest.raises(Exception) as twice:
            await labor.create_driver_day_report(_driver(), TODAY, dels, total_hours=6)
        assert twice.value.status_code == 409
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_r188_driver_hours_from_the_trip_times_and_late_day(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import labor_report_service as labor
        dels = [{"delivery_id": "d1", "project_id": P, "started_at": YESTERDAY + "T07:00:00+00:00",
                 "ended_at": YESTERDAY + "T09:00:00+00:00"},
                {"delivery_id": "d2", "project_id": P2, "started_at": YESTERDAY + "T10:00:00+00:00",
                 "ended_at": YESTERDAY + "T13:00:00+00:00"}]
        res = await labor.create_driver_day_report(_driver(), YESTERDAY, dels)
        assert res["total_hours"] == 6 and res["split"] == {P: 3.0, P2: 3.0}
        assert {x["status"] for x in res["lines"]} == {"LatePending"}      # past day → late request
        assert await att(op, user_id="drv") == []                          # presence only on confirm
    run(monkeypatch, backend, scenario, present=(), auto_presence=True)


def test_split_equally_keeps_the_sum():
    from app.services.labor_report_service import split_equally
    assert split_equally(10, 3) == [3.33, 3.33, 3.34] and sum(split_equally(10, 3)) == 10
    assert split_equally(9, 2) == [4.5, 4.5] and split_equally(5, 1) == [5]


# ═══════════════════════════════════════════════════════════════════ site attendance guard
@pytest.mark.parametrize("who, project, day, reason, code", [
    ("tech", P2, TODAY, None, 403),          # not a member of P2
    (W0, P, TODAY, None, 403),               # a worker does not mark the site list
    ("tech", P, YESTERDAY, "x", 400),        # the technician never marks backwards
    ("tech", P, FUTURE, None, 400),          # never a future day
    ("owner", P, YESTERDAY, None, 400),      # the office backwards: only with a reason
    ("owner", P, YESTERDAY, "поправка", 200),
    ("tech", P, TODAY, None, 200),
])
def test_site_attendance_role_member_and_today(monkeypatch, backend, who, project, day, reason, code):
    async def scenario(c, op):
        await op.users.insert_one({"id": "w-new", "org_id": ORG, "role": "Worker", "is_active": True})
        r = await c.post("/api/technician/site/%s/attendance" % project, headers=headers(who), json={
            "date": day, "reason": reason, "workers": [{"worker_id": "w-new", "status": "Present"}]})
        assert r.status_code == code, r.text
        assert len(await att(op, user_id="w-new")) == (1 if code == 200 else 0)
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ statuses / fixes / misc
def test_attendance_statuses_canon_12_and_weekend_work_counts_as_present(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.get("/api/attendance/statuses/canon", headers=headers("owner"))
        assert r.status_code == 200 and len(r.json()["canon"]) == 12, r.text
        assert "Самоотлъчка" in [x["label"] for x in r.json()["canon"]]
        st = (await c.get("/api/attendance/statuses", headers=headers("owner"))).json()
        assert {"Present", "Absent", "Late", "SickLeave", "Vacation", "WeekendWork", "BusinessTrip"} <= set(st)
        await mark(op, W0, "WeekendWork")
        assert (await tech_report(c)).status_code == 200
    run(monkeypatch, backend, scenario, present=(W1,))


def test_technician_rate_helper_arguments_fixed(monkeypatch, backend):
    """``technician.py:81``: the resolver takes (worker_id, org_id) and returns a dict."""
    async def scenario(c, op):
        from app.routes import technician
        assert await technician._get_hourly_rate(ORG, W0) == 12.0
    run(monkeypatch, backend, scenario)


def test_reject_needs_a_reason_and_keeps_it(monkeypatch, backend):
    async def scenario(c, op):
        lid = (await tech_report(c)).json()["draft_report_ids"][0]
        r = await c.post("/api/daily-reports/%s/reject" % lid, headers=headers("owner"), json={})
        assert r.status_code == 400 and detail(r)["error_code"] == "REJECT_REASON_REQUIRED", r.text
        r = await c.post("/api/daily-reports/bulk-reject", headers=headers("owner"), json={"report_ids": [lid]})
        assert r.status_code == 400, r.text
        r = await c.post("/api/daily-reports/%s/reject" % lid, headers=headers("owner"), json={"reason": "грешни часове"})
        assert r.status_code == 200 and r.json()["reject_reason"] == "грешни часове", r.text
    run(monkeypatch, backend, scenario)


def test_system_activities_are_idempotent(monkeypatch, backend):
    async def scenario(c, op):
        a = await c.get("/api/labor/system-activities", headers=headers("tech"))
        b = await c.get("/api/labor/system-activities", headers=headers("owner"))
        assert a.status_code == 200 and b.status_code == 200, a.text
        assert [x["name"] for x in b.json()["items"]] == ["Управление", "Доставка (курс)"]
        assert await op.activity_catalog.count_documents({"system": True}) == 2
        assert "auto_driver_trips" in b.json()["sources"]
    run(monkeypatch, backend, scenario)


def test_old_technician_money_routes_are_marked_deprecated_not_removed():
    from app.routes.technician import router
    dep = {(sorted(r.methods)[0], r.path) for r in router.routes if getattr(r, "deprecated", False)}
    assert dep == {("POST", "/technician/material-request"), ("POST", "/technician/photo-invoice"),
                   ("GET", "/pending-expenses"), ("PUT", "/pending-expenses/{expense_id}/approve"),
                   ("PUT", "/pending-expenses/{expense_id}/reject")}
