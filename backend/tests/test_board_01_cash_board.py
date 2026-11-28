"""
BOARD-01 — the object cash board and the all-projects reconciliation (Р102, Р103, Р105,
Р106; approved mockup v3). Read-only projection over the ONE readers.

Fixture = the numbers of the approved mockup (OB-1 „Къща Бояна"):
  contract (accepted offer) 120 000;
  client invoices: 36 000 Paid (ledger 36 000), 12 000 PartiallyPaid (ledger 6 000),
    12 000 Sent (unpaid) → received 42 000;
  labor (labor_cost_reader lines, hourly 40 €/h): paid 9 600 / approved-unpaid 2 400 /
    reported (Submitted) 960, over the SMR rows of the mockup;
  materials (supplier invoice lines allocated to the object, Path B — the
    canonical_material_cost reader): delivered + paid 14 500, delivered + unpaid 5 500;
    ordered-not-delivered has no source → None ("няма данни");
  budgets: labor 30 000 (8 000 / 6 000 / 11 000 / 5 000), materials 40 000.
Expected: остава по договор 78 000, налични 17 900, има да се плаща 7 900, остава 10 000.

Same harness as the LAB-R96 tests (mongomock and, with ``W0_03_REAL_MONGO_URL``, a real
disposable MongoDB; one fresh database per test, dropped afterwards).

    PYTHONPATH=. pytest tests/test_board_01_cash_board.py -v --noconftest -p no:cacheprovider
"""
import asyncio
from datetime import date, timedelta

import pytest

from tests import test_lab_r96_rules as base
from tests.test_lab_r96_rules import backend

__all__ = ["backend"]

ORG = "ORG-BOARD01"
OTHER = "ORG-BOARD01-OTHER"
P, P2 = "prj-ob1", "prj-ob2"
WB = "w-board-hourly"
RATE = 40.0
RUN = "pr-board-1"
STAFF = {"admin": "Admin", "owner": "Owner", "acc": "Accountant", "sm": "SiteManager",
         "tech": "Technician", "viewer": "Viewer", "driver": "Driver",
         "wk": "Warehousekeeper"}
SMR = {"Мазилка": 8000, "Плочки": 6000, "Електро": 11000, "Боядисване": 5000}
LABOR = [  # (smr, state, amount) — the mockup's per-SMR table
    ("Мазилка", "paid", 4800), ("Мазилка", "approved", 1200), ("Мазилка", "reported", 480),
    ("Плочки", "paid", 2400), ("Плочки", "approved", 1200), ("Плочки", "reported", 480),
    ("Електро", "paid", 2400),
]


def headers(uid, org=ORG):
    from app.deps.auth import create_token
    return {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org,
                                                       "role": STAFF.get(uid, "Worker")})}


async def _labor(op, org, project, start=date(2026, 9, 1)):
    day = start
    n = 0
    for smr, state, amount in LABOR:
        left = amount / RATE
        while left > 0:
            h = min(8.0, left)
            left -= h
            n += 1
            doc = {"id": "%s-lab-%03d" % (org, n), "org_id": org, "worker_id": WB,
                   "worker_name": "Работник Б", "date": day.isoformat(), "project_id": project,
                   "smr_type": smr, "hours": h, "created_at": day.isoformat() + "T18:00:00",
                   "status": "SUBMITTED" if state == "reported" else "APPROVED",
                   "payroll_status": "paid" if state == "paid" else "none"}
            if state == "paid":
                doc["payroll_source"] = "pay_run:" + RUN
            await op.employee_daily_reports.insert_one(doc)
            day += timedelta(days=1)
    await op.pay_runs.insert_one({
        "id": RUN, "org_id": org, "number": "ВЕД-1", "status": "paid",
        "employee_rows": [{"employee_id": WB, "pay_type": "Hourly", "frozen_hourly_rate": RATE,
                           "paid_now_amount": 9600}]})


async def _invoice(op, org, iid, direction, total, status, project=None, lines=None, kind="Invoice"):
    doc = {"id": iid, "org_id": org, "direction": direction, "kind": kind, "status": status,
           "invoice_no": iid.upper(), "total": total, "subtotal": total, "vat_percent": 0,
           "vat_amount": 0, "counterparty_name": "Клиент" if direction == "Issued" else "Доставчик",
           "created_at": "2026-09-10T10:00:00", "issue_date": "2026-09-10"}
    if project:
        doc["project_id"] = project
    if lines is not None:
        doc["lines"] = lines
    await op.invoices.insert_one(doc)


