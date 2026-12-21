"""
RC90 WP-04 — salaries are paid through the Payment Core, from an account, with the
second person above the firm's limit; the adjustment lines of a run are checked.

Positive and forbidden cases (mongomock always; the real MongoDB too when
``W0_03_REAL_MONGO_URL`` names a disposable local one):

1.  Р120: no account (request / row / profile) → 422 PAY_ACCOUNT_REQUIRED naming the workers,
    nothing written, the run stays confirmed;
2.  an account of another tenant / an inactive one → 422 PAY_ACCOUNT_INVALID, nothing written;
3.  the request's account → one Outflow per worker via the Payment Core (source pay_run_salary,
    category Заплата, pay_run_id, user_id), one canonical AuditEvent each, slips carry the account;
4.  a per-row account wins over the request's; the worker's profile account is the fallback;
5.  Р118 / В11: limit set, a row above it → 202 + ONE pending approval, nothing paid; the same
    person cannot approve; another person approves → the same request with approval_id pays;
6.  an approval of another request (other account) → 409, nothing paid;
7.  at or below the limit → paid at once, no approval;
8.  adjustments: advance without ref_id / of another worker / above its remainder / closed,
    bonus without a reason / of an unknown kind, unknown type, negative amount → 422, nothing
    written; a valid bonus keeps its ``bonus_kind`` on the run row and on the slip;
9.  a loan_repayment with ref_id reduces that advance when the run is paid;
10. tenant isolation: B cannot pay A's run (404), A's payment writes nothing in B.

    PYTHONPATH=. pytest tests/test_wp04_01_salary_payout.py -q --noconftest
"""
import asyncio
import uuid

import pytest

from tests.test_r0_05_pay_run_selected_only import (
    H, ORG_A, ORG_B, _Db, _app, _real_refusal, _seed, body, row,
)

ADV_A1 = "adv-wp04-a1"
LIMIT = 400.0


@pytest.fixture(params=["mongomock", pytest.param("real", marks=pytest.mark.skipif(
    bool(_real_refusal()), reason=_real_refusal() or "ok"))])
def backend(request):
    return request.param


async def _seed_money(op):
    await op.financial_accounts.insert_many([
        {"id": "acc-a-cash", "org_id": ORG_A, "type": "Cash", "name": "Каса A"},
        {"id": "acc-a-bank", "org_id": ORG_A, "type": "Bank", "name": "Банка A"},
        {"id": "acc-a-old", "org_id": ORG_A, "type": "Cash", "name": "Стара каса", "active": False},
        {"id": "acc-b-cash", "org_id": ORG_B, "type": "Cash", "name": "Каса B"},
    ])
    await op.advances.insert_many([
        {"id": ADV_A1, "org_id": ORG_A, "user_id": "emp-a1", "type": "advance",
         "amount": 200, "remaining_amount": 200, "status": "Open", "deductions": []},
        {"id": "adv-wp04-a2-closed", "org_id": ORG_A, "user_id": "emp-a2", "type": "advance",
         "amount": 50, "remaining_amount": 0, "status": "Closed", "deductions": []},
        {"id": "adv-wp04-b1", "org_id": ORG_B, "user_id": "emp-b1", "type": "advance",
         "amount": 100, "remaining_amount": 100, "status": "Open", "deductions": []},
    ])


def run(monkeypatch, scenario, backend="mongomock"):
    import httpx

    async def go():
        async with _Db(backend) as op:
            await _seed(op)
            await _seed_money(op)
            app = _app(monkeypatch, op)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://wp04") as c:
                return await scenario(c, op)
    return asyncio.run(go())


def _rows(adj=None):
    a1 = row("emp-a1", paid=450)
    a1["adjustments"] = adj if adj is not None else [
        {"type": "advance", "title": "Аванс", "amount": 50, "ref_id": ADV_A1}]
    return [a1, row("emp-a2", paid=300)]


async def _create(c, rows=None, status="confirmed", who="admin-a", expect=200):
    r = await c.post("/api/pay-runs", json=body(rows if rows is not None else _rows(), status),
                     headers={**H[who](), "Idempotency-Key": uuid.uuid4().hex})
    assert r.status_code == expect, r.text
    return r.json().get("id") if expect == 200 else r


