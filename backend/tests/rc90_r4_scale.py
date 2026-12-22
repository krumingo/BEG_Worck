"""
RC90 fix-r4 (round 4) — a synthetic tenant of the size of the :8091 test data (22.12.2026:
119 objects, 5 539 reports, 2 292 invoices, 6 043 warehouse rows), for the speed of the
org-wide screens and for a ceiling on their database round trips.

Nothing here is real data: the names are "Обект R4-001", "Работник 01", the e-mails
``*@r4scale.example``. ``seed(op, n_projects=…)`` fills an empty database; ``count_calls``
wraps it so a test can count every Mongo call the code makes (find / find_one / aggregate /
count_documents / distinct …), whatever the backend (mongomock or a real local MongoDB).
"""
from __future__ import annotations

import random
from collections import Counter
from datetime import date, timedelta
from typing import Any, Dict, Optional

ORG = "ORG-R4SCALE"
ACCOUNTS = ("acc-r4-cash", "acc-r4-bank")
ACTIVITIES = ("Шпакловка", "Боядисване", "Плочки", "Гипсокартон", "Електро", "ВиК")
USERS = {"owner": "Owner", "admin": "Admin", "acc": "Accountant", "wh": "Warehousekeeper"}


def _day(rnd: random.Random) -> str:
    return (date(2026, 1, 5) + timedelta(days=rnd.randrange(0, 340))).isoformat()


