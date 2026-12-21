"""BOT-4 · FLOW-021 (акт на подизпълнител) и FLOW-007 (допълнителни СМР)."""
import uuid

import pytest

from tests.rc90_bot4_support import (  # noqa: F401
    ORG_A, PRJ, ROLES, code_of, events, hdr, ok, real, refused, run, sub_body,
)

FINANCE = ("Owner", "Admin", "Accountant")
NOT_FINANCE = [r for r in ROLES if r not in FINANCE]
MODES = ["off", "shadow", "enforce"]
FIELD = ("Worker", "Driver", "Viewer", "Warehousekeeper")


async def sub_act(c, who="acct-a", **kw):
    return await c.post("/api/subcontractor-acts", headers=hdr(who), json=sub_body(**kw))


async def sub_confirm(c, act, who="owner-a"):
    return await c.post(f"/api/subcontractor-acts/{act['id']}/confirm", headers=hdr(who))


async def package(op, pkg="bot4-pkg"):
    return await op.subcontractor_packages.find_one({"id": pkg}, {"_id": 0})


# ───────────────────────────────────────────────────── автор ≠ потвърждаващ, задържане
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("author", FINANCE)
def test_01_author_never_confirms_own_act(monkeypatch, author, mode):
    async def sc(c, op):
        act = ok(await sub_act(c, ROLES[author], retention_percent=10,
                               retention_due_date="2027-06-30"), 201)
        r = await sub_confirm(c, act, ROLES[author])
        assert r.status_code == 403 and code_of(r) == "ACT_AUTHOR_CANNOT_CONFIRM", r.text[:200]
        assert (await op.subcontractor_acts.find_one({"id": act["id"]}))["status"] == "draft"
        other = "owner-a" if author != "Owner" else "admin-a"
        done = ok(await sub_confirm(c, act, other))
        assert done["status"] == "confirmed" and done["confirmed_by"] == other
    run(monkeypatch, sc, mode=mode)


def test_02_retention_net_payable_and_package_totals(monkeypatch):
    async def sc(c, op):
        act = ok(await sub_act(c, qty=40, retention_percent=10), 201)
        assert (act["certified_total"], act["retention_amount"], act["net_payable"]) \
            == (200.0, 20.0, 180.0)
        ok(await sub_confirm(c, act))
        p = await package(op)
        assert (p["certified_total"], p["retention_held_total"], p["payable_total"]) \
            == (200.0, 20.0, 180.0)
        refused(await sub_confirm(c, act), 400, 409)           # втори път — не
        act2 = ok(await sub_act(c, qty=60, retention_amount=15), 201)
        ok(await sub_confirm(c, act2))
        p = await package(op)
        assert (p["certified_total"], p["retention_held_total"], p["payable_total"]) \
            == (500.0, 35.0, 465.0)
        refused(await sub_act(c, qty=1), 400, 409, 422)        # над възложеното
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", NOT_FINANCE)
def test_03_only_finance_confirms(monkeypatch, role):
    async def sc(c, op):
        act = ok(await sub_act(c), 201)
        assert (await sub_confirm(c, act, ROLES[role])).status_code == 403
        assert (await op.subcontractor_acts.find_one({"id": act["id"]}))["status"] == "draft"
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-22")
@pytest.mark.parametrize("role", FIELD)
def test_04_field_roles_cannot_create_acts_packages_or_subcontractors(monkeypatch, role):
    async def sc(c, op):
        who = ROLES[role]
        a = await sub_act(c, who)
        b = await c.post("/api/subcontractors", headers=hdr(who), json={"name": "Бригада X"})
        d = await c.post("/api/subcontractor-packages", headers=hdr(who), json={
            "project_id": PRJ, "subcontractor_id": "bot4-sub", "title": "X"})
        assert [a.status_code, b.status_code, d.status_code] == [403, 403, 403]
    run(monkeypatch, sc)


@pytest.mark.parametrize("extra", [
    {"retention_percent": 101}, {"retention_percent": -1}, {"retention_amount": -1},
    {"retention_amount": 201}, {"retention_percent": 5, "retention_amount": 5},
    {"retention_due_date": "31.12.2027"}])