async def _pay(c, run_id, who="admin-a", **extra):
    payload = {"payment_reference": "", "payment_note": ""}
    payload.update(extra)
    return await c.post("/api/pay-runs/%s/mark-paid" % run_id, json=payload, headers=H[who]())


async def _salary_rows(op, org=ORG_A):
    return await op.finance_payments.find({"org_id": org, "category": "Заплата"},
                                          {"_id": 0}).to_list(50)


async def _counts(op):
    return {name: await op[name].count_documents({}) for name in
            ("finance_payments", "payment_approvals", "payment_slips", "pay_runs")}


def _ctx(op, uid, role):
    from app.services.payment_core import PaymentContext
    from app.tenancy.data_access import TenantData
    user = {"id": uid, "org_id": ORG_A, "role": role, "email": uid + "@wp04.example"}
    return PaymentContext(user=user, db=op, tenant=TenantData.for_user(op, user))


async def _set_limit(op, limit=LIMIT):
    from app.services.payment_core import _limit_doc_id
    await op.settings.insert_one({"_id": _limit_doc_id(ORG_A), "org_id": ORG_A, "limit": limit})


# ═══════════════════════════════════════════════════════════════════ Р120 — the account
def test_01_no_account_refused_nothing_written(monkeypatch, backend):
    async def scenario(c, op):
        run_id = await _create(c)
        before = await _counts(op)
        r = await _pay(c, run_id)
        assert r.status_code == 422, r.text
        d = r.json()["detail"]
        assert d["error_code"] == "PAY_ACCOUNT_REQUIRED"
        assert sorted(e["employee_id"] for e in d["employees"]) == ["emp-a1", "emp-a2"]
        assert await _counts(op) == before
        assert (await op.pay_runs.find_one({"id": run_id}))["status"] == "confirmed"
        assert (await op.advances.find_one({"id": ADV_A1}))["remaining_amount"] == 200
    run(monkeypatch, scenario, backend)


@pytest.mark.parametrize("acc", ["acc-b-cash", "acc-a-old", "acc-none"])
def test_02_foreign_or_inactive_account_refused(monkeypatch, backend, acc):
    async def scenario(c, op):
        run_id = await _create(c)
        before = await _counts(op)
        r = await _pay(c, run_id, account_id=acc)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error_code"] == "PAY_ACCOUNT_INVALID"
        assert await _counts(op) == before
    run(monkeypatch, scenario, backend)


def test_03_paid_through_payment_core_one_outflow_per_worker(monkeypatch, backend):
    async def scenario(c, op):
        run_id = await _create(c)
        r = await _pay(c, run_id, account_id="acc-a-cash")
        assert r.status_code == 200, r.text
        assert r.json()["paid_accounts"] == {"emp-a1": "acc-a-cash", "emp-a2": "acc-a-cash"}
        pays = await _salary_rows(op)
        assert sorted((p["user_id"], p["amount"]) for p in pays) == [("emp-a1", 450), ("emp-a2", 300)]
        for p in pays:
            assert p["direction"] == "Outflow" and p["account_id"] == "acc-a-cash"
            assert p["pay_run_id"] == run_id and p["method"] == "Cash"
            ev = await op.audit_events.count_documents({"entity_id": p["id"], "action": "finance.payment.recorded"})
            assert ev == 1, (p["id"], ev)
        slips = await op.payment_slips.find({"pay_run_id": run_id}, {"_id": 0}).to_list(10)
        assert slips and all(s.get("paid_account_id") == "acc-a-cash" for s in slips)
        assert (await op.advances.find_one({"id": ADV_A1}))["remaining_amount"] == 150
        # the same request again: nothing new
        again = await _pay(c, run_id, account_id="acc-a-cash")
        assert again.status_code == 409
        assert len(await _salary_rows(op)) == 2
    run(monkeypatch, scenario, backend)


