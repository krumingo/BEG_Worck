"""
RC90 WP-05 — the repairs of the BOT-2 findings (docs/qa/rc90/BOT-2.md), beyond the
bot's own scenarios (test_rc90_bot2_03_bugs.py). FastAPI TestClient on mongomock
(tests/rc90_bot2_support.py): real transactions and parallel writes are NOT proven here.
"""
import pytest

from tests.rc90_bot2_support import (
    GLUE, ITEM_OTHER, ORG, OTHER, P1, TILE, World, code,
)


@pytest.fixture
def w(monkeypatch):
    world = World(monkeypatch)
    world.stock(GLUE, 100)
    world.stock(TILE, 100)
    yield world
    world.close()


def _ok(r):
    assert r.status_code in (200, 201), r.text
    return r.json()


# ═══════════════ BOT2-01 — the articles the office picks from (Р186, FLOW-032)
def test_items_are_found_by_any_word_best_first_and_only_ours(w):
    w.db.md_item.insert_many([
        {"id": "it-real", "tenant_id": ORG, "display_name": "Лепило C2TE (гъвкаво)",
         "canonical_unit": "чувал", "status": "active"},
        {"id": "it-old", "tenant_id": ORG, "display_name": "Лепило старо",
         "canonical_unit": "чувал", "status": "merged", "merged_into": "it-real"},
        {"id": "it-arch", "tenant_id": ORG, "display_name": "Лепило архив", "status": "archived"}])
    res = _ok(w.get("owner", "/items?q=ЛЕПИЛО за плочки"))
    ids = [i["id"] for i in res["items"]]
    assert ids[0] == GLUE and res["items"][0]["exact"] is True
    assert set(ids) == {GLUE, "it-real", TILE}                 # not merged / archived / foreign
    assert {i["id"]: i["name"] for i in res["items"]}["it-real"] == "Лепило C2TE (гъвкаво)"
    assert res["items"][0]["unit"] == "чувал" and res["more"] is False
    every = _ok(w.get("admin", "/items"))["items"]
    assert ITEM_OTHER not in [i["id"] for i in every] and len(every) == 4
    assert len(_ok(w.get("owner", "/items?limit=1"))["items"]) == 1
    assert _ok(w.get("owner", "/items?limit=1"))["more"] is True
    assert _ok(w.get("owner", "/items?q=.*"))["items"] == []    # text, never a pattern
    assert [i["id"] for i in _ok(w.get("owner-o", "/items"))["items"]] == [ITEM_OTHER]


def test_only_the_roles_that_approve_read_the_items(w):
    for who in ("sm", "tech", "worker", "drv", "whk", "viewer"):
        assert code(w.get(who, "/items")) == "DECIDER_ONLY", who


def test_a_field_text_line_is_approved_with_the_article_found_by_its_name(w):
    req = w.new_request(lines=[{"material_name": "профил ud", "qty": 5, "unit": "бр"}])
    [item] = [i for i in _ok(w.get("owner", "/items?q=профил ud"))["items"] if i["exact"]]
    r = w.approve(req, items={req["lines"][0]["id"]: item["id"]})
    assert _ok(r)["lines"][0]["item_id"] == item["id"]


def test_the_name_of_a_master_item_comes_from_display_name(w):
    w.db.md_item.insert_one({"id": "it-dn", "tenant_id": ORG, "display_name": "Гипс 25 кг",
                             "canonical_unit": "чувал", "status": "active"})
    req = w.new_request(lines=[{"item_id": "it-dn", "qty": 1}])
    assert req["lines"][0]["material_name"] == "Гипс 25 кг"
