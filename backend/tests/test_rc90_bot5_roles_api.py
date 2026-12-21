"""
BOT-5 «Данни и права» — API scenarios, WP-01 (FLOW-002, FLOW-048; Р57, Р96, Р182, Р100, Р200).

Code-level: the whole ``server.app`` on mongomock (see rc90_bot5_common.py), one invented firm with
the 8 role users + Owner, JWTs the routes really verify. Nothing here touches :8080 / :8091.
A scenario that fails because of a program bug is ``xfail(strict=True, reason="BOT5-NN")``;
the bug list is docs/qa/rc90/BOT-5.md.

    PYTHONPATH=. pytest tests/test_rc90_bot5_roles_api.py -q --noconftest
"""
from __future__ import annotations

import pytest

from tests.rc90_bot5_common import (
    FIELD, ORG, ORG_OTHER, PASSWORD, ROLES8, UID, UID_OTHER_OWNER, build_world, hdr, money_leaks,
)

pytest.importorskip("mongomock_motor")


@pytest.fixture(scope="module")
def world():
    mp = pytest.MonkeyPatch()
    w = build_world(mp)
    yield w
    mp.undo()


def fresh(monkeypatch, **kw):
    return build_world(monkeypatch, **kw)


# ═════════════════════════════════════════════════ 1. eight users, one per role (WP-01 «Приемане»)
def test_01_each_of_the_eight_roles_logs_in_and_is_who_it_says(world):
    for role in ["Owner"] + ROLES8:
        r = world.c.post("/api/auth/login", json={"email": f"{UID[role]}@bot5.example",
                                                  "password": PASSWORD})
        assert r.status_code == 200, (role, r.text)
        token = r.json().get("access_token") or r.json().get("token")
        assert token, (role, list(r.json()))
        me = world.c.get("/api/auth/me", headers={"Authorization": "Bearer " + token})
        assert me.status_code == 200 and me.json()["role"] == role, (role, me.text)


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_02_owner_creates_one_user_per_role_in_the_test_firm(monkeypatch, mode):
    """WP-01: «бот създава 8 потребителя (по един за всяка роля, вкл. Работник и Шофьор)»; the
    test firm has no 3-person limit (FLOW-050)."""
    w = fresh(monkeypatch, mode=mode)
    ids = {}
    for role in ROLES8:
        r = w.post("Owner", "/api/users", json={
            "email": f"new-{role.lower()}@bot5-new.example", "password": PASSWORD,
            "first_name": "Нов", "last_name": role, "role": role, "phone": "000"})
        assert r.status_code == 201, (mode, role, r.text)
        assert r.json()["role"] == role and "password_hash" not in r.json()
        ids[role] = r.json()["id"]
    for role in ("Worker", "Driver"):
        login = w.c.post("/api/auth/login", json={"email": f"new-{role.lower()}@bot5-new.example",
                                                  "password": PASSWORD})
        assert login.status_code == 200, (role, login.text)
    # a role outside the nine is refused and nothing is written
    n = w.run(w.op.users.count_documents({"org_id": ORG}))
    r = w.post("Owner", "/api/users", json={"email": "x@bot5-new.example", "password": PASSWORD,
                                            "first_name": "А", "last_name": "Б", "role": "Foreman"})
    assert r.status_code == 400
    assert w.run(w.op.users.count_documents({"org_id": ORG})) == n


@pytest.mark.parametrize("who", [r for r in ROLES8 if r != "Admin"])
def test_03_only_owner_and_admin_create_users(world, who):
    r = world.post(who, "/api/users", json={
        "email": f"deny-{who.lower()}@bot5-new.example", "password": PASSWORD,
        "first_name": "Х", "last_name": "У", "role": "Viewer"})
    assert r.status_code == 403, (who, r.status_code, r.text)
    assert world.run(world.op.users.count_documents({"email": f"deny-{who.lower()}@bot5-new.example"})) == 0


def test_03b_admin_does_not_create_an_owner(world):
    """R0-03 (AUD-025): nobody gives a role above their own."""
    r = world.post("Admin", "/api/users", json={
        "email": "admin-made-owner@bot5-new.example", "password": PASSWORD,
        "first_name": "Х", "last_name": "У", "role": "Owner"})
    assert r.status_code == 403, r.text
    assert world.run(world.op.users.count_documents({"email": "admin-made-owner@bot5-new.example"})) == 0


