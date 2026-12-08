"""
Е1 „График“ (Р170, FLOW-027) — the project schedule through its HTTP routes.

Positive: generation from the ACCEPTED offer (one task per line, type suggested, norms,
working days, CPM, AuditEvent), manual edits (crew, drag, stretch, links) with recalculation,
the catalog, regeneration that keeps manual choices, the immutable baseline.
Forbidden: no right (Viewer / Technician / Accountant write, a SiteManager outside the
project, the catalog for a SiteManager), another tenant (404), an offer that is not Accepted
(409), no Idempotency-Key (428), a key reused for another body (409), a stale revision and a
dependency cycle (409, nothing changed), no route that changes or deletes a baseline.

The writes run in one MongoDB transaction, so these tests need a disposable LOCAL replica
set (``W0_03_REAL_MONGO_URL``; skipped otherwise — CI's full gate provides it):

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27019/?directConnection=true' \\
        PYTHONPATH=. pytest tests/test_grafik_01_schedule_api.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import sys
import uuid
from datetime import date

import pytest

import tests.test_pay_01_payment_reversal as h
from tests.test_pay_01_payment_reversal import ORG_A, ORG_B, hdr
from tests.test_r0_05_pay_run_selected_only import _real_refusal

pytestmark = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")

P1, PA, PB = "prj-1", "prj-a", "prj-b"


def line(name, qty, unit="m2", hpu=None, labor=0.0, **extra):
    return {"id": "ln-" + uuid.uuid4().hex[:10], "activity_name": name, "qty": qty,
            "unit": unit, "labor_hours_per_unit": hpu, "labor_unit_cost": labor,
            "material_unit_cost": 1.0, "activity_type": "Общо", "activity_subtype": "",
            **extra}


LINES = [line("Зидария с тухли 25 см", 40, hpu=1.0),          # 40 h
         line("Вътрешна мазилка", 120, hpu=0.4),              # 48 h
         line("Гипсова шпакловка", 200, hpu=0.3),             # 60 h
         line("Боядисване с латекс", 200, hpu=0.12),          # 24 h
         line("Изводи ВиК за баня", 6, "pcs", hpu=4.0),        # 24 h
         line("Полагане на гранитогрес", 30, labor=18.0)]     # no norm → from the rate


async def _seed(op):
    for o in (
            {"id": "off-acc", "org_id": ORG_A, "project_id": P1, "offer_no": "OFF-0001",
             "status": "Accepted", "version": 1, "lines": LINES},
            {"id": "off-draft", "org_id": ORG_A, "project_id": P1, "offer_no": "OFF-0002",
             "status": "Draft", "version": 1, "lines": [line("Почистване", 1, "lot", hpu=8)]},
            {"id": "off-a-draft", "org_id": ORG_A, "project_id": PA, "offer_no": "OFF-0003",
             "status": "Sent", "version": 1, "lines": [line("Боя", 10, hpu=0.1)]},
            {"id": "off-b", "org_id": ORG_B, "project_id": PB, "offer_no": "OFF-B1",
             "status": "Accepted", "version": 1, "lines": [line("Боя", 10, hpu=0.1)]}):
        await op.offers.insert_one(o)
    await op.project_team.insert_one({"id": "pt-1", "org_id": ORG_A, "project_id": P1,
                                      "user_id": "site-a", "role_in_project": "SiteManager",
                                      "active": True})


async def seed_rates(op):
    """Р176: profiles of ORG_A — tech 12 €/h, site 24 €/h, accountant 288 €/day = 36 €/h
    (company average 24); the viewer has a profile with no rate; an INACTIVE user with
    1000 €/h and a user of ORG_B with 99 €/h never count for ORG_A."""
    for uid, prof in (("tech-a", {"hourly_rate": 12}), ("site-a", {"hourly_rate": 24}),
                      ("acct-a", {"daily_rate": 288, "standard_hours_per_day": 8}),
                      ("viewer-a", {"pay_type": "Monthly"})):
        await op.employee_profiles.insert_one({"id": "ep-" + uid, "org_id": ORG_A,
                                               "user_id": uid, **prof})
    await op.users.insert_one({"id": "old-a", "org_id": ORG_A, "role": "Technician",
                               "is_active": False, "first_name": "Стар", "last_name": "Т"})
    await op.employee_profiles.insert_one({"id": "ep-old", "org_id": ORG_A, "user_id": "old-a",
                                           "hourly_rate": 1000})
    await op.employee_profiles.insert_one({"id": "ep-b", "org_id": ORG_B, "user_id": "admin-b",
                                           "hourly_rate": 99})


def run(monkeypatch, scenario, mode="off"):
    import httpx

    async def go():
        async with h._Dbs("real") as (op, sysdb):
            await h._bootstrap_indexes(op)
            await h._seed(op, sysdb)
            await _seed(op)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import project_schedule
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            app.include_router(project_schedule.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://grafik") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def generate(c, who="admin-a", project=P1, key=None, **body):
    body.setdefault("project_start", "2026-12-14")
    return await c.post("/api/projects/%s/schedule/generate" % project,
                        headers=hdr(who, key), json=body)


async def get(c, who="admin-a", project=P1):
    return await c.get("/api/projects/%s/schedule" % project, headers=hdr(who, False))


async def patch_task(c, tid, who="admin-a", project=P1, key=None, **body):
    return await c.patch("/api/projects/%s/schedule/tasks/%s" % (project, tid),
                         headers=hdr(who, key), json=body)


def by_name(data):
    return {t["line"]["activity_name"] or t.get("name"): t for t in data["tasks"]}


async def events(op, action):
    return await op.audit_events.find({"action": action}, {"_id": 0}).to_list(100)


# ═══════════════════════════════════════════════════════════════════ generation
def test_01_generate_from_the_accepted_offer(monkeypatch):
    async def scenario(c, op):
        r = await generate(c)
        assert r.status_code == 200, r.text
        assert r.json()["tasks_created"] == len(LINES)
        data = (await get(c)).json()
        tasks = by_name(data)
        assert set(tasks) == {ln["activity_name"] for ln in LINES}   # the draft offer is not in
        types = {t["id"]: t["name"] for t in data["work_types"]}
        assert types[tasks["Гипсова шпакловка"]["work_type_id"]] == "Шпакловка"
        assert types[tasks["Боядисване с латекс"]["work_type_id"]] == "Боя"
        assert types[tasks["Изводи ВиК за баня"]["work_type_id"]] == "ВиК"
        # the task POINTS to the offer line, it does not copy it
        raw = await op.schedule_tasks.find_one({"id": tasks["Боядисване с латекс"]["id"]})
        assert raw["source"]["offer_id"] == "off-acc" and "activity_name" not in raw
        assert "qty" not in raw and raw["org_id"] == ORG_A
        # norm and duration: 60 h, crew 2 (60 h = 7.5 person-days) → 4 working days
        s = tasks["Гипсова шпакловка"]
        assert (s["norm_source"], s["planned_hours"], s["crew_size"], s["duration_days"]) == \
            ("offer", 60.0, 2, 4)
        # no norm and no rate yet → marked, nothing invented
        assert tasks["Полагане на гранитогрес"]["norm_source"] == "missing"
        # order: зидария → ВиК → мазилка → шпакловка → боя (with 30 % overlap)
        start = {n: t["current_start"] for n, t in tasks.items()}
        assert start["Зидария с тухли 25 см"] == "2026-12-14"
        assert start["Зидария с тухли 25 см"] < start["Изводи ВиК за баня"] \
            < start["Вътрешна мазилка"] < start["Гипсова шпакловка"] < start["Боядисване с латекс"]
        # Боя follows Плочки (гранитогрес, rank 85 between шпакловка 80 and боя 90), with the
        # 30 % overlap of its type
        b = tasks["Боядисване с латекс"]
        assert [d["predecessor_id"] for d in b["predecessors"]] ==             [tasks["Полагане на гранитогрес"]["id"]]
        assert b["predecessors"][0]["overlap_percent"] == 30
        # ВиК overlaps the masonry by 20 %: 5 days of masonry → ВиК starts on its last day
        m, v = tasks["Зидария с тухли 25 см"], tasks["Изводи ВиК за баня"]
        assert (m["duration_days"], v["current_start"]) == (5, m["current_finish"])
        # every date is a working day; the critical path is marked
        for t in data["tasks"]:
            for k in ("current_start", "current_finish"):
                d = date.fromisoformat(t[k])
                assert d.weekday() < 5 and d.isoformat() not in ("2026-12-24", "2026-12-25",
                                                                   "2026-12-28"), (t[k], k)
        assert any(t["critical"] for t in data["tasks"])
        assert data["schedule"]["current_plan"]["finish"] == max(
            t["current_finish"] for t in data["tasks"])
        assert data["forecast"] is None
        ev = await events(op, "schedule.generate")
        assert len(ev) == 1 and ev[0]["source_flow"] == "FLOW-027" and ev[0]["tenant_id"] == ORG_A
    run(monkeypatch, scenario)


def test_02_offer_not_accepted_is_refused(monkeypatch):
    async def scenario(c, op):
        r = await generate(c, offer_ids=["off-draft"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "OFFER_NOT_ACCEPTED"
        r = await generate(c, project=PA)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "NO_ACCEPTED_OFFER"
        assert await op.project_schedules.count_documents({}) == 0
        assert await op.schedule_tasks.count_documents({}) == 0
        assert await events(op, "schedule.generate") == []
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ rights / tenant
def test_03_only_the_manager_writes_the_others_read(monkeypatch):
    async def scenario(c, op):
        for who in ("viewer-a", "tech-a", "acct-a"):
            r = await generate(c, who=who)
            assert r.status_code == 403, (who, r.text)
        assert await op.project_schedules.count_documents({}) == 0
        assert (await generate(c, who="site-a")).status_code == 200   # SiteManager of P1
        assert (await get(c, who="acct-a")).status_code == 200        # company-wide read
        assert (await get(c, who="site-a")).status_code == 200
        assert (await get(c, who="viewer-a")).status_code == 403      # not in the team
        tid = (await get(c)).json()["tasks"][0]["id"]
        rev = (await get(c)).json()["schedule"]["revision"]
        for who in ("viewer-a", "tech-a", "acct-a"):
            r = await patch_task(c, tid, who=who, crew_size=3, expected_revision=rev)
            assert r.status_code == 403, (who, r.text)
            r = await c.post("/api/projects/%s/schedule/baselines" % P1, headers=hdr(who),
                             json={"reason": "проба"})
            assert r.status_code == 403
        # SiteManager outside the project
        assert (await generate(c, who="site-a", project=PA)).status_code == 403
        # the catalog: Owner/Admin only
        r = await c.post("/api/schedule/work-types", headers=hdr("site-a"),
                         json={"name": "Арматура", "sequence_rank": 21})
        assert r.status_code == 403
    run(monkeypatch, scenario)


def test_04_another_tenant_sees_nothing(monkeypatch):
    async def scenario(c, op):
        assert (await generate(c)).status_code == 200
        data = (await get(c)).json()
        tid, rev = data["tasks"][0]["id"], data["schedule"]["revision"]
        assert (await get(c, who="admin-b")).status_code == 404
        r = await patch_task(c, tid, who="admin-b", crew_size=5, expected_revision=rev)
        assert r.status_code == 404, r.text
        r = await generate(c, who="admin-b")                         # B on A's project
        assert r.status_code == 404, r.text
        r = await c.post("/api/projects/%s/schedule/baselines" % P1, headers=hdr("admin-b"),
                         json={"reason": "чужд"})
        assert r.status_code == 404
        assert (await get(c, project=PB)).status_code == 404         # A on B's project
        assert (await op.schedule_tasks.find_one({"id": tid}))["crew_size"] != 5
        assert await op.project_schedules.count_documents({"org_id": ORG_B}) == 0
        # B's own schedule is B's only
        assert (await generate(c, who="admin-b", project=PB)).status_code == 200
        assert (await get(c, who="admin-b", project=PB)).json()["tasks"][0]["org_id"] == ORG_B
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ idempotency
def test_05_idempotency_key(monkeypatch):
    async def scenario(c, op):
        r = await generate(c, key=False)
        assert r.status_code == 428
        r1 = await generate(c, key="k-gen-1")
        r2 = await generate(c, key="k-gen-1")
        assert (r1.status_code, r2.status_code) == (200, 200) and r1.json() == r2.json()
        assert await op.project_schedules.count_documents({}) == 1
        assert await op.schedule_tasks.count_documents({}) == len(LINES)
        assert len(await events(op, "schedule.generate")) == 1
        r3 = await generate(c, key="k-gen-1", project_start="2027-01-11")
        assert r3.status_code == 409 and r3.json()["detail"]["error_code"] == "IDEMPOTENCY_KEY_REUSED"
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ manual edits
def test_06_manual_edits_recalculate(monkeypatch):
    async def scenario(c, op):
        assert (await generate(c)).status_code == 200
        data = (await get(c)).json()
        t = by_name(data)
        sk, paint = t["Гипсова шпакловка"], t["Боядисване с латекс"]
        rev = data["schedule"]["revision"]
        # more people → shorter (60 h / (4 × 8) → 2 days), and the paint moves earlier
        r = await patch_task(c, sk["id"], crew_size=4, expected_revision=rev)
        assert r.status_code == 200, r.text
        assert r.json()["task"]["duration_days"] == 2
        d2 = by_name((await get(c)).json())
        assert d2["Боядисване с латекс"]["current_start"] < paint["current_start"]
        rev = r.json()["revision"]
        # stale revision → 409, nothing changed
        r = await patch_task(c, sk["id"], crew_size=1, expected_revision=rev - 1)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "SCHEDULE_CHANGED"
        # drag: a start no earlier than 2027-01-11 (a Monday); stretch: 6 days
        r = await patch_task(c, paint["id"], pinned_start="2027-01-11", duration_days=6,
                             expected_revision=rev)
        assert r.status_code == 200, r.text
        task = r.json()["task"]
        assert (task["current_start"], task["duration_days"]) == ("2027-01-11", 6)
        assert task["current_finish"] == "2027-01-18"
        rev = r.json()["revision"]
        # a cycle (шпакловка after боя, боя already after шпакловка) → 409, nothing changed
        before = await op.schedule_tasks.find_one({"id": sk["id"]}, {"_id": 0})
        r = await patch_task(c, sk["id"], expected_revision=rev,
                             predecessors=[{"predecessor_id": paint["id"], "type": "FS"}])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "DEPENDENCY_CYCLE"
        assert await op.schedule_tasks.find_one({"id": sk["id"]}, {"_id": 0}) == before
        assert (await get(c)).json()["schedule"]["revision"] == rev
        # invalid values → 400
        for bad in ({"crew_size": 0}, {"crew_size": "3"}, {"duration_days": 0},
                    {"pinned_start": "не е дата"}, {"work_type_id": "няма-такъв"}):
            r = await patch_task(c, sk["id"], expected_revision=rev, **bad)
            assert r.status_code == 400, (bad, r.text)
        assert len(await events(op, "schedule.task.update")) == 2
        ev = (await events(op, "schedule.task.update"))[-1]
        assert ev["structured_diff"]["after"]["pinned_start"] == "2027-01-11"
        # „Подреди автоматично“ clears the drag and the stretch
        r = await c.post("/api/projects/%s/schedule/auto-order" % P1, headers=hdr("admin-a"),
                         json={"expected_revision": rev})
        assert r.status_code == 200 and r.json()["tasks_reset"] >= 1
        p = by_name((await get(c)).json())["Боядисване с латекс"]
        assert p["pinned_start"] is None and p["duration_source"] != "manual"
    run(monkeypatch, scenario)


def test_07_catalog_rate_feeds_the_norm_and_regeneration_keeps_manual_choices(monkeypatch):
    async def scenario(c, op):
        r = await c.get("/api/schedule/work-types", headers=hdr("viewer-a", False))
        assert r.status_code == 200 and r.json()["catalog_seeded"] is False
        tiles = next(t for t in r.json()["items"] if t["name"] == "Плочки")
        r = await c.patch("/api/schedule/work-types/" + tiles["id"], headers=hdr("admin-a"),
                          json={"avg_hourly_rate": 15})
        assert r.status_code == 200, r.text
        assert r.json()["avg_hourly_rate"] == 15.0
        assert (await c.patch("/api/schedule/work-types/" + tiles["id"], headers=hdr("admin-a"),
                              json={"avg_hourly_rate": -1})).status_code == 400
        assert (await generate(c)).status_code == 200
        t = by_name((await get(c)).json())["Полагане на гранитогрес"]
        # Р176: the type's stored rate is kept but no longer feeds the norm; no profile has a
        # rate in this test → no norm, nothing invented
        assert (t["norm_source"], t["planned_hours"], t["norm_basis"]) == ("missing", None, "none")
        assert (await op.schedule_work_types.find_one({"name": "Плочки"}))["avg_hourly_rate"] == 15
        data = (await get(c)).json()
        mas = by_name(data)["Зидария с тухли 25 см"]
        r = await patch_task(c, mas["id"], crew_size=5, zone="Ет. 1",
                             expected_revision=data["schedule"]["revision"])
        assert r.status_code == 200
        # a second accepted offer: new tasks; the manual crew/zone stay; the archived type
        # is never deleted
        await op.offers.insert_one({"id": "off-acc2", "org_id": ORG_A, "project_id": P1,
                                    "offer_no": "OFF-0004", "status": "Accepted", "version": 1,
                                    "lines": [line("Почистване на обекта", 1, "lot", hpu=16)]})
        r = await generate(c)
        assert r.status_code == 200 and r.json()["tasks_created"] == 1
        mas2 = by_name((await get(c)).json())["Зидария с тухли 25 см"]
        assert (mas2["crew_size"], mas2["zone"]) == (5, "Ет. 1")
        r = await c.patch("/api/schedule/work-types/" + tiles["id"], headers=hdr("admin-a"),
                          json={"is_active": False})
        assert r.status_code == 200
        assert await op.schedule_work_types.count_documents({"name": "Плочки"}) == 1
        # the first offer withdrawn (no longer Accepted) → its tasks are deactivated, kept
        await op.offers.update_one({"id": "off-acc"}, {"$set": {"status": "Superseded"}})
        r = await generate(c)
        assert r.status_code == 200 and r.json()["tasks_deactivated"] == len(LINES)
        assert await op.schedule_tasks.count_documents({"active": False}) == len(LINES)
        # accepted again → the same tasks come back (not new ones), with the manual crew/zone
        await op.offers.update_one({"id": "off-acc"}, {"$set": {"status": "Accepted"}})
        r = await generate(c)
        assert r.status_code == 200, r.text
        assert (r.json()["tasks_reactivated"], r.json()["tasks_created"]) == (len(LINES), 0)
        assert await op.schedule_tasks.count_documents({"active": False}) == 0
        assert await op.schedule_tasks.count_documents({}) == len(LINES) + 1
        mas3 = by_name((await get(c)).json())["Зидария с тухли 25 см"]
        assert (mas3["crew_size"], mas3["zone"], mas3["inactive_reason"]) == (5, "Ет. 1", None)
        ev = (await events(op, "schedule.generate"))[-1]
        assert len(ev["structured_diff"]["tasks_reactivated"]) == len(LINES)
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ baseline
def test_08_baseline_is_immutable_and_versioned(monkeypatch):
    async def scenario(c, op):
        assert (await generate(c)).status_code == 200
        url = "/api/projects/%s/schedule/baselines" % P1
        r = await c.post(url, headers=hdr("admin-a"), json={})
        assert r.status_code == 400                                   # a reason is required
        r = await c.post(url, headers=hdr("admin-a"), json={"reason": "договорен график"})
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "REVISION_REQUIRED"
        rev = (await get(c)).json()["schedule"]["revision"]
        r = await c.post(url, headers=hdr("admin-a"),
                         json={"reason": "договорен график", "expected_revision": rev - 1})
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "SCHEDULE_CHANGED"
        assert await op.schedule_baselines.count_documents({}) == 0
        r = await c.post(url, headers=hdr("admin-a"),
                         json={"reason": "договорен график", "expected_revision": rev})
        assert r.status_code == 201, r.text
        b1 = r.json()
        assert (b1["version_no"], b1["reason"], b1["created_by"]) == (1, "договорен график",
                                                                     "admin-a")
        full1 = (await c.get(url + "/" + b1["id"], headers=hdr("acct-a", False))).json()
        # the current plan changes; the baseline does not
        data = (await get(c)).json()
        tid = by_name(data)["Зидария с тухли 25 см"]["id"]
        r = await patch_task(c, tid, pinned_start="2027-02-01",
                             expected_revision=data["schedule"]["revision"])
        assert r.status_code == 200
        assert (await c.get(url + "/" + b1["id"], headers=hdr("admin-a", False))).json() == full1
        assert by_name((await get(c)).json())["Зидария с тухли 25 см"]["current_start"] == \
            "2027-02-01"
        r = await c.post(url, headers=hdr("admin-a"), json={
            "reason": "анекс 1", "expected_revision": (await get(c)).json()["schedule"]["revision"]})
        assert r.status_code == 201 and r.json()["version_no"] == 2
        listed = (await c.get(url, headers=hdr("admin-a", False))).json()["items"]
        assert [b["version_no"] for b in listed] == [1, 2] and "snapshot" not in listed[0]
        assert (await get(c)).json()["schedule"]["baseline_count"] == 2
        assert len(await events(op, "schedule.baseline.create")) == 2
        # no route changes or deletes a baseline
        for method in ("put", "patch", "delete"):
            r = await getattr(c, method)(url + "/" + b1["id"], headers=hdr("admin-a"))
            assert r.status_code == 405, (method, r.status_code)
    run(monkeypatch, scenario)



# ═══════════════════════════════════════════════ review fixes (оркестратор, 08.12.2026)
def _keys(value):
    if isinstance(value, dict):
        out = set(value)
        for v in value.values():
            out |= _keys(v)
        return out
    if isinstance(value, list):
        out = set()
        for v in value:
            out |= _keys(v)
        return out
    return set()


@pytest.mark.parametrize("mode", ["off", "enforce"])
def test_09_the_rate_is_money_hidden_without_the_finance_right(monkeypatch, mode):
    """R20 / SEC-02 rule 5: norm × €/h = the labor price per unit that the offer hides from a
    non-finance role, and a person's rate is his pay. Owner / Admin / Accountant see the
    rates; the SiteManager who manages the project and the Viewer do not — in the catalog
    and in the schedule — while where the rate came from stays visible."""
    async def scenario(c, op):
        await seed_rates(op)
        types = (await c.get("/api/schedule/work-types", headers=hdr("admin-a", False))).json()
        tiles = next(t for t in types["items"] if t["name"] == "Плочки")
        r = await c.patch("/api/schedule/work-types/" + tiles["id"], headers=hdr("admin-a"),
                          json={"avg_hourly_rate": 15})
        assert r.status_code == 200, r.text
        assert (await generate(c)).status_code == 200
        for who in ("owner-a", "admin-a", "acct-a"):                 # finance: the rate
            wt = (await c.get("/api/schedule/work-types", headers=hdr(who, False))).json()
            assert wt["money_hidden"] is False
            assert next(t for t in wt["items"] if t["name"] == "Плочки")["avg_hourly_rate"] == 15.0
            sc = (await get(c, who=who)).json()
            assert sc["money_hidden"] is False and "avg_hourly_rate" in _keys(sc)
            assert by_name(sc)["Полагане на гранитогрес"]["rate_eur_h"] == 24.0
        for who in ("site-a", "viewer-a", "tech-a"):                  # no finance: no rate
            wt = (await c.get("/api/schedule/work-types", headers=hdr(who, False))).json()
            assert wt["money_hidden"] is True, who
            assert not _keys(wt) & {"avg_hourly_rate", "labor_unit_cost"}, who
            assert len(wt["items"]) == len(types["items"])          # the types themselves stay
        sc = (await get(c, who="site-a")).json()                    # the project's manager
        assert sc["money_hidden"] is True and sc["can_edit"] is True
        assert not _keys(sc) & {"avg_hourly_rate", "labor_unit_cost", "unit_price",
                                "line_total", "material_unit_cost", "rate_eur_h"}
        # the schedule itself is whole: hours, durations, the critical path; the origin of
        # the rate stays visible, the norm derived from it does not
        t = by_name(sc)["Полагане на гранитогрес"]
        assert (t["planned_hours"], t["norm_source"], t["norm_basis"]) == \
            (22.5, "company_rate", "company")                      # 18 €/u ÷ 24 €/h × 30
        assert "norm_hours_per_unit" not in t                       # derived from the rate
        assert by_name(sc)["Гипсова шпакловка"]["norm_hours_per_unit"] == 0.3   # the offer's
        fin = by_name((await get(c, who="acct-a")).json())["Полагане на гранитогрес"]
        assert (fin["norm_hours_per_unit"], fin["rate_eur_h"]) == (0.75, 24.0)
        # a worker rate is hidden too, the names of the assigned people are not
        data = (await get(c)).json()
        r = await patch_task(c, t["id"], assignee_ids=["tech-a"],
                             expected_revision=data["schedule"]["revision"])
        assert r.status_code == 200, r.text
        assert "rate_eur_h" not in r.text                           # the write answer neither
        t2 = by_name((await get(c, who="site-a")).json())["Полагане на гранитогрес"]
        assert (t2["norm_source"], t2["norm_basis"], t2["assignees"][0]["name"]) == \
            ("worker_rate", "assigned", "tech-a T")
        assert "norm_hours_per_unit" not in t2 and "rate_eur_h" not in t2
        # no 7777-style price of the offer line anywhere (the SEC-02 probe's marker)
        await op.offers.update_one({"id": "off-acc"}, {"$set": {
            "lines.0.unit_price": 7777.77, "lines.0.line_total": 77777.0,
            "lines.0.labor_unit_cost": 7777.0}})
        for who in ("site-a", "acct-a", "admin-a"):
            assert "7777" not in (await get(c, who=who)).text, who
    run(monkeypatch, scenario, mode)


def test_10_dates_holidays_quantities_and_lines_without_id(monkeypatch):
    async def scenario(c, op):
        # 5: the start of generate is bounded like every other date → 400, never a 500
        for bad in ("9999-12-31", "1999-12-31", "не е дата", 20261214):
            r = await generate(c, project_start=bad)
            assert r.status_code == 400, (bad, r.status_code, r.text)
        assert await op.project_schedules.count_documents({}) == 0
        # a broken planned_start on the project is skipped (today is used), never a 500
        await op.projects.update_one({"id": P1}, {"$set": {"planned_start": "9999-12-31"}})
        # 6: quantities with a decimal comma, negative / not a number; a line without id
        await op.offers.insert_one({
            "id": "off-q", "org_id": ORG_A, "project_id": P1, "offer_no": "OFF-0005",
            "status": "Accepted", "version": 1,
            "lines": [line("Шпакловка таван", "12,5", hpu=2.0),
                      line("Боя фасада", -3, hpu=0.5),
                      line("Мазилка цокъл", "abc", hpu=0.5),
                      {"activity_name": "Ред без id", "qty": 1, "labor_hours_per_unit": 1}]})
        r = await generate(c, project_start=None)
        assert r.status_code == 200, r.text
        assert (r.json()["tasks_created"], r.json()["lines_without_id"]) == (len(LINES) + 3, 1)
        data = (await get(c)).json()
        assert 2000 <= int(data["schedule"]["project_start"][:4]) <= 2100
        t = by_name(data)
        assert (t["Шпакловка таван"]["qty_status"], t["Шпакловка таван"]["planned_hours"]) == \
            ("ok", 25.0)
        for name in ("Боя фасада", "Мазилка цокъл"):
            assert (t[name]["qty_status"], t[name]["planned_hours"], t[name]["duration_days"]) == \
                ("invalid", None, 1), name
        plan = data["schedule"]["current_plan"]
        assert plan["qty_invalid_count"] == 2 and plan["total_planned_hours"] > 0
        # 4: the holidays reach past the plan's finish (a stretched bar still skips them)
        finish = plan["finish"]
        after = [h["date"] for h in data["calendar"]["holidays"] if h["date"] > finish]
        assert after, (finish, data["calendar"]["holidays"][-3:])
        rev = data["schedule"]["revision"]
        r = await c.patch("/api/projects/%s/schedule" % P1, headers=hdr("admin-a"),
                          json={"project_start": "2026-12-14", "expected_revision": rev})
        assert r.status_code == 200, r.text
        data = (await get(c)).json()
        hol = {h["date"] for h in data["calendar"]["holidays"]}
        assert data["schedule"]["current_plan"]["finish"] < "2027-03-03" and "2027-03-03" in hol
    run(monkeypatch, scenario)


# ═══════════════════════════════════════ Р176: the norm from the rate of the assigned people
def test_11_assigned_people_set_the_rate_and_the_crew(monkeypatch):
    async def scenario(c, op):
        await seed_rates(op)
        assert (await generate(c)).status_code == 200
        data = (await get(c)).json()
        tasks = by_name(data)
        g = tasks["Полагане на гранитогрес"]
        # nobody assigned → the company average of the ACTIVE people of ORG_A: (12+24+36)/3
        assert (g["norm_source"], g["norm_basis"], g["rate_eur_h"], g["planned_hours"]) == \
            ("company_rate", "company", 24.0, 22.5)
        # the manager gets the people he may assign: active users of his tenant only
        people = {p["id"]: p["name"] for p in data["people"]}
        assert {"tech-a", "site-a", "acct-a", "viewer-a"} <= set(people)
        assert "old-a" not in people and "admin-b" not in people
        assert "people" not in (await get(c, who="acct-a")).json()  # reads, does not manage

        async def assign(task, ids, who="admin-a", **more):
            rev = (await get(c)).json()["schedule"]["revision"]
            return await patch_task(c, task["id"], who=who, assignee_ids=ids,
                                    expected_revision=rev, **more)

        def now(name):
            async def _get():
                return by_name((await get(c)).json())[name]
            return _get()

        # one person: 18 €/u ÷ 12 €/h = 1.5 h/u × 30 = 45 h, crew 1
        r = await assign(g, ["tech-a"])
        assert r.status_code == 200, r.text
        t = await now("Полагане на гранитогрес")
        assert (t["norm_source"], t["norm_basis"], t["rate_eur_h"], t["planned_hours"],
                t["crew_size"]) == ("worker_rate", "assigned", 12.0, 45.0, 1)
        # two people: the mean 18 €/h → 30 h, crew 2 → 2 days
        assert (await assign(g, ["tech-a", "site-a"])).status_code == 200
        t = await now("Полагане на гранитогрес")
        assert (t["rate_eur_h"], t["planned_hours"], t["crew_size"], t["duration_days"]) == \
            (18.0, 30.0, 2, 2)
        assert [a["id"] for a in t["assignees"]] == ["tech-a", "site-a"]
        # assigned without a rate → the company average, the crew is still the people
        assert (await assign(g, ["viewer-a"])).status_code == 200
        t = await now("Полагане на гранитогрес")
        assert (t["norm_basis"], t["rate_eur_h"], t["planned_hours"], t["crew_size"]) == \
            ("company", 24.0, 22.5, 1)
        # the offer's norm wins over any rate; the crew = the three assigned
        sk = tasks["Гипсова шпакловка"]
        assert (await assign(sk, ["tech-a", "site-a", "acct-a"])).status_code == 200
        t = await now("Гипсова шпакловка")
        assert (t["norm_source"], t["norm_basis"], t["crew_size"], t["duration_days"]) == \
            ("offer", "none", 3, 3)                                   # 60 h / 24 h a day
        # crew_size while people are assigned → 400; clearing them gives it back
        rev = (await get(c)).json()["schedule"]["revision"]
        r = await patch_task(c, sk["id"], crew_size=5, expected_revision=rev)
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "CREW_FROM_ASSIGNEES"
        r = await assign(sk, [], crew_size=4)
        assert r.status_code == 200 and r.json()["task"]["crew_size"] == 4, r.text
        # forbidden: another tenant's user, an inactive one, too many, repeated, not text
        for bad in (["admin-b"], ["old-a"], ["няма-такъв"], ["tech-a"] * 2,
                    ["u%d" % i for i in range(21)], "tech-a", [7]):
            r = await assign(g, bad)
            assert r.status_code == 400, (bad, r.text)
            assert r.json()["detail"]["error_code"] == "INVALID_ASSIGNEES"
        assert (await now("Полагане на гранитогрес"))["assignee_ids"] == ["viewer-a"]
        # forbidden: only the manager assigns
        for who in ("tech-a", "viewer-a", "acct-a"):
            assert (await assign(g, ["tech-a"], who=who)).status_code == 403, who
        assert (await assign(g, ["tech-a"], who="site-a")).status_code == 200   # P1's manager
        ev = (await events(op, "schedule.task.update"))[-1]
        assert ev["structured_diff"]["after"]["assignee_ids"] == ["tech-a"]
        assert ev["structured_diff"]["before"]["assignee_ids"] == ["viewer-a"]
        # a baseline keeps its numbers; a changed profile rate shows at the next recalculation
        url = "/api/projects/%s/schedule/baselines" % P1
        rev = (await get(c)).json()["schedule"]["revision"]
        b = (await c.post(url, headers=hdr("admin-a"), json={"reason": "преди смяна на ставка",
                                                              "expected_revision": rev})).json()
        full = (await c.get(url + "/" + b["id"], headers=hdr("admin-a", False))).json()
        await op.employee_profiles.update_one({"user_id": "tech-a"}, {"$set": {"hourly_rate": 6}})
        rev = (await get(c)).json()["schedule"]["revision"]
        r = await c.post("/api/projects/%s/schedule/auto-order" % P1, headers=hdr("admin-a"),
                         json={"expected_revision": rev})
        assert r.status_code == 200, r.text
        t = await now("Полагане на гранитогрес")
        assert (t["rate_eur_h"], t["planned_hours"]) == (6.0, 90.0)          # 18 ÷ 6 × 30
        assert (await c.get(url + "/" + b["id"], headers=hdr("admin-a", False))).json() == full
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════ Р177: the table on the screen
async def post(c, path, who="admin-a", project=P1, key=None, **body):
    return await c.post("/api/projects/%s/schedule%s" % (project, path),
                        headers=hdr(who, key), json=body)


def test_12_new_task_take_out_and_bring_back(monkeypatch):
    """„+ Нова задача“, „✕“ and „Върни“: a task outside the offer with its own name and a
    stable № after the offer's lines; taken out with a reason — never deleted, links to it
    skipped, „Обнови от офертите“ does not bring it back; „Върни“ does."""
    async def scenario(c, op):
        assert (await generate(c)).status_code == 200
        data = (await get(c)).json()
        rev = data["schedule"]["revision"]
        nos = [t["row_no"] for t in data["tasks"]]
        assert nos == list(range(1, len(LINES) + 1))
        # the table follows the offer's order, not the start
        assert [t["line"]["activity_name"] for t in data["tasks"]] == [ln["activity_name"] for ln in LINES]
        wall = by_name(data)["Зидария с тухли 25 см"]
        r = await post(c, "/tasks", name="  Скеле — монтаж и демонтаж  ", person_days=6,
                       crew_size=2, predecessors=[{"predecessor_id": wall["id"], "type": "FS"}],
                       expected_revision=rev)
        assert r.status_code == 201, r.text
        new = r.json()["task"]
        assert new["name"] == "Скеле — монтаж и демонтаж"
        assert (new["duration_days"], new["crew_size"], new["person_days"]) == (3, 2, 6)
        assert new["effort_input"] == "person_days"
        assert new["current_start"] > wall["current_finish"]
        rev = r.json()["revision"]
        stored = await op.schedule_tasks.find_one({"id": new["id"]}, {"_id": 0})
        assert stored["source"]["kind"] == "manual" and stored["org_id"] == ORG_A
        # no type chosen → „Общи работи“ (outside the chain), never guessed from the name
        general = next(w for w in data["work_types"] if w.get("code") == "general")
        assert stored["work_type_id"] == general["id"] and stored["work_type_source"] == "fallback"
        data = (await get(c)).json()
        mine = next(t for t in data["tasks"] if t["id"] == new["id"])
        assert mine["row_no"] == len(LINES) + 1 and mine["norm_source"] == "manual"
        ev = (await events(op, "schedule.task.create"))[0]
        assert ev["structured_diff"]["after"]["name"] == "Скеле — монтаж и демонтаж"
        # a second manual task goes after the first; its name is edited in place
        r = await post(c, "/tasks", name="Извозване", duration_days=1, expected_revision=rev)
        assert r.status_code == 201, r.text
        second, rev = r.json()["task"]["id"], r.json()["revision"]
        r = await patch_task(c, second, name="Извозване на отпадъци", expected_revision=rev)
        assert r.status_code == 200 and r.json()["task"]["name"] == "Извозване на отпадъци"
        rev = r.json()["revision"]
        # the name of an offer task comes from the offer
        r = await patch_task(c, wall["id"], name="друго", expected_revision=rev)
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "NAME_FROM_OFFER"
        data = (await get(c)).json()
        assert [t["row_no"] for t in data["tasks"]][-2:] == [len(LINES) + 1, len(LINES) + 2]
        assert data["tasks"][-1]["id"] == second
        # ✕ the wall: a reason; never deleted; the scaffold's link to it is skipped
        r = await post(c, "/tasks/%s/deactivate" % wall["id"], reason="клиентът го прави сам",
                       expected_revision=rev)
        assert r.status_code == 200, r.text
        rev = r.json()["revision"]
        gone = await op.schedule_tasks.find_one({"id": wall["id"]}, {"_id": 0})
        assert (gone["active"], gone["inactive_reason"]) == (False, "manual_removed")
        assert gone["removed_reason"] == "клиентът го прави сам" and gone["removed_by"] == "admin-a"
        assert await op.schedule_tasks.count_documents({"project_id": P1}) == len(LINES) + 2
        data = (await get(c)).json()
        scaffold = next(t for t in data["tasks"] if t["id"] == new["id"])
        assert scaffold["current_start"] == "2026-12-14"            # no predecessor left
        assert next(t for t in data["tasks"] if t["id"] == wall["id"])["row_no"] == 1
        # a taken-out task is not edited, nor taken out twice
        r = await patch_task(c, wall["id"], crew_size=2, expected_revision=rev)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "TASK_INACTIVE"
        r = await post(c, "/tasks/%s/deactivate" % wall["id"], reason="пак", expected_revision=rev)
        assert r.status_code == 409
        # „Обнови от офертите“ does not bring it back; the manual tasks stay
        r = await generate(c, expected_revision=rev)
        assert r.status_code == 200, r.text
        assert r.json()["tasks_reactivated"] == 0 and r.json()["tasks_deactivated"] == 0
        rev = r.json()["revision"]
        assert (await op.schedule_tasks.find_one({"id": wall["id"]}))["active"] is False
        assert (await op.schedule_tasks.find_one({"id": second}))["active"] is True
        # „Върни“
        r = await post(c, "/tasks/%s/restore" % wall["id"], expected_revision=rev)
        assert r.status_code == 200, r.text
        assert r.json()["task"]["active"] is True and r.json()["task"]["inactive_reason"] is None
        rev = r.json()["revision"]
        data = (await get(c)).json()
        scaffold = next(t for t in data["tasks"] if t["id"] == new["id"])
        assert scaffold["current_start"] > by_name(data)["Зидария с тухли 25 см"]["current_finish"]
        r = await post(c, "/tasks/%s/restore" % wall["id"], expected_revision=rev)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "TASK_ACTIVE"
        assert len(await events(op, "schedule.task.deactivate")) == 1
        assert len(await events(op, "schedule.task.restore")) == 1
        # a task out because its offer is no longer accepted is not restored by hand
        await op.schedule_tasks.update_one({"id": second}, {"$set": {
            "active": False, "inactive_reason": "offer_not_accepted"}})
        r = await post(c, "/tasks/%s/restore" % second, expected_revision=rev)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "TASK_NOT_RESTORABLE"
    run(monkeypatch, scenario)


def test_13_days_person_days_and_finish_date(monkeypatch):
    """„Дни“, „Чов.дни“ and „Край“ on the table: one number per request; the field typed is
    remembered and a change of the people moves the other one."""
    async def scenario(c, op):
        assert (await generate(c)).status_code == 200
        data = (await get(c)).json()
        paint = by_name(data)["Боядисване с латекс"]
        rev = data["schedule"]["revision"]
        start = paint["current_start"]
        # „Край“ → the working days from the start to that date, inclusive (Fri → next Tue = 3)
        r = await patch_task(c, paint["id"], pinned_start="2027-01-15", expected_revision=rev)
        rev = r.json()["revision"]
        r = await patch_task(c, paint["id"], finish_date="2027-01-19", expected_revision=rev)
        assert r.status_code == 200, r.text
        t = r.json()["task"]
        assert (t["current_start"], t["current_finish"], t["duration_days"]) == \
            ("2027-01-15", "2027-01-19", 3)
        assert t["effort_input"] == "days" and t["person_days"] == 3 * t["crew_size"]
        rev = r.json()["revision"]
        # entered in days: more people → the person-days follow, the days stay
        r = await patch_task(c, paint["id"], crew_size=3, expected_revision=rev)
        t = r.json()["task"]
        assert (t["duration_days"], t["person_days"]) == (3, 9)
        rev = r.json()["revision"]
        # person-days → days = ⌈10 ÷ 3⌉ = 4
        r = await patch_task(c, paint["id"], person_days=10, expected_revision=rev)
        assert r.status_code == 200, r.text
        t = r.json()["task"]
        assert (t["duration_days"], t["effort_input"]) == (4, "person_days")
        rev = r.json()["revision"]
        # entered in person-days: assign 2 people → days = ⌈10 ÷ 2⌉ = 5
        r = await patch_task(c, paint["id"], assignee_ids=["tech-a", "site-a"],
                             expected_revision=rev)
        t = r.json()["task"]
        assert (t["crew_size"], t["duration_days"], t["person_days"]) == (2, 5, 10)
        rev = r.json()["revision"]
        stored = await op.schedule_tasks.find_one({"id": paint["id"]})
        assert stored["person_days_input"] == 10 and stored["duration_override_days"] == 5
        # back to days: the person-days follow the days again
        r = await patch_task(c, paint["id"], duration_days=2, expected_revision=rev)
        t = r.json()["task"]
        assert (t["duration_days"], t["person_days"], t["effort_input"]) == (2, 4, "days")
        rev = r.json()["revision"]
        ev = (await events(op, "schedule.task.update"))[-1]
        assert ev["structured_diff"]["before"]["effort_input"] == "person_days"
        assert ev["structured_diff"]["after"]["effort_input"] == "days"
        # refused: finish before the start, two ways at once, a bad number — nothing changes
        before = await op.schedule_tasks.find_one({"id": paint["id"]}, {"_id": 0})
        for bad, code in (({"finish_date": "2027-01-14"}, "INVALID_FINISH"),
                          ({"finish_date": "не е дата"}, "INVALID_FINISH"),
                          ({"duration_days": 2, "person_days": 4}, "ONE_EFFORT_FIELD"),
                          ({"person_days": 0}, "INVALID_PERSON_DAYS"),
                          ({"person_days": "5"}, "INVALID_PERSON_DAYS")):
            r = await patch_task(c, paint["id"], expected_revision=rev, **bad)
            assert r.status_code == 400 and r.json()["detail"]["error_code"] == code, (bad, r.text)
        assert await op.schedule_tasks.find_one({"id": paint["id"]}, {"_id": 0}) == before
        # null → back to the computed duration
        r = await patch_task(c, paint["id"], person_days=None, expected_revision=rev)
        assert r.json()["task"]["effort_input"] is None
        assert start   # the generated start was read
    run(monkeypatch, scenario)


def test_14_deadline_is_the_projects_end_date(monkeypatch):
    async def scenario(c, op):
        assert (await generate(c)).status_code == 200
        data = (await get(c))
        data = data.json()
        assert data["deadline"] is None
        assert data["schedule"]["current_plan"]["deadline_overrun_workdays"] == 0
        finish = data["schedule"]["current_plan"]["finish"]
        # the deadline: the project's „Крайна дата“, 3 working days before the plan's end
        await op.projects.update_one({"id": P1}, {"$set": {"end_date": "2026-12-18"}})
        data = (await get(c)).json()
        assert data["deadline"] == "2026-12-18"
        over = data["schedule"]["current_plan"]["deadline_overrun_workdays"]
        assert finish > "2026-12-18" and over > 0
        from app.services import schedule_calendar as cal
        assert over == cal.workdays_between(date(2026, 12, 19), date.fromisoformat(finish))
        # a later deadline → on time; a deadline read by a viewer too (not money)
        await op.projects.update_one({"id": P1}, {"$set": {"end_date": "2027-12-31T00:00:00"}})
        data = (await get(c, who="acct-a")).json()
        assert data["deadline"] == "2027-12-31"
        assert data["schedule"]["current_plan"]["deadline_overrun_workdays"] == 0
        # a broken stored date is no deadline, never a 500
        await op.projects.update_one({"id": P1}, {"$set": {"end_date": "9999-99-99"}})
        assert (await get(c)).json()["deadline"] is None
    run(monkeypatch, scenario)


def test_15_forbidden_new_take_out_bring_back(monkeypatch):
    async def scenario(c, op):
        assert (await generate(c)).status_code == 200
        data = (await get(c)).json()
        tid, rev = data["tasks"][0]["id"], data["schedule"]["revision"]
        # not a manager of the project → 403, nothing written
        for who in ("viewer-a", "tech-a", "acct-a"):
            assert (await post(c, "/tasks", who=who, name="Х", expected_revision=rev)).status_code == 403
            assert (await post(c, "/tasks/%s/deactivate" % tid, who=who, reason="х",
                               expected_revision=rev)).status_code == 403
            assert (await post(c, "/tasks/%s/restore" % tid, who=who,
                               expected_revision=rev)).status_code == 403
        # another tenant → 404
        assert (await post(c, "/tasks", who="admin-b", name="Х",
                           expected_revision=rev)).status_code == 404
        assert (await post(c, "/tasks/%s/deactivate" % tid, who="admin-b", reason="х",
                           expected_revision=rev)).status_code == 404
        # no name, a name too long, no reason, no key → refused
        for bad in ({"name": ""}, {"name": "   "}, {"name": "х" * 201}, {}):
            r = await post(c, "/tasks", expected_revision=rev, **bad)
            assert r.status_code == 400 and r.json()["detail"]["error_code"] == "INVALID_NAME", bad
        for bad in ({}, {"reason": ""}, {"reason": "   "}):
            r = await post(c, "/tasks/%s/deactivate" % tid, expected_revision=rev, **bad)
            assert r.status_code == 400 and r.json()["detail"]["error_code"] == "REASON_REQUIRED"
        assert (await post(c, "/tasks", key=False, name="Х", expected_revision=rev)).status_code == 428
        # a stale revision → 409; another tenant's user → 400
        r = await post(c, "/tasks", name="Х", expected_revision=rev - 1)
        assert r.status_code == 409
        r = await post(c, "/tasks", name="Х", assignee_ids=["admin-b"], expected_revision=rev)
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "INVALID_ASSIGNEES"
        r = await post(c, "/tasks", name="Х", finish_date="2027-01-01", expected_revision=rev)
        assert r.status_code == 400
        assert await op.schedule_tasks.count_documents({"source.kind": "manual"}) == 0
        assert (await op.schedule_tasks.find_one({"id": tid}))["active"] is True
        assert not await events(op, "schedule.task.create")
        assert not await events(op, "schedule.task.deactivate")
        # the SiteManager of the project may
        r = await post(c, "/tasks", who="site-a", name="Почистване на обекта", duration_days=1,
                       expected_revision=rev)
        assert r.status_code == 201, r.text
    run(monkeypatch, scenario)
