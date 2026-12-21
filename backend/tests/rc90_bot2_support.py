"""
BOT-2 «Склад» (RC90) — обща основа за сценариите test_rc90_bot2_*.py.

FastAPI TestClient върху mongomock (без истински mongod). Складовият канон пише в
транзакции, а mongomock няма транзакции, затова тук има малък заместител:
``with_transaction`` пуска callback-а без session и при изключение връща базата
отпреди командата. Паралелни записи НЕ се проверяват (виж BOT-2.md).

Всичко е измислено: фирма, хора, обекти, артикули.
"""
import copy
import importlib
import sys
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import mongomock
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

ORG, OTHER = "ORG-BOT2", "ORG-BOT2-OTHER"
P1, P2, P_OTHER = "prj-bot2-1", "prj-bot2-2", "prj-bot2-other"
WH, WH_OTHER = "wh-bot2-main", "wh-bot2-other"
SUP = "cp-bot2-sup"
GLUE, TILE, PROF = "it-bot2-glue", "it-bot2-tile", "it-bot2-prof"
ITEM_OTHER = "it-bot2-foreign"
ITEMS = {GLUE: ("Лепило за плочки", "чувал"), TILE: ("Плочки 30x60", "м2"),
         PROF: ("Профил UD", "бр")}

#: one fictional person per role (+ a second technician and driver)
STAFF = {"owner": "Owner", "admin": "Admin", "sm": "SiteManager", "tech": "Technician",
         "tech2": "Technician", "worker": "Worker", "drv": "Driver", "drv2": "Driver",
         "whk": "Warehousekeeper", "viewer": "Viewer"}
TEAM = (("sm", P1), ("tech", P1), ("worker", P1), ("viewer", P1), ("tech2", P2))
ROUTERS = ("procurement", "deliveries", "warehouse_canonical", "site_receipt_match")


def today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ───────────────────────────────────────────── transactions on mongomock
class _Session:
    def __init__(self, sync_client):
        self._client = sync_client

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def with_transaction(self, callback):
        snap = _snapshot(self._client)
        try:
            return await callback(None)
        except BaseException:
            _restore(self._client, snap)
            raise


def _snapshot(client):
    return {(d, c): [copy.deepcopy(x) for x in client[d][c].find()]
            for d in client.list_database_names() for c in client[d].list_collection_names()}


def _restore(client, snap):
    for d in client.list_database_names():
        for c in client[d].list_collection_names():
            client[d][c].delete_many({})
            if snap.get((d, c)):
                client[d][c].insert_many(snap[(d, c)])


class _MockClient(AsyncMongoMockClient):
    def __init__(self, sync_client):
        super().__init__(mock_mongo_client=sync_client)
        self.__dict__["_bot2_sync"] = sync_client

    async def start_session(self, *a, **kw):
        return _Session(self.__dict__["_bot2_sync"])


