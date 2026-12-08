"""
Р171 (FLOW-048 §5) — „Умения“ through the HTTP routes.

Positive: confirm a level (the catalog seeds itself once), change it, remove it (active false,
the record kept), re-add it; every change writes a history row and the canonical AuditEvent with
who / old → new / reason; the suggestion from APPROVED reports of the last 24 months only, with
the 2/3 decay and the 100 cap, and it writes nothing; the catalog: add, rename, keywords,
deactivate (and a deactivated type stops classifying).
Forbidden: reading without the employee-card right (Viewer, another Technician), writing without
Owner/Admin (Accountant, SiteManager, the worker himself), another tenant (404), no
Idempotency-Key (428), a key reused for another body (409), invalid level / missing reason (400,
nothing written).

The writes run in one MongoDB transaction, so these tests need a disposable LOCAL replica set
(``W0_03_REAL_MONGO_URL``; skipped otherwise — CI's full gate provides it):

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27019/?directConnection=true' \\
        PYTHONPATH=. pytest tests/test_skill_01_api.py -q --noconftest -p no:cacheprovider

Names, ids and texts are invented.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone

import pytest

import tests.test_pay_01_payment_reversal as h
from tests.test_pay_01_payment_reversal import ORG_A, ORG_B, hdr
from tests.test_r0_05_pay_run_selected_only import _real_refusal

pytestmark = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")

WORKER = "tech-a"                       # a Technician of tenant A (the harness users)
SKILL_COLLS = ("skill_work_types", "worker_skills", "worker_skill_history", "audit_events")


def _days_ago(n):
    return (datetime.now(timezone.utc).date() - timedelta(days=n)).isoformat()


def _months_ago(n, extra_days=0):
    from app.services.worker_skills import months_back
    return (months_back(datetime.now(timezone.utc).date(), n) - timedelta(days=extra_days)).isoformat()


def _rep(rid, text, hours, day, status="APPROVED", org=ORG_A, worker=WORKER):
    return {"id": rid, "org_id": org, "worker_id": worker, "date": day, "hours": hours,
            "smr_type": text, "project_id": "prj-1", "status": status,
            "payroll_status": "none", "created_at": day + "T17:00:00"}


async def _seed(op):
    reports = [
        _rep("r1", "Боядисване стени", 8, _days_ago(10)),
        _rep("r2", "Боядисване таван", 8, _days_ago(9)),
        _rep("r3", "Боя врата", 8, _days_ago(8)),                       # „Боя“ before „врат“
        _rep("r4", "Боя", 100, _days_ago(7), status="DRAFT"),           # not approved → out
        _rep("r5", "Боя", 100, _days_ago(6), status="REJECTED"),        # not approved → out
        _rep("r6", "Шпакловка Q2", 450, _days_ago(30)),                 # → 100 (cap)
        _rep("r7", "Плочки баня", 120, _months_ago(12, 5)),             # 30 % → × 2/3 = 20
        _rep("r8", "Демонтаж на стена", 10, _days_ago(3)),              # 2.5 → 3
        _rep("r9", "разни", 5, _days_ago(2)),                           # → „Друго“
        _rep("r10", "Мазилка", 40, _months_ago(24, 5)),                 # older than 24 m → out
        _rep("r11", "Боя", 1000, _days_ago(4), org=ORG_B),              # another tenant
        _rep("r12", "Боя", 1000, _days_ago(4), worker="site-a"),        # another worker
    ]
    for r in reports:
        await op.employee_daily_reports.insert_one(r)
    # an old-format report (employee_id + day_entries[]), approved
    await op.employee_daily_reports.insert_one({
        "id": "old-1", "org_id": ORG_A, "employee_id": WORKER, "report_date": _days_ago(5),
        "approval_status": "APPROVED", "payroll_status": "none",
        "day_entries": [{"id": "e1", "project_id": "prj-1", "work_description": "Монтаж на врати",
                         "hours_worked": 6}]})


def run(monkeypatch, scenario, mode="off"):
    import httpx

    async def go():
        async with h._Dbs("real") as (op, sysdb):
            await h._bootstrap_indexes(op)
            await h._seed(op, sysdb)
            await _seed(op)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import worker_skills
            from app.services import worker_skills as svc
            svc._indexed.clear()
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            app.include_router(worker_skills.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://skills") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def put(c, type_id, who="admin-a", worker=WORKER, key=None, **body):
    return await c.put("/api/workers/%s/skills/%s" % (worker, type_id), headers=hdr(who, key),
                       json=body)


async def remove(c, type_id, who="admin-a", worker=WORKER, key=None, **body):
    return await c.post("/api/workers/%s/skills/%s/remove" % (worker, type_id),
                        headers=hdr(who, key), json=body)


async def get(c, path, who="admin-a"):
    return await c.get("/api" + path, headers=hdr(who, False))


async def counts(op):
    return {n: await op[n].count_documents({}) for n in SKILL_COLLS}


async def events(op, action):
    return await op.audit_events.find({"action": action}, {"_id": 0}).to_list(100)


# ═══════════════════════════════════════════════════════════════════ confirm / change / remove
def test_01_confirm_change_remove_readd_with_history_and_audit(monkeypatch):
    async def scenario(c, op):
        r = await get(c, "/skills/work-types")
        assert r.status_code == 200 and r.json()["catalog_seeded"] is False
        assert len(r.json()["items"]) == 24 and await op.skill_work_types.count_documents({}) == 0

        r = await put(c, "default:paint", level=60, reason="Проверен на обект", note="стени")
        assert r.status_code == 200, r.text
        skill = r.json()["skill"]
        assert (skill["level"], skill["note"], skill["active"], skill["work_type_name"]) == \
            (60, "стени", True, "Боя")
        assert await op.skill_work_types.count_documents({"org_id": ORG_A}) == 24   # seeded once
        paint_id = skill["work_type_id"]
        assert not paint_id.startswith("default:")

        r = await put(c, paint_id, level=75, reason="Добра работа на последния обект")
        assert r.status_code == 200 and r.json()["skill"]["level"] == 75
        assert r.json()["skill"]["note"] == "стени"                    # note kept when not sent

        r = await put(c, paint_id, level=75, reason="Пак")
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "NOTHING_TO_CHANGE"

        r = await remove(c, paint_id, reason="Вече не работи с боя")
        assert r.status_code == 200 and r.json()["skill"]["active"] is False
        listed = (await get(c, "/workers/%s/skills" % WORKER)).json()["skills"]
        assert listed == []
        raw = await op.worker_skills.find_one({"work_type_id": paint_id})
        assert raw is not None and raw["active"] is False and raw["level"] == 75   # not deleted

        r = await remove(c, paint_id, reason="отново")
        assert r.status_code == 404

        r = await put(c, paint_id, level=40, reason="Връща се")
        assert r.status_code == 200 and r.json()["skill"]["active"] is True

        hist = (await get(c, "/workers/%s/skills/history" % WORKER)).json()["items"]
        got = [(x["action"], x["old_level"], x["new_level"], x["reason"]) for x in hist]
        assert got == [("reactivate", None, 40, "Връща се"),
                       ("remove", 75, None, "Вече не работи с боя"),
                       ("update", 60, 75, "Добра работа на последния обект"),
                       ("create", None, 60, "Проверен на обект")]
        assert all(x["by"] == "admin-a" and x["at"] and x["by_name"] for x in hist)
        assert "idempotency_key" not in hist[0]

        for action, n in (("worker_skill.create", 1), ("worker_skill.update", 1),
                          ("worker_skill.remove", 1), ("worker_skill.reactivate", 1),
                          ("skills.work_types.seed", 1)):
            evs = await events(op, action)
            assert len(evs) == n, action
        ev = (await events(op, "worker_skill.update"))[0]
        assert ev["actor_id"] == "admin-a" and ev["tenant_id"] == ORG_A
        assert ev["reason"] == "Добра работа на последния обект"
        assert ev["structured_diff"]["level"] == {"old": 60, "new": 75}
    run(monkeypatch, scenario)


def test_02_validation_writes_nothing(monkeypatch):
    async def scenario(c, op):
        for body, code in (({"level": 101, "reason": "x"}, "INVALID_LEVEL"),
                           ({"level": -1, "reason": "x"}, "INVALID_LEVEL"),
                           ({"level": 50.5, "reason": "x"}, "INVALID_LEVEL"),
                           ({"level": "50", "reason": "x"}, "INVALID_LEVEL"),
                           ({"reason": "x"}, "INVALID_LEVEL"),
                           ({"level": 50}, "REASON_REQUIRED"),
                           ({"level": 50, "reason": "   "}, "REASON_REQUIRED")):
            before = await counts(op)
            r = await put(c, "default:paint", **body)
            assert r.status_code == 400, (body, r.text)
            assert r.json()["detail"]["error_code"] == code
            assert await counts(op) == before, body
        r = await remove(c, "default:paint")
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "REASON_REQUIRED"
        r = await put(c, "no-such-type", level=10, reason="x")
        assert r.status_code == 404
        r = await put(c, "default:paint", worker="nobody", level=10, reason="x")
        assert r.status_code == 404 and r.json()["detail"]["error_code"] == "WORKER_NOT_FOUND"
    run(monkeypatch, scenario)


def test_03_idempotency(monkeypatch):
    async def scenario(c, op):
        r = await c.put("/api/workers/%s/skills/default:paint" % WORKER,
                        headers=hdr("admin-a", False), json={"level": 10, "reason": "x"})
        assert r.status_code == 428
        assert await op.worker_skills.count_documents({}) == 0
        r1 = await put(c, "default:paint", key="k-1", level=10, reason="Първо")
        before = await counts(op)
        r2 = await put(c, "default:paint", key="k-1", level=10, reason="Първо")
        assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json()
        assert await counts(op) == before                              # replay wrote nothing
        r3 = await put(c, "default:paint", key="k-1", level=20, reason="Друго")
        assert r3.status_code == 409
        assert r3.json()["detail"]["error_code"] == "IDEMPOTENCY_KEY_REUSED"
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ rights
@pytest.mark.parametrize("mode", ["off", "enforce"])
def test_04_who_reads_and_who_writes(monkeypatch, mode):
    async def scenario(c, op):
        assert (await put(c, "default:paint", level=50, reason="Начало")).status_code == 200
        paths = ("/workers/%s/skills" % WORKER, "/workers/%s/skills/suggestions" % WORKER,
                 "/workers/%s/skills/history" % WORKER)
        # the employee card readers: Owner / Admin / Accountant / SiteManager, and himself
        for who in ("owner-a", "admin-a", "acct-a", "site-a", WORKER):
            for p in paths:
                r = await get(c, p, who)
                assert r.status_code == 200, (mode, who, p, r.text)
        assert (await get(c, paths[0], WORKER)).json()["can_edit"] is False
        assert (await get(c, paths[0], "owner-a")).json()["can_edit"] is True
        # no employee-card right
        for p in paths:
            assert (await get(c, p, "viewer-a")).status_code == 403, (mode, p)
            assert (await get(c, "/workers/site-a/skills", WORKER)).status_code == 403
        # writes: Owner / Admin only
        assert (await put(c, "default:paint", who="owner-a", level=55,
                          reason="Собственик")).status_code == 200
        before = await counts(op)
        for who in ("acct-a", "site-a", WORKER, "viewer-a"):
            assert (await put(c, "default:paint", who=who, level=99,
                              reason="опит")).status_code == 403, (mode, who)
            assert (await remove(c, "default:paint", who=who,
                                 reason="опит")).status_code == 403, (mode, who)
            r = await c.post("/api/skills/work-types", headers=hdr(who),
                             json={"name": "Скеле", "keywords": ["скеле"]})
            assert r.status_code == 403, (mode, who)
        assert await counts(op) == before
        r = await get(c, "/skills/work-types", WORKER)
        assert r.status_code == 200 and r.json()["can_edit"] is False
    run(monkeypatch, scenario, mode=mode)


def test_05_another_tenant_is_never_found(monkeypatch):
    async def scenario(c, op):
        r = await put(c, "default:paint", level=50, reason="A")
        paint_id = r.json()["skill"]["work_type_id"]
        before = await counts(op)
        for p in ("/workers/%s/skills" % WORKER, "/workers/%s/skills/suggestions" % WORKER,
                  "/workers/%s/skills/history" % WORKER):
            r = await get(c, p, "admin-b")
            assert r.status_code == 404, (p, r.text)
        r = await put(c, paint_id, who="admin-b", level=1, reason="B")
        assert r.status_code == 404
        r = await remove(c, paint_id, who="admin-b", reason="B")
        assert r.status_code == 404
        r = await c.patch("/api/skills/work-types/%s" % paint_id, headers=hdr("admin-b"),
                          json={"name": "Чуждо", "reason": "B"})
        assert r.status_code == 404
        # B's catalog is its own (virtual) one
        b = (await get(c, "/skills/work-types", "admin-b")).json()
        assert b["catalog_seeded"] is False and all(t["id"] != paint_id for t in b["items"])
        after = await counts(op)
        # B's PUT/PATCH seeded B's own catalog — nothing of A changed
        assert await op.worker_skills.count_documents({"org_id": ORG_B}) == 0
        assert after["worker_skill_history"] == before["worker_skill_history"]
        a = await op.skill_work_types.find_one({"id": paint_id})
        assert a["name"] == "Боя" and a["org_id"] == ORG_A
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ suggestion
def test_06_suggestion_from_approved_reports_only_and_read_only(monkeypatch):
    async def scenario(c, op):
        before = await counts(op)
        r = await get(c, "/workers/%s/skills/suggestions" % WORKER)
        assert r.status_code == 200, r.text
        data = r.json()
        assert await counts(op) == before                              # wrote nothing
        by = {i["name"]: i for i in data["items"]}
        assert set(by) == {"Боя", "Шпакловка", "Плочки", "Демонтаж/къртене", "Дограма/врати"}
        assert (by["Боя"]["hours"], by["Боя"]["suggested_percent"]) == (24.0, 6)
        assert by["Боя"]["last_date"] == _days_ago(8)
        assert (by["Шпакловка"]["suggested_percent"], by["Шпакловка"]["stale"]) == (100, False)
        assert (by["Плочки"]["hours"], by["Плочки"]["suggested_percent"],
                by["Плочки"]["stale"]) == (120.0, 20, True)
        assert by["Демонтаж/къртене"]["suggested_percent"] == 3
        assert (by["Дограма/врати"]["hours"], by["Дограма/врати"]["suggested_percent"]) == (6.0, 2)
        assert data["other"]["hours"] == 5.0 and data["other"]["label"] == "Друго"
        assert data["formula"] == {"full_hours": 400, "lookback_months": 24,
                                   "stale_after_months": 12, "stale_factor": "2/3",
                                   "decision": "Р171"}
        # a confirmed level is never changed by the suggestion
        await put(c, "default:paint", level=90, reason="Крум")
        await get(c, "/workers/%s/skills/suggestions" % WORKER)
        skills = (await get(c, "/workers/%s/skills" % WORKER)).json()["skills"]
        assert [(s["work_type_name"], s["level"]) for s in skills] == [("Боя", 90)]
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ catalog
def test_07_catalog_add_rename_keywords_deactivate_and_seed_once(monkeypatch):
    async def scenario(c, op):
        before = await counts(op)
        r = await c.post("/api/skills/work-types", headers=hdr("admin-a"),
                         json={"name": "Скеле", "keywords": ["скел"]})
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "REASON_REQUIRED"
        assert await counts(op) == before                               # nothing seeded either
        r = await c.post("/api/skills/work-types", headers=hdr("admin-a"),
                         json={"name": "Скеле", "keywords": ["скел"], "reason": "Ново на обекта"})
        assert r.status_code == 201, r.text
        new = r.json()
        assert new["active"] is True and new["code"].startswith("custom_")
        assert await op.skill_work_types.count_documents({}) == 25
        # seeding is idempotent: further writes never add the 24 again
        await c.post("/api/skills/work-types", headers=hdr("admin-a"),
                     json={"name": "Покриви", "keywords": ["покрив"], "reason": "Ново"})
        await put(c, "default:paint", level=10, reason="x")
        assert await op.skill_work_types.count_documents({}) == 26
        assert len(await events(op, "skills.work_types.seed")) == 1
        from app.services import worker_skills as svc
        from app.tenancy.data_access import TenantData
        tenant = TenantData.for_resolved_org(op, ORG_A)
        rows = await svc.ensure_catalog(tenant, {"id": "admin-a"}, None, "direct")
        assert len(rows) == 26 and await op.skill_work_types.count_documents({}) == 26

        r = await c.post("/api/skills/work-types", headers=hdr("admin-a"),
                         json={"name": "скеле", "keywords": [], "reason": "x"})
        assert r.status_code == 409
        for bad in (["("], ["(a+)+$"], [r"\bгк\b"]):                    # a regex → 400
            r = await c.post("/api/skills/work-types", headers=hdr("admin-a"),
                             json={"name": "Лошо", "keywords": bad, "reason": "x"})
            assert r.status_code == 400 and r.json()["detail"]["error_code"] == "INVALID_KEYWORDS"
        r = await c.patch("/api/skills/work-types/%s" % new["id"], headers=hdr("admin-a"),
                          json={"name": "Скеле и платформи", "keywords": ["скел", "платформ"]})
        assert r.status_code == 400 and r.json()["detail"]["error_code"] == "REASON_REQUIRED"
        r = await c.patch("/api/skills/work-types/%s" % new["id"], headers=hdr("admin-a"),
                          json={"name": "Скеле и платформи", "keywords": ["скел", "платформ"],
                                "reason": "По-точно име"})
        assert r.status_code == 200 and r.json()["name"] == "Скеле и платформи"
        ev = [e for e in await events(op, "skills.work_type.update")
              if e["entity_id"] == new["id"]][0]
        assert ev["reason"] == "По-точно име"
        assert ev["structured_diff"]["after"]["name"] == "Скеле и платформи"
        # „Боя“ made generic: „Боя врата“ / „Боядисване таван“ now go to the crafts
        paint = await op.skill_work_types.find_one({"code": "paint"})
        r = await c.patch("/api/skills/work-types/%s" % paint["id"], headers=hdr("admin-a"),
                          json={"generic": True, "reason": "Боята е обща"})
        assert r.status_code == 200 and r.json()["generic"] is True
        sugg = (await get(c, "/workers/%s/skills/suggestions" % WORKER)).json()
        by = {i["name"]: i["hours"] for i in sugg["items"]}
        assert (by["Боя"], by["Дограма/врати"], by["Гипсокартон/сухо"]) == (8.0, 14.0, 8.0)
        r = await c.patch("/api/skills/work-types/%s" % paint["id"], headers=hdr("admin-a"),
                          json={"generic": False, "reason": "Назад"})
        assert r.status_code == 200 and r.json()["generic"] is False
        # deactivating „Боя“: the type stays (never deleted) and stops classifying
        paint = await op.skill_work_types.find_one({"code": "paint"})
        r = await c.patch("/api/skills/work-types/%s" % paint["id"], headers=hdr("admin-a"),
                          json={"active": False, "reason": "Не се ползва"})
        assert r.status_code == 200 and r.json()["active"] is False
        cat = (await get(c, "/skills/work-types")).json()["items"]
        assert any(t["id"] == paint["id"] and t["active"] is False for t in cat)
        sugg = (await get(c, "/workers/%s/skills/suggestions" % WORKER)).json()
        assert "Боя" not in {i["name"] for i in sugg["items"]}
        # a NEW skill on a deactivated type is refused; the existing one is still listed
        r = await put(c, paint["id"], worker="site-a", level=10, reason="x")
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "WORK_TYPE_INACTIVE"
        updates = await events(op, "skills.work_type.update")
        assert len(updates) == 4 and all(e["reason"] for e in updates)
        creates = await events(op, "skills.work_type.create")
        assert len(creates) == 2 and all(e["reason"] for e in creates)
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ PR #106 review
def _old(rid, worker, day, entries, status="APPROVED"):
    return {"id": rid, "org_id": ORG_A, "employee_id": worker, "report_date": day,
            "approval_status": status, "payroll_status": "none", "day_entries": entries}


def _entry(text, hours, eid="e1"):
    return {"id": eid, "project_id": "prj-1", "work_description": text, "hours_worked": hours}


def test_08_old_format_beyond_5000_reports_and_junk_rows_never_fail(monkeypatch):
    """The worker's old-format lines are read even after 5000 other old reports of the tenant
    (the filter is in the query now); unapproved, older than 24 months and junk rows (no date,
    no day_entries, a non-object entry, text / NaN hours) are skipped — never a 500."""
    async def scenario(c, op):
        await op.employee_daily_reports.insert_many(
            [_old("bulk-%d" % i, "site-a", _days_ago(20), [_entry("Боя", 8)])
             for i in range(5001)])
        await op.employee_daily_reports.insert_many([
            _old("mine-1", WORKER, _days_ago(15), [_entry("Зидане с итонг", 16)]),
            _old("pend-1", WORKER, _days_ago(15), [_entry("Замазка", 100)], status="PENDING"),
            _old("ancient", WORKER, _months_ago(24, 5), [_entry("Замазка", 100)]),
            _old("nodate", WORKER, None, [_entry("Замазка", 100)]),
            _old("noentries", WORKER, _days_ago(14), None),
            _old("badentry", WORKER, _days_ago(13), ["Замазка", None]),
            _old("texthours", WORKER, _days_ago(12), [_entry("Замазка", "осем")]),
            _old("nanhours", WORKER, _days_ago(11), [_entry("Замазка", "nan")]),
            _rep("new-junk", "Замазка", "abc", _days_ago(10)),
        ])
        r = await get(c, "/workers/%s/skills/suggestions" % WORKER)
        assert r.status_code == 200, r.text
        by = {i["name"]: i for i in r.json()["items"]}
        assert (by["Зидария"]["hours"], by["Зидария"]["suggested_percent"]) == (16.0, 4)
        assert "Замазка" not in by
        assert by["Дограма/врати"]["hours"] == 6.0                     # old-1 of the seed
        assert by["Боя"]["hours"] == 24.0                              # bulk is another worker's
    run(monkeypatch, scenario)


def test_09_parallel_first_writes_are_200_or_409_never_500(monkeypatch):
    """Two first PUTs at once both try to seed the catalog; two PUTs of the same new skill at
    once both try to create it. Each answers 200 or 409 (CONCURRENT_CHANGE); the catalog is
    seeded once and there is one skill record."""
    async def scenario(c, op):
        rs = await asyncio.gather(
            put(c, "default:paint", level=40, reason="Първи"),
            put(c, "default:tiles", level=50, reason="Втори"),
            put(c, "default:paint", who="owner-a", level=60, reason="Трети"))
        codes = [r.status_code for r in rs]
        assert set(codes) <= {200, 409} and 200 in codes, [r.text for r in rs]
        for r in rs:
            if r.status_code == 409:
                assert r.json()["detail"]["error_code"] in ("CONCURRENT_CHANGE",
                                                            "IDEMPOTENCY_IN_PROGRESS")
        assert await op.skill_work_types.count_documents({"org_id": ORG_A}) == 24
        assert len(await events(op, "skills.work_types.seed")) == 1
        paint = await op.skill_work_types.find_one({"code": "paint"})
        assert await op.worker_skills.count_documents({"work_type_id": paint["id"]}) <= 1
    run(monkeypatch, scenario)
