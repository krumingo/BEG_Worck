"""
FIX-INV-01 — a final invoice offsets the PAID advance of a proforma („прихванат аванс“).

Rules:
  FLOW-008 §Аванси  „Авансът не е печалба. Той е получени пари, които се прихващат към
                    бъдещи актове/фактури.“ The project shows apart: получен аванс,
                    прихванат аванс, неприхванат остатък по аванса.
  Р86 / Р90         a proforma alone is not revenue; a paid advance on a proforma is revenue
                    once, when it is paid (FIX-PNL-02 ``received_revenue``).
  FLOW-006          one Payment ledger — the offset is not a payment (no payment / allocation
                    row is written).
  CLAUDE.md §2.9/§7 no edit / delete: an offset is undone by a reversal record.
  CLAUDE.md §14     office roles only (Admin / Owner / Accountant), tenant, validation,
                    Idempotency-Key, canonical AuditEvent, reversal path.

Harness: FIX-PNL-01 / FIX-PNL-02 (finance router + P&L routers, PERMISSION_SERVICE_MODE
off / shadow / enforce) on mongomock and, with W0_03_REAL_MONGO_URL (a disposable LOCAL
replica set), on real MongoDB. Databases are dropped afterwards.

    W0_03_REAL_MONGO_URL=... PYTHONPATH=. pytest \\
        tests/test_fix_inv_01_advance_offset.py -q --noconftest -p no:cacheprovider
"""
from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    ORG_A, ORG_B, backend, hdr, mode,
)
from tests.test_fix_pnl_01_double_count import PRJ, _get, run
from tests.test_fix_pnl_02_revenue_received import (
    BANK_B, _issued, _quick_pay, _revenue_by_month,
)

OFFSET_EVENTS = ("finance.advance_offset.created", "finance.advance_offset.reversed")


# ─────────────────────────────────────────────────────────────── helpers
def _url(final):
    return f"/api/finance/invoices/{final}/advance-offsets"


async def _offset(c, final, proforma, amount, who="acct-a", key=None):
    return await c.post(_url(final), headers=hdr(who, key),
                        json={"proforma_id": proforma, "amount": amount})


async def _reverse(c, final, offset_id, who="acct-a", key=None, reason="грешно прихванат"):
    body = {"reason": reason} if reason is not None else {}
    return await c.post(f"{_url(final)}/{offset_id}/reverse", headers=hdr(who, key), json=body)


async def _invoice(op, inv_id):
    return await op.invoices.find_one({"id": inv_id}, {"_id": 0})


async def _money_rows(op):
    """Rows of the Payment ledger (FLOW-006): an offset must never add one."""
    return (await op.finance_payments.count_documents({}),
            await op.payment_allocations.count_documents({}))


async def _events(op, action):
    return await op.audit_events.find({"tenant_id": ORG_A, "action": action},
                                      {"_id": 0}).to_list(100)


async def _advance_job(c, op):
    """Proforma 5 000 € + 20 % (6 000 €) issued 10.01, paid 6 000 € on 15.01; final invoice
    10 000 € + 20 % (12 000 €) issued 02.02 — same project, same client."""
    prof = await _issued(op, subtotal=5000.0, kind="Proforma", issue_date="2026-01-10")
    await _quick_pay(c, prof, 6000.0, "2026-01-15")
    final = await _issued(op, subtotal=10000.0, issue_date="2026-02-02")
    return prof, final