async def _pay(op, org, pid, direction, amount, account, invoice=None, **extra):
    await op.finance_payments.insert_one(dict({
        "id": pid, "org_id": org, "direction": direction, "amount": amount, "currency": "EUR",
        "date": "2026-10-01", "method": "BankTransfer", "account_id": account,
        "counterparty_name": "X", "note": pid, "created_at": "2026-10-01T10:00:00"}, **extra))
    if invoice:
        await op.payment_allocations.insert_one({
            "id": "al-" + pid, "org_id": org, "payment_id": pid, "invoice_id": invoice,
            "amount_allocated": amount, "allocated_at": "2026-10-01T10:00:00"})


def _mline(lid, name, value, project):
    return {"id": lid, "description": name, "qty": 1, "unit_price": value, "line_total": value,
            "unit": "бр", "project_id": project}


async def seed_object(op, org, project, cash="acc-cash", bank="acc-bank"):
    """The mockup's OB-1 in tenant ``org``."""
    await op.offers.insert_one({"id": org + "-off", "org_id": org, "project_id": project,
                                "status": "Accepted", "offer_no": "OF-1", "subtotal": 120000,
                                "total": 120000})
    for smr, lb in SMR.items():
        await op.activity_budgets.insert_one({"id": "%s-ab-%s" % (org, smr), "org_id": org,
                                              "project_id": project, "type": smr, "subtype": "",
                                              "labor_budget": lb, "materials_budget": 10000})
    await _invoice(op, org, org + "-i1", "Issued", 36000, "Paid", project)
    await _invoice(op, org, org + "-i2", "Issued", 12000, "PartiallyPaid", project)
    await _invoice(op, org, org + "-i3", "Issued", 12000, "Sent", project)
    await _pay(op, org, org + "-pi1", "Inflow", 36000, bank, org + "-i1")
    await _pay(op, org, org + "-pi2", "Inflow", 6000, bank, org + "-i2")
    await _labor(op, org, project)
    await _pay(op, org, org + "-sal", "Outflow", 9600, cash, category="Заплата",
               reference=RUN, user_id=WB)
    await _invoice(op, org, org + "-m1", "Received", 14500, "Paid",
                   lines=[_mline(org + "-m1-l1", "Мазилка, торби", 14500, project)])
    await _invoice(op, org, org + "-m2", "Received", 5500, "Sent",
                   lines=[_mline(org + "-m2-l1", "Лепило за плочки", 5500, project)])
    await _pay(op, org, org + "-pm1", "Outflow", 14500, bank, org + "-m1")


async def seed(op):
    await op.organizations.insert_one({"id": ORG, "name": "BOARD 01"})
    await op.subscriptions.insert_one({"org_id": ORG, "plan_id": "enterprise", "status": "active"})
    for uid, role in STAFF.items():
        await op.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                   "email": uid + "@board01.example", "first_name": uid,
                                   "last_name": "Staff"})
    await op.employee_profiles.insert_one({"org_id": ORG, "user_id": WB, "pay_type": "Hourly",
                                           "hourly_rate": RATE})
    await op.projects.insert_many([
        {"id": P, "org_id": ORG, "name": "Къща Бояна", "code": "OB-1", "status": "Active"},
        {"id": P2, "org_id": ORG, "name": "Офис Лозенец", "code": "OB-2", "status": "Active"}])
    await op.project_team.insert_one({"id": "pt-sm", "org_id": ORG, "project_id": P,
                                      "user_id": "sm", "role_in_project": "SiteManager",
                                      "active": True})
    await op.financial_accounts.insert_many([
        {"id": "acc-cash", "org_id": ORG, "type": "Cash", "name": "Каса", "opening_balance": 0},
        {"id": "acc-bank", "org_id": ORG, "type": "Bank", "name": "Банка", "opening_balance": 3000}])
    await seed_object(op, ORG, P)
    # OB-2: one documentless project expense („Други", FLOW-006) → налични −1 000
    await _pay(op, ORG, "p2-other", "Outflow", 1000, "acc-cash", project_id=P2, category="Други")
    # outside every object: office rent (−500) — the difference with the register
    await _pay(op, ORG, "rent", "Outflow", 500, "acc-bank", category="Наем")
    # a reversed pair (PAY-01) — never money
    await _pay(op, ORG, "rev-orig", "Inflow", 999, "acc-bank", project_id=P, status="reversed")
    await _pay(op, ORG, "rev-rev", "Outflow", 999, "acc-bank", project_id=P, status="reversal",
               reverses_payment_id="rev-orig")


