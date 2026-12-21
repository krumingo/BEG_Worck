"""
RC90 WP-12 — the project page: site card (Р184), pause / resume and financial close
(FLOW-001 P-04A, P-10), act layers, „Фактурирай акта“, сторно на акт (FLOW-004), author ≠
confirmer on a subcontractor act (FLOW-021, Р100), „Кой плаща“ (FLOW-007).

Plan: ``docs/ops/MASTER_PLAN_90.md`` (origin/docs/master-plan-90) block WP-12, „Приемане“:
  * от приета оферта акт 40% → остатък 60% → „Фактурирай акта“ → чернова на фактура с връзка;
  * опит за акт над договореното → отказ;
  * авторът на акта на подизпълнител не може да го потвърди;
  * обект с координати → „📍 Навигация“ отваря картата.

Harness: PAY-01 (tests/test_pay_01_payment_reversal.py — tenants A/B, real JWT users, FLOW-002
RoleAssignments) + the WP-12 routers, PERMISSION_SERVICE_MODE off / shadow / enforce. The
scenarios that write acts / statuses need MongoDB transactions: they run only on a disposable
LOCAL replica set named by ``W0_03_REAL_MONGO_URL`` (skipped otherwise). The DB-free checks
at the bottom always run. Synthetic data only (no real names / phones).

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27212/?directConnection=true' PYTHONPATH=. \\
        pytest tests/test_wp12_01_project_ops.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import sys
import uuid

import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401
    ORG_A, ORG_B, hdr, _Dbs, _seed, _app, _bootstrap_indexes,
)
from tests.test_r0_05_pay_run_selected_only import _real_refusal

MODES = ["off", "shadow", "enforce"]
PRJ = "prj-1"
OFFER = "wp12-offer-1"
L1, L2 = "wp12-ol-1", "wp12-ol-2"
FAKE_PHONE = "+000 00 000 001"          # synthetic, not a real number

real_only = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")


@pytest.fixture(params=MODES)
def mode(request):
    return request.param


async def _seed_wp12(op):
    from app.tenancy.data_access import TenantData
    from app.tenancy import project_team
    now = "2026-12-20T08:00:00+00:00"
    await op.persons.insert_one({"id": "wp12-person", "org_id": ORG_A, "first_name": "Клиент",
                                 "last_name": "Тестов", "phone": FAKE_PHONE})
    await op.projects.update_one({"id": PRJ}, {"$set": {
        "owner_type": "person", "owner_id": "wp12-person", "address_text": "гр. Тестово, ул. Първа 1",
        "site_location": {"lat": 42.6977, "lng": 23.3219},
        "site_access_notes": "Портал откъм двора", "created_at": now}})
    await op.offers.insert_one({
        "id": OFFER, "org_id": ORG_A, "project_id": PRJ, "offer_no": "OFF-0901",
        "title": "WP-12", "status": "Accepted", "offer_type": "main", "version": 1,
        "parent_offer_id": None, "currency": "EUR", "vat_percent": 20, "accepted_at": now,
        "lines": [
            {"id": L1, "activity_code": "L1", "activity_name": "Шпакловка", "unit": "m2",
             "qty": 100.0, "material_unit_cost": 4.0, "labor_unit_cost": 6.0,
             "line_total": 1000.0, "sort_order": 0},
            {"id": L2, "activity_code": "L2", "activity_name": "Боядисване", "unit": "m2",
             "qty": 50.0, "material_unit_cost": 2.0, "labor_unit_cost": 3.0,
             "line_total": 250.0, "sort_order": 1}],
        "subtotal": 1250.0, "created_at": now})
    tenant = TenantData.for_resolved_org(op, ORG_A)
    await project_team.add_member(tenant, member_id="wp12-m-tech", project_id=PRJ,
                                  user_id="tech-a", role_in_project="Technician", active=True)
    await project_team.add_member(tenant, member_id="wp12-m-viewer", project_id=PRJ,
                                  user_id="viewer-a", role_in_project="Viewer", active=True)
    # a confirmed subcontractor package with one line (FLOW-021)
    await op.subcontractors.insert_one({"id": "wp12-sub", "org_id": ORG_A, "name": "Бригада Тест"})
    await op.subcontractor_packages.insert_one({
        "id": "wp12-pkg", "org_id": ORG_A, "project_id": PRJ, "subcontractor_id": "wp12-sub",
        "package_no": "SP-0901", "title": "Шпакловка", "currency": "EUR", "status": "confirmed",
        "contract_total": 500.0, "certified_total": 0, "paid_total": 0, "payable_total": 0,
        "remaining_contract_total": 500.0, "created_at": now})
    await op.subcontractor_package_lines.insert_one({
        "id": "wp12-pl", "org_id": ORG_A, "package_id": "wp12-pkg", "project_id": PRJ,
        "offer_line_id": L1, "activity_name": "Шпакловка", "unit": "m2", "source_qty": 100,
        "assigned_qty": 100.0, "subcontract_unit_price": 5.0, "subcontract_total": 500.0,
        "certified_qty": 0, "certified_total": 0, "remaining_qty": 100.0,
        "remaining_value": 500.0, "created_at": now})


def run(monkeypatch, mode, scenario):
    import httpx

    async def go():
        async with _Dbs("real") as (op, sysdb):
            await _bootstrap_indexes(op)
            await _seed(op, sysdb)
            await _seed_wp12(op)
            app = _app(monkeypatch, op, sysdb, mode)
            from app.routes import projects, revenue_expense, subcontractors, extra_works
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            for r in (projects, revenue_expense, subcontractors, extra_works):
                app.include_router(r.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://wp12") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def _ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text)
    return r.json()


def _code(r):
    d = r.json().get("detail")
    return d.get("error_code") if isinstance(d, dict) else d


async def _events(op, action):
    return await op.audit_events.count_documents({"action": action})


# ═══════════════════════════════════════════════════════════════════ Р184 site card
@real_only
def test_01_site_card_navigation_and_contact_visibility(monkeypatch, mode):
    async def sc(c, op):
        card = await _ok(await c.get(f"/api/projects/{PRJ}/site-card", headers=hdr("tech-a")))
        # „📍 Навигация“ opens the map by the coordinates
        assert card["navigation_url"] == \
            "https://www.google.com/maps/dir/?api=1&destination=42.6977,23.3219"
        assert card["access_notes"] == "Портал откъм двора"
        # technician: owner + phone („Обади се“), from the paying client when no site contact
        assert card["contact_hidden"] is False
        assert card["contact"]["phone"] == FAKE_PHONE and card["contact"]["source"] == "owner"
        assert card["contact"]["tel_url"] == "tel:+00000000001"
        # a role without Р184 contact right (viewer here; the worker the same — see test_20)
        hidden = await _ok(await c.get(f"/api/projects/{PRJ}/site-card", headers=hdr("viewer-a")))
        assert hidden["contact_hidden"] is True and hidden["contact"] is None
        assert hidden["navigation_url"] == card["navigation_url"]
        # the project itself loses the contact fields for that role
        await op.projects.update_one({"id": PRJ}, {"$set": {"site_contact_name": "Домакин",
                                                            "site_contact_phone": FAKE_PHONE}})
        p = await _ok(await c.get(f"/api/projects/{PRJ}", headers=hdr("viewer-a")))
        assert "site_contact_phone" not in p and p["contact_hidden"] is True
        p = await _ok(await c.get(f"/api/projects/{PRJ}", headers=hdr("tech-a")))
        assert p["site_contact_phone"] == FAKE_PHONE
        dash = await _ok(await c.get(f"/api/projects/{PRJ}/dashboard", headers=hdr("viewer-a")))
        assert dash["client"]["owner_data"] is None
        assert "site_contact_phone" not in dash["project"]
        assert dash["project"]["navigation_url"].startswith("https://www.google.com/maps/")
        # not a member, not office → 403
        await op.project_team.update_many({"user_id": "tech-a"}, {"$set": {"active": False}})
        r = await c.get(f"/api/projects/{PRJ}/site-card", headers=hdr("tech-a"))
        assert r.status_code == 403
    run(monkeypatch, mode, sc)


@real_only
def test_02_site_fields_are_validated_and_saved(monkeypatch):
    async def sc(c, op):
        bad = await c.put(f"/api/projects/{PRJ}", headers=hdr("owner-a"),
                          json={"site_location": {"lat": 120, "lng": 23}})
        assert bad.status_code == 422 and _code(bad) == "SITE_LOCATION_INVALID"
        bad = await c.put(f"/api/projects/{PRJ}", headers=hdr("owner-a"),
                          json={"site_contact_phone": "обади ми се"})
        assert bad.status_code == 422 and _code(bad) == "SITE_PHONE_INVALID"
        p = await _ok(await c.put(f"/api/projects/{PRJ}", headers=hdr("owner-a"), json={
            "site_location": {"lat": "42.5", "lng": 23.25}, "site_access_notes": "  Ключ при съседа ",
            "site_contact_name": "Домакин", "site_contact_phone": FAKE_PHONE}))
        assert p["site_location"] == {"lat": 42.5, "lng": 23.25}
        assert p["site_access_notes"] == "Ключ при съседа"
        p = await _ok(await c.put(f"/api/projects/{PRJ}", headers=hdr("owner-a"),
                                  json={"site_location": {}}))
        assert p["site_location"] is None
        card = await _ok(await c.get(f"/api/projects/{PRJ}/site-card", headers=hdr("owner-a")))
        assert card["contact"]["source"] == "site"
        assert card["navigation_url"].endswith("%D1%83%D0%BB.%20%D0%9F%D1%8A%D1%80%D0%B2%D0%B0%201")
    run(monkeypatch, "off", sc)


# ═══════════════════════════════════════════════════════════════════ FLOW-001 P-04A pause
PAUSE = {"reason": "Чака разрешение", "requested_by": "Клиентът", "responsible_party": "client",
         "scope": "whole", "pause_date": "2026-12-20", "resume_condition": "Ново разрешение"}
CHECKS = {c: True for c in ("conditions", "prices", "materials", "resources", "risk",
                            "schedule", "contract_effect")}


@real_only
def test_03_pause_and_resume_with_reason_party_condition_and_checks(monkeypatch, mode):
    async def sc(c, op):
        # P-07: only Owner / Admin
        r = await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("acct-a"), json=PAUSE)
        assert r.status_code == 403
        r = await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a", False), json=PAUSE)
        assert r.status_code == 428
        r = await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a"),
                         json={**PAUSE, "responsible_party": None})
        assert r.status_code == 400 and _code(r) == "RESPONSIBLE_PARTY_REQUIRED"
        r = await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a"),
                         json={**PAUSE, "resume_condition": ""})
        assert r.status_code == 400
        key = "wp12-pause-" + uuid.uuid4().hex
        p = await _ok(await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a", key), json=PAUSE))
        assert p["status"] == "Paused" and p["pause"]["responsible_party"] == "client"
        assert p["pause"]["resume_condition"] == "Ново разрешение"
        again = await _ok(await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a", key), json=PAUSE))
        assert again["pause"]["id"] == p["pause"]["id"]                  # replay, not twice
        assert await _events(op, "project.paused") == 1
        r = await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a"), json=PAUSE)
        assert r.status_code == 409 and _code(r) == "PROJECT_NOT_PAUSABLE"
        # resume only after every P-04A check
        r = await c.post(f"/api/projects/{PRJ}/resume", headers=hdr("owner-a"),
                         json={"reason": "Има разрешение", "checks": {**CHECKS, "prices": False}})
        assert r.status_code == 409 and r.json()["detail"]["missing"] == ["prices"]
        p = await _ok(await c.post(f"/api/projects/{PRJ}/resume", headers=hdr("admin-a"),
                                   json={"reason": "Има разрешение", "checks": CHECKS,
                                         "needs_annex_or_extra_offer": True}))
        assert p["status"] == "Active" and p["pause"] is None
        assert p["pause_history"][0]["resumed_by"] == "admin-a"
        assert p["pause_history"][0]["resume"]["needs_annex_or_extra_offer"] is True
        assert await _events(op, "project.resumed") == 1
        # tenant B cannot touch A's project
        r = await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("admin-b"), json=PAUSE)
        assert r.status_code in (403, 404)
    run(monkeypatch, mode, sc)


# ═══════════════════════════════════════════════════════════════════ FLOW-004 acts
async def _act_from_offer(c, percent, who="acct-a", **extra):
    return await c.post(f"/api/client-acts/from-offer/{OFFER}", headers=hdr(who),
                        json={"percent": percent, **extra})


async def _confirm(c, act, who="acct-a"):
    return await c.post(f"/api/client-acts/{act['id']}/confirm", headers=hdr(who), json={
        "expected_total": act["total"],
        "expected_line_values": {ln["id"]: ln["line_total"] for ln in act["lines"]}})


async def _remaining(c):
    rem = await _ok(await c.get(f"/api/client-acts/remaining/{PRJ}", headers=hdr("acct-a")))
    return {r["offer_line_id"]: r["remaining_qty"] for r in rem["lines"]}


@real_only
def test_04_act_40_percent_remainder_invoice_and_reversal(monkeypatch, mode):
    async def sc(c, op):
        act = await _ok(await _act_from_offer(c, 40, retention_percent=5,
                                              retention_due_date="2027-12-31",
                                              advance_offset_amount=100), 201)
        assert act["layers"]["gross"] == 500.0 and act["layers"]["retention"] == 25.0
        assert act["layers"]["net"] == 375.0
        assert await _remaining(c) == {L1: 60.0, L2: 30.0}               # 60 % left
        # an act above the contracted scope is refused
        r = await _act_from_offer(c, 61)
        assert r.status_code == 409 and _code(r) == "ACT_EXCEEDS_REMAINING"
        acc = await _ok(await _confirm(c, act))
        assert acc["status"] == "Accepted" and acc["retention_amount"] == 25.0
        # „Фактурирай акта“ → a Draft issued invoice linked both ways, sums = the act
        inv = await _ok(await c.post(f"/api/client-acts/{act['id']}/invoice", headers=hdr("acct-a"),
                                     json={"due_date": "2027-01-31"}), 201)
        assert inv["status"] == "Draft" and inv["direction"] == "Issued"
        assert inv["act_id"] == act["id"] and inv["total"] == acc["total"] == 600.0
        assert inv["counterparty_name"] == "Клиент Тестов"
        assert [l["qty"] for l in inv["lines"]] == [40.0, 20.0]
        stored = await op.client_acts.find_one({"id": act["id"]})
        assert stored["invoice_id"] == inv["id"]
        r = await c.post(f"/api/client-acts/{act['id']}/invoice", headers=hdr("acct-a"), json={})
        assert r.status_code == 409 and _code(r) == "ACT_ALREADY_INVOICED"
        # сторно: refused while the invoice is live …
        r = await c.post(f"/api/client-acts/{act['id']}/reverse", headers=hdr("acct-a"),
                         json={"reason": "грешно количество"})
        assert r.status_code == 409 and _code(r) == "ACT_INVOICED"
        await op.invoices.update_one({"id": inv["id"]}, {"$set": {"status": "Cancelled"}})
        r = await c.post(f"/api/client-acts/{act['id']}/reverse", headers=hdr("acct-a"), json={})
        assert r.status_code == 400                                       # reason required
        rev = await _ok(await c.post(f"/api/client-acts/{act['id']}/reverse", headers=hdr("acct-a"),
                                     json={"reason": "грешно количество"}), 201)
        assert rev["kind"] == "reversal" and rev["reversal_of_act_id"] == act["id"]
        assert rev["status"] == "Accepted" and rev["total"] == -600.0
        assert await _remaining(c) == {L1: 100.0, L2: 50.0}              # remainder free again
        orig = await op.client_acts.find_one({"id": act["id"]})
        assert orig["status"] == "Accepted" and orig["reversed_by_act_id"] == rev["id"]
        assert orig["subtotal"] == 500.0                                 # never edited
        r = await c.post(f"/api/client-acts/{act['id']}/reverse", headers=hdr("acct-a"),
                         json={"reason": "пак"})
        assert r.status_code == 409 and _code(r) == "ACT_ALREADY_REVERSED"
        r = await c.post(f"/api/client-acts/{rev['id']}/invoice", headers=hdr("acct-a"), json={})
        assert r.status_code == 409 and _code(r) in ("ACT_NOT_ACCEPTED", "ACT_REVERSED")
        # Σ accepted acts = 0 → every report that sums them nets to zero
        accepted = await op.client_acts.find({"status": "Accepted"}).to_list(None)
        assert round(sum(a["subtotal"] for a in accepted), 2) == 0
        assert await _events(op, "client_act.invoiced") == 1
        assert await _events(op, "client_act.reversed") == 1
        # the whole 100 % can now be acted again
        await _ok(await _act_from_offer(c, 100), 201)
    run(monkeypatch, mode, sc)


@real_only
def test_05_act_money_writes_are_finance_only_and_deductions_fit(monkeypatch, mode):
    async def sc(c, op):
        act = await _ok(await _act_from_offer(c, 10, other_deductions=1000), 201)
        assert act["layers"]["valid"] is False
        r = await _confirm(c, act)
        assert r.status_code == 409 and _code(r) == "ACT_DEDUCTIONS_EXCEED_VALUE"
        r = await c.put(f"/api/client-acts/{act['id']}", headers=hdr("acct-a"),
                        json={"retention_percent": 140})
        assert r.status_code == 422
        await _ok(await c.put(f"/api/client-acts/{act['id']}", headers=hdr("acct-a"),
                              json={"other_deductions": 0}))
        acc = await _ok(await _confirm(c, act))
        for who in ("site-a", "tech-a", "viewer-a"):
            r = await c.post(f"/api/client-acts/{acc['id']}/invoice", headers=hdr(who), json={})
            assert r.status_code == 403, who
            r = await c.post(f"/api/client-acts/{acc['id']}/reverse", headers=hdr(who),
                             json={"reason": "x"})
            assert r.status_code == 403, who
        r = await c.post(f"/api/client-acts/{acc['id']}/invoice", headers=hdr("acct-a", False), json={})
        assert r.status_code == 428
        assert await op.invoices.count_documents({"act_id": acc["id"]}) == 0
    run(monkeypatch, mode, sc)


@real_only
def test_06_client_act_four_eyes_behind_the_tenant_setting(monkeypatch):
    async def sc(c, op):
        act = await _ok(await _act_from_offer(c, 10), 201)
        await op.feature_flags.insert_one({"org_id": ORG_A, "module_code": "client_act_four_eyes",
                                           "enabled": True})
        r = await _confirm(c, act)                                       # the author
        assert r.status_code == 403 and _code(r) == "ACT_AUTHOR_CANNOT_CONFIRM"
        acc = await _ok(await _confirm(c, act, who="owner-a"))           # another person
        assert acc["accepted_by"] == "owner-a"
    run(monkeypatch, "off", sc)


# ═══════════════════════════════════════════════════════════════════ FLOW-021 sub act
@real_only
def test_07_subcontractor_act_author_cannot_confirm_and_retention(monkeypatch, mode):
    async def sc(c, op):
        body = {"package_id": "wp12-pkg", "retention_percent": 10,
                "retention_due_date": "2027-06-30",
                "lines": [{"package_line_id": "wp12-pl", "current_certified_qty": 40}]}
        r = await c.post("/api/subcontractor-acts", headers=hdr("acct-a"),
                         json={**body, "retention_percent": 10, "retention_amount": 5})
        assert r.status_code == 422
        act = await _ok(await c.post("/api/subcontractor-acts", headers=hdr("acct-a"), json=body), 201)
        assert act["created_by"] == "acct-a"
        assert act["certified_total"] == 200.0 and act["retention_amount"] == 20.0
        assert act["net_payable"] == 180.0
        r = await c.post(f"/api/subcontractor-acts/{act['id']}/confirm", headers=hdr("acct-a"))
        assert r.status_code == 403 and _code(r) == "ACT_AUTHOR_CANNOT_CONFIRM"
        assert (await op.subcontractor_acts.find_one({"id": act["id"]}))["status"] == "draft"
        done = await _ok(await c.post(f"/api/subcontractor-acts/{act['id']}/confirm",
                                      headers=hdr("owner-a")))
        assert done["status"] == "confirmed" and done["confirmed_by"] == "owner-a"
        pkg = await op.subcontractor_packages.find_one({"id": "wp12-pkg"})
        assert pkg["certified_total"] == 200.0 and pkg["retention_held_total"] == 20.0
        assert pkg["payable_total"] == 180.0
    run(monkeypatch, mode, sc)


# ═══════════════════════════════════════════════════════════════════ FLOW-001 P-10
@real_only
def test_08_financial_close_only_without_open_positions(monkeypatch, mode):
    async def sc(c, op):
        act = await _ok(await _act_from_offer(c, 50, retention_percent=10,
                                              retention_due_date="2099-12-31"), 201)
        chk = await _ok(await c.get(f"/api/projects/{PRJ}/financial-close-check", headers=hdr("acct-a")))
        kinds = {b["kind"] for b in chk["blockers"]}
        assert {"status", "client_act_draft"} <= kinds and chk["can_close"] is False
        r = await c.get(f"/api/projects/{PRJ}/financial-close-check", headers=hdr("site-a"))
        assert r.status_code == 403                                      # amounts: R20-2
        # the generic PUT never sets the new status
        await op.projects.update_one({"id": PRJ}, {"$set": {"status": "Completed"}})
        r = await c.put(f"/api/projects/{PRJ}", headers=hdr("owner-a"),
                        json={"status": "FinanciallyClosed", "status_reason": "x"})
        assert r.status_code == 409 and _code(r) == "USE_LIFECYCLE_ENDPOINT"
        r = await c.post(f"/api/projects/{PRJ}/financial-close", headers=hdr("owner-a"),
                         json={"reason": "край"})
        assert r.status_code == 409 and _code(r) == "FINANCIAL_CLOSE_BLOCKED"
        acc = await _ok(await _confirm(c, act))
        inv = await _ok(await c.post(f"/api/client-acts/{acc['id']}/invoice", headers=hdr("acct-a"),
                                     json={}), 201)
        chk = await _ok(await c.get(f"/api/projects/{PRJ}/financial-close-check", headers=hdr("acct-a")))
        assert [b["kind"] for b in chk["blockers"]] == ["receivable_open"]
        assert chk["blockers"][0]["amount"] == inv["total"]
        await op.invoices.update_many({"project_id": PRJ},
                                      {"$set": {"status": "Paid", "remaining_amount": 0}})
        chk = await _ok(await c.get(f"/api/projects/{PRJ}/financial-close-check", headers=hdr("acct-a")))
        assert chk["can_close"] is True
        # a retention with a future due date is tracked, never blocking (P-10)
        assert [t["kind"] for t in chk["tracked"]] == ["retention_future"]
        r = await c.post(f"/api/projects/{PRJ}/financial-close", headers=hdr("acct-a"),
                         json={"reason": "край"})
        assert r.status_code == 403                                      # P-07
        p = await _ok(await c.post(f"/api/projects/{PRJ}/financial-close", headers=hdr("owner-a"),
                                   json={"reason": "Всичко платено"}))
        assert p["status"] == "FinanciallyClosed"
        assert p["financial_close"]["tracked"][0]["amount"] == 62.5
        assert await _events(op, "project.financially_closed") == 1
        # P-08: reopen for warranty from the financially closed status
        p = await _ok(await c.post(f"/api/projects/{PRJ}/reopen", headers=hdr("owner-a"),
                                   json={"reason": "гаранция", "kind": "warranty"}))
        assert p["status"] == "Active"
    run(monkeypatch, mode, sc)


# ═══════════════════════════════════════════════════════════════════ FLOW-007 who pays
@real_only
def test_09_changes_who_pays_and_status(monkeypatch, mode):
    async def sc(c, op):
        from app.tenancy import project_team
        from app.tenancy.data_access import TenantData
        # BOT4-30: ръководителят сменя платеца само на обект, който ръководи
        await project_team.add_member(TenantData.for_resolved_org(op, ORG_A), member_id="wp12-m-sm",
                                      project_id=PRJ, user_id="site-a",
                                      role_in_project="SiteManager", active=True)
        r = await c.post("/api/extra-works", headers=hdr("owner-a"),
                         json={"project_id": PRJ, "title": "Нов контакт", "qty": 2, "payer": "nobody"})
        assert r.status_code == 422
        a = await _ok(await c.post("/api/extra-works", headers=hdr("owner-a"), json={
            "project_id": PRJ, "title": "Нов контакт", "qty": 2, "source_report_id": "rep-1"}), 201)
        b = await _ok(await c.post("/api/extra-works", headers=hdr("owner-a"), json={
            "project_id": PRJ, "title": "Поправка по гаранция", "qty": 1, "payer": "warranty"}), 201)
        assert a["payer"] == "tbd" and b["payer"] == "warranty"
        lst = await _ok(await c.get(f"/api/projects/{PRJ}/changes", headers=hdr("owner-a")))
        by = {i["id"]: i for i in lst["items"]}
        assert by[a["id"]]["change_status"] == "no_price" and lst["unassigned_payer"] == 1
        assert by[a["id"]]["source_report_id"] == "rep-1"
        # authorise needs a payer first
        r = await c.patch(f"/api/extra-works/{a['id']}/change", headers=hdr("owner-a"),
                          json={"decision": "authorized", "reason": "спешно"})
        assert r.status_code == 409 and _code(r) == "PAYER_REQUIRED"
        r = await c.patch(f"/api/extra-works/{a['id']}/change", headers=hdr("owner-a"),
                          json={"payer": "client"})
        assert r.status_code == 400                                      # reason required
        ch = await _ok(await c.patch(f"/api/extra-works/{a['id']}/change", headers=hdr("site-a"),
                                     json={"payer": "client", "reason": "клиентът поиска"}))
        assert ch["payer"] == "client" and "ai_total_price_per_unit" not in ch
        r = await c.patch(f"/api/extra-works/{a['id']}/change", headers=hdr("tech-a"),
                          json={"payer": "beg", "reason": "x"})
        assert r.status_code == 403
        # a warranty row never goes into a client offer
        await op.extra_work_drafts.update_many({}, {"$set": {"ai_material_price_per_unit": 10,
                                                             "ai_labor_price_per_unit": 5,
                                                             "ai_total_price_per_unit": 15}})
        r = await c.post("/api/extra-works/create-offer", headers=hdr("owner-a"),
                         json={"draft_ids": [a["id"], b["id"]]})
        assert r.status_code == 409 and _code(r) == "EXTRA_WORK_PAYER_NOT_CLIENT"
        offer = await _ok(await c.post("/api/extra-works/create-offer", headers=hdr("owner-a"),
                                       json={"draft_ids": [a["id"]]}), 201)
        lst = await _ok(await c.get(f"/api/projects/{PRJ}/changes", headers=hdr("owner-a")))
        by = {i["id"]: i for i in lst["items"]}
        assert by[a["id"]]["change_status"] == "waiting_client"
        assert by[a["id"]]["offer_no"] == offer["offer_no"] and by[a["id"]]["total_price"] == 30.0
        # money only for the finance roles (R20-5M)
        lst = await _ok(await c.get(f"/api/projects/{PRJ}/changes", headers=hdr("tech-a")))
        assert all("total_price" not in i and "unit_price" not in i for i in lst["items"])
        assert await _events(op, "extra_work.change_updated") == 1
    run(monkeypatch, mode, sc)


# ═══════════════════════════════════════════════════════════════════ DB-free checks
def test_20_worker_never_gets_owner_or_phone():
    from app.services import project_site
    project = {"id": "p", "address_text": "адрес", "site_contact_name": "Домакин",
               "site_contact_phone": FAKE_PHONE, "contacts": {"phone": FAKE_PHONE},
               "site_location": {"lat": 1.5, "lng": 2.5}}
    for role in ("Worker", "Driver", "Viewer", "Warehousekeeper", "", None, "Unknown"):
        user = {"role": role}
        out = project_site.strip_contact(project, user)
        assert not set(project_site.CONTACT_KEYS) & set(out), role
        card = asyncio.run(project_site.site_card(None, project, user))
        assert card["contact"] is None and card["contact_hidden"] is True
        assert card["navigation_url"].endswith("destination=1.5,2.5")
    for role in ("Owner", "Admin", "SiteManager", "Technician", "Accountant"):
        card = asyncio.run(project_site.site_card(None, project, {"role": role}))
        assert card["contact"]["phone"] == FAKE_PHONE, role


def test_21_act_layers_and_validation():
    from fastapi import HTTPException
    from app.services import client_acts as ca
    layers = ca.act_layers({"subtotal": 1000.0, "retention_percent": 5, "advance_offset_amount": 300,
                            "other_deductions": 10, "status": "Draft"})
    assert layers == {**layers, "gross": 1000.0, "retention": 50.0, "advance_offset": 300.0,
                      "net": 640.0, "valid": True}
    frozen = ca.act_layers({"subtotal": 1000.0, "retention_percent": 5, "retention_amount": 49.99,
                            "status": "Accepted"})
    assert frozen["retention"] == 49.99
    for bad in ({"retention_percent": 101}, {"advance_offset_amount": -1},
                {"other_deductions": 1.001}, {"retention_due_date": "31.12.2027"},
                {"retention_percent": True}):
        with pytest.raises(HTTPException) as e:
            ca.validate_layer_fields(bad)
        assert e.value.status_code == 422, bad
    with pytest.raises(HTTPException) as e:
        ca.check_layers_fit({"subtotal": 10, "other_deductions": 11, "status": "Draft"})
    assert e.value.detail["error_code"] == "ACT_DEDUCTIONS_EXCEED_VALUE"
    stripped = ca.strip_money(ca.with_layers({"subtotal": 1, "total": 1.2, "lines": []}))
    assert "layers" not in stripped and "subtotal" not in stripped


def test_22_change_status_and_pause_validation():
    from fastapi import HTTPException
    from app.routes.extra_works import change_status
    from app.services import project_status_flow as f
    assert change_status({"payer": "tbd"}, None) == "no_price"
    assert change_status({"payer": "client", "ai_total_price_per_unit": 3}, None) == "new"
    assert change_status({}, {"status": "Accepted"}) == "approved"
    assert change_status({}, {"status": "Sent"}) == "waiting_client"
    assert change_status({"change_decision": {"decision": "rejected"}}, {"status": "Sent"}) == "rejected"
    assert change_status({"change_decision": {"decision": "authorized"}}, None) == "authorized"
    ok = f.validate_pause(PAUSE)
    assert ok["scope"] == "whole" and ok["responsible_party"] == "client"
    with pytest.raises(HTTPException):
        f.validate_pause({**PAUSE, "scope": "part"})                    # part needs a note
    with pytest.raises(HTTPException):
        f.validate_pause({**PAUSE, "pause_date": "20.12.2026"})
    with pytest.raises(HTTPException) as e:
        f.validate_resume({"reason": "x", "checks": {}})
    assert set(e.value.detail["missing"]) == set(CHECKS)


def test_23_status_graph():
    from app.services import project_lifecycle as lc
    from app.routes.projects import LIFECYCLE_ENDPOINT_STATUSES, PROJECT_STATUSES
    assert "FinanciallyClosed" in PROJECT_STATUSES
    assert LIFECYCLE_ENDPOINT_STATUSES["FinanciallyClosed"] == "financial-close"
    assert lc.TRANSITIONS["Completed"] == ["Archived", "FinanciallyClosed"]
    assert lc.TRANSITIONS["FinanciallyClosed"] == ["Archived"]
    assert "FinanciallyClosed" in lc.REOPENABLE
