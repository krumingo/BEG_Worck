"""
П2 step 2 (Р117, Р118, Р119; FIXES_2026-11-16 Q1–Q5) — the subcontractor payments write
through the Payment Core, are reversed through it, and every payment out checks the
firm's second-person limit.

Plan: ``docs/architecture/P2_PAYMENT_CORE_MAP_2026-11-28.md`` §2.4 (writers №18, №19),
§4.3 p.6, §4.4, §5 step 2. Canon: CLAUDE.md §2.5, §2.9, §7, §8; FLOW-006, FLOW-021.

  1. a payment / an advance: the SAME ledger row as before, written by the core, + ONE
     canonical event (source + source_ref); a replay writes nothing;
  2. reversal of a payment: ledger original ``reversed`` + one reversal row + one event,
     the module row ``reversed`` (never deleted), the package's committed cash released;
     Q1: a deduction made with it stays on the act; a second reversal → 409; finance still
     refuses the row (FG-45 409);
  3. reversal of an advance: held off the deductible advance first; Р131: a partly
     deducted advance is reversed for its undeducted part only (one counted opposite row,
     the original stays counted, the deduction stays on the act), fully deducted → 409;
     an interrupted reversal keeps it held until the same key finishes it;
  4. roles: reversal of a payment = Owner/Admin/Accountant, of an advance = Owner/
     Accountant (R39); the limit = Owner/Admin only (Q2); approve/reject = finance roles;
  5. Р118: off by default; above the limit → 202 + pending approval, nothing else written;
     never the requester's own approval; the same body + ``approval_id`` executes once;
     a refused execution gives the approval back; Р119 for reversals; Q3 advances; Q4 the
     finance module's manual payment, quick-pay and other expense; the limit change is
     audited once; tenant B sees nothing of tenant A; P2-S2-D3: the finance module's own
     reversals (DELETE /finance/payments, the allocation cancel that reverses) too.

Every scenario runs in PERMISSION_SERVICE_MODE off / shadow / enforce on a disposable LOCAL
MongoDB (``W0_03_REAL_MONGO_URL``; the package counters use aggregation updates —
``$round`` — that mongomock does not implement, as in the SUB-ADV-01 suite); without it
the scenarios are skipped with the reason.

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27017/?directConnection=true' PYTHONPATH=. pytest tests/test_p2_02_subcontractor_payment_core.py -q --noconftest -p no:cacheprovider
"""
import asyncio

import pytest

from tests.test_pay_01_payment_reversal import (  # noqa: F401  (fixtures)
    BANK_A, ORG_A, ORG_B, USERS, _Dbs, _bootstrap_indexes, _seed, hdr, mode, snap,
)
from tests.test_r0_05_pay_run_selected_only import _real_refusal


@pytest.fixture(params=[pytest.param("real", marks=pytest.mark.skipif(
    bool(_real_refusal()), reason=_real_refusal() or "ok"))])
def backend(request):
    return request.param

PKG, ACT1, ACT2 = "pkg-p2s2", "act-p2s2-1", "act-p2s2-2"
RECORDED, REVERSED = "finance.payment.recorded", "finance.payment.reversed"
A_REQ, A_OK, A_NO, A_USED = ("finance.payment_approval.requested", "finance.payment_approval.approved",
                             "finance.payment_approval.rejected", "finance.payment_approval.used")
LIMIT_CHANGED = "finance.payment_approval_limit.changed"
MODULE = ("finance_payments", "payment_allocations", "subcontractor_payments", "subcontractor_packages",
          "subcontractor_acts", "payment_approvals", "settings", "audit_events", "audit_logs")


async def _seed_sub(op):
    now = "2026-11-29T08:00:00+00:00"
    await op.subcontractor_packages.insert_one({
        "id": PKG, "org_id": ORG_A, "project_id": "prj-1", "subcontractor_id": "sub-1",
        "subcontractor_name": "Бригада Петров", "package_no": "SP-0001", "title": "Кофраж",
        "currency": "EUR", "status": "partially_certified", "contract_total": 5000,
        "certified_total": 3200, "paid_total": 0, "created_at": now})
    for act_id, total in ((ACT1, 3000), (ACT2, 200)):
        await op.subcontractor_acts.insert_one({
            "id": act_id, "org_id": ORG_A, "project_id": "prj-1", "package_id": PKG,
            "act_no": act_id, "status": "confirmed", "certified_total": total, "lines": [],
            "created_at": now})
    await op.invoices.insert_one({   # a supplier invoice: its quick-pay is a payment OUT
        "id": "inv-r1", "org_id": ORG_A, "invoice_no": "R-1", "direction": "Received",
        "kind": "Invoice", "status": "Received", "issue_date": "2026-11-01", "due_date": "2099-12-31",
        "currency": "EUR", "lines": [], "subtotal": 1000.0, "vat_percent": 0, "vat_amount": 0,
        "total": 1000.0, "paid_amount": 0, "remaining_amount": 1000.0, "counterparty_name": "Доставчик"})


def _app(monkeypatch, op, sysdb, mode):
    from fastapi import FastAPI
    import app.db as appdb
    from app.deps import auth as deps_auth, modules as deps_modules
    from app.master_data.deps import ENV_MODE
    from app.permissions import money_input, money_write
    from app.routes import finance as r_finance, payment_approvals as r_appr, subcontractors as r_sub
    from app.services import project_pnl
    from app.tenancy import guard, registry, resolver
    from app.utils import audit as u_audit

    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", mode)
    for module in (appdb, deps_auth, deps_modules, r_finance, r_sub, r_appr, project_pnl, u_audit,
                   money_input, money_write):
        monkeypatch.setattr(module, "db", op)
    monkeypatch.setattr(registry, "system_db", sysdb)
    for coll in ("tenant_registry", "tenant_memberships", "tenant_role_assignments"):
        monkeypatch.setattr(registry, coll, sysdb[coll])

    async def _get_db(tenant_id, require_operational=False):
        return op
    monkeypatch.setattr(resolver, "get_tenant_db", _get_db)
    monkeypatch.setattr(guard, "get_tenant_db", _get_db)
    app = FastAPI()
    for r in (r_finance.router, r_sub.router, r_appr.router):
        app.include_router(r, prefix="/api")
    return app


