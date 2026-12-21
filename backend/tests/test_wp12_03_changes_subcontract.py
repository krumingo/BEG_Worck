"""
RC90 WP-12, поправки по BOT-4: допълнителни СМР (FLOW-007) и актове на подизпълнител
(FLOW-021) — случаите, които сценариите на BOT-4 не покриват. Харнесът е неговият.
"""
import pytest

from tests.rc90_bot4_support import (NO_CONTACT, PRJ, ROLES, code_of, hdr, ok, real, refused, run)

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


# ───────────────────────────────────────────────────────── BOT4-25
async def sub_act(c, *lines, who="acct-a", pkg="bot4-pkg", **kw):
    return ok(await c.post("/api/subcontractor-acts", headers=hdr(who), json={
        "package_id": pkg, "lines": [{"package_line_id": pl, "current_certified_qty": q}
                                     for pl, q in lines], **kw}), 201)


async def sub_confirm(c, act, who="owner-a"):
    return await c.post("/api/subcontractor-acts/%s/confirm" % act["id"], headers=hdr(who))


async def _second_line(op):
    line = await op.subcontractor_package_lines.find_one({"id": "bot4-pl"})
    line.pop("_id")
    await op.subcontractor_package_lines.insert_one({**line, "id": "bot4-pl-b", "sort_order": 1})


async def _line(op, lid):
    return await op.subcontractor_package_lines.find_one({"id": lid}, {"_id": 0})


def test_05_two_drafts_that_fit_add_up_and_the_act_shows_the_real_progress(monkeypatch):
    """Втората чернова е направена преди първата да се потвърди: 60 + 40 = 100."""
    async def sc(c, op):
        a, b = await sub_act(c, ("bot4-pl", 60)), await sub_act(c, ("bot4-pl", 40))
        ok(await sub_confirm(c, a))
        done = ok(await sub_confirm(c, b))
        assert (done["lines"][0]["previously_certified_qty"], done["lines"][0]["total_certified_qty"],
                done["lines"][0]["remaining_qty"]) == (60, 100, 0)
        pl = await _line(op, "bot4-pl")
        assert (pl["certified_qty"], pl["certified_total"], pl["remaining_qty"]) == (100, 500, 0)
        p = await op.subcontractor_packages.find_one({"id": "bot4-pkg"})
        assert (p["certified_total"], p["payable_total"], p["status"]) == (500, 500, "completed")
    run(monkeypatch, sc)


def test_06_a_refused_act_moves_no_line_and_stays_a_draft(monkeypatch):
    async def sc(c, op):
        await _second_line(op)
        a = await sub_act(c, ("bot4-pl-b", 50), ("bot4-pl", 60))
        b = await sub_act(c, ("bot4-pl", 60))
        ok(await sub_confirm(c, b))
        r = await sub_confirm(c, a)
        assert r.status_code == 409 and code_of(r) == "ACT_EXCEEDS_REMAINING", r.text[:200]
        first = await _line(op, "bot4-pl-b")
        assert (first["certified_qty"], first["remaining_qty"], first["certified_total"]) == (0, 100, 0)
        assert (await op.subcontractor_acts.find_one({"id": a["id"]}))["status"] == "draft"
        assert (await op.subcontractor_packages.find_one({"id": "bot4-pkg"}))["certified_total"] == 300
    run(monkeypatch, sc)


def test_07_an_interrupted_confirm_is_finished_by_the_next_one(monkeypatch):
    """Редовете са записани, а актът е останал чернова: повторението не ги брои пак."""
    async def sc(c, op):
        a = await sub_act(c, ("bot4-pl", 30), ("bot4-pl", 10), retention_percent=10)
        ok(await sub_confirm(c, a))
        await op.subcontractor_acts.update_one({"id": a["id"]}, {"$set": {"status": "draft"}})
        done = ok(await sub_confirm(c, a))
        assert [ln["total_certified_qty"] for ln in done["lines"]] == [30, 40]
        assert (await _line(op, "bot4-pl"))["certified_qty"] == 40
        p = await op.subcontractor_packages.find_one({"id": "bot4-pkg"})
        assert (p["certified_total"], p["retention_held_total"], p["payable_total"]) == (200, 20, 180)
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-27
async def _pay(c, act, amount):
    return await c.post("/api/subcontractor-payments", headers=hdr("owner-a"), json={
        "package_id": "bot4-pkg", "act_id": act["id"], "amount": amount, "account_id": "acc-bank-a"})


