"""
PR 2 (Р129) — AUDIT-2 findings 1–5 on 67e9fb30, as regression tests.

Canon: CLAUDE.md §2.5, §2.8, §7, §8, §14; FLOW-006, FLOW-021, FLOW-028; Р104 (tranche
reversal always by two people), Р117 (one ledger, one writer / one reversal mechanism),
Р118 (every outgoing payment above the firm's limit waits for a SECOND person), Р119
(a reversal above the limit too), Р131 (a partly deducted advance is reversed for its rest).

 1. BLOCKER (Р104): a forged tranche ("paid" + a pending reversal_request by another
    person) at contract creation → 422; a contract whose tranche points to a ledger row that
    is not ITS row (another contract's tranche, a finance payment) is never reversed through
    the tranche approve / reject → 409 TRANCHE_LEDGER_LINK_MISMATCH; the Payment Core
    reverses a row by ``owner_module`` ONLY when the row is that module's (a finance-owned
    row or another module's row → 409 PAYMENT_OWNER_MISMATCH, full and partial reversal);
    the two-person path still works.
 2. HIGH (Р119): an interrupted 202 (the pending approval written, the key not completed)
    retried with the SAME key and no approval_id gets the 202 back — DELETE
    /finance/payments/{id} and the allocation cancel that reverses; nothing is reversed
    until another person approves and the request is sent again with the approval_id.
 3. MEDIUM (Р131): advance 1000, 400 deducted, 600 reversed → the ledger, the cash report
    (``subcontractor_cash_out``) and the performance report (``ledger_paid``) all say 400.
 4. MEDIUM: pay-tranche, reversal request / approve / reject record ONE canonical W0-04
    AuditEvent each; Р118: a tranche payment above the limit → 202 + a pending approval,
    executed once by the approved request of a different person; the tranche reversal stays
    two-people (Р104) whatever the limit.
 5. LOW: pay-tranche re-validates the tranche index after re-reading the contract (409 /
    404, never a 500).

Group A (1, 4, 5) runs on mongomock and, with ``W0_03_REAL_MONGO_URL``, on a disposable
LOCAL MongoDB, in PERMISSION_SERVICE_MODE off / shadow / enforce. Group B (1c, 2, 3) uses the
П2 step 2 harness (real MongoDB only: the package counters use ``$round`` aggregation
updates that mongomock does not implement).

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27017/?directConnection=true' \\
        PYTHONPATH=. pytest tests/test_pr2_audit2_fixes.py -q --noconftest -p no:cacheprovider
"""
import asyncio

import pytest

from tests import test_fix_pay_01_tranche_ledger as fp1
from tests import test_p2_02_subcontractor_payment_core as p2
from tests.test_fix_pay_01_tranche_ledger import (  # noqa: F401  (fixtures)
    CASH_A, CP_A, ORG_A, PRJ_A, backend, body, hdr, mode,
)

PAY = "/api/contract-payments/%s/pay-tranche"
REQ = "/api/contract-payments/%s/tranches/%d/reversal-request"
APPROVE = "/api/contract-payments/%s/tranches/%d/reversal-approve"
REJECT = "/api/contract-payments/%s/tranches/%d/reversal-reject"
LIMIT_URL = "/api/settings/payment-approval-limit"
EV_PAID = "finance.contract_tranche.paid"
EV_REQ = "finance.contract_tranche_reversal.requested"
EV_OK = "finance.contract_tranche_reversal.approved"
EV_NO = "finance.contract_tranche_reversal.rejected"
EV_REVERSED = "finance.payment.reversed"


# ═════════════════════════════════════════════════════════ group A harness (tranches)
def _app(monkeypatch, op, sysdb, mode):
    from app.permissions import money_write
    from app.routes import payment_approvals as r_appr
    app = fp1._app(monkeypatch, op, sysdb, mode)
    for module in (r_appr, money_write):
        monkeypatch.setattr(module, "db", op)
    app.include_router(r_appr.router, prefix="/api")
    return app


def run(monkeypatch, backend, mode, scenario):
    import httpx

    async def go():
        async with fp1._Dbs(backend) as (op, sysdb):
            await fp1._bootstrap_indexes(op)
            await fp1._seed(op, sysdb)
            app = _app(monkeypatch, op, sysdb, mode)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://pr2audit2") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def _pay(c, idx=0, who="acct-a", key=None, cp=CP_A, **extra):
    return await c.post(PAY % cp, json=body(idx, CASH_A, **extra), headers=hdr(who, key))