# ═══════════════════════════════════════════ the January / February / March example
def test_01_advance_offset_revenue_once_and_amount_due(monkeypatch, backend, mode):
    """Proforma 6 000 € paid in January, final 12 000 € in February offsetting it, the rest
    6 000 € paid in March → revenue January 5 000 + March 5 000 (без ДДС), still due 0,
    advance offset 6 000, remaining advance 0. 78de7751: no offset exists (404) and the final
    invoice still shows 6 000 € due after the March payment."""
    async def scenario(c, op):
        prof, final = await _advance_job(c, op)
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        # before any offset: the final invoice is due in full; the advance is received, not
        # offset — it does not lower another invoice (per invoice, not project-wide)
        assert pnl["revenue"]["awaiting_payment_gross"] == 12000.0      # was 6 000 (netted)
        assert pnl["revenue"]["advance_received_gross"] == 6000.0
        assert pnl["revenue"]["advance_offset_gross"] == 0.0
        assert pnl["revenue"]["advance_unoffset_gross"] == 6000.0

        # the picker: the paid proforma of the same project / client, 6 000 € available
        lst = await _get(c, _url(final))
        assert [(x["proforma_id"], x["available"]) for x in lst["candidates"]] == [(prof, 6000.0)]
        assert lst["invoice"]["amount_due"] == 12000.0

        money_before = await _money_rows(op)
        r = await _offset(c, final, prof, 6000.0)
        assert r.status_code == 201, r.text
        off = r.json()["offset"]
        assert off["status"] == "active" and off["amount"] == 6000.0
        assert off["final_invoice_id"] == final and off["proforma_id"] == prof
        assert r.json()["invoice"]["amount_due"] == 6000.0
        # not a payment: no ledger row, the final invoice's paid amount stays 0
        assert await _money_rows(op) == money_before
        inv = await _invoice(op, final)
        assert inv["paid_amount"] == 0 and inv["advance_offset_amount"] == 6000.0
        assert inv["remaining_amount"] == 6000.0 and inv["status"] == "PartiallyPaid"
        assert (await _invoice(op, prof))["paid_amount"] == 6000.0      # the proforma's money stays
        ev = await _events(op, "finance.advance_offset.created")
        assert len(ev) == 1 and ev[0]["entity_id"] == off["id"]
        assert ev[0]["source_flow"] == "FLOW-008" and ev[0]["actor_id"] == "acct-a"
        assert ev[0]["structured_diff"]["amount"] == 6000.0

        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["total_revenue"] == 5000.0                # the offset adds nothing
        assert pnl["revenue"]["awaiting_payment_gross"] == 6000.0
        assert pnl["revenue"]["advance_offset_gross"] == 6000.0
        assert pnl["revenue"]["advance_unoffset_gross"] == 0.0
        # the picker no longer offers the fully offset proforma
        assert (await _get(c, _url(final)))["candidates"] == []

        # the rest, 6 000 €, is paid in March; more than that is refused (only 6 000 € due)
        r = await c.post(f"/api/finance/invoices/{final}/payments", headers=hdr("acct-a"),
                         json={"amount": 6000.01 + 0.5, "method": "BankTransfer",
                               "account_id": "acc-bank-a", "date": "2026-03-12"})
        assert r.status_code == 400, r.text
        await _quick_pay(c, final, 6000.0, "2026-03-12")
        inv = await _invoice(op, final)
        assert inv["status"] == "Paid" and inv["remaining_amount"] == 0
        assert inv["paid_amount"] == 6000.0 and inv["advance_offset_amount"] == 6000.0

        period = await _get(c, f"/api/profit-by-period/{PRJ}")
        assert _revenue_by_month(period) == {"2026-01": 5000.0, "2026-02": 0.0, "2026-03": 5000.0}
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["total_revenue"] == 10000.0               # the job once
        assert pnl["revenue"]["invoiced_net"] == 10000.0
        assert pnl["revenue"]["awaiting_payment_gross"] == 0.0           # still due 0
        assert pnl["revenue"]["awaiting_payment_net"] == 0.0
        summ = await _get(c, f"/api/projects/{PRJ}/pnl/summary")
        assert (summ["advance_received"], summ["advance_offset"], summ["advance_unoffset"]) == \
            (6000.0, 6000.0, 0.0)
        assert summ["awaiting_payment_gross"] == 0.0
        fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
        assert fin["operating"]["earned_revenue"] == 10000.0
        assert fin["cash"]["cash_in"] == 12000.0                        # the money, с ДДС
        assert fin["cash"]["invoices"]["unpaid"] == 0.0
        cve = await _get(c, f"/api/cash-vs-earned/{PRJ}")
        assert cve["received_revenue"] == 10000.0
        # a paid invoice takes no further offset
        r = await _offset(c, final, prof, 1.0)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_FINAL_NOT_OPEN"
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ over-offset
def test_02_over_offset_is_refused(monkeypatch, backend, mode):
    """The offset cannot exceed the paid, not-yet-offset advance, nor what is due on the
    final invoice. An unpaid proforma has no advance. Nothing is written on a refusal."""
    async def scenario(c, op):
        prof, final = await _advance_job(c, op)
        unpaid = await _issued(op, subtotal=1000.0, kind="Proforma", issue_date="2026-01-11")
        r = await _offset(c, final, prof, 6000.01)
        assert r.status_code == 409, r.text
        d = r.json()["detail"]
        assert d["error_code"] == "ADVANCE_OFFSET_EXCEEDS_ADVANCE" and d["available"] == 6000.0
        r = await _offset(c, final, unpaid, 10.0)
        assert r.status_code == 409 and r.json()["detail"]["available"] == 0.0
        assert await op.advance_offsets.count_documents({}) == 0
        assert (await _invoice(op, final))["status"] == "Sent"
        # partial offsets add up to at most the advance
        assert (await _offset(c, final, prof, 4000.0)).status_code == 201
        r = await _offset(c, final, prof, 2500.0)
        assert r.status_code == 409 and r.json()["detail"]["available"] == 2000.0
        assert (await _offset(c, final, prof, 2000.0)).status_code == 201
        assert (await _invoice(op, final))["remaining_amount"] == 6000.0
        # more than is due on the final invoice is refused
        prof2 = await _issued(op, subtotal=10000.0, kind="Proforma", issue_date="2026-01-12")
        await _quick_pay(c, prof2, 12000.0, "2026-01-20")
        r = await _offset(c, final, prof2, 6000.5)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXCEEDS_DUE"
        assert r.json()["detail"]["amount_due"] == 6000.0
        for bad in (0, -5, "100", True):
            r = await _offset(c, final, prof2, bad)
            assert r.status_code == 422, (bad, r.text)
        assert await op.advance_offsets.count_documents({}) == 2
        # the money of an offset proforma stays: its payment cannot be taken away until the
        # offset is reversed (else the offset would exceed what was paid)
        alloc = await op.payment_allocations.find_one({"invoice_id": prof}, {"_id": 0})
        r = await c.request("DELETE", f"/api/finance/invoices/{prof}/payments/{alloc['id']}",
                            json={"reason": "грешка"}, headers=hdr("acct-a"))
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS"
        assert (await op.payment_allocations.find_one({"id": alloc["id"]}, {"_id": 0})).get("status") is None
        # neither the final invoice nor the proforma is cancelled while offset
        for inv in (final, prof):
            r = await c.post(f"/api/finance/invoices/{inv}/cancel", headers=hdr("acct-a"))
            assert r.status_code in (400, 409), r.text
        r = await c.post(f"/api/finance/invoices/{final}/cancel", headers=hdr("acct-a"))
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS"
        # the client / project of an offset invoice is not edited
        r = await c.put(f"/api/finance/invoices/{final}", headers=hdr("acct-a"),
                        json={"counterparty_name": "Друг клиент"})
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS"
        assert (await _invoice(op, final))["counterparty_name"] == "Клиент"
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ other client / other project / wrong document
def test_03_other_client_project_or_document_is_refused(monkeypatch, backend, mode):
    async def scenario(c, op):
        prof, final = await _advance_job(c, op)
        other_prj = await _issued(op, subtotal=5000.0, kind="Proforma", issue_date="2026-01-10",
                                  project="prj-other")
        await _quick_pay(c, other_prj, 6000.0, "2026-01-15")
        other_client = await _issued(op, subtotal=5000.0, kind="Proforma", issue_date="2026-01-10")
        await op.invoices.update_one({"id": other_client}, {"$set": {"counterparty_name": "Друг"}})
        await _quick_pay(c, other_client, 6000.0, "2026-01-15")
        draft = await _issued(op, subtotal=100.0, kind="Proforma", issue_date="2026-01-10")
        await op.invoices.update_one({"id": draft}, {"$set": {"status": "Draft"}})
        final_draft = await _issued(op, subtotal=100.0, issue_date="2026-02-02")
        await op.invoices.update_one({"id": final_draft}, {"$set": {"status": "Draft"}})
        cases = [
            (final, other_prj, 422, "ADVANCE_OFFSET_OTHER_PROJECT"),
            (final, other_client, 422, "ADVANCE_OFFSET_OTHER_CLIENT"),
            (final, draft, 422, "ADVANCE_OFFSET_PROFORMA_INVALID"),
            (final, final_draft, 422, "ADVANCE_OFFSET_PROFORMA_INVALID"),   # not a proforma
            (prof, prof, 422, "ADVANCE_OFFSET_NOT_A_FINAL_INVOICE"),        # a proforma is not final
            (final_draft, prof, 409, "ADVANCE_OFFSET_FINAL_NOT_OPEN"),
        ]
        for fin, pf, status, code in cases:
            r = await _offset(c, fin, pf, 100.0)
            assert r.status_code == status, (code, r.text)
            assert r.json()["detail"]["error_code"] == code, r.text
        r = await _offset(c, final, "no-such-proforma", 100.0)
        assert r.status_code == 404, r.text
        assert await op.advance_offsets.count_documents({}) == 0
        # the picker shows only the same project / client
        assert [x["proforma_id"] for x in (await _get(c, _url(final)))["candidates"]] == [prof]
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ forbidden roles / no key
def test_04_office_roles_only(monkeypatch, backend, mode):
    async def scenario(c, op):
        prof, final = await _advance_job(c, op)
        for who in ("viewer-a", "site-a", "tech-a"):
            r = await _offset(c, final, prof, 100.0, who=who)
            assert r.status_code == 403, (who, r.text)
            assert (await c.get(_url(final), headers=hdr(who))).status_code == 403
        r = await c.post(_url(final), headers=hdr("acct-a", False),
                         json={"proforma_id": prof, "amount": 100.0})
        assert r.status_code == 428, r.text
        assert await op.advance_offsets.count_documents({}) == 0
        assert await op.audit_events.count_documents({"action": {"$in": list(OFFSET_EVENTS)}}) == 0
        ids = []
        for who in ("owner-a", "admin-a", "acct-a"):
            r = await _offset(c, final, prof, 100.0, who=who)
            assert r.status_code == 201, (who, r.text)
            ids.append(r.json()["offset"]["id"])
        for who in ("viewer-a", "site-a", "tech-a"):
            r = await _reverse(c, final, ids[0], who=who)
            assert r.status_code == 403, (who, r.text)
        assert await op.advance_offsets.count_documents({"status": "active"}) == 3
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ other tenant
def test_05_other_tenant(monkeypatch, backend, mode):
    async def scenario(c, op):
        prof, final = await _advance_job(c, op)
        prof_b = await _issued(op, subtotal=5000.0, kind="Proforma", issue_date="2026-01-10", org=ORG_B)
        await _quick_pay(c, prof_b, 6000.0, "2026-01-15", who="admin-b", account=BANK_B)
        final_b = await _issued(op, subtotal=10000.0, issue_date="2026-02-02", org=ORG_B)
        # ORG_B cannot offset or read ORG_A's documents; ORG_A cannot use ORG_B's proforma
        assert (await _offset(c, final, prof, 100.0, who="admin-b")).status_code == 404
        assert (await c.get(_url(final), headers=hdr("admin-b"))).status_code == 404
        assert (await _offset(c, final, prof_b, 100.0)).status_code == 404
        assert (await _offset(c, final_b, prof, 100.0, who="admin-b")).status_code == 404
        assert await op.advance_offsets.count_documents({}) == 0
        # each tenant offsets its own; ORG_B cannot reverse ORG_A's offset
        r = await _offset(c, final, prof, 6000.0)
        assert r.status_code == 201
        rb = await _offset(c, final_b, prof_b, 6000.0, who="admin-b")
        assert rb.status_code == 201, rb.text
        assert (await _reverse(c, final, r.json()["offset"]["id"], who="admin-b")).status_code == 404
        assert (await op.advance_offsets.find_one({"id": r.json()["offset"]["id"]}))["status"] == "active"
        pnl_a = await _get(c, f"/api/projects/{PRJ}/pnl")
        pnl_b = await _get(c, f"/api/projects/{PRJ}/pnl", who="admin-b")
        assert pnl_a["revenue"]["advance_offset_gross"] == 6000.0
        assert pnl_b["revenue"]["advance_offset_gross"] == 6000.0
        assert pnl_a["revenue"]["awaiting_payment_gross"] == 6000.0
        assert pnl_b["revenue"]["awaiting_payment_gross"] == 6000.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ repeated key
