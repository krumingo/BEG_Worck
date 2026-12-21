"""
RC90 WP-02 — the contract between the portal screens (frontend/src/lib/portal/api.js) and the
server: the acceptance scenario of MASTER_PLAN_90 B2 with the EXACT request bodies the screens
send, and the answers read the way the screens read them. No new server code in WP-02.

    PYTHONPATH=. pytest tests/test_wp02_01_portal_contract.py -q --noconftest -p no:cacheprovider
"""
import uuid

import pytest

import tests.test_lab_r96_rules as h
from tests.test_lab_r96_rules import P, P2, TODAY, W0, W1, backend, headers

__all__ = ["backend"]


@pytest.fixture(autouse=True)
def _harness(monkeypatch):
    monkeypatch.setattr(h, "ROUTERS", h.ROUTERS + ("labor_reports", "all_reports", "settings"))


def run(monkeypatch, backend, scenario):
    """The company has В1 on (``report_auto_presence``): the report creates the presence."""
    async def wrapped(c, op):
        await op.feature_flags.insert_one({"org_id": h.ORG, "module_code": "report_auto_presence", "enabled": True})
        return await scenario(c, op)
    return h.run(monkeypatch, backend, wrapped, present=(W0, W1, h.W2, "owner", "tech"))


def hd(who):
    return dict(headers(who), **{"Idempotency-Key": "wp02-" + uuid.uuid4().hex})


def entry(project, activity, hours):
    return {"project_id": project, "activity": activity, "hours": hours, "notes": None, "file_ids": []}


async def queue(c, status="Submitted", who="owner"):
    r = await c.get("/api/all-reports", headers=headers(who),
                    params={"report_status": status, "date_from": TODAY, "date_to": TODAY, "page": 1, "page_size": 200})
    assert r.status_code == 200, r.text
    d = r.json()
    assert {"items", "total", "total_pages"} <= set(d)
    return d["items"]


def test_worker_day_goes_to_review_and_is_approved(monkeypatch, backend):
    async def scenario(c, op):
        body = {"entries": [entry(P, "Мазилка", 6), entry(P2, "Боядисване", 3)], "over_8_confirmed": True, "late_request": False}
        r = await c.post("/api/labor/day-report", headers=hd(W0), json=body)
        assert r.status_code == 201 and r.json()["total_hours"] == 9, r.text
        wait = [x for x in await queue(c) if x["worker_id"] == W0]
        assert sorted((x["project_id"], x["hours"], x["smr_type"], x["status"]) for x in wait) == [
            (P, 6, "Мазилка", "SUBMITTED"), (P2, 3, "Боядисване", "SUBMITTED")]
        assert all(x.get("worker_name") and x.get("site_name") and x.get("date") == TODAY for x in wait)
        for x in wait:
            ok = await c.post("/api/daily-reports/%s/approve" % x["id"], headers=headers("owner"), json={})
            assert ok.status_code == 200, ok.text
        assert [x for x in await queue(c) if x["worker_id"] == W0] == []
        mine = await c.get("/api/my-hours-summary", headers=headers(W0), params={"date_from": TODAY, "date_to": TODAY})
        assert mine.status_code == 200 and mine.json()["approved_hours"] == 9, mine.text
        assert {ln["status"] for ln in mine.json()["days"][0]["lines"]} == {"approved"}
    run(monkeypatch, backend, scenario)