async def seed(op, *, n_projects: int = 120, n_workers: int = 40, n_reports: int = 5500,
               n_received: int = 2000, n_issued: int = 100, n_items: int = 1700,
               n_moves: int = 6000, seed_value: int = 4, variety: bool = True) -> Dict[str, Any]:
    """Fill ``op`` with one tenant. Returns the ids the tests need."""
    rnd = random.Random(seed_value)
    await op.organizations.insert_one({"id": ORG, "name": "R4 SCALE", "workers_see_pay": False})
    await op.subscriptions.insert_one({"org_id": ORG, "plan_id": "enterprise", "status": "active"})
    await op.users.insert_many([
        {"id": uid, "org_id": ORG, "role": role, "is_active": True, "email": uid + "@r4scale.example",
         "first_name": uid, "last_name": "Staff"} for uid, role in USERS.items()])
    workers = ["r4-w%02d" % i for i in range(n_workers)]
    await op.users.insert_many([
        {"id": w, "org_id": ORG, "role": "Worker", "is_active": True, "email": w + "@r4scale.example",
         "first_name": "Работник", "last_name": w[-2:]} for w in workers])
    await op.employee_profiles.insert_many([
        dict({"org_id": ORG, "user_id": w}, **({"pay_type": "Hourly", "hourly_rate": 10 + i % 6}
             if i % 3 else {"pay_type": "Monthly", "monthly_salary": 2000 + 20 * i,
                            "working_days_per_month": 22, "standard_hours_per_day": 8}))
        for i, w in enumerate(workers)])
    await op.financial_accounts.insert_many([
        {"id": ACCOUNTS[0], "org_id": ORG, "type": "Cash", "name": "Каса", "opening_balance": 5000},
        {"id": ACCOUNTS[1], "org_id": ORG, "type": "Bank", "name": "Банка", "opening_balance": 20000}])

    statuses = ["Active"] * 8 + ["Completed", "Paused"]
    projects = ["r4-p%03d" % i for i in range(n_projects)]
    await op.projects.insert_many([
        {"id": p, "org_id": ORG, "code": "R4-%03d" % i, "name": "Обект R4-%03d" % i,
         "status": statuses[i % len(statuses)]} for i, p in enumerate(projects)])

    # the contract: one accepted offer per object (some with a second version and an extra)
    offers, budgets, acts = [], [], []
    for i, p in enumerate(projects):
        lines = [{"id": "%s-ol%d" % (p, k), "activity_name": ACTIVITIES[k], "qty": 50 + k,
                  "labor_unit_cost": 6, "material_unit_cost": 4, "line_total": (50 + k) * 14}
                 for k in range(4)]
        sub = sum(x["line_total"] for x in lines)
        offers.append({"id": p + "-of1", "org_id": ORG, "project_id": p, "offer_no": "OF-%03d" % i,
                       "version": 1, "status": "Accepted", "offer_type": "main", "subtotal": sub,
                       "vat_percent": 20, "total": round(sub * 1.2, 2), "lines": lines,
                       "accepted_at": "2026-02-01T10:00:00+00:00", "title": "Оферта"})
        if i % 2 == 0:
            budgets.extend({"id": "%s-ab%d" % (p, k), "org_id": ORG, "project_id": p,
                            "type": ACTIVITIES[k], "labor_budget": 300, "materials_budget": 200}
                           for k in range(3))
        if i % 3 == 0:
            acts.append({"id": p + "-act1", "org_id": ORG, "project_id": p, "status": "Accepted",
                         "act_number": "A-%03d" % i, "act_date": "2026-06-01", "subtotal": 900,
                         "total_amount": 1080})
    await op.offers.insert_many(offers)
    await op.activity_budgets.insert_many(budgets)
    if acts:
        await op.client_acts.insert_many(acts)

    # the reports (new flat format), approved and paid or not, some only submitted
    reports = []
    for n in range(n_reports):
        st = rnd.random()
        reports.append({
            "id": "r4-rep%05d" % n, "org_id": ORG, "worker_id": workers[n % n_workers],
            "worker_name": "Работник %02d" % (n % n_workers), "project_id": projects[rnd.randrange(n_projects)],
            "date": _day(rnd), "smr_type": ACTIVITIES[rnd.randrange(len(ACTIVITIES))], "hours": 8,
            "status": "APPROVED" if st < 0.85 else "SUBMITTED",
            "payroll_status": "paid" if st < 0.5 else "none", "approved_by": "owner"})
    await op.employee_daily_reports.insert_many(reports)

    # invoices: supplier (Received) with one line each, allocated to an object (some pending),
    # and to the client (Issued); one payment + allocation per invoice
    invoices, lines, pays, allocs = [], [], [], []
    for n in range(n_received + n_issued):
        issued = n >= n_received
        p = projects[rnd.randrange(n_projects)]
        sub = round(rnd.uniform(50, 3000), 2)
        iid = "r4-inv%05d" % n
        status = "Paid" if n % 3 else "Unpaid"
        invoices.append({
            "id": iid, "org_id": ORG, "invoice_no": "%s-%05d" % ("И" if issued else "Д", n),
            "direction": "Issued" if issued else "Received", "kind": "Invoice", "status": status,
            "project_id": p, "subtotal": sub, "vat_percent": 20, "vat_amount": round(sub * 0.2, 2),
            "total": round(sub * 1.2, 2), "issue_date": _day(rnd), "due_date": "2026-12-31",
            "counterparty_name": "Фирма %03d" % (n % 300), "created_at": "2026-03-01T10:00:00+00:00"})
        if not issued:
            alloc = [] if n % 10 == 0 else [{"type": "project", "ref_id": p, "qty": 10}]
            lines.append({"id": iid + "-l1", "org_id": ORG, "invoice_id": iid, "line_no": 1,
                          "description": "Материал %d" % (n % 400), "unit": "бр", "qty": 10,
                          "line_total_ex_vat": sub, "vat_amount": round(sub * 0.2, 2),
                          "vat_percent": 20, "allocations": alloc, "cost_category": "Material"})
        if status == "Paid":
            pid = "r4-pay%05d" % n
            pays.append({"id": pid, "org_id": ORG, "account_id": ACCOUNTS[n % 2],
                         "direction": "Inflow" if issued else "Outflow", "amount": round(sub * 1.2, 2),
                         "date": _day(rnd), "status": "active", "category": "Фактура",
                         "counterparty_name": "Фирма %03d" % (n % 300)})
            allocs.append({"id": pid + "-a", "org_id": ORG, "payment_id": pid, "invoice_id": iid,
                           "amount_allocated": round(sub * 1.2, 2), "status": "active"})
    # documentless cash ("Други") booked to objects
    for n in range(150):
        pays.append({"id": "r4-oth%04d" % n, "org_id": ORG, "account_id": ACCOUNTS[0],
                     "direction": "Outflow", "amount": 40, "date": _day(rnd), "status": "active",
                     "category": "Други", "project_id": projects[n % n_projects], "note": "Дребни"})
    await op.invoices.insert_many(invoices)
    await op.invoice_lines.insert_many(lines)
    await op.finance_payments.insert_many(pays)
    await op.payment_allocations.insert_many(allocs)

    # the warehouse: Master items, canonical free stock, canonical movements to the objects
    items = ["r4-it%04d" % i for i in range(n_items)]
    await op.md_item.insert_many([{"id": it, "tenant_id": ORG, "display_name": "Артикул %04d" % i}
                                  for i, it in enumerate(items)])
    await op.warehouses.insert_one({"id": "r4-wh-main", "org_id": ORG, "type": "main", "name": "Склад"})
    await op.warehouse_batches.insert_many([
        {"id": "r4-b%04d" % i, "org_id": ORG, "projection_source": "canonical_warehouse_service",
         "item_id": it, "unit": "бр", "remaining_quantity": str(1 + i % 12), "unit_value": "2.5",
         "location": {"location_type": "central_warehouse", "location_id": "r4-wh-main"},
         "state": "free"} for i, it in enumerate(items)])
    moves = []
    for n in range(n_moves):
        p = projects[rnd.randrange(n_projects)]
        act = ("accept_project_delivery", "consume_to_smr", "receive_from_supplier")[n % 3]
        dest = ({"location_type": "project", "location_id": p} if act != "consume_to_smr"
                else {"location_type": "smr", "location_id": p + "-smr"})
        src = ({"location_type": "project", "location_id": p} if act == "consume_to_smr"
               else {"location_type": "central_warehouse", "location_id": "r4-wh-main"})
        if act == "receive_from_supplier":
            dest = {"location_type": "central_warehouse", "location_id": "r4-wh-main"}
            src = {"location_type": "supplier", "location_id": "sup"}
        moves.append({"movement_id": "r4-mv%05d" % n, "org_id": ORG, "action": act,
                      "item_id": items[rnd.randrange(n_items)], "unit": "бр", "quantity": 2,
                      "project_id": p if act != "receive_from_supplier" else None,
                      "source": src, "destination": dest, "ledger_sequence": n,
                      "recorded_at": "%sT09:00:00+00:00" % _day(rnd), "unit_value": 2.5})
    await op.warehouse_transactions.insert_many(moves)
    if variety:
        await _variety(op, rnd, projects, workers, items)
    return {"projects": projects, "workers": workers}