async def seed_other_tenant(op):
    """The SAME project id and shapes in another tenant, with its own money."""
    await op.organizations.insert_one({"id": OTHER, "name": "OTHER"})
    await op.users.insert_one({"id": "admin", "org_id": OTHER, "role": "Admin", "is_active": True,
                               "email": "admin@other.example"})
    await op.employee_profiles.insert_one({"org_id": OTHER, "user_id": WB, "pay_type": "Hourly",
                                           "hourly_rate": 99})
    await op.projects.insert_one({"id": P, "org_id": OTHER, "name": "Чужд", "code": "OB-1"})
    await op.financial_accounts.insert_one({"id": "acc-o", "org_id": OTHER, "type": "Bank",
                                            "name": "Банка", "opening_balance": 77777})
    await seed_object(op, OTHER, P, cash="acc-o", bank="acc-o")
    await _pay(op, OTHER, "o-extra", "Inflow", 55555, "acc-o", project_id=P, category="Други приход")


def run(monkeypatch, backend, scenario, other=False):
    import httpx
    monkeypatch.setattr(base, "ROUTERS", ("cash_board",))

    async def body():
        async with base._Db(backend) as op:
            await seed(op)
            if other:
                await seed_other_tenant(op)
            base._patch_db(monkeypatch, op)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=base._app()),
                                         base_url="http://board01") as c:
                return await scenario(c, op)
    return asyncio.run(body())


async def board(c, who="admin", project=P):
    r = await c.get("/api/projects/%s/cash-board" % project, headers=headers(who))
    assert r.status_code == 200, r.text
    return r.json()


def amounts(b):
    return {k: v["amount"] for k, v in b["flows"].items()}


MOCKUP = {
    "contract": 120000, "received": 42000, "contract_remaining": 78000,
    "paid_labor": 9600, "paid_materials": 14500, "paid_other": 0, "available": 17900,
    "due_labor": 2400, "due_materials": 5500, "due_other": 0, "due_total": 7900,
    "after_all": 10000, "upcoming_materials_ordered": None, "upcoming_labor_reported": 960,
    "forecast_to_completion": 50000,
}


# ═══════════════════════════════════════════════════════════════════ the board
def test_the_board_numbers_are_the_mockup(monkeypatch, backend):
    async def scenario(c, op):
        b = await board(c)
        assert amounts(b) == MOCKUP
        rec = b["flows"]["received"]
        assert rec["by_invoice"]["amount"] == 42000 and rec["advance"]["amount"] == 0
        assert sorted(s["id"] for s in rec["sources"]) == [ORG + "-pi1", ORG + "-pi2"]
        inv = b["client_invoices"]
        assert inv["issued_total"] == 60000
        assert inv["paid_full"]["amount"] == 36000
        assert (inv["partially_paid"]["amount"], inv["partially_paid"]["invoiced"]) == (6000, 12000)
        assert inv["waiting"]["amount"] == 12000
        assert inv["to_issue"]["amount"] == 60000
        lab = b["labor"]
        assert (lab["budget"]["amount"], lab["remaining"]["amount"]) == (30000, 17040)
        rows = {r["activity"]: (r["budget"], r["paid"], r["approved_unpaid"], r["reported"],
                                r["remaining"]) for r in lab["by_smr"]}
        assert rows == {"Мазилка": (8000, 4800, 1200, 480, 1520),
                        "Плочки": (6000, 2400, 1200, 480, 1920),
                        "Електро": (11000, 2400, 0, 0, 8600),
                        "Боядисване": (5000, 0, 0, 0, 5000)}
        # every labor figure drills down to its official lines
        assert round(sum(s["amount"] for s in lab["paid"]["sources"]), 2) == 9600
        assert all(s["type"] == "labor_line" and s["state"] == "paid"
                   for s in lab["paid"]["sources"])
        assert {s["state"] for s in lab["reported"]["sources"]} == {"reported"}
        mat = b["materials"]
        assert mat["budget"]["amount"] == 40000
        assert mat["delivered_total"]["amount"] == 20000
        assert mat["delivered_untraced"]["amount"] == 0
        assert mat["remaining"]["amount"] == 20000          # ordered: no data → not subtracted
        assert mat["ordered_not_delivered"]["amount"] is None
        assert [s["invoice_id"] for s in mat["delivered_paid"]["sources"]] == [ORG + "-m1"]
        assert [s["invoice_id"] for s in mat["delivered_unpaid"]["sources"]] == [ORG + "-m2"]
        assert b["read_only"] is True
    run(monkeypatch, backend, scenario)