def test_05_bad_retention_is_422(monkeypatch, extra):
    async def sc(c, op):
        r = await sub_act(c, **extra)
        assert r.status_code == 422, (r.status_code, r.text[:200])
        assert await op.subcontractor_acts.count_documents({}) == 0
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-23")
@pytest.mark.parametrize("qty", [-10, 0])
def test_06_negative_or_zero_quantity_is_refused(monkeypatch, qty):
    async def sc(c, op):
        refused(await sub_act(c, qty=qty), 400, 422)
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-24")
def test_07_line_of_another_package_is_refused(monkeypatch):
    async def sc(c, op):
        refused(await sub_act(c, pkg="bot4-pkg", line="bot4-pl2"), 400, 404, 422)
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-25")
def test_08_two_drafts_cannot_overwrite_each_others_certified_quantity(monkeypatch):
    """Две чернови по 60 м² от 100: втората не минава, или сборът остава верен."""
    async def sc(c, op):
        a = ok(await sub_act(c, qty=60), 201)
        b = ok(await sub_act(c, qty=60), 201)
        ok(await sub_confirm(c, a))
        second = await sub_confirm(c, b)
        confirmed = await op.subcontractor_acts.find({"status": "confirmed"}).to_list(None)
        certified = sum(x["certified_total"] for x in confirmed)
        p = await package(op)
        assert certified <= 500.0 and p["certified_total"] == certified, \
            (second.status_code, certified, p["certified_total"])
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-26")
def test_09_same_line_twice_in_one_act_cannot_exceed_the_assigned_qty(monkeypatch):
    async def sc(c, op):
        line = {"package_line_id": "bot4-pl", "current_certified_qty": 70}
        refused(await c.post("/api/subcontractor-acts", headers=hdr("acct-a"),
                             json={"package_id": "bot4-pkg", "lines": [line, dict(line)]}),
                400, 409, 422)
    run(monkeypatch, sc)


@real
@pytest.mark.xfail(strict=True, reason="BOT4-27")
def test_10_payment_does_not_eat_the_retention(monkeypatch):
    async def sc(c, op):
        act = ok(await sub_act(c, qty=40, retention_percent=10,
                               retention_due_date="2099-12-31"), 201)
        ok(await sub_confirm(c, act))
        r = await c.post("/api/subcontractor-payments", headers=hdr("owner-a"), json={
            "package_id": "bot4-pkg", "act_id": act["id"], "amount": 200,
            "account_id": "acc-bank-a"})
        assert 400 <= r.status_code < 500, (r.status_code, r.text[:300])
    run(monkeypatch, sc, backend="real")


def test_11_other_company_cannot_confirm_or_create(monkeypatch):
    async def sc(c, op):
        act = ok(await sub_act(c), 201)
        for who in ("admin-b", "owner-b"):
            assert (await sub_confirm(c, act, who)).status_code == 404
            refused(await sub_act(c, who), 404)
        assert (await op.subcontractor_acts.find_one({"id": act["id"]}))["status"] == "draft"
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-28")
def test_12_create_replay_and_canonical_audit(monkeypatch):
    async def sc(c, op):
        key = "s-" + uuid.uuid4().hex
        a = ok(await c.post("/api/subcontractor-acts", headers=hdr("acct-a", key),
                            json=sub_body(10)), 201)
        b = ok(await c.post("/api/subcontractor-acts", headers=hdr("acct-a", key),
                            json=sub_body(10)), 201)
        ok(await sub_confirm(c, a))
        assert a["id"] == b["id"], "двоен запис при повторение"
        assert await op.audit_events.count_documents({"entity_id": a["id"]}) >= 1
    run(monkeypatch, sc)


# ═══════════════════════════════════════════════════════════════════ FLOW-007
async def extra(c, who="owner-a", **kw):
    body = {"project_id": PRJ, "title": "Нов контакт", "qty": 2, **kw}
    return await c.post("/api/extra-works", headers=hdr(who), json=body)


async def change(c, draft, who="owner-a", key=None, **body):
    return await c.patch(f"/api/extra-works/{draft['id']}/change", headers=hdr(who, key),
                         json=body)


