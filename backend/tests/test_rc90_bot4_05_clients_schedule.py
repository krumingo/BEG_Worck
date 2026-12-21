"""BOT-4 · FLOW-010 (клиенти / контрагенти), FLOW-027 (график), FLOW-005 (отложено)."""
import uuid

import pytest

from tests.rc90_bot4_support import (  # noqa: F401
    OFFER, ORG_A, ORG_B, PHONE, PRJ, ROLES, code_of, hdr, ok, real, refused, run, set_status,
)

OFFICE = ("Owner", "Admin", "Accountant")
NOT_OFFICE = [r for r in ROLES if r not in OFFICE]
EIK = "000000000"
CREATE = {
    "/api/companies": {"name": "Фирма Проба ЕООД", "eik": EIK},
    "/api/persons": {"first_name": "Лице", "last_name": "Пробно", "phone": "+000000000077"},
    "/api/counterparties": {"name": "Фирма Проба ЕООД", "type": "company", "eik": EIK},
    "/api/clients": {"first_name": "Лице", "last_name": "Пробно", "phone": "+000000000088"},
    "/api/clients/company": {"company_name": "Друга Проба ООД", "eik": "111111111"},
    "/api/clients/person": {"full_name": "Трето Лице", "phone": "+000000000099"},
}


# ═══════════════════════════════════════════════════════════════════ FLOW-010
@pytest.mark.parametrize("who", OFFICE)
def test_01_office_creates_clients_and_counterparties(monkeypatch, who):
    async def sc(c, op):
        for path, body in CREATE.items():
            r = await c.post(path, headers=hdr(ROLES[who]), json=body)
            assert r.status_code == 201, (path, r.status_code, r.text[:200])
    run(monkeypatch, sc)


@pytest.mark.parametrize("who", NOT_OFFICE)
def test_02_other_roles_cannot_create_or_change(monkeypatch, who):
    async def sc(c, op):
        for path, body in CREATE.items():
            r = await c.post(path, headers=hdr(ROLES[who]), json=body)
            assert r.status_code == 403, (path, r.status_code, r.text[:200])
        r = await c.put("/api/persons/bot4-person", headers=hdr(ROLES[who]),
                        json={"first_name": "Х"})
        assert r.status_code == 403, r.status_code
    run(monkeypatch, sc)


def test_03_duplicate_identity_in_one_register_is_refused(monkeypatch):
    async def sc(c, op):
        for path in ("/api/companies", "/api/persons", "/api/counterparties"):
            ok(await c.post(path, headers=hdr("owner-a"), json=CREATE[path]), 201)
            refused(await c.post(path, headers=hdr("owner-a"), json=CREATE[path]), 400, 409)
    run(monkeypatch, sc)


def test_04_other_company_cannot_read_the_counterparty(monkeypatch):
    async def sc(c, op):
        cp = ok(await c.post("/api/counterparties", headers=hdr("owner-a"),
                             json=CREATE["/api/counterparties"]), 201)
        r = await c.get(f"/api/counterparties/{cp['id']}", headers=hdr("admin-b"))
        assert r.status_code == 404, r.status_code
        r = await c.get("/api/persons/bot4-person", headers=hdr("admin-b"))
        assert r.status_code == 404, r.status_code
        r = await c.get("/api/persons", headers=hdr("admin-b"))
        assert PHONE not in r.text
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-35")
def test_05_one_organisation_is_one_record_with_many_roles(monkeypatch):
    """FLOW-010 §2, §12: един ЕИК — един контрагент (клиент, доставчик, подизпълнител)."""
    async def sc(c, op):
        ok(await c.post("/api/companies", headers=hdr("owner-a"), json=CREATE["/api/companies"]), 201)
        refused(await c.post("/api/counterparties", headers=hdr("owner-a"),
                             json=CREATE["/api/counterparties"]), 400, 409)
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-36")
def test_06_contact_persons_with_representation_rights(monkeypatch):
    """FLOW-010 §3.2: лице, организация, обект, какво има право да потвърждава."""
    async def sc(c, op):
        cp = ok(await c.post("/api/counterparties", headers=hdr("owner-a"),
                             json=CREATE["/api/counterparties"]), 201)
        r = await c.post(f"/api/counterparties/{cp['id']}/contacts", headers=hdr("owner-a"),
                         json={"name": "Пробно Лице", "can_approve": ["extra_work"]})
        assert r.status_code == 201, r.status_code
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-37")
def test_07_financial_profile_of_a_client_by_object(monkeypatch):
    """FLOW-010 §9: договорено / актувано / фактурирано / получено / задържано по обект."""
    async def sc(c, op):
        cl = ok(await c.post("/api/clients", headers=hdr("owner-a"), json=CREATE["/api/clients"]), 201)
        s = ok(await c.get(f"/api/clients/{cl['id']}/summary", headers=hdr("owner-a")))
        text = str(s).lower()
        assert "retention" in text and "act" in text, sorted(s)
    run(monkeypatch, sc)