# ═════════════════════════════════════════════════ 2. Р182 — a field role sees no money
FIELD_ENDPOINTS = [
    "/api/auth/me", "/api/projects", "/api/projects/prj-a", "/api/dashboard/stats",
    "/api/work-sessions/my-today", "/api/my-hours-summary", "/api/employees/{me}",
    "/api/employees/{me}/dashboard", "/api/advances", "/api/payslips", "/api/payment-slips",
    "/api/settings/workers-see-pay", "/api/attendance/my-today", "/api/work-reports/my-today",
    "/api/technician/my-sites", "/api/technician/site/prj-a/detail", "/api/users",
]


# bug register: docs/qa/rc90/BOT-5.md
KNOWN_MONEY = {
    ("/api/projects", r): "BOT5-01" for r in FIELD
}
KNOWN_MONEY.update({("/api/projects/prj-a", r): "BOT5-01" for r in FIELD})
KNOWN_MONEY.update({("/api/work-sessions/my-today", r): "BOT5-02" for r in FIELD})
KNOWN_MONEY.update({("/api/employees/{me}", r): "BOT5-03" for r in FIELD})
KNOWN_MONEY.update({("/api/employees/{me}/dashboard", r): "BOT5-03" for r in FIELD})
KNOWN_MONEY.update({(p, "Technician"): "BOT5-04" for p in ("/api/advances", "/api/payslips", "/api/payment-slips")})


def _money_cases():
    for role in FIELD:
        for path in FIELD_ENDPOINTS:
            bug = KNOWN_MONEY.get((path, role))
            marks = [pytest.mark.xfail(strict=True, reason=bug)] if bug else []
            yield pytest.param(role, path, marks=marks, id=f"{path}-{role}")


@pytest.mark.parametrize("role,path", list(_money_cases()))
def test_04_field_roles_get_no_money_from_their_own_endpoints(world, role, path, request):
    p = path.replace("{me}", UID[role])
    r = world.get(role, p)
    assert r.status_code < 500, (role, p, r.status_code, r.text[:200])
    if r.status_code != 200:
        return                                        # refused / empty: no money either
    assert money_leaks(r.json()) == [], (role, p, money_leaks(r.json()))


@pytest.mark.parametrize("role", FIELD)
def test_04b_pay_summary_is_closed_to_the_field_even_when_the_switch_is_on(world, role):
    world.run(world.op.organizations.update_one({"id": ORG}, {"$set": {"workers_see_pay": True}}))
    try:
        r = world.get(role, "/api/my-pay-summary")
        assert r.status_code == 403, (role, r.text)
        s = world.get(role, "/api/settings/workers-see-pay").json()
        assert s["enabled"] is False
    finally:
        world.run(world.op.organizations.update_one({"id": ORG}, {"$set": {"workers_see_pay": False}}))


def test_04c_hours_view_is_own_hours_without_an_amount(world):
    r = world.get("Worker", "/api/my-hours-summary", params={"date_from": "2026-12-01",
                                                             "date_to": "2026-12-31"})
    assert r.status_code == 200, r.text
    assert money_leaks(r.json()) == []
    assert r.json()["total_hours"] == 6                    # his own line only (6 h), not 3 × 6


def test_04d_money_roles_still_see_the_money(world):
    """A positive control: the same data IS visible to the Owner (so the checks above bite)."""
    r = world.get("Owner", "/api/projects/prj-a")
    assert r.status_code == 200 and money_leaks(r.json()) != []


# ═════════════════════════════════════════════════ 3. Техникът не отваря /finance
FINANCE_GETS = ["/api/finance/accounts", "/api/finance/invoices", "/api/finance/payments",
                "/api/pay-runs", "/api/overhead/costs", "/api/finance/stats"]


# SiteManager is left out on purpose: finance.py lets him read PROJECT-LINKED invoices of his own
# projects (a legacy rule, not a WP-01 change); company finance for him is refused below.
@pytest.mark.parametrize("who", ["Technician", "Worker", "Driver", "Warehousekeeper", "Viewer"])
@pytest.mark.parametrize("path", FINANCE_GETS)
def test_05_non_finance_roles_are_refused_company_finance(world, who, path):
    r = world.get(who, path)
    assert r.status_code in (403, 404), (who, path, r.status_code, r.text[:160])
    if r.status_code == 404:
        pytest.skip("route does not exist: " + path)    # the existence check is below
    assert money_leaks(r.json()) == []


