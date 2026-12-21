"""
RC90 WP-12, поправки по BOT-5 (обекти): пари, ръководител и клиент в записа на обекта.

  BOT5-01 — Р182 / FLOW-037 §3.4: теренните роли не получават сума в €;
  BOT5-05 — FLOW-048 §2 / FLOW-002: ръководителят се сменя само от Собственик / Админ;
  BOT5-19 — Р184: Работник / Шофьор / Наблюдател / Складодържател без собственика и телефона.

Харнесът е на BOT-4 (``rc90_bot4_support``): HTTP през ASGI, истински JWT, mongomock.
"""
import pytest

from tests.rc90_bot4_support import (
    CLIENT_NAME, NO_CONTACT, PHONE, PHONE_SITE, PRJ, ROLES, SITE_NAME, hdr, ok, refused, run)

FINANCE = ("Owner", "Admin", "Accountant")
NOT_FINANCE = ("SiteManager", "Technician", "Worker", "Driver", "Viewer", "Warehousekeeper")
MONEY = {"budget_planned": 123456.78, "contract_total": 98765.43}


async def _reads(c, uid):
    listed = ok(await c.get("/api/projects", headers=hdr(uid)))
    return [next(p for p in listed if p["id"] == PRJ),
            ok(await c.get("/api/projects/%s" % PRJ, headers=hdr(uid)))]


# ───────────────────────────────────────────────────────── BOT5-01
@pytest.mark.parametrize("mode", ("off", "enforce"))
@pytest.mark.parametrize("role", NOT_FINANCE)
def test_01_no_money_in_the_project_record(monkeypatch, role, mode):
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": MONEY})
        for p in await _reads(c, ROLES[role]):
            assert not set(MONEY) & set(p), sorted(p)
            assert p["name"] and p["status"] == "Active"        # останалото е там
            assert p["team_count"] >= 1
    run(monkeypatch, sc, mode=mode)


@pytest.mark.parametrize("role", FINANCE)
def test_02_the_office_still_sees_the_budget(monkeypatch, role):
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": MONEY})
        for p in await _reads(c, ROLES[role]):
            assert p["budget_planned"] == 123456.78
    run(monkeypatch, sc)


def test_03_the_answer_of_an_edit_carries_no_money_for_a_site_manager(monkeypatch):
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": MONEY})
        p = ok(await c.put("/api/projects/%s" % PRJ, headers=hdr("site-a"),
                           json={"notes": "ключът е при домакина"}))
        assert p["notes"] == "ключът е при домакина" and not set(MONEY) & set(p)
        # формата му е без бюджета: записът не го трие
        assert (await op.projects.find_one({"id": PRJ}))["budget_planned"] == 123456.78
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT5-05
@pytest.mark.parametrize("mode", ("off", "enforce"))
@pytest.mark.parametrize("value", ("tech-a", "site-a", ""))
def test_04_site_manager_does_not_change_the_leader(monkeypatch, value, mode):
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": {"default_site_manager_id": "admin-a"}})
        r = await c.put("/api/projects/%s" % PRJ, headers=hdr("site-a"),
                        json={"default_site_manager_id": value, "notes": "x"})
        refused(r, 403)
        assert r.json()["detail"]["error_code"] == "TEAM_LEADER_APPOINT_OWNER_ONLY"
        doc = await op.projects.find_one({"id": PRJ})
        assert doc["default_site_manager_id"] == "admin-a" and doc.get("notes") != "x"
    run(monkeypatch, sc, mode=mode)


def test_05_unchanged_leader_passes_and_the_owner_changes_it(monkeypatch):
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": {"default_site_manager_id": "site-a"}})
        url = "/api/projects/%s" % PRJ
        ok(await c.put(url, headers=hdr("site-a"),        # формата праща и непроменените полета
                       json={"default_site_manager_id": "site-a", "notes": "нова бележка"}))
        for who in ("owner-a", "admin-a"):
            p = ok(await c.put(url, headers=hdr(who), json={"default_site_manager_id": "tech-a"}))
            assert p["default_site_manager_id"] == "tech-a"
    run(monkeypatch, sc)
