"""
PR 4 / Р151 — downtime on the single labor line (FLOW-019 "Престой — отделен трудов и
финансов слой"; Р151, Р152, Р100).

Krum (Въпрос 100, 02.12.2026, "Сега, в PR 4"): by FLOW-019 downtime is recorded apart from the
work; at the approval of the line the approver may classify it as downtime (model: #75
``/labor-quantities/classify``); a change of the report voids the classification; downtime is
a separate cost type in the profit and in the pay run.

What is checked here:
* positive — the SiteManager of P classifies an approved line as DOWNTIME (reason, responsible
  party): the pay run row shows ``downtime_hours`` / ``downtime_amount`` apart from normal /
  overtime time, the line ``cost_type`` DOWNTIME, the earned amount UNCHANGED (one formula —
  FLOW-019: the classification does not decide the pay); P&L ``labor_cost`` unchanged and
  ``labor_components.downtime`` = the line cost (P&L == pay run); an AuditEvent FLOW-019;
* forbidden — Technician, Accountant, the worker, a SiteManager not on P, an author of the line
  (four-eyes), another tenant (404); no key → 428; no reason → 422; a not approved line → 409;
  a batched / paid line → 409; nothing is written in any of them;
* idempotency — the same key + body → the same record; another body → 409;
* correction — void → back to labor (record kept, status void, AuditEvent); re-classification
  voids the previous record (one active per line);
* a change of the line voids the classification — the reset of the approved line
  (``POST /daily-reports/{id}/reset``) voids the record (AuditEvent); a change the writer did
  not void (any field of the fingerprint) is ignored by the reader (fail closed);
* the pay run freezes the downtime part; after payment the line stays downtime in P&L.

Same harness as ``test_lab_akord_01_quantity_approval.py`` (mongomock and, with
``W0_03_REAL_MONGO_URL``, a real disposable MongoDB).

    PYTHONPATH=. pytest tests/test_pr4_downtime_r151.py -v --noconftest -p no:cacheprovider
"""
import importlib
import uuid

import pytest

import tests.test_lab_r96_rules as rules
from tests.test_fix_pay_03_payrun_flow028 import create_run, flat_line, reader
from tests.test_lab_r96_money_rules import generate, pay, pnl, row_of
from tests.test_lab_r96_rules import ORG, P, P2, W0, W1, backend, headers

__all__ = ["backend"]

OTHER = "ORG-DOWNTIME-OTHER"
LINE = "ln-dt"


def tok(uid, role, org=ORG):
    from app.deps.auth import create_token
    return {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org, "role": role})}


SM = headers("sm")
ADMIN = headers("admin")


def key():
    return {"Idempotency-Key": "dt-" + uuid.uuid4().hex}


def run(monkeypatch, backend, scenario, line_hours=8, worker=W0):
    importlib.import_module("app.services.labor_downtime_service")
    monkeypatch.setattr(rules, "ROUTERS", rules.ROUTERS + ("labor_quantities",))

    async def wrapped(c, op):
        from app.services.offline_sync import UNIQUE_INDEXES        # the startup index of this task
        for coll, keys, name, field in UNIQUE_INDEXES:
            if coll == "labor_line_classifications":
                await op[coll].create_index(keys, unique=True, name=name,
                                            partialFilterExpression={field: {"$type": "string"}})
        for uid, role in (("acc", "Accountant"), ("sm2", "SiteManager")):
            await op.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                       "email": uid + "@downtime.example", "first_name": uid, "last_name": "S"})
        await op.users.insert_one({"id": "admin-o", "org_id": OTHER, "role": "Admin", "is_active": True,
                                   "email": "admin-o@downtime.example", "first_name": "A", "last_name": "O"})
        # AUDIT-2 m6: the routes need module M4 — the other tenant has it too, so its calls
        # still reach the tenant check (404), not the module check (403)
        await op.subscriptions.insert_one({"org_id": OTHER, "plan_id": "enterprise", "status": "active"})
        if line_hours:
            await flat_line(op, LINE, worker, P, line_hours)
        return await scenario(c, op)
    return rules.run(monkeypatch, backend, wrapped)


async def classify(c, line=LINE, who=SM, k=None, reason="Липса на фронт", party="client", cost_type=None):
    body = {"line_id": line, "reason": reason, "responsible_party": party}
    if cost_type is not None:
        body["cost_type"] = cost_type
    return await c.post("/api/labor-quantities/classify", headers={**who, **(k if k is not None else key())},
                        json=body)


