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


# ───────────────────────────────────────────────────────── BOT5-19
@pytest.mark.parametrize("role", NO_CONTACT)
def test_06_no_owner_field_reaches_the_field_roles(monkeypatch, role):
    """И поле, което някой ще добави по-късно в записа (owner_phone, client_name …)."""
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": {
            "owner_name": CLIENT_NAME, "owner_phone": PHONE, "client_name": CLIENT_NAME}})
        for p in await _reads(c, ROLES[role]):
            text = str(p)
            for secret in (CLIENT_NAME, SITE_NAME, PHONE, PHONE_SITE, "bot4-person"):
                assert secret not in text, secret
            assert p["contact_hidden"] is True
            assert p["address_text"] and p["site_location"] and p["site_access_notes"]
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", ("Owner", "Admin", "Accountant", "SiteManager", "Technician"))
def test_07_the_technician_and_the_office_keep_the_contact(monkeypatch, role):
    async def sc(c, op):
        for p in await _reads(c, ROLES[role]):
            assert p["site_contact_phone"] == PHONE_SITE and p["owner_id"] == "bot4-person"
            assert "contact_hidden" not in p
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-12 (членството)
@pytest.mark.parametrize("role", ("Technician", "Worker", "Driver"))
def test_08_field_detail_of_a_foreign_object_is_refused(monkeypatch, role):
    async def sc(c, op):
        url = "/api/technician/site/%s/detail" % PRJ
        ok(await c.get(url, headers=hdr(ROLES[role])))
        await op.project_team.update_many({"user_id": ROLES[role]}, {"$set": {"active": False}})
        refused(await c.get(url, headers=hdr(ROLES[role])), 403)
    run(monkeypatch, sc)


def test_09_the_technician_on_site_keeps_the_phones_in_the_field_detail(monkeypatch):
    async def sc(c, op):
        d = ok(await c.get("/api/technician/site/%s/detail" % PRJ, headers=hdr("tech-a")))
        assert d["contact_owner"]["phone"] == PHONE and d["contact_hidden"] is False
        assert d["contact_responsible"]["phone"] == PHONE_SITE
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-13
CLIENT_READS = ("/api/persons", "/api/persons/bot4-person",
                "/api/persons/find-by-phone?phone=%2B00000000044", "/api/companies",
                "/api/companies/none", "/api/companies/find-by-eik?eik=000000000",
                "/api/projects/%s/invoice-context" % PRJ)


@pytest.mark.parametrize("role", NO_CONTACT)
def test_10_the_client_register_is_closed_for_the_field_roles(monkeypatch, role):
    async def sc(c, op):
        for path in CLIENT_READS:
            refused(await c.get(path, headers=hdr(ROLES[role])), 403)
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", ("Owner", "Admin", "Accountant", "SiteManager", "Technician"))
def test_11_the_office_and_the_technician_read_the_client(monkeypatch, role):
    async def sc(c, op):
        rows = ok(await c.get("/api/persons", headers=hdr(ROLES[role])))
        assert [r["id"] for r in rows] == ["bot4-person"]
        ok(await c.get("/api/companies", headers=hdr(ROLES[role])))
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-22 (всички входове)
SUB_WRITES = (
    ("POST", "/api/subcontractors", {"name": "Бригада X"}),
    ("POST", "/api/subcontractor-packages",
     {"project_id": PRJ, "subcontractor_id": "bot4-sub", "title": "X"}),
    ("POST", "/api/subcontractor-packages/bot4-pkg/confirm", None),
    ("POST", "/api/subcontractor-packages/bot4-pkg/close", None),
    ("POST", "/api/subcontractor-packages/bot4-pkg/lines",
     {"lines": [{"activity_name": "X", "assigned_qty": 1}]}),
    ("POST", "/api/subcontractor-packages/bot4-pkg/lines-from-offer/bot4-offer-1", None),
    ("DELETE", "/api/subcontractor-package-lines/bot4-pl", None),
    ("POST", "/api/subcontractor-acts",
     {"package_id": "bot4-pkg", "lines": [{"package_line_id": "bot4-pl",
                                           "current_certified_qty": 1}]}))


@pytest.mark.parametrize("role", ("Technician",) + NO_CONTACT)
def test_12_every_subcontractor_write_is_closed_for_the_field_roles(monkeypatch, role):
    async def sc(c, op):
        for method, path, body in SUB_WRITES:
            refused(await c.request(method, path, headers=hdr(ROLES[role]), json=body), 403)
        assert (await op.subcontractor_packages.find_one({"id": "bot4-pkg"}))["status"] == "confirmed"
        assert await op.subcontractor_package_lines.count_documents({"id": "bot4-pl"}) == 1
    run(monkeypatch, sc)


def test_13_a_site_manager_works_only_on_the_own_project(monkeypatch):
    async def sc(c, op):
        method, path, body = SUB_WRITES[-1]
        ok(await c.request(method, path, headers=hdr("site-a"), json=body), 201)
        await op.project_team.update_many({"user_id": "site-a"}, {"$set": {"active": False}})
        for method, path, body in SUB_WRITES[1:]:
            refused(await c.request(method, path, headers=hdr("site-a"), json=body), 403)
        assert await op.subcontractor_acts.count_documents({}) == 1
    run(monkeypatch, sc)