def test_a_draft_or_cancelled_invoice_changes_nothing(monkeypatch, backend):
    async def scenario(c, op):
        before = await board(c)
        # client side: a Draft and a Cancelled issued invoice
        await _invoice(op, ORG, "i-draft", "Issued", 5000, "Draft", P)
        await _invoice(op, ORG, "i-canc", "Issued", 7000, "Cancelled", P)
        # supplier side (Р99): Draft / Cancelled invoice lines allocated to the object
        await _invoice(op, ORG, "m-draft", "Received", 3000, "Draft",
                       lines=[_mline("md-l1", "Чернова", 3000, P)])
        await _invoice(op, ORG, "m-canc", "Received", 2000, "Cancelled",
                       lines=[_mline("mc-l1", "Анулирана", 2000, P)])
        after = await board(c)
        assert amounts(after) == amounts(before) == MOCKUP
        assert after["client_invoices"]["issued_total"] == 60000
        assert {r["id"] for r in after["client_invoices"]["not_counted"]} == {"i-draft", "i-canc"}
        assert after["materials"]["delivered_total"]["amount"] == 20000
    run(monkeypatch, backend, scenario)


def test_a_partial_supplier_payment_splits_the_line(monkeypatch, backend):
    async def scenario(c, op):
        await _pay(op, ORG, "pm2-part", "Outflow", 2200, "acc-bank", ORG + "-m2")   # 40 % of 5 500
        b = await board(c)
        f = amounts(b)
        assert (f["paid_materials"], f["due_materials"]) == (16700, 3300)
        assert (f["available"], f["due_total"], f["after_all"]) == (15700, 5700, 10000)
    run(monkeypatch, backend, scenario)


def test_material_not_linked_to_an_invoice_is_shown_apart(monkeypatch, backend):
    async def scenario(c, op):
        # a lot accepted on the object from the company warehouse (canonical, Р17)
        await op.material_entries.insert_one({
            "id": "me_mv1", "org_id": ORG, "project_id": P, "movement_id": "mv1",
            "projection_source": "canonical_warehouse_service", "movement_kind": "accept",
            "item_id": "it-1", "material_name": "Гипс", "quantity": "10", "unit_value": "70",
            "total_value": "700", "movement_value": "700", "recorded_at": "2026-10-05T10:00:00+00:00",
            "direct_delivery": False})
        b = await board(c)
        m = b["materials"]
        assert m["delivered_total"]["amount"] == 20700
        assert m["delivered_untraced"]["amount"] == 700
        assert [s["id"] for s in m["delivered_untraced"]["sources"]] == ["me_mv1"]
        assert amounts(b) == MOCKUP                       # neither paid nor unpaid
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ all objects
def test_all_projects_totals_and_the_difference_with_the_register(monkeypatch, backend):
    async def scenario(c, op):
        r = await c.get("/api/cash-board/all-projects", headers=headers("acc"))
        assert r.status_code == 200, r.text
        d = r.json()
        rows = {x["code"]: (x["available"], x["due"], x["after_all"]) for x in d["projects"]}
        assert rows == {"OB-1": (17900, 7900, 10000), "OB-2": (-1000, 0, -1000)}
        assert d["totals"] == {"available": 16900, "due": 7900, "after_all": 9000}
        # Каса + Банка = 3 000 + 42 000 − 9 600 − 14 500 − 1 000 − 500 = 19 400
        assert d["cash"]["amount"] == 19400
        assert d["difference"]["amount"] == 2500
        br = d["difference_breakdown"]
        assert br["opening_balances"]["amount"] == 3000
        assert br["outside_projects"]["amount"] == -500
        assert [s["id"] for s in br["outside_projects"]["sources"]] == ["rent"]
        assert br["salary_vs_paid_labor"]["amount"] == 0
        assert br["supplier_payments_vs_paid_materials"]["amount"] == 0
        assert br["unexplained"]["amount"] == 0
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ isolation, rights
def test_another_tenant_never_reaches_the_board(monkeypatch, backend):
    async def scenario(c, op):
        b = await board(c)
        assert amounts(b) == MOCKUP
        r = await c.get("/api/cash-board/all-projects", headers=headers("admin"))
        d = r.json()
        assert d["cash"]["amount"] == 19400 and d["difference"]["amount"] == 2500
        # the other tenant's admin sees only its own object (its extra 55 555, its 77 777)
        r = await c.get("/api/projects/%s/cash-board" % P, headers=headers("admin", OTHER))
        assert r.status_code == 200, r.text
        assert r.json()["flows"]["received"]["amount"] == 42000 + 55555
        r = await c.get("/api/projects/%s/cash-board" % "prj-does-not-exist", headers=headers("admin"))
        assert r.status_code == 404
    run(monkeypatch, backend, scenario, other=True)