async def void(c, rid, who=SM, reason="Грешно отбелязан", k=None):
    return await c.post("/api/labor-quantities/classifications/%s/void" % rid,
                        headers={**who, **(k if k is not None else key())}, json={"reason": reason})


async def records(op, status=None):
    q = {"org_id": ORG}
    if status:
        q["status"] = status
    return await op.labor_line_classifications.find(q, {"_id": 0}).to_list(50)


async def actions(op):
    rows = await op.audit_events.find({"tenant_id": ORG}, {"_id": 0, "action": 1, "source_flow": 1}).to_list(500)
    return [(r["action"], r.get("source_flow")) for r in rows if r["action"].startswith("labor_line.downtime")]


async def line_view(line=LINE):
    lines = await reader().labor_lines(ORG, project_id=P)
    return next(ln for ln in lines if ln["line_id"] == line)


def report_of(row, line=LINE):
    return next(r for d in row["day_cells"] for r in d["reports"] if r["report_id"] == line)


# ═══════════════════════════════════════════════════════════════════ positive
def test_sm_classifies_an_approved_line_as_downtime_pay_run_and_pnl(monkeypatch, backend):
    async def scenario(c, op):
        before = row_of(await generate(c), W0)
        assert (before["earned_amount"], before["normal_hours"], before["downtime_hours"]) == (96, 8, 0)
        r = await classify(c)
        assert r.status_code == 200, r.text
        rec = r.json()
        assert (rec["status"], rec["cost_type"], rec["reason"], rec["responsible_party"],
                rec["classified_by"], rec["line_id"]) == ("active", "DOWNTIME", "Липса на фронт", "client", "sm", LINE)
        assert "fingerprint" not in rec and "active_slot" not in rec
        # pay run: the earned amount is the same formula; the downtime part is its own
        w = row_of(await generate(c), W0)
        assert (w["earned_amount"], w["approved_hours"]) == (96, 8)
        assert (w["normal_hours"], w["overtime_hours"], w["downtime_hours"], w["downtime_amount"],
                w["downtime_line_ids"]) == (0, 0, 8, 96, [LINE])
        rep = report_of(w)
        assert (rep["cost_type"], rep["downtime_reason"]) == ("DOWNTIME", "Липса на фронт")
        # reader / P&L: the cost stays, as a separate component
        ln = await line_view()
        assert (ln["cost_type"], ln["cost"], ln["downtime"]["reason"]) == ("DOWNTIME", 96, "Липса на фронт")
        e = await pnl(c)
        assert e["labor_cost"] == 96                               # never disappears as a cost
        comp = e["labor_components"]
        assert comp["approved_lines"]["cost"] == 96
        assert (comp["downtime"]["hours"], comp["downtime"]["cost"], comp["downtime"]["unpaid_cost"],
                comp["downtime"]["lines"]) == (8, 96, 96, 1)
        assert comp["approved_lines"]["normal_hours"] == 0         # downtime is not normal time
        assert await actions(op) == [("labor_line.downtime_classified", "FLOW-019")]
    run(monkeypatch, backend, scenario)


def test_part_of_a_day_downtime_daily_and_hourly(monkeypatch, backend):
    """W0 hourly: 6 h work + 2 h downtime (another activity) → normal 6, downtime 2 h = 24 €.
    W1 daily 110: the whole day downtime → downtime 110 €, earned 110 (unchanged)."""
    async def scenario(c, op):
        await op.employee_daily_reports.update_one({"id": LINE}, {"$set": {"hours": 6}})
        await op.employee_daily_reports.insert_one({
            "id": "ln-dt2", "org_id": ORG, "worker_id": W0, "worker_name": W0, "date": rules.TODAY,
            "project_id": P, "smr_type": "Престой", "hours": 2, "status": "APPROVED",
            "created_by": "tech", "approved_by": "admin", "created_at": rules.TODAY + "T11:00:00"})
        await flat_line(op, "ln-w1", W1, P, 8)
        assert (await classify(c, "ln-dt2")).status_code == 200
        assert (await classify(c, "ln-w1")).status_code == 200
        g = await generate(c)
        w0, w1 = row_of(g, W0), row_of(g, W1)
        assert (w0["earned_amount"], w0["normal_hours"], w0["downtime_hours"], w0["downtime_amount"]) == (96, 6, 2, 24)
        assert (w1["earned_amount"], w1["normal_hours"], w1["downtime_hours"], w1["downtime_amount"]) == (110, 0, 8, 110)
        comp = (await pnl(c))["labor_components"]
        assert (comp["downtime"]["hours"], comp["downtime"]["cost"]) == (10, 134)
        assert comp["approved_lines"]["cost"] == 206
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ forbidden
@pytest.mark.parametrize("who", ["tech", "accountant", "worker", "sm_not_on_p", "author", "other_tenant"])
def test_forbidden_callers_write_nothing(monkeypatch, backend, who):
    async def scenario(c, op):
        h, line = {"tech": headers("tech"), "accountant": tok("acc", "Accountant"),
                   "worker": headers(W0), "sm_not_on_p": tok("sm2", "SiteManager"),
                   "author": SM, "other_tenant": tok("admin-o", "Admin", OTHER)}[who], LINE
        if who == "author":           # the SiteManager of P wrote the line → four-eyes
            await op.employee_daily_reports.update_one({"id": LINE}, {"$set": {"created_by": "sm"}})
        r = await classify(c, line, who=h)
        expected = {"other_tenant": 404}.get(who, 403)
        assert r.status_code == expected, r.text
        if who == "author":
            assert "FOUR_EYES" in r.text
        assert await records(op) == []
        assert await actions(op) == []
        assert (await line_view())["cost_type"] == "LABOR"
    run(monkeypatch, backend, scenario)


