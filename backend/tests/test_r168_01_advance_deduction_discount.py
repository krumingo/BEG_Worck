"""
Р168 — (A) a supplier's final invoice deducts the supplier's paid advance invoices;
(B) discounts on a line and on the whole invoice, both directions.

Canon (docs/ops/DECISIONS.md Р167 / Р168, Крум 06.12.2026):
  Р167(1) „Аванс — в двете посоки по един и същ ред … авансите се приспадат изрично →
          плаща се остатъкът“ — the FIX-INV-01 record (``advance_offsets``) and routes,
          extended to Received invoices; no second mechanism.
  CLAUDE.md §7 a cost is recognised once: project 01406 — advances 10 000 + 12 500, the
          protocol 37 969,67 deducting 22 500 → project cost 37 969,67, not 60 469,67.
  FLOW-006 a deduction is not a payment (no ``finance_payments`` row).
  FLOW-008 canonical AuditEvent; CLAUDE.md §2.9 a reversal row, never an edit / delete.
  Р29     Idempotency-Key required.
  Р167(2) discount per line and on the invoice (% or amount); VAT after both; the
          invoice discount spread over the lines by net value, the last line rounding;
          invoice 0000025355: 1 655,76 − 25 % → 1 241,82. Old invoices unchanged.

Harness: FIX-PNL-01 (finance router + P&L routers, PERMISSION_SERVICE_MODE off / shadow /
enforce) on mongomock and, with W0_03_REAL_MONGO_URL (a disposable LOCAL replica set), on
real MongoDB. Databases are dropped afterwards.

    W0_03_REAL_MONGO_URL=... PYTHONPATH=. pytest \\
        tests/test_r168_01_advance_deduction_discount.py -q --noconftest -p no:cacheprovider
"""
import random

import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    ORG_A, ORG_B, backend, hdr, mode,
)
from tests.test_fix_pnl_01_double_count import DAY, PRJ, _get, run

SUP_EIK = "131234567"
OTHER_EIK = "202345678"
EVENTS = ("finance.advance_offset.created", "finance.advance_offset.reversed")


# ─────────────────────────────────────────────────────────────── helpers
def _url(final):
    return f"/api/finance/invoices/{final}/advance-offsets"


async def _create(c, *, lines, direction="Received", kind="Invoice", is_advance=None,
                  eik=SUP_EIK, cp=None, vat=0, project=PRJ, currency="EUR", disc=None,
                  who="acct-a", no=None, send=True, expect=201):
    body = {"direction": direction, "kind": kind, "project_id": project,
            "invoice_no": no or "R168-" + str(random.randint(10**8, 10**9)),
            "counterparty_name": "Доставчик ООД", "counterparty_eik": eik,
            "issue_date": DAY, "due_date": "2099-12-31", "currency": currency,
            "vat_percent": vat, "lines": lines}
    if is_advance is not None:
        body["is_advance"] = is_advance
    if cp is not None:
        body["supplier_counterparty_id"] = cp
    body.update(disc or {})
    r = await c.post("/api/finance/invoices", headers=hdr(who), json=body)
    assert r.status_code == expect, r.text
    if expect != 201:
        return r
    inv = r.json()
    if send:
        s = await c.post(f"/api/finance/invoices/{inv['id']}/send", headers=hdr(who))
        assert s.status_code == 200, s.text
    return inv["id"]


def _line(value, desc="Работа", **kw):
    return {"description": desc, "unit": "pcs", "qty": 1, "unit_price": value, **kw}


async def _pay(c, inv, amount, who="acct-a"):
    r = await c.post(f"/api/finance/invoices/{inv}/payments", headers=hdr(who), json={
        "amount": amount, "method": "BankTransfer", "account_id": "acc-bank-a", "date": DAY})
    assert r.status_code == 201, r.text
    return r.json()


async def _deduct(c, final, advance, amount, who="acct-a", key=None):
    return await c.post(_url(final), headers=hdr(who, key),
                        json={"proforma_id": advance, "amount": amount})


