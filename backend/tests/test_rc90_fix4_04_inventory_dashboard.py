"""
RC90 fix-r4-04 — GET /api/inventory/dashboard took 25 s on the test data (:8091, 22.12.2026):
the „материали по обекти“ part read the ledger of every object with seven reads each
(100 objects = 700 round trips). ``compute_project_ledgers`` reads each collection ONCE for
all the objects and gives every object the rows its own queries select (same order, same
limits). The tests:

* every object's ledger is the SAME as ``compute_project_ledger`` of that object, on a tenant
  with legacy intake / issue / return rows, consumptions, cancelled and over-the-limit
  requests, canonical rows into, out of and through the objects, planned materials;
* the dashboard is the same, and its database calls do not grow with the number of objects.

    PYTHONPATH=. pytest tests/test_rc90_fix4_04_inventory_dashboard.py -q --noconftest -p no:cacheprovider
"""
import asyncio

from tests import rc90_r4_scale as sc
from tests.test_lab_r96_rules import _Db, _patch_db, backend

__all__ = ["backend"]

CALL_CEILING = 25            # measured: 15 on 120 objects (710 before the fix — 7 per object)
SMALL = dict(n_workers=6, n_reports=60, n_received=60, n_issued=6, n_items=80, n_moves=600)
OWNER = {"id": "owner", "org_id": sc.ORG, "role": "Owner"}


async def _legacy(op, projects, *, over_limit):
    """The pre-canon rows the ledger still reads (``type`` + ``lines``)."""
    rows, ops, reqs = [], [], []
    for i, p in enumerate(projects[:12]):
        for t, field in (("intake", "qty_received"), ("issue", "qty_issued"), ("return", "qty_returned")):
            rows.append({"id": "lg-%s-%s" % (t, p), "org_id": sc.ORG, "project_id": p, "type": t,
                         "lines": [{"material_name": "Цимент", "unit": "торба", field: 10 + i},
                                   {"material_name": "Пясък %d" % (i % 3), "unit": "м3", field: 2}],
                         "created_at": "2025-10-01T10:00:00+00:00"})
        ops.append({"id": "pmo-%s" % p, "org_id": sc.ORG, "project_id": p, "type": "consumption",
                    "lines": [{"material_name": "Цимент", "qty_consumed": 4}]})
        reqs.append({"id": "mrc-%s" % p, "org_id": sc.ORG, "project_id": p, "status": "cancelled",
                     "lines": [{"material_name": "Отказано", "qty_requested": 99}]})
    # more requests on one object than the reader's limit (100): the same 100 count. Only on a
    # real MongoDB — mongomock_motor ignores the length of ``to_list`` (it gives all 105).
    reqs += [] if not over_limit else [{"id": "mrx-%03d" % n, "org_id": sc.ORG, "project_id": projects[1], "status": "approved",
              "lines": [{"material_name": "Лепило", "qty_requested": 1 + n % 7, "unit": "бр"}]}
             for n in range(105)]
    await op.warehouse_transactions.insert_many(rows)
    await op.project_material_ops.insert_many(ops)
    await op.material_requests.insert_many(reqs)
    # a canonical move between two objects (out of one, into the other)
    await op.warehouse_transactions.insert_one({
        "movement_id": "mv-p2p", "org_id": sc.ORG, "action": "transfer_project_to_project",
        "item_id": "r4-it0001", "unit": "бр", "quantity": 3, "project_id": projects[3],
        "source": {"location_type": "project", "location_id": projects[2]},
        "destination": {"location_type": "project", "location_id": projects[3]},
        "ledger_sequence": 5, "recorded_at": "2026-02-02T09:00:00+00:00"})


def _run(monkeypatch, backend, body, *, n_projects=30, counting=False):
    async def main():
        async with _Db(backend) as op:
            ids = await sc.seed(op, n_projects=n_projects, **SMALL)
            await _legacy(op, ids["projects"], over_limit=backend == "real")
            db = sc.CountingDb(op) if counting else op
            with monkeypatch.context() as m:    # undone after each database: a test may make two
                _patch_db(m, db)
                return await body(db, ids["projects"])
    return asyncio.run(main())


def test_every_ledger_equals_the_one_object_ledger(monkeypatch, backend):
    async def body(db, projects):
        from app.routes import procurement as pr
        many = await pr.compute_project_ledgers(sc.ORG, projects + ["no-such-object"])
        assert set(many) == set(projects) | {"no-such-object"}
        for p in projects + ["no-such-object"]:
            assert many[p] == await pr.compute_project_ledger(sc.ORG, p), p
        # the data really has what the comparison is about
        assert {m["source"] for m in many[projects[0]]} >= {"legacy", "canonical"}
        if backend == "real":
            assert sum(m["requested"] for m in many[projects[1]] if m["material_name"] == "Лепило") \
                == sum(1 + n % 7 for n in range(100))          # the first 100 of 105
        assert not any(m["material_name"] == "Отказано" for m in many[projects[0]])
        assert any(m["returned"] for m in many[projects[2]])
    _run(monkeypatch, backend, body)


def test_the_dashboard_is_the_same_and_its_calls_do_not_grow(monkeypatch, backend):
    def calls(n_projects):
        async def body(db, projects):
            from app.routes import procurement as pr
            db.counter.clear()
            got = await pr.get_inventory_dashboard(user=OWNER)
            n = db.total()
            # the same remainders as object by object (the dashboard's first 100 objects)
            objs = await db.projects.find({"org_id": sc.ORG}, {"_id": 0, "id": 1}).to_list(100)
            expect = []
            for o in objs:
                for mat in await pr.compute_project_ledger(sc.ORG, o["id"]):
                    if mat["remaining_on_project"] > 0.01:
                        expect.append((o["id"], mat["material_name"], mat["remaining_on_project"]))
            got_rows = {(r["project_id"], r["material_name"], r["remaining"]) for r in got["project_remainders"]}
            assert got["overview"]["on_projects_count"] == len(expect)
            assert got_rows <= set(expect) and len(got_rows) == min(30, len(expect))
            return n
        return _run(monkeypatch, backend, body, n_projects=n_projects, counting=True)

    few, many = calls(10), calls(40)
    assert few <= CALL_CEILING and many <= CALL_CEILING, (few, many)
    assert many == few, (few, many)


def test_an_item_is_low_only_against_a_minimum_someone_set(monkeypatch, backend):
    """FLOW-026 „наличност под минимум“: the test data showed 1 592 of 1 701 imported items as
    low against an invented default of 5. Without a set minimum an item is not low."""
    async def body(db, projects):
        from app.routes import procurement as pr
        before = await pr.get_inventory_dashboard(user=OWNER)
        assert before["overview"]["low_stock_count"] == 0
        assert all(s["low_stock_threshold"] is None and s["is_low_stock"] is False for s in before["stock"])
        few = next(s for s in before["stock"] if s["qty"] <= 3)
        many = next(s for s in before["stock"] if s["qty"] >= 10)
        for s in (few, many):
            await pr.update_stock_threshold({"material_name": s["material_name"], "unit": s["unit"],
                                             "threshold": 5}, user=OWNER)
        after = await pr.get_inventory_dashboard(user=OWNER)
        low = [s for s in after["stock"] if s["is_low_stock"]]
        set_ = [s for s in after["stock"] if s["low_stock_threshold"] is not None]
        assert {s["material_name"] for s in set_} == {few["material_name"], many["material_name"]}
        assert [s["material_name"] for s in low] == [few["material_name"]]
        assert after["overview"]["low_stock_count"] == 1
    _run(monkeypatch, backend, body, n_projects=4)
