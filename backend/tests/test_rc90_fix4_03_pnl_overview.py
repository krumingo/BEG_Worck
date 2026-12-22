"""
RC90 fix-r4-03 — GET /api/org/pnl-overview took 63 s and /api/org/pnl-attribution 95 s on the
test data (:8091, 22.12.2026): both ran ``compute_project_pnl`` per object, ~45 database calls
each. Both now run inside ONE ``org_batch`` (fix-r4-02): every per-object read is answered
from one company-wide read; the overhead pointers are still read BEFORE the allocation rows
(OH74-05), once per request.

* both screens are the SAME with and without the batch, on a tenant with every kind of record
  the P&L reads (incl. published and staged overhead allocations, legacy overhead rows,
  offered missing SMR);
* their database calls do not grow with the number of objects.

    PYTHONPATH=. pytest tests/test_rc90_fix4_03_pnl_overview.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import contextlib

from tests import rc90_r4_scale as sc
from tests.test_lab_r96_rules import _Db, _patch_db, backend

__all__ = ["backend"]

#: measured on 120 objects: 51 (overview) / 50 (attribution); 4 945 / 5 495 before the fix
CALL_CEILING = 90
SMALL = dict(n_workers=12, n_reports=500, n_received=160, n_issued=24, n_items=60, n_moves=300)
OWNER = {"id": "owner", "org_id": sc.ORG, "role": "Owner"}


async def _overhead(op, projects):
    """Published OH-01 allocations (pointer), a staged batch (no pointer: never current), a
    pre-OH-01 row (no batch id), legacy ``project_overhead_alloc`` rows, offered missing SMR."""
    snaps = [{"id": "oh-s-%02d" % m, "org_id": sc.ORG, "period_start": "2026-%02d-01" % m,
              "period_end": "2026-%02d-28" % m} for m in (3, 4, 5)]
    await op.overhead_snapshots.insert_many(snaps)
    await op.overhead_period_locks.insert_many([
        {"_id": "%s|2026-%02d-01..2026-%02d-28" % (sc.ORG, m, m), "org_id": sc.ORG,
         "name": "2026-%02d-01..2026-%02d-28" % (m, m), "current_allocation_batch_id": "b-%02d" % m}
        for m in (3, 4)])
    rows = []
    for i, p in enumerate(projects):
        for m in (3, 4):
            rows.append({"id": "oh-%s-%d" % (p, m), "org_id": sc.ORG, "project_id": p,
                         "overhead_snapshot_id": "oh-s-%02d" % m, "allocation_batch_id": "b-%02d" % m,
                         "allocated_amount": 10 + i})
            rows.append({"id": "oh-%s-%d-old" % (p, m), "org_id": sc.ORG, "project_id": p,
                         "overhead_snapshot_id": "oh-s-%02d" % m, "allocation_batch_id": "b-old",
                         "allocated_amount": 999})                       # superseded batch
        rows.append({"id": "oh-%s-5" % p, "org_id": sc.ORG, "project_id": p,
                     "overhead_snapshot_id": "oh-s-05", "allocated_amount": 7})   # pre-OH-01
    await op.project_overhead_allocations.insert_many(rows)
    await op.project_overhead_alloc.insert_many(
        [{"org_id": sc.ORG, "project_id": p, "period": "2026-%02d" % m, "allocated_amount": 5}
         for p in projects[::3] for m in (2, 3)])
    await op.missing_smr.insert_many(
        [{"id": "ms-%s" % p, "org_id": sc.ORG, "project_id": p, "status": "offered",
          "ai_estimated_price": 250} for p in projects[::4]])


def _no_batch(m):
    from app.services import org_batch

    @contextlib.asynccontextmanager
    async def none(_org_id):
        yield None
    m.setattr(org_batch, "org_batch", none)


def _run(monkeypatch, backend, body, *, n_projects=30, counting=False):
    async def main():
        async with _Db(backend) as op:
            ids = await sc.seed(op, n_projects=n_projects, **SMALL)
            await _overhead(op, ids["projects"])
            db = sc.CountingDb(op) if counting else op
            with monkeypatch.context() as m:    # undone after each database: a test may make two
                _patch_db(m, db)
                return await body(db)
    return asyncio.run(main())


async def _screens():
    from app.routes import project_pnl as rp
    from app.services.pnl_aggregator import compute_org_profit_attribution
    return {"overview": await rp.get_org_pnl_overview(include_closed=False, _sec02={}, user=OWNER),
            "overview_closed": await rp.get_org_pnl_overview(include_closed=True, _sec02={}, user=OWNER),
            "attribution": await compute_org_profit_attribution(sc.ORG)}


def test_both_screens_are_the_same_with_and_without_the_batch(monkeypatch, backend):
    async def body(db):
        batched = await _screens()
        with monkeypatch.context() as m:
            _no_batch(m)
            one_by_one = await _screens()
        assert batched == one_by_one
        # the data really has what the comparison is about
        from app.services.project_pnl import compute_project_pnl
        p0 = await compute_project_pnl(sc.ORG, "r4-p000")
        assert p0["expense"]["overhead"] == 10 + 10 + 7 + 5        # 2 published + pre-OH-01 + Feb legacy
        assert len(batched["overview"]["projects"]) == 27 and batched["overview"]["closed_count"] == 3
    _run(monkeypatch, backend, body)


def test_the_database_calls_do_not_grow_with_the_objects(monkeypatch, backend):
    def calls(n_projects, batched=True):
        async def body(db):
            from app.routes import project_pnl as rp
            from app.services.pnl_aggregator import compute_org_profit_attribution
            out = []
            for call in (lambda: rp.get_org_pnl_overview(include_closed=True, _sec02={}, user=OWNER),
                         lambda: compute_org_profit_attribution(sc.ORG)):
                db.counter.clear()
                if batched:
                    await call()
                else:
                    with monkeypatch.context() as m:
                        _no_batch(m)
                        await call()
                out.append(db.total())
            return out
        return _run(monkeypatch, backend, body, n_projects=n_projects, counting=True)

    few, many = calls(10), calls(40)
    for f, m in zip(few, many):
        assert f <= CALL_CEILING and m <= CALL_CEILING, (few, many)
        assert m - f <= 5, (few, many)            # a constant, not per object
    # the check can fail: one by one each screen makes about 45 calls per object
    assert min(calls(10, batched=False)) > 3 * CALL_CEILING