async def _reverse(c, final, oid, who="acct-a", key=None, reason="грешно приспаднат"):
    return await c.post(f"{_url(final)}/{oid}/reverse", headers=hdr(who, key),
                        json={"reason": reason})


async def _inv(op, inv_id):
    return await op.invoices.find_one({"id": inv_id}, {"_id": 0})


async def _project_cost(c):
    """The project cost of the supplier invoices on every project view."""
    pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
    fin = await _get(c, f"/api/projects/{PRJ}/financial-results")
    net = await _get(c, f"/api/project-net-profit/{PRJ}")
    prof = await _get(c, f"/api/project-profit/{PRJ}")
    period = await _get(c, f"/api/profit-by-period/{PRJ}")
    month = [p for p in period["periods"] if p["period"] == DAY[:7]][0]
    from app.services.centralized_reports import build_centralized_reports
    central = (await build_centralized_reports(ORG_A, PRJ))["finance"]
    return {
        "pnl": round(pnl["expense"]["material_cost"], 2),
        "pnl_total": round(pnl["expense"]["total_expense"], 2),
        "financial_results": round(fin["operating"]["materials"], 2),
        "net_profit": round(net["costs"]["material"], 2),
        "project_profit": round(prof["expenses"]["material"], 2),
        "by_period": round(month["material"], 2),
        "centralized": round(central["total_materials"], 2),
    }


def _tenant(op):
    from app.tenancy.data_access import TenantData
    return TenantData.for_resolved_org(op, ORG_A)


async def _company_result(op, ids):
    """The company / dashboard figure (``received_line_allocations`` chokepoint)."""
    from app.services.invoice_allocation import received_result
    invs = await op.invoices.find({"id": {"$in": ids}}, {"_id": 0}).to_list(100)
    res = await received_result(_tenant(op), ORG_A, invs)
    return round(sum(res.values()), 2)


async def _job_01406(c, op):
    """Project 01406: the supplier's advance invoices 10 000 and 12 500 (paid), then the
    protocol 37 969,67 (VAT 0 to keep the figures of the example)."""
    adv1 = await _create(c, lines=[_line(10000.0, "Аванс 1")], is_advance=True)
    adv2 = await _create(c, lines=[_line(12500.0, "Аванс 2")], is_advance=True)
    await _pay(c, adv1, 10000.0)
    await _pay(c, adv2, 12500.0)
    final = await _create(c, lines=[_line(30000.0, "Протокол — СМР"),
                                    _line(7969.67, "Протокол — материали")])
    return adv1, adv2, final


