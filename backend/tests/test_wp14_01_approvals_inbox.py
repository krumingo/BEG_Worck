"""
RC90 WP-14 — „Одобрения“: one inbox as a view over the existing queues (FLOW-034, Р118, Р182).

Plan: ``docs/ops/MASTER_PLAN_90.md`` block WP-14. Acceptance:
  * limit 1 000 → a payment of 1 500 waits → ANOTHER person approves → it passes once; the same
    person is refused; an advance of 2 000 goes the same way — both sent exactly as the inbox says;
  * a receipt, a report and a request are in the inbox and each leads to its own record;
  * a refusal without a reason is refused; another firm sees nothing foreign.

In-process FastAPI app, real JWTs, ``mongomock_motor`` always; with ``W0_03_REAL_MONGO_URL`` (a
disposable LOCAL replica set) again against it. Synthetic data only.

    PYTHONPATH=. pytest tests/test_wp14_01_approvals_inbox.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import importlib
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone

import pytest

ORG, ORG_B = "ORG-WP14", "ORG-WP14-B"
P, P2 = "prj-wp14-p", "prj-wp14-p2"
CASH = "acc-wp14-cash"
STAFF = {"owner": "Owner", "admin": "Admin", "acc": "Accountant", "sm": "SiteManager",
         "tech": "Technician", "worker": "Worker", "driver": "Driver", "keeper": "Warehousekeeper",
         "viewer": "Viewer"}
OFFICE, NO_INBOX = ("owner", "admin", "acc"), ("tech", "worker", "driver", "keeper", "viewer")
DB_PREFIX = "fixtest_wp14_"
NOW = datetime.now(timezone.utc)
FRESH, OLD = NOW.isoformat(), (NOW - timedelta(days=5)).isoformat()
TODAY = NOW.date().isoformat()


def _real_refusal():
    from tests.test_w0_03c_real_mongo import _refusal
    return _refusal()


@pytest.fixture(params=["mongomock", pytest.param("real", marks=pytest.mark.skipif(
    bool(_real_refusal()), reason=_real_refusal() or "ok"))])
def backend(request):
    return request.param


class _Db:
    def __init__(self, backend):
        self.backend, self.client, self.name = backend, None, DB_PREFIX + uuid.uuid4().hex[:10]

    async def __aenter__(self):
        if self.backend == "real":
            from motor.motor_asyncio import AsyncIOMotorClient
            from tests.test_w0_03c_real_mongo import REAL_URL
            self.client = AsyncIOMotorClient(REAL_URL, serverSelectionTimeoutMS=5000)
        else:
            from mongomock_motor import AsyncMongoMockClient
            self.client = AsyncMongoMockClient()
        return self.client[self.name]

    async def __aexit__(self, *exc):
        if self.backend == "real":
            assert self.name.startswith(DB_PREFIX)
            await self.client.drop_database(self.name)
            self.client.close()


async def seed(op):
    for org in (ORG, ORG_B):
        await op.organizations.insert_one({"id": org, "name": org})
        await op.subscriptions.insert_one({"org_id": org, "plan_id": "enterprise", "status": "active"})
        tail = "" if org == ORG else "-b"
        await op.financial_accounts.insert_one({
            "id": CASH + tail, "org_id": org, "name": "Каса", "type": "Cash", "account_type": "Cash",
            "currency": "EUR", "active": True, "opening_balance": 0})
    for uid, role in STAFF.items():
        await op.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                   "email": uid + "@wp14.example", "first_name": uid.title(), "last_name": "Тест"})
    await op.users.insert_one({"id": "b-owner", "org_id": ORG_B, "role": "Owner", "is_active": True,
                               "email": "b@wp14.example", "first_name": "B", "last_name": "Owner"})
    await op.employee_profiles.insert_one({"id": "pr-worker", "org_id": ORG, "user_id": "worker",
                                           "pay_type": "Hourly", "hourly_rate": 10.0})
    await op.projects.insert_many([
        {"id": P, "org_id": ORG, "name": "Обект P", "code": "P-1", "status": "Active"},
        {"id": P2, "org_id": ORG, "name": "Обект P2", "code": "P-2", "status": "Active"}])
    await op.project_team.insert_one({"id": "pt-sm", "org_id": ORG, "project_id": P, "user_id": "sm",
                                      "role_in_project": "SiteManager", "active": True})


def headers(uid, key=None):
    from app.deps.auth import create_token
    foreign = uid.startswith("b-")
    h = {"Authorization": "Bearer " + create_token({
        "user_id": uid, "org_id": ORG_B if foreign else ORG, "role": "Owner" if foreign else STAFF[uid]})}
    if key is not None:
        h["Idempotency-Key"] = key
    return h


ROUTERS = ("approvals_inbox", "payment_approvals", "finance", "hr", "receipts", "daily_reports", "labor_reports",
           "deliveries", "procurement", "labor_quantities", "assets_intake_pending", "audit_view")


def run(monkeypatch, backend, scenario):
    import httpx
    from fastapi import FastAPI
    from app.master_data.deps import ENV_MODE
    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    mods = [importlib.import_module("app.routes." + r) for r in ROUTERS]

    async def body():
        async with _Db(backend) as op:
            await seed(op)
            import app.db as appdb
            monkeypatch.setattr(appdb, "db", op)
            for mname, mod in list(sys.modules.items()):
                if mod is None or not (mname == "app" or mname.startswith("app.")):
                    continue
                cur = getattr(mod, "db", None)
                if cur is not None and "Database" in type(cur).__name__:
                    monkeypatch.setattr(mod, "db", op)
            app = FastAPI()
            for m in mods:
                app.include_router(m.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://wp14") as c:
                return await scenario(c, op)
    return asyncio.run(body())


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text)
    return r.json()


def code_of(r):
    detail = r.json()["detail"]
    return detail.get("error_code") if isinstance(detail, dict) else detail


async def inbox(c, who, tab="mine", **params):
    return ok(await c.get("/api/approvals", headers=headers(who), params={"tab": tab, **params}))


async def one(c, who, tab, kind):
    rows = [r for r in (await inbox(c, who, tab))["items"] if r["kind"] == kind]
    assert len(rows) == 1, rows
    return rows[0]


async def send(c, who, call, key=None, **extra):
    """What the screen does: the method, path, body (+ reason) and key the inbox gave."""
    return await c.request(call["method"], "/api" + call["path"], json={**call["body"], **extra},
                           headers=headers(who, call.get("idempotency_key") or key or uuid.uuid4().hex))


async def set_limit(c, limit, who="owner", reason="контрол над плащанията"):
    return await c.put("/api/settings/payment-approval-limit", json={"limit": limit, "reason": reason},
                       headers=headers(who, uuid.uuid4().hex))


def payment(amount=1500):
    return {"direction": "Outflow", "amount": amount, "date": TODAY, "method": "Cash", "account_id": CASH,
            "counterparty_name": "Доставчик Тест"}


async def ask_payment(c, who="acc", amount=1500):
    return await c.post("/api/finance/payments", json=payment(amount), headers=headers(who, uuid.uuid4().hex))


def report(rid, project=P, worker="worker", status="Submitted", hours=8, at=FRESH, org=ORG, **kw):
    return {"id": rid, "org_id": org, "worker_id": worker, "worker_name": "Работник Тест", "date": TODAY,
            "project_id": project, "smr_type": "Мазилка", "hours": hours, "status": status, "submitted_by": worker,
            "created_at": at, "submitted_at": at, "payroll_status": "none", **kw}


def request_doc(rid, project=P, org=ORG, by="tech"):
    return {"id": rid, "org_id": org, "flow": "wp05", "request_number": "З-" + rid, "project_id": project,
            "status": "wait", "created_by": by, "requested_by": by, "created_at": FRESH, "revision": 1,
            "lines": [{"id": "ln-" + rid, "material_name": "Лепило", "qty_requested": 10, "unit": "торба",
                       "stage": "pick"}]}


def receipt_doc(rid, buyer="tech", org=ORG):
    return {"id": rid, "org_id": org, "flow": "receipt", "status": "submitted", "buyer_user_id": buyer,
            "supplier_name": "Магазин Тест", "paid_with": "own", "submitted_at": FRESH, "created_at": FRESH,
            "totals": {"subtotal": 100, "vat_amount": 20, "total": 120}, "lines": [
                {"id": "l1", "description": "Кофа", "qty": 1, "unit_price": 100, "vat_percent": 20}]}


def intake_doc(aid, org=ORG, by="tech"):
    return {"id": aid, "org_id": org, "status": "pending", "location_type": "warehouse", "location_id": None,
            "suggestion": {"name": "Къртач", "estimated_price_eur": 300}, "submitted_by": by,
            "submitted_by_name": "Техник", "submitted_at": FRESH, "photo_b64": "AAAA"}


# ═══════════════════════════════════════════════════════ 1. a payment above the limit, end to end
def test_01_payment_over_the_limit_waits_another_person_approves_and_it_passes_once(monkeypatch, backend):
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        assert ok(await ask_payment(c), 202)["approval_required"]
        assert await op.finance_payments.count_documents({}) == 0

        # the requester sees it, as waiting for somebody else — and only may withdraw it
        assert (await inbox(c, "acc"))["items"] == []
        own = await one(c, "acc", "all", "payment")
        assert (own["can_approve"], own["withdraw"], own["blocked"]["code"]) == (False, True, "SAME_PERSON")
        r = await send(c, "acc", own["approve"])
        assert r.status_code == 409 and code_of(r) == "APPROVAL_SAME_PERSON"

        row = await one(c, "owner", "mine", "payment")
        assert (row["amount"], row["title"], row["requested_by_name"]) == (1500, "Доставчик Тест", "Acc Тест")
        ok(await send(c, "owner", row["approve"]))
        # FLOW-034 „Одобрено ≠ Изпълнено“: no money moved; it is in the third tab
        assert await op.finance_payments.count_documents({}) == 0
        assert (await inbox(c, "owner"))["counts"] == {"mine": 0, "all": 0, "approved": 1}
        done = await one(c, "acc", "approved", "payment")
        first, second = await send(c, "acc", done["execute"]), await send(c, "acc", done["execute"])
        assert ok(first, 201)["id"] == ok(second, 201)["id"]             # the double click
        # another person presses it a moment later: the approval is spent
        assert (await send(c, "admin", done["execute"])).status_code in (201, 409)
        rows = await op.finance_payments.find({}, {"_id": 0}).to_list(None)
        assert [(p["amount"], p["direction"]) for p in rows] == [(1500, "Outflow")]
        assert (await op.payment_approvals.find_one({"id": done["source_id"]}))["status"] == "used"
        assert (await inbox(c, "acc", "approved"))["items"] == []
    run(monkeypatch, backend, scenario)


def test_02_an_advance_of_2000_goes_the_same_way(monkeypatch, backend):
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        body = {"user_id": "worker", "type": "Advance", "amount": 2000, "account_id": CASH}
        ok(await c.post("/api/advances", json=body, headers=headers("admin", "adv-1")), 202)
        row = await one(c, "acc", "mine", "payment")
        assert (row["action"], row["title"]) == ("hr.advance.create", "Worker Тест")
        ok(await send(c, "acc", row["approve"]))
        assert await op.advances.count_documents({}) == 0
        call = (await one(c, "admin", "approved", "payment"))["execute"]
        a, b = await asyncio.gather(send(c, "admin", call), send(c, "admin", call))
        assert 201 in (a.status_code, b.status_code) or 200 in (a.status_code, b.status_code), (a.text, b.text)
        ok(await send(c, "admin", call), 201)
        assert await op.advances.count_documents({}) == 1
        assert await op.finance_payments.count_documents({}) == 1
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("action,request_,subject,method,path,body", [
    ("finance.contract_tranche_payment.create", {"contract_payment_id": "cp", "idx": 0, "account_id": "a"}, {},
     "POST", "/contract-payments/cp/pay-tranche", {"idx": 0, "account_id": "a"}),
    ("finance.subcontractor_payment.create", {"package_id": "k", "amount": 5}, {},
     "POST", "/subcontractor-payments", {"package_id": "k", "amount": 5}),
    ("finance.subcontractor_advance.create", {"package_id": "k", "amount": 5}, {},
     "POST", "/subcontractor-packages/k/advances", {"amount": 5}),
    ("finance.subcontractor_payment_reversal.execute", {"subcontractor_payment_id": "s", "reason": "r"}, {},
     "POST", "/subcontractor-payments/s/reversal", {"reason": "r"}),
    ("finance.subcontractor_advance_reversal.execute", {"subcontractor_payment_id": "s", "reason": "r"},
     {"package_id": "k"}, "POST", "/subcontractor-packages/k/advances/s/reversal", {"reason": "r"}),
    ("finance.other_expense.create", {"body": {"amount": 5}}, {}, "POST", "/finance/other-expense", {"amount": 5}),
    ("finance.invoice_payment.create", {"invoice_id": "i", "body": {"amount": 5}}, {},
     "POST", "/finance/invoices/i/payments", {"amount": 5}),
    ("finance.allocation.cancel", {"payment_id": "p", "reason": "r"}, {"invoice_id": "i", "allocation_id": "al"},
     "DELETE", "/finance/invoices/i/payments/al", {"reason": "r"}),
    ("finance.payment.reverse", {"payment_id": "p", "reason": "r"}, {}, "DELETE", "/finance/payments/p", {"reason": "r"}),
    ("accountable.reimburse.create", {"account_id": "a", "body": {"amount": 5}}, {},
     "POST", "/accountable/accounts/a/reimburse", {"amount": 5}),
    ("pay_run.mark_paid", {"pay_run_id": "r", "version": 1, "rows": [["w", 5.0, "a"]]}, {},
     "POST", "/pay-runs/r/mark-paid", {"accounts": {"w": "a"}}),
])
def test_03_every_action_over_the_limit_is_sent_to_its_own_real_route(action, request_, subject, method, path, body):
    import re
    from app.routes import approvals_inbox as box
    from server import app
    call = box._execution({"id": "AP", "action": action, "request": request_, "subject": subject})
    assert (call["method"], call["path"], call["body"]) == (method, path, {**body, "approval_id": "AP"})
    assert call["idempotency_key"] == "approved-AP"
    hits = [r for r in app.routes if method in (getattr(r, "methods", None) or ())
            and re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", r.path), "/api" + path)]
    assert hits, "no such route: %s %s" % (method, path)


def test_04_no_action_over_the_limit_is_unknown_to_the_inbox():
    """A new action in the Payment Core gate without its way back would stay „approved“ for ever."""
    import pathlib
    import re
    from app.routes import approvals_inbox as box
    routes = pathlib.Path(box.__file__).parent
    asked = set(re.findall(r'approval_checkpoint\(\s*ctx, action="([^"]+)"', "\n".join(
        f.read_text(encoding="utf-8") for f in routes.glob("*.py"))))
    from app.routes import hr, subcontractors as sub
    from app.services import salary_payout
    asked |= {hr.ADVANCE_CREATE_ACTION, hr.TRANCHE_PAYMENT_ACTION, sub.PAYMENT_ACTION, sub.ADVANCE_ACTION,
              sub.PAYMENT_REVERSE_ACTION, sub.ADVANCE_REVERSE_ACTION, salary_payout.PAYOUT_ACTION,
              "finance.payment.reverse", "finance.allocation.cancel"}
    assert len(asked) == 13
    assert [a for a in asked if box._execution({"id": "x", "action": a, "request": {}, "subject": {}}) is None] == []


def test_05_a_reversal_over_the_limit_waits_and_then_reverses_once(monkeypatch, backend):
    async def scenario(c, op):
        paid = ok(await ask_payment(c), 201)                              # no limit yet
        ok(await set_limit(c, 1000))
        r = await c.request("DELETE", "/api/finance/payments/" + paid["id"], json={"reason": "грешка"},
                            headers=headers("acc", "rev-1"))
        assert r.json().get("approval_required"), r.text
        row = await one(c, "owner", "mine", "reversal")
        assert (row["amount"], row["details"]["reason"]) == (1500, "грешка")
        ok(await send(c, "owner", row["approve"]))
        call = (await one(c, "acc", "approved", "reversal"))["execute"]
        ok(await send(c, "acc", call))
        ok(await send(c, "acc", call))
        assert await op.finance_payments.count_documents({"status": "reversal"}) == 1
        assert (await op.finance_payments.find_one({"id": paid["id"]}))["status"] == "reversed"
    run(monkeypatch, backend, scenario)


def test_06_refusal_without_a_reason_is_refused_in_every_queue(monkeypatch, backend):
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        ok(await ask_payment(c, "acc"), 202)
        await op.employee_daily_reports.insert_many([report("rep-1"), report("rep-late", status="LatePending")])
        await op.material_requests.insert_one(request_doc("req-1"))
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        await op.asset_intake_pending.insert_one(intake_doc("ast-1"))
        await op.employee_profiles.update_one({"user_id": "worker"}, {"$set": {"rate_history": [{
            "id": "rc-1", "status": "pending", "requested_by": "acc", "requested_at": FRESH,
            "before": {"hourly_rate": 10.0}, "after": {"hourly_rate": 12.0}}]}})
        rows = (await inbox(c, "owner"))["items"]
        kinds = {r["kind"] for r in rows}
        assert kinds == {"payment", "report", "late_report", "material_request", "receipt", "asset_intake", "rate"}
        for row in rows:
            assert row["can_reject"], row
            for reason in ({}, {"reason": "   "}):
                r = await send(c, "owner", row["reject"], **reason)
                assert r.status_code in (400, 422), (row["kind"], r.status_code, r.text)
        assert len((await inbox(c, "owner"))["items"]) == len(rows)       # nothing was decided
        for row in rows:
            assert (await send(c, "owner", row["reject"], reason="не е наше")).status_code == 200, row["kind"]
        assert (await inbox(c, "owner", "all"))["items"] == []
        ast = await op.asset_intake_pending.find_one({"id": "ast-1"})
        assert (ast["status"], ast["reject_reason"]) == ("rejected", "не е наше")
        assert await op.finance_payments.count_documents({}) == 0
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 2. what the inbox shows, and to whom
def test_07_receipt_report_and_request_are_there_and_lead_to_their_records(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_daily_reports.insert_one(report("rep-1", at=OLD))
        await op.material_requests.insert_one(request_doc("req-1"))
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        data = await inbox(c, "owner")
        by = {r["kind"]: r for r in data["items"]}
        assert by["receipt"]["link"] == "/finance/receipts?id=rcp-1" and by["receipt"]["amount"] == 120
        assert by["report"]["link"] == "/all-reports?worker_id=worker&project_id=%s&report_status=SUBMITTED" % P
        assert by["material_request"]["link"] == "/requests?tab=wait&id=req-1"
        # the request is approved with source / driver / items: in its own screen, never blindly here
        assert (by["material_request"]["approve_in_source"], by["material_request"]["can_approve"]) == (True, False)
        assert by["report"]["project_name"] == "Обект P" and by["report"]["details"]["hours"] == 8
        # overdue first (three days, FLOW-034), then the oldest
        assert data["items"][0]["kind"] == "report" and by["report"]["overdue"] and not by["receipt"]["overdue"]
        only = await inbox(c, "owner", kind="receipt")
        assert [r["kind"] for r in only["items"]] == ["receipt"] and only["kinds"] == data["kinds"]
        assert (await c.get("/api/approvals/count", headers=headers("owner"))).json() == {"count": 3, "approved": 0}
        ok(await send(c, "owner", by["report"]["approve"]))
        assert (await op.employee_daily_reports.find_one({"id": "rep-1"}))["status"] == "APPROVED"
        for bad in ({"tab": "nope"}, {"kind": "nope"}):
            assert (await c.get("/api/approvals", headers=headers("owner"), params=bad)).status_code == 422
    run(monkeypatch, backend, scenario)


def test_08_the_site_manager_sees_only_his_projects_and_no_money(monkeypatch, backend):
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        ok(await ask_payment(c), 202)
        await op.employee_daily_reports.insert_many([
            report("rep-1", rate=31.77, labor_cost=254.16), report("rep-2", P2), report("late", status="LatePending"),
            {"id": "old", "org_id": ORG, "employee_id": "worker", "report_date": TODAY, "approval_status": "SUBMITTED",
             "day_entries": [{"project_id": P, "hours_worked": 4}, {"project_id": P2, "hours_worked": 4}]}])
        await op.material_requests.insert_many([request_doc("req-1"), request_doc("req-2", P2)])
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        await op.asset_intake_pending.insert_one(intake_doc("ast-1"))
        await op.labor_quantity_approvals.insert_many([
            {"id": q, "org_id": ORG, "report_id": "rep-" + q[-1], "worker_id": "worker", "project_id": pid,
             "date": TODAY, "smr_type": "Мазилка", "entered_quantity": 40, "unit": "м2", "entered_by": "tech",
             "entered_at": FRESH, "status": "pending", "piece_rate": 7.5} for q, pid in (("q-1", P), ("q-2", P2))])
        mine, all_ = await inbox(c, "sm"), await inbox(c, "sm", "all")
        assert {r["source_id"] for r in mine["items"]} == {"rep-1", "q-1"}
        assert {r["source_id"] for r in all_["items"]} == {"rep-1", "q-1", "req-1"}
        assert all_["shows_money"] is False and (await inbox(c, "sm", "approved"))["items"] == []
        text = json.dumps(all_, ensure_ascii=False)
        for secret in ("amount", "currency", "EUR", "31.77", "254.16", "7.5", "1500", "piece_rate", "120"):
            assert secret not in text, secret
        q = next(r for r in mine["items"] if r["kind"] == "quantity")
        assert (q["can_approve"], q["blocked"]["code"]) == (False, "HOURS_FIRST")     # hours before the quantity
        assert next(r for r in all_["items"] if r["kind"] == "material_request")["blocked"]["code"] == "ROLE"
        # a project he leads without being on the team is his too
        await op.projects.update_one({"id": P2}, {"$set": {"default_site_manager_id": "sm"}})
        assert {"rep-2", "old"} <= {r["source_id"] for r in (await inbox(c, "sm"))["items"]}
    run(monkeypatch, backend, scenario)


def test_09_the_other_roles_have_no_inbox(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_daily_reports.insert_one(report("rep-1"))
        for who in NO_INBOX:
            for tab in ("mine", "all", "approved"):
                r = await c.get("/api/approvals", headers=headers(who), params={"tab": tab})
                assert r.status_code == 403 and code_of(r) == "APPROVALS_FORBIDDEN", who
            assert (await c.get("/api/approvals/count", headers=headers(who))).json() == {"count": 0, "approved": 0}
        assert (await c.get("/api/approvals")).status_code in (401, 403)
    run(monkeypatch, backend, scenario)


def test_10_another_firm_sees_and_decides_nothing_foreign(monkeypatch, backend):
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        ok(await ask_payment(c), 202)
        await op.employee_daily_reports.insert_one(report("rep-1"))
        await op.material_requests.insert_one(request_doc("req-1"))
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        await op.asset_intake_pending.insert_one(intake_doc("ast-1"))
        rows = (await inbox(c, "owner"))["items"]
        assert len(rows) == 5
        for tab in ("mine", "all", "approved"):
            assert (await inbox(c, "b-owner", tab))["items"] == []
        assert (await c.get("/api/approvals/count", headers=headers("b-owner"))).json()["count"] == 0
        for row in rows:
            for what in ("approve", "reject"):
                if row[what]:
                    r = await send(c, "b-owner", row[what], reason="чуждо")
                    assert r.status_code == 404, (row["kind"], what, r.status_code, r.text)
                    assert r.json()["detail"] != "Not Found", "no such route: " + row[what]["path"]
        assert len((await inbox(c, "owner"))["items"]) == 5
        # and the other way: what waits in B is not in A
        await op.employee_daily_reports.insert_one(report("rep-b", worker="b-w", project="prj-b", org=ORG_B))
        assert len((await inbox(c, "owner", "all"))["items"]) == 5
        assert [r["source_id"] for r in (await inbox(c, "b-owner"))["items"]] == ["rep-b"]
    run(monkeypatch, backend, scenario)


def test_11_the_second_person_rule_of_each_queue_is_shown_and_kept_by_the_server(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_daily_reports.insert_many([report("rep-own", worker="admin"), report("rep-by", submitted_by="admin")])
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-own", buyer="admin"))
        await op.employee_profiles.update_one({"user_id": "worker"}, {"$set": {"rate_history": [{
            "id": "rc-1", "status": "pending", "requested_by": "admin", "requested_at": FRESH,
            "before": {"pay_type": "Hourly", "hourly_rate": 10.0, "daily_rate": None, "monthly_salary": None,
                       "working_days_per_month": None, "standard_hours_per_day": None},
            "after": {"pay_type": "Hourly", "hourly_rate": 12.0, "daily_rate": None, "monthly_salary": None,
                      "working_days_per_month": None, "standard_hours_per_day": None}}]}})
        assert (await inbox(c, "admin"))["items"] == []
        rows = (await inbox(c, "admin", "all"))["items"]
        assert len(rows) == 4
        for row in rows:
            assert not row["can_approve"] and row["blocked"]["code"] == "SAME_PERSON", row
            r = await send(c, "admin", row["approve"])
            assert r.status_code in (403, 409), (row["kind"], r.status_code, r.text)
        rate = await one(c, "owner", "mine", "rate")
        assert (rate["title"], rate["details"]["after"]["hourly_rate"]) == ("Worker Тест", 12.0)
        ok(await send(c, "owner", rate["approve"]))
        assert (await op.employee_profiles.find_one({"user_id": "worker"}))["hourly_rate"] == 12.0
    run(monkeypatch, backend, scenario)


def test_12_a_day_over_8_hours_is_decided_in_the_report_and_a_late_one_needs_a_reason(monkeypatch, backend):
    async def scenario(c, op):
        await op.employee_daily_reports.insert_many([
            report("rep-10", hours=10), report("rep-late", status="LatePending", late_reason="нямах връзка")])
        await op.attendance_entries.insert_one({"id": "att-1", "org_id": ORG, "date": TODAY, "project_id": P,
                                                "user_id": "worker", "status": "Present"})
        over = await one(c, "owner", "mine", "report")
        assert (over["can_approve"], over["approve_in_source"], over["blocked"]["code"]) == (False, True, "OVER_8")
        late = await one(c, "acc", "mine", "late_report")
        assert late["approve"]["reason_required"] and late["details"]["reason"] == "нямах връзка"
        r = await send(c, "acc", late["approve"])
        assert r.status_code in (400, 422), r.text
        ok(await send(c, "acc", late["approve"], reason="проверих с техника"))
        assert (await op.employee_daily_reports.find_one({"id": "rep-late"}))["status"] != "LatePending"
        # the Accountant sees a report but does not decide it (server: Admin / Owner / SiteManager)
        # — the confirmed late one waits there now too
        seen = (await inbox(c, "acc", "all"))["items"]
        assert {r["source_id"] for r in seen} == {"rep-10", "rep-late"}
        assert {r["blocked"]["code"] for r in seen} == {"ROLE"} and (await inbox(c, "acc"))["items"] == []
    run(monkeypatch, backend, scenario)


def test_13_a_tranche_reversal_always_waits_for_another_person(monkeypatch, backend):
    async def scenario(c, op):
        await op.contract_payments.insert_one({
            "id": "cp-1", "org_id": ORG, "worker_name": "Майстор Тест", "worker_id": "worker", "site_id": P,
            "status": "completed", "tranches": [
                {"amount": 100, "status": "pending"},
                {"amount": 400, "status": "paid", "payment_id": "fp-1", "reversal_request": {
                    "id": "rr-1", "status": "pending", "reason": "двойно", "requested_by": "acc",
                    "requested_at": FRESH, "payment_id": "fp-1"}}]})
        await op.finance_payments.insert_one({
            "id": "fp-1", "org_id": ORG, "direction": "Outflow", "amount": 400, "status": "active", "account_id": CASH,
            "source": "contract_payment", "contract_payment_id": "cp-1", "tranche_index": 1})
        own = await one(c, "acc", "all", "tranche_reversal")
        assert own["blocked"]["code"] == "SAME_PERSON" and not own["can_reject"]
        assert (await send(c, "acc", own["approve"])).status_code == 403
        row = await one(c, "owner", "mine", "tranche_reversal")
        assert (row["amount"], row["details"]["tranche"], row["title"]) == (400, 2, "Майстор Тест")
        ok(await send(c, "owner", row["reject"], reason="плащането е вярно"))
        doc = await op.contract_payments.find_one({"id": "cp-1"})
        assert doc["tranches"][1]["status"] == "paid" and not doc["tranches"][1].get("reversal_request")
        assert (await inbox(c, "owner", "all"))["items"] == []
    run(monkeypatch, backend, scenario)


def test_14_the_view_writes_nothing(monkeypatch, backend):
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        ok(await ask_payment(c), 202)
        await op.employee_daily_reports.insert_one(report("rep-1"))
        await op.material_requests.insert_one(request_doc("req-1"))
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))

        async def dump():
            return {n: json.dumps(await op[n].find({}).to_list(None), default=str, sort_keys=True)
                    for n in sorted(await op.list_collection_names())}
        before = await dump()
        for who in OFFICE + ("sm",):
            for tab in ("mine", "all", "approved"):
                await inbox(c, who, tab)
            await c.get("/api/approvals/count", headers=headers(who))
        assert await dump() == before
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 3. the limit itself (Р118)
def test_15_the_limit_is_changed_by_owner_or_admin_with_a_reason_and_leaves_its_history(monkeypatch, backend):
    async def scenario(c, op):
        assert ok(await set_limit(c, 1000))["changed"]
        for who in ("acc", "sm", "tech"):
            assert (await set_limit(c, None, who)).status_code == 403, who
        assert (await set_limit(c, 500, reason=" ")).status_code == 422
        ok(await set_limit(c, 1500, "admin", "нов таван"))
        assert ok(await c.get("/api/settings/payment-approval-limit", headers=headers("acc"))) == {
            "limit": 1500, "enabled": True}
        assert (await c.get("/api/settings/payment-approval-limit", headers=headers("sm"))).status_code == 403
        events = ok(await c.get("/api/audit/events", headers=headers("owner"),
                                params={"entity_type": "finance.payment_approval_limit"}))["items"]
        assert [(e["diff"]["before"]["limit"], e["diff"]["after"]["limit"], e["reason"], e["actor_name"])
                for e in events] == [(1000, 1500, "нов таван", "Admin Тест"),
                                     (None, 1000, "контрол над плащанията", "Owner Тест")]
    run(monkeypatch, backend, scenario)