@pytest.mark.parametrize("mode", MODES)
def test_20_payer_reason_history_and_audit(monkeypatch, mode):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        assert d["payer"] == "tbd"
        r = await change(c, d, payer="client")
        assert r.status_code == 400 and code_of(r) == "REASON_REQUIRED"
        r = await change(c, d, payer="nobody", reason="x")
        assert r.status_code == 422
        r = await change(c, d, decision="authorized", reason="спешно")
        assert r.status_code == 409 and code_of(r) == "PAYER_REQUIRED"
        ok(await change(c, d, payer="beg", reason="наша грешка"))
        got = ok(await change(c, d, who="acct-a", payer="client", reason="клиентът поиска"))
        h = got["payer_history"]
        assert [x["payer"] for x in h] == [["tbd", "beg"], ["beg", "client"]]
        assert [x["reason"] for x in h] == ["наша грешка", "клиентът поиска"]
        assert [x["by"] for x in h] == ["owner-a", "acct-a"]
        assert await events(op, "extra_work.change_updated") == 2
    run(monkeypatch, sc, mode=mode)


@pytest.mark.parametrize("role", ("Technician",) + FIELD)
def test_21_field_roles_cannot_create_or_decide(monkeypatch, role):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        assert (await extra(c, ROLES[role])).status_code == 403
        assert (await change(c, d, who=ROLES[role], payer="beg", reason="x")).status_code == 403
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-29")
@pytest.mark.parametrize("role", ("Worker", "Driver", "Viewer", "Warehousekeeper"))
def test_22_field_roles_cannot_edit_or_delete_a_change(monkeypatch, role):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        a = await c.put(f"/api/extra-works/{d['id']}", headers=hdr(ROLES[role]),
                        json={"qty": 999, "ai_total_price_per_unit": 999})
        b = await c.delete(f"/api/extra-works/{d['id']}", headers=hdr(ROLES[role]))
        assert [a.status_code, b.status_code] == [403, 403]
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-30")
def test_23_manager_of_another_object_cannot_add_or_change(monkeypatch):
    async def sc(c, op):
        await op.project_team.update_many({"user_id": "site-a"}, {"$set": {"active": False}})
        d = ok(await extra(c), 201)
        a = await extra(c, "site-a")
        b = await change(c, d, who="site-a", payer="client", reason="x")
        assert [a.status_code, b.status_code] == [403, 403]
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-31")
@pytest.mark.parametrize("qty", [-3, 0])
def test_24_negative_or_zero_quantity_of_extra_work_is_refused(monkeypatch, qty):
    async def sc(c, op):
        refused(await extra(c, qty=qty), 400, 422)
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-32")
def test_25_client_work_is_not_authorized_without_written_approval(monkeypatch):
    """FLOW-007: ново клиентско СМР без писмено одобрение — не."""
    async def sc(c, op):
        d = ok(await extra(c, payer="client"), 201)
        r = await change(c, d, decision="authorized", reason="по телефона")
        assert r.status_code == 409, (r.status_code, r.text[:200])
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-33")
def test_26_change_replay_writes_once(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        key = "x-" + uuid.uuid4().hex
        ok(await change(c, d, key=key, payer="beg", reason="наша грешка"))
        got = ok(await change(c, d, key=key, payer="beg", reason="наша грешка"))
        assert len(got["payer_history"]) == 1
        assert await events(op, "extra_work.change_updated") == 1
    run(monkeypatch, sc)


def test_27_non_client_payer_never_reaches_a_client_offer(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c, payer="warranty"), 201)
        r = await c.post("/api/extra-works/create-offer", headers=hdr("owner-a"),
                         json={"draft_ids": [d["id"]]})
        assert r.status_code == 409 and code_of(r) == "EXTRA_WORK_PAYER_NOT_CLIENT"
        refused(await c.post("/api/extra-works", headers=hdr("owner-b"),
                             json={"project_id": PRJ, "title": "чужд", "qty": 1}), 403, 404)
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-34")
def test_28_batch_save_respects_the_archived_object(monkeypatch):
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": {"status": "Archived"}})
        refused(await c.post("/api/extra-works/batch-save", headers=hdr("owner-a"), json={
            "project_id": PRJ, "lines": [{"title": "Нова", "qty": 1}]}))
    run(monkeypatch, sc)
