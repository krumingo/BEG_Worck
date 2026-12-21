"""BOT-4 · FLOW-001: жизнен цикъл на обекта (P-04, P-04A, P-07, P-08, P-10, P-11)."""
import uuid

import pytest

from tests.rc90_bot4_support import (  # noqa: F401
    CHECKS, ORG_A, PAUSE, PRJ, PRJ_B, ROLES, accepted_act, act_from_offer, close_check, code_of,
    confirm, events, hdr, invoice_of, ok, real, refused, run, set_status,
)

MODES = ["off", "shadow", "enforce"]
NOT_OFFICE = [r for r in ROLES if r not in ("Owner", "Admin")]


# ───────────────────────────────────────────────────── пълният път
@real
@pytest.mark.parametrize("mode", MODES)
def test_01_full_chain_active_to_archived_with_audit(monkeypatch, mode):
    async def sc(c, op):
        p = ok(await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a"), json=PAUSE))
        assert p["status"] == "Paused"
        p = ok(await c.post(f"/api/projects/{PRJ}/resume", headers=hdr("admin-a"),
                            json={"reason": "има разрешение", "checks": CHECKS}))
        assert p["status"] == "Active" and p["pause"] is None
        assert ok(await set_status(c, "owner-a", "Completed"))["status"] == "Completed"
        p = ok(await c.post(f"/api/projects/{PRJ}/financial-close", headers=hdr("owner-a"),
                            json={"reason": "всичко платено"}))
        assert p["status"] == "FinanciallyClosed"
        p = ok(await c.post(f"/api/projects/{PRJ}/archive", headers=hdr("admin-a"),
                            json={"reason": "приключен"}))
        assert p["status"] == "Archived"
        for action in ("project.paused", "project.resumed", "project.status_change",
                       "project.financially_closed", "project.archive"):
            assert await events(op, action) == 1, action
        # P-04: обектът и историята остават
        assert ok(await c.get(f"/api/projects/{PRJ}", headers=hdr("owner-a")))["status"] == "Archived"
    run(monkeypatch, sc, backend="real", mode=mode)


# ───────────────────────────────────────────────────── роли (P-07)
@real
@pytest.mark.parametrize("mode", MODES)
def test_02_lifecycle_endpoints_refuse_every_other_role(monkeypatch, mode):
    async def sc(c, op):
        calls = [("pause", PAUSE), ("resume", {"reason": "x", "checks": CHECKS}),
                 ("financial-close", {"reason": "x"}), ("archive", {"reason": "x"}),
                 ("reopen", {"reason": "x", "kind": "warranty"}), ("cancel", {"reason": "x"})]
        for role in NOT_OFFICE:
            for path, body in calls:
                r = await c.post(f"/api/projects/{PRJ}/{path}", headers=hdr(ROLES[role]), json=body)
                assert r.status_code == 403, (role, path, r.status_code, r.text[:200])
        assert (await op.projects.find_one({"id": PRJ}))["status"] == "Active"
        assert await op.audit_events.count_documents({"entity_id": PRJ}) == 0
    run(monkeypatch, sc, backend="real", mode=mode)


@real
@pytest.mark.parametrize("role", [r for r in NOT_OFFICE if r != "SiteManager"])
def test_03_put_status_refused_for_field_and_finance_roles(monkeypatch, role):
    async def sc(c, op):
        r = await set_status(c, ROLES[role], "Completed")
        assert r.status_code == 403, (r.status_code, r.text[:200])
        assert (await op.projects.find_one({"id": PRJ}))["status"] == "Active"
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-01")
@pytest.mark.parametrize("status", ["Paused", "Completed"])
def test_04_site_manager_cannot_drive_the_status(monkeypatch, status):
    """P-07: PM редактира, но не спира/приключва без изрично право."""
    async def sc(c, op):
        refused(await set_status(c, "site-a", status), 403)
        assert (await op.projects.find_one({"id": PRJ}))["status"] == "Active"
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-02")
def test_05_generic_put_does_not_pause_without_the_p04a_fields(monkeypatch):
    """P-04A: спиране само с отговорна страна, обхват, дата и условие."""
    async def sc(c, op):
        r = await set_status(c, "owner-a", "Paused")
        assert r.status_code in (400, 409, 422), (r.status_code, r.text[:200])
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-02")
def test_06_generic_put_does_not_resume_without_the_seven_checks(monkeypatch):
    async def sc(c, op):
        ok(await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a"), json=PAUSE))
        r = await set_status(c, "owner-a", "Active")
        assert r.status_code in (400, 409, 422), (r.status_code, r.text[:200])
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────── Idempotency-Key
@real
def test_07_replays_return_the_same_answer_and_write_once(monkeypatch):
    async def twice(c, path, body, who="owner-a"):
        key = "rep-" + uuid.uuid4().hex
        a = ok(await c.post(f"/api/projects/{PRJ}/{path}", headers=hdr(who, key), json=body))
        b = ok(await c.post(f"/api/projects/{PRJ}/{path}", headers=hdr(who, key), json=body))
        assert a == b, path
        return key

    async def sc(c, op):
        key = await twice(c, "pause", PAUSE)
        r = await c.post(f"/api/projects/{PRJ}/pause", headers=hdr("owner-a", key),
                         json={**PAUSE, "reason": "друго"})
        assert r.status_code == 409 and code_of(r) == "IDEMPOTENCY_KEY_REUSED"
        await twice(c, "resume", {"reason": "ok", "checks": CHECKS})
        ok(await set_status(c, "owner-a", "Completed"))
        await twice(c, "financial-close", {"reason": "край"})
        await twice(c, "reopen", {"reason": "гаранция", "kind": "warranty"})
        ok(await set_status(c, "owner-a", "Completed"))
        await twice(c, "archive", {"reason": "край"})
        for action, n in (("project.paused", 1), ("project.resumed", 1),
                          ("project.financially_closed", 1), ("project.reopen", 1),
                          ("project.archive", 1)):
            assert await events(op, action) == n, action
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-03")
def test_08_replay_of_status_change_returns_the_same_answer(monkeypatch):
    async def sc(c, op):
        key = "rep-" + uuid.uuid4().hex
        a = ok(await set_status(c, "owner-a", "Completed", key))
        b = ok(await set_status(c, "owner-a", "Completed", key))
        assert a == b
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.parametrize("path,body", [
    ("pause", PAUSE), ("resume", {"reason": "x", "checks": CHECKS}),
    ("financial-close", {"reason": "x"}), ("archive", {"reason": "x"})])
def test_09_lifecycle_write_without_key_is_428(monkeypatch, path, body):
    async def sc(c, op):
        r = await c.post(f"/api/projects/{PRJ}/{path}", headers=hdr("owner-a", False), json=body)
        assert r.status_code == 428, (r.status_code, r.text[:200])
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────── финансово приключване (P-10)
async def _completed(c):
    ok(await set_status(c, "owner-a", "Completed"))


async def _close(c):
    return await c.post(f"/api/projects/{PRJ}/financial-close", headers=hdr("owner-a"),
                        json={"reason": "край"})


@real
def test_10_close_blocks_on_status_draft_act_open_invoices_and_reports(monkeypatch):
    async def sc(c, op):
        assert [b["kind"] for b in (await close_check(c))["blockers"]] == ["status"]
        act = ok(await act_from_offer(c, 10), 201)
        await op.invoices.insert_one({
            "id": "bot4-inv-sup", "org_id": ORG_A, "project_id": PRJ, "direction": "Received",
            "invoice_no": "S-1", "status": "Sent", "total": 50.0, "remaining_amount": 50.0})
        await op.employee_daily_reports.insert_one({
            "id": "bot4-rep", "org_id": ORG_A, "project_id": PRJ, "worker_id": "worker-a",
            "date": "2026-12-19", "hours": 8, "status": "Draft"})
        ok(await c.post("/api/subcontractor-acts", headers=hdr("acct-a"),
                        json={"package_id": "bot4-pkg", "lines": [
                            {"package_line_id": "bot4-pl", "current_certified_qty": 5}]}), 201)
        await _completed(c)
        kinds = {b["kind"] for b in (await close_check(c))["blockers"]}
        assert kinds == {"client_act_draft", "payable_open", "labor_unapproved",
                         "subcontractor_act_draft"}, kinds
        r = await _close(c)
        assert r.status_code == 409 and code_of(r) == "FINANCIAL_CLOSE_BLOCKED"
        assert (await op.projects.find_one({"id": PRJ}))["status"] == "Completed"
        assert act["status"] == "Draft"
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-04")
def test_11_close_blocks_on_accepted_act_whose_invoice_was_cancelled(monkeypatch):
    async def sc(c, op):
        act = await accepted_act(c, 40)
        inv = ok(await invoice_of(c, act), 201)
        ok(await c.post(f"/api/finance/invoices/{inv['id']}/cancel", headers=hdr("acct-a")))
        await _completed(c)
        chk = await close_check(c)
        assert chk["can_close"] is False, chk
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-05")
def test_12_close_blocks_on_submitted_receipt_for_the_object(monkeypatch):
    """P-10: незатворен разход — бон за обекта, който чака одобрение (WP-07). Обектът е в
    разпределението на реда (както го пише порталът), не в заглавието на бона."""
    async def sc(c, op):
        rc = ok(await c.post("/api/receipts", headers=hdr("worker-a"), json={
            "document_type": "cash_receipt", "paid_with": "own", "currency": "EUR",
            "media_id": "bot4-media", "receipt_date": "2026-12-18",
            "lines": [{"description": "Винтове", "unit": "бр", "qty": 1, "unit_price": 20,
                       "vat_percent": 20,
                       "allocations": [{"type": "project", "ref_id": PRJ, "qty": 1}]}]}), 201)
        ok(await c.post(f"/api/receipts/{rc['id']}/submit", headers=hdr("worker-a")))
        await _completed(c)
        chk = await close_check(c)
        assert chk["can_close"] is False, chk["blockers"]
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-06")
def test_13_future_retention_does_not_block_after_the_client_paid_the_net(monkeypatch):
    """P-10 „Ретенции … с бъдещ падеж не блокират приключването“."""
    async def sc(c, op):
        act = await accepted_act(c, 40, retention_percent=10, retention_due_date="2099-12-31")
        inv = ok(await invoice_of(c, act), 201)           # 600 € с ДДС, задържане 50 €
        ok(await c.post(f"/api/finance/invoices/{inv['id']}/send", headers=hdr("acct-a")))
        ok(await c.post(f"/api/finance/invoices/{inv['id']}/payments", headers=hdr("acct-a"),
                        json={"amount": 550.0, "payment_method": "BankTransfer",
                              "date": "2026-12-21"}), 201)
        await _completed(c)
        chk = await close_check(c)
        assert chk["can_close"] is True, chk["blockers"]
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-07")
def test_14_close_check_covers_warehouse_and_payroll(monkeypatch):
    async def sc(c, op):
        await _completed(c)
        assert (await close_check(c))["not_checked"] == []
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────── приключен/архивиран обект
async def _closed(c, status):
    ok(await set_status(c, "owner-a", "Completed"))
    if status == "FinanciallyClosed":
        ok(await _close(c))
    elif status == "Archived":
        ok(await c.post(f"/api/projects/{PRJ}/archive", headers=hdr("owner-a"),
                        json={"reason": "край"}))


@real
@pytest.mark.xfail(strict=True, reason="BOT4-08")
def test_15_financially_closed_object_takes_no_new_extra_work(monkeypatch):
    async def sc(c, op):
        await _closed(c, "FinanciallyClosed")
        refused(await c.post("/api/extra-works", headers=hdr("owner-a"),
                             json={"project_id": PRJ, "title": "Нова работа", "qty": 1}))
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-08")
def test_16_financially_closed_object_takes_no_attendance(monkeypatch):
    async def sc(c, op):
        await _closed(c, "FinanciallyClosed")
        refused(await c.post("/api/attendance/mark", headers=hdr("worker-a"),
                             json={"project_id": PRJ, "status": "Present"}))
    run(monkeypatch, sc, backend="real")


@real
def test_17_archived_object_refuses_attendance_and_extra_work(monkeypatch):
    async def sc(c, op):
        await _closed(c, "Archived")
        refused(await c.post("/api/extra-works", headers=hdr("owner-a"),
                             json={"project_id": PRJ, "title": "Нова работа", "qty": 1}))
        refused(await c.post("/api/attendance/mark", headers=hdr("worker-a"),
                             json={"project_id": PRJ, "status": "Present"}))
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-09")
@pytest.mark.parametrize("status", ["Archived", "FinanciallyClosed"])
def test_18_no_new_client_act_on_a_closed_object(monkeypatch, status):
    async def sc(c, op):
        await _closed(c, status)
        r = await act_from_offer(c, 10)
        assert 400 <= r.status_code < 500, (r.status_code, r.text[:200])
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-10")
def test_19_no_new_subcontractor_act_on_an_archived_object(monkeypatch):
    async def sc(c, op):
        await _closed(c, "Archived")
        refused(await c.post("/api/subcontractor-acts", headers=hdr("acct-a"), json={
            "package_id": "bot4-pkg",
            "lines": [{"package_line_id": "bot4-pl", "current_certified_qty": 5}]}))
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────── чужда фирма
@real
def test_20_other_company_cannot_drive_or_read(monkeypatch):
    async def sc(c, op):
        for who in ("admin-b", "owner-b"):
            for path, body in (("pause", PAUSE), ("archive", {"reason": "x"}),
                               ("financial-close", {"reason": "x"})):
                r = await c.post(f"/api/projects/{PRJ}/{path}", headers=hdr(who), json=body)
                assert r.status_code in (403, 404), (who, path, r.status_code)
            for path in ("", "/site-card", "/dashboard", "/financial-close-check"):
                r = await c.get(f"/api/projects/{PRJ}{path}", headers=hdr(who))
                assert r.status_code in (403, 404), (who, path, r.status_code)
            refused(await set_status(c, who, "Completed"), 403, 404)
        assert (await op.projects.find_one({"id": PRJ}))["status"] == "Active"
    run(monkeypatch, sc, backend="real")