@real
def test_08_the_net_is_paid_and_the_retention_only_after_its_due_date(monkeypatch):
    async def sc(c, op):
        a = await sub_act(c, ("bot4-pl", 40), retention_percent=10, retention_due_date="2099-12-31")
        ok(await sub_confirm(c, a))
        r = await _pay(c, a, 180.01)
        assert r.status_code == 409 and code_of(r) == "PAYMENT_EXCEEDS_RETENTION", r.text[:200]
        assert await op.finance_payments.count_documents({"source": "subcontractor_payment"}) == 0
        ok(await _pay(c, a, 180), 201)
        p = await op.subcontractor_packages.find_one({"id": "bot4-pkg"})
        assert (p["paid_total"], p["retention_held_total"], p["payable_total"]) == (180, 20, 0)
        assert (await _pay(c, a, 20)).status_code == 409
        # падежът дойде → задържаното се плаща, но не повече от актуваното
        await op.subcontractor_acts.update_one({"id": a["id"]},
                                               {"$set": {"retention_due_date": "2026-01-01"}})
        ok(await _pay(c, a, 20), 201)
        r = await _pay(c, a, 1)
        assert r.status_code == 409 and code_of(r) == "PAYMENT_EXCEEDS_CERTIFIED"
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────────── BOT4-31
@pytest.mark.parametrize("qty", (0, -1, "abc", None))
def test_09_edit_and_batch_refuse_a_bad_quantity_and_write_nothing(monkeypatch, qty):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        if isinstance(qty, int):
            refused(await c.put("/api/extra-works/%s" % d["id"], headers=hdr("owner-a"),
                                json={"qty": qty}), 422)
        refused(await c.post("/api/extra-works/batch-save", headers=hdr("owner-a"), json={
            "project_id": PRJ, "lines": [{"title": "А", "qty": 1}, {"title": "Б", "qty": qty}]}), 422)
        rows = await op.extra_work_drafts.find({}).to_list(None)
        assert [r["qty"] for r in rows] == [2]
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-32
async def _offer_of(c, op, draft, status):
    offer = ok(await c.post("/api/extra-works/create-offer", headers=hdr("owner-a"),
                            json={"draft_ids": [draft["id"]]}), 201)
    await op.offers.update_one({"id": offer["id"]}, {"$set": {"status": status}})
    return offer


def test_10_an_accepted_additional_offer_is_the_written_approval(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c, payer="client"), 201)
        await op.extra_work_drafts.update_one({"id": d["id"]}, {"$set": {
            "ai_total_price_per_unit": 15, "ai_material_price_per_unit": 10,
            "ai_labor_price_per_unit": 5}})
        offer = await _offer_of(c, op, d, "Sent")
        r = await change(c, d, decision="authorized", reason="прати ни имейл")
        assert r.status_code == 409 and code_of(r) == "CLIENT_APPROVAL_REQUIRED"
        await op.offers.update_one({"id": offer["id"]}, {"$set": {"status": "Accepted"}})
        got = ok(await change(c, d, who="site-a", decision="authorized", reason="офертата е приета"))
        appr = got["change_decision"]["approval"]
        assert (appr["method"], appr["offer_id"], appr["qty"]) == ("accepted_offer", offer["id"], 2)
        assert "unit_price" not in str(got)                    # ръководителят не вижда цена
        stored = await op.extra_work_drafts.find_one({"id": d["id"]})
        assert stored["change_decision"]["approval"]["unit_price"] == 15
    run(monkeypatch, sc)


def test_11_a_signed_file_of_this_company_is_a_written_approval(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c, payer="client"), 201)
        bad = await change(c, d, decision="authorized", reason="подписано", approval_file_id="няма",
                           approval_method="signed_pdf")
        assert bad.status_code == 422 and code_of(bad) == "EVIDENCE_FILE_NOT_FOUND"
        bad = await change(c, d, decision="authorized", reason="подписано",
                           approval_file_id="bot4-media", approval_method="phone")
        assert bad.status_code == 422 and code_of(bad) == "APPROVAL_METHOD_INVALID"
        got = ok(await change(c, d, decision="authorized", reason="подписано",
                              approval_file_id="bot4-media", approval_method="signed_pdf"))
        assert got["change_decision"]["approval"]["file_id"] == "bot4-media"
        # одобрението е за точно това количество
        r = await c.put("/api/extra-works/%s" % d["id"], headers=hdr("owner-a"), json={"qty": 9})
        assert r.status_code == 409 and code_of(r) == "CHANGE_AUTHORIZED"
    run(monkeypatch, sc)


def test_12_an_authorised_change_is_not_moved_to_the_client_without_approval(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c, payer="beg"), 201)
        ok(await change(c, d, decision="authorized", reason="наша грешка"))
        r = await change(c, d, payer="client", reason="клиентът ще плати")
        assert r.status_code == 409 and code_of(r) == "CLIENT_APPROVAL_REQUIRED"
        assert (await op.extra_work_drafts.find_one({"id": d["id"]}))["payer"] == "beg"
        ok(await change(c, d, decision="rejected", reason="клиентът се отказа"))    # отказ — винаги
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-10
@pytest.mark.parametrize("status,code", [("Completed", 201), ("FinanciallyClosed", 409),
                                         ("Archived", 409)])