@pytest.mark.parametrize("who", ["Owner", "Admin", "Accountant"])
def test_05b_the_finance_roles_open_finance(world, who):
    assert world.get(who, "/api/finance/accounts").status_code == 200


def test_05c_finance_routes_the_checks_use_exist(world):
    import server
    have = {r.path for r in server.app.routes if hasattr(r, "path")}
    for p in ("/api/finance/accounts", "/api/finance/invoices", "/api/finance/payments", "/api/pay-runs"):
        assert p in have, p


# ═════════════════════════════════════════════════ 4. FLOW-048 — only Krum names a leader
def _team_rows(w, project, user):
    return w.run(w.op.project_team.count_documents({"project_id": project, "user_id": user}))


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_06_site_manager_cannot_add_a_site_manager(monkeypatch, mode):
    """Needs the FLOW-048 patch of docs/ops/RC90_WP01_ROLES.md §6 (not in rc90/int — BOT5-06)."""
    w = fresh(monkeypatch, mode=mode)
    # the SiteManager runs prj-a (he is on the team); a Viewer is the candidate
    r = w.post("SiteManager", "/api/projects/prj-a/team",
               json={"user_id": UID["Viewer"], "role_in_project": "SiteManager"})
    assert r.status_code == 403, (r.status_code, r.text)
    assert _team_rows(w, "prj-a", UID["Viewer"]) == 0


def test_06z_the_flow048_patch_is_in_routes_projects():
    from tests.rc90_bot5_frontend import REPO
    src = (REPO / "backend" / "app" / "routes" / "projects.py").read_text(encoding="utf-8")
    assert "require_team_role_assignable(user, data.role_in_project)" in src, "BOT5-06: patch §6 not applied"


@pytest.mark.xfail(strict=True, reason="BOT5-05")
def test_06y_site_manager_cannot_name_a_leader_through_the_project_record(monkeypatch):
    """FLOW-048 §2: «само Крум назначава, сменя, премахва … ръководител»."""
    w = fresh(monkeypatch)
    r = w.put("SiteManager", "/api/projects/prj-a", json={"default_site_manager_id": UID["Viewer"]})
    assert r.status_code == 403, (r.status_code, r.text[:200])
    p = w.run(w.op.projects.find_one({"id": "prj-a"}))
    assert p.get("default_site_manager_id") in (None, "", UID["SiteManager"])


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_06b_owner_and_admin_do_appoint_a_site_manager(monkeypatch, mode):
    w = fresh(monkeypatch, mode=mode)
    for who, cand in (("Owner", "Viewer"), ("Admin", "Accountant")):
        r = w.post(who, "/api/projects/prj-b/team",
                   json={"user_id": UID[cand], "role_in_project": "SiteManager"})
        assert r.status_code in (200, 201), (who, r.status_code, r.text)
        assert _team_rows(w, "prj-b", UID[cand]) == 1


def test_06c_a_site_manager_may_still_add_a_technician_to_his_own_project(monkeypatch):
    w = fresh(monkeypatch)
    r = w.post("SiteManager", "/api/projects/prj-a/team",
               json={"user_id": UID["Viewer"], "role_in_project": "Technician"})
    assert r.status_code in (200, 201), (r.status_code, r.text)
    assert _team_rows(w, "prj-a", UID["Viewer"]) == 1


@pytest.mark.parametrize("who", ["Technician", "Worker", "Driver", "Viewer", "Warehousekeeper"])
def test_06d_no_field_or_viewer_role_changes_a_team(monkeypatch, who):
    w = fresh(monkeypatch)
    r = w.post(who, "/api/projects/prj-a/team",
               json={"user_id": UID["Viewer"], "role_in_project": "Technician"})
    assert r.status_code == 403, (who, r.status_code, r.text)
    assert _team_rows(w, "prj-a", UID["Viewer"]) == 0


# ═════════════════════════════════════════════════ 5. FLOW-002 — смяна на ставка: втори човек
@pytest.mark.xfail(strict=True, reason="BOT5-07")
def test_07_a_rate_change_waits_for_a_second_person(monkeypatch):
    """FLOW-002 «Двустепенно одобрение»: «промяна на заплата или ставка» — two different
    authorised persons; «Един човек не може да изпълни и двете стъпки»."""
    w = fresh(monkeypatch)
    before = w.run(w.op.employee_profiles.find_one({"user_id": UID["Worker"]}, {"_id": 0}))
    r = w.put("Accountant", f"/api/employees/{UID['Worker']}", json={"hourly_rate": 55.5})
    after = w.run(w.op.employee_profiles.find_one({"user_id": UID["Worker"]}, {"_id": 0}))
    assert r.status_code in (200, 202, 409, 423), r.text
    assert after["hourly_rate"] == before["hourly_rate"], \
        "the new rate is already in force — nobody else confirmed it"


