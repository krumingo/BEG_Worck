"""
RC90 fix-r4-01 — GET /api/reminders/logs answered 500 (KeyError 'user_id') on the test data
(:8091, 22.12.2026): the real ``reminder_logs`` hold rows without a ``user_id``. Such a row names
nobody, so the list leaves it out; the rows with a person are listed as before.

    PYTHONPATH=. pytest tests/test_rc90_fix_r4_01_reminder_logs.py -q --noconftest -p no:cacheprovider
"""
from tests.test_lab_r96_rules import ORG, P, TODAY, W0, backend, headers, run

__all__ = ["backend"]


def _log(id_, **extra):
    return {"id": id_, "org_id": ORG, "date": TODAY, "type": "MissingWorkReport",
            "status": "open", "updated_at": "2026-12-22T08:00:00+00:00", **extra}


def test_a_log_without_user_id_is_left_out_not_a_500(monkeypatch, backend):
    async def scenario(c, op):
        await op.reminder_logs.insert_many([
            _log("rl-person", user_id=W0, project_id=P),
            _log("rl-no-user"),                              # the shape found in the real data
            _log("rl-null-user", user_id=None)])
        for who in ("admin", "owner"):
            r = await c.get("/api/reminders/logs", params={"date": TODAY}, headers=headers(who))
            assert r.status_code == 200, r.text
            rows = r.json()
            assert [x["id"] for x in rows] == ["rl-person"], rows
            assert rows[0]["user_name"] == "W0-HOURLY Worker" and rows[0]["project_code"] == "P-1"
    run(monkeypatch, backend, scenario)


def test_the_site_manager_list_is_unchanged(monkeypatch, backend):
    async def scenario(c, op):
        await op.project_team.insert_one({"id": "pt-w0", "org_id": ORG, "project_id": P,
                                          "user_id": W0, "role_in_project": "Worker", "active": True})
        await op.reminder_logs.insert_many([_log("rl-person", user_id=W0), _log("rl-no-user")])
        r = await c.get("/api/reminders/logs", params={"date": TODAY}, headers=headers("sm"))
        assert r.status_code == 200, r.text
        assert [x["id"] for x in r.json()] == ["rl-person"]
    run(monkeypatch, backend, scenario)
