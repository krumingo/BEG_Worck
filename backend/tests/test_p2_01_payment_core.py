"""
П2 step 1 (decision Р117) — the FLOW-006 routes write through the Payment Core
(``app/services/payment_core.py``) and every write records ONE canonical AuditEvent.

Plan: ``docs/architecture/P2_PAYMENT_CORE_MAP_2026-11-28.md`` §4–§5 (step 1).
Canon: CLAUDE.md §2.5, §7, §14; FLOW-006; FLOW-043 D-03, D-08; FLOW-040.

  1. each service call writes exactly one AuditEvent (action, entity, tenant, actor,
     FLOW-006, R1, the request's Idempotency-Key) and the chain stays valid;
  2. a forbidden role → 403, no row, no event, no key record;
  3. another tenant → 404 on tenant A's payment / account / invoice, nothing written;
  4. a repeated Idempotency-Key → one row, one event (replay, nothing written twice).

Same harness as PAY-01 (PERMISSION_SERVICE_MODE off / shadow / enforce, mongomock and,
when ``W0_03_REAL_MONGO_URL`` names a disposable LOCAL MongoDB, real MongoDB).

    PYTHONPATH=. pytest tests/test_p2_01_payment_core.py -q -p no:cacheprovider
"""
import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    BANK_A, BANK_B, CASH_A, ORG_A, ORG_B, backend, hdr, mode, pay, quick_pay, reverse, run, snap,
)

RECORDED, TRANSFER, ALLOCATED = "finance.payment.recorded", "finance.transfer.recorded", "finance.payment.allocated"
CANCELLED, REVERSED = "finance.allocation.cancelled", "finance.payment.reversed"


async def _events(op):
    return await op.audit_events.find({}, {"_id": 0}).sort("sequence", 1).to_list(None)


async def _new_events(op, before):
    seen = {e["event_id"] for e in before}
    return [e for e in await _events(op) if e["event_id"] not in seen]


def _check(ev, action, entity_id, key, *, actor="acct-a", tenant=ORG_A):
    assert ev["action"] == action, ev
    assert ev["entity_id"] == entity_id, ev
    assert ev["tenant_id"] == tenant and ev["actor_id"] == actor, ev
    assert ev["source_flow"] == "FLOW-006" and ev["retention_class"] == "R1", ev
    assert ev["result"] == "success" and ev["idempotency_key"] == key, ev


# body, expected (action, entity key in the response) per create endpoint
CREATES = {
    "payment": ("/api/finance/payments",
                {"direction": "Outflow", "amount": 12, "date": "2026-11-28", "method": "BankTransfer",
                 "account_id": BANK_A, "counterparty_name": "Доставчик"}, [(RECORDED, "id")]),
    "account_funding": ("/api/finance/account-funding", {"account_id": BANK_A, "amount": 13},
                        [(RECORDED, "id")]),
    "other_expense": ("/api/finance/other-expense",
                      {"project_id": "prj-1", "amount": 14, "method": "Cash"}, [(RECORDED, "id")]),
    "other_income": ("/api/finance/other-income",
                     {"project_id": "prj-1", "amount": 15, "method": "Cash"}, [(RECORDED, "id")]),
    "transfer": ("/api/finance/transfers",
                 {"from_account_id": BANK_A, "to_account_id": CASH_A, "amount": 16},
                 [(TRANSFER, "transfer_id")]),
    "invoice_quick_pay": ("/api/finance/invoices/inv-a1/payments",
                          {"amount": 17, "method": "BankTransfer", "account_id": BANK_A},
                          [(RECORDED, "payment_id"), (ALLOCATED, "payment_id")]),
}


# ═══════════════════════════════════════════════════════════════════ 1. one event per call
@pytest.mark.parametrize("endpoint", sorted(CREATES))
def test_01_each_create_records_exactly_one_event_per_service_call(monkeypatch, backend, mode, endpoint):
    async def scenario(c, op):
        url, body, expected = CREATES[endpoint]
        before = await _events(op)
        r = await c.post(url, json=body, headers=hdr("acct-a", "k-p2-" + endpoint))
        assert r.status_code == 201, r.text
        new = await _new_events(op, before)
        assert len(new) == len(expected), new
        for ev, (action, field) in zip(new, expected):
            _check(ev, action, r.json()[field], "k-p2-" + endpoint)
        if endpoint in ("other_expense", "other_income"):
            assert (new[0]["scope_type"], new[0]["scope_id"]) == ("project", "prj-1")
        from app.audit.store import verify_chain
        assert verify_chain(await _events(op)) == (True, None)
    run(monkeypatch, backend, mode, scenario)