async def _variety(op, rnd: random.Random, projects, workers, items) -> None:
    """The other kinds of records the object screens read — a few of each, on some of the
    objects, so the per-object and the company-wide reads are compared on all of them."""
    old = []
    for n in range(120):
        p, w = projects[n % len(projects)], workers[n % len(workers)]
        old.append({"id": "r4-old%04d" % n, "org_id": ORG, "employee_id": w, "report_date": _day(rnd),
                    "approval_status": "Approved" if n % 4 else "Submitted", "payroll_status": "none",
                    "day_entries": [{"id": "e1", "project_id": p, "work_description": "Шпакловка",
                                     "hours_worked": 4},
                                    {"id": "e2", "project_id": projects[(n + 1) % len(projects)],
                                     "work_description": "Плочки", "hours_worked": 3}]})
    await op.employee_daily_reports.insert_many(old)

    contracts, cpays, pkgs, spays, pend, reqs, legacy, planned = [], [], [], [], [], [], [], []
    for i, p in enumerate(projects):
        if i % 7 == 0:
            cid = p + "-cp"
            contracts.append({"id": cid, "org_id": ORG, "site_id": p, "worker_name": "Бригада %d" % i,
                              "status": "active", "tranches": [
                                  {"amount": 500, "due_date": "2026-05-01", "status": "pending"},
                                  {"amount": 300, "status": "paid", "paid_date": "2026-04-01"},
                                  {"amount": 400, "due_date": "2027-03-01", "status": "pending"}]})
            cpays.append({"id": cid + "-pay", "org_id": ORG, "account_id": ACCOUNTS[0], "direction": "Outflow",
                          "amount": 200, "date": "2026-05-02", "status": "active", "category": "Договор",
                          "contract_payment_id": cid, "tranche_index": 0})
        if i % 5 == 0:
            pkgs.append({"id": p + "-sp", "org_id": ORG, "project_id": p, "status": "active",
                         "package_no": "SP-%03d" % i, "title": "Покрив", "payable_total": 1500,
                         "contract_total": 1500})
            spays.append({"id": p + "-spay1", "org_id": ORG, "project_id": p, "status": "paid",
                          "amount": 700, "kind": "advance", "payment_no": "SPP-%03d" % i,
                          "payment_date": "2026-06-01"})
            spays.append({"id": p + "-spay2", "org_id": ORG, "project_id": p, "status": "reversed",
                          "amount": 300, "kept_amount": 100, "payment_no": "SPR-%03d" % i})
        if i % 6 == 0:
            pend.append({"id": p + "-pe", "org_id": ORG, "project_id": p, "status": "pending_approval",
                         "amount": 120, "description": "Разход", "created_at": "2026-07-01"})
        if i % 4 == 0:
            reqs.append({"id": p + "-mr", "org_id": ORG, "project_id": p, "status": "approved",
                         "created_at": "2026-07-02", "lines": [
                             {"id": "l1", "material_name": "Лепило", "qty_requested": 10, "qty_fulfilled": 3,
                              "unit": "бр", "stage": "ordered"}]})
        if i % 8 == 0:
            legacy.append({"id": p + "-leg", "org_id": ORG, "project_id": p, "type": "issue",
                           "lines": [{"total_price": 50, "material_name": "Материал 1"}],
                           "created_at": "2025-11-01T10:00:00+00:00"})
        planned.append({"id": p + "-pm", "org_id": ORG, "project_id": p, "status": "active",
                        "item_id": items[i % len(items)], "material_name": "Артикул %04d" % (i % len(items))})
    await op.contract_payments.insert_many(contracts)
    await op.finance_payments.insert_many(cpays)
    await op.subcontractor_packages.insert_many(pkgs)
    await op.subcontractor_payments.insert_many(spays)
    await op.pending_expenses.insert_many(pend)
    await op.material_requests.insert_many(reqs)
    await op.warehouse_transactions.insert_many(legacy)
    await op.planned_materials.insert_many(planned)

    # client advances: an issued proforma, its final invoice and the offset between them
    inv, offs, lines, moves = [], [], [], []
    for i, p in enumerate(projects[::9]):
        pf, fin = "r4-pf%03d" % i, "r4-fin%03d" % i
        inv.append({"id": pf, "org_id": ORG, "invoice_no": "ПФ-%03d" % i, "direction": "Issued",
                    "kind": "Proforma", "status": "Paid", "project_id": p, "subtotal": 500,
                    "vat_percent": 20, "total": 600, "issue_date": "2026-03-01"})
        inv.append({"id": fin, "org_id": ORG, "invoice_no": "Ф-%03d" % i, "direction": "Issued",
                    "kind": "Invoice", "status": "Unpaid", "project_id": p, "subtotal": 1000,
                    "vat_percent": 20, "total": 1200, "issue_date": "2026-04-01", "due_date": "2026-05-01"})
        offs.append({"id": "r4-off%03d" % i, "org_id": ORG, "proforma_id": pf, "final_invoice_id": fin,
                     "amount": 300, "status": "active"})
        # a supplier advance, partly deducted (Р168), and a finance-UI invoice with embedded lines
        sa = "r4-sadv%03d" % i
        inv.append({"id": sa, "org_id": ORG, "invoice_no": "СА-%03d" % i, "direction": "Received",
                    "kind": "Proforma", "status": "Paid", "project_id": p, "subtotal": 400,
                    "vat_percent": 20, "total": 480, "issue_date": "2026-03-05"})
        lines.append({"id": sa + "-l1", "org_id": ORG, "invoice_id": sa, "line_no": 1, "description": "Аванс",
                      "unit": "бр", "qty": 1, "line_total_ex_vat": 400, "vat_amount": 80,
                      "allocations": [{"type": "project", "ref_id": p, "qty": 1}], "cost_category": "Material"})
        offs.append({"id": "r4-soff%03d" % i, "org_id": ORG, "proforma_id": sa, "final_invoice_id": "r4-inv00001",
                     "amount": 240, "status": "active"})
        inv.append({"id": "r4-emb%03d" % i, "org_id": ORG, "invoice_no": "ЕМ-%03d" % i, "direction": "Received",
                    "status": "Unpaid", "project_id": p, "subtotal": 200, "vat_percent": 20, "total": 240,
                    "issue_date": "2026-05-05", "created_at": "2026-05-05T10:00:00+00:00",
                    "lines": [{"description": "Вграден ред", "qty": 5, "unit": "бр", "line_total_ex_vat": 200,
                               "project_id": p},
                              {"description": "Разделен ред", "qty": 4, "unit": "бр", "line_total_ex_vat": 80,
                               "allocations": [{"type": "project", "ref_id": p, "qty": 2},
                                               {"type": "project", "refId": projects[0], "qty": 2}]}]})
        # a line with the deprecated single allocation, and a site receipt of it (Р128) —
        # one into its own object, one into another object (5C-C26l conflict)
        dl = "r4-dep%03d-l1" % i
        inv.append({"id": "r4-dep%03d" % i, "org_id": ORG, "invoice_no": "ДП-%03d" % i, "direction": "Received",
                    "status": "Paid", "project_id": p, "subtotal": 90, "vat_percent": 20, "total": 108,
                    "issue_date": "2026-06-05"})
        lines.append({"id": dl, "org_id": ORG, "invoice_id": "r4-dep%03d" % i, "line_no": 1,
                      "description": "Стар ред", "unit": "бр", "qty": 3, "line_total_ex_vat": 90,
                      "vat_amount": 18, "allocation_type": "project", "allocation_ref_id": p})
        for k, (target, q) in enumerate(((p, 2), (projects[(i + 1) % len(projects)], 2), (p, 5))):
            moves.append({"movement_id": "r4-sr%03d-%d" % (i, k), "org_id": ORG, "tenant_id": ORG,
                          "action": "receive_from_supplier_to_project", "project_id": target,
                          "item_id": items[i], "unit": "бр", "quantity": q,
                          "invoice_line_id": dl if k < 2 else None, "ledger_sequence": 900000 + 3 * i + k,
                          "recorded_at": "2026-06-06T09:00:00+00:00", "unit_value": 0,
                          "source": {"location_type": "supplier", "location_id": "sup"},
                          "destination": {"location_type": "project", "location_id": target}})
    await op.invoices.insert_many(inv)
    await op.invoice_lines.insert_many(lines)
    await op.advance_offsets.insert_many(offs)
    await op.warehouse_transactions.insert_many(moves)