@pytest.mark.parametrize("who", ["sm", "tech", "viewer", "driver", "wk"])
def test_non_finance_roles_are_refused(monkeypatch, backend, who):
    async def scenario(c, op):
        r = await c.get("/api/projects/%s/cash-board" % P, headers=headers(who))
        assert r.status_code == 403, (who, r.status_code)
        r = await c.get("/api/cash-board/all-projects", headers=headers(who))
        assert r.status_code == 403, (who, r.status_code)
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("who", ["admin", "owner", "acc"])
def test_finance_roles_read_it(monkeypatch, backend, who):
    async def scenario(c, op):
        assert amounts(await board(c, who)) == MOCKUP
    run(monkeypatch, backend, scenario)


def test_the_board_writes_nothing(monkeypatch, backend):
    async def scenario(c, op):
        names = sorted(await op.list_collection_names())
        snap = {n: sorted(str(d) for d in await op[n].find({}, {"_id": 0}).to_list(None))
                for n in names}
        await board(c)
        await c.get("/api/cash-board/all-projects", headers=headers("admin"))
        assert sorted(await op.list_collection_names()) == names
        for n in names:
            assert sorted(str(d) for d in await op[n].find({}, {"_id": 0}).to_list(None)) == snap[n], n
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ BOARD-01b: ДДС
# Р105 / FIXES 16.11 „Въпросите на BOARD-01" т.1: „Налични" is the reconciliation with the
# register, so it is in money — paid to suppliers WITH VAT, received from the client WITH
# VAT (as moved through the ledger); „има да се плаща" in the same basis so that
# остава = налични − има да се плаща. The cost views stay WITHOUT VAT.
P3 = "prj-ob3-vat"


async def _vat_invoice(op, iid, direction, subtotal, status, project=None, lines=None,
                       vat_percent=20):
    vat = round(subtotal * vat_percent / 100, 2)
    doc = {"id": iid, "org_id": ORG, "direction": direction, "kind": "Invoice",
           "status": status, "invoice_no": iid.upper(), "subtotal": subtotal,
           "vat_percent": vat_percent, "vat_amount": vat, "total": subtotal + vat,
           "counterparty_name": "Клиент" if direction == "Issued" else "Доставчик",
           "created_at": "2026-09-10T10:00:00", "issue_date": "2026-09-10"}
    if project:
        doc["project_id"] = project
    if lines is not None:
        doc["lines"] = lines
    await op.invoices.insert_one(doc)


async def seed_vat_object(op):
    """OB-3: every invoice with 20 % VAT.
    client: A 10 000 + 2 000 Paid (12 000 in the ledger); B 5 000 + 1 000 PartiallyPaid
            (3 000 in the ledger); C 4 000 + 800 Cancelled → never counted;
    supplier: M1 1 000 + 200 Paid (1 200; an embedded line, the invoice's vat_percent);
              M2 2 000 + 400, 1 200 paid = 50 % (an ``invoice_lines`` document with its own
              vat_amount); M3 500 + 100 Cancelled → never counted."""
    await op.projects.insert_one({"id": P3, "org_id": ORG, "name": "Сграда ДДС", "code": "OB-3",
                                  "status": "Active"})
    await op.offers.insert_one({"id": "off-ob3", "org_id": ORG, "project_id": P3,
                                "status": "Accepted", "offer_no": "OF-3", "subtotal": 20000,
                                "total": 24000})
    await _vat_invoice(op, "v-ia", "Issued", 10000, "Paid", P3)
    await _vat_invoice(op, "v-ib", "Issued", 5000, "PartiallyPaid", P3)
    await _vat_invoice(op, "v-ic", "Issued", 4000, "Cancelled", P3)
    await _pay(op, ORG, "v-pa", "Inflow", 12000, "acc-bank", "v-ia")
    await _pay(op, ORG, "v-pb", "Inflow", 3000, "acc-bank", "v-ib")
    await _vat_invoice(op, "v-m1", "Received", 1000, "Paid",
                       lines=[_mline("v-m1-l1", "Цимент", 1000, P3)])
    await _vat_invoice(op, "v-m2", "Received", 2000, "PartiallyPaid")
    await op.invoice_lines.insert_one({
        "id": "v-m2-l1", "org_id": ORG, "invoice_id": "v-m2", "line_no": 1,
        "description": "Плочки", "unit": "бр", "qty": 10, "unit_price": 200,
        "line_total_ex_vat": 2000, "vat_percent": 20, "vat_amount": 400,
        "allocations": [{"type": "project", "ref_id": P3, "qty": 10}],
        "created_at": "2026-09-10T10:00:00"})
    await _vat_invoice(op, "v-m3", "Received", 500, "Cancelled",
                       lines=[_mline("v-m3-l1", "Анулирана", 500, P3)])
    await _pay(op, ORG, "v-pm1", "Outflow", 1200, "acc-bank", "v-m1")
    await _pay(op, ORG, "v-pm2", "Outflow", 1200, "acc-bank", "v-m2")   # 50 % of 2 400