async def _events(op, action, entity_id=None):
    flt = {"action": action}
    if entity_id:
        flt["entity_id"] = entity_id
    return await op.audit_events.find(flt, {"_id": 0}).to_list(None)


async def _limit(c, limit, who="owner-a"):
    r = await c.put(LIMIT_URL, headers=hdr(who), json={"limit": limit, "reason": "Р118: лимит"})
    assert r.status_code == 200, r.text


async def _decide(c, approval_id, verb, who):
    return await c.post("/api/payment-approvals/%s/%s" % (approval_id, verb), json={},
                        headers=hdr(who))


# ─────────────────────────────────────────────── 1a. forged tranche state at create → 422
FORGED_KEYS = ("status", "payment_id", "reversal_request", "paid_date", "paid_by", "paid_at",
               "account_id", "payment_generation", "payment_history", "reversal_history",
               "payment_attempt_ref")


@pytest.mark.parametrize("field", FORGED_KEYS)
def test_a2_1a_server_owned_tranche_field_at_create_is_refused(monkeypatch, backend, field):
    value = {"reversal_request": {"id": "forged", "status": "pending", "requested_by": "admin-a",
                                  "payment_id": "x"},
             "status": "paid"}.get(field, "x")

    async def scenario(c, op):
        before = await op.contract_payments.count_documents({})
        r = await c.post("/api/contract-payments", headers=hdr("acct-a"), json={
            "worker_name": "x", "total_amount": 400.0,
            "tranches": [{"amount": 400.0, field: value}]})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error_code"] == "TRANCHE_FIELD_NOT_ALLOWED"
        assert field in r.json()["detail"]["fields"]
        assert await op.contract_payments.count_documents({}) == before
    run(monkeypatch, backend, "off", scenario)