def run(monkeypatch, backend, mode, scenario):
    import httpx

    async def go():
        async with _Dbs(backend) as (op, sysdb):
            await _bootstrap_indexes(op)
            await _seed(op, sysdb)
            await _seed_sub(op)
            app = _app(monkeypatch, op, sysdb, mode)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://p2s2") as c:
                return await scenario(c, op)
    return asyncio.run(go())


# ─────────────────────────────────────────────────────────────────── helpers
def _pay_body(amount, **extra):
    return {"package_id": PKG, "act_id": ACT1, "amount": amount, "account_id": BANK_A,
            "payment_date": "2026-11-29", **extra}


async def _pay(c, amount, who="acct-a", key=None, **extra):
    return await c.post("/api/subcontractor-payments", json=_pay_body(amount, **extra), headers=hdr(who, key))


ADV_URL = "/api/subcontractor-packages/%s/advances" % PKG


async def _advance(c, amount, who="acct-a", key=None, **extra):
    return await c.post(ADV_URL, headers=hdr(who, key), json={
        "amount": amount, "reason": "Аванс по договор", "advance_date": "2026-11-29",
        "account_id": BANK_A, **extra})


async def _reverse(c, pid, who="acct-a", key=None, reason="грешна сума", **extra):
    return await c.post("/api/subcontractor-payments/%s/reversal" % pid, headers=hdr(who, key),
                        json={"reason": reason, **extra})


async def _reverse_adv(c, aid, who="acct-a", key=None, reason="авансът не е даден", **extra):
    return await c.post("%s/%s/reversal" % (ADV_URL, aid), headers=hdr(who, key),
                        json={"reason": reason, **extra})


async def _set_limit(c, limit, who="owner-a", key=None, reason="Р118: лимит на фирмата"):
    return await c.put("/api/settings/payment-approval-limit", headers=hdr(who, key),
                       json={"limit": limit, "reason": reason})


async def _decide(c, aid, verb, who, reason=None, key=None):
    body = {"reason": reason} if reason is not None else {}
    return await c.post("/api/payment-approvals/%s/%s" % (aid, verb), json=body, headers=hdr(who, key))


async def _events(op, action=None):
    flt = {"action": action} if action else {}
    return await op.audit_events.find(flt, {"_id": 0}).sort("sequence", 1).to_list(None)


async def _pkg(op):
    return await op.subcontractor_packages.find_one({"id": PKG}, {"_id": 0})


async def _rows(op, coll, **flt):
    return await op[coll].find(flt, {"_id": 0}).to_list(None)


