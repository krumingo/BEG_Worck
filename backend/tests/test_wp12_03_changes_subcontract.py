"""
RC90 WP-12, поправки по BOT-4: допълнителни СМР (FLOW-007) и актове на подизпълнител
(FLOW-021) — случаите, които сценариите на BOT-4 не покриват. Харнесът е неговият.
"""
import pytest

from tests.rc90_bot4_support import (NO_CONTACT, PRJ, ROLES, code_of, hdr, ok, refused, run)

FIELD = ("Technician",) + NO_CONTACT


async def extra(c, who="owner-a", **kw):
    return await c.post("/api/extra-works", headers=hdr(who), json={
        "project_id": PRJ, "title": "Нов контакт", "qty": 2, **kw})


async def change(c, draft, who="owner-a", key=None, **body):
    return await c.patch("/api/extra-works/%s/change" % draft["id"], headers=hdr(who, key), json=body)


# ───────────────────────────────────────────────────────── BOT4-29
@pytest.mark.parametrize("role", FIELD)
def test_01_field_roles_do_not_write_a_price_through_apply_ai(monkeypatch, role):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        refused(await c.post("/api/extra-works/%s/apply-ai" % d["id"], headers=hdr(ROLES[role])), 403)
        refused(await c.delete("/api/extra-works/%s" % d["id"], headers=hdr(ROLES[role])), 403)
    run(monkeypatch, sc)


def test_02_a_plain_draft_is_deleted_a_decided_change_is_not(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        ok(await c.delete("/api/extra-works/%s" % d["id"], headers=hdr("site-a")))
        d = ok(await extra(c), 201)
        ok(await change(c, d, payer="beg", reason="наша грешка"))
        r = await c.delete("/api/extra-works/%s" % d["id"], headers=hdr("owner-a"))
        assert r.status_code == 409 and code_of(r) == "CHANGE_HAS_HISTORY"
        assert await op.extra_work_drafts.count_documents({"id": d["id"]}) == 1
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-30
def test_03_the_manager_of_another_project_writes_no_change_anywhere(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c, "site-a"), 201)                 # на своя обект — да
        ok(await c.put("/api/extra-works/%s" % d["id"], headers=hdr("site-a"), json={"qty": 3}))
        await op.project_team.update_many({"user_id": "site-a"}, {"$set": {"active": False}})
        h = hdr("site-a")
        refused(await c.put("/api/extra-works/%s" % d["id"], headers=h, json={"qty": 9}), 403)
        refused(await c.delete("/api/extra-works/%s" % d["id"], headers=h), 403)
        refused(await c.post("/api/extra-works/%s/apply-ai" % d["id"], headers=h), 403)
        refused(await c.post("/api/extra-works/batch-save", headers=h, json={
            "project_id": PRJ, "lines": [{"title": "Нова", "qty": 1}]}), 403)
        assert (await op.extra_work_drafts.find_one({"id": d["id"]}))["qty"] == 3
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-24
@pytest.mark.parametrize("lines", [
    None, [], "x", ["x"], [{"package_line_id": "няма", "current_certified_qty": 1}],
    [{"current_certified_qty": 1}],
    [{"package_line_id": "bot4-pl", "current_certified_qty": 1},
     {"package_line_id": "bot4-pl2", "current_certified_qty": 1}]])
def test_04_an_act_has_lines_and_all_of_them_are_of_its_package(monkeypatch, lines):
    async def sc(c, op):
        refused(await c.post("/api/subcontractor-acts", headers=hdr("acct-a"),
                             json={"package_id": "bot4-pkg", "lines": lines}), 404, 422)
        assert await op.subcontractor_acts.count_documents({}) == 0
    run(monkeypatch, sc)
