"""
RC90 WP-16 — alarms, notifications, „⚠️ Проблем“ (FLOW-026).

Plan: ``docs/ops/MASTER_PLAN_90.md`` block WP-16. Acceptance:
  * a delivery nobody accepted for 24 h → ONE alarm at the managers, closed after the acceptance;
  * „Проблем“ from the phone → an alarm with the object and the photo;
  * „игнорирай“ without a reason → refusal;
  * a Worker sees neither other people's alarms nor an object he is not on;
  * another company sees nothing.

In-process FastAPI app, real JWTs, ``mongomock_motor`` always; with ``W0_03_REAL_MONGO_URL``
(a disposable LOCAL replica set) again against it with the production transaction runner.
Synthetic data only.

    PYTHONPATH=. pytest tests/test_wp16_01_alarms_notifications.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import importlib
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest

ORG, ORG_B = "ORG-WP16", "ORG-WP16-B"
P, P2, PB = "prj-wp16-p", "prj-wp16-p2", "prj-wp16-b"
STAFF = {"owner": "Owner", "admin": "Admin", "acc": "Accountant", "sm": "SiteManager", "sm2": "SiteManager",
         "tech": "Technician", "worker": "Worker", "worker2": "Worker", "driver": "Driver",
         "gone": "SiteManager"}
B_STAFF = {"b-owner": "Owner", "b-worker": "Worker"}
DB_PREFIX = "fixtest_wp16_"
NOW = datetime.now(timezone.utc)


def ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


def _real_refusal():
    from tests.test_w0_03c_real_mongo import _refusal
    return _refusal()


@pytest.fixture(params=["mongomock", pytest.param("real", marks=pytest.mark.skipif(
    bool(_real_refusal()), reason=_real_refusal() or "ok"))])
def backend(request):
    return request.param


class _Db:
    def __init__(self, backend):
        self.backend, self.client, self.name = backend, None, DB_PREFIX + uuid.uuid4().hex[:10]

    async def __aenter__(self):
        if self.backend == "real":
            from motor.motor_asyncio import AsyncIOMotorClient
            from tests.test_w0_03c_real_mongo import REAL_URL
            self.client = AsyncIOMotorClient(REAL_URL, serverSelectionTimeoutMS=5000)
        else:
            from mongomock_motor import AsyncMongoMockClient
            self.client = AsyncMongoMockClient()
        return self.client[self.name]

    async def __aexit__(self, *exc):
        if self.backend == "real":
            assert self.name.startswith(DB_PREFIX)
            await self.client.drop_database(self.name)
            self.client.close()


async def seed(op):
    for org in (ORG, ORG_B):
        await op.organizations.insert_one({"id": org, "name": org})
        await op.subscriptions.insert_one({"org_id": org, "plan_id": "enterprise", "status": "active"})
    for org, staff in ((ORG, STAFF), (ORG_B, B_STAFF)):
        for uid, role in staff.items():
            await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": uid != "gone",
                                       "email": uid + "@wp16.example", "first_name": uid.title(),
                                       "last_name": "Тест"})
    await op.projects.insert_many([
        {"id": P, "org_id": ORG, "name": "Обект Едно", "code": "P-1", "status": "Active"},
        {"id": P2, "org_id": ORG, "name": "Обект Две", "code": "P-2", "status": "Active"},
        {"id": PB, "org_id": ORG_B, "name": "Чужд обект", "code": "B-1", "status": "Active"}])
    for uid, pid in (("sm", P), ("gone", P), ("tech", P), ("worker", P), ("worker2", P2), ("sm2", P2)):
        await op.project_team.insert_one({"id": "pt-" + uid, "org_id": ORG, "project_id": pid, "user_id": uid,
                                          "role_in_project": STAFF[uid], "active": True})


def headers(uid, key=None):
    from app.deps.auth import create_token
    b = uid in B_STAFF
    role = B_STAFF[uid] if b else STAFF[uid]
    h = {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": ORG_B if b else ORG, "role": role})}
    if key is not None:
        h["Idempotency-Key"] = key
    return h


ROUTERS = ("alarms", "morning_briefing", "attendance")
SERVICES = ("project_lifecycle", "auth_tx", "site_receipt_match", "alarm_engine", "field_problem",
            "report_normalizer", "labor_cost_reader", "overhead_realtime", "media.registry",
            "deliveries.trips", "assets.custody", "assets.vehicles")


def run(monkeypatch, backend, scenario):
    import httpx
    from fastapi import FastAPI
    from app.master_data.deps import ENV_MODE
    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    mods = [importlib.import_module("app.routes." + r) for r in ROUTERS]
    for name in ["app.services." + s for s in SERVICES] + ["app.audit.store", "app.deps.media_acl"]:
        importlib.import_module(name)

    async def body():
        async with _Db(backend) as op:
            await seed(op)
            import app.db as appdb
            monkeypatch.setattr(appdb, "db", op)
            for mname, mod in list(sys.modules.items()):
                if mod is None or not (mname == "app" or mname.startswith("app.")):
                    continue
                cur = getattr(mod, "db", None)
                if cur is not None and "Database" in type(cur).__name__:
                    monkeypatch.setattr(mod, "db", op)
            if backend == "mongomock":
                from app.services import auth_tx

                async def no_session(_db, fn):
                    return await fn(None)
                monkeypatch.setattr(auth_tx, "run_in_transaction", no_session)
            app = FastAPI()
            for m in mods:
                app.include_router(m.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://wp16") as c:
                return await scenario(c, op)
    return asyncio.run(body())


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text)
    return r.json()


def refused(r, status, code):
    assert r.status_code == status, (r.status_code, r.text)
    detail = r.json()["detail"]
    assert detail["error_code"] == code, detail
    return detail


async def evaluate(org=ORG, now=None):
    from app.services.alarm_engine import evaluate_all_rules
    out = await evaluate_all_rules(org, now)
    assert out["failed_rules"] == 0, out
    return out


async def alarms(c, who="owner", **params):
    return ok(await c.get("/api/alarms", headers=headers(who), params={"status": "", **params}))["items"]


async def step(c, who, aid, what, **body):
    return await c.put("/api/alarms/%s/%s" % (aid, what), headers=headers(who), json=body)


async def notes(op, who, ntype="alarm"):
    return await op.notifications.find({"user_id": who, "type": ntype}, {"_id": 0}).to_list(None)


def trip(tid="trip-1", project=P, unloaded=None, org=ORG, driver="driver"):
    return {"id": tid, "org_id": org, "kind": "trip", "trip_number": "К-1", "status": "done",
            "driver_user_id": driver, "driver_name": "Шофьор", "project_ids": [project],
            "departed_at": ago(hours=30), "created_at": ago(hours=31),
            "stops": [{"project_id": project, "unloaded_at": unloaded or ago(hours=25)}],
            "lines": [{"request_id": "r1", "line_id": "l1", "project_id": project, "stage": "arrived"}]}


async def stage(op, tid, value):
    await op.deliveries.update_one({"id": tid}, {"$set": {"lines.0.stage": value}})


def media(fid, owner="worker", org=ORG, **kw):
    return {"id": fid, "org_id": org, "owner_user_id": owner, "filename": fid + ".jpg",
            "stored_filename": fid + ".jpg", "url": "/api/media/file/%s.jpg" % fid, "content_type": "image/jpeg",
            "file_size": 10, "context_type": None, "context_id": None, "relations": [],
            "created_at": ago(hours=1), **kw}


def line(lid, worker="worker", project=P, hours=8, status="Submitted", at=None):
    return {"id": lid, "org_id": ORG, "worker_id": worker, "worker_name": worker.title() + " Тест",
            "date": NOW.date().isoformat(), "project_id": project, "smr_type": "Мазилка", "hours": hours,
            "status": status, "submitted_at": at or ago(hours=1), "created_at": at or ago(hours=1)}


# ═══════════════════════════════════════════════════ 1. delivery: one alarm, closed after acceptance
def test_unaccepted_delivery_makes_one_alarm_and_the_acceptance_closes_it(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_many([trip(), trip("trip-2", P2, unloaded=ago(hours=5))])
        assert (await evaluate())["new_events"] == 1
        for _ in range(3):                              # every 15 minutes: the same alarm
            again = await evaluate()
            assert again["new_events"] == 0 and len(again["events"]) == 1
        rows = await op.alarm_events.find({}, {"_id": 0}).to_list(None)
        assert len(rows) == 1
        a = rows[0]
        assert (a["type"], a["severity"], a["site_id"], a["status"]) == ("delivery_unaccepted", "problem", P, "active")
        assert "Обект Едно: доставка К-1 чака приемане" in a["message"]
        assert set(a["recipient_ids"]) == {"owner", "admin", "sm"}         # not sm2 (P2), not the inactive one
        for who in ("owner", "admin", "sm"):
            n = await notes(op, who)
            assert len(n) == 1 and n[0]["data"]["link"] == "/portal/delivery" and n[0]["is_read"] is False
        for who in ("sm2", "tech", "worker", "driver", "acc", "gone"):
            assert await notes(op, who) == []

        # days later: trip-2 is late too; the first one is still ONE alarm and ONE notification
        assert (await evaluate(now=NOW + timedelta(hours=60)))["new_events"] == 1
        assert await op.alarm_events.count_documents({"site_id": P}) == 1
        assert len(await notes(op, "sm")) == 1

        await stage(op, "trip-1", "accepted")
        assert (await evaluate(now=NOW + timedelta(hours=61)))["resolved_events"] == 1
        a = await op.alarm_events.find_one({"id": a["id"]}, {"_id": 0})
        assert (a["status"], a["resolved_by"]) == ("resolved", "auto") and a["resolved_at"]
        assert "open_key" not in a
    run(monkeypatch, backend, scenario)


def test_the_threshold_and_the_switch_of_a_rule_decide(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_one(trip())
        rules = ok(await c.get("/api/alarm-rules", headers=headers("owner")))
        assert await op.alarm_rules.count_documents({}) == 0                # reading writes nothing
        by = {r["type"]: r for r in rules["items"]}
        assert set(by) == {"delivery_unaccepted", "report_pending", "over_8", "tool_overdue", "oil", "field_problem"}
        assert rules["levels"] == ["info", "warning", "problem", "critical", "blocking"]
        url = "/api/alarm-rules/" + by["delivery_unaccepted"]["id"]

        for who in ("acc", "sm", "tech", "worker"):
            assert (await c.put(url, headers=headers(who), json={"severity": "info"})).status_code == 403
            assert (await c.put(url + "/toggle", headers=headers(who))).status_code == 403
        r = ok(await c.put(url, headers=headers("admin"), json={
            "condition": {"threshold": 48, "metric": "amount_eur"}, "severity": "blocking",
            "notify_roles": ["Owner", "Technician"]}))
        assert r["condition"] == {"metric": "hours_since_unload", "operator": ">", "threshold": 48}
        assert (await evaluate())["new_events"] == 0                       # 25 h < 48 h
        ok(await c.put(url, headers=headers("owner"), json={"condition": {"threshold": 24}}))
        ev = (await evaluate())["events"][0]
        assert ev["severity"] == "blocking" and set(ev["recipient_ids"]) == {"owner", "tech"}
        assert (await notes(op, "tech"))[0]["data"]["link"] == "/portal/delivery"

        # switched off: nothing new, but the open one still closes when the cause is gone
        assert ok(await c.put(url + "/toggle", headers=headers("owner")))["is_active"] is False
        await op.deliveries.insert_one(trip("trip-3", P2))
        assert (await evaluate())["new_events"] == 0
        await stage(op, "trip-1", "accepted")
        assert (await evaluate())["resolved_events"] == 1

        for body, code in (({"condition": {"threshold": -1}}, "ALARM_RULE_THRESHOLD"),
                           ({"condition": {"threshold": "сто"}}, "ALARM_RULE_THRESHOLD"),
                           ({"severity": "huge"}, "ALARM_RULE_LEVEL"),
                           ({"notify_roles": ["Boss"]}, "ALARM_RULE_ROLE"), ({"name": " "}, "ALARM_RULE_NAME")):
            refused(await c.put(url, headers=headers("owner"), json=body), 422, code)
        refused(await c.put("/api/alarm-rules/" + by["oil"]["id"], headers=headers("owner"),
                            json={"condition": {"threshold": 5000}}), 422, "ALARM_RULE_THRESHOLD")
        refused(await c.put("/api/alarm-rules/%s/toggle" % by["field_problem"]["id"], headers=headers("owner")),
                409, "ALARM_RULE_ALWAYS_ON")
        refused(await c.delete(url, headers=headers("owner")), 409, "ALARM_RULE_BUILTIN")
        refused(await c.post("/api/alarm-rules", headers=headers("owner"), json={
            "name": "Втора", "type": "oil", "condition": {}}), 422, "ALARM_RULE_TYPE")
        assert (await c.put(url, headers=headers("b-owner"), json={"severity": "info"})).status_code == 404
        acts = [e["action"] for e in await op.audit_events.find({"entity_type": "alarm_rule"}).to_list(None)]
        assert acts == ["alarm_rule.updated", "alarm_rule.updated", "alarm_rule.toggled"]
        assert await op.alarm_rules.count_documents({}) == 1
    run(monkeypatch, backend, scenario)


def test_an_own_rule_is_made_and_deleted_with_an_audit_row(monkeypatch, backend):
    async def scenario(c, op):
        r = ok(await c.post("/api/alarm-rules", headers=headers("owner"), json={
            "name": "Бюджет > 80%", "type": "budget", "severity": "warning",
            "condition": {"metric": "burn_pct", "operator": ">", "threshold": 80}}), 201)
        await op.alarm_events.insert_one({"id": "e1", "org_id": ORG, "rule_id": r["id"], "status": "active",
                                          "type": "budget", "severity": "warning", "triggered_at": ago(hours=1),
                                          "message": "x", "context": {"entity_id": P}})
        ok(await c.delete("/api/alarm-rules/" + r["id"], headers=headers("owner")))
        e = await op.alarm_events.find_one({"id": "e1"})                    # kept, but not open for ever
        assert (e["status"], e["resolved_by"]) == ("resolved", "auto")
        acts = [x["action"] for x in await op.audit_events.find({"entity_id": r["id"]}).to_list(None)]
        assert acts == ["alarm_rule.created", "alarm_rule.deleted"]
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════ 2. levels and old records
def test_five_levels_old_records_are_read_without_a_migration(monkeypatch, backend):
    async def scenario(c, op):
        old = {"org_id": ORG, "rule_id": "old", "rule_name": "Стара", "type": "overtime", "site_id": P,
               "site_name": "Обект Едно", "message": "x", "status": "active",
               "context": {"metric_value": 1, "threshold": 0, "entity_id": "w", "entity_type": "worker"}}
        for i, sev in enumerate(("info", "warning", "critical", "strange")):
            await op.alarm_events.insert_one({**old, "id": "old-%d" % i, "severity": sev,
                                              "triggered_at": ago(hours=i)})
        for i, sev in enumerate(("problem", "blocking")):
            await op.alarm_events.insert_one({**old, "id": "new-%d" % i, "severity": sev,
                                              "triggered_at": ago(days=2 + i)})
        assert ok(await c.get("/api/alarms/count", headers=headers("owner"))) == {
            "info": 2, "warning": 1, "problem": 1, "critical": 1, "blocking": 1, "total": 6}
        dash = ok(await c.get("/api/alarms/dashboard", headers=headers("owner")))
        assert dash["by_severity"] == {"critical": 1, "warning": 1, "info": 2, "problem": 1, "blocking": 1}
        got = {a["id"]: a["severity"] for a in await alarms(c)}
        assert got["old-2"] == "critical" and got["old-3"] == "info"
        # the briefing: by level, not by the alphabet
        mb = ok(await c.get("/api/morning-briefing", headers=headers("owner")))
        assert [a["severity"] for a in mb["top_alarms"]] == ["blocking", "critical", "problem", "warning", "info"]
        assert mb["summary"]["critical_alarms"] == 2 and mb["open_alarms"]["open_count"] == 6
    run(monkeypatch, backend, scenario)


def test_an_old_open_alarm_is_adopted_and_its_repeats_closed(monkeypatch, backend):
    async def scenario(c, op):
        await op.alarm_rules.insert_one({"id": "r-ot", "org_id": ORG, "name": "Извънреден", "type": "overtime",
                                         "condition": {"operator": ">", "threshold": 0}, "severity": "warning",
                                         "is_active": True, "notify_roles": [], "cooldown_hours": 1,
                                         "auto_resolve": True})
        from app.services import alarm_engine
        state = {"on": True}

        async def fake(rule, org_id, now=None):
            if rule["id"] != "r-ot" or not state["on"]:
                return []
            return [alarm_engine.new_event(org_id, rule, "Иван: 5ч", now=NOW.isoformat(), entity_id="w1",
                                           entity_type="worker", metric_value=5)]
        monkeypatch.setattr(alarm_engine, "evaluate_rule", fake)
        for i in range(3):                               # what the old cooldown left behind
            await op.alarm_events.insert_one({
                "id": "e%d" % i, "org_id": ORG, "rule_id": "r-ot", "type": "overtime", "severity": "warning",
                "message": "стара", "status": "active", "triggered_at": ago(days=i),
                "context": {"entity_id": "w1"}})
        out = await evaluate()
        assert out["new_events"] == 0 and out["resolved_events"] == 2
        rows = {e["id"]: e for e in await op.alarm_events.find({}, {"_id": 0}).to_list(None)}
        assert [rows["e%d" % i]["status"] for i in range(3)] == ["active", "resolved", "resolved"]
        assert rows["e0"]["message"] == "Иван: 5ч" and rows["e0"]["triggered_at"] == ago(days=0)
        state["on"] = False
        assert (await evaluate())["resolved_events"] == 1
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════ 3. seen, solved, ignored, reopened
def test_ignore_needs_a_reason_is_audited_and_stays_quiet(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_one(trip())
        aid = (await evaluate())["events"][0]["id"]
        for body in ({}, {"reason": ""}, {"reason": "  "}, {"reason": None}):
            refused(await step(c, "owner", aid, "ignore", **body), 422, "ALARM_REASON_REQUIRED")
        assert (await op.alarm_events.find_one({"id": aid}))["status"] == "active"
        assert await op.audit_events.count_documents({"action": "alarm.ignored"}) == 0

        assert ok(await step(c, "sm", aid, "acknowledge"))["status"] == "acknowledged"
        assert [a["id"] for a in await alarms(c, status="open")] == [aid]    # seen is not solved
        done = ok(await step(c, "sm", aid, "ignore", reason="Техникът брои утре"))
        assert done["status"] == "ignored" and done["ignore_reason"] == "Техникът брои утре"
        ev = await op.audit_events.find_one({"action": "alarm.ignored"}, {"_id": 0})
        assert (ev["entity_id"], ev["reason"], ev["actor_id"], ev["source_flow"]) == \
            (aid, "Техникът брои утре", "sm", "FLOW-026")

        for _ in range(2):                               # the cause is there: no new alarm
            assert (await evaluate(now=NOW + timedelta(days=5)))["new_events"] == 0
        # the way back, with a reason
        refused(await step(c, "owner", aid, "reopen"), 422, "ALARM_REASON_REQUIRED")
        assert ok(await step(c, "owner", aid, "reopen", reason="Не е преброена"))["status"] == "active"
        ok(await step(c, "owner", aid, "ignore", reason="пак същото"))
        # the cause goes away and comes back → a NEW alarm, the ignored one stays in the history
        await stage(op, "trip-1", "accepted")
        await evaluate()
        await stage(op, "trip-1", "arrived")
        assert (await evaluate())["new_events"] == 1
        assert sorted(a["status"] for a in await alarms(c)) == ["active", "ignored"]
    run(monkeypatch, backend, scenario)


def test_solved_by_hand_comes_back_only_after_the_pause(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_one(trip())
        aid = (await evaluate())["events"][0]["id"]
        r = ok(await step(c, "owner", aid, "resolve", notes="Обадих се"))
        assert (r["status"], r["resolved_by"], r["resolve_notes"]) == ("resolved", "owner", "Обадих се")
        ok(await step(c, "owner", aid, "resolve"))                           # twice is not an error
        assert await op.audit_events.count_documents({"action": "alarm.resolved"}) == 1
        refused(await step(c, "owner", aid, "ignore", reason="късно е"), 409, "ALARM_ALREADY_CLOSED")
        assert (await evaluate())["new_events"] == 0
        back = await evaluate(now=NOW + timedelta(hours=26))
        assert back["new_events"] == 1 and back["events"][0]["reopened_from"] == aid
    run(monkeypatch, backend, scenario)


def test_the_index_refuses_a_second_open_alarm(monkeypatch, backend):
    if backend == "mongomock":
        pytest.skip("mongomock has no partial unique index")

    async def scenario(c, op):
        from pymongo.errors import DuplicateKeyError
        from app.services.alarm_engine import ensure_alarm_indexes_for_installation
        for i in range(2):                               # old rows without a key do not collide
            await op.alarm_events.insert_one({"id": "o%d" % i, "org_id": ORG, "status": "resolved"})
        assert (await ensure_alarm_indexes_for_installation(op, op))[0]["ok"] is True
        await op.alarm_events.insert_one({"id": "a", "org_id": ORG, "open_key": "r:1"})
        await op.alarm_events.insert_one({"id": "b", "org_id": ORG_B, "open_key": "r:1"})
        with pytest.raises(DuplicateKeyError):
            await op.alarm_events.insert_one({"id": "c", "org_id": ORG, "open_key": "r:1"})
        # five evaluations at the same moment
        await op.deliveries.insert_one(trip())
        got = await asyncio.gather(*(evaluate() for _ in range(5)))
        assert sum(g["new_events"] for g in got) == 1
        # reopening a closed one while the same cause has an open alarm
        aid = (await alarms(c, status="active"))[0]["id"]
        ok(await step(c, "owner", aid, "resolve"))
        assert (await evaluate(now=NOW + timedelta(hours=26)))["new_events"] == 1
        refused(await step(c, "owner", aid, "reopen", reason="отново"), 409, "ALARM_OPEN")
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════ 4. the other rules
def test_waiting_reports_make_one_alarm_per_object(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_daily_reports.insert_many([
            line("l1", at=ago(hours=30)), line("l2", worker="tech", at=ago(hours=60)), line("l3", at=ago(hours=2)),
            line("l4", project=P2, at=ago(hours=40), status="APPROVED"),
            {**line("l5", project=P2, status="LatePending"), "submitted_at": None,
             "late_requested_at": ago(hours=50), "date": "2026-01-05"},
            # the old format: one report, several objects
            {"id": "old-1", "org_id": ORG, "employee_id": "worker2", "report_date": "2026-01-06",
             "approval_status": "Submitted", "created_at": ago(hours=72), "day_entries": [
                 {"id": "e1", "project_id": P2, "hours_worked": 8}]}])
        by = {e["site_id"]: e for e in (await evaluate())["events"] if e["type"] == "report_pending"}
        assert set(by) == {P, P2}
        assert by[P]["message"] == "Обект Едно: 2 отчета чакат проверка от 2 дни"
        assert by[P2]["message"] == "Обект Две: 2 отчета чакат проверка от 3 дни"
        assert "sm2" in by[P2]["recipient_ids"] and "sm" not in by[P2]["recipient_ids"]
        await op.employee_daily_reports.update_many({"id": {"$in": ["l1", "l2"]}}, {"$set": {"status": "APPROVED"}})
        await evaluate()
        assert [a["status"] for a in await alarms(c, type="report_pending", site_id=P)] == ["resolved"]
        assert [a["status"] for a in await alarms(c, type="report_pending", site_id=P2)] == ["active"]
    run(monkeypatch, backend, scenario)


def test_over_8_hours_a_day_across_objects_until_reviewed(monkeypatch, backend):
    async def scenario(c, op):
        day = NOW.date().isoformat()
        await op.employee_daily_reports.insert_many([
            line("a1", hours=6), line("a2", hours=4, project=P2), line("b1", worker="tech", hours=8),
            line("c1", worker="worker2", hours=9, status="REJECTED"),
            line("d1", worker="owner", hours=11, status="APPROVED")])        # ⚡ of the Owner: already checked
        out = [e for e in (await evaluate())["events"] if e["type"] == "over_8"]
        assert [e["context"]["entity_id"] for e in out] == ["worker:" + day]
        assert out[0]["message"] == "Worker Тест: 10 ч. за %s — над 8 ч., чака проверка" % day
        assert sorted(out[0]["site_ids"]) == [P, P2] and set(out[0]["recipient_ids"]) == {"owner", "admin"}
        # the manager of one of the two objects sees it without the other object
        a = (await alarms(c, "sm", type="over_8"))[0]
        assert a["site_ids"] == [P] and a["site_name"] in (None, "Обект Едно")
        assert not {"recipient_ids", "open_key", "direct"} & set(a)
        await op.employee_daily_reports.update_many({"worker_id": "worker"}, {"$set": {"status": "APPROVED"}})
        await evaluate()
        assert [a["status"] for a in await alarms(c, type="over_8")] == ["resolved"]
    run(monkeypatch, backend, scenario)


def test_tools_past_their_date_and_cars_near_the_oil_change(monkeypatch, backend):
    async def scenario(c, op):
        await op.asset_items.insert_many([{"id": "it-1", "org_id": ORG, "name": "Перфоратор"},
                                          {"id": "it-2", "org_id": ORG, "name": "Бус"}])
        await op.asset_units.insert_one({"id": "u-1", "org_id": ORG, "item_id": "it-1", "is_active": True})
        for i, km in enumerate((109400, 100500, 111000)):   # next change at 110000
            await op.asset_units.insert_one({
                "id": "v-%d" % i, "org_id": ORG, "kind": "vehicle", "item_id": "it-2", "is_active": True,
                "plate": "T%04dTT" % i, "km": km, "oil": {"last_km": 100000, "interval_km": 10000}})
        due = (NOW - timedelta(days=3)).date().isoformat()
        await op.asset_custody.insert_one({
            "id": "cu-1", "org_id": ORG, "unit_id": "u-1", "status": "accepted", "recipient_type": "user",
            "custodian_user_id": "worker", "due_back_at": due, "given_at": ago(days=9)})
        by = {}
        for e in (await evaluate())["events"]:
            by.setdefault(e["type"], []).append(e)
        tool = by["tool_overdue"][0]
        assert tool["message"].startswith("Перфоратор: връщането е просрочено с ") and "Worker" in tool["message"]
        assert set(tool["recipient_ids"]) == {"owner", "admin", "worker"}
        links = {n["data"]["alarm_type"]: n["data"]["link"] for n in await notes(op, "owner")}
        assert links == {"tool_overdue": "/assets/units/u-1", "oil": "/assets/vehicles"}
        assert [n["data"]["link"] for n in await notes(op, "worker")] == ["/tech/tools"]
        oil = {e["context"]["entity_id"]: e for e in by["oil"]}
        assert set(oil) == {"v-0", "v-2"}                                    # 9500 km left is fine
        assert "смяна на масло след 600 км" in oil["v-0"]["message"] and oil["v-0"]["severity"] == "warning"
        assert "просрочена с 1000 км" in oil["v-2"]["message"] and oil["v-2"]["severity"] == "problem"

        # seen at „Внимание“, then it gets worse → the same alarm, new again, told once more
        ok(await step(c, "owner", oil["v-0"]["id"], "acknowledge"))
        before = len(await notes(op, "owner"))
        await op.asset_units.update_one({"id": "v-0"}, {"$set": {"km": 110050}})
        for _ in range(2):
            assert (await evaluate())["new_events"] == 0
        a = await op.alarm_events.find_one({"id": oil["v-0"]["id"]})
        assert (a["status"], a["severity"]) == ("active", "problem")
        assert len(await notes(op, "owner")) == before + 1
        # changed the oil, brought the tool back
        await op.asset_units.update_many({"kind": "vehicle"}, {"$set": {"oil.last_km": 111000}})
        await op.asset_custody.update_one({"id": "cu-1"}, {"$set": {"status": "returned"}})
        assert (await evaluate())["resolved_events"] == 3
    run(monkeypatch, backend, scenario)


def test_a_failing_rule_closes_nothing_and_the_others_run(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_one(trip())
        await op.employee_daily_reports.insert_one(line("l1", at=ago(hours=30)))
        await evaluate()
        from app.services import alarm_engine, alarm_sources

        async def boom(*_a):
            raise RuntimeError("db")
        monkeypatch.setitem(alarm_sources.SOURCES, "delivery_unaccepted", boom)
        await op.employee_daily_reports.update_one({"id": "l1"}, {"$set": {"status": "APPROVED"}})
        out = await alarm_engine.evaluate_all_rules(ORG)
        assert out["failed_rules"] == 1 and out["resolved_events"] == 1
        assert [a["type"] for a in await alarms(c, status="active")] == ["delivery_unaccepted"]
    run(monkeypatch, backend, scenario)


def test_the_background_job_visits_every_company_apart(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_many([trip(), trip("trip-b", PB, org=ORG_B)])
        from app.services.alarm_engine import run_alarm_jobs
        out = await run_alarm_jobs()
        assert (out["tenants"], out["new"], out["failed"]) == (2, 2, 0)
        for who, site in (("owner", P), ("b-owner", PB)):
            assert [a["site_id"] for a in await alarms(c, who)] == [site]
            assert len(await notes(op, who)) == 1
        aid = (await alarms(c, "b-owner"))[0]["id"]
        for what in ("acknowledge", "resolve", "ignore", "reopen"):
            assert (await step(c, "owner", aid, what, reason="чужда е")).status_code == 404
        assert (await c.get("/api/alarms/" + aid, headers=headers("owner"))).status_code == 404
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════ 5. „⚠️ Проблем“ from the phone
async def problem(c, who="worker", key=None, **over):
    body = {"project_id": P, "text": "Тече вода от тавана", "file_ids": [], **over}
    return await c.post("/api/field-problems", headers=headers(who, key or uuid.uuid4().hex), json=body)


async def sites(c, who):
    r = ok(await c.get("/api/field-problems/sites", headers=headers(who)))
    return sorted(p["id"] for p in r["items"])


def test_a_problem_from_the_phone_is_an_alarm_with_the_object_and_the_photo(monkeypatch, backend):
    async def scenario(c, op):
        await op.media_files.insert_one(media("ph-1", category="defect"))
        a = ok(await problem(c, key="k1", file_ids=["ph-1"]), 201)
        assert ok(await problem(c, key="k1", file_ids=["ph-1"]), 201)["id"] == a["id"]      # sent twice
        refused(await problem(c, key="k1", text="друго нещо"), 409, "IDEMPOTENCY_KEY_REUSED")
        assert await op.alarm_events.count_documents({}) == 1
        row = await op.alarm_events.find_one({}, {"_id": 0})
        assert (row["type"], row["severity"], row["site_id"], row["file_ids"], row["reported_by"]) == \
            ("field_problem", "problem", P, ["ph-1"], "worker")
        assert row["note"] == "Тече вода от тавана" and set(row["recipient_ids"]) == {"owner", "admin", "sm"}
        f = await op.media_files.find_one({"id": "ph-1"}, {"_id": 0})
        assert [(r["type"], r["id"]) for r in f["relations"]] == [("project", P)]
        n = (await notes(op, "sm"))[0]
        assert n["data"]["link"] == "/alarms?alarm=" + a["id"] and "Обект Едно" in n["message"]
        assert await op.audit_events.count_documents({"action": "alarm.field_problem_reported"}) == 1

        # the rules never touch it: only a person closes it
        await evaluate()
        assert (await alarms(c, "sm", status="active"))[0]["id"] == a["id"]
        ok(await step(c, "sm", a["id"], "resolve", notes="Спряна вода"))
        back = await notes(op, "worker", "alarm_answer")
        assert len(back) == 1 and back[0]["title"] == "Проблемът е решен" and "Спряна вода" in back[0]["message"]
        assert back[0]["data"]["link"] == "/portal/problem?alarm=" + a["id"]
        mine = await alarms(c, "worker", mine=True)
        assert [(x["status"], x["can_act"]) for x in mine] == [("resolved", False)]
    run(monkeypatch, backend, scenario)


def test_a_problem_is_refused_for_a_foreign_object_photo_or_role(monkeypatch, backend):
    async def scenario(c, op):
        await op.media_files.insert_many([media("ph-other", owner="tech"), media("ph-b", org=ORG_B),
                                          media("ph-arch", status="archived")])
        for pid in (P2, PB, "nope"):
            refused(await problem(c, project_id=pid), 404, "PROBLEM_SITE_NOT_FOUND")
        for fid in ("ph-other", "ph-b", "ph-arch", "none"):
            refused(await problem(c, file_ids=[fid]), 404, "PROBLEM_FILE_NOT_FOUND")
        refused(await problem(c, text="  "), 422, "PROBLEM_TEXT_REQUIRED")
        refused(await problem(c, text="x" * 2001), 422, "PROBLEM_TEXT_TOO_LONG")
        refused(await problem(c, who="acc"), 403, "PROBLEM_FORBIDDEN")
        r = await c.post("/api/field-problems", headers=headers("worker"), json={"project_id": P, "text": "без ключ"})
        assert r.status_code == 428
        assert await op.alarm_events.count_documents({}) == 0 and await op.notifications.count_documents({}) == 0

        assert await sites(c, "worker") == [P] and await sites(c, "sm2") == [P2] and await sites(c, "acc") == []
        assert await sites(c, "owner") == [P, P2] and await sites(c, "b-worker") == []
        assert await sites(c, "driver") == []
        refused(await problem(c, who="driver"), 404, "PROBLEM_SITE_NOT_FOUND")
        await op.deliveries.insert_one(trip())                               # he drives there
        assert await sites(c, "driver") == [P]
        ok(await problem(c, who="driver"), 201)
        # a membership that ended yesterday is not a membership
        await op.project_team.update_one({"id": "pt-worker"}, {"$set": {
            "to_date": (NOW - timedelta(days=1)).date().isoformat()}})
        assert await sites(c, "worker") == []
        refused(await problem(c), 404, "PROBLEM_SITE_NOT_FOUND")
        await op.projects.update_one({"id": P}, {"$set": {"status": "Archived"}})
        assert await sites(c, "tech") == [] and await sites(c, "owner") == [P2]
    run(monkeypatch, backend, scenario)


def test_the_offline_type_goes_the_same_way(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import offline_sync
        user = {"id": "worker", "org_id": ORG, "role": "Worker", "first_name": "Worker", "last_name": "Тест"}
        env = {"idempotency_key": str(uuid.uuid4()), "local_id": str(uuid.uuid4()), "project_id": P,
               "captured_at": ago(hours=3), "payload": {"project_id": P, "text": "Паднала оградата"}}
        run_it = offline_sync.HANDLERS["field.problem"]
        a, b = await run_it(user, env, {}), await run_it(user, env, {})
        assert a["entity_id"] == b["entity_id"] and await op.alarm_events.count_documents({}) == 1
        row = await op.alarm_events.find_one({})
        assert row["offline"]["captured_at"] == env["captured_at"]
        assert "field.problem" in offline_sync.CONFIRM_HANDLERS
        assert not offline_sync.is_online_only("field.problem")
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════ 6. who sees what
def test_a_worker_sees_only_what_is_his(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_many([trip(), trip("trip-2", P2)])
        await evaluate()
        ok(await problem(c, "tech", text="На техника"), 201)
        mine = ok(await problem(c, "worker", text="Мое е"), 201)["id"]
        ok(await problem(c, "worker2", project_id=P2, text="На друг"), 201)

        async def seen(who):
            return {a.get("note") or a["type"] for a in await alarms(c, who)}
        assert await seen("worker") == {"Мое е"} and await seen("driver") == set()
        assert await seen("tech") == {"Мое е", "На техника", "delivery_unaccepted"}
        assert {a["site_id"] for a in await alarms(c, "tech")} == {P}
        assert {a["site_id"] for a in await alarms(c, "sm")} == {P}
        assert {a["site_id"] for a in await alarms(c, "sm2")} == {P2}
        assert len(await alarms(c, "owner")) == len(await alarms(c, "acc")) == 5
        assert await alarms(c, "b-owner") == [] == await alarms(c, "b-worker")

        for aid in [a["id"] for a in await alarms(c, "owner") if a["id"] != mine]:
            assert (await c.get("/api/alarms/" + aid, headers=headers("worker"))).status_code == 404
            for what in ("acknowledge", "resolve", "ignore", "reopen"):
                assert (await step(c, "worker", aid, what, reason="аз")).status_code == 404
        # his own: he sees it, but closing it is for the manager
        for who in ("worker", "tech"):
            refused(await step(c, who, mine, "resolve"), 403, "ALARM_ACTION_FORBIDDEN")
        for path in ("/api/alarms", "/api/alarms/dashboard", "/api/morning-briefing/compact"):
            text = (await c.get(path, headers=headers("worker"), params={"status": ""})).text
            assert "На техника" not in text and "На друг" not in text, path
        dash = ok(await c.get("/api/alarms/dashboard", headers=headers("worker")))
        assert [s["site_id"] for s in dash["by_site"]] == [P] and dash["by_type"] == {"field_problem": 1}
        assert ok(await c.get("/api/alarms/count", headers=headers("worker")))["total"] == 1
        for who in ("worker", "sm"):
            assert (await c.post("/api/alarms/evaluate", headers=headers(who))).status_code == 403
        assert ok(await c.post("/api/alarms/evaluate", headers=headers("owner")))["new_events"] == 0
    run(monkeypatch, backend, scenario)


def test_no_amount_reaches_a_field_role(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import notify
        from app.services.alarm_engine import recipients
        from app.tenancy.data_access import TenantData
        tenant = TenantData.for_resolved_org(op, ORG)
        await notify.send(tenant, ["owner", "tech", "gone", "b-owner"], ntype="alarm", subject="s",
                          title="Бюджет", message="Обект: 1200 € над бюджета", link="/alarms")
        assert "1200" in (await notes(op, "owner"))[0]["message"]
        n = await notes(op, "tech")
        assert len(n) == 1 and "1200" not in json.dumps(n, ensure_ascii=False)
        assert await notes(op, "gone") == [] and await notes(op, "b-owner") == []
        # an amount or a percent in the text of a report, read by the manager of the object
        ok(await problem(c, text="Счупихме стъкло за 300 лв"), 201)
        ok(await problem(c, text="Стената е 80% мокра"), 201)
        got = await alarms(c, "sm")
        assert "300" not in json.dumps([[a["note"], a["message"]] for a in got], ensure_ascii=False)
        assert "Стената е 80% мокра" in {a["note"] for a in got}
        assert {a["note"] for a in await alarms(c, "worker")} == {"Счупихме стъкло за 300 лв", "Стената е 80% мокра"}
        # a money alarm never goes to a role without the finance right, whatever the rule says
        assert await recipients(tenant, {"notify_roles": ["SiteManager", "Technician", "Accountant"]},
                                {"type": "budget", "site_id": P}) == ["acc"]
    run(monkeypatch, backend, scenario)


def test_one_notification_is_read_only_by_its_owner(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_one(trip())
        await evaluate()
        n = (await notes(op, "sm"))[0]["id"]
        assert (await c.post("/api/notifications/%s/read" % n, headers=headers("owner"))).status_code == 404
        ok(await c.post("/api/notifications/%s/read" % n, headers=headers("sm")))
        assert ok(await c.get("/api/notifications/my", headers=headers("sm")))["unread_count"] == 0
        assert ok(await c.get("/api/notifications/my", headers=headers("owner")))["unread_count"] == 1
    run(monkeypatch, backend, scenario)


def test_the_briefing_shows_the_open_alarms_of_the_reader(monkeypatch, backend):
    async def scenario(c, op):
        await op.deliveries.insert_many([trip(), trip("trip-2", P2)])
        await evaluate()
        ok(await step(c, "sm", (await alarms(c, "sm"))[0]["id"], "acknowledge"))
        for who, n in (("owner", 2), ("sm", 1), ("sm2", 1), ("worker", 0), ("b-owner", 0)):
            for path in ("/api/morning-briefing", "/api/morning-briefing/compact"):
                oa = ok(await c.get(path, headers=headers(who)))["open_alarms"]
                assert oa["open_count"] == n == len(oa["items"]) and oa["by_level"]["problem"] == n, (who, oa)
        full = ok(await c.get("/api/morning-briefing", headers=headers("owner")))
        assert full["open_alarms"]["new_count"] == 1 and "2 отворени проблема" in full["headline"]
    run(monkeypatch, backend, scenario)