# ═══════════════════════════════════════════════════════════════════ 1. the same row, by the core
def test_01_payment_and_advance_rows_are_written_by_the_core_unchanged(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await _pay(c, 1000, key="k-pay")
        assert r.status_code == 201, r.text
        sp = r.json()
        led = await op.finance_payments.find_one({"id": sp["finance_payment_id"]})
        # the document the module wrote before step 2: same fields, same order, _id = id
        assert set(led) == {"_id", "id", "org_id", "direction", "amount", "currency", "date", "method",
                         "account_id", "counterparty_name", "reference", "note", "project_id",
                         "subcontractor_payment_id", "created_at", "updated_at"}
        assert led["_id"] == led["id"] and led["created_at"] == sp["created_at"]
        assert (led["direction"], led["amount"], led["subcontractor_payment_id"], led["reference"],
                led["note"], led["project_id"]) == ("Outflow", 1000, sp["id"], sp["payment_no"],
                                                    "Подизпълнител/бригада плащане", "prj-1")
        evs = await _events(op, RECORDED)
        assert len(evs) == 1 and evs[0]["entity_id"] == led["id"]
        d = evs[0]["structured_diff"]
        assert d["source"] == "subcontractor_payment"
        assert d["source_ref"] == {"subcontractor_payment_id": sp["id"], "package_id": PKG, "act_id": ACT1}
        assert (evs[0]["scope_type"], evs[0]["scope_id"], evs[0]["idempotency_key"]) == ("project", "prj-1", "k-pay")
        assert len(await _rows(op, "audit_logs", action="subcontractor_payment_created")) == 1
        before = await snap(op, MODULE)
        again = await _pay(c, 1000, key="k-pay")                   # replay: nothing new
        assert again.status_code == 201 and again.json()["id"] == sp["id"]
        assert await snap(op, MODULE) == before

        r = await _advance(c, 500, key="k-adv")
        assert r.status_code == 201, r.text
        led = await op.finance_payments.find_one({"id": r.json()["finance_payment_id"]}, {"_id": 0})
        assert led["subcontractor_advance"] is True and led["note"] == "Аванс към подизпълнител: Аванс по договор"
        evs = await _events(op, RECORDED)
        assert len(evs) == 2 and evs[1]["structured_diff"]["source"] == "subcontractor_advance"
        assert (await _pkg(op))["advance_total"] == 500
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 2. reversal of a payment
def test_02_payment_reversal_through_the_core(monkeypatch, backend, mode):
    async def scenario(c, op):
        sp = (await _pay(c, 1000)).json()
        assert (await _pkg(op))["committed_paid_total"] == 1000
        r = await _reverse(c, sp["id"], key="k-rev")
        assert r.status_code == 200, r.text
        row = r.json()
        assert row["status"] == "reversed" and row["reversal_reason"] == "грешна сума"
        assert row["amount"] == 1000                                   # never edited
        led = {p["id"]: p for p in await _rows(op, "finance_payments")}
        assert len(led) == 2
        orig, rev = led[sp["finance_payment_id"]], led[row["reversal_finance_payment_id"]]
        assert orig["status"] == "reversed" and orig["amount"] == 1000
        assert rev["direction"] == "Inflow" and rev["subcontractor_payment_id"] == sp["id"]
        evs = await _events(op, REVERSED)
        assert len(evs) == 1 and evs[0]["entity_id"] == orig["id"] and evs[0]["idempotency_key"] == "k-rev"
        pkg = await _pkg(op)
        assert (pkg["paid_total"], pkg["committed_paid_total"], pkg["payable_total"]) == (0, 0, 3200)
        assert await op.subcontractor_payments.count_documents({}) == 1    # nothing deleted
        assert len(await _rows(op, "audit_logs", action="subcontractor_payment_reversed")) == 1
        # the cap is free again: the full certified amount can be paid
        assert (await _pay(c, 3000)).status_code == 201
        before = await snap(op, MODULE)
        assert (await _reverse(c, sp["id"], key="k-rev")).json() == row      # replay
        second = await _reverse(c, sp["id"])                              # a NEW key
        assert second.status_code == 409
        assert second.json()["detail"]["error_code"] == "SUBCONTRACTOR_PAYMENT_ALREADY_REVERSED"
        assert await snap(op, MODULE) == before
        # finance still refuses the module's row (FG-45)
        fin = await c.request("DELETE", "/api/finance/payments/" + sp["finance_payment_id"],
                              json={"reason": "x"}, headers=hdr("acct-a"))
        assert fin.status_code == 409
        assert fin.json()["detail"]["error_code"] == "SOURCE_MODULE_REVERSAL_REQUIRED"
        # an advance is not reversed here
        adv = (await _advance(c, 100)).json()
        r = await _reverse(c, adv["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "ADVANCE_HAS_ITS_OWN_REVERSAL"
    run(monkeypatch, backend, mode, scenario)


def test_03_reversal_keeps_the_advance_deducted_on_the_act(monkeypatch, backend, mode):
    """FIXES_2026-11-16 Q1: only the cash is reversed; the deduction stays on the act."""
    async def scenario(c, op):
        assert (await _advance(c, 1000)).status_code == 201
        r = await _pay(c, 500, advance_deducted=300)
        assert r.status_code == 201, r.text
        sp = r.json()
        assert (await _reverse(c, sp["id"])).status_code == 200
        pkg = await _pkg(op)
        assert pkg["advance_deducted_total"] == 300 and pkg["committed_paid_total"] == 300
        assert pkg["paid_total"] == 0 and pkg["advance_outstanding"] == 700
        act = await op.subcontractor_acts.find_one({"id": ACT1}, {"_id": 0})
        assert act["advance_deducted"] == 300 and len(act["advance_deductions"]) == 1
    run(monkeypatch, backend, mode, scenario)


def test_04_interrupted_payment_reversal_is_finished_by_the_same_key(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.routes import subcontractors as s
        sp = (await _pay(c, 800)).json()
        real = s._release_committed
        state = {"armed": True}

        async def crash(*a, **kw):
            if state.pop("armed", False):
                raise RuntimeError("injected crash after the ledger reversal")
            return await real(*a, **kw)
        monkeypatch.setattr(s, "_release_committed", crash)
        with pytest.raises(RuntimeError):
            await _reverse(c, sp["id"], key="k-crash")
        assert (await op.subcontractor_payments.find_one({"id": sp["id"]}))["status"] == "completed"
        r = await _reverse(c, sp["id"], key="k-crash")
        assert r.status_code == 200, r.text
        assert await op.finance_payments.count_documents({}) == 2         # one reversal row
        assert len(await _events(op, REVERSED)) == 1
        pkg = await _pkg(op)
        assert pkg["committed_paid_total"] == 0 and pkg["cap_releases"] == [sp["id"]]
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 3. reversal of an advance
def test_05_advance_reversal(monkeypatch, backend, mode):
    async def scenario(c, op):
        adv = (await _advance(c, 1000)).json()
        r = await _reverse_adv(c, adv["id"], key="k-arev")
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "reversed"
        pkg = await _pkg(op)
        assert (pkg["advance_total"], pkg["advance_outstanding"], pkg["advance_reversal_pending_total"],
                pkg["cash_out_total"]) == (0, 0, 0, 0)
        led = await op.finance_payments.find_one({"id": adv["finance_payment_id"]}, {"_id": 0})
        assert led["status"] == "reversed"
        assert len(await _events(op, REVERSED)) == 1
        # nothing left to deduct; the contract headroom is free again
        ded = await c.post("/api/subcontractor-acts/%s/advance-deduction" % ACT2, json={"amount": 100},
                           headers=hdr("acct-a"))
        assert ded.status_code == 409
        assert (await _advance(c, 5000)).status_code == 201
        # Р131: a partly deducted advance is reversed for its undeducted part (test_19)
        ded = await c.post("/api/subcontractor-acts/%s/advance-deduction" % ACT2, json={"amount": 100},
                           headers=hdr("acct-a"))
        assert ded.status_code == 201, ded.text
        big = (await _rows(op, "subcontractor_payments", kind="advance", status="completed"))[0]
        r = await _reverse_adv(c, big["id"])
        assert r.status_code == 200, r.text
        assert (r.json()["reversed_amount"], r.json()["kept_amount"]) == (4900, 100)
    run(monkeypatch, backend, mode, scenario)


def test_06_interrupted_advance_reversal_holds_the_advance(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.services import payment_core
        adv = (await _advance(c, 1000)).json()
        real = payment_core.reverse_payment
        state = {"armed": True}

        async def crash(*a, **kw):
            if state.pop("armed", False):
                raise RuntimeError("injected crash after the hold")
            return await real(*a, **kw)
        monkeypatch.setattr(payment_core, "reverse_payment", crash)
        with pytest.raises(RuntimeError):
            await _reverse_adv(c, adv["id"], key="k-ah")
        pkg = await _pkg(op)
        assert (pkg["advance_total"], pkg["advance_reversal_pending_total"]) == (0, 1000)
        # held: never deductible, and it still counts as taken against the contract (5000)
        ded = await c.post("/api/subcontractor-acts/%s/advance-deduction" % ACT2, json={"amount": 50},
                           headers=hdr("acct-a"))
        assert ded.status_code == 409
        assert (await _advance(c, 4000.01)).status_code == 409
        r = await _reverse_adv(c, adv["id"], key="k-ah")
        assert r.status_code == 200, r.text
        pkg = await _pkg(op)
        assert (pkg["advance_total"], pkg["advance_reversal_pending_total"]) == (0, 0)
        assert len(await _events(op, REVERSED)) == 1
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 4. roles
@pytest.mark.parametrize("who", ["viewer-a", "site-a", "tech-a"])
def test_07_non_finance_roles_cannot_reverse_or_decide(monkeypatch, backend, mode, who):
    async def scenario(c, op):
        sp = (await _pay(c, 100)).json()
        adv = (await _advance(c, 100)).json()
        before = await snap(op, MODULE[:-2])
        assert (await _reverse(c, sp["id"], who=who)).status_code == 403
        assert (await _reverse_adv(c, adv["id"], who=who)).status_code == 403
        assert (await _set_limit(c, 100, who=who)).status_code == 403
        assert (await _decide(c, "x", "approve", who)).status_code == 403
        assert (await c.get("/api/payment-approvals", headers=hdr(who))).status_code == 403
        assert (await c.get("/api/settings/payment-approval-limit", headers=hdr(who))).status_code == 403
        assert await snap(op, MODULE[:-2]) == before
    run(monkeypatch, backend, mode, scenario)


def test_08_advance_reversal_is_r39_and_the_limit_is_owner_admin(monkeypatch, backend, mode):
    async def scenario(c, op):
        adv = (await _advance(c, 100)).json()
        assert (await _reverse_adv(c, adv["id"], who="admin-a")).status_code == 403      # R39
        assert (await _set_limit(c, 100, who="acct-a")).status_code == 403                # Q2
        assert await op.settings.count_documents({}) == 0
        assert (await _set_limit(c, 100, who="admin-a")).status_code == 200
        assert (await _reverse_adv(c, adv["id"], who="owner-a")).status_code == 200
        sp = (await _pay(c, 50)).json()
        assert (await _reverse(c, sp["id"], who="admin-a")).status_code == 200
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 5. the limit (Р118/Р119)
def test_09_the_limit_is_off_by_default_and_its_change_is_audited_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await c.get("/api/settings/payment-approval-limit", headers=hdr("acct-a"))
        assert r.json() == {"limit": None, "enabled": False}
        assert (await _pay(c, 3000)).status_code == 201                 # off: no second person
        for bad in ({"limit": -5, "reason": "x"}, {"limit": "500", "reason": "x"}, {"limit": 500},
                    {"reason": "x"}):
            r = await c.put("/api/settings/payment-approval-limit", json=bad, headers=hdr("owner-a"))
            assert r.status_code == 422, (bad, r.text)
        assert await op.settings.count_documents({}) == 0
        r = await _set_limit(c, 500, key="k-l1")
        assert r.status_code == 200 and r.json() == {"limit": 500, "enabled": True, "changed": True}
        assert (await _set_limit(c, 500, key="k-l1")).json() == r.json()          # replay
        assert (await _set_limit(c, 500)).json()["changed"] is False             # unchanged
        assert (await _set_limit(c, None)).json() == {"limit": None, "enabled": False, "changed": True}
        evs = await _events(op, LIMIT_CHANGED)
        assert [(e["structured_diff"]["before"]["limit"], e["structured_diff"]["after"]["limit"])
                for e in evs] == [(None, 500), (500, None)]
        assert all(e["actor_id"] == "owner-a" and e["reason"] for e in evs)
    run(monkeypatch, backend, mode, scenario)


def test_10_over_the_limit_a_payment_waits_for_a_second_person(monkeypatch, backend, mode):
    async def scenario(c, op):
        await _set_limit(c, 500)
        assert (await _pay(c, 500)).status_code == 201                  # AT the limit: no
        base = await snap(op, ("finance_payments", "subcontractor_payments", "subcontractor_packages"))
        r = await _pay(c, 600, key="k-big")
        assert r.status_code == 202, r.text
        body = r.json()
        appr = body["approval"]
        assert body["approval_required"] is True and appr["status"] == "pending"
        assert (appr["amount"], appr["requested_by"], appr["limit"]) == (600, "acct-a", 500)
        assert await snap(op, ("finance_payments", "subcontractor_payments", "subcontractor_packages")) == base
        again = await _pay(c, 600, key="k-big")                          # replay: the same 202
        assert again.status_code == 202 and again.json()["approval"]["id"] == appr["id"]
        assert await op.payment_approvals.count_documents({}) == 1
        # not approved yet → refused; own approval → refused
        r = await _pay(c, 600, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_NOT_APPROVED"
        r = await _decide(c, appr["id"], "approve", "acct-a")
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_SAME_PERSON"
        r = await _decide(c, appr["id"], "approve", "owner-a", key="k-ok")
        assert r.status_code == 200 and r.json()["status"] == "approved"
        assert (await _decide(c, appr["id"], "approve", "owner-a", key="k-ok")).json()["status"] == "approved"
        r = await _decide(c, appr["id"], "reject", "admin-a", reason="не")
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_NOT_PENDING"
        # another body with the approval → mismatch, nothing written
        r = await _pay(c, 700, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_MISMATCH"
        # the same request + approval_id → paid, once
        r = await _pay(c, 600, key="k-exec", approval_id=appr["id"])
        assert r.status_code == 201, r.text
        sp = r.json()
        assert sp["approval_id"] == appr["id"]
        assert (await _pay(c, 600, key="k-exec", approval_id=appr["id"])).json()["id"] == sp["id"]
        r = await _pay(c, 600, approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_ALREADY_USED"
        stored = await op.payment_approvals.find_one({"id": appr["id"]}, {"_id": 0})
        assert (stored["status"], stored["decided_by"], stored["used_by"]) == ("used", "owner-a", "acct-a")
        assert [len(await _events(op, a)) for a in (A_REQ, A_OK, A_USED)] == [1, 1, 1]
        rec = [e for e in await _events(op, RECORDED) if e["entity_id"] == sp["finance_payment_id"]]
        assert len(rec) == 1 and rec[0]["approval_id"] == appr["id"]
        listed = (await c.get("/api/payment-approvals?status=used", headers=hdr("acct-a"))).json()
        assert [a["id"] for a in listed] == [appr["id"]]
    run(monkeypatch, backend, mode, scenario)


def test_11_reject_and_a_refused_execution_gives_the_approval_back(monkeypatch, backend, mode):
    async def scenario(c, op):
        await _set_limit(c, 500)
        a1 = (await _pay(c, 600)).json()["approval"]
        r = await _decide(c, a1["id"], "reject", "acct-a")              # reason required
        assert r.status_code == 422
        assert (await _decide(c, a1["id"], "reject", "owner-a", reason="не е договорено")).json()["status"] == "rejected"
        r = await _pay(c, 600, approval_id=a1["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_NOT_APPROVED"
        assert len(await _events(op, A_NO)) == 1
        # an approved payment above the certified cap: refused, approval approved again
        a2 = (await _pay(c, 3300)).json()["approval"]
        await _decide(c, a2["id"], "approve", "owner-a")
        r = await _pay(c, 3300, approval_id=a2["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "PAYMENT_EXCEEDS_CERTIFIED"
        assert (await op.payment_approvals.find_one({"id": a2["id"]}))["status"] == "approved"
        assert await op.finance_payments.count_documents({}) == 0
    run(monkeypatch, backend, mode, scenario)


def test_12_advances_and_reversals_above_the_limit(monkeypatch, backend, mode):
    """Q3: an advance above the limit waits; Р119: so does a reversal above it."""
    async def scenario(c, op):
        sp = (await _pay(c, 800)).json()                 # paid before the limit was on
        await _set_limit(c, 500)
        r = await _advance(c, 600)
        assert r.status_code == 202 and r.json()["approval"]["action"] == "finance.subcontractor_advance.create"
        assert (await _pkg(op)).get("advance_pending_total") in (None, 0)
        r = await _reverse(c, sp["id"])
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert appr["subject"]["type"] == "subcontractor_payment_reversal"
        assert (await op.finance_payments.find_one({"id": sp["finance_payment_id"]})).get("status") != "reversed"
        await _decide(c, appr["id"], "approve", "admin-a")
        r = await _reverse(c, sp["id"], approval_id=appr["id"])
        assert r.status_code == 200, r.text
        assert r.json()["reversal_approval_id"] == appr["id"]
        ev = (await _events(op, REVERSED))[0]
        assert ev["structured_diff"]["approval_id"] == appr["id"]
        small = (await _pay(c, 400)).json()                              # below: no second person
        assert (await _reverse(c, small["id"])).status_code == 200
    run(monkeypatch, backend, mode, scenario)


def test_13_finance_payments_out_check_the_same_limit(monkeypatch, backend, mode):
    """Q4: manual payment, quick-pay of a supplier invoice and other expense."""
    async def scenario(c, op):
        await _set_limit(c, 500)
        manual = {"direction": "Outflow", "amount": 600, "date": "2026-11-29", "method": "BankTransfer",
                  "account_id": BANK_A, "counterparty_name": "Доставчик"}
        r = await c.post("/api/finance/payments", json=manual, headers=hdr("acct-a", "k-m"))
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        again = await c.post("/api/finance/payments", json=manual, headers=hdr("acct-a", "k-m"))
        assert again.status_code == 202 and again.json()["approval"]["id"] == appr["id"]
        inflow = dict(manual, direction="Inflow")
        assert (await c.post("/api/finance/payments", json=inflow, headers=hdr("acct-a"))).status_code == 201
        assert await op.finance_payments.count_documents({"direction": "Outflow"}) == 0
        await _decide(c, appr["id"], "approve", "owner-a")
        r = await c.post("/api/finance/payments", json=dict(manual, approval_id=appr["id"]), headers=hdr("acct-a"))
        assert r.status_code == 201, r.text

        qp = {"amount": 600, "method": "BankTransfer", "account_id": BANK_A}
        r = await c.post("/api/finance/invoices/inv-r1/payments", json=qp, headers=hdr("acct-a", "k-q"))
        assert r.status_code == 202, r.text
        qa = r.json()["approval"]
        assert await op.payment_allocations.count_documents({}) == 0
        await _decide(c, qa["id"], "approve", "admin-a")
        r = await c.post("/api/finance/invoices/inv-r1/payments", json=dict(qp, approval_id=qa["id"]),
                         headers=hdr("acct-a"))
        assert r.status_code == 201, r.text
        assert (await op.invoices.find_one({"id": "inv-r1"}))["paid_amount"] == 600
        # an issued invoice: money IN, no second person
        r = await c.post("/api/finance/invoices/inv-a1/payments", json={"amount": 90, "method": "BankTransfer",
                                                                        "account_id": BANK_A},
                         headers=hdr("acct-a"))
        assert r.status_code == 201, r.text

        oe = {"project_id": "prj-1", "amount": 501, "method": "Cash"}
        r = await c.post("/api/finance/other-expense", json=oe, headers=hdr("acct-a"))
        assert r.status_code == 202, r.text
        assert [a["status"] for a in sorted((await c.get("/api/payment-approvals", headers=hdr("acct-a"))).json(),
                                            key=lambda a: a["requested_at"])] == ["used", "used", "pending"]
    run(monkeypatch, backend, mode, scenario)


def test_14_tenant_b_sees_and_decides_nothing_of_tenant_a(monkeypatch, backend, mode):
    async def scenario(c, op):
        await _set_limit(c, 500)
        appr = (await _pay(c, 600)).json()["approval"]
        assert (await c.get("/api/payment-approvals", headers=hdr("admin-b"))).json() == []
        assert (await c.get("/api/settings/payment-approval-limit", headers=hdr("admin-b"))).json()["limit"] is None
        r = await _decide(c, appr["id"], "approve", "admin-b")
        assert r.status_code == 404
        sp = (await _pay(c, 100)).json()
        assert (await _reverse(c, sp["id"], who="admin-b")).status_code == 404
        assert (await op.payment_approvals.find_one({"id": appr["id"]}))["status"] == "pending"
    run(monkeypatch, backend, mode, scenario)


def test_15_reversal_needs_reason_and_key(monkeypatch, backend, mode):
    async def scenario(c, op):
        sp = (await _pay(c, 100)).json()
        before = await snap(op, MODULE)
        assert (await _reverse(c, sp["id"], reason="")).status_code == 422
        assert (await _reverse(c, sp["id"], key=False)).status_code == 428
        assert await snap(op, MODULE) == before
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 6. static: routes, catalog
#: The money-write routes of П2 step 2 → their action (checked here; SEC-01-C01's route scan
#: imports this table, as it does for SUB-ADV-01 and OFF-02).
P2S2_WRITE_ROUTES = {
    ("POST", "/api/subcontractor-payments/{payment_id}/reversal"): "finance.subcontractor_payment_reversal.execute",
    ("POST", "/api/subcontractor-packages/{pkg_id}/advances/{advance_id}/reversal"):
        "finance.subcontractor_advance_reversal.execute",
    ("PUT", "/api/settings/payment-approval-limit"): "finance.payment_approval_limit.update",
    ("POST", "/api/payment-approvals/{approval_id}/approve"): "finance.payment_approval.approve",
    ("POST", "/api/payment-approvals/{approval_id}/reject"): "finance.payment_approval_reject.execute",
}
P2S2_READ_ROUTES = {
    ("GET", "/api/settings/payment-approval-limit"): "finance.payment_approval_limit.read",
    ("GET", "/api/payment-approvals"): "finance.payment_approval.read",
}
P2S2_HOLDERS = {
    "finance.subcontractor_payment_reversal.execute": {"owner", "admin", "accountant"},
    "finance.subcontractor_advance_reversal.execute": {"owner", "accountant"},              # R39
    "finance.payment_approval_limit.update": {"owner", "admin"},                   # Q2
    "finance.payment_approval.approve": {"owner", "admin", "accountant"},          # Р118
    "finance.payment_approval_reject.execute": {"owner", "admin", "accountant"},
    "finance.payment_approval_limit.read": {"owner", "admin", "accountant"},
    "finance.payment_approval.read": {"owner", "admin", "accountant"},
}


def _served():
    import inspect
    import server
    out = {}
    for route in server.app.routes:
        for method in getattr(route, "methods", None) or ():
            out[(method, route.path)] = route
    return out, inspect


def test_16_every_step2_route_checks_its_action_first_and_takes_the_key():
    routes, inspect = _served()
    for key, action in {**P2S2_WRITE_ROUTES, **P2S2_READ_ROUTES}.items():
        route = routes[key]
        first = route.dependant.dependencies[0].call
        assert getattr(first, "sec01_action", None) == action, key
        assert hasattr(first, "sec02_action") == (key in P2S2_READ_ROUTES), key
        if key in P2S2_WRITE_ROUTES:
            assert "idempotency_key" in inspect.signature(route.endpoint).parameters, key


def test_17_the_catalog_holders():
    from app.permissions.catalog import ACTIONS, PERMISSION_MATRIX, is_significant_action
    for action, expected in P2S2_HOLDERS.items():
        assert action in ACTIONS, action
        assert {r for r, acts in PERMISSION_MATRIX.items() if action in acts} == expected, action
    assert all(is_significant_action(a) for a in P2S2_WRITE_ROUTES.values())   # denials audited
    from app.tenancy.ownership import ORG_KEYED
    from app.tenancy.ownership import FAMILY_PAYMENTS
    assert ORG_KEYED["payment_approvals"] == FAMILY_PAYMENTS


def test_18_the_ledger_writes_of_the_module_are_the_cores():
    """П2 step 2 (Р117): subcontractors.py writes no ledger row itself; its payment, advance
    and reversal go through record_payment / reverse_payment of the Payment Core."""
    import inspect
    from app.routes import subcontractors as s
    src = inspect.getsource(s)
    assert "finance_payments.insert" not in src and "finance_payments.update" not in src
    assert src.count("payment_core.record_payment(") == 2
    assert "payment_core.reverse_payment(" in inspect.getsource(s._reverse_module_row)
    assert "owner_module=\"subcontractor\"" in inspect.getsource(s._reverse_module_row)


# ═══════════════════════════════════════════════════════════════════ 7. Р131 partial advance reversal
DED_URL = "/api/subcontractor-acts/%s/advance-deduction"


async def _deduct(c, act, amount):
    r = await c.post(DED_URL % act, json={"amount": amount}, headers=hdr("acct-a"))
    assert r.status_code == 201, r.text


def test_19_partly_deducted_advance_reverses_only_the_remainder(monkeypatch, backend, mode):
    """Р131 (Q78): advance 1000, 400 deducted → the reversal row is 600, the advance is closed
    for further deduction, the 400 stay on the act. Idempotent, audited, nothing deleted."""
    async def scenario(c, op):
        adv = (await _advance(c, 1000)).json()
        await _deduct(c, ACT1, 400)
        r = await _reverse_adv(c, adv["id"], key="k-part")
        assert r.status_code == 200, r.text
        row = r.json()
        assert (row["status"], row["reversed_amount"], row["kept_amount"], row["amount"]) == \
            ("reversed", 600, 400, 1000)
        led = {p["id"]: p for p in await _rows(op, "finance_payments")}
        assert len(led) == 2
        orig, part = led[adv["finance_payment_id"]], led[row["reversal_finance_payment_id"]]
        assert "status" not in orig and orig["amount"] == 1000            # still counts, not edited
        assert orig["partially_reversed_amount"] == 600
        assert (part["direction"], part["amount"], part["partial_reversal_of"]) == ("Inflow", 600, orig["id"])
        assert "status" not in part and part["subcontractor_payment_id"] == adv["id"]
        evs = await _events(op, "finance.payment.partially_reversed")
        assert len(evs) == 1 and evs[0]["structured_diff"]["kept_amount"] == 400
        assert await _events(op, REVERSED) == []
        pkg = await _pkg(op)
        assert (pkg["advance_total"], pkg["advance_deducted_total"], pkg["advance_outstanding"],
                pkg["advance_reversal_pending_total"], pkg["cash_out_total"]) == (400, 400, 0, 0, 400)
        act = await op.subcontractor_acts.find_one({"id": ACT1}, {"_id": 0})
        assert act["advance_deducted"] == 400                              # stays on the act
        r = await c.post(DED_URL % ACT2, json={"amount": 1}, headers=hdr("acct-a"))
        assert r.status_code == 409                                         # closed for deduction
        before = await snap(op, MODULE)
        assert (await _reverse_adv(c, adv["id"], key="k-part")).json() == row      # replay: one row
        again = await _reverse_adv(c, adv["id"])
        assert again.status_code == 409
        assert await snap(op, MODULE) == before
        fin = await c.request("DELETE", "/api/finance/payments/" + part["id"], json={"reason": "x"},
                              headers=hdr("acct-a"))
        assert fin.status_code == 409          # FG-45: the module's row, also the partial one
        assert await op.subcontractor_payments.count_documents({}) == 1
    run(monkeypatch, backend, mode, scenario)


def test_20_fully_deducted_advance_has_nothing_to_reverse(monkeypatch, backend, mode):
    async def scenario(c, op):
        adv = (await _advance(c, 1000)).json()
        await _deduct(c, ACT1, 1000)
        before = await snap(op, MODULE)
        r = await _reverse_adv(c, adv["id"])
        assert r.status_code == 409
        d = r.json()["detail"]
        assert d["error_code"] == "ADVANCE_FULLY_DEDUCTED" and "няма какво" in d["message"]
        assert await snap(op, MODULE) == before
    run(monkeypatch, backend, mode, scenario)


def test_21_partial_reversal_checks_the_limit_on_the_part(monkeypatch, backend, mode):
    """Р119 on the 600 reversed, not on the 1000 of the advance."""
    async def scenario(c, op):
        adv = (await _advance(c, 1000)).json()
        await _deduct(c, ACT1, 400)
        await _set_limit(c, 650)
        r = await _reverse_adv(c, adv["id"])
        assert r.status_code == 200, r.text                  # 600 ≤ 650: no second person
        await _set_limit(c, None)
        adv2 = (await _advance(c, 1000)).json()
        await _set_limit(c, 500)
        before = await snap(op, ("finance_payments", "subcontractor_payments", "subcontractor_packages"))
        r = await _reverse_adv(c, adv2["id"], key="k-p2")
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert appr["amount"] == 1000 and appr["subject"]["kept_on_acts"] == 0
        assert await snap(op, ("finance_payments", "subcontractor_payments", "subcontractor_packages")) == before
        await _deduct(c, ACT1, 300)               # the part changes → the approval no longer fits
        await _decide(c, appr["id"], "approve", "owner-a")
        r = await _reverse_adv(c, adv2["id"], approval_id=appr["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_MISMATCH"
        r = await _reverse_adv(c, adv2["id"])
        assert r.status_code == 202 and r.json()["approval"]["amount"] == 700
        a2 = r.json()["approval"]
        await _decide(c, a2["id"], "approve", "admin-a")
        r = await _reverse_adv(c, adv2["id"], approval_id=a2["id"])
        assert r.status_code == 200 and r.json()["reversed_amount"] == 700, r.text
    run(monkeypatch, backend, mode, scenario)


def test_22_interrupted_partial_reversal_finishes_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.services import payment_core
        adv = (await _advance(c, 1000)).json()
        await _deduct(c, ACT1, 400)
        real = payment_core.reverse_payment_part
        state = {"armed": True}

        async def crash(*a, **kw):
            res = await real(*a, **kw)
            if state.pop("armed", False):
                raise RuntimeError("injected crash after the partial row")
            return res
        monkeypatch.setattr(payment_core, "reverse_payment_part", crash)
        with pytest.raises(RuntimeError):
            await _reverse_adv(c, adv["id"], key="k-pc")
        r = await _reverse_adv(c, adv["id"], key="k-pc")
        assert r.status_code == 200 and r.json()["reversed_amount"] == 600, r.text
        assert await op.finance_payments.count_documents({}) == 2
        assert len(await _events(op, "finance.payment.partially_reversed")) == 1
        assert (await _pkg(op))["advance_reversal_pending_total"] == 0
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.parametrize("who", ["admin-a", "viewer-a", "site-a"])
def test_23_partial_reversal_forbidden_roles(monkeypatch, backend, mode, who):
    async def scenario(c, op):
        adv = (await _advance(c, 1000)).json()
        await _deduct(c, ACT1, 400)
        before = await snap(op, MODULE[:-2])
        assert (await _reverse_adv(c, adv["id"], who=who)).status_code == 403      # R39
        assert await snap(op, MODULE[:-2]) == before
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════════ 8. P2-S2-D3 finance reversals
async def _fin_pay(c, amount, direction="Outflow"):
    r = await c.post("/api/finance/payments", headers=hdr("acct-a"), json={
        "direction": direction, "amount": amount, "date": "2026-11-29", "method": "BankTransfer",
        "account_id": BANK_A, "counterparty_name": "X"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_24_finance_payment_reversal_above_the_limit_waits(monkeypatch, backend, mode):
    async def scenario(c, op):
        big, small = await _fin_pay(c, 600), await _fin_pay(c, 400, "Inflow")
        await _set_limit(c, 500)
        url = "/api/finance/payments/"
        assert (await c.request("DELETE", url + small, json={"reason": "грешка"},
                                headers=hdr("acct-a"))).status_code == 200          # below
        before = await snap(op, ("finance_payments", "payment_allocations"))
        r = await c.request("DELETE", url + big, json={"reason": "грешка"}, headers=hdr("acct-a", "k-d"))
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert (appr["action"], appr["amount"], appr["subject"]["payment_id"]) == ("finance.payment.reverse", 600, big)
        again = await c.request("DELETE", url + big, json={"reason": "грешка"}, headers=hdr("acct-a", "k-d"))
        assert again.status_code == 202 and again.json()["approval"]["id"] == appr["id"]
        assert await snap(op, ("finance_payments", "payment_allocations")) == before
        r = await c.request("DELETE", url + big, json={"reason": "грешка", "approval_id": appr["id"]},
                            headers=hdr("acct-a"))
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_NOT_APPROVED"
        assert (await _decide(c, appr["id"], "approve", "acct-a")).status_code == 409    # same person
        await _decide(c, appr["id"], "approve", "owner-a")
        r = await c.request("DELETE", url + big, json={"reason": "друго", "approval_id": appr["id"]},
                            headers=hdr("acct-a"))
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "APPROVAL_MISMATCH"
        r = await c.request("DELETE", url + big, json={"reason": "грешка", "approval_id": appr["id"]},
                            headers=hdr("acct-a", "k-d2"))
        assert r.status_code == 200, r.text
        assert (await op.finance_payments.find_one({"id": big}))["status"] == "reversed"
        ev = [e for e in await _events(op, REVERSED) if e["entity_id"] == big]
        assert len(ev) == 1 and ev[0]["structured_diff"]["approval_id"] == appr["id"]
        assert (await op.payment_approvals.find_one({"id": appr["id"]}))["status"] == "used"
    run(monkeypatch, backend, mode, scenario)


def test_25_allocation_cancel_that_reverses_checks_the_limit(monkeypatch, backend, mode):
    async def scenario(c, op):
        qp = await c.post("/api/finance/invoices/inv-a1/payments", headers=hdr("acct-a"),
                          json={"amount": 90, "method": "BankTransfer", "account_id": BANK_A})
        assert qp.status_code == 201, qp.text
        alloc, pid = qp.json()["allocation_id"], qp.json()["payment_id"]
        # a payment split over two invoices: cancelling ONE allocation reverses nothing
        two = await _fin_pay(c, 80, "Inflow")
        r = await c.post("/api/finance/payments/%s/allocate" % two, headers=hdr("acct-a"),
                         json={"allocations": [{"invoice_id": "inv-a2", "amount": 30},
                                               {"invoice_id": "inv-a1", "amount": 10}]})
        assert r.status_code == 200, r.text
        a2 = [a for a in r.json()["allocations"] if a["invoice_id"] == "inv-a2"][0]["id"]
        await _set_limit(c, 50)
        url = "/api/finance/invoices/%s/payments/%s"
        assert (await c.request("DELETE", url % ("inv-a2", a2), json={"reason": "грешка"},
                                headers=hdr("acct-a"))).status_code == 200
        before = await snap(op, ("finance_payments", "payment_allocations", "invoices"))
        r = await c.request("DELETE", url % ("inv-a1", alloc), json={"reason": "грешка"},
                            headers=hdr("acct-a", "k-c"))
        assert r.status_code == 202, r.text
        appr = r.json()["approval"]
        assert (appr["action"], appr["amount"], appr["subject"]["allocation_id"]) == \
            ("finance.allocation.cancel", 90, alloc)
        assert await snap(op, ("finance_payments", "payment_allocations", "invoices")) == before
        await _decide(c, appr["id"], "approve", "admin-a")
        r = await c.request("DELETE", url % ("inv-a1", alloc), json={"reason": "грешка", "approval_id": appr["id"]},
                            headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
        assert (await op.finance_payments.find_one({"id": pid}))["status"] == "reversed"
        assert (await op.payment_allocations.find_one({"id": alloc}))["status"] == "cancelled"
    run(monkeypatch, backend, mode, scenario)