VAT_FLOWS = {   # с ДДС (BOARD-01b); on 063698ab: paid_materials 2 000, available 13 000,
                # due_materials 1 000, due_total 1 000, after_all 12 000 (без ДДС)
    "received": 15000, "paid_labor": 0, "paid_materials": 2400, "paid_other": 0,
    "available": 12600, "due_labor": 0, "due_materials": 1200, "due_other": 0,
    "due_total": 1200, "after_all": 11400,
}


def test_board_01b_available_and_due_are_money_with_vat(monkeypatch, backend):
    async def scenario(c, op):
        await seed_vat_object(op)
        b = await board(c, project=P3)
        f = amounts(b)
        assert {k: f[k] for k in VAT_FLOWS} == VAT_FLOWS
        assert f["after_all"] == f["available"] - f["due_total"]
        assert b["money_basis"] == {"available": "with_vat", "due": "with_vat",
                                    "cost_views": "ex_vat"}
        # drill-down: the paid materials are exactly the ledger allocations on the invoices
        pm = b["flows"]["paid_materials"]["sources"]
        assert sorted((s["invoice_id"], s["amount"]) for s in pm) == [("v-m1", 1200),
                                                                      ("v-m2", 1200)]
        assert [(s["invoice_id"], s["amount"]) for s in b["flows"]["due_materials"]["sources"]] \
            == [("v-m2", 1200)]
        # the client side: ledger money; the cancelled invoice is listed, never summed
        inv = b["client_invoices"]
        assert inv["issued_total"] == 18000
        assert [r["id"] for r in inv["not_counted"]] == ["v-ic"]
        assert (inv["partially_paid"]["amount"], inv["partially_paid"]["invoiced"]) == (3000, 6000)
        # the cost view stays WITHOUT VAT (CLAUDE §7, P&L / budget unchanged)
        m = b["materials"]
        assert m["delivered_total"]["amount"] == 3000
        assert (m["delivered_paid"]["amount"], m["delivered_unpaid"]["amount"]) == (2000, 1000)
        assert m["cost_basis"] == "ex_vat"
        rows = {ln["invoice_id"]: (ln["value"], ln["paid"], ln["unpaid"], ln["vat_rate"],
                                   ln["value_with_vat"], ln["paid_with_vat"],
                                   ln["unpaid_with_vat"]) for ln in m["lines"]}
        assert rows == {"v-m1": (1000, 1000, 0, 0.2, 1200, 1200, 0),
                        "v-m2": (2000, 1000, 1000, 0.2, 2400, 1200, 1200)}
        # money − cost of the materials = the project's input VAT (5C-C26 Addendum B reader)
        from app.services.canonical_material_cost import project_input_vat
        from app.tenancy.data_access import TenantData
        import app.db as appdb
        vat = await project_input_vat(TenantData.for_resolved_org(appdb.db, ORG), ORG, P3)
        assert vat == 600 == (f["paid_materials"] + f["due_materials"]
                              - m["delivered_total"]["amount"])
        # the mockup object (0 % VAT) is unchanged
        assert amounts(await board(c)) == MOCKUP
    run(monkeypatch, backend, scenario)


