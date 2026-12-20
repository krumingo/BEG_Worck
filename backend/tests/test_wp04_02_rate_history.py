"""
RC90 WP-04 — FLOW-002: the rate history of a worker and the second person.

1.  the first rate of a profile is applied at once and written as an ``applied`` history entry;
2.  a CHANGE of an existing rate (PUT and POST /employees) is ``pending``: the old rate stays,
    the response carries ``rate_change_pending``; resending the same numbers changes nothing;
3.  another change while one is pending → 409 RATE_CHANGE_PENDING;
4.  the requester cannot approve (409 RATE_CHANGE_SAME_PERSON); he may withdraw (``cancelled``);
5.  another finance person approves → the new rate applies, the entry is ``approved``;
6.  another person rejects only with a reason (422 without); the rate stays;
7.  the rate changed meanwhile → approve refused (409), nothing applied;
8.  flag ``rate_change_second_person`` off → a change is applied at once;
9.  only finance roles read / decide (403); another tenant gets 404;
10. ``pay_account_id``: an account of this tenant is saved, a foreign / inactive one → 422,
    ``""`` clears it; the rate part of the same request still follows the rules.

    PYTHONPATH=. pytest tests/test_wp04_02_rate_history.py -q --noconftest
"""
import asyncio

import pytest

ORG_A, ORG_B = "org-wp04-a", "org-wp04-b"
W = "w-a1"


def _token(user_id, org_id, role):
    from app.deps.auth import create_token
    return {"Authorization": "Bearer " + create_token({"user_id": user_id, "org_id": org_id, "role": role})}


H = {
    "admin": lambda: _token("admin-a", ORG_A, "Admin"),
    "owner": lambda: _token("owner-a", ORG_A, "Owner"),
    "acct": lambda: _token("acct-a", ORG_A, "Accountant"),
    "tech": lambda: _token("tech-a", ORG_A, "Technician"),
    "admin-b": lambda: _token("admin-b", ORG_B, "Admin"),
}


async def _seed(op, with_rate=True):
    for uid, org, role in [("admin-a", ORG_A, "Admin"), ("owner-a", ORG_A, "Owner"),
                           ("acct-a", ORG_A, "Accountant"), ("tech-a", ORG_A, "Technician"),
                           ("admin-b", ORG_B, "Admin"), (W, ORG_A, "Worker")]:
        await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": True,
                                   "email": uid + "@wp04.example", "first_name": uid, "last_name": "Test"})
    prof = {"id": "prof-a1", "org_id": ORG_A, "user_id": W, "pay_type": "Daily", "active": True,
            "standard_hours_per_day": 8, "working_days_per_month": 22, "created_at": "2026-12-01"}
    if with_rate:
        prof["daily_rate"] = 100
    await op.employee_profiles.insert_one(prof)
    await op.financial_accounts.insert_many([
        {"id": "acc-a-cash", "org_id": ORG_A, "type": "Cash", "name": "Каса"},
        {"id": "acc-a-old", "org_id": ORG_A, "type": "Cash", "name": "Стара", "active": False},
        {"id": "acc-b-cash", "org_id": ORG_B, "type": "Cash", "name": "Каса B"},
    ])


def _app(monkeypatch, op):
    from fastapi import FastAPI, Depends
    import app.db as appdb
    from app.deps import auth as deps_auth
    from app.deps.modules import require_m4
    from app.master_data.deps import ENV_MODE
    from app.routes import hr
    from app.utils import audit as uaudit

    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    for module in (appdb, deps_auth, hr, uaudit):
        if hasattr(module, "db"):
            monkeypatch.setattr(module, "db", op)
    app = FastAPI()

    async def _user(user: dict = Depends(deps_auth.get_current_user)):
        return user
    app.dependency_overrides[require_m4] = _user          # the module subscription is not under test
    app.include_router(hr.router, prefix="/api")
    return app