# ═══════════════════════════════════════════════════════════════════ FLOW-027
async def generate(c, who="owner-a", key=None, **body):
    return await c.post(f"/api/projects/{PRJ}/schedule/generate", headers=hdr(who, key), json=body)


async def read(c, who="owner-a"):
    return ok(await c.get(f"/api/projects/{PRJ}/schedule", headers=hdr(who)))


@real
def test_10_schedule_from_accepted_offer_with_person_days(monkeypatch):
    async def sc(c, op):
        k = "g-" + uuid.uuid4().hex
        ok(await generate(c, key=k))
        ok(await generate(c, key=k))                              # повторение
        s = await read(c)
        assert len(s["tasks"]) == 2
        for t in s["tasks"]:
            assert t["person_days"] == t["duration_days"] * t["crew_size"] > 0, t
        task = s["tasks"][0]
        rev = s["schedule"]["revision"]
        for bad in (-1, 0, "abc"):
            r = await c.patch(f"/api/projects/{PRJ}/schedule/tasks/{task['id']}",
                              headers=hdr("owner-a"),
                              json={"person_days": bad, "expected_revision": rev})
            assert 400 <= r.status_code < 500, (bad, r.status_code, r.text[:200])
        r = await c.post(f"/api/projects/{PRJ}/schedule/baselines", headers=hdr("owner-a"),
                         json={"expected_revision": rev})
        assert r.status_code == 400 and code_of(r) == "REASON_REQUIRED"
        ok(await c.post(f"/api/projects/{PRJ}/schedule/baselines", headers=hdr("owner-a"),
                        json={"reason": "старт", "expected_revision": rev}), 201)
        assert len((await read(c))["baselines"]) == 1
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.parametrize("who", ["Worker", "Driver", "Viewer", "Warehousekeeper", "Technician",
                                 "Accountant"])
def test_11_only_owner_admin_manager_change_the_schedule(monkeypatch, who):
    async def sc(c, op):
        assert (await generate(c, ROLES[who])).status_code == 403
    run(monkeypatch, sc, backend="real")


@real
def test_12_other_company_and_manager_of_another_object(monkeypatch):
    async def sc(c, op):
        assert (await generate(c, "admin-b")).status_code in (403, 404)
        r = await c.get(f"/api/projects/{PRJ}/schedule", headers=hdr("admin-b"))
        assert r.status_code in (403, 404)
        await op.project_team.update_many({"user_id": "site-a"}, {"$set": {"active": False}})
        assert (await generate(c, "site-a")).status_code == 403
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-38")
def test_13_no_schedule_changes_on_an_archived_object(monkeypatch):
    async def sc(c, op):
        ok(await set_status(c, "owner-a", "Completed"))
        ok(await c.post(f"/api/projects/{PRJ}/archive", headers=hdr("owner-a"),
                        json={"reason": "край"}))
        refused(await generate(c))
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.skip(reason="отложено: план MASTER_PLAN_90 FLOW-027 — E2–E4 не са за 14-те дни")
def test_14_planned_against_actual_person_days_and_forecast(monkeypatch):
    async def sc(c, op):
        ok(await generate(c))
        await op.employee_daily_reports.insert_one({
            "id": "bot4-rep", "org_id": ORG_A, "project_id": PRJ, "worker_id": "worker-a",
            "date": "2026-12-18", "hours": 8, "status": "APPROVED", "smr_type": "Шпакловка"})
        s = await read(c)
        assert s["forecast"] is not None
        assert any("actual_person_days" in t for t in s["tasks"]), sorted(s["tasks"][0])
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.skip(reason="отложено: план MASTER_PLAN_90 FLOW-027 — E2–E4 не са за 14-те дни")
def test_15_readiness_of_upcoming_work(monkeypatch):
    """FLOW-027 „Готовност“: готово / в риск / блокирано с причина."""
    async def sc(c, op):
        ok(await generate(c))
        s = await read(c)
        assert all("readiness" in t for t in s["tasks"]), sorted(s["tasks"][0])
    run(monkeypatch, sc, backend="real")


# ═══════════════════════════════════════════════════════════════════ FLOW-005
@pytest.mark.skip(reason="отложено: Р200 В7 — договорите (FLOW-005) са след теста")
def test_20_contracts_and_annexes():
    """Договор / анекс, режим „измерено количество“, условия за задържане и аванс."""