def test_13_the_final_act_is_made_before_the_financial_close(monkeypatch, status, code):
    async def sc(c, op):
        draft = await sub_act(c, ("bot4-pl", 5))
        await op.projects.update_one({"id": PRJ}, {"$set": {"status": status}})
        r = await c.post("/api/subcontractor-acts", headers=hdr("acct-a"), json={
            "package_id": "bot4-pkg", "lines": [{"package_line_id": "bot4-pl",
                                                 "current_certified_qty": 5}]})
        assert r.status_code == code, r.text[:200]
        assert (await sub_confirm(c, draft)).status_code == (200 if code == 201 else 409)
        r = await c.post("/api/subcontractor-packages", headers=hdr("acct-a"), json={
            "project_id": PRJ, "subcontractor_id": "bot4-sub", "title": "Нов"})
        assert r.status_code == code, r.text[:200]
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-02
@real
@pytest.mark.parametrize("old,new", [("Active", "Stopped"), ("Stopped", "Active"),
                                     ("Paused", "Stopped"), ("Stopped", "Paused")])
def test_14_no_way_around_the_pause_and_the_resume(monkeypatch, old, new):
    async def sc(c, op):
        await op.projects.update_one({"id": PRJ}, {"$set": {"status": old}})
        r = await c.put("/api/projects/%s" % PRJ, headers=hdr("owner-a"),
                        json={"status": new, "status_reason": "проба"})
        assert r.status_code == 409 and code_of(r) == "USE_LIFECYCLE_ENDPOINT", r.text[:200]
        # редакцията на спрян обект без смяна на статуса минава
        ok(await c.put("/api/projects/%s" % PRJ, headers=hdr("owner-a"),
                       json={"status": old, "notes": "бележка"}))
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────────── BOT4-03
@real
def test_15_a_status_key_is_for_one_request_of_one_person(monkeypatch):
    async def sc(c, op):
        async def put(who, key, **body):
            return await c.put("/api/projects/%s" % PRJ, headers=hdr(who, key), json=body)
        done = {"status": "Completed", "status_reason": "готово"}
        a = ok(await put("owner-a", "st-1", **done))
        ok(await c.post("/api/projects/%s/archive" % PRJ, headers=hdr("owner-a"),
                        json={"reason": "край"}))
        assert ok(await put("owner-a", "st-1", **done)) == a      # и след следваща промяна
        r = await put("owner-a", "st-1", **{**done, "status_reason": "друго"})
        assert r.status_code == 409 and code_of(r) == "IDEMPOTENCY_KEY_REUSED"
        assert (await put("admin-a", "st-1", **done)).status_code == 400    # чужд ключ
        assert (await op.projects.find_one({"id": PRJ}))["status"] == "Archived"
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────────── BOT4-28
def test_16_the_act_key_replays_refuses_another_body_and_is_required(monkeypatch):
    async def sc(c, op):
        async def post(key, q):
            return await c.post("/api/subcontractor-acts", headers=hdr("acct-a", key), json={
                "package_id": "bot4-pkg", "lines": [{"package_line_id": "bot4-pl",
                                                     "current_certified_qty": q}]})
        assert (await post(False, 10)).status_code == 428
        assert (await post("k1", 999)).status_code == 400              # отказан → ключът е свободен
        a = ok(await post("k2", 70), 201)
        ok(await sub_confirm(c, a))
        b = ok(await post("k2", 70), 201)            # повторение и след потвърждаването (остават 30)
        assert b["id"] == a["id"] and b["status"] == "confirmed"
        assert (await post("k2", 5)).status_code == 409
        assert await op.subcontractor_acts.count_documents({}) == 1
        acts = [e["action"] async for e in op.audit_events.find({"entity_id": a["id"]})]
        assert sorted(acts) == ["subcontract.act_confirmed", "subcontract.act_created"]
    run(monkeypatch, sc)


# ───────────────────────────────────────────────────────── BOT4-33
def test_17_the_change_key_is_required_and_a_refused_try_does_not_burn_it(monkeypatch):
    async def sc(c, op):
        d = ok(await extra(c), 201)
        r = await c.patch("/api/extra-works/%s/change" % d["id"], headers=hdr("owner-a", False),
                          json={"payer": "beg", "reason": "x"})
        assert r.status_code == 428
        body = {"decision": "authorized", "reason": "спешно"}

        async def send():
            return await c.patch("/api/extra-works/%s/change" % d["id"], headers=hdr("owner-a", "ch-1"),
                                 json=body)
        assert (await send()).status_code == 409                       # няма платец
        ok(await change(c, d, payer="beg", reason="наша грешка"))
        first, again = ok(await send()), ok(await send())
        assert first == again and len(again["payer_history"]) == 2
        body["reason"] = "друго"
        assert (await send()).status_code == 409
    run(monkeypatch, sc)