def test_06_repeated_key_writes_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        prof, final = await _advance_job(c, op)
        r1 = await _offset(c, final, prof, 1500.0, key="inv01-k1")
        r2 = await _offset(c, final, prof, 1500.0, key="inv01-k1")
        assert r1.status_code == 201 and r2.status_code == 201, (r1.text, r2.text)
        assert r1.json() == r2.json()
        assert await op.advance_offsets.count_documents({}) == 1
        assert len(await _events(op, "finance.advance_offset.created")) == 1
        assert (await _invoice(op, final))["advance_offset_amount"] == 1500.0
        r3 = await _offset(c, final, prof, 1600.0, key="inv01-k1")
        assert r3.status_code == 409 and r3.json()["detail"]["error_code"] == "IDEMPOTENCY_KEY_REUSED"
        assert await op.advance_offsets.count_documents({}) == 1
        # the reversal: same key → the same answer once; a new key → already reversed
        oid = r1.json()["offset"]["id"]
        v1 = await _reverse(c, final, oid, key="inv01-rk")
        v2 = await _reverse(c, final, oid, key="inv01-rk")
        assert v1.status_code == 200 and v2.status_code == 200 and v1.json() == v2.json()
        v3 = await _reverse(c, final, oid)
        assert v3.status_code == 409 and v3.json()["detail"]["error_code"] == "ADVANCE_OFFSET_ALREADY_REVERSED"
        assert await op.advance_offsets.count_documents({"status": "reversal"}) == 1
        assert len(await _events(op, "finance.advance_offset.reversed")) == 1
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ reversal
def test_07_reversal_restores_the_amount_due(monkeypatch, backend, mode):
    """The offset is undone by a reversal record (nothing edited away, nothing deleted): the
    final invoice is due again; the advance is "неприхванат" again and can be offset again."""
    async def scenario(c, op):
        prof, final = await _advance_job(c, op)
        prof2 = await _issued(op, subtotal=10000.0, kind="Proforma", issue_date="2026-01-12")
        await _quick_pay(c, prof2, 12000.0, "2026-01-20")
        # a final invoice settled by the advance alone is Paid; reversed → Sent, 12 000 € due
        r = await _offset(c, final, prof2, 12000.0)
        assert r.status_code == 201, r.text
        inv = await _invoice(op, final)
        assert inv["status"] == "Paid" and inv["remaining_amount"] == 0 and inv["paid_amount"] == 0
        oid = r.json()["offset"]["id"]
        assert (await _reverse(c, final, oid, reason=None)).status_code == 400   # a reason is required
        assert (await c.post(f"{_url(final)}/{oid}/reverse", headers=hdr("acct-a", False),
                             json={"reason": "x"})).status_code == 428
        v = await _reverse(c, final, oid)
        assert v.status_code == 200, v.text
        assert v.json()["invoice"]["amount_due"] == 12000.0
        inv = await _invoice(op, final)
        assert inv["status"] == "Sent" and inv["remaining_amount"] == 12000.0
        assert inv["advance_offset_amount"] == 0
        orig = await op.advance_offsets.find_one({"id": oid}, {"_id": 0})
        assert orig["status"] == "reversed" and orig["amount"] == 12000.0      # kept
        assert orig["reversal_reason"] == "грешно прихванат" and orig["reversed_by"] == "acct-a"
        rev = await op.advance_offsets.find_one({"reverses_offset_id": oid}, {"_id": 0})
        assert rev["status"] == "reversal" and rev["id"] == orig["reversed_by_offset_id"]
        ev = await _events(op, "finance.advance_offset.reversed")
        assert len(ev) == 1 and ev[0]["entity_id"] == oid and ev[0]["source_flow"] == "FLOW-008"
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["advance_offset_gross"] == 0.0
        assert pnl["revenue"]["advance_unoffset_gross"] == 18000.0
        assert pnl["revenue"]["awaiting_payment_gross"] == 12000.0
        assert pnl["revenue"]["total_revenue"] == 15000.0                # the advances, paid
        # offset again (the other proforma) + pay, then reverse: the payment stays, due again
        r = await _offset(c, final, prof, 6000.0)
        assert r.status_code == 201
        await _quick_pay(c, final, 6000.0, "2026-03-12")
        assert (await _invoice(op, final))["status"] == "Paid"
        v = await _reverse(c, final, r.json()["offset"]["id"])
        assert v.status_code == 200, v.text
        inv = await _invoice(op, final)
        assert inv["status"] == "PartiallyPaid" and inv["remaining_amount"] == 6000.0
        assert inv["paid_amount"] == 6000.0
        hist = (await _get(c, _url(final)))["offsets"]
        assert sorted(o["status"] for o in hist) == ["reversal", "reversal", "reversed", "reversed"]
        # once the offset is reversed the proforma's payment may be cancelled (PAY-01 path)
        alloc = await op.payment_allocations.find_one({"invoice_id": prof}, {"_id": 0})
        r = await c.request("DELETE", f"/api/finance/invoices/{prof}/payments/{alloc['id']}",
                            json={"reason": "грешка"}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        # unknown / reversal row / other invoice's offset id → 404
        assert (await _reverse(c, final, "nope")).status_code == 404
        assert (await _reverse(c, final, rev["id"])).status_code == 404
        assert (await _reverse(c, prof, oid)).status_code == 404
    run(monkeypatch, backend, mode, scenario)
