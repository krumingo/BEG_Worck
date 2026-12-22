"""
RC90 fix-r4-02 — GET /api/org/objects-cash did not finish in 300 s on the test data (:8091,
22.12.2026: 119 objects, 5 539 reports, 2 292 invoices): every object read its own invoices,
reports, payments … and ``invoices_to_allocate`` (two reads per supplier invoice) ran once per
object — 270 000 database calls on a tenant of that size.

Now one ``org_batch`` per request: each per-object read is answered from ONE company-wide read
of the same collection with the same conditions (``app/services/org_batch.py``), and the
invoices to allocate are read once. The tests:

* the screen is the SAME with and without the batch, on a tenant with every kind of record
  the screen reads (old and new reports, advances and offsets, embedded and deprecated
  invoice lines, site receipts, contracts, subcontractors, requests, pending expenses);
* a CEILING on the number of database calls that does not grow with the number of objects
  (the time alone proves nothing on a fast PC);
* the batched invoice states and ``invoices_to_allocate`` equal the per-invoice reads.

    PYTHONPATH=. pytest tests/test_rc90_fix4_02_objects_cash.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import contextlib

from tests import rc90_r4_scale as sc
from tests.test_lab_r96_rules import _Db, _patch_db, backend

__all__ = ["backend"]

#: the database calls of the whole screen, whatever the number of objects (measured: 103 on
#: 120 objects, 6 082 before the fix — about 50 per object)
CALL_CEILING = 130
SMALL = dict(n_workers=12, n_reports=500, n_received=160, n_issued=24, n_items=60, n_moves=300)


def _no_batch(monkeypatch):
    from app.services import org_batch

    @contextlib.asynccontextmanager
    async def none(_org_id):
        yield None
    monkeypatch.setattr(org_batch, "org_batch", none)


def _tenant(db):
    from app.tenancy.data_access import TenantData
    return TenantData.for_user(db, {"id": "owner", "org_id": sc.ORG, "role": "Owner"})


def _run(monkeypatch, backend, body, *, n_projects=30, counting=False):
    async def main():
        async with _Db(backend) as op:
            await sc.seed(op, n_projects=n_projects, **SMALL)
            db = sc.CountingDb(op) if counting else op
            with monkeypatch.context() as m:    # undone after each database: a test may make two
                _patch_db(m, db)
                return await body(db)
    return asyncio.run(main())


def _screen(res):
    res = dict(res)
    res.pop("generated_at", None)
    return res


def test_the_screen_is_the_same_with_and_without_the_batch(monkeypatch, backend):
    async def body(db):
        from app.services import project_dashboard as pd
        batched = await pd.objects_cash(_tenant(db), sc.ORG)
        with monkeypatch.context() as m:
            _no_batch(m)
            one_by_one = await pd.objects_cash(_tenant(db), sc.ORG)
        assert _screen(batched) == _screen(one_by_one)
        # the tenant really has the kinds of records the comparison is about
        assert len(batched["projects"]) == 30
        kinds = {r["kind"] for r in batched["cash"]["outside"]}
        assert {"salary", "supplier", "contract", "subcontractor"} <= kinds, kinds
        for kind in ("contract", "salary"):
            listed = await pd.objects_cash(_tenant(db), sc.ORG, with_records=kind)
            with monkeypatch.context() as m:
                _no_batch(m)
                assert listed == await pd.objects_cash(_tenant(db), sc.ORG, with_records=kind)
    _run(monkeypatch, backend, body)


def test_the_database_calls_do_not_grow_with_the_objects(monkeypatch, backend):
    def calls(n_projects, batched=True):
        async def body(db):
            from app.services import project_dashboard as pd
            db.counter.clear()
            if batched:
                await pd.objects_cash(_tenant(db), sc.ORG)
            else:
                with monkeypatch.context() as m:
                    _no_batch(m)
                    await pd.objects_cash(_tenant(db), sc.ORG)
            return db.total()
        return _run(monkeypatch, backend, body, n_projects=n_projects, counting=True)

    few, many = calls(10), calls(40)
    assert few <= CALL_CEILING and many <= CALL_CEILING, (few, many)
    assert many - few <= 5, (few, many)          # a constant, not per object
    # the check can fail: one by one the same screen makes about 50 calls per object
    assert calls(10, batched=False) > 3 * CALL_CEILING


def test_batched_invoice_states_equal_the_per_invoice_reads(monkeypatch, backend):
    async def body(db):
        from app.services import invoice_allocation as ia
        t = _tenant(db)
        ids = [i["id"] async for i in t.invoices.find({"direction": "Received"}, {"_id": 0, "id": 1})]
        batched = await ia.invoice_allocation_states(t, ids + ["no-such-invoice"])
        for iid in ids + ["no-such-invoice"]:
            assert batched[iid] == await ia.invoice_allocation_state(t, iid), iid
    _run(monkeypatch, backend, body)


def test_invoices_to_allocate_equals_the_per_invoice_reads(monkeypatch, backend):
    async def body(db):
        from app.services import invoice_allocation as ia
        t = _tenant(db)
        # stored DQ issues on some pending invoices (two copies of one: the first one counts)
        pend = [i["id"] async for i in t.invoices.find({"direction": "Received"}, {"_id": 0, "id": 1})][:40:4]
        await db.dq_issues.insert_many([
            {"id": "dq-invoice-allocation-%s" % i, "org_id": sc.ORG, "status": "open",
             "type": ia.DQ_TYPE, "opened_at": "2026-01-01T00:00:00+00:00", "copy": 1} for i in pend]
            + [{"id": "dq-invoice-allocation-%s" % pend[0], "org_id": sc.ORG, "status": "open",
                "opened_at": "2026-02-01T00:00:00+00:00", "copy": 2}])
        from datetime import datetime, timezone
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        got = await ia.invoices_to_allocate(t, sc.ORG, now=now)
        assert got == await _reference_to_allocate(t, now), "batched ≠ per invoice"
        assert any(r["dq_issue"].get("copy") == 1 for r in got)
        assert len(got) > 10
    _run(monkeypatch, backend, body)


async def _reference_to_allocate(tenant, now):
    """``invoices_to_allocate`` as it was before fix-r4-02 (rc90/int 17d8ec592): one state and
    one DQ read per invoice."""
    from app.services import invoice_allocation as ia
    days = await ia.deadline_days(tenant)
    out = []
    async for inv in tenant.invoices.find(
            {"org_id": sc.ORG, "status": {"$ne": "Cancelled"}, "direction": "Received"},
            {"_id": 0, "id": 1, "invoice_no": 1, "issue_date": 1, "counterparty_name": 1,
             "total": 1, "status": 1, "direction": 1, "allocations": 1, "project_id": 1,
             "created_at": 1}):
        state = await ia.invoice_final_state(tenant, inv)
        if state["status"] == ia.ALLOCATED:
            continue
        stored = await tenant.dq_issues.find_one(
            {"id": f"dq-invoice-allocation-{inv['id']}", "status": "open"}, {"_id": 0})
        issue = stored or {"id": None, "type": ia.DQ_TYPE, "title": ia.DQ_TITLE, "status": "open",
                           "owner_role": ia.DQ_OWNER_ROLE, "opened_at": inv.get("created_at"),
                           "deadline_days": days, "stored": False}
        issue = {**issue, "deadline_days": days, **ia._escalation(issue.get("opened_at"), days, now)}
        dests = ia.header_destinations(inv)
        inv.pop("allocations", None)
        out.append({**inv, "allocation_status": state["status"], "header_destinations": dests,
                    "pending_lines": state["pending_lines"], "dq_issue": issue})
    return out


def test_rows_given_out_by_the_batch_are_copies(monkeypatch, backend):
    """A caller that changes its rows (``scale_line_amounts``, ``inv.pop``) never changes what the
    next object reads."""
    async def body(db):
        from app.services import org_batch
        t = _tenant(db)
        async with org_batch.org_batch(sc.ORG):
            q = {"project_id": "r4-p000"}
            first = await org_batch.find_eq(t, "offers", q, {"_id": 0}, base={}, path="project_id",
                                            value="r4-p000")
            first[0]["lines"][0]["qty"] = -1
            first[0].pop("subtotal")
            again = await org_batch.find_eq(t, "offers", q, {"_id": 0}, base={}, path="project_id",
                                            value="r4-p000")
            assert again == await t.offers.find(q, {"_id": 0}).to_list(None)
            assert again[0]["lines"][0]["qty"] != -1 and "subtotal" in again[0]
    _run(monkeypatch, backend, body, n_projects=4)