@pytest.mark.xfail(strict=True, reason="BOT5-07")
def test_07b_the_same_person_cannot_confirm_his_own_rate_change(monkeypatch):
    """If a pending-change mechanism exists, its approval route must exist and refuse the author."""
    import server
    paths = {r.path for r in server.app.routes if hasattr(r, "path")}
    assert any("rate" in p and "approv" in p for p in paths), "no approval route for a rate change"


def test_07c_a_money_write_by_a_non_payroll_role_is_refused(monkeypatch):
    w = fresh(monkeypatch)
    for who in ("Technician", "Worker", "Driver", "Viewer", "Warehousekeeper", "SiteManager"):
        r = w.put(who, f"/api/employees/{UID['Worker']}", json={"hourly_rate": 1.0})
        assert r.status_code == 403, (who, r.status_code)
    rate = w.run(w.op.employee_profiles.find_one({"user_id": UID["Worker"]}))["hourly_rate"]
    assert rate == 31.77


# ═════════════════════════════════════════════════ 6. «Права» (FLOW-002) and the audit
@pytest.mark.parametrize("who", ["Owner", "Admin"])
def test_08_owner_and_admin_read_the_rights_of_a_person(world, who):
    r = world.get(who, f"/api/users/{UID['Technician']}/permissions")
    assert r.status_code == 200, r.text
    assert r.json().get("assignments") is not None or r.json().get("role") or r.json()


@pytest.mark.parametrize("who", ["SiteManager", "Technician", "Worker", "Accountant",
                                 "Warehousekeeper", "Driver", "Viewer"])
def test_08b_nobody_else_reads_the_rights_of_a_person(world, who):
    r = world.get(who, f"/api/users/{UID['Technician']}/permissions")
    assert r.status_code == 403, (who, r.status_code)


def test_08c_the_rights_of_another_firm_are_not_there(world):
    other = world.get("Owner", f"/api/users/{UID_OTHER_OWNER}/permissions")
    assert other.status_code == 404
    mine_from_other = world.c.get(f"/api/users/{UID['Worker']}/permissions", headers=hdr(UID_OTHER_OWNER))
    assert mine_from_other.status_code in (403, 404)


def test_09_a_role_change_leaves_an_audit_event_and_follows_the_assignment(monkeypatch):
    """FLOW-002: «промяна на права без AuditEvent» is forbidden."""
    w = fresh(monkeypatch, mode="shadow")
    r = w.put("Owner", f"/api/users/{UID['Viewer']}", json={"role": "Technician"})
    assert r.status_code == 200, r.text
    events = w.run(w.op.audit_events.find({"action": "user.role_status_changed"}, {"_id": 0}).to_list(10))
    assert events, "no audit event for the role change"
    assert events[0].get("target_id") == UID["Viewer"] or UID["Viewer"] in str(events[0])


def test_09b_nobody_changes_their_own_role(monkeypatch):
    w = fresh(monkeypatch)
    r = w.put("Admin", f"/api/users/{UID['Admin']}", json={"role": "Owner"})
    assert r.status_code in (400, 403), r.text
    assert w.run(w.op.users.find_one({"id": UID["Admin"]}))["role"] == "Admin"


# ═════════════════════════════════════════════════ 7. tenant isolation (FLOW-002 «един клиент…»)
def test_10_the_other_firm_sees_nothing_of_ours(world):
    h = hdr(UID_OTHER_OWNER)
    assert world.c.get("/api/projects/prj-a", headers=h).status_code in (403, 404)
    users = world.c.get("/api/users", headers=h).json()
    assert all(u["org_id"] == ORG_OTHER for u in users)
    assert world.c.get("/api/projects", headers=h).json() == []


# ═════════════════════════════════════════════════ 8. the field warehouse flag (RC90_FIELD_WAREHOUSE_RIGHTS)
GATE = "/api/warehouse/canonical/movements"


def _gate_status(w, role):
    """403 = refused at the route's role gate; 422 = through the gate, body rejected."""
    return w.post(role, GATE, json={}).status_code