def test_key_reason_and_line_state_are_checked(monkeypatch, backend):
    async def scenario(c, op):
        r = await classify(c, k={})
        assert r.status_code == 428, r.text
        r = await classify(c, reason="  ")
        assert r.status_code == 422, r.text
        r = await classify(c, cost_type="LABOR")
        assert r.status_code == 422, r.text
        r = await classify(c, party="the moon")
        assert r.status_code == 422, r.text
        await flat_line(op, "ln-sub", W1, P, 8, status="Submitted")
        r = await classify(c, "ln-sub")
        assert r.status_code == 409 and "LINE_NOT_APPROVED" in r.text, r.text
        r = await classify(c, "no-such-line")
        assert r.status_code == 404, r.text
        assert await records(op) == []
    run(monkeypatch, backend, scenario)


def test_batched_or_paid_line_is_locked(monkeypatch, backend):
    async def scenario(c, op):
        rec = (await classify(c)).json()
        r = await create_run(c, W0, 96)
        assert r.status_code == 200, r.text
        er = r.json()["employee_rows"][0]
        assert (er["downtime_hours"], er["downtime_amount"], er["downtime_line_ids"]) == (8, 96, [LINE])
        assert er["normal_hours"] == 0
        # batched → no classification change (the correction goes through the pay run)
        assert (await void(c, rec["id"])).status_code == 409
        assert (await classify(c)).status_code == 409
        mp = await c.post("/api/pay-runs/%s/mark-paid" % r.json()["id"], headers=ADMIN,
                          json={"payment_method": "cash", "payment_reference": "", "payment_note": "",
                                "account_id": "acc-lab-cash"})   # RC90 WP-04 / Р120
        assert mp.status_code == 200, mp.text
        assert (await void(c, rec["id"])).status_code == 409
        ln = await line_view()
        assert (ln["state"], ln["cost_type"], ln["cost"]) == ("paid", "DOWNTIME", 96)
        comp = (await pnl(c))["labor_components"]
        assert (comp["downtime"]["paid_cost"], comp["downtime"]["unpaid_cost"]) == (96, 0)
        slip = await op.payment_slips.find_one({"pay_run_id": r.json()["id"]}, {"_id": 0})
        assert (slip["downtime_hours"], slip["downtime_amount"]) == (8, 96)
        assert len(await records(op, "active")) == 1
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ idempotency
def test_same_key_replays_other_body_conflicts(monkeypatch, backend):
    async def scenario(c, op):
        k = key()
        r1 = await classify(c, k=k)
        r2 = await classify(c, k=k)
        assert r1.status_code == r2.status_code == 200, r2.text
        assert r2.json()["id"] == r1.json()["id"] and r2.json()["idempotent_replay"] is True
        r3 = await classify(c, k=k, reason="Друга причина")
        assert r3.status_code == 409, r3.text
        assert len(await records(op)) == 1
        assert len(await actions(op)) == 1
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════════════ correction
def test_void_and_reclassify_keep_the_history(monkeypatch, backend):
    async def scenario(c, op):
        first = (await classify(c)).json()
        second = await classify(c, reason="Неполучен материал", party="supplier", who=ADMIN)
        assert second.status_code == 200, second.text
        old = await op.labor_line_classifications.find_one({"id": first["id"]}, {"_id": 0})
        assert (old["status"], old["void_reason"], old["voided_by"]) == ("void", "reclassified", "admin")
        assert second.json()["replaces"] == [first["id"]]
        assert [r["id"] for r in await records(op, "active")] == [second.json()["id"]]
        assert (await line_view())["downtime"]["reason"] == "Неполучен материал"
        v = await void(c, second.json()["id"])
        assert v.status_code == 200, v.text
        assert (v.json()["status"], v.json()["void_reason"]) == ("void", "Грешно отбелязан")
        assert (await void(c, second.json()["id"])).status_code == 409      # already void
        assert (await void(c, second.json()["id"], reason="")).status_code == 422
        assert (await void(c, second.json()["id"], who=headers("tech"))).status_code == 403
        ln = await line_view()
        assert ln["cost_type"] == "LABOR" and "downtime" not in ln
        w = row_of(await generate(c), W0)
        assert (w["normal_hours"], w["downtime_hours"], w["downtime_amount"], w["earned_amount"]) == (8, 0, 0, 96)
        assert len(await records(op)) == 2                                    # nothing deleted
        assert [a for a, _ in await actions(op)] == [
            "labor_line.downtime_classified", "labor_line.downtime_reclassified", "labor_line.downtime_voided"]
    run(monkeypatch, backend, scenario)


