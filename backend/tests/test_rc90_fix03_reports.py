"""
RC90 fix-03 — поправките на BOT-1 в отчетите, отвъд сценариите на бота (``test_rc90_bot1_*``).

Същата рамка: истинските рутери, httpx ASGI, ``mongomock_motor``; измислени потребители.

    PYTHONPATH=. pytest tests/test_rc90_fix03_reports.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.test_lab_r96_rules import A, P, P2, TODAY, W0, W1, W2, YESTERDAY, backend, headers, mark
from tests.test_rc90_bot1_scenarios import _bot1_harness, approve, day_report, detail, legacy_tech, lines, run

__all__ = ["backend", "_bot1_harness", "pytest", "W2", "YESTERDAY", "approve", "mark"]


def e(project, hours, activity=A, **extra):
    return dict({"project_id": project, "activity": activity, "hours": hours}, **extra)


# ═══════════════════════════════════════════════ BOT1-01 — „над 8 ч" на стария път
def test_01_old_technician_path_confirmed_is_stamped_and_the_day_is_summed_over_objects(monkeypatch, backend):
    async def scenario(c, op):
        await mark(op, W0, "Present", P2)
        assert (await day_report(c, W0, [e(P2, 5)])).status_code == 201
        r = await legacy_tech(c, [(W0, 4)])
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert detail(r)["total_hours"] == 9 and not await lines(op, project_id=P)
        r = await legacy_tech(c, [(W0, 4), (W1, 8)], over_8_confirmed=True)
        assert r.status_code == 200, r.text
        got = {d["worker_id"]: d for d in await lines(op, project_id=P)}
        assert got[W0]["over_8_confirmed"] is True and "over_8_confirmed" not in got[W1]
    run(monkeypatch, backend, scenario)


def test_01_editing_the_hours_of_a_draft_asks_too(monkeypatch, backend):
    async def scenario(c, op):
        rid = (await legacy_tech(c, [(W0, 8)])).json()["draft_report_ids"][0]

        async def put(**body):
            return await c.put("/api/technician/draft/" + rid, headers=headers("tech"), json=body)
        r = await put(hours=11)
        assert r.status_code == 400 and detail(r)["error_code"] == "OVER_8_CONFIRM_REQUIRED", r.text
        assert (await lines(op, id=rid))[0]["hours"] == 8
        r = await put(hours=11, over_8_confirmed=True)
        assert r.status_code == 200 and r.json()["over_8_confirmed"] is True, r.text
        assert (await put(hours=10)).status_code == 200          # fewer hours: nothing to confirm
        assert (await put(notes="бележка")).status_code == 200
    run(monkeypatch, backend, scenario)


def test_01_an_offline_record_is_never_lost_but_is_marked_unconfirmed(monkeypatch, backend):
    async def scenario(c, op):
        from app.routes.technician import DailyReportSubmit, submit_daily_report_core
        from app.services import invoice_line_lock

        async def no_transaction(_tenant, fn):       # mongomock has none
            return await fn(None)
        monkeypatch.setattr(invoice_line_lock, "run_transaction", no_transaction)
        user = await op.users.find_one({"id": "tech"}, {"_id": 0})
        data = DailyReportSubmit(project_id=P, date=TODAY, entries=[{"worker_id": W0, "smr_type": A, "hours": 10}])
        await submit_daily_report_core(data, user, sync_stamp={"sync_local_id": "loc-1"})
        ln = (await lines(op, worker_id=W0))[0]
        assert ln["over_8_unconfirmed"] is True and "over_8_confirmed" not in ln
    run(monkeypatch, backend, scenario)