@pytest.mark.parametrize("flag", [False, True])
def test_11_route_gate_follows_the_flag(monkeypatch, flag):
    w = fresh(monkeypatch, field_flag=flag)
    for role in ("Driver", "Technician"):
        s = _gate_status(w, role)
        assert (s != 403) is flag, (role, flag, s)
    for role in ("Worker", "Viewer"):                   # never, flag or not
        assert _gate_status(w, role) == 403, (role, flag)
    assert _gate_status(w, "Warehousekeeper") != 403


def test_11b_driver_sends_but_does_not_accept_technician_accepts_and_brings_himself(monkeypatch):
    from app.permissions.catalog import role_actions
    monkeypatch.setenv("RC90_FIELD_WAREHOUSE_RIGHTS", "1")
    d, t = role_actions("driver"), role_actions("LEGACY_TECHNICIAN")
    assert "warehouse.dispatch_to_project" in d and "warehouse.accept_delivery" not in d
    # WP-01b (Р186: „кой докарва — шофьор или техникът сам“): on his own projects only (11c)
    assert "warehouse.accept_delivery" in t and "warehouse.dispatch_to_project" in t
    for w in ("worker", "LEGACY_VIEWER"):
        assert not {a for a in role_actions(w) if a.startswith("warehouse.")}, w
    for r in (d, t):                                   # no money action rides along
        assert not {a for a in r if a.startswith(("finance.", "payment.", "pay_run"))}


def test_11c_technician_accepts_only_on_his_own_project(monkeypatch):
    import asyncio
    from app.services.warehouse_movements.errors import PermissionDeniedError
    from app.services.warehouse_movements.legacy_gate import ensure_project_relation
    monkeypatch.setenv("RC90_FIELD_WAREHOUSE_RIGHTS", "1")
    w = fresh(monkeypatch, field_flag=True)

    async def check(project_ids):
        await ensure_project_relation(w.op, ORG, UID["Technician"], {"LEGACY_TECHNICIAN"}, project_ids)

    w.run(check({"prj-a"}))                                           # his project: fine
    for other in ({"prj-b"}, {"prj-a", "prj-b"}, set()):              # not his / mixed / none
        with pytest.raises(PermissionDeniedError):
            w.run(check(other))


def test_11d_the_frontend_mirror_knows_the_field_warehouse_rights():
    """The screen shows an action only when the mirror says the role holds it; with the flag on
    the driver's «Натоварено — тръгвам» and the technician's «Приеми» must be in the mirror."""
    import json
    from tests.rc90_bot5_frontend import SRC
    wh = json.loads((SRC / "lib" / "warehouseCanonicalAccess.json").read_text(encoding="utf-8"))
    acts = wh["field_warehouse_grants"]["role_actions"]          # WP-01b: used only while the server says the flag is on
    assert "warehouse.dispatch_to_project" in acts.get("driver", []), "driver dispatch is not in the mirror"
    assert "warehouse.accept_delivery" in acts.get("LEGACY_TECHNICIAN", []), "technician accept is not in the mirror"


# ═════════════════════════════════════════════════ 9. Р57 and Р184
def test_12_there_is_no_separate_manager_role_owner_is_the_manager():
    """Р57: Owner = Собственик/Управител, отделна роля Управител няма."""
    from app import constants
    assert not any(r.lower() in ("manager", "управител", "projectmanager") for r in constants.ROLES)
    assert len(constants.ROLES) == 9 and "Worker" in constants.ROLES


@pytest.mark.xfail(strict=True, reason="BOT5-19")
@pytest.mark.parametrize("role", ["Worker", "Driver"])
def test_13_the_worker_gets_the_site_but_not_the_owner_and_phone(monkeypatch, role):
    """Р184: «Работникът вижда адреса, описанието и бутона „Навигация“, но БЕЗ собственика и
    телефона». WP-12 adds the owner/phone fields to the project record; GET /projects returns
    the raw record, so whatever WP-12 stores there reaches the Worker."""
    w = fresh(monkeypatch)
    w.run(w.op.projects.update_one({"id": "prj-a"}, {"$set": {
        "owner_phone": "0000 111 222", "owner_name": "Петър Измислен",
        "access_description": "Вход откъм двора"}}))
    for path in ("/api/projects", "/api/projects/prj-a"):
        r = w.get(role, path)
        assert r.status_code == 200, (path, r.text[:100])
        text = r.text
        assert "0000 111 222" not in text and "Петър Измислен" not in text, (role, path)