# ───────────────────────────────────────────── the world
class World:
    """``w.db`` is the synchronous mongomock database (for assertions)."""

    def __init__(self, monkeypatch, flag=True):
        monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
        from app.master_data.deps import ENV_MODE
        monkeypatch.setenv(ENV_MODE, "off")
        self.monkeypatch = monkeypatch
        self.set_flag(flag)

        self.sync = mongomock.MongoClient()
        self.client = _MockClient(self.sync)
        name = "bot2_" + uuid.uuid4().hex[:8]
        self.db = self.sync[name]
        self.adb = self.client[name]

        for mod in ROUTERS:
            importlib.import_module("app.routes." + mod)
        for mod in ("app.services.project_guards", "app.audit.store", "app.deps.modules",
                    "app.deps.auth", "app.services.site_receipt_match",
                    "app.services.labor_report_service",
                    "app.services.auth_tx"):
            importlib.import_module(mod)
        import app.db as appdb
        monkeypatch.setattr(appdb, "db", self.adb)
        monkeypatch.setattr(appdb, "client", self.client)
        for mname, mod in list(sys.modules.items()):
            if mod is None or not (mname == "app" or mname.startswith("app.")):
                continue
            cur = getattr(mod, "db", None)
            if cur is not None and "Database" in type(cur).__name__:
                monkeypatch.setattr(mod, "db", self.adb)
            # the canonical warehouse route keeps its own ``mongo_client`` for transactions
            for attr in ("client", "mongo_client"):
                if "MotorClient" in type(getattr(mod, attr, None)).__name__:
                    monkeypatch.setattr(mod, attr, self.client)
        # mongomock answers no ``hello``; the in-memory session below stands in
        import app.services.auth_tx as auth_tx

        async def _yes(_db):
            return True
        monkeypatch.setattr(auth_tx, "transactions_supported", _yes)

        app = FastAPI()
        for mod in ROUTERS:
            app.include_router(importlib.import_module("app.routes." + mod).router,
                               prefix="/api")
        self.http = TestClient(app, raise_server_exceptions=False)
        self.http.__enter__()
        self._seed()

    def close(self):
        self.http.__exit__(None, None, None)

    def run(self, coro_fn, *args):
        return self.http.portal.call(coro_fn, *args)

    def set_flag(self, on):
        if on:
            self.monkeypatch.setenv("RC90_FIELD_WAREHOUSE_RIGHTS", "1")
        else:
            self.monkeypatch.delenv("RC90_FIELD_WAREHOUSE_RIGHTS", raising=False)

    def _seed(self):
        db = self.db
        db.organizations.insert_many([{"id": ORG, "name": "Фирма Бот-2"},
                                      {"id": OTHER, "name": "Друга фирма"}])
        db.subscriptions.insert_many([
            {"org_id": o, "plan_id": "enterprise", "status": "active"} for o in (ORG, OTHER)])
        for uid, role in STAFF.items():
            db.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                 "email": uid + "@bot2.example", "first_name": uid.title(),
                                 "last_name": "Измислен"})
        db.users.insert_one({"id": "owner-o", "org_id": OTHER, "role": "Owner",
                             "is_active": True, "email": "oo@bot2.example",
                             "first_name": "Чужд", "last_name": "Човек"})
        db.projects.insert_many([
            {"id": P1, "org_id": ORG, "name": "Обект Липа", "code": "B2-1", "status": "Active"},
            {"id": P2, "org_id": ORG, "name": "Обект Бреза", "code": "B2-2", "status": "Active"},
            {"id": P_OTHER, "org_id": OTHER, "name": "Чужд обект", "code": "X-1",
             "status": "Active"}])
        for uid, pid in TEAM:
            db.project_team.insert_one({"id": "pt-%s-%s" % (uid, pid), "org_id": ORG,
                                        "project_id": pid, "user_id": uid,
                                        "role_in_project": STAFF[uid], "active": True})
        for iid, (name, unit) in ITEMS.items():
            db.md_item.insert_one({"id": iid, "tenant_id": ORG, "name": name,
                                   "canonical_unit": unit, "status": "active"})
        db.md_item.insert_one({"id": ITEM_OTHER, "tenant_id": OTHER, "name": "Чужд артикул",
                               "canonical_unit": "бр", "status": "active"})
        db.warehouses.insert_many([
            {"id": WH, "org_id": ORG, "name": "Централен склад", "type": "main"},
            {"id": WH_OTHER, "org_id": OTHER, "name": "Чужд склад", "type": "main"}])
        # the photos the scenarios attach (BOT2-08: a photo is a file of the company)
        db.media_files.insert_many([{"id": f, "org_id": ORG, "url": "/media/" + f}
                                    for f in ("ph", "ph-1", "file-inv-1", "file-late")])
        db.counterparties.insert_one({"id": SUP, "org_id": ORG, "name": "Доставчик Измислен"})
        from app.services.warehouse_movements.indexes import ensure_required_indexes
        self.run(ensure_required_indexes, self.adb)

    # ── auth
    def auth(self, who, key=None):
        """Headers of ``who``; key=None → new Idempotency-Key, key=False → none."""
        from app.deps.auth import create_token
        org = OTHER if who.endswith("-o") else ORG
        role = STAFF.get(who, "Owner")
        out = {"Authorization": "Bearer " + create_token(
            {"user_id": who, "org_id": org, "role": role})}
        if key is None:
            key = "k-" + uuid.uuid4().hex
        if key:
            out["Idempotency-Key"] = key
        return out

    def get(self, who, url):
        return self.http.get("/api" + url, headers=self.auth(who, False))

    def post(self, who, url, body=None, key=None):
        return self.http.post("/api" + url, headers=self.auth(who, key),
                              json=body if body is not None else {})

    # ── warehouse
    def stock(self, item, qty, unit_value="10"):
        """Supplier → central warehouse, so a dispatch has something to take."""
        from app.services.warehouse_movements import CanonicalAction, LocationKey, LocationType
        from app.services.warehouse_movements.service import CommandInput, CommandService
        from app.tenancy.data_access import TenantData
        from app.tenancy.guard import LegacyCompatContext

        async def go():
            tenant = TenantData.for_resolved_org(self.adb, ORG)
            owner = self.db.users.find_one({"id": "owner"}, {"_id": 0})
            await CommandService(self.client, strict_master_identity=True).execute(
                ctx=LegacyCompatContext(owner, mode="off"), tenant_db=self.adb,
                tenant_collection=tenant.warehouse_transactions,
                inp=CommandInput(
                    action=CanonicalAction.RECEIVE_FROM_SUPPLIER, tenant_id=ORG,
                    actor_id="owner", item_id=item, unit=ITEMS[item][1],
                    quantity=Decimal(str(qty)), unit_value=Decimal(unit_value),
                    source=LocationKey(LocationType.SUPPLIER, SUP),
                    destination=LocationKey(LocationType.CENTRAL_WAREHOUSE, WH),
                    idempotency_key="seed-" + uuid.uuid4().hex))
        self.run(go)

    def movements(self, action=None):
        flt = {"tenant_id": ORG}
        if action:
            flt["action"] = action
        return list(self.db.warehouse_transactions.find(flt, {"_id": 0}))

    def presence(self, who, *projects):
        from app.routes.attendance import attendance_day_key
        date = today()
        for pid in projects:
            self.db.attendance_entries.insert_one({
                "id": "att-%s-%s" % (who, pid), "org_id": ORG, "date": date,
                "project_id": pid, "user_id": who, "status": "Present",
                "marked_at": datetime.now(timezone.utc).isoformat(),
                "marked_by_user_id": "owner", "source": "test_fixture",
                "attendance_day_key": attendance_day_key(ORG, who, pid, date)})

    # ── the request path
    def create(self, who="tech", project=P1, lines=None, key=None, **extra):
        return self.post(who, "/material-requests", {
            "project_id": project,
            "lines": [{"item_id": GLUE, "qty": 10}] if lines is None else lines,
            "needed_when": "tomorrow", "source_channel": "phone", **extra}, key)

    def new_request(self, who="tech", project=P1, lines=None):
        r = self.create(who, project, lines)
        assert r.status_code == 201, r.text
        return r.json()

    def approve(self, req, who="owner", source="warehouse", mode="pool", driver=None,
                items=None):
        src = {"type": "warehouse", "warehouse_id": WH} if source == "warehouse" else \
            ({"type": "supplier", "supplier_id": SUP} if source == "supplier" else source)
        body = {"source": src, "delivery_mode": mode,
                "items": items if items is not None else
                {ln["id"]: ln.get("item_id") or PROF for ln in req["lines"]}}
        if driver:
            body["driver_id"] = driver
        return self.post(who, "/material-requests/%s/approve" % req["id"], body)

    def approved(self, lines=None, project=P1, who="tech", **kw):
        req = self.new_request(who, project, lines)
        r = self.approve(req, **kw)
        assert r.status_code == 200, r.text
        return r.json()

    def req(self, rid):
        r = self.get("owner", "/material-requests/" + rid)
        assert r.status_code == 200, r.text
        return r.json()

    def history(self, rid):
        r = self.get("owner", "/material-requests/%s/history" % rid)
        assert r.status_code == 200, r.text
        return r.json()["history"]

    def take(self, req, who="drv", **body):
        return self.post(who, "/deliveries/take",
                         dict({"request_id": req["id"]}, **(body or {"all": True})))

    def load_all(self, trip_id, who="drv"):
        return self.post(who, "/deliveries/%s/load-all" % trip_id)

    def load(self, trip_id, req, line_no, who="drv", **body):
        return self.post(who, "/deliveries/%s/load" % trip_id,
                         dict({"request_id": req["id"], "line_id": req["lines"][line_no]["id"]},
                              **body))

    def depart(self, trip_id, who="drv", **body):
        return self.post(who, "/deliveries/%s/depart" % trip_id, body)

    def unload(self, trip_id, project=P1, who="drv"):
        return self.post(who, "/deliveries/%s/stops/%s/unload" % (trip_id, project))

    def accept(self, trip_id, req, qtys, project=P1, who="tech", key=None, **extra):
        """``qtys``: {line number: counted quantity}."""
        return self.post(who, "/deliveries/%s/stops/%s/accept" % (trip_id, project), dict(
            {"lines": [{"request_id": req["id"], "line_id": req["lines"][i]["id"], "qty": q}
                       for i, q in qtys.items()]}, **extra), key)

    def to_the_road(self, req, who="drv", **depart):
        """take → load all → depart; returns the trip id."""
        r = self.take(req, who)
        assert r.status_code == 200, r.text
        tid = r.json()["trip"]["id"]
        assert self.load_all(tid, who).status_code == 200
        r = self.depart(tid, who, **depart)
        assert r.status_code == 200, r.text
        return tid

    def unloaded(self, req, project=P1, who="drv", **depart):
        tid = self.to_the_road(req, who, **depart)
        r = self.unload(tid, project, who)
        assert r.status_code == 200, r.text
        return tid


def code(r):
    detail = r.json().get("detail")
    return detail.get("error_code") if isinstance(detail, dict) else detail
