"""BOT-4 · FLOW-001 / Р184: кой вижда собственика и телефона на обекта."""
import pytest

from tests.rc90_bot4_support import (  # noqa: F401
    CLIENT_NAME, NO_CONTACT, ORG_A, PHONE, PHONE_SITE, PRJ, ROLES, SITE_NAME, code_of, hdr, ok,
    refused, run,
)

SECRETS = (PHONE, PHONE_SITE, CLIENT_NAME, SITE_NAME)
OFFICE_AND_LEAD = ("Owner", "Admin", "Accountant", "SiteManager", "Technician")


def leaked(r):
    return [s for s in SECRETS if s in r.text]


def _phones(r):
    return [s for s in (PHONE, PHONE_SITE, SITE_NAME) if s in r.text]


async def _no_contact(c, role, path, allow_403=False):
    r = await c.get(path, headers=hdr(ROLES[role]))
    if allow_403 and r.status_code == 403:
        return
    assert r.status_code == 200, (role, path, r.status_code, r.text[:300])
    assert not leaked(r), (role, path, leaked(r))


# ─────────────────────────────────────────── картата, списъкът, детайлът, таблото
@pytest.mark.parametrize("role", NO_CONTACT)
def test_01_site_card_hides_the_contact_and_keeps_navigation(monkeypatch, role):
    async def sc(c, op):
        r = await c.get(f"/api/projects/{PRJ}/site-card", headers=hdr(ROLES[role]))
        card = ok(r)
        assert card["contact"] is None and card["contact_hidden"] is True
        assert card["navigation_url"].endswith("destination=42.5,23.3")
        assert card["access_notes"] == "Портал откъм двора" and card["address_text"]
        assert not leaked(r), leaked(r)
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", NO_CONTACT)
def test_02_list_detail_dashboard_carry_no_phone_and_no_site_contact(monkeypatch, role):
    async def sc(c, op):
        for path in ("/api/projects", f"/api/projects/{PRJ}", f"/api/projects/{PRJ}/dashboard"):
            r = await c.get(path, headers=hdr(ROLES[role]))
            assert r.status_code == 200, (path, r.status_code, r.text[:300])
            assert not _phones(r), (role, path, _phones(r))
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", NO_CONTACT)
def test_03_owner_name_is_not_in_list_and_detail_invoice_details(monkeypatch, role):
    async def sc(c, op):
        await _no_contact(c, role, "/api/projects")
        await _no_contact(c, role, f"/api/projects/{PRJ}")
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", OFFICE_AND_LEAD)
def test_04_office_technician_and_manager_see_contact_and_call_link(monkeypatch, role):
    async def sc(c, op):
        card = ok(await c.get(f"/api/projects/{PRJ}/site-card", headers=hdr(ROLES[role])))
        assert card["contact_hidden"] is False
        assert card["contact"]["name"] == SITE_NAME and card["contact"]["phone"] == PHONE_SITE
        assert card["contact"]["tel_url"] == "tel:+00000000055"
        p = ok(await c.get(f"/api/projects/{PRJ}", headers=hdr(ROLES[role])))
        assert p["site_contact_phone"] == PHONE_SITE
    run(monkeypatch, sc)


# ─────────────────────────────────────────── другите екрани със същите данни
@pytest.mark.parametrize("role", NO_CONTACT)
def test_05_field_site_detail_hides_the_contacts(monkeypatch, role):
    """„Детайл на обекта“ на теренния портал: /technician/site/{id}/detail."""
    async def sc(c, op):
        await _no_contact(c, role, f"/api/technician/site/{PRJ}/detail", allow_403=True)
    run(monkeypatch, sc)


# client-info и search/unified са в clients.py (WP-15) — остават отворени.
_WP15 = pytest.mark.xfail(strict=True, reason="BOT4-13 (WP-15 clients.py)")


@pytest.mark.parametrize("path", [
    pytest.param(f"/api/projects/{PRJ}/client-info", marks=_WP15),
    "/api/persons", "/api/persons/bot4-person",
    pytest.param("/api/clients/search/unified", marks=_WP15)])
def test_06_worker_does_not_get_the_owner_phone_from_client_endpoints(monkeypatch, path):
    async def sc(c, op):
        await _no_contact(c, "Worker", path, allow_403=True)
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-14")
@pytest.mark.parametrize("role", ("Worker", "Driver"))
def test_07_dashboard_of_a_foreign_object_is_refused(monkeypatch, role):
    """Човек, който не е в екипа, не чете таблото на обекта (детайлът му връща 403)."""
    async def sc(c, op):
        await op.project_team.update_many({"user_id": ROLES[role]}, {"$set": {"active": False}})
        refused(await c.get(f"/api/projects/{PRJ}", headers=hdr(ROLES[role])), 403)
        refused(await c.get(f"/api/projects/{PRJ}/site-card", headers=hdr(ROLES[role])), 403)
        refused(await c.get(f"/api/projects/{PRJ}/dashboard", headers=hdr(ROLES[role])), 403)
    run(monkeypatch, sc)


# ─────────────────────────────────────────── лоши стойности
@pytest.mark.parametrize("body", [
    {"site_location": {"lat": 91, "lng": 23}}, {"site_location": {"lat": 42, "lng": -181}},
    {"site_location": {"lat": "abc", "lng": 1}}, {"site_contact_phone": "обади ми се"},
    {"site_access_notes": "x" * 2001}, {"site_contact_name": "x" * 201}])
def test_08_bad_site_values_are_refused(monkeypatch, body):
    async def sc(c, op):
        r = await c.put(f"/api/projects/{PRJ}", headers=hdr("owner-a"), json=body)
        assert r.status_code == 422, (r.status_code, r.text[:300])
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", ("Worker", "Driver", "Viewer", "Warehousekeeper", "Technician",
                                  "Accountant"))
def test_09_only_owner_admin_manager_edit_the_object(monkeypatch, role):
    async def sc(c, op):
        r = await c.put(f"/api/projects/{PRJ}", headers=hdr(ROLES[role]),
                        json={"site_contact_phone": "+000 00 000 099"})
        assert r.status_code == 403, (r.status_code, r.text[:300])
    run(monkeypatch, sc)