# ═══════════════════════════════════════════ A1: the 01406 example — cost once
def test_a01_project_01406_cost_once_and_amount_due(monkeypatch, backend, mode):
    async def scenario(c, op):
        adv1, adv2, final = await _job_01406(c, op)
        before = await _project_cost(c)
        # without the deduction the advances AND the protocol are cost (the old figure)
        assert before["pnl"] == 60469.67, before
        assert await _company_result(op, [adv1, adv2, final]) == 60469.67

        lst = await _get(c, _url(final))
        assert lst["is_final_invoice"] and lst["direction"] == "Received"
        assert sorted((x["proforma_id"], x["available"]) for x in lst["candidates"]) == \
            sorted([(adv1, 10000.0), (adv2, 12500.0)])
        money = (await op.finance_payments.count_documents({}),
                 await op.payment_allocations.count_documents({}))
        r1 = await _deduct(c, final, adv1, 10000.0)
        assert r1.status_code == 201, r1.text
        r2 = await _deduct(c, final, adv2, 12500.0)
        assert r2.status_code == 201, r2.text
        off = r2.json()["offset"]
        assert off["direction"] == "Received" and off["status"] == "active"
        assert r2.json()["invoice"]["amount_due"] == 15469.67
        # not a payment (FLOW-006): no ledger row; the final's paid amount stays 0
        assert (await op.finance_payments.count_documents({}),
                await op.payment_allocations.count_documents({})) == money
        inv = await _inv(op, final)
        assert inv["paid_amount"] == 0 and inv["advance_offset_amount"] == 22500.0
        assert inv["remaining_amount"] == 15469.67 and inv["status"] == "PartiallyPaid"
        # the canonical AuditEvent (FLOW-008)
        ev = await op.audit_events.find({"tenant_id": ORG_A, "action": EVENTS[0]},
                                        {"_id": 0}).to_list(10)
        assert len(ev) == 2 and {e["source_flow"] for e in ev} == {"FLOW-008"}
        assert {e["structured_diff"]["direction"] for e in ev} == {"Received"}

        # project cost 37 969,67 on every project view and in the company figure
        after = await _project_cost(c)
        for view, value in after.items():
            if view != "pnl_total":
                assert value == 37969.67, (view, after)
        assert after["pnl_total"] == round(before["pnl_total"] - 22500.0, 2)
        assert await _company_result(op, [adv1, adv2, final]) == 37969.67
        # the advances are fully deducted: no candidate left; the rest is paid → Paid
        assert (await _get(c, _url(final)))["candidates"] == []
        await _pay(c, final, 15469.67)
        assert (await _inv(op, final))["status"] == "Paid"
        assert (await _project_cost(c))["pnl"] == 37969.67
    run(monkeypatch, backend, mode, scenario)


def test_a02_partial_deduction_keeps_the_rest_of_the_advance_as_cost(monkeypatch, backend, mode):
    """Half of a 10 000 advance deducted → 5 000 of it is still cost (paid, not yet
    covered by a final invoice); VAT on the advance is scaled the same way."""
    async def scenario(c, op):
        adv = await _create(c, lines=[_line(10000.0)], is_advance=True, vat=20)
        await _pay(c, adv, 12000.0)
        final = await _create(c, lines=[_line(20000.0)], vat=20)
        assert (await _deduct(c, final, adv, 6000.0)).status_code == 201
        cost = await _project_cost(c)
        assert cost["pnl"] == 25000.0, cost                 # 20 000 + 10 000 × (1 − 6/12)
        assert await _company_result(op, [adv, final]) == 25000.0
        # input VAT of the project: 4 000 (final) + 2 000 × (1 − 6/12) = 5 000
        from app.services.canonical_material_cost import project_input_vat
        assert round(await project_input_vat(_tenant(op), ORG_A, PRJ), 2) == 5000.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ A2: refusals