def test_01b_allocate_records_one_event(monkeypatch, backend, mode):
    async def scenario(c, op):
        pid = await pay(c, 300.0)
        before = await _events(op)
        r = await c.post("/api/finance/payments/%s/allocate" % pid, headers=hdr("acct-a", "k-p2-al"),
                         json={"allocations": [{"invoice_id": "inv-a1", "amount": 10},
                                               {"invoice_id": "inv-a2", "amount": 20}]})
        assert r.status_code == 200, r.text
        new = await _new_events(op, before)
        assert len(new) == 1
        _check(new[0], ALLOCATED, pid, "k-p2-al")
        ids = sorted(a["id"] for a in r.json()["allocations"])
        assert sorted(a["id"] for a in new[0]["structured_diff"]["after"]["allocations"]) == ids
    run(monkeypatch, backend, mode, scenario)


def test_01c_reverse_and_cancel_record_one_event_each(monkeypatch, backend, mode):
    async def scenario(c, op):
        pid = await pay(c, 50.0)
        before = await _events(op)
        r = await reverse(c, pid, key="k-p2-rev")
        assert r.status_code == 200, r.text
        new = await _new_events(op, before)
        assert len(new) == 1
        _check(new[0], REVERSED, pid, "k-p2-rev")

        p1 = await quick_pay(c, "inv-a1", 30.0)
        before = await _events(op)
        r = await c.request("DELETE", "/api/finance/invoices/inv-a1/payments/" + p1["allocation_id"],
                            json={"reason": "грешка"}, headers=hdr("acct-a", "k-p2-cancel"))
        assert r.status_code == 200, r.text
        new = await _new_events(op, before)
        # the cancel, and — its payment has no active allocation left — the reversal
        assert [e["action"] for e in new] == [CANCELLED, REVERSED]
        _check(new[0], CANCELLED, p1["allocation_id"], "k-p2-cancel")
        _check(new[1], REVERSED, p1["payment_id"], "k-p2-cancel")
    run(monkeypatch, backend, mode, scenario)