def test_returned_line_is_corrected_and_waits_again(monkeypatch, backend):
    """„Поправи“: GET the day, PUT it back with one changed row, submit (api.js correctLine)."""
    async def scenario(c, op):
        r = await c.post("/api/labor/day-report", headers=hd(W0), json={
            "entries": [entry(P, "Мазилка", 6), entry(P2, "Боядисване", 2)], "over_8_confirmed": False, "late_request": False})
        assert r.status_code == 201, r.text
        ids = {x["project_id"]: x["id"] for x in r.json()["lines"]}
        ok = await c.post("/api/daily-reports/%s/approve" % ids[P2], headers=headers("owner"), json={})
        assert ok.status_code == 200, ok.text
        no = await c.post("/api/daily-reports/%s/reject" % ids[P], headers=headers("owner"), json={"reason": "часовете са много"})
        assert no.status_code == 200, no.text
        day = await c.get("/api/daily-reports/%s" % ids[P], headers=headers(W0))
        assert day.status_code == 200 and day.json()["reject_reason"] == "часовете са много", day.text
        rows = []
        for e in day.json()["day_entries"]:
            lid = e.get("line_id") or e["id"]
            row = dict(e, line_id=lid)
            if lid == ids[P]:
                row.update(smr_id=None, extra_work_id=None, work_description="Мазилка", hours_worked=5, note="")
            rows.append(row)
        put = await c.put("/api/daily-reports/%s" % ids[P], headers=headers(W0), json={
            "day_status": "WORKING", "day_entries": rows, "notes": "Поправен след връщане"})
        assert put.status_code == 200, put.text
        sub = await c.post("/api/daily-reports/%s/submit" % ids[P], headers=headers(W0))
        assert sub.status_code == 200, sub.text
        got = sorted((x["project_id"], x["hours"], x["status"].upper()) for x in await op.employee_daily_reports.find(
            {"worker_id": W0, "date": TODAY}, {"_id": 0}).to_list(None))
        assert got == [(P, 5, "SUBMITTED"), (P2, 2, "APPROVED")]      # the approved row is untouched
    run(monkeypatch, backend, scenario)


def test_technician_reports_three_people_and_the_stamp_is_readable(monkeypatch, backend):
    async def scenario(c, op):
        w = [{"worker_id": x, "worker_name": x, "activity": "Кофраж", "hours": 8, "notes": None, "file_ids": []} for x in (W0, W1, h.W2)]
        r = await c.post("/api/labor/team-report", headers=hd("tech"), json={
            "project_id": P, "workers": w, "over_8_confirmed": False, "late_request": False})
        assert r.status_code == 201, r.text
        wait = await queue(c)
        assert {(x["worker_id"], x["filed_by"], x["source"]) for x in wait} == {(x, "tech", "technician_bulk") for x in (W0, W1, h.W2)}
        assert {x["filed_by_name"] for x in wait} == {"tech Staff"}
        hours = await c.get("/api/technician/worker-day-hours", headers=headers("tech"), params={"worker_ids": ",".join((W0, W1))})
        assert hours.status_code == 200 and hours.json()["workers"][W0]["total_hours"] == 8, hours.text
        people = await c.get("/api/daily-reports/project-day-status/%s" % P, headers=headers("tech"), params={"date": TODAY})
        assert people.status_code == 200, people.text
        by = {e["employee_id"]: e for e in people.json()["employees"]}
        assert by[W0]["has_report"] and by[W0]["hours_on_project"] == 8
        no = await c.post("/api/daily-reports/%s/approve" % wait[0]["id"], headers=headers("tech"), json={})
        assert no.status_code == 403, no.text                          # four eyes / no right
    run(monkeypatch, backend, scenario)


def test_quick_management_of_the_owner_is_checked_and_of_the_technician_waits(monkeypatch, backend):
    async def scenario(c, op):
        body = {"items": [{"project_id": P, "hours": 1}], "over_8_confirmed": False}
        own = await c.post("/api/labor/quick-management", headers=hd("owner"), json=body)
        assert own.status_code == 201 and own.json()["r190_self_approved"] is True, own.text
        tech = await c.post("/api/labor/quick-management", headers=hd("tech"), json=body)
        assert tech.status_code == 201 and not tech.json().get("r190_self_approved"), tech.text
        assert {x["worker_id"] for x in await queue(c)} == {"tech"}
    run(monkeypatch, backend, scenario)
