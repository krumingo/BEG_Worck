"""
RC90 fix-06 — what the REAL application answers. The BOT-2 support app mounts only a few
routers, so it could not see that ``GET /api/items`` was already taken by the old register
(``routes/items.py``): the first registered route wins and the second is never reached.

mongomock (tests/rc90_bot2_support.py); no real database, no startup events.
"""
import os
import re
from collections import defaultdict

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:1")
os.environ.setdefault("DB_NAME", "wp06_unit_never_connected")
os.environ.setdefault("JWT_SECRET", "wp06-unit-only-" + "x" * 32)

import pytest
from fastapi.testclient import TestClient

from tests.rc90_bot2_support import GLUE, ITEM_OTHER, ORG, WH, World, code

SEARCH = "/material-requests/items"

#: (method, path) registered more than once, known and accepted. Empty on 21.12.2026.
#: A new pair is a mistake: only the first route ever answers.
KNOWN_DUPLICATES = frozenset()


def _app():
    import server
    return server.app


@pytest.fixture
def w(monkeypatch):
    app = _app()                               # before World: it swaps the db of what is loaded
    world = World(monkeypatch)
    import server
    monkeypatch.setattr(server, "db", world.adb)
    monkeypatch.setattr(server, "client", world.client)
    world.stock(GLUE, 100)
    small = world.http
    world.http = TestClient(app, raise_server_exceptions=False)
    yield world
    world.http = small
    world.close()


def _ok(r):
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_the_search_answers_from_md_item_and_its_id_is_approved(w):
    # the same name in the old register, under an id the approval does not know
    w.db.items.insert_one({"id": "old-1", "org_id": ORG, "name": "Лепило за плочки", "sku": "L-1",
                           "is_active": True})
    res = _ok(w.get("owner", SEARCH + "?q=лепило"))
    assert [i["id"] for i in res["items"]] == [GLUE]
    assert w.db.md_item.find_one({"id": GLUE, "tenant_id": ORG})
    assert ITEM_OTHER not in [i["id"] for i in _ok(w.get("owner", SEARCH))["items"]]

    req = _ok(w.post("tech", "/material-requests", {
        "project_id": "prj-bot2-1", "needed_when": "today",
        "lines": [{"material_name": "лепило", "qty": 5, "unit": "чувал"}]}))
    lid = req["lines"][0]["id"]
    if req["status"] == "draft":
        req = _ok(w.post("tech", "/material-requests/%s/submit" % req["id"]))
    url = "/material-requests/%s/approve" % req["id"]
    body = {"source": {"type": "warehouse", "warehouse_id": WH}, "delivery_mode": "pool"}
    assert w.post("owner", url, dict(body, items={lid: "old-1"})).status_code in (404, 409, 422)
    got = _ok(w.post("owner", url, dict(body, items={lid: res["items"][0]["id"]})))
    assert got["status"] == "approved" and got["lines"][0]["item_id"] == GLUE


def test_only_owner_and_admin_search(w):
    _ok(w.get("admin", SEARCH))
    for who in ("sm", "tech", "worker", "drv", "whk", "viewer"):
        assert code(w.get(who, SEARCH)) == "DECIDER_ONLY", who


def test_the_old_register_keeps_its_address(w):
    """ItemsPage, SalesWindow and BatchesTab read it."""
    w.db.items.insert_one({"id": "old-1", "org_id": ORG, "name": "Стар запис", "sku": "S-1",
                           "is_active": True})
    res = _ok(w.get("owner", "/items?search=стар"))
    assert "old-1" in [i["id"] for i in res["items"]]


def duplicates(app):
    """{(method, path)} registered more than once; the names of the parameters do not matter."""
    seen = defaultdict(list)
    for route in app.routes:
        for method in getattr(route, "methods", None) or ():
            path = re.sub(r"\{[^}:]*(:[^}]*)?\}", r"{\1}", route.path)
            seen[(method, path)].append("%s.%s" % (route.endpoint.__module__, route.endpoint.__name__))
    return {k: v for k, v in seen.items() if len(v) > 1}


def test_no_route_repeats_a_method_and_a_path():
    app = _app()
    assert len(app.routes) > 900               # the whole application, not a part of it
    found = duplicates(app)
    new = {k: v for k, v in found.items() if k not in KNOWN_DUPLICATES}
    assert not new, "Only the first route answers, the next ones are never reached: %s" % new
    assert KNOWN_DUPLICATES <= set(found), "Remove the repaired pairs from KNOWN_DUPLICATES"


def test_the_guard_sees_a_repeated_route():
    from fastapi import FastAPI
    app = FastAPI()
    app.get("/x/{a}")(lambda a: a)
    app.post("/x/{b}")(lambda b: b)
    assert not duplicates(app)
    app.get("/x/{c}")(lambda c: c)
    assert set(duplicates(app)) == {("GET", "/x/{}")}
