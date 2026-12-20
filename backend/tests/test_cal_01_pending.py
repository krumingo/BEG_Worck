"""
Р174 (07.12.2026, Крум: „И двата, с друг цвят“) — GET /api/worker-calendar also returns the
reported but not yet approved days (``pending``), so „Работен календар“ can show them in their
own colour. They are shown only: the calendar entries (``items``) and everything counted from
them stay approved-only (Р100), and the read writes nothing.

Positive: DRAFT + SUBMITTED lines of the month, grouped per worker and day, with the hours and the
site codes, from both stored report formats; the worker filter. Excluded: APPROVED, REJECTED,
another month, another tenant; no month → no pending. Read-only: no collection changes.

Runs on mongomock (no transaction involved):

    PYTHONPATH=. pytest tests/test_cal_01_pending.py -q --noconftest -p no:cacheprovider

Names, ids and texts are invented.
"""
import asyncio
import sys

import tests.test_pay_01_payment_reversal as h
from tests.test_pay_01_payment_reversal import ORG_A, ORG_B, hdr

M = "2031-03"
WORKER = "tech-a"


def _rep(rid, day, hours, status, project="prj-1", org=ORG_A, worker=WORKER):
    return {"id": rid, "org_id": org, "worker_id": worker, "date": day, "hours": hours,
            "smr_type": "Зидария", "project_id": project, "status": status,
            "payroll_status": "none", "created_at": day + "T17:00:00"}


async def _seed(op):
    for r in (
        _rep("r1", M + "-02", 8, "APPROVED"),                         # approved → not pending
        _rep("r2", M + "-03", 4, "SUBMITTED"),                        # } one pending day,
        _rep("r3", M + "-03", 4, "DRAFT", project="prj-a"),           # } two sites, 8 h
        _rep("r4", M + "-04", 8, "REJECTED"),                         # rejected → out
        _rep("r5", "2031-04-01", 8, "SUBMITTED"),                     # another month → out
        _rep("r6", M + "-05", 8, "SUBMITTED", org=ORG_B, project="prj-b"),  # another tenant
        _rep("r7", M + "-06", 3, "Submitted", worker="site-a"),       # another worker, any case
    ):
        await op.employee_daily_reports.insert_one(r)
    await op.employee_daily_reports.insert_one({                      # old format, waiting
        "id": "old-1", "org_id": ORG_A, "employee_id": WORKER, "report_date": M + "-07",
        "approval_status": "SUBMITTED", "payroll_status": "none",
        "day_entries": [{"id": "e1", "project_id": "prj-1", "work_description": "Мазилка",
                         "hours_worked": 6}]})
    await op.worker_calendar.insert_one({"id": "cal-1", "org_id": ORG_A, "worker_id": WORKER,
                                         "date": M + "-02", "status": "working", "hours": 8,
                                         "site_id": "prj-1", "source": "approved_report"})


def run(monkeypatch, scenario):
    import httpx

    async def go():
        async with h._Dbs("mongomock") as (op, sysdb):
            await h._seed(op, sysdb)
            await _seed(op)
            app = h._app(monkeypatch, op, sysdb, "off")
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            from app.routes import overhead_realtime
            app.include_router(overhead_realtime.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://r174") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def get(c, path, who="admin-a"):
    return await c.get("/api" + path, headers=hdr(who, False))


async def snapshot(op):
    out = {}
    for n in ("worker_calendar", "employee_daily_reports", "projects", "audit_events"):
        out[n] = sorted(str(d) for d in await op[n].find({}, {"_id": 0}).to_list(1000))
    return out


def test_01_pending_days_of_the_month(monkeypatch):
    async def scenario(c, op):
        before = await snapshot(op)
        r = await get(c, "/worker-calendar?month=" + M)
        assert r.status_code == 200, r.text
        body = r.json()
        assert [(i["date"], i["status"]) for i in body["items"]] == [(M + "-02", "working")]
        got = {(p["worker_id"], p["date"]): p for p in body["pending"]}
        assert set(got) == {(WORKER, M + "-03"), ("site-a", M + "-06"), (WORKER, M + "-07")}
        day = got[(WORKER, M + "-03")]
        assert (day["hours"], day["lines"]) == (8.0, 2)
        assert day["project_ids"] == ["prj-1", "prj-a"] and day["project_codes"] == ["prj-1", "prj-a"]
        assert got[(WORKER, M + "-07")]["hours"] == 6.0                 # the old report format
        assert got[("site-a", M + "-06")]["hours"] == 3.0
        assert all(not k.endswith("amount") and "rate" not in k and "cost" not in k
                   for p in body["pending"] for k in p)                 # no money in it
        assert await snapshot(op) == before                             # reading writes nothing
    run(monkeypatch, scenario)


def test_02_worker_filter_no_month_and_other_tenant(monkeypatch):
    async def scenario(c, op):
        r = await get(c, "/worker-calendar?month=%s&worker_id=%s" % (M, WORKER))
        assert {p["date"] for p in r.json()["pending"]} == {M + "-03", M + "-07"}
        r = await get(c, "/worker-calendar")                             # no month: as before
        assert r.status_code == 200 and r.json()["pending"] == []
        r = await get(c, "/worker-calendar?month=" + M, who="admin-b")   # tenant B sees only B
        assert [(p["worker_id"], p["date"]) for p in r.json()["pending"]] == [(WORKER, M + "-05")]
        assert r.json()["items"] == []
        r = await get(c, "/worker-calendar?month=bad")                   # a bad month: no pending
        assert r.status_code == 200 and r.json()["pending"] == []
    run(monkeypatch, scenario)