def test_a03_refusals(monkeypatch, backend, mode):
    async def scenario(c, op):
        adv1, adv2, final = await _job_01406(c, op)
        unpaid = await _create(c, lines=[_line(1000.0)], is_advance=True)
        other_sup = await _create(c, lines=[_line(1000.0)], is_advance=True, eik=OTHER_EIK)
        await _pay(c, other_sup, 1000.0)
        other_prj = await _create(c, lines=[_line(1000.0)], is_advance=True, project="prj-a")
        await _pay(c, other_prj, 1000.0)
        other_cur = await _create(c, lines=[_line(1000.0)], is_advance=True, currency="BGN")
        await _pay(c, other_cur, 1000.0)
        plain = await _create(c, lines=[_line(1000.0)])                    # not an advance
        await _pay(c, plain, 1000.0)
        issued_pf = await _create(c, lines=[_line(1000.0)], direction="Issued", kind="Proforma")
        await _pay(c, issued_pf, 1000.0)
        draft_final = await _create(c, lines=[_line(1000.0)], send=False)
        # supplier_counterparty_id decides when both have it (same ЕИК, other counterparty)
        cp_final = await _create(c, lines=[_line(5000.0)], cp="cp-1")
        cp_other = await _create(c, lines=[_line(1000.0)], is_advance=True, cp="cp-2")
        await _pay(c, cp_other, 1000.0)
        cp_same = await _create(c, lines=[_line(1000.0)], is_advance=True, cp="cp-1",
                                eik=OTHER_EIK)
        await _pay(c, cp_same, 1000.0)

        cases = [
            (final, adv1, 10000.01, 409, "ADVANCE_OFFSET_EXCEEDS_ADVANCE"),
            (final, unpaid, 10.0, 409, "ADVANCE_OFFSET_EXCEEDS_ADVANCE"),
            (final, other_sup, 10.0, 422, "ADVANCE_OFFSET_OTHER_SUPPLIER"),
            (final, other_prj, 10.0, 422, "ADVANCE_OFFSET_OTHER_PROJECT"),
            (final, other_cur, 10.0, 422, "ADVANCE_OFFSET_PROFORMA_INVALID"),
            (final, plain, 10.0, 422, "ADVANCE_OFFSET_PROFORMA_INVALID"),
            (final, issued_pf, 10.0, 422, "ADVANCE_OFFSET_PROFORMA_INVALID"),
            (adv1, adv2, 10.0, 422, "ADVANCE_OFFSET_NOT_A_FINAL_INVOICE"),   # an advance is not final
            (draft_final, adv1, 10.0, 409, "ADVANCE_OFFSET_FINAL_NOT_OPEN"),
            (cp_final, cp_other, 10.0, 422, "ADVANCE_OFFSET_OTHER_SUPPLIER"),
        ]
        for fin, adv, amount, status, code in cases:
            r = await _deduct(c, fin, adv, amount)
            assert r.status_code == status, (code, r.text)
            assert r.json()["detail"]["error_code"] == code, (code, r.text)
        assert await op.advance_offsets.count_documents({}) == 0
        for bad in (0, -5, "100", True):
            assert (await _deduct(c, final, adv1, bad)).status_code == 422, bad
        # the same counterparty id deducts even with another ЕИК
        assert (await _deduct(c, cp_final, cp_same, 1000.0)).status_code == 201
        # more than is due on the final invoice
        assert (await _deduct(c, final, adv1, 10000.0)).status_code == 201
        assert (await _deduct(c, final, adv2, 12500.0)).status_code == 201
        big = await _create(c, lines=[_line(20000.0)], is_advance=True)
        await _pay(c, big, 20000.0)
        r = await _deduct(c, final, big, 15469.68)
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXCEEDS_DUE"
        assert r.json()["detail"]["amount_due"] == 15469.67
        # the advance mark only on a supplier's Invoice
        r = await _create(c, lines=[_line(10.0)], direction="Issued", is_advance=True, expect=422)
        assert r.json()["detail"]["error_code"] == "ADVANCE_INVOICE_INVALID"
        r = await _create(c, lines=[_line(10.0)], kind="CreditNote", is_advance=True, expect=422)
        assert r.json()["detail"]["error_code"] == "ADVANCE_INVOICE_INVALID"
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ A3: guards until the deduction is reversed
def test_a04_guards_then_reversal_restores(monkeypatch, backend, mode):
    async def scenario(c, op):
        adv1, adv2, final = await _job_01406(c, op)
        r = await _deduct(c, final, adv1, 10000.0)
        assert r.status_code == 201
        oid = r.json()["offset"]["id"]
        # the money paid on the advance stays while it is deducted
        alloc = await op.payment_allocations.find_one({"invoice_id": adv1}, {"_id": 0})
        r = await c.request("DELETE", f"/api/finance/invoices/{adv1}/payments/{alloc['id']}",
                            json={"reason": "грешка"}, headers=hdr("acct-a"))
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS"
        # neither document is cancelled
        for inv in (final, adv1):
            r = await c.post(f"/api/finance/invoices/{inv}/cancel", headers=hdr("acct-a"))
            assert r.status_code in (400, 409), r.text
        r = await c.post(f"/api/finance/invoices/{final}/cancel", headers=hdr("acct-a"))
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS"
        # the supplier / the advance mark / the total are not edited
        for body in ({"counterparty_eik": OTHER_EIK}, {"supplier_counterparty_id": "cp-x"}):
            r = await c.put(f"/api/finance/invoices/{final}", headers=hdr("acct-a"), json=body)
            assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS", body
        # an advance paid in part (not "Paid", so editable at all) deducted in part
        adv3 = await _create(c, lines=[_line(5000.0, "Аванс 3")], is_advance=True)
        await _pay(c, adv3, 2000.0)
        assert (await _deduct(c, final, adv3, 1000.0)).status_code == 201
        r = await c.put(f"/api/finance/invoices/{adv3}", headers=hdr("acct-a"), json={"is_advance": False})
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS"
        for inv, lines in ((final, [_line(1000.0)]), (adv3, [_line(4000.0)])):
            r = await c.put(f"/api/finance/invoices/{inv}/lines", headers=hdr("acct-a"),
                            json={"lines": lines})
            assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_OFFSET_EXISTS"
        # a re-save with the same total passes (the editor saves the lines every time)
        r = await c.put(f"/api/finance/invoices/{adv3}/lines", headers=hdr("acct-a"),
                        json={"lines": [_line(5000.0, "Аванс 3 — описание")]})
        assert r.status_code == 200, r.text
        assert (await _inv(op, adv3))["is_advance"] is True
        oid3 = [o for o in (await _get(c, _url(final)))["offsets"] if o["proforma_id"] == adv3][0]["id"]
        assert (await _reverse(c, final, oid3)).status_code == 200
        assert (await _inv(op, final))["counterparty_eik"] == SUP_EIK

        # reversal: a reason and a key are required; a reversal row, the original kept
        assert (await c.post(f"{_url(final)}/{oid}/reverse", headers=hdr("acct-a", False),
                             json={"reason": "x"})).status_code == 428
        v = await _reverse(c, final, oid)
        assert v.status_code == 200, v.text
        assert v.json()["invoice"]["amount_due"] == 37969.67
        orig = await op.advance_offsets.find_one({"id": oid}, {"_id": 0})
        assert orig["status"] == "reversed" and orig["amount"] == 10000.0
        rev = await op.advance_offsets.find_one({"reverses_offset_id": oid}, {"_id": 0})
        assert rev["status"] == "reversal" and rev["direction"] == "Received"
        ev = await op.audit_events.find({"tenant_id": ORG_A, "action": EVENTS[1], "entity_id": oid},
                                        {"_id": 0}).to_list(10)
        assert len(ev) == 1 and ev[0]["source_flow"] == "FLOW-008"
        inv = await _inv(op, final)
        assert inv["status"] == "Sent" and inv["remaining_amount"] == 37969.67
        # the advances are cost again (paid, not deducted): 10 000 + 12 500 + 5 000 + 37 969,67
        assert (await _project_cost(c))["pnl"] == 65469.67
        # now the advance's payment may be cancelled
        r = await c.request("DELETE", f"/api/finance/invoices/{adv1}/payments/{alloc['id']}",
                            json={"reason": "грешка"}, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ A4: roles, key, tenant, Proforma
def test_a05_roles_key_tenant_and_received_proforma(monkeypatch, backend, mode):
    async def scenario(c, op):
        adv1, adv2, final = await _job_01406(c, op)
        for who in ("viewer-a", "site-a", "tech-a"):
            assert (await _deduct(c, final, adv1, 10.0, who=who)).status_code == 403, who
        r = await c.post(_url(final), headers=hdr("acct-a", False),
                         json={"proforma_id": adv1, "amount": 10.0})
        assert r.status_code == 428
        assert (await _deduct(c, final, adv1, 10.0, who="admin-b")).status_code == 404
        assert await op.advance_offsets.count_documents({}) == 0
        # the same key writes once
        r1 = await _deduct(c, final, adv1, 1500.0, key="r168-k1")
        r2 = await _deduct(c, final, adv1, 1500.0, key="r168-k1")
        assert r1.status_code == r2.status_code == 201 and r1.json() == r2.json()
        assert await op.advance_offsets.count_documents({}) == 1
        r3 = await _deduct(c, final, adv1, 1600.0, key="r168-k1")
        assert r3.status_code == 409 and r3.json()["detail"]["error_code"] == "IDEMPOTENCY_KEY_REUSED"
        # a supplier's PROFORMA is an advance document too (the FIX-INV-01 mirror)
        pf = await _create(c, lines=[_line(3000.0)], kind="Proforma")
        await _pay(c, pf, 3000.0)
        assert pf in [x["proforma_id"] for x in (await _get(c, _url(final)))["candidates"]]
        assert (await _deduct(c, final, pf, 3000.0)).status_code == 201
        lst = await _get(c, _url(pf))
        assert lst["is_advance_document"] and lst["advance"] == {
            "received": 3000.0, "offset": 3000.0, "available": 0.0}
        # Issued (FIX-INV-01) is untouched by the supplier's deductions: no revenue moves
        pnl = await _get(c, f"/api/projects/{PRJ}/pnl")
        assert pnl["revenue"]["advance_offset_gross"] == 0.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ B1: invoice 0000025355
@pytest.mark.parametrize("direction", ["Issued", "Received"])
def test_b01_invoice_discount_0000025355(monkeypatch, backend, mode, direction):
    async def scenario(c, op):
        lines = [_line(1000.0, "Плочки"), _line(455.76, "Лепило"), _line(200.0, "Фуга")]
        inv_id = await _create(c, lines=lines, direction=direction, vat=20,
                               disc={"discount_percent": 25}, send=False)
        inv = await _inv(op, inv_id)
        assert inv["subtotal_before_discount"] == 1655.76
        assert inv["subtotal_after_line_discounts"] == 1655.76
        assert inv["invoice_discount"] == 413.94
        assert inv["subtotal"] == 1241.82                       # the example
        assert inv["vat_amount"] == 248.36 and inv["total"] == 1490.18
        shares = [l["invoice_discount_share"] for l in inv["lines"]]
        assert round(sum(shares), 2) == 413.94                  # exact, the last line rounds
        assert shares[:2] == [250.0, 113.94]
        assert round(sum(l["line_total"] for l in inv["lines"]), 2) == 1241.82
        assert inv["remaining_amount"] == 1490.18
    run(monkeypatch, backend, mode, scenario)


def test_b02_line_and_invoice_discount_vat_after_both(monkeypatch, backend, mode):
    async def scenario(c, op):
        lines = [_line(100.0, qty=3, discount_percent=10),       # 300 − 30 = 270
                 _line(50.0, discount_amount=5),                 # 50 − 5 = 45
                 _line(85.0)]                                    # 85
        lines[0]["qty"] = 3
        inv_id = await _create(c, lines=lines, vat=20, disc={"discount_amount": 40}, send=False)
        inv = await _inv(op, inv_id)
        assert [l["line_net_amount"] for l in inv["lines"]] == [270.0, 45.0, 85.0]
        assert inv["lines_discount_total"] == 35.0 and inv["subtotal_after_line_discounts"] == 400.0
        assert [l["invoice_discount_share"] for l in inv["lines"]] == [27.0, 4.5, 8.5]
        assert inv["subtotal"] == 360.0 and inv["vat_amount"] == 72.0 and inv["total"] == 432.0
        # the project cost of a supplier invoice is its value after both discounts
        rid = await _create(c, lines=[dict(l) for l in lines], vat=20, disc={"discount_amount": 40})
        assert (await _project_cost(c))["pnl"] == 360.0
        assert await _company_result(op, [rid]) == 360.0
        # lines PUT: the invoice discount left out stays; 0 removes it (back to the old shape)
        r = await c.put(f"/api/finance/invoices/{inv_id}/lines", headers=hdr("acct-a"),
                        json={"lines": [_line(400.0)]})
        assert r.status_code == 200, r.text
        assert r.json()["discount_amount"] == 40 and r.json()["subtotal"] == 360.0
        r = await c.put(f"/api/finance/invoices/{inv_id}/lines", headers=hdr("acct-a"),
                        json={"lines": [_line(400.0)], "discount_amount": 0})
        assert r.status_code == 200, r.text
        doc = await _inv(op, inv_id)
        assert doc["subtotal"] == 400.0 and doc["total"] == 480.0
        for f in ("discount_amount", "invoice_discount", "subtotal_before_discount"):
            assert f not in doc, f
        # a VAT change keeps the discounts (recomputed after both)
        r = await c.put(f"/api/finance/invoices/{inv_id}/lines", headers=hdr("acct-a"),
                        json={"lines": [_line(400.0)], "discount_percent": 10})
        assert r.status_code == 200 and r.json()["subtotal"] == 360.0
        r = await c.put(f"/api/finance/invoices/{inv_id}", headers=hdr("acct-a"), json={"vat_percent": 9})
        assert r.status_code == 200, r.text
        doc = await _inv(op, inv_id)
        assert doc["subtotal"] == 360.0 and doc["vat_amount"] == 32.4 and doc["total"] == 392.4
    run(monkeypatch, backend, mode, scenario)


def test_b03_invalid_discounts_are_refused_nothing_written(monkeypatch, backend, mode):
    async def scenario(c, op):
        n = await op.invoices.count_documents({})
        bad = [
            ([_line(100.0, discount_percent=10, discount_amount=5)], {}, "INVOICE_DISCOUNT_PERCENT_AND_AMOUNT"),
            ([_line(100.0, discount_amount=100.01)], {}, "INVOICE_DISCOUNT_EXCEEDS_BASE"),
            ([_line(100.0, discount_percent=100.5)], {}, "INVOICE_DISCOUNT_EXCEEDS_BASE"),
            ([_line(100.0, discount_amount=-1)], {}, "INVOICE_DISCOUNT_INVALID"),
            ([_line(100.0)], {"discount_percent": 5, "discount_amount": 1}, "INVOICE_DISCOUNT_PERCENT_AND_AMOUNT"),
            ([_line(100.0, discount_amount=10)], {"discount_amount": 90.01}, "INVOICE_DISCOUNT_EXCEEDS_BASE"),
            ([_line(100.0)], {"discount_percent": -1}, "INVOICE_DISCOUNT_INVALID"),
        ]
        for lines, disc, code in bad:
            r = await _create(c, lines=lines, disc=disc, expect=422)
            assert r.json()["detail"]["error_code"] == code, (code, r.text)
        for disc in ({"discount_amount": "10"}, {"discount_percent": True}):
            await _create(c, lines=[_line(100.0)], disc=disc, expect=422)
        await _create(c, lines=[_line(100.0, discount_amount="5")], expect=422)
        # credit notes keep their own rules: no discount on them
        r = await _create(c, lines=[_line(100.0)], kind="CreditNote", disc={"discount_percent": 5},
                          expect=422)
        assert r.json()["detail"]["error_code"] == "INVOICE_DISCOUNT_ON_CREDIT_NOTE"
        assert await op.invoices.count_documents({}) == n
        # the same check on a lines edit: 422, the invoice unchanged
        inv_id = await _create(c, lines=[_line(100.0)], send=False)
        r = await c.put(f"/api/finance/invoices/{inv_id}/lines", headers=hdr("acct-a"),
                        json={"lines": [_line(100.0)], "discount_amount": 100.5})
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "INVOICE_DISCOUNT_EXCEEDS_BASE"
        assert (await _inv(op, inv_id))["subtotal"] == 100.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ B2: old invoices compute exactly as before
def _old_totals(invoice):
    """The formula of origin/main (compute_invoice_line + compute_invoice_totals)."""
    lines = []
    for l in invoice.get("lines", []):
        qty = l.get("qty", 1) or 1
        unit_price = l.get("unit_price", 0) or 0
        lines.append({**l, "line_total": round(qty * unit_price, 2)})
    subtotal = sum(l.get("line_total", 0) for l in lines)
    vat_percent = invoice.get("vat_percent", 0) or 0
    vat_amount = round(subtotal * vat_percent / 100, 2)
    return {"lines": lines, "subtotal": round(subtotal, 2), "vat_amount": vat_amount,
            "total": round(subtotal + vat_amount, 2)}


def test_b04_old_invoices_compute_exactly_as_before():
    from app.routes.finance import compute_invoice_line, compute_invoice_totals
    rnd = random.Random(168)
    for _ in range(500):
        lines = [{"description": "x", "qty": rnd.choice([0, 1, 2.5, 3, 7, 0.333]),
                  "unit_price": round(rnd.uniform(-50, 5000), rnd.choice([0, 2, 3]))}
                 for _ in range(rnd.randint(0, 8))]
        inv = {"vat_percent": rnd.choice([0, 9, 20, None]), "lines": [dict(l) for l in lines]}
        new = compute_invoice_totals({**inv, "lines": [compute_invoice_line(dict(l)) for l in lines]})
        old = _old_totals(inv)
        assert (new["subtotal"], new["vat_amount"], new["total"]) == \
            (old["subtotal"], old["vat_amount"], old["total"])
        assert [l["line_total"] for l in new["lines"]] == [l["line_total"] for l in old["lines"]]
        for f in ("subtotal_before_discount", "invoice_discount"):
            assert f not in new
    # a stored legacy invoice (line_total as stored, no discount fields): untouched
    legacy = {"vat_percent": 20, "lines": [{"qty": 2, "unit_price": 10, "line_total": 19.99}]}
    out = compute_invoice_totals(dict(legacy, lines=[dict(legacy["lines"][0])]))
    assert out["subtotal"] == 19.99 and out["total"] == 23.99


def test_b05_old_invoice_through_the_api_has_the_old_shape(monkeypatch, backend, mode):
    async def scenario(c, op):
        lines = [_line(123.45, qty=3), _line(0.1), _line(99.99)]
        lines[0]["qty"] = 3
        inv_id = await _create(c, lines=lines, direction="Issued", vat=20, send=False)
        doc = await _inv(op, inv_id)
        old = _old_totals({"vat_percent": 20, "lines": lines})
        assert (doc["subtotal"], doc["vat_amount"], doc["total"]) == \
            (old["subtotal"], old["vat_amount"], old["total"])
        for f in ("discount_percent", "discount_amount", "invoice_discount", "subtotal_before_discount"):
            assert f not in doc
        for l in doc["lines"]:
            assert set(l) & {"line_net_amount", "line_discount", "invoice_discount_share"} == set()
    run(monkeypatch, backend, mode, scenario)


def test_b07_pdf_of_a_discounted_and_of_an_old_invoice(monkeypatch, backend, mode):
    """The PDF prints the line discount and the before / after totals; an old invoice
    prints as before (the PDF builds in both cases)."""
    async def scenario(c, op):
        new = await _create(c, lines=[_line(1000.0, discount_percent=10), _line(655.76)],
                            direction="Issued", vat=20, disc={"discount_percent": 25})
        old = await _create(c, lines=[_line(1000.0)], direction="Issued", vat=20)
        for inv in (new, old):
            r = await c.get(f"/api/finance/invoices/{inv}/pdf", headers=hdr("acct-a"))
            assert r.status_code == 200, r.text
            assert r.content[:4] == b"%PDF"
    run(monkeypatch, backend, mode, scenario)


def test_b06_allocation_rounding_is_exact():
    from app.services.invoice_discount import allocate
    rnd = random.Random(25355)
    for _ in range(2000):
        weights = [round(rnd.uniform(0, 3000), 2) for _ in range(rnd.randint(1, 9))]
        amount = round(rnd.uniform(0, sum(weights)), 2)
        parts = allocate(amount, weights)
        assert round(sum(parts), 2) == amount
        assert all(p == 0 for p, w in zip(parts, weights) if w <= 0)