# ═══════════════════════════════════════════════════════════════════ counting
CALLS = ("find", "find_one", "aggregate", "count_documents", "distinct", "estimated_document_count",
         "find_one_and_update", "update_one", "update_many", "insert_one", "insert_many")


class _Coll:
    def __init__(self, coll, name, counter):
        self._c, self._n, self._k = coll, name, counter

    def __getattr__(self, attr):
        target = getattr(self._c, attr)
        if attr in CALLS and callable(target):
            def call(*a, **kw):
                self._k[(self._n, attr)] += 1
                return target(*a, **kw)
            return call
        return target


class CountingDb:
    """A database wrapper that counts every collection call (``counter[(coll, op)]``)."""

    def __init__(self, db, counter: Optional[Counter] = None):
        object.__setattr__(self, "_db", db)
        object.__setattr__(self, "counter", counter if counter is not None else Counter())

    def __getitem__(self, name):
        return _Coll(self._db[name], name, self.counter)

    def __getattr__(self, name):
        if name.startswith("_") or name in ("name", "client", "command", "list_collection_names",
                                            "get_collection", "create_collection", "drop_collection",
                                            "with_options", "codec_options", "read_preference",
                                            "write_concern", "read_concern"):
            return getattr(self._db, name)
        return _Coll(getattr(self._db, name), name, self.counter)

    def total(self) -> int:
        return sum(self.counter.values())