def run(monkeypatch, scenario, with_rate=True):
    import httpx
    from mongomock_motor import AsyncMongoMockClient

    async def go():
        op = AsyncMongoMockClient()["wp04_rates"]
        await _seed(op, with_rate)
        app = _app(monkeypatch, op)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://wp04") as c:
            return await scenario(c, op)
    return asyncio.run(go())


async def _prof(op):
    return await op.employee_profiles.find_one({"user_id": W}, {"_id": 0})


async def _put(c, who="admin", **fields):
    return await c.put("/api/employees/" + W, json=fields, headers=H[who]())


async def _hist(c, who="admin"):
    return await c.get("/api/employees/%s/rate-history" % W, headers=H[who]())


async def _decide(c, change_id, approve, who, reason=""):
    path = "/api/employees/%s/rate-changes/%s/%s" % (W, change_id, "approve" if approve else "reject")
    return await c.post(path, json={} if approve else {"reason": reason}, headers=H[who]())


def test_01_first_rate_applied_at_once(monkeypatch):
    async def scenario(c, op):
        r = await _put(c, daily_rate=90, rate_change_reason="наемане")
        assert r.status_code == 200, r.text
        assert "rate_change_pending" not in r.json()
        p = await _prof(op)
        assert p["daily_rate"] == 90
        assert [h["status"] for h in p["rate_history"]] == ["applied"]
        assert p["rate_history"][0]["initial"] is True
    run(monkeypatch, scenario, with_rate=False)


def test_02_change_is_pending_old_rate_stays(monkeypatch):
    async def scenario(c, op):
        r = await _put(c, daily_rate=120, rate_change_reason="повишение")
        assert r.status_code == 200, r.text
        pend = r.json()["rate_change_pending"]
        assert pend["status"] == "pending" and pend["after"]["daily_rate"] == 120
        assert pend["before"]["daily_rate"] == 100
        assert (await _prof(op))["daily_rate"] == 100
        again = await _put(c, daily_rate=120)                     # the UI resends the same numbers
        assert again.status_code == 200
        p = await _prof(op)
        assert p["daily_rate"] == 100 and len(p["rate_history"]) == 1
        h = (await _hist(c)).json()
        assert h["pending"]["id"] == pend["id"] and h["second_person"] is True
    run(monkeypatch, scenario)


def test_02b_post_employees_change_is_pending_too(monkeypatch):
    async def scenario(c, op):
        r = await c.post("/api/employees", headers=H["admin"](), json={
            "user_id": W, "pay_type": "Daily", "daily_rate": 130, "position": "Майстор"})
        assert r.status_code == 201, r.text
        assert r.json()["rate_change_pending"]["after"]["daily_rate"] == 130
        p = await _prof(op)
        assert p["daily_rate"] == 100 and p["position"] == "Майстор"
        # the same numbers sent again must not apply the pending change
        r2 = await c.post("/api/employees", headers=H["admin"](), json={
            "user_id": W, "pay_type": "Daily", "daily_rate": 130, "position": "Майстор"})
        assert r2.status_code == 201
        assert (await _prof(op))["daily_rate"] == 100
    run(monkeypatch, scenario)


def test_03_second_change_while_pending_refused(monkeypatch):
    async def scenario(c, op):
        await _put(c, daily_rate=120)
        r = await _put(c, daily_rate=140)
        assert r.status_code == 409
        assert r.json()["detail"]["error_code"] == "RATE_CHANGE_PENDING"
        assert (await _prof(op))["daily_rate"] == 100
    run(monkeypatch, scenario)


def test_04_requester_cannot_approve_but_can_withdraw(monkeypatch):
    async def scenario(c, op):
        cid = (await _put(c, daily_rate=120)).json()["rate_change_pending"]["id"]
        own = await _decide(c, cid, True, "admin")
        assert own.status_code == 409 and own.json()["detail"]["error_code"] == "RATE_CHANGE_SAME_PERSON"
        assert (await _prof(op))["daily_rate"] == 100
        w = await _decide(c, cid, False, "admin")
        assert w.status_code == 200 and w.json()["status"] == "cancelled"
        p = await _prof(op)
        assert p["daily_rate"] == 100 and p["rate_history"][0]["status"] == "cancelled"
    run(monkeypatch, scenario)