def test_reset_of_the_line_voids_the_classification(monkeypatch, backend):
    async def scenario(c, op):
        rec = (await classify(c)).json()
        r = await c.post("/api/daily-reports/%s/reset" % LINE, headers=ADMIN)
        assert r.status_code == 200, r.text
        doc = await op.labor_line_classifications.find_one({"id": rec["id"]}, {"_id": 0})
        assert (doc["status"], doc["void_reason"], doc.get("active_slot")) == ("void", "line_reset", None)
        assert ("labor_line.downtime_voided", "FLOW-019") in await actions(op)
        # approved again (another approver) → plain labor, a new classification is needed
        ra = await c.post("/api/daily-reports/%s/approve" % LINE, headers=headers("owner"), json={})
        assert ra.status_code == 200, ra.text
        ln = await line_view()
        assert ln["cost_type"] == "LABOR"
        assert row_of(await generate(c), W0)["downtime_hours"] == 0
    run(monkeypatch, backend, scenario)


@pytest.mark.parametrize("field,value", [("hours", 7), ("smr_type", "Друго"), ("project_id", P2),
                                         ("approved_at", "2026-12-01T10:00:00+00:00")])
def test_a_line_change_not_voided_by_its_writer_is_ignored(monkeypatch, backend, field, value):
    """Fail closed: any change of the classified line (a writer that did not void) → the reader
    shows plain labor and the stale record as ``downtime_void``."""
    async def scenario(c, op):
        rec = (await classify(c)).json()
        await op.employee_daily_reports.update_one({"id": LINE}, {"$set": {field: value}})
        lines = await reader().labor_lines(ORG, worker_id=W0, date_from=rules.TODAY, date_to=rules.TODAY)
        ln = next(x for x in lines if x["line_id"] == LINE)
        assert ln["cost_type"] == "LABOR"
        assert ln["downtime_void"] == {"reason": "line_changed", "classification_id": rec["id"]}
        assert row_of(await generate(c), W0)["downtime_hours"] == 0
    run(monkeypatch, backend, scenario)


def test_list_screen_shows_cost_only_to_finance(monkeypatch, backend):
    async def scenario(c, op):
        await classify(c)
        r = await c.get("/api/labor-quantities/downtime", headers=SM, params={"project_id": P})
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["can_classify"], body["show_cost"], body["downtime_hours"]) == (True, False, 8)
        item = body["items"][0]
        assert (item["line_id"], item["cost_type"], len(item["history"])) == (LINE, "DOWNTIME", 1)
        assert "cost" not in item and "fingerprint" not in item["history"][0]
        r = await c.get("/api/labor-quantities/downtime", headers=tok("acc", "Accountant"), params={"project_id": P})
        assert r.status_code == 200 and r.json()["items"][0]["cost"] == 96
        assert r.json()["can_classify"] is False
        r = await c.get("/api/labor-quantities/downtime", headers=headers(W1), params={"project_id": P})
        assert r.status_code == 200 and r.json()["items"] == []            # a worker: own lines only
    run(monkeypatch, backend, scenario)