def test_board_01b_cancelled_vat_invoices_and_a_partial_payment(monkeypatch, backend):
    async def scenario(c, op):
        await seed_vat_object(op)
        before = amounts(await board(c, project=P3))
        assert {k: before[k] for k in VAT_FLOWS} == VAT_FLOWS
        # a cancelled supplier invoice with 20 % VAT on the object and a draft one: nothing
        await _vat_invoice(op, "v-m4", "Received", 3000, "Cancelled",
                           lines=[_mline("v-m4-l1", "Анулирана 2", 3000, P3)])
        await _vat_invoice(op, "v-m5", "Received", 700, "Draft",
                           lines=[_mline("v-m5-l1", "Чернова", 700, P3)])
        assert amounts(await board(c, project=P3)) == before
        # a second partial payment on M2: 600 more (75 % of 2 400 paid)
        await _pay(op, ORG, "v-pm2b", "Outflow", 600, "acc-bank", "v-m2")
        f = amounts(await board(c, project=P3))
        assert (f["paid_materials"], f["due_materials"]) == (3000, 600)
        assert (f["available"], f["due_total"], f["after_all"]) == (12000, 600, 11400)
    run(monkeypatch, backend, scenario)


def test_board_01b_all_projects_supplier_money_matches_paid_materials(monkeypatch, backend):
    async def scenario(c, op):
        await seed_vat_object(op)
        r = await c.get("/api/cash-board/all-projects", headers=headers("acc"))
        assert r.status_code == 200, r.text
        d = r.json()
        rows = {x["code"]: (x["available"], x["due"], x["after_all"]) for x in d["projects"]}
        assert rows["OB-3"] == (12600, 1200, 11400)
        # Каса + Банка = 19 400 + 12 000 + 3 000 − 1 200 − 1 200 = 32 000
        assert d["cash"]["amount"] == 32000
        assert d["totals"]["available"] == 16900 + 12600
        assert d["difference"]["amount"] == 2500                # opening 3 000 − rent 500
        br = d["difference_breakdown"]
        # ledger supplier payments (с ДДС) = paid materials on the objects (с ДДС)
        assert br["supplier_payments_vs_paid_materials"]["amount"] == 0
        assert br["unexplained"]["amount"] == 0
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ BOARD-01c: договор с/без ДДС
# Р114: „Остава по договор" and „Прогнозни приходи: фактури за издаване" are TWO numbers —
# с ДДС (contract × (1 + VAT) − received money / − issued totals) and без ДДС (contract −
# received ÷ (1 + VAT) / − issued subtotals). The VAT rate: the offer's (and the invoice's).
P4 = "prj-ob4-contract-vat"


async def seed_contract_vat_object(op, offer=None):
    """OB-4 = the Р114 example: contract 20 000 € без ДДС (offer at 20 %, the shape the
    offers route stores), one client invoice 12 500 + 2 500 Paid, 15 000 in the ledger."""
    await op.projects.insert_one({"id": P4, "org_id": ORG, "name": "Договор ДДС", "code": "OB-4",
                                  "status": "Active"})
    await op.offers.insert_one(offer or {
        "id": "off-ob4", "org_id": ORG, "project_id": P4, "status": "Accepted",
        "offer_no": "OF-4", "subtotal": 20000, "vat_percent": 20, "vat_amount": 4000,
        "total": 24000})
    doc = {"id": "c-i1", "org_id": ORG, "direction": "Issued", "kind": "Invoice",
           "status": "Paid", "invoice_no": "C-I1", "subtotal": 12500, "vat_percent": 20,
           "vat_amount": 2500, "total": 15000, "project_id": P4,
           "counterparty_name": "Клиент", "created_at": "2026-09-10T10:00:00",
           "issue_date": "2026-09-10"}
    await op.invoices.insert_one(doc)
    await _pay(op, ORG, "c-p1", "Inflow", 15000, "acc-bank", "c-i1")


def two(fig):
    return (fig["with_vat"], fig["without_vat"])


def test_board_01c_contract_remaining_with_and_without_vat(monkeypatch, backend):
    async def scenario(c, op):
        await seed_contract_vat_object(op)
        b = await board(c, project=P4)
        f = b["flows"]
        assert f["contract"]["amount"] == 20000                 # the contract stays без ДДС
        assert f["contract"]["amount_with_vat"] == 24000
        assert f["received"]["amount"] == 15000                 # ledger money (FLOW-006)
        assert f["received"]["amount_without_vat"] == 12500
        # Р114 example: 9 000 € с ДДС and 7 500 € без ДДС
        assert two(f["contract_remaining"]) == (9000, 7500)
        assert f["contract_remaining"]["amount"] == 9000         # on 8eb1f274: 5 000 (mixed)
        inv = b["client_invoices"]
        assert two(inv["to_issue"]) == (9000, 7500)              # on 8eb1f274: 5 000 (mixed)
        assert inv["issued_total_without_vat"] == 12500
        # a second invoice issued, not yet paid: прогнозни приходи drop, остава does not
        await op.invoices.insert_one({
            "id": "c-i2", "org_id": ORG, "direction": "Issued", "kind": "Invoice",
            "status": "Sent", "invoice_no": "C-I2", "subtotal": 2500, "vat_percent": 20,
            "vat_amount": 500, "total": 3000, "project_id": P4, "issue_date": "2026-09-20"})
        b = await board(c, project=P4)
        assert two(b["flows"]["contract_remaining"]) == (9000, 7500)
        assert two(b["client_invoices"]["to_issue"]) == (6000, 5000)
        # a documentless receipt on the object: без ДДС by the contract's rate
        await _pay(op, ORG, "c-p-nodoc", "Inflow", 1200, "acc-bank", project_id=P4,
                   category="Приход")
        b = await board(c, project=P4)
        assert b["flows"]["received"]["amount"] == 16200
        assert two(b["flows"]["contract_remaining"]) == (7800, 6500)
        # the money flows of BOARD-01b are not touched
        assert b["flows"]["available"]["amount"] == 16200
    run(monkeypatch, backend, scenario)