def test_05_another_person_approves_rate_applies(monkeypatch):
    async def scenario(c, op):
        cid = (await _put(c, daily_rate=120)).json()["rate_change_pending"]["id"]
        r = await _decide(c, cid, True, "owner")
        assert r.status_code == 200, r.text
        p = await _prof(op)
        assert p["daily_rate"] == 120
        e = p["rate_history"][0]
        assert e["status"] == "approved" and e["decided_by"] == "owner-a" and e["requested_by"] == "admin-a"
        again = await _decide(c, cid, True, "acct")
        assert again.status_code == 409                          # decided once
        ev = await op.audit_events.find({"entity_id": "%s:%s" % (W, cid)}, {"_id": 0, "action": 1}).to_list(10)
        assert sorted(e["action"] for e in ev) == ["hr.employee_rate.approved", "hr.employee_rate.requested"]
    run(monkeypatch, scenario)


def test_06_reject_needs_reason_rate_stays(monkeypatch):
    async def scenario(c, op):
        cid = (await _put(c, daily_rate=120)).json()["rate_change_pending"]["id"]
        no = await _decide(c, cid, False, "owner", reason="")
        assert no.status_code == 422
        yes = await _decide(c, cid, False, "owner", reason="без основание")
        assert yes.status_code == 200 and yes.json()["status"] == "rejected"
        assert (await _prof(op))["daily_rate"] == 100
        # after a decision a new change can be asked for
        assert (await _put(c, daily_rate=110)).json()["rate_change_pending"]["after"]["daily_rate"] == 110
    run(monkeypatch, scenario)


def test_07_rate_changed_meanwhile_approve_refused(monkeypatch):
    async def scenario(c, op):
        cid = (await _put(c, daily_rate=120)).json()["rate_change_pending"]["id"]
        await op.employee_profiles.update_one({"user_id": W}, {"$set": {"daily_rate": 105}})
        r = await _decide(c, cid, True, "owner")
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "RATE_CHANGED_MEANWHILE"
        assert (await _prof(op))["daily_rate"] == 105
    run(monkeypatch, scenario)


def test_08_flag_off_applies_at_once(monkeypatch):
    async def scenario(c, op):
        await op.feature_flags.insert_one({"org_id": ORG_A, "module_code": "rate_change_second_person",
                                           "enabled": False})
        r = await _put(c, daily_rate=120)
        assert r.status_code == 200 and "rate_change_pending" not in r.json()
        p = await _prof(op)
        assert p["daily_rate"] == 120 and p["rate_history"][0]["status"] == "applied"
    run(monkeypatch, scenario)


def test_09_roles_and_tenants(monkeypatch):
    async def scenario(c, op):
        cid = (await _put(c, daily_rate=120)).json()["rate_change_pending"]["id"]
        assert (await _hist(c, "tech")).status_code == 403
        assert (await _decide(c, cid, True, "tech")).status_code == 403
        assert (await _hist(c, "admin-b")).status_code == 404
        assert (await _decide(c, cid, True, "admin-b")).status_code == 404
        assert (await _prof(op))["daily_rate"] == 100
    run(monkeypatch, scenario)


@pytest.mark.parametrize("acc,status,saved", [
    ("acc-a-cash", 200, "acc-a-cash"), ("acc-b-cash", 422, None), ("acc-a-old", 422, None), ("", 200, None)])
def test_10_pay_account(monkeypatch, acc, status, saved):
    async def scenario(c, op):
        if acc == "":
            await op.employee_profiles.update_one({"user_id": W}, {"$set": {"pay_account_id": "acc-a-cash"}})
        r = await _put(c, pay_account_id=acc)
        assert r.status_code == status, r.text
        if status == 422:
            assert r.json()["detail"]["error_code"] == "PAY_ACCOUNT_INVALID"
        p = await _prof(op)
        assert p.get("pay_account_id") == saved
    run(monkeypatch, scenario)
