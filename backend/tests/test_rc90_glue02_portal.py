"""
RC90 glue-02 — what the portal screens read and send now: risky work without a photo is marked
for „Проверка" (BOT1-20, FLOW-014) and the paused object of ``my-sites`` / ``all-reports`` (Р203).

    PYTHONPATH=. pytest tests/test_rc90_glue02_portal.py -q --noconftest -p no:cacheprovider
"""
from tests.test_lab_r96_rules import ORG, P, TODAY, W0, backend, headers
from tests.test_rc90_bot1_scenarios import _bot1_harness, day_report, detail, run
from tests.test_rc90_fix03_reports import e
from tests.test_rc90_fix03b_paused import WHY, pause

__all__ = ["backend", "_bot1_harness"]


async def review(c):
    r = await c.get("/api/all-reports", headers=headers("owner"), params={"date_from": TODAY, "date_to": TODAY})
    assert r.status_code == 200, r.text
    return {x["smr_type"]: x for x in r.json()["items"]}


def test_risky_work_without_a_photo_is_marked_until_a_photo_comes(monkeypatch, backend):
    async def scenario(c, op):
        rows = [e(P, 1, "Мазилка"), e(P, 1, "Скрито СМР — тръби"), dict(e(P, 1, "Хидроизолация"), file_ids=["m1"])]
        r = await day_report(c, W0, rows)
        assert r.status_code == 201, r.text                                  # a warning, never a block
        got = await review(c)
        assert {k: bool(v.get("photo_missing")) for k, v in got.items()} == {
            "Мазилка": False, "Скрито СМР — тръби": True, "Хидроизолация": False}
        assert got["Хидроизолация"]["file_ids"] == ["m1"]
        line = got["Скрито СМР — тръби"]["id"]
        # a photo of ANOTHER line, or a removed link, changes nothing
        await op.media_files.insert_one({"id": "x1", "org_id": ORG, "relations": [{"type": "dailyReport", "id": "other"}]})
        await op.media_files.insert_one({"id": "x2", "org_id": ORG, "relations": [
            {"type": "dailyReport", "id": line, "removed_at": "2026-12-21T10:00:00+00:00"}]})
        assert (await review(c))["Скрито СМР — тръби"]["photo_missing"] is True
        # the photo added to the sent line (MediaUploader contextType="dailyReport")
        await op.media_files.insert_one({"id": "x3", "org_id": ORG, "context_type": "dailyReport", "context_id": line})
        assert "photo_missing" not in (await review(c))["Скрито СМР — тръби"]
        stored = await op.employee_daily_reports.find_one({"id": line}, {"_id": 0})
        assert "photo_missing" not in stored                                  # read-time only
    run(monkeypatch, backend, scenario)


def test_the_portal_knows_the_object_is_paused_and_sends_the_reason(monkeypatch, backend):
    async def scenario(c, op):
        await pause(op)
        r = await day_report(c, W0, [e(P, 2)])
        assert r.status_code == 422 and detail(r)["project_id"] == P          # the field opens on this object
        assert (await day_report(c, W0, [e(P, 2)], pause_reason=WHY)).status_code == 201
        items = {"items": [{"project_id": P, "hours": 1}], "over_8_confirmed": False}
        r = await c.post("/api/labor/quick-management", headers=headers("owner"), json=items)
        assert r.status_code == 422, r.text
        r = await c.post("/api/labor/quick-management", headers=headers("owner"), json={**items, "pause_reason": WHY})
        assert r.status_code == 201, r.text
        r = await c.get("/api/technician/my-sites", headers=headers("owner"))
        site = next(s for s in r.json()["sites"] if s["project_id"] == P)
        assert site["paused"]["from"] == TODAY and "временно спрян" in site["paused"]["message"]
        for row in (await review(c)).values():
            assert row["project_paused"] is True and row["pause_reason"] == WHY
    run(monkeypatch, backend, scenario, present=(W0, "owner"))