def test_04_row_account_wins_profile_is_fallback(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": "emp-a2"}, {"$set": {"pay_account_id": "acc-a-bank"}})
        run_id = await _create(c)
        r = await _pay(c, run_id, accounts={"emp-a1": "acc-a-bank"})
        assert r.status_code == 200, r.text
        got = {p["user_id"]: (p["account_id"], p["method"]) for p in await _salary_rows(op)}
        assert got == {"emp-a1": ("acc-a-bank", "BankTransfer"), "emp-a2": ("acc-a-bank", "BankTransfer")}
    run(monkeypatch, scenario, backend)


def test_04b_profile_account_missing_for_one_worker_names_only_him(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_profiles.update_one({"user_id": "emp-a2"}, {"$set": {"pay_account_id": "acc-a-bank"}})
        run_id = await _create(c)
        r = await _pay(c, run_id)
        assert r.status_code == 422
        assert [e["employee_id"] for e in r.json()["detail"]["employees"]] == ["emp-a1"]
        assert await _salary_rows(op) == []
    run(monkeypatch, scenario, backend)


# ═══════════════════════════════════════════════════════════════════ Р118 — the second person
def test_05_above_limit_waits_for_another_person_then_pays(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import payment_core
        await _set_limit(op)
        run_id = await _create(c)
        r = await _pay(c, run_id, account_id="acc-a-cash")
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert appr["status"] == "pending" and r.json()["pay_run_id"] == run_id
        assert await _salary_rows(op) == []
        assert (await op.pay_runs.find_one({"id": run_id}))["status"] == "confirmed"
        assert await op.payment_approvals.count_documents({}) == 1
        # asking again does not make a second approval
        r2 = await _pay(c, run_id, account_id="acc-a-cash")
        assert r2.status_code == 202 and r2.json()["approval"]["id"] == appr["id"]
        assert await op.payment_approvals.count_documents({}) == 1
        # the requester cannot approve his own payment
        with pytest.raises(Exception) as own:
            await payment_core.decide_approval(_ctx(op, "admin-a", "Admin"), appr["id"], approve=True,
                                               reason="", idempotency_key="k-own")
        assert "APPROVAL_SAME_PERSON" in str(getattr(own.value, "detail", own.value))
        await payment_core.decide_approval(_ctx(op, "owner-a", "Owner"), appr["id"], approve=True,
                                           reason="ok", idempotency_key="k-owner")
        paid = await _pay(c, run_id, account_id="acc-a-cash", approval_id=appr["id"])
        assert paid.status_code == 200, paid.text
        assert paid.json()["payment_approval_id"] == appr["id"]
        assert sorted(p["amount"] for p in await _salary_rows(op)) == [300, 450]
        assert (await op.payment_approvals.find_one({"id": appr["id"]}))["status"] == "used"
    run(monkeypatch, scenario, backend)


def test_06_approval_of_another_request_refused(monkeypatch, backend):
    async def scenario(c, op):
        from app.services import payment_core
        await _set_limit(op)
        run_id = await _create(c)
        appr = (await _pay(c, run_id, account_id="acc-a-cash")).json()["approval"]
        await payment_core.decide_approval(_ctx(op, "owner-a", "Owner"), appr["id"], approve=True,
                                           reason="ok", idempotency_key="k-owner")
        other = await _pay(c, run_id, account_id="acc-a-bank", approval_id=appr["id"])
        assert other.status_code == 409, other.text
        assert await _salary_rows(op) == []
        assert (await op.pay_runs.find_one({"id": run_id}))["status"] == "confirmed"
    run(monkeypatch, scenario, backend)


def test_07_at_or_below_limit_paid_at_once(monkeypatch, backend):
    async def scenario(c, op):
        await _set_limit(op, 450.0)
        run_id = await _create(c)
        r = await _pay(c, run_id, account_id="acc-a-cash")
        assert r.status_code == 200, r.text
        assert await op.payment_approvals.count_documents({}) == 0
        assert len(await _salary_rows(op)) == 2
    run(monkeypatch, scenario, backend)


# ═══════════════════════════════════════════════════════════════════ adjustments
BAD_ADJ = [
    ({"type": "advance", "title": "Аванс", "amount": 50}, "ADVANCE_REF_REQUIRED"),
    ({"type": "advance", "title": "Аванс", "amount": 50, "ref_id": "adv-wp04-b1"}, "ADVANCE_NOT_OF_EMPLOYEE"),
    ({"type": "loan_repayment", "title": "Заем", "amount": 250, "ref_id": ADV_A1}, "ADVANCE_DEDUCTION_ABOVE_REMAINING"),
    ({"type": "bonus", "title": "", "note": "", "amount": 20}, "BONUS_REASON_REQUIRED"),
    ({"type": "bonus", "title": "Бонус", "amount": 20, "bonus_kind": "secret"}, "BONUS_KIND_INVALID"),
    ({"type": "gift", "title": "?", "amount": 20}, "ADJUSTMENT_TYPE_INVALID"),
    ({"type": "deduction", "title": "Удръжка", "amount": -20}, "ADJUSTMENT_AMOUNT_NEGATIVE"),
]


@pytest.mark.parametrize("adj,code", BAD_ADJ, ids=[c for _, c in BAD_ADJ])
def test_08_bad_adjustment_refused_nothing_written(monkeypatch, backend, adj, code):
    async def scenario(c, op):
        before = await _counts(op)
        r = await _create(c, rows=_rows([adj]), expect=422)
        assert r.json()["detail"]["error_code"] == code, r.text
        assert await _counts(op) == before
    run(monkeypatch, scenario, backend)


def test_08b_closed_advance_refused(monkeypatch, backend):
    async def scenario(c, op):
        rows = [row("emp-a1", paid=450), row("emp-a2", paid=250)]
        rows[1]["adjustments"] = [{"type": "advance", "title": "Аванс", "amount": 10,
                                   "ref_id": "adv-wp04-a2-closed"}]
        r = await _create(c, rows=rows, expect=422)
        assert r.json()["detail"]["error_code"] == "ADVANCE_CLOSED"
    run(monkeypatch, scenario, backend)


def test_08c_bonus_kind_kept_on_row_and_slip(monkeypatch, backend):
    async def scenario(c, op):
        adj = [{"type": "bonus", "title": "Фонд", "amount": 30, "bonus_kind": "management_bonus_fund"},
               {"type": "bonus", "title": "Премия", "amount": 10}]
        run_id = await _create(c, rows=_rows(adj))
        pr = await op.pay_runs.find_one({"id": run_id})
        a1 = next(r for r in pr["employee_rows"] if r["employee_id"] == "emp-a1")
        assert [a.get("bonus_kind") for a in a1["adjustments"]] == ["management_bonus_fund", "general"]
        slip = await op.payment_slips.find_one({"pay_run_id": run_id, "employee_id": "emp-a1"})
        assert [a.get("bonus_kind") for a in slip["adjustments"]] == ["management_bonus_fund", "general"]
    run(monkeypatch, scenario, backend)


def test_09_loan_repayment_with_ref_reduces_that_advance(monkeypatch, backend):
    async def scenario(c, op):
        adj = [{"type": "loan_repayment", "title": "Заем", "amount": 80, "ref_id": ADV_A1}]
        rows = _rows(adj)
        rows[0]["paid_now_amount"] = 420                 # 500 earned − 80 repaid
        run_id = await _create(c, rows=rows)
        r = await _pay(c, run_id, account_id="acc-a-cash")
        assert r.status_code == 200, r.text
        adv = await op.advances.find_one({"id": ADV_A1})
        assert adv["remaining_amount"] == 120
    run(monkeypatch, scenario, backend)


# ═══════════════════════════════════════════════════════════════════ tenants
def test_10_other_tenant_cannot_pay_and_is_untouched(monkeypatch, backend):
    async def scenario(c, op):
        run_id = await _create(c)
        r = await _pay(c, run_id, who="admin-b", account_id="acc-b-cash")
        assert r.status_code == 404, r.text
        ok = await _pay(c, run_id, account_id="acc-a-cash")
        assert ok.status_code == 200
        assert await op.finance_payments.count_documents({"org_id": ORG_B}) == 0
        assert (await op.advances.find_one({"id": "adv-wp04-b1"}))["remaining_amount"] == 100
    run(monkeypatch, scenario, backend)


def test_11_salary_writer_is_the_payment_core():
    """Static: the pay run module no longer writes finance_payments itself."""
    from pathlib import Path
    src = Path("app/routes/pay_runs.py").read_text(encoding="utf-8")
    assert "finance_payments.insert" not in src and "finance_payments.update" not in src
    svc = Path("app/services/salary_payout.py").read_text(encoding="utf-8")
    assert "payment_core.record_payment(" in svc
