"""
RC90 fix-14 — FLOW-034 „Решени“ and „Моите заявки“: the person who asked sees the answer, who gave
it, when and why; and the notice of a refusal leads to that exact record.

The harness and the synthetic people are those of ``test_wp14_01_approvals_inbox``.

    PYTHONPATH=. pytest tests/test_wp14_02_decided.py -q --noconftest -p no:cacheprovider
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_wp14_01_approvals_inbox import (  # noqa: F401 — ``backend`` is a fixture
    CASH, FRESH, NO_INBOX, OFFICE, ORG, ORG_B, P, P2, TODAY, ask_payment, backend, code_of, headers, inbox, intake_doc, ok,
    one, receipt_doc, report, request_doc, run, send, set_limit)

WHY = "не е наше"


def ago(days, minutes=0):
    return (datetime.now(timezone.utc) - timedelta(days=days, minutes=minutes)).isoformat()


def day(days):
    return ago(days)[:10]


async def decided(c, who, tab="decided", **kw):
    return (await inbox(c, who, tab, **kw))["items"]


async def ids(c, who, tab="decided", **kw):
    return {r["source_id"] for r in await decided(c, who, tab, **kw)}


async def refuse(c, who, kind, reason=WHY):
    ok(await send(c, who, (await one(c, who, "mine", kind))["reject"], reason=reason))


async def notes(op, who):
    return await op.notifications.find({"user_id": who, "type": "decision_refused"}, {"_id": 0}).to_list(None)


# ═══════════════════════════════════════════════════════ 1. the answer reaches the one who asked
def test_01_a_refused_payment_is_seen_by_the_one_who_asked_with_the_reason(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        ok(await ask_payment(c, "acc"), 202)
        mine = await inbox(c, "acc", "requests")
        assert [r["kind"] for r in mine["waiting"]] == ["payment"] and mine["items"] == []
        assert mine["waiting"][0]["withdraw"] and not mine["waiting"][0]["can_approve"]
        await refuse(c, "owner", "payment")
        mine = await inbox(c, "acc", "requests")
        assert mine["waiting"] == []
        row, = mine["items"]
        assert (row["outcome"], row["decision_reason"], row["decided_by_name"], row["amount"]) == (
            "rejected", WHY, "Owner Тест", 1500)
        assert row["decided_at"] and not row["can_approve"] and not row["can_reject"] and row["execute"] is None
        # „Решени“ of the one who decided; and nobody else's request is „mine“
        assert await ids(c, "owner") == {row["source_id"]} and await ids(c, "owner", "requests") == set()
    run(monkeypatch, backend, scenario)


def test_02_withdrawn_approved_and_executed_are_told_apart(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        ok(await set_limit(c, 1000))
        for amount in (1500, 1600, 1700):
            ok(await ask_payment(c, "acc", amount), 202)
        rows = {r["amount"]: r for r in (await inbox(c, "acc", "all"))["items"]}
        ok(await send(c, "acc", rows[1500]["reject"], reason="сгрешена сума"))
        for amount in (1600, 1700):
            ok(await send(c, "owner", rows[amount]["approve"]))
        done = {r["amount"]: r for r in (await inbox(c, "acc", "approved"))["items"]}
        ok(await send(c, "acc", done[1700]["execute"]), 201)
        got = {r["amount"]: (r["outcome"], r.get("execution")) for r in await decided(c, "acc")}
        assert got == {1500: ("withdrawn", None), 1600: ("approved", "waiting"), 1700: ("approved", "done")}
    run(monkeypatch, backend, scenario)


def test_03_every_queue_shows_its_decision(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        await op.employee_daily_reports.insert_many([
            report("rep-1"), report("rep-late", project=P2, status="LatePending", late_reason="нямах връзка")])
        await op.material_requests.insert_one(request_doc("req-1"))
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        await op.asset_intake_pending.insert_one(intake_doc("ast-1"))
        await op.employee_profiles.update_one({"user_id": "worker"}, {"$set": {"rate_history": [
            {"id": "rc-1", "status": "pending", "requested_by": "acc", "requested_at": FRESH,
             "before": {"hourly_rate": 10.0}, "after": {"hourly_rate": 12.0}},
            {"id": "rc-0", "status": "cancelled", "requested_by": "acc", "requested_at": ago(3), "decided_by": "acc",
             "decided_at": ago(2), "decision_reason": "грешка", "before": {}, "after": {}}]}})
        await op.contract_payments.insert_one({
            "id": "cp-1", "org_id": ORG, "worker_name": "Майстор Тест", "worker_id": "worker", "site_id": P,
            "status": "completed", "tranches": [{"amount": 400, "status": "paid", "payment_id": "fp-1",
                "reversal_request": {"id": "rr-1", "status": "pending", "reason": "двойно", "requested_by": "acc",
                                     "requested_at": FRESH, "payment_id": "fp-1"}}]})
        await op.finance_payments.insert_one({
            "id": "fp-1", "org_id": ORG, "direction": "Outflow", "amount": 400, "status": "active", "account_id": CASH,
            "source": "contract_payment", "contract_payment_id": "cp-1", "tranche_index": 0})
        kinds = ("report", "late_report", "material_request", "receipt", "asset_intake", "rate", "tranche_reversal")
        for kind in kinds:
            await refuse(c, "owner", kind)
        rows = {r["source_id"]: r for r in await decided(c, "admin")}
        assert {r["kind"] for r in rows.values()} == set(kinds)
        assert rows.pop("rc-0")["outcome"] == "withdrawn"
        assert set(rows) == {"rep-1", "rep-late", "req-1", "rcp-1", "ast-1", "rc-1", "rr-1"}
        for rid, r in rows.items():
            assert (r["outcome"], r["decided_by_name"], r["decision_reason"]) == ("rejected", "Owner Тест", WHY), rid
            assert r["decided_at"] and r["requested_by_name"], rid
        # a refused late report is voided: hidden everywhere else, its facts come from the audit log
        late = rows["rep-late"]
        assert (late["project_name"], late["details"]["date"], late["details"]["hours"]) == ("Обект P2", TODAY, 8)
        assert rows["rcp-1"]["amount"] == 120 and rows["rc-1"]["details"]["after"] == {"hourly_rate": 12.0}
    run(monkeypatch, backend, scenario)


def test_04_approved_and_returned(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        await op.employee_daily_reports.insert_many([
            report("rep-1"), report("rep-late", project=P2, status="Submitted", late_reason="нямах връзка",
                                    late_requested_at=ago(1), late_confirmed_by="acc", late_confirmed_at=FRESH,
                                    late_confirm_reason="проверено")])
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        await op.labor_quantity_approvals.insert_one({
            "id": "q-1", "org_id": ORG, "status": "approved", "project_id": P, "worker_id": "worker",
            "entered_by": "tech", "entered_at": ago(1), "approved_by": "admin", "approved_at": FRESH,
            "date": TODAY, "smr_type": "Мазилка", "entered_quantity": 12, "unit": "м2"})
        ok(await c.post("/api/daily-reports/rep-1/approve", json={}, headers=headers("owner", "k-1")))
        ok(await c.post("/api/receipts/rcp-1/return", json={"reason": "липсва гръб"}, headers=headers("owner", "k-2")))
        got = {(r["kind"], r["source_id"]): (r["outcome"], r["decision_reason"]) for r in await decided(c, "owner")}
        assert got == {("report", "rep-1"): ("approved", None), ("late_report", "rep-late"): ("approved", "проверено"),
                       ("receipt", "rcp-1"): ("returned", "липсва гръб"), ("quantity", "q-1"): ("approved", None)}
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 2. who sees what
async def _decided_set(op):
    done = {"status": "REJECTED", "reject_reason": "грешен обект, 250 лв.", "updated_at": FRESH}
    await op.employee_daily_reports.insert_many([
        report("rep-p", rejected_by="admin", **done), report("rep-p2", project=P2, rejected_by="admin", **done),
        report("rep-by-sm", project=P2, rejected_by="sm", **done),
        report("rep-of-sm", project=P2, worker="sm", rejected_by="admin", **done)])
    req = {"status": "rejected", "rejected_by": "owner", "rejected_at": FRESH, "rejected_reason": "има в склада"}
    await op.material_requests.insert_many([
        {**request_doc("req-tech"), **req}, {**request_doc("req-sm", by="sm"), **req}])
    refused = {"status": "rejected", "decided_by": "owner", "decided_at": FRESH, "rejection_reason": "личен"}
    await op.ocr_invoice_intake.insert_many([
        {**receipt_doc("rcp-tech"), **refused}, {**receipt_doc("rcp-sm", buyer="sm"), **refused}])
    await op.asset_intake_pending.insert_many([
        {**intake_doc("ast-tech"), "status": "rejected", "reviewed_by": "owner", "reviewed_at": FRESH},
        {**intake_doc("ast-sm", by="sm"), "status": "rejected", "reviewed_by": "owner", "reviewed_at": FRESH}])
    await op.payment_approvals.insert_one({
        "id": "pa-1", "org_id": ORG, "status": "rejected", "action": "finance.payment.create", "amount": 5000,
        "currency": "EUR", "requested_by": "acc", "requested_at": FRESH, "decided_by": "owner", "decided_at": FRESH,
        "decision_reason": "няма", "subject": {}, "request": {}})


def test_05_access_by_role_and_no_amount_without_the_right(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        await _decided_set(op)
        everything = {"rep-p", "rep-p2", "rep-by-sm", "rep-of-sm", "req-tech", "req-sm", "rcp-tech", "rcp-sm",
                      "ast-tech", "ast-sm", "pa-1"}
        for who in ("owner", "admin"):
            assert await ids(c, who) == everything, who
        # the Accountant decides money and receipts; reports, requests and assets are not his to decide
        assert await ids(c, "acc") == {"pa-1", "rcp-tech", "rcp-sm"}
        # SiteManager: the reports of his project, his own ones, and what he decided himself
        rows = await decided(c, "sm")
        assert {r["source_id"] for r in rows} == {"rep-p", "rep-by-sm", "rep-of-sm", "req-sm", "rcp-sm", "ast-sm"}
        text = json.dumps(await inbox(c, "sm", "decided"), ensure_ascii=False)
        assert not any("amount" in r for r in rows) and "250 лв" not in text and "estimated_price" not in text
        assert await ids(c, "sm", "requests") == {"rep-of-sm", "req-sm", "rcp-sm", "ast-sm"}
        # the exact address does not open somebody else's record
        assert await ids(c, "sm", record="payment:pa-1") == set() == await ids(c, "sm", record="report:rep-p2")
        assert await ids(c, "sm", "requests", record="report:rep-p") == set()
        for who in NO_INBOX:
            for tab in ("decided", "requests"):
                r = await c.get("/api/approvals", headers=headers(who), params={"tab": tab})
                assert r.status_code == 403 and code_of(r) == "APPROVALS_FORBIDDEN", who
    run(monkeypatch, backend, scenario)


def test_06_the_site_manager_sees_his_own_waiting_ones_but_decides_nothing_new(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        await op.ocr_invoice_intake.insert_many([receipt_doc("rcp-sm", buyer="sm"), receipt_doc("rcp-tech")])
        await op.asset_intake_pending.insert_many([intake_doc("ast-sm", by="sm"), intake_doc("ast-tech")])
        await op.employee_daily_reports.insert_many([
            report("late-sm", project=P2, worker="sm", status="LatePending"), report("late-w", status="LatePending"),
            report("rep-sm", project=P2, worker="sm")])
        waiting = {r["source_id"]: r for r in (await inbox(c, "sm", "requests"))["waiting"]}
        assert set(waiting) == {"rcp-sm", "ast-sm", "late-sm", "rep-sm"}
        assert not any(r["can_approve"] or "amount" in r for r in waiting.values())
        assert not waiting["ast-sm"]["can_reject"] and waiting["ast-sm"]["link"] is None
        assert waiting["rcp-sm"]["link"] == "/portal/receipts?id=rcp-sm"
        # and the ordinary tabs did not get wider
        assert {r["source_id"] for r in (await inbox(c, "sm", "all"))["items"]} == set()
    run(monkeypatch, backend, scenario)


def test_07_another_firm_sees_nothing_and_reading_writes_nothing(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        await _decided_set(op)
        await op.employee_daily_reports.insert_one(report("late-1", status="LatePending"))
        await refuse(c, "owner", "late_report")

        async def dump():
            return {n: json.dumps(await op[n].find({}).to_list(None), default=str, sort_keys=True)
                    for n in sorted(await op.list_collection_names())}
        before = await dump()
        for tab in ("decided", "requests"):
            data = await inbox(c, "b-owner", tab)
            assert data["items"] == [] and data.get("waiting") == [], ORG_B
            assert (await inbox(c, "b-owner", tab, record="late_report:late-1"))["items"] == []
            for who in OFFICE + ("sm",):
                await inbox(c, who, tab)
        assert await dump() == before
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 3. kind, period, pages, one record
def test_08_kind_period_pages_and_one_exact_record(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        def refused(rid, at):
            return {**request_doc(rid, by="acc"), "status": "rejected", "rejected_by": "owner", "rejected_at": at,
                    "rejected_reason": WHY}
        await op.material_requests.insert_many([refused("r-%02d" % i, ago(1, i)) for i in range(30)]
                                               + [refused("r-old", ago(40))])
        await op.ocr_invoice_intake.insert_one({**receipt_doc("rcp-1", buyer="acc"), "status": "rejected",
                                                "decided_by": "owner", "decided_at": FRESH, "rejection_reason": WHY})
        first = await inbox(c, "acc", "requests")
        assert first["items"][0]["source_id"] == "rcp-1" and len(first["items"]) == 25 and first["has_more"]
        second = await inbox(c, "acc", "requests", page=2)
        order = [r["source_id"] for r in first["items"] + second["items"]]
        assert order == ["rcp-1"] + ["r-%02d" % i for i in range(30)] + ["r-old"]          # newest first, no gaps
        assert not second["has_more"]
        assert await ids(c, "acc", "requests", kind="receipt") == {"rcp-1"}
        old = await ids(c, "acc", "requests", date_from=day(45), date_to=day(35))
        assert old == {"r-old"} and "r-old" not in await ids(c, "acc", "requests", date_from=day(10), page=2)
        # the address of a notice opens that record, whatever the period and the page
        assert await ids(c, "acc", "requests", record="material_request:r-old", date_from=day(1), page=3) == {"r-old"}
        for bad in ({"date_from": "вчера"}, {"date_from": day(1), "date_to": day(5)}, {"record": "nope:1"},
                    {"record": "receipt:"}, {"page": 0}, {"page": 1000}):
            r = await c.get("/api/approvals", headers=headers("acc"), params={"tab": "decided", **bad})
            assert r.status_code == 422, bad
    run(monkeypatch, backend, scenario)


def test_09_a_day_is_a_day_in_sofia():
    from app.services.approvals_history import period
    assert period("2026-12-20", "2026-12-20") == {
        "since": "2026-12-19T22:00:00+00:00", "until": "2026-12-20T22:00:00+00:00"}
    assert period("2026-07-01", None) == {"since": "2026-06-30T21:00:00+00:00", "until": None}


# ═══════════════════════════════════════════════════════ 4. the notice
def test_10_the_notice_of_a_refusal_leads_to_the_exact_record(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        await op.material_requests.insert_many([request_doc("req-t"), request_doc("req-sm", by="sm")])
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        await op.employee_daily_reports.insert_many([report("rep-1", submitted_by="sm")])
        await op.asset_intake_pending.insert_one(intake_doc("ast-1"))
        await op.employee_profiles.update_one({"user_id": "worker"}, {"$set": {"rate_history": [{
            "id": "rc-1", "status": "pending", "requested_by": "acc", "requested_at": FRESH,
            "before": {"hourly_rate": 10.0}, "after": {"hourly_rate": 12.0}}]}})
        for row in (await inbox(c, "owner"))["items"]:
            ok(await send(c, "owner", row["reject"], reason=WHY))
        links = {who: {n["data"]["record_id"]: n["data"].get("link") for n in await notes(op, who)}
                 for who in ("tech", "sm", "worker", "acc", "owner")}
        assert links == {
            "tech": {"req-t": "/portal/requests/req-t", "rcp-1": "/portal/receipts?id=rcp-1", "ast-1": None},
            "sm": {"req-sm": "/approvals?tab=requests&record=material_request:req-sm",
                   "rep-1": "/approvals?tab=requests&record=report:rep-1"},
            "worker": {"rep-1": "/portal/hours?date=" + TODAY},
            "acc": {"rc-1": "/approvals?tab=requests&record=rate:rc-1"}, "owner": {}}
        for who in links:
            for n in await notes(op, who):
                assert WHY in n["message"]
        # the address really opens that one record for the one who got it
        assert await ids(c, "sm", "requests", record="material_request:req-sm") == {"req-sm"}
        assert await ids(c, "sm", "requests", record="report:rep-1") == {"rep-1"}
        assert await ids(c, "acc", "requests", record="rate:rc-1") == {"rc-1"}
    run(monkeypatch, backend, scenario)


def test_11_a_late_and_a_returned_one_are_told_too_and_an_amount_is_not(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        await op.employee_daily_reports.insert_one(report("late-1", status="LatePending"))
        await op.ocr_invoice_intake.insert_one(receipt_doc("rcp-1"))
        await refuse(c, "acc", "late_report", "платено е 250 лв. по друг начин")
        ok(await c.post("/api/receipts/rcp-1/return", json={"reason": "липсва гръб"}, headers=headers("owner", "k-9")))
        late, = await notes(op, "worker")
        assert late["data"]["link"] == "/portal/hours?date=" + TODAY and "250" not in late["message"]
        back, = await notes(op, "tech")
        assert back["title"] == "Бонът е върнат за поправка" and "липсва гръб" in back["message"]
    run(monkeypatch, backend, scenario)


def test_12_the_refusal_stands_when_the_notice_cannot_be_written(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        from app.services import site_receipt_match

        async def broken(*a, **kw):
            raise RuntimeError("няма връзка")
        monkeypatch.setattr(site_receipt_match, "notify", broken)
        await op.material_requests.insert_one(request_doc("req-1"))
        await refuse(c, "owner", "material_request")
        assert (await op.material_requests.find_one({"id": "req-1"}))["status"] == "rejected"
        assert await notes(op, "tech") == []
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("role,kind,link", [
    ("Driver", "receipt", "/portal/receipts?id=a%2Fb"), ("Technician", "quantity", "/tech/labor-quantities"),
    ("Worker", "quantity", None), ("Admin", "receipt", "/approvals?tab=requests&record=receipt:a%2Fb")])
def test_13_the_address_by_role(role, kind, link):
    from app.services.decision_notice import target
    assert target(kind, "a/b", role) == link


def test_14_a_refused_late_report_is_found_by_the_one_who_filed_it_and_whose_it_is(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        from app.services import labor_report_service as labor
        lines = [report("late-sm", project=P2, status="LatePending", submitted_by="sm", late_reason="нямах връзка"),
                 report("late-own", project=P2, worker="sm", status="LatePending"),
                 report("late-other", project=P2, status="LatePending")]
        await op.employee_daily_reports.insert_many([dict(x) for x in lines])
        for who, line in zip(("sm", "worker", "worker"), lines):
            await labor.audit_date_mode({"id": who, "org_id": ORG, "email": who + "@wp14.example"},
                                        {**line, "late_request": True})
        for rid in ("late-sm", "late-own", "late-other"):
            row, = [r for r in (await inbox(c, "acc"))["items"] if r["source_id"] == rid]
            ok(await send(c, "acc", row["reject"], reason=WHY))
        for tab in ("requests", "decided"):
            rows = {r["source_id"]: r for r in await decided(c, "sm", tab)}
            assert set(rows) == {"late-sm", "late-own"}, tab
        assert (rows["late-sm"]["requested_by_name"], rows["late-sm"]["outcome"]) == ("Sm Тест", "rejected")
        assert await ids(c, "sm", record="late_report:late-other") == set()
        assert await ids(c, "acc") == {"late-sm", "late-own", "late-other"}
    run(monkeypatch, backend, scenario)


def test_15_a_refused_quantity_and_a_master_data_proposal(monkeypatch, backend):  # noqa: F811
    async def scenario(c, op):
        from app.master_data.deps import ENV_MODE
        await op.employee_daily_reports.insert_one(report("rep-q", project=P2, status="APPROVED", approved_by="admin",
                                                          approved_at=ago(1)))
        await op.labor_quantity_approvals.insert_one({
            "id": "q-1", "org_id": ORG, "report_id": "rep-q", "status": "pending", "project_id": P2,
            "worker_id": "worker", "date": TODAY, "smr_type": "Мазилка", "entered_quantity": 40, "unit": "м2",
            "entered_by": "tech", "entered_at": FRESH})
        await refuse(c, "owner", "quantity")
        note, = await notes(op, "tech")
        assert note["data"] == {"kind": "quantity", "record_id": "q-1", "link": "/tech/labor-quantities"}
        row, = await decided(c, "admin", kind="quantity")
        assert (row["outcome"], row["decision_reason"], row["details"]["quantity"]) == ("rejected", WHY, 40)

        base = {"tenant_id": ORG, "entity_type": "item", "created_by": "acc", "created_at": ago(2),
                "resolved_by": "owner", "resolved_at": FRESH}
        await op.md_pending_mapping.insert_many([
            {**base, "id": "md-no", "raw_value": "Лепило Х", "status": "rejected", "rejection_reason": "повтаря се"},
            {**base, "id": "md-yes", "raw_value": "Лепило Y", "status": "resolved"},
            {**base, "id": "md-foreign", "tenant_id": ORG_B, "raw_value": "Чуждо", "status": "rejected"}])
        assert await ids(c, "owner", kind="master_data") == set()            # Master Data is off: no such queue
        monkeypatch.setenv(ENV_MODE, "enforce")
        # the registry of the firms is a database of its own: here the context is given, not looked up
        import types
        from app.master_data import review
        from app.master_data.repository import MasterDataRepository
        from app.routes import master_data as md

        async def context(request, user):
            return types.SimpleNamespace(tenant_id=user["org_id"], enforced=True)
        monkeypatch.setattr(md, "get_tenant_context", context)
        monkeypatch.setattr(review, "_repository_for", lambda ctx: MasterDataRepository(ctx.tenant_id, db=op))
        got = {r["source_id"]: (r["outcome"], r["decision_reason"], r["decided_by_name"])
               for r in await decided(c, "owner", kind="master_data")}
        assert got == {"md-no": ("rejected", "повтаря се", "Owner Тест"), "md-yes": ("approved", None, "Owner Тест")}
        assert await ids(c, "admin", "requests", kind="master_data") == set()
    run(monkeypatch, backend, scenario)
