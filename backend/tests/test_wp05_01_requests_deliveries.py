"""
RC90 WP-05 — material requests, driver trips on ``deliveries`` and acceptance on the site.

FLOW-012 / FLOW-020 / FLOW-009; Р180 (delivered only from acceptance), Р181 (number +
"wait" at once), Р186 (approve / reject, source, who brings it; the driver never
accepts), Р187 (loading per article, photo on damage), Р188 (rests / claims decided by
the owner; driver hours split equally, day report for review), Р192.

Real MongoDB replica set only (the canonical warehouse writes in transactions):

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27055/?directConnection=true&replicaSet=rs0' \\
    PYTHONPATH=. pytest tests/test_wp05_01_requests_deliveries.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import importlib
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

ORG = "ORG-WP05"
OTHER = "ORG-WP05-OTHER"
P1, P2 = "prj-wp05-1", "prj-wp05-2"
WH = "wh-wp05-main"
SUP = "cp-wp05-sup"
ITEMS = {"it-glue": ("Лепило за плочки", "чувал"), "it-tile": ("Плочки 30x60", "м2"),
         "it-prof": ("Профил UD", "бр")}
STAFF = {"owner": "Owner", "admin": "Admin", "acc": "Accountant", "tech": "Technician",
         "tech2": "Technician", "worker": "Worker", "drv1": "Driver", "drv2": "Driver",
         "sm": "SiteManager"}
DB_PREFIX = "wp05test_"
ROUTERS = ("procurement", "deliveries")


def _real_url():
    return os.environ.get("W0_03_REAL_MONGO_URL") or os.environ.get("MONGO_URL") or ""


pytestmark = pytest.mark.skipif(not _real_url(), reason="needs a real MongoDB replica set "
                                "(W0_03_REAL_MONGO_URL / MONGO_URL)")


def tok(uid, org=ORG, role=None):
    from app.deps.auth import create_token
    role = role or STAFF.get(uid, "Admin")
    return {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org,
                                                       "role": role})}


def H(uid, key=None, org=ORG):
    return {**tok(uid, org), "Idempotency-Key": key or ("k-" + uuid.uuid4().hex)}


async def seed(op):
    await op.organizations.insert_many([{"id": ORG, "name": "WP05"},
                                        {"id": OTHER, "name": "WP05 other"}])
    await op.subscriptions.insert_many([
        {"org_id": ORG, "plan_id": "enterprise", "status": "active"},
        {"org_id": OTHER, "plan_id": "enterprise", "status": "active"}])
    for uid, role in STAFF.items():
        await op.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                   "email": uid + "@wp05.example", "first_name": uid.title(),
                                   "last_name": "Тест"})
    await op.users.insert_one({"id": "admin-o", "org_id": OTHER, "role": "Admin",
                               "is_active": True, "email": "ao@wp05.example",
                               "first_name": "A", "last_name": "O"})
    await op.media_files.insert_many([{"id": f, "org_id": ORG, "url": "/media/" + f}
                                      for f in ("ph-1", "file-inv-1")])
    await op.projects.insert_many([
        {"id": P1, "org_id": ORG, "name": "Обект Едно", "code": "W-1", "status": "Active"},
        {"id": P2, "org_id": ORG, "name": "Обект Две", "code": "W-2", "status": "Active"}])
    for uid, pid in (("tech", P1), ("worker", P1), ("sm", P1), ("tech2", P2)):
        await op.project_team.insert_one({"id": "pt-%s-%s" % (uid, pid), "org_id": ORG,
                                          "project_id": pid, "user_id": uid,
                                          "role_in_project": STAFF[uid], "active": True})
    for iid, (name, unit) in ITEMS.items():
        await op.md_item.insert_one({"id": iid, "tenant_id": ORG, "name": name,
                                     "canonical_unit": unit, "status": "active"})
    await op.warehouses.insert_one({"id": WH, "org_id": ORG, "name": "Склад", "type": "main"})
    await op.counterparties.insert_one({"id": SUP, "org_id": ORG, "name": "Доставчик А"})
    from app.services.warehouse_movements.indexes import ensure_required_indexes
    await ensure_required_indexes(op)


async def stock(op, item, qty, unit_value="10"):
    """Supplier → central warehouse (the canonical receive), so a dispatch has stock."""
    from app.services.warehouse_movements import CanonicalAction, LocationKey, LocationType
    from app.services.warehouse_movements.service import CommandInput, CommandService
    from app.tenancy.data_access import TenantData
    from app.tenancy.guard import LegacyCompatContext
    tenant = TenantData.for_resolved_org(op, ORG)
    owner = await op.users.find_one({"id": "owner"}, {"_id": 0})
    await CommandService(op.client, strict_master_identity=True).execute(
        ctx=LegacyCompatContext(owner, mode="off"), tenant_db=op,
        tenant_collection=tenant.warehouse_transactions,
        inp=CommandInput(action=CanonicalAction.RECEIVE_FROM_SUPPLIER, tenant_id=ORG,
                         actor_id="owner", item_id=item, unit=ITEMS[item][1],
                         quantity=Decimal(str(qty)), unit_value=Decimal(unit_value),
                         source=LocationKey(LocationType.SUPPLIER, SUP),
                         destination=LocationKey(LocationType.CENTRAL_WAREHOUSE, WH),
                         idempotency_key="seed-%s-%s" % (item, uuid.uuid4().hex)))


async def driver_present(op, uid, projects, date=None):
    """A presence of ``uid`` on each object for the day (the fixture writes it directly,
    in the shape the attendance route writes it)."""
    from app.routes.attendance import attendance_day_key
    date = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    now = datetime.now(timezone.utc).isoformat()
    for pid in projects:
        await op.attendance_entries.insert_one({
            "id": "att-%s-%s-%s" % (uid, pid, date), "org_id": ORG, "date": date,
            "project_id": pid, "user_id": uid, "status": "Present", "marked_at": now,
            "marked_by_user_id": "owner", "source": "test_fixture",
            "attendance_day_key": attendance_day_key(ORG, uid, pid, date)})


def _patch(monkeypatch, op):
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    from app.master_data.deps import ENV_MODE
    monkeypatch.setenv(ENV_MODE, "off")
    for name in ROUTERS:
        importlib.import_module("app.routes." + name)
    for name in ("app.services.project_guards", "app.audit.store", "app.deps.modules",
                 "app.deps.auth", "app.services.site_receipt_match"):
        importlib.import_module(name)
    import app.db as appdb
    monkeypatch.setattr(appdb, "db", op)
    monkeypatch.setattr(appdb, "client", op.client)
    for mname, mod in list(sys.modules.items()):
        if mod is None or not (mname == "app" or mname.startswith("app.")):
            continue
        cur = getattr(mod, "db", None)
        if cur is not None and "Database" in type(cur).__name__:
            monkeypatch.setattr(mod, "db", op)


def _app():
    from fastapi import FastAPI
    app = FastAPI()
    for name in ROUTERS:
        app.include_router(importlib.import_module("app.routes." + name).router, prefix="/api")
    return app


def grant_wp01(monkeypatch):
    """Simulate WP-01's catalog grants (``WP01_REQUIRED_GRANTS``): the canonical
    gate decides for the REAL person, so Driver / Technician need them."""
    from app.permissions import catalog
    from app.services.deliveries.constants import WP01_REQUIRED_GRANTS
    original = catalog.role_actions
    by_role_id = {catalog.LEGACY_ROLE_MAP[r]: set(a) for r, a in WP01_REQUIRED_GRANTS.items()}

    def role_actions(role_id):
        return set(original(role_id)) | by_role_id.get(role_id, set())
    monkeypatch.setattr(catalog, "role_actions", role_actions)


def run(monkeypatch, scenario, wp01=True):
    import httpx
    from motor.motor_asyncio import AsyncIOMotorClient

    async def body():
        client = AsyncIOMotorClient(_real_url(), serverSelectionTimeoutMS=5000)
        name = DB_PREFIX + uuid.uuid4().hex[:10]
        op = client[name]
        try:
            await seed(op)
            _patch(monkeypatch, op)
            if wp01:
                grant_wp01(monkeypatch)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()),
                                         base_url="http://wp05") as c:
                return await scenario(c, op)
        finally:
            assert name.startswith(DB_PREFIX)
            await client.drop_database(name)
            client.close()
    return asyncio.run(body())


# ─────────────────────────────────────────────────────────────── helpers
LINES3 = [{"material_name": "лепило", "qty": 10, "unit": "чувал"},
          {"item_id": "it-tile", "qty": 20},
          {"material_name": "профил UD", "qty": 5, "unit": "бр"}]


async def create(c, who="tech", project=P1, lines=None, key=None, **extra):
    return await c.post("/api/material-requests", headers=H(who, key),
                        json={"project_id": project, "lines": LINES3 if lines is None else lines,
                              "needed_when": "tomorrow", "source_channel": "phone", **extra})


def mapping(req):
    m = {}
    for ln in req["lines"]:
        name = ln["material_name"]
        m[ln["id"]] = ln.get("item_id") or ("it-glue" if "леп" in name else "it-prof")
    return m


async def approve(c, req, who="owner", source=None, mode="pool", driver=None):
    body = {"source": source or {"type": "warehouse", "warehouse_id": WH},
            "delivery_mode": mode, "items": mapping(req)}
    if driver:
        body["driver_id"] = driver
    return await c.post("/api/material-requests/%s/approve" % req["id"], headers=H(who),
                        json=body)


async def get(c, rid, who="owner"):
    r = await c.get("/api/material-requests/" + rid, headers=tok(who))
    assert r.status_code == 200, r.text
    return r.json()


def line_by(req, item):
    return next(ln for ln in req["lines"] if ln["item_id"] == item)


async def movements(op, action=None):
    flt = {"tenant_id": ORG}
    if action:
        flt["action"] = action
    return await op.warehouse_transactions.find(flt, {"_id": 0}).to_list(500)


async def history_texts(c, rid):
    r = await c.get("/api/material-requests/%s/history" % rid, headers=tok("owner"))
    assert r.status_code == 200, r.text
    return [h["text"] for h in r.json()["history"]]


# ═══════════════════════════════════════════════════════════════════ Р181
def test_phone_request_gets_number_and_wait_at_once(monkeypatch):
    async def scenario(c, op):
        r = await create(c)
        assert r.status_code == 201, r.text
        req = r.json()
        assert req["status"] == "wait" and req["request_number"] == "MR-0001"
        assert req["needed_when"] == "tomorrow" and req["flow"] == "wp05"
        assert [ln["qty_fulfilled"] for ln in req["lines"]] == [0, 0, 0]
        assert line_by(req, "it-tile")["unit"] == "м2"     # unit of the Master item
        r2 = await create(c, who="worker")
        assert r2.status_code == 201 and r2.json()["request_number"] == "MR-0002"
        assert any("Създадена от" in t for t in await history_texts(c, req["id"]))
        ev = await op.audit_events.find_one({"entity_id": req["id"],
                                             "action": "material_request.created"})
        assert ev and ev["source_flow"] == "FLOW-012" and ev["actor_id"] == "tech"
    run(monkeypatch, scenario)


def test_idempotency_key_required_replayed_and_conflicting(monkeypatch):
    async def scenario(c, op):
        r = await c.post("/api/material-requests", headers=tok("tech"),
                         json={"project_id": P1, "lines": LINES3})
        assert r.status_code == 428 and r.json()["detail"]["error_code"] == \
            "IDEMPOTENCY_KEY_REQUIRED"
        a = await create(c, key="same")
        b = await create(c, key="same")
        assert a.status_code == 201 and b.status_code == 201
        assert a.json()["id"] == b.json()["id"]
        assert await op.material_requests.count_documents({"org_id": ORG}) == 1
        conflict = await create(c, key="same", lines=[{"item_id": "it-prof", "qty": 1}])
        assert conflict.status_code == 409
    run(monkeypatch, scenario)


def test_create_forbidden_paths(monkeypatch):
    async def scenario(c, op):
        assert (await create(c, who="tech2")).status_code == 403       # not a member of P1
        assert (await create(c, who="drv1")).status_code == 403        # driver does not order
        # a refusal does not depend on the key: 403 before 428
        r = await c.post("/api/material-requests", headers=tok("drv1"),
                         json={"project_id": P1, "lines": LINES3})
        assert r.status_code == 403 and r.json()["detail"]["error_code"] == "CREATE_FORBIDDEN"
        r = await create(c, lines=[{"item_id": "nope", "qty": 1}])
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "ITEM_NOT_FOUND"
        r = await create(c, lines=[{"material_name": "x", "qty": 0}])
        assert r.status_code == 422
        r = await create(c, lines=[])
        assert r.status_code == 422
    run(monkeypatch, scenario)


def test_put_no_longer_changes_status_and_locks_after_approval(monkeypatch):
    async def scenario(c, op):
        req = (await create(c)).json()
        r = await c.put("/api/material-requests/" + req["id"], headers=H("tech"),
                        json={"status": "fulfilled"})
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == \
            "STATUS_NOT_EDITABLE"
        r = await c.put("/api/material-requests/" + req["id"], headers=H("worker"),
                        json={"notes": "чужда"})
        assert r.status_code == 403
        r = await c.put("/api/material-requests/" + req["id"], headers=H("tech"),
                        json={"notes": "до входа"})
        assert r.status_code == 200 and r.json()["notes"] == "до входа"
        assert (await approve(c, req)).status_code == 200
        r = await c.put("/api/material-requests/" + req["id"], headers=H("owner"),
                        json={"lines": [{"item_id": "it-glue", "qty": 1}]})
        assert r.status_code == 409
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ Р186 decide
def test_approve_reject_rights_and_item_mapping(monkeypatch):
    async def scenario(c, op):
        req = (await create(c)).json()
        assert (await approve(c, req, who="tech")).status_code == 403
        assert (await approve(c, req, who="sm")).status_code == 403
        r = await c.post("/api/material-requests/%s/approve" % req["id"], headers=H("owner"),
                         json={"source": {"type": "warehouse", "warehouse_id": WH}})
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "ITEM_ID_REQUIRED"
        assert len(r.json()["detail"]["line_ids"]) == 2
        r = await c.post("/api/material-requests/%s/reject" % req["id"], headers=H("owner"),
                         json={"reason": " "})
        assert r.status_code == 422
        r = await c.post("/api/material-requests/%s/reject" % req["id"], headers=H("admin"),
                         json={"reason": "Има на обекта"})
        assert r.status_code == 200 and r.json()["status"] == "rejected"
        mine = await c.get("/api/material-requests?mine=true", headers=tok("tech"))
        assert mine.json()[0]["rejected_reason"] == "Има на обекта"     # visible to the author
        assert (await approve(c, req)).status_code == 409                # not waiting any more
        assert any("Отказана" in t for t in await history_texts(c, req["id"]))
    run(monkeypatch, scenario)


# ═══════════════════════════════════════════════════════════════════ the WP-05 bot scenario
def test_full_flow_warehouse_two_projects_split_and_day_report(monkeypatch):
    """Plan WP-05 "Приемане": 3 articles → MR-…, wait; approved from the warehouse;
    the driver loads 2 ✓ and 1 missing; a trip to 2 projects; the technician accepts →
    qty_fulfilled = accepted, the rest waits for a decision; the driver's hours split
    50 % / 50 % and come as a report for review."""
    async def scenario(c, op):
        for it in ITEMS:
            await stock(op, it, 100)
        a = (await create(c)).json()
        b = (await create(c, who="tech2", project=P2,
                          lines=[{"item_id": "it-prof", "qty": 4}])).json()
        assert (await approve(c, a)).status_code == 200
        r = await approve(c, b, mode="driver", driver="drv1")
        assert r.status_code == 200 and r.json()["lines"][0]["stage"] == "load"
        a = await get(c, a["id"])
        assert a["status"] == "approved" and {ln["stage"] for ln in a["lines"]} == {"pick"}

        pool = (await c.get("/api/deliveries/pool", headers=tok("drv1"))).json()
        assert {p["id"] for p in pool} == {a["id"], b["id"]}
        assert (await c.get("/api/deliveries/pool", headers=tok("tech"))).status_code == 403
        r = await c.post("/api/deliveries/take", headers=H("drv1"),
                         json={"request_id": a["id"], "all": True})
        assert r.status_code == 200 and r.json()["taken"] == 3, r.text
        trip = r.json()["trip"]
        # drv2 cannot take what drv1 holds; drv1's assigned line is his
        r = await c.post("/api/deliveries/take", headers=H("drv2"),
                         json={"request_id": a["id"], "line_ids": [a["lines"][0]["id"]]})
        assert r.status_code == 409
        r = await c.post("/api/deliveries/take", headers=H("drv1"),
                         json={"request_id": b["id"], "all": True})
        assert r.status_code == 200 and r.json()["trip"]["id"] == trip["id"]

        glue, tile, prof = (line_by(a, "it-glue"), line_by(a, "it-tile"),
                            line_by(a, "it-prof"))
        L = "/api/deliveries/%s/load" % trip["id"]
        assert (await c.post(L, headers=H("drv1"), json={
            "request_id": a["id"], "line_id": glue["id"], "status": "ok",
            "qty": 10})).status_code == 200
        assert (await c.post(L, headers=H("drv1"), json={
            "request_id": a["id"], "line_id": tile["id"], "status": "ok",
            "qty": 20})).status_code == 200
        r = await c.post("/api/deliveries/%s/depart" % trip["id"], headers=H("drv1"), json={})
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "LINES_NOT_MARKED"
        assert (await c.post(L, headers=H("drv1"), json={
            "request_id": a["id"], "line_id": prof["id"], "status": "miss"})).status_code == 200
        assert (await c.post(L, headers=H("drv2"), json={
            "request_id": b["id"], "line_id": b["lines"][0]["id"],
            "status": "ok"})).status_code == 403                          # not his trip
        assert (await c.post("/api/deliveries/%s/load-all" % trip["id"],
                             headers=H("drv1"))).status_code == 200
        r = await c.post("/api/deliveries/%s/depart" % trip["id"], headers=H("drv1"), json={})
        assert r.status_code == 200, r.text
        trip = r.json()["trip"]
        assert trip["status"] == "on_road" and [s["project_id"] for s in trip["stops"]] == \
            [P1, P2]
        disp = await movements(op, "dispatch_warehouse_to_project")
        assert sorted(float(m["quantity"]) for m in disp) == [4.0, 10.0, 20.0]
        assert all(m["destination"]["location_type"] == "in_transit" for m in disp)
        a = await get(c, a["id"])
        assert [ln["qty_fulfilled"] for ln in a["lines"]] == [0, 0, 0]    # Р180
        assert line_by(a, "it-prof")["rest"]["reason"] == "липсва при товарене"
        assert line_by(a, "it-prof")["stage"] == "rest"

        # nothing can be accepted before unloading; the driver never accepts
        acc = "/api/deliveries/%s/stops/%s/accept" % (trip["id"], P1)
        body = {"lines": [{"request_id": a["id"], "line_id": glue["id"], "qty": 10},
                          {"request_id": a["id"], "line_id": tile["id"], "qty": 18}],
                "note": "2 м2 счупени"}
        r = await c.post(acc, headers=H("tech"), json=body)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "STOP_NOT_UNLOADED"
        U = "/api/deliveries/%s/stops/%s/unload"
        assert (await c.post(U % (trip["id"], P1), headers=H("drv1"))).status_code == 200
        r = await c.post(acc, headers=H("drv1"), json=body)
        assert r.status_code == 403 and r.json()["detail"]["error_code"] == \
            "DRIVER_CANNOT_ACCEPT"
        assert (await c.post(acc, headers=H("tech2"), json=body)).status_code == 403
        notes = await op.notifications.find({"type": "delivery_to_accept"}).to_list(10)
        assert {n["user_id"] for n in notes} == {"tech", "sm"}
        todo = (await c.get("/api/deliveries/to-accept", headers=tok("tech"))).json()
        assert len(todo) == 1 and len(todo[0]["lines"]) == 2
        too_much = {"lines": [{"request_id": a["id"], "line_id": glue["id"], "qty": 11}]}
        r = await c.post(acc, headers=H("tech"), json=too_much)
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == \
            "QTY_EXCEEDS_LOADED"
        k = "accept-p1"
        r = await c.post(acc, headers=H("tech", k), json=body)
        assert r.status_code == 200, r.text
        r2 = await c.post(acc, headers=H("tech", k), json=body)              # replay
        assert r2.status_code == 200
        accepted = await movements(op, "accept_project_delivery")
        assert sorted(float(m["accepted_quantity"]) for m in accepted) == [10.0, 18.0]
        a = await get(c, a["id"])
        assert line_by(a, "it-glue")["qty_fulfilled"] == 10
        assert line_by(a, "it-tile")["qty_fulfilled"] == 18
        assert line_by(a, "it-tile")["rest"]["qty"] == 2
        assert line_by(a, "it-glue")["stage"] == "recv"
        assert a["status"] == "part" and a["summary"]["open_rests"] == 2

        # the second stop; the trip time is split equally (Р188(5))
        two_hours_ago = (datetime.now(timezone.utc) - timedelta(minutes=121)).isoformat()
        await op.deliveries.update_one({"id": trip["id"]},
                                       {"$set": {"departed_at": two_hours_ago}})
        r = await c.post("/api/deliveries/day-close", headers=H("drv1"), json={})
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "TRIP_UNFINISHED"
        r = await c.post(U % (trip["id"], P2), headers=H("drv1"))
        assert r.status_code == 200
        trip = r.json()["trip"]
        assert trip["status"] == "done" and trip["minutes"] in (121, 122)
        alloc = {x["project_id"]: x["minutes"] for x in trip["allocation"]}
        assert alloc[P1] == trip["minutes"] // 2 and sum(alloc.values()) == trip["minutes"]
        # RC90 (after the WP-03 merge): the driver closes the day only with a presence on
        # every object of the day; report_auto_presence stays OFF (Р200 В1).
        await driver_present(op, "drv1", (P1, P2), trip.get("work_date"))
        r = await c.post("/api/deliveries/day-close", headers=H("drv1"), json={})
        assert r.status_code == 200, r.text
        report = r.json()["report"]
        hours = {ln["project_id"]: ln["hours"] for ln in report["lines"]}
        assert hours == {P1: 1.0, P2: 1.0}
        # the stub names it ``activity``; WP-03's real line carries it as ``smr_type``
        assert all((ln.get("activity") or ln.get("smr_type")) == "Доставка (курс)"
                   for ln in report["lines"])
        assert report["impl"] in ("stub", "wp03")
        again = await c.post("/api/deliveries/day-close", headers=H("drv1"), json={})
        assert again.json()["replay"] is True

        # the owner decides the rests (Р188(1))
        R = "/api/material-requests/%s/lines/%s/rest-decision"
        assert (await c.post(R % (a["id"], prof["id"]), headers=H("tech"),
                             json={"decision": "next"})).status_code == 403
        r = await c.post(R % (a["id"], prof["id"]), headers=H("owner"),
                         json={"decision": "next"})
        assert r.status_code == 200
        ln = line_by(r.json(), "it-prof")
        assert (ln["stage"], ln["leg"], ln["qty_open"]) == ("pick", 2, 5)
        r = await c.post(R % (a["id"], tile["id"]), headers=H("owner"),
                         json={"decision": "drop"})
        ln = line_by(r.json(), "it-tile")
        assert (ln["stage"], ln["qty_dropped"], r.json()["status"]) == \
            ("closed", 2, "in_progress")
        texts = await history_texts(c, a["id"])
        for needle in ("Създадена", "Одобрена", "взе", "Натоварено от", "Разтоварено",
                       "Приета на обекта", "Остатък"):
            assert any(needle in t for t in texts), (needle, texts)
    run(monkeypatch, scenario)


def test_supplier_source_invoice_photo_and_site_receipt(monkeypatch):
    async def scenario(c, op):
        req = (await create(c, lines=[{"item_id": "it-glue", "qty": 6}])).json()
        r = await approve(c, req, source={"type": "supplier", "supplier_id": SUP})
        assert r.status_code == 200 and r.json()["source"]["supplier_name"] == "Доставчик А"
        trip = (await c.post("/api/deliveries/take", headers=H("drv2"),
                             json={"request_id": req["id"], "all": True})).json()["trip"]
        lid = req["lines"][0]["id"]
        await c.post("/api/deliveries/%s/load" % trip["id"], headers=H("drv2"),
                     json={"request_id": req["id"], "line_id": lid, "status": "ok", "qty": 6})
        r = await c.post("/api/deliveries/%s/depart" % trip["id"], headers=H("drv2"), json={})
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == \
            "INVOICE_PHOTO_MISSING"
        r = await c.post("/api/deliveries/%s/depart" % trip["id"], headers=H("drv2"),
                         json={"without_invoice": True})
        assert r.status_code == 200 and r.json()["trip"]["departed_without_invoice"]
        assert await movements(op, "dispatch_warehouse_to_project") == []
        assert (await c.post("/api/deliveries/%s/invoice" % trip["id"], headers=H("drv2"),
                             json={"file_ids": ["file-inv-1"]})).status_code == 200
        await c.post("/api/deliveries/%s/stops/%s/unload" % (trip["id"], P1), headers=H("drv2"))
        assert (await get(c, req["id"]))["invoice_file_ids"] == ["file-inv-1"]   # Р188(3)
        r = await c.post("/api/deliveries/%s/stops/%s/accept" % (trip["id"], P1),
                         headers=H("tech"),
                         json={"lines": [{"request_id": req["id"], "line_id": lid, "qty": 6}]})
        assert r.status_code == 200, r.text
        rec = await movements(op, "receive_from_supplier_to_project")
        assert len(rec) == 1 and rec[0]["destination"]["location_id"] == P1
        assert rec[0]["actor_id"] == "tech"                     # the real person, no delegation
        assert not rec[0].get("invoice_line_id")
        assert "file-inv-1" in (rec[0].get("file_ids") or [])   # the photo goes with the receipt
        assert float(rec[0].get("unit_value") or 0) == 0         # Р128: quantity only, 0 €
        assert await op.notifications.count_documents(
            {"type": "material_receipt_needs_invoice"}) >= 1           # Р128 office signal
        req = await get(c, req["id"])
        assert req["status"] == "done" and req["lines"][0]["qty_fulfilled"] == 6
        assert any("Тръгнал без снимка" in t for t in await history_texts(c, req["id"]))
    run(monkeypatch, scenario)


def test_damage_needs_photo_and_claim_decision(monkeypatch):
    async def scenario(c, op):
        await stock(op, "it-tile", 50)
        req = (await create(c, lines=[{"item_id": "it-tile", "qty": 10}])).json()
        await approve(c, req, mode="driver", driver="drv1")
        trip = (await c.post("/api/deliveries/take", headers=H("drv1"),
                             json={"request_id": req["id"], "all": True})).json()["trip"]
        lid = req["lines"][0]["id"]
        L = "/api/deliveries/%s/load" % trip["id"]
        r = await c.post(L, headers=H("drv1"), json={
            "request_id": req["id"], "line_id": lid, "status": "dmg", "qty_bad": 3,
            "qty_loaded": 7})
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "PHOTO_REQUIRED"
        r = await c.post(L, headers=H("drv1"), json={
            "request_id": req["id"], "line_id": lid, "status": "dmg", "qty_bad": 3,
            "qty_loaded": 8, "file_ids": ["ph-1"]})
        assert r.status_code == 422                                     # 3 + 8 > 10
        r = await c.post(L, headers=H("drv1"), json={
            "request_id": req["id"], "line_id": lid, "status": "dmg", "qty_bad": 3,
            "qty_loaded": 7, "file_ids": ["ph-1"]})
        assert r.status_code == 200
        assert (await c.post("/api/deliveries/%s/depart" % trip["id"], headers=H("drv1"),
                             json={})).status_code == 200
        req = await get(c, req["id"])
        ln = req["lines"][0]
        assert ln["rest"]["qty"] == 3 and ln["claims"][0]["qty"] == 3
        assert ln["claims"][0]["file_ids"] == ["ph-1"]
        C = "/api/material-requests/%s/lines/%s/claim-decision" % (req["id"], lid)
        assert (await c.post(C, headers=H("tech"), json={"decision": "scrap"})).status_code \
            == 403
        r = await c.post(C, headers=H("owner"), json={"decision": "return"})
        assert r.status_code == 200 and r.json()["lines"][0]["claims"][0]["decision"] == "return"
        assert (await c.post(C, headers=H("owner"), json={"decision": "scrap"})).status_code \
            == 409
    run(monkeypatch, scenario)


def test_technician_brings_it_himself(monkeypatch):
    async def scenario(c, op):
        await stock(op, "it-prof", 20)
        req = (await create(c, lines=[{"item_id": "it-prof", "qty": 8}])).json()
        r = await approve(c, req, mode="technician_self")
        assert r.status_code == 200 and r.json()["lines"][0]["stage"] == "arrived"
        lid = req["lines"][0]["id"]
        r = await c.post("/api/deliveries/take", headers=H("drv1"),
                         json={"request_id": req["id"], "all": True})
        assert r.status_code == 409                                      # not for drivers
        r = await c.post("/api/material-requests/%s/accept" % req["id"], headers=H("tech"),
                         json={"lines": [{"line_id": lid, "qty": 8}]})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "done" and r.json()["lines"][0]["qty_fulfilled"] == 8
        assert len(await movements(op, "dispatch_warehouse_to_project")) == 1
        assert len(await movements(op, "accept_project_delivery")) == 1
    run(monkeypatch, scenario)


def test_assign_release_and_isolation(monkeypatch):
    async def scenario(c, op):
        await stock(op, "it-glue", 30)
        req = (await create(c, lines=[{"item_id": "it-glue", "qty": 3},
                                      {"item_id": "it-prof", "qty": 2}])).json()
        await approve(c, req)
        l1, l2 = req["lines"][0]["id"], req["lines"][1]["id"]
        A = "/api/material-requests/%s/lines/%s/assign" % (req["id"], l1)
        assert (await c.post(A, headers=H("tech"), json={"driver_id": "drv2"})).status_code \
            == 403
        assert (await c.post(A, headers=H("owner"), json={"driver_id": "tech"})).status_code \
            == 422
        assert (await c.post(A, headers=H("owner"), json={"driver_id": "drv2"})).status_code \
            == 200
        r = await c.post("/api/deliveries/take", headers=H("drv1"),
                         json={"request_id": req["id"], "line_ids": [l1]})
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "LINE_TAKEN"
        trip = (await c.post("/api/deliveries/take", headers=H("drv1"),
                             json={"request_id": req["id"], "line_ids": [l2]})).json()["trip"]
        r = await c.post("/api/deliveries/%s/release" % trip["id"], headers=H("drv1"),
                         json={"request_id": req["id"], "line_id": l2})
        assert r.status_code == 200 and r.json()["trip"]["lines"] == []
        assert (await get(c, req["id"]))["lines"][1]["stage"] == "pick"
        # another tenant sees nothing
        r = await c.get("/api/material-requests/" + req["id"], headers=tok("admin-o", OTHER,
                                                                             "Admin"))
        assert r.status_code == 404
        r = await c.get("/api/deliveries/" + trip["id"], headers=tok("admin-o", OTHER, "Admin"))
        assert r.status_code == 404
        # writes on a foreign request answer 404 with or without a key (not 428)
        for hdr in (tok("admin-o", OTHER, "Admin"), H("admin-o", org=OTHER)):
            r = await c.put("/api/material-requests/" + req["id"], headers=hdr,
                            json={"notes": "OVERWRITTEN"})
            assert r.status_code == 404, r.text
            r = await c.post("/api/material-requests/%s/approve" % req["id"], headers=hdr,
                             json={})
            assert r.status_code == 404, r.text
        # a technician of another project does not read the request
        assert (await c.get("/api/material-requests/" + req["id"],
                            headers=tok("tech2"))).status_code == 404
        ov = (await c.get("/api/material-requests/overview", headers=tok("owner"))).json()
        assert ov["counts"]["in_progress"] == 1
        assert (await c.get("/api/material-requests/overview",
                            headers=tok("tech"))).status_code == 403
    run(monkeypatch, scenario)


def test_the_gate_decides_for_the_real_person_without_wp01_grants(monkeypatch):
    """Canon 20.12: no delegated authority. Without WP-01's grants the driver's
    "тръгвам" and the technician's acceptance are refused by the canonical gate
    (403) and nothing is written; the owner (who has the actions) still can."""
    async def scenario(c, op):
        await stock(op, "it-prof", 20)
        req = (await create(c, lines=[{"item_id": "it-prof", "qty": 8}])).json()
        assert (await approve(c, req, mode="driver", driver="drv1")).status_code == 200
        lid = req["lines"][0]["id"]
        trip = (await c.post("/api/deliveries/take", headers=H("drv1"),
                             json={"request_id": req["id"], "all": True})).json()["trip"]
        r = await c.post("/api/deliveries/%s/load-all" % trip["id"], headers=H("drv1"))
        assert r.status_code == 200, r.text
        r = await c.post("/api/deliveries/%s/depart" % trip["id"], headers=H("drv1"), json={})
        assert r.status_code == 403, r.text
        assert await movements(op, "dispatch_warehouse_to_project") == []
        assert (await c.get("/api/deliveries/" + trip["id"], headers=tok("drv1"))
                ).json()["status"] == "loading"
        # technician brings it himself: his dispatch is refused the same way
        req2 = (await create(c, lines=[{"item_id": "it-prof", "qty": 2}])).json()
        assert (await approve(c, req2, mode="technician_self")).status_code == 200
        r = await c.post("/api/material-requests/%s/accept" % req2["id"], headers=H("tech"),
                         json={"lines": [{"line_id": req2["lines"][0]["id"], "qty": 2}]})
        assert r.status_code == 403, r.text
        assert await movements(op, "accept_project_delivery") == []
        got = (await get(c, req2["id"]))["lines"][0]
        assert (got.get("qty_fulfilled") or 0) == 0 and got["stage"] == "arrived"
    run(monkeypatch, scenario, wp01=False)