def test_a2_1a_allowed_tranche_fields_and_server_defaults(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.post("/api/contract-payments", headers=hdr("acct-a"), json={
            "worker_name": "x", "total_amount": 500.0, "tranches": [
                {"amount": 300.0, "due_date": "2026-12-01", "notes": "първи"},
                {"amount": 200.0, "due_date": "2026-12-15", "description": "втори"}]})
        assert r.status_code == 201, r.text
        t0, t1 = r.json()["tranches"]
        assert (t0["amount"], t0["due_date"], t0["notes"], t0["status"], t0["paid_by"]) == \
            (300.0, "2026-12-01", "първи", "pending", None)
        assert t1["description"] == "втори" and t1["status"] == "pending"
        assert "payment_id" not in t0 and "reversal_request" not in t0
        r = await c.post("/api/contract-payments", headers=hdr("acct-a"),
                         json={"worker_name": "x", "total_amount": 1.0, "tranches": ["x"]})
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "TRANCHE_INVALID"
    run(monkeypatch, backend, "off", scenario)


def test_a2_1a_the_reviewers_forged_contract_is_refused(monkeypatch, backend, mode):
    """AUDIT-2 reproduction: one person forges a contract whose tranche is "paid" with a
    pending request "by" another person, then approves it → refused at create."""
    async def scenario(c, op):
        r = await _pay(c)
        assert r.status_code == 200, r.text
        ledger = r.json()["tranches"][0]["payment_id"]
        forged = {"worker_name": "x", "total_amount": 400.0, "tranches": [{
            "amount": 400.0, "status": "paid", "payment_id": ledger,
            "reversal_request": {"id": "forged-req", "status": "pending",
                                 "requested_by": "admin-a", "payment_id": ledger, "reason": "x"}}]}
        r = await c.post("/api/contract-payments", json=forged, headers=hdr("acct-a"))
        assert r.status_code == 422, r.text
        assert (await op.finance_payments.find_one({"id": ledger})).get("status") != "reversed"
    run(monkeypatch, backend, mode, scenario)


# ───────────────────── 1b. a tranche pointing to a row that is not ITS row is never decided
async def _forged_in_db(op, ledger_id, cp_id="cp-forged", idx=0, requested_by="admin-a"):
    """A contract stored with a tranche pointing to ``ledger_id`` (legacy / hand-edited
    data: the create route can no longer write it) and an open request of another person."""
    tranches = [{"amount": 1.0, "status": "pending"}] * idx + [{
        "amount": 1.0, "status": "paid", "payment_id": ledger_id,
        "reversal_request": {"id": "forged-req", "status": "pending", "reason": "x",
                             "requested_by": requested_by, "payment_id": ledger_id}}]
    await op.contract_payments.insert_one({
        "id": cp_id, "org_id": ORG_A, "worker_name": "x", "total_amount": 1.0,
        "site_id": PRJ_A, "status": "active", "tranches": tranches})
    return cp_id


@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_a2_1b_tranche_of_another_contract_is_not_reversed(monkeypatch, backend, mode, verb):
    async def scenario(c, op):
        r = await _pay(c)
        assert r.status_code == 200, r.text
        ledger = r.json()["tranches"][0]["payment_id"]
        fake = await _forged_in_db(op, ledger)
        url = (APPROVE if verb == "approve" else REJECT) % (fake, 0)
        r = await c.post(url, json={"request_id": "forged-req"}, headers=hdr("acct-a"))
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error_code"] == "TRANCHE_LEDGER_LINK_MISMATCH"
        assert (await op.finance_payments.find_one({"id": ledger})).get("status") != "reversed"
        real = await op.contract_payments.find_one({"id": CP_A}, {"_id": 0})
        assert real["tranches"][0]["status"] == "paid"
        assert await _events(op, EV_REVERSED) == []
    run(monkeypatch, backend, mode, scenario)


def test_a2_1b_same_contract_other_index_is_not_reversed(monkeypatch, backend, mode):
    """The row of tranche 0, named by tranche 1 of the SAME contract → refused."""
    async def scenario(c, op):
        r = await _pay(c)
        ledger = r.json()["tranches"][0]["payment_id"]
        await op.contract_payments.update_one({"id": CP_A}, {"$set": {
            "tranches.1.status": "paid", "tranches.1.payment_id": ledger,
            "tranches.1.reversal_request": {"id": "forged-req", "status": "pending",
                                            "requested_by": "admin-a", "payment_id": ledger}}})
        r = await c.post(APPROVE % (CP_A, 1), json={"request_id": "forged-req"},
                         headers=hdr("acct-a"))
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "TRANCHE_LEDGER_LINK_MISMATCH"
        assert (await op.finance_payments.find_one({"id": ledger})).get("status") != "reversed"
        r = await c.post(REQ % (CP_A, 1), json={"reason": "x"}, headers=hdr("admin-a"))
        assert r.status_code in (409,), r.text      # the open forged request / the link
    run(monkeypatch, backend, mode, scenario)


def test_a2_1b_finance_manual_payment_is_not_reversed_via_hr(monkeypatch, backend, mode):
    """AUDIT-2 reproduction: a finance payment (no owner module) named by a tranche."""
    async def scenario(c, op):
        manual = "manual-pay-1"
        await op.finance_payments.insert_one({
            "id": manual, "org_id": ORG_A, "direction": "Outflow", "amount": 9000.0,
            "currency": "EUR", "date": "2026-11-20", "method": "Cash", "account_id": CASH_A,
            "counterparty_name": "Доставчик", "reference": "", "note": ""})
        await op.payment_allocations.insert_one({"id": "al-1", "org_id": ORG_A, "payment_id": manual,
                                                 "invoice_id": "inv-1", "amount_allocated": 9000.0})
        fake = await _forged_in_db(op, manual, requested_by="owner-a")
        for url in (APPROVE % (fake, 0), REJECT % (fake, 0)):
            r = await c.post(url, json={"request_id": "forged-req"}, headers=hdr("acct-a"))
            assert r.status_code == 409, r.text
            assert r.json()["detail"]["error_code"] == "TRANCHE_LEDGER_LINK_MISMATCH"
        row = await op.finance_payments.find_one({"id": manual}, {"_id": 0})
        assert row.get("status") is None and "reversed_by_payment_id" not in row
        assert (await op.payment_allocations.find_one({"id": "al-1"})).get("status") != "cancelled"
    run(monkeypatch, backend, mode, scenario)


def test_a2_1b_two_person_reversal_still_works(monkeypatch, backend, mode):
    async def scenario(c, op):
        ledger = (await _pay(c)).json()["tranches"][0]["payment_id"]
        r = await c.post(REQ % (CP_A, 0), json={"reason": "грешна сума"}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        rid = r.json()["tranches"][0]["reversal_request"]["id"]
        r = await c.post(APPROVE % (CP_A, 0), json={"request_id": rid}, headers=hdr("acct-a"))
        assert r.status_code == 403        # the requester never decides (Р104)
        r = await c.post(APPROVE % (CP_A, 0), json={"request_id": rid}, headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        assert r.json()["tranches"][0]["status"] == "pending"
        assert (await op.finance_payments.find_one({"id": ledger}))["status"] == "reversed"
        assert len(await _events(op, EV_REVERSED, ledger)) == 1
    run(monkeypatch, backend, mode, scenario)


# ────────────────── 1c. the Payment Core: owner_module reverses ONLY that module's own rows
def _core_case(monkeypatch, backend, scenario):
    async def go(c, op):
        from app.services import payment_core
        from app.tenancy.data_access import TenantData
        user = {"id": "acct-a", "org_id": ORG_A, "role": "Accountant", "email": "a@x"}
        tenant = TenantData(op, ORG_A)
        ctx = payment_core.PaymentContext(user=user, db=op, tenant=tenant)
        return await scenario(c, op, ctx, payment_core)
    return run(monkeypatch, backend, "off", go)


@pytest.mark.parametrize("owner", ["contract_payment", "subcontractor", "pay_run", "hr_advance"])
def test_a2_1c_core_refuses_a_finance_row_by_owner_module(monkeypatch, backend, owner):
    async def scenario(c, op, ctx, core):
        from fastapi import HTTPException
        await op.finance_payments.insert_one({
            "id": "fin-1", "org_id": ORG_A, "direction": "Outflow", "amount": 100.0,
            "currency": "EUR", "date": "2026-11-20", "method": "Cash", "account_id": CASH_A})
        for call in (lambda: core.reverse_payment(ctx, "fin-1", "x", "k1", owner_module=owner),
                     lambda: core.reverse_payment_part(ctx, "fin-1", 10.0, "x", "k2",
                                                       owner_module=owner)):
            with pytest.raises(HTTPException) as err:
                await call()
            assert err.value.status_code == 409
            assert err.value.detail["error_code"] == core.PAYMENT_OWNER_MISMATCH
        row = await op.finance_payments.find_one({"id": "fin-1"}, {"_id": 0})
        assert row.get("status") is None and "partial_reversal_payment_id" not in row
        assert await op.finance_payments.count_documents({}) == 1
    _core_case(monkeypatch, backend, scenario)


def test_a2_1c_core_refuses_another_modules_row(monkeypatch, backend):
    async def scenario(c, op, ctx, core):
        from fastapi import HTTPException
        ledger = (await _pay(c)).json()["tranches"][0]["payment_id"]     # contract_payment row
        await op.finance_payments.insert_one({
            "id": "sub-row", "org_id": ORG_A, "direction": "Outflow", "amount": 50.0,
            "currency": "EUR", "date": "2026-11-20", "account_id": CASH_A,
            "subcontractor_payment_id": "sp-1"})
        for row_id, owner in ((ledger, "subcontractor"), ("sub-row", "contract_payment")):
            with pytest.raises(HTTPException) as err:
                await core.reverse_payment(ctx, row_id, "x", "k-" + row_id, owner_module=owner)
            assert err.value.detail["error_code"] == core.PAYMENT_OWNER_MISMATCH
        # the owning module's own name still works (the mechanism the tranche approve uses)
        done = await core.reverse_payment(ctx, ledger, "x", "k-own", owner_module="contract_payment")
        assert done["payment_id"] == ledger
        # and a finance caller (no owner_module) is refused for a module row, as before (FG-45)
        with pytest.raises(HTTPException) as err:
            await core.reverse_payment(ctx, "sub-row", "x", "k-fin")
        assert err.value.detail["error_code"] == "SOURCE_MODULE_REVERSAL_REQUIRED"
    _core_case(monkeypatch, backend, scenario)


# ─────────────────────────────── 4. canonical AuditEvents of the tranche actions (D-08)
def test_a2_4_tranche_actions_record_one_canonical_event_each(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await _pay(c, key="k-pay")
        assert r.status_code == 200, r.text
        ledger = r.json()["tranches"][0]["payment_id"]
        assert (await _pay(c, key="k-pay")).json() == r.json()               # replay
        ev = await _events(op, EV_PAID, ledger)
        assert len(ev) == 1
        e = ev[0]
        assert (e["tenant_id"], e["actor_id"], e["entity_type"], e["source_flow"]) == \
            (ORG_A, "acct-a", "finance.payment", "FLOW-006")
        assert e["structured_diff"]["after"]["amount"] == 400.0
        assert (e["scope_type"], e["scope_id"]) == ("project", PRJ_A)
        # request → reject → request → approve: one event each, per request
        r = await c.post(REQ % (CP_A, 0), json={"reason": "грешка"}, headers=hdr("acct-a"))
        rid1 = r.json()["tranches"][0]["reversal_request"]["id"]
        r = await c.post(REJECT % (CP_A, 0), json={"request_id": rid1}, headers=hdr("owner-a", "k-rej"))
        assert r.status_code == 200, r.text
        await c.post(REJECT % (CP_A, 0), json={"request_id": rid1}, headers=hdr("owner-a", "k-rej"))
        r = await c.post(REQ % (CP_A, 0), json={"reason": "пак"}, headers=hdr("admin-a"))
        rid2 = r.json()["tranches"][0]["reversal_request"]["id"]
        r = await c.post(APPROVE % (CP_A, 0), json={"request_id": rid2}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        assert [e["entity_id"] for e in await _events(op, EV_REQ)] == [rid1, rid2]
        no = await _events(op, EV_NO)
        assert [e["entity_id"] for e in no] == [rid1] and no[0]["actor_id"] == "owner-a"
        ok = await _events(op, EV_OK)
        assert [e["entity_id"] for e in ok] == [rid2] and ok[0]["actor_id"] == "acct-a"
        assert ok[0]["structured_diff"]["requested_by"] == "admin-a"
        assert len(await _events(op, EV_REVERSED, ledger)) == 1
    run(monkeypatch, backend, mode, scenario)


def test_a2_4_refused_tranche_payment_records_no_event(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await _pay(c, who="viewer-a")
        assert r.status_code == 403
        r = await c.post(PAY % CP_A, json=body(0, CASH_A), headers=hdr("acct-a", False))
        assert r.status_code == 428
        assert await _events(op, EV_PAID) == []
    run(monkeypatch, backend, mode, scenario)


# ───────────────────────────────────── 4. Р118: a tranche payment above the firm's limit
def test_a2_4_tranche_payment_above_the_limit_waits_for_a_second_person(monkeypatch, backend, mode):
    async def scenario(c, op):
        await _limit(c, 300)                     # tranche 0 = 400 (above), tranche 1 = 250
        before = await op.finance_payments.count_documents({})
        r = await _pay(c, key="k-big")
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert (appr["action"], appr["amount"], appr["status"]) == \
            ("finance.contract_tranche_payment.create", 400.0, "pending")
        assert appr["subject"]["contract_payment_id"] == CP_A and appr["subject"]["tranche_index"] == 0
        again = await _pay(c, key="k-big")                                    # replay → 202
        assert again.status_code == 202 and again.json()["approval"]["id"] == appr["id"]
        assert await op.finance_payments.count_documents({}) == before
        t0 = (await op.contract_payments.find_one({"id": CP_A}))["tranches"][0]
        assert t0["status"] == "pending" and await _events(op, EV_PAID) == []
        # not approved yet / the requester himself → refused
        r = await _pay(c, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_NOT_APPROVED"
        assert (await _decide(c, appr["id"], "approve", "acct-a")).status_code == 409
        assert (await _decide(c, appr["id"], "approve", "owner-a")).status_code == 200
        # another tranche cannot use it (bound to the exact request)
        r = await _pay(c, idx=1, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_MISMATCH"
        r = await _pay(c, key="k-exec", approval_id=appr["id"])
        assert r.status_code == 200, r.text
        ledger = r.json()["tranches"][0]["payment_id"]
        row = await op.finance_payments.find_one({"id": ledger}, {"_id": 0})
        assert row["approval_id"] == appr["id"] and row["amount"] == 400.0
        assert (await _pay(c, key="k-exec", approval_id=appr["id"])).status_code == 200  # replay
        assert (await op.payment_approvals.find_one({"id": appr["id"]}))["status"] == "used"
        ev = await _events(op, EV_PAID, ledger)
        assert len(ev) == 1 and ev[0]["approval_id"] == appr["id"]
        assert await op.finance_payments.count_documents({}) == before + 1
        # below the limit: paid at once
        r = await _pay(c, idx=1)
        assert r.status_code == 200, r.text
        # the tranche reversal stays two people (Р104), no approval of the limit asked
        r = await c.post(REQ % (CP_A, 0), json={"reason": "грешка"}, headers=hdr("acct-a"))
        rid = r.json()["tranches"][0]["reversal_request"]["id"]
        r = await c.post(APPROVE % (CP_A, 0), json={"request_id": rid}, headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        assert await op.payment_approvals.count_documents({}) == 1
    run(monkeypatch, backend, mode, scenario)


# real MongoDB only: mongomock's DuplicateKeyError carries no keyPattern, which
# payment_core.request_approval reads to recognise its own earlier insert.
@pytest.mark.parametrize("backend", [pytest.param("real", marks=pytest.mark.skipif(
    bool(fp1._real_refusal()), reason=fp1._real_refusal() or "ok"))])
def test_a2_4_interrupted_tranche_202_is_retried_as_202(monkeypatch, backend, mode):
    """A crash after the pending approval was written, inside the key (the key is marked
    failed, never completed): the same key again gets THE pending approval back (202)."""
    from app.services import payment_core
    real = payment_core.pending_approval_response
    state = {"armed": True}

    def flaky(approval):
        if state.pop("armed", False):
            raise RuntimeError("crash after the pending approval, before the key completed")
        return real(approval)
    monkeypatch.setattr(payment_core, "pending_approval_response", flaky)

    async def scenario(c, op):
        await _limit(c, 300)
        with pytest.raises(RuntimeError):
            await _pay(c, key="k-crash")
        r = await _pay(c, key="k-crash")
        assert r.status_code == 202, r.text
        assert await op.payment_approvals.count_documents({}) == 1
        assert (await op.contract_payments.find_one({"id": CP_A}))["tranches"][0]["status"] == "pending"
        assert await op.finance_payments.count_documents({"contract_payment_id": CP_A}) == 0
    run(monkeypatch, backend, mode, scenario)


# ─────────────────────────────── 5. the index is re-validated after the re-read (no 500)
def test_a2_5_tranche_gone_after_the_precheck_is_409_not_500(monkeypatch, backend, mode):
    from app.routes import hr as r_hr
    orig = r_hr.MoneyWrite.begin
    holder = {}

    async def begin(user, action, key, fingerprint):
        mw = await orig(user, action, key, fingerprint)
        if action == r_hr.TRANCHE_PAYMENT_ACTION:
            await holder["change"]()
        return mw
    monkeypatch.setattr(r_hr.MoneyWrite, "begin", staticmethod(begin))

    async def scenario(c, op):
        async def shrink():
            await op.contract_payments.update_one({"id": CP_A}, {"$set": {"tranches": [
                {"amount": 400.0, "status": "pending"}]}})
        holder["change"] = shrink
        r = await _pay(c, idx=1)
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error_code"] == "TRANCHE_STATE_CHANGED"

        async def gone():
            await op.contract_payments.delete_one({"id": CP_A})
        holder["change"] = gone
        r = await _pay(c, idx=0)
        assert r.status_code == 404, r.text
        assert await op.finance_payments.count_documents({"contract_payment_id": CP_A}) == 0
    run(monkeypatch, backend, mode, scenario)


# ═════════════════════════════════ group B (П2 step 2 harness, real MongoDB): 2 and 3
def _crash_on_pending(monkeypatch):
    from app.routes import finance as r_fin
    real_complete = r_fin._complete
    state = {"fail": True}

    async def flaky_complete(user, req, action, result):
        if state["fail"] and isinstance(result, dict) and result.get("approval_required"):
            state["fail"] = False
            raise RuntimeError("simulated crash after the pending approval was written")
        return await real_complete(user, req, action, result)
    monkeypatch.setattr(r_fin, "_complete", flaky_complete)


def test_a2_2_interrupted_202_delete_payment_retry_does_not_reverse(monkeypatch, p2backend, mode):
    _crash_on_pending(monkeypatch)

    async def scenario(c, op):
        big = await p2._fin_pay(c, 600)
        assert (await p2._set_limit(c, 500)).status_code == 200
        url = "/api/finance/payments/" + big
        with pytest.raises(RuntimeError):
            await c.request("DELETE", url, json={"reason": "грешка"}, headers=p2.hdr("acct-a", "k-x"))
        appr = await op.payment_approvals.find_one({}, {"_id": 0})
        assert appr["status"] == "pending"
        r = await c.request("DELETE", url, json={"reason": "грешка"}, headers=p2.hdr("acct-a", "k-x"))
        assert r.status_code == 202, r.text
        assert r.json()["approval"]["id"] == appr["id"]
        assert (await op.finance_payments.find_one({"id": big})).get("status") != "reversed"
        assert await op.payment_approvals.count_documents({}) == 1
        r = await c.request("DELETE", url, json={"reason": "грешка"}, headers=p2.hdr("acct-a", "k-x"))
        assert r.status_code == 202                                              # replay
        await p2._decide(c, appr["id"], "approve", "owner-a")
        r = await c.request("DELETE", url, json={"reason": "грешка", "approval_id": appr["id"]},
                            headers=p2.hdr("acct-a", "k-x2"))
        assert r.status_code == 200, r.text
        assert (await op.finance_payments.find_one({"id": big}))["status"] == "reversed"
        assert (await op.payment_approvals.find_one({"id": appr["id"]}))["status"] == "used"
    p2.run(monkeypatch, p2backend, mode, scenario)


def test_a2_2_interrupted_202_allocation_cancel_retry_does_not_reverse(monkeypatch, p2backend, mode):
    _crash_on_pending(monkeypatch)

    async def scenario(c, op):
        qp = await c.post("/api/finance/invoices/inv-a1/payments", headers=p2.hdr("acct-a"),
                          json={"amount": 90, "method": "BankTransfer", "account_id": p2.BANK_A})
        assert qp.status_code == 201, qp.text
        alloc, pid = qp.json()["allocation_id"], qp.json()["payment_id"]
        await p2._set_limit(c, 50)
        url = "/api/finance/invoices/inv-a1/payments/%s" % alloc
        with pytest.raises(RuntimeError):
            await c.request("DELETE", url, json={"reason": "грешка"}, headers=p2.hdr("acct-a", "k-c"))
        r = await c.request("DELETE", url, json={"reason": "грешка"}, headers=p2.hdr("acct-a", "k-c"))
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert await op.payment_approvals.count_documents({}) == 1
        assert (await op.finance_payments.find_one({"id": pid})).get("status") != "reversed"
        assert (await op.payment_allocations.find_one({"id": alloc})).get("status") != "cancelled"
        await p2._decide(c, appr["id"], "approve", "admin-a")
        r = await c.request("DELETE", url, json={"reason": "грешка", "approval_id": appr["id"]},
                            headers=p2.hdr("acct-a"))
        assert r.status_code == 200, r.text
        assert (await op.finance_payments.find_one({"id": pid}))["status"] == "reversed"
    p2.run(monkeypatch, p2backend, mode, scenario)


def test_a2_3_partial_advance_reversal_reports_agree_on_400(monkeypatch, p2backend):
    async def scenario(c, op):
        from app.services.subcontract_cost import subcontractor_cash_out
        from app.services.subcontractor_performance import ledger_paid
        from app.services.payment_state import active_payments
        from app.tenancy.data_access import TenantData
        adv = (await p2._advance(c, 1000)).json()
        await p2._deduct(c, p2.ACT1, 400)
        r = await p2._reverse_adv(c, adv["id"])
        assert r.status_code == 200, r.text
        tenant = TenantData(op, p2.ORG_A)
        ledger = 0.0
        for row in await op.finance_payments.find(
                active_payments({"account_id": adv["account_id"]}), {"_id": 0}).to_list(None):
            ledger += row["amount"] if row["direction"] == "Inflow" else -row["amount"]
        assert round(-ledger, 2) == 400.0                       # the one ledger: 400 out
        assert await subcontractor_cash_out(tenant, p2.ORG_A, "prj-1") == 400.0
        assert await ledger_paid(tenant, "sub-1", "prj-1") == 400.0
        # a full reversal of an ordinary payment still counts 0 in both reports
        sp = (await p2._pay(c, 300)).json()
        assert (await p2._reverse(c, sp["id"])).status_code == 200
        assert await subcontractor_cash_out(tenant, p2.ORG_A, "prj-1") == 400.0
        assert await ledger_paid(tenant, "sub-1", "prj-1") == 400.0
    p2.run(monkeypatch, p2backend, "off", scenario)


@pytest.fixture
def p2backend(request):
    from tests.test_r0_05_pay_run_selected_only import _real_refusal
    refusal = _real_refusal()
    if refusal:
        pytest.skip(refusal)
    return "real"