def test_board_01c_zero_vat_both_numbers_are_equal(monkeypatch, backend):
    async def scenario(c, op):
        # the approved mockup OB-1 (0 %, no vat fields on the offer: total == subtotal)
        b = await board(c)
        assert amounts(b) == MOCKUP
        assert two(b["flows"]["contract_remaining"]) == (78000, 78000)
        assert two(b["client_invoices"]["to_issue"]) == (60000, 60000)
        assert b["flows"]["contract"]["amount_with_vat"] == 120000
        # a 0 % offer the way the offers route stores it (vat_percent 0, vat_amount 0)
        await seed_contract_vat_object(op, offer={
            "id": "off-ob4", "org_id": ORG, "project_id": P4, "status": "Accepted",
            "offer_no": "OF-4", "subtotal": 20000, "vat_percent": 0, "vat_amount": 0,
            "total": 20000})
        await op.invoices.update_one({"id": "c-i1"}, {"$set": {
            "subtotal": 15000, "vat_percent": 0, "vat_amount": 0, "total": 15000}})
        b = await board(c, project=P4)
        assert two(b["flows"]["contract_remaining"]) == (5000, 5000)
        assert b["flows"]["contract_remaining"]["amount"] == 5000
        assert two(b["client_invoices"]["to_issue"]) == (5000, 5000)
    run(monkeypatch, backend, scenario)


def test_board_01c_cancelled_client_invoice_is_not_issued(monkeypatch, backend):
    async def scenario(c, op):
        await seed_contract_vat_object(op)
        before = await board(c, project=P4)
        for iid, status in (("c-canc", "Cancelled"), ("c-draft", "Draft")):
            await op.invoices.insert_one({
                "id": iid, "org_id": ORG, "direction": "Issued", "kind": "Invoice",
                "status": status, "invoice_no": iid.upper(), "subtotal": 4000,
                "vat_percent": 20, "vat_amount": 800, "total": 4800, "project_id": P4,
                "issue_date": "2026-09-25"})
        after = await board(c, project=P4)
        inv = after["client_invoices"]
        assert two(inv["to_issue"]) == two(before["client_invoices"]["to_issue"]) == (9000, 7500)
        assert (inv["issued_total"], inv["issued_total_without_vat"]) == (15000, 12500)
        assert {r["id"] for r in inv["not_counted"]} == {"c-canc", "c-draft"}
        assert two(after["flows"]["contract_remaining"]) == (9000, 7500)
    run(monkeypatch, backend, scenario)


def test_board_01c_offer_without_vat_information_is_not_guessed(monkeypatch, backend):
    async def scenario(c, op):
        # a legacy offer: only ``subtotal`` — no vat_percent / vat_amount / total
        await seed_contract_vat_object(op, offer={
            "id": "off-ob4", "org_id": ORG, "project_id": P4, "status": "Accepted",
            "offer_no": "OF-4", "subtotal": 20000})
        b = await board(c, project=P4)
        f = b["flows"]
        assert f["contract"]["amount"] == 20000
        assert f["contract"]["amount_with_vat"] is None
        assert f["contract"]["vat_unknown"] == ["off-ob4"]
        # с ДДС: няма данни; без ДДС: the invoice carries its own 20 %
        assert two(f["contract_remaining"]) == (None, 7500)
        assert f["contract_remaining"]["amount"] is None
        assert f["contract_remaining"]["vat_unknown"] == ["off-ob4"]
        assert two(b["client_invoices"]["to_issue"]) == (None, 7500)
    run(monkeypatch, backend, scenario)