def test_01d_transfer_and_ledger_rows_unchanged_in_shape(monkeypatch, backend, mode):
    """Same documents as before step 1: the two legs, their fields and links."""
    async def scenario(c, op):
        r = await c.post("/api/finance/transfers", headers=hdr("acct-a", "k-p2-tr"),
                         json={"from_account_id": BANK_A, "to_account_id": CASH_A, "amount": 25, "note": "n"})
        assert r.status_code == 201, r.text
        assert set(r.json()) == {"transfer_id", "amount", "from_account_id", "to_account_id"}
        legs = await op.finance_payments.find({"transfer_id": r.json()["transfer_id"]}, {"_id": 0}).to_list(None)
        assert sorted(l["direction"] for l in legs) == ["Inflow", "Outflow"]
        for leg in legs:
            assert set(leg) == {"id", "org_id", "direction", "amount", "currency", "date", "method",
                                "account_id", "counterparty_name", "reference", "note", "transfer_id",
                                "created_at", "updated_at"}
            assert leg["reference"] == leg["transfer_id"] and leg["method"] == "Transfer"
        ev = (await op.audit_events.find({"action": TRANSFER}, {"_id": 0}).to_list(None))[0]
        assert sorted(ev["structured_diff"]["after"]["payment_ids"]) == sorted(l["id"] for l in legs)
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 2. forbidden role
@pytest.mark.parametrize("who", ["viewer-a", "site-a", "tech-a"])
@pytest.mark.parametrize("endpoint", sorted(CREATES))
def test_02_forbidden_role_writes_nothing_and_no_event(monkeypatch, backend, mode, who, endpoint):
    async def scenario(c, op):
        url, body, _ = CREATES[endpoint]
        before = await snap(op)
        r = await c.post(url, json=body, headers=hdr(who))
        assert r.status_code == 403, r.text
        assert await snap(op) == before
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 3. other tenant
def test_03_other_tenant_is_denied(monkeypatch, backend, mode):
    async def scenario(c, op):
        pid = await pay(c, 40.0)
        before = await snap(op)
        idem_a = await op.audit_idempotency.find({"tenant_id": ORG_A}, {"_id": 0}).to_list(None)
        r = await c.post("/api/finance/account-funding", json={"account_id": BANK_A, "amount": 5},
                         headers=hdr("admin-b"))
        assert r.status_code == 404, r.text                        # A's account is not B's
        r = await c.post("/api/finance/transfers", headers=hdr("admin-b"),
                         json={"from_account_id": BANK_B, "to_account_id": BANK_A, "amount": 5})
        assert r.status_code == 404, r.text
        r = await c.post("/api/finance/payments/%s/allocate" % pid, headers=hdr("admin-b"),
                         json={"allocations": [{"invoice_id": "inv-a1", "amount": 5}]})
        assert r.status_code == 404, r.text
        r = await c.post("/api/finance/invoices/inv-a1/payments", headers=hdr("admin-b"),
                         json={"amount": 5, "method": "BankTransfer", "account_id": BANK_B})
        assert r.status_code == 404, r.text
        r = await reverse(c, pid, who="admin-b")
        assert r.status_code == 404, r.text
        after = await snap(op)
        # B's refused requests may leave only B's own failed idempotency records — never a
        # row or an event, and nothing in tenant A
        for coll in ("finance_payments", "payment_allocations", "invoices", "financial_accounts",
                     "audit_events", "audit_logs"):
            assert after[coll] == before[coll], coll
        assert await op.audit_idempotency.find({"tenant_id": ORG_A}, {"_id": 0}).to_list(None) == idem_a
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 4. same key → one row
@pytest.mark.parametrize("endpoint", sorted(CREATES))
def test_04_repeated_key_gives_one_row_and_one_event(monkeypatch, backend, mode, endpoint):
    async def scenario(c, op):
        url, body, expected = CREATES[endpoint]
        r1 = await c.post(url, json=body, headers=hdr("acct-a", "k-p2-same"))
        assert r1.status_code == 201, r1.text
        state = await snap(op)
        r2 = await c.post(url, json=body, headers=hdr("acct-a", "k-p2-same"))
        assert r2.status_code == 201 and r2.json() == r1.json()
        assert await snap(op) == state                              # nothing written twice
        rows = await op.finance_payments.count_documents({})
        assert rows == (2 if endpoint == "transfer" else 1)
        assert await op.audit_events.count_documents({"idempotency_key": "k-p2-same"}) == len(expected)
    run(monkeypatch, backend, mode, scenario)


def test_04b_interrupted_quick_pay_retry_records_each_event_once(monkeypatch, backend, mode):
    """D5 + D-08: a failure after both rows were written (the invoice recompute), then the
    same key again → one payment, one allocation, one event of each kind."""
    async def scenario(c, op):
        from app.routes import finance as r_finance
        real = r_finance.update_invoice_status
        calls = {"n": 0}

        async def flaky(tenant, invoice_id):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("simulated failure after the writes")
            return await real(tenant, invoice_id)
        monkeypatch.setattr(r_finance, "update_invoice_status", flaky)
        body = {"amount": 30, "method": "BankTransfer", "account_id": BANK_A}
        with pytest.raises(RuntimeError):
            await c.post("/api/finance/invoices/inv-a1/payments", json=body, headers=hdr("acct-a", "k-p2-qp"))
        r = await c.post("/api/finance/invoices/inv-a1/payments", json=body, headers=hdr("acct-a", "k-p2-qp"))
        assert r.status_code == 201, r.text
        assert await op.finance_payments.count_documents({}) == 1
        assert await op.payment_allocations.count_documents({}) == 1
        assert await op.audit_events.count_documents({"action": RECORDED}) == 1
        assert await op.audit_events.count_documents({"action": ALLOCATED}) == 1
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 5. static: the routes delegate
def test_05_finance_routes_call_the_payment_core():
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "app" / "routes" / "finance.py").read_text(encoding="utf-8")
    called = {n.func.attr for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Name) and n.func.value.id == "payment_core"}
    assert {"record_payment", "transfer", "allocate", "cancel_allocation", "reverse_payment",
            "repair_reversal", "payment_lock"} <= called
