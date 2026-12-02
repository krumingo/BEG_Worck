"""
PR 4 (Р152) — a Pay Run is created only under an ``Idempotency-Key`` (R29; ported from closed
#73 LAB-01-E, ``routes/pay_runs.py``), through the W0-04 registry (``app.audit.idempotency``).

* no key → 428, nothing written (no run, no slip, no reservation);
* a key → the run; the SAME key with the SAME body again → the SAME run
  (``idempotent_replay``), still one run, one slip, the lines batched once;
* the same key with ANOTHER body → 409, nothing written;
* a refused attempt (400) may be retried under the same key with the same body once it is
  valid — here: a forbidden amount, then the valid one under a new body → no stale reservation;
* a role without the right (Accountant, SiteManager) → 403 before any key is reserved;
* a key of tenant A does not replay in tenant B (the registry is per tenant).

Same harness as ``test_lab_r96_rules.py`` (mongomock and, with ``W0_03_REAL_MONGO_URL``, a
real disposable MongoDB).

    PYTHONPATH=. pytest tests/test_pr4_payrun_idempotency.py -v --noconftest -p no:cacheprovider
"""
import uuid

import pytest

from tests.test_fix_pay_03_payrun_flow028 import flat_line
from tests.test_lab_r96_money_rules import generate, row_of
from tests.test_lab_r96_rules import ORG, P, W0, WEEK, backend, headers, run

__all__ = ["backend"]


def body(amount=96, status="confirmed"):
    return {"run_type": "weekly", "period_start": WEEK[0], "period_end": WEEK[1],
            "rows": [{"employee_id": W0, "paid_now_amount": amount}], "status": status}


def with_key(who, key):
    return {**headers(who), "Idempotency-Key": key} if key is not None else headers(who)


def tok(uid, role, org=ORG):
    from app.deps.auth import create_token
    return {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org, "role": role})}


async def counts(op):
    return (await op.pay_runs.count_documents({}), await op.payment_slips.count_documents({}),
            await op.audit_idempotency.count_documents({}))


async def batched(op):
    return [d["id"] async for d in op.employee_daily_reports.find(
        {"payroll_status": "batched"}, {"_id": 0, "id": 1})]


def test_no_key_is_428_and_nothing_is_written(monkeypatch, backend):
    async def scenario(c, op):
        await flat_line(op, "ln-i", W0, P, 8)
        assert row_of(await generate(c), W0)["earned_amount"] == 96
        for key in (None, "", "   "):
            r = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body())
            assert r.status_code == 428, r.text
            assert "Idempotency-Key" in r.text
        assert await counts(op) == (0, 0, 0)
        assert await batched(op) == []
        too_long = await c.post("/api/pay-runs", headers=with_key("admin", "k" * 201), json=body())
        assert too_long.status_code == 400, too_long.text
        assert await counts(op) == (0, 0, 0)
    run(monkeypatch, backend, scenario)


def test_same_key_same_body_returns_the_same_run(monkeypatch, backend):
    async def scenario(c, op):
        await flat_line(op, "ln-i", W0, P, 8)
        key = "pr4-" + uuid.uuid4().hex
        r1 = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body())
        assert r1.status_code == 200, r1.text
        assert not r1.json().get("idempotent_replay")
        r2 = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body())
        assert r2.status_code == 200, r2.text
        assert r2.json()["id"] == r1.json()["id"] and r2.json()["idempotent_replay"] is True
        assert r2.json()["number"] == r1.json()["number"]
        runs, slips, reservations = await counts(op)
        assert (runs, slips, reservations) == (1, 1, 1)
        assert await batched(op) == ["ln-i"]                      # batched once, by that run
        line = await op.employee_daily_reports.find_one({"id": "ln-i"}, {"_id": 0})
        assert line["payroll_source"] == "pay_run:" + r1.json()["id"]
    run(monkeypatch, backend, scenario)


def test_same_key_other_body_is_409(monkeypatch, backend):
    async def scenario(c, op):
        await flat_line(op, "ln-i", W0, P, 8)
        key = "pr4-" + uuid.uuid4().hex
        r1 = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body(status="draft"))
        assert r1.status_code == 200, r1.text
        r2 = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body(50, "draft"))
        assert r2.status_code == 409, r2.text
        assert await op.pay_runs.count_documents({}) == 1
    run(monkeypatch, backend, scenario)


def test_refused_attempt_leaves_no_run_and_a_new_key_works(monkeypatch, backend):
    async def scenario(c, op):
        await flat_line(op, "ln-i", W0, P, 8)
        key = "pr4-" + uuid.uuid4().hex
        bad = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body(500))
        assert bad.status_code == 400, bad.text                  # more than earned
        assert (await counts(op))[:2] == (0, 0)
        # the same key and the same (refused) body: refused again, never a run
        again = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body(500))
        assert again.status_code == 400, again.text
        ok = await c.post("/api/pay-runs", headers=with_key("admin", "pr4-" + uuid.uuid4().hex), json=body())
        assert ok.status_code == 200, ok.text
        assert (await counts(op))[:2] == (1, 1)
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("who", ["accountant", "sm", "tech"])
def test_forbidden_roles_are_refused_before_the_key(monkeypatch, backend, who):
    async def scenario(c, op):
        await flat_line(op, "ln-i", W0, P, 8)
        await op.users.insert_one({"id": "acc", "org_id": ORG, "role": "Accountant", "is_active": True,
                                   "email": "acc@pr4.example", "first_name": "Acc", "last_name": "S"})
        h = tok("acc", "Accountant") if who == "accountant" else headers(who)
        r = await c.post("/api/pay-runs", headers={**h, "Idempotency-Key": "pr4-forbidden"}, json=body())
        assert r.status_code == 403, r.text
        assert await counts(op) == (0, 0, 0)                     # no reservation either
    run(monkeypatch, backend, scenario)


def test_a_key_is_per_tenant(monkeypatch, backend):
    """Tenant B's Admin with tenant A's key: no replay of A's run (registry is per tenant)."""
    async def scenario(c, op):
        await flat_line(op, "ln-i", W0, P, 8)
        key = "pr4-shared-key"
        r1 = await c.post("/api/pay-runs", headers=with_key("admin", key), json=body())
        assert r1.status_code == 200, r1.text
        await op.users.insert_one({"id": "admin-b", "org_id": "ORG-PR4-B", "role": "Admin",
                                   "is_active": True, "email": "b@pr4.example",
                                   "first_name": "B", "last_name": "Admin"})
        rb = await c.post("/api/pay-runs", headers={**tok("admin-b", "Admin", "ORG-PR4-B"),
                                                    "Idempotency-Key": key}, json=body())
        assert r1.json()["id"] not in rb.text
        assert not (rb.status_code == 200 and rb.json().get("idempotent_replay"))
        assert await op.pay_runs.count_documents({"org_id": ORG}) == 1
    run(monkeypatch, backend, scenario)
