"""
RC90 WP-10 / BOT6-02 — снимката е файл на бона, който е направен от нея (``media_id`` на бона).

Важи и за старите бонове, без миграция: връзката се чете от бона. Само mongomock, измислени данни.

    PYTHONPATH=. pytest --noconftest -q -p no:cacheprovider tests/test_wp10_03_receipt_link.py
"""
from tests.rc90_bot6_common import ORG, P, headers, intake_from_photo, key, run


async def _of_receipt(c, intake_id, who):
    r = await c.get("/api/media?context_type=ocrIntake&context_id=%s" % intake_id, headers=headers(who))
    assert r.status_code == 200, r.text
    return r.json()


def test_the_photo_is_a_file_of_the_receipt_made_from_it(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        mid, intake = await intake_from_photo(c, "tech")
        other, _ = await intake_from_photo(c, "tech")
        for who in ("tech", "acc", "admin", "owner"):
            files = await _of_receipt(c, intake["id"], who)
            assert [m["id"] for m in files] == [mid], who
            rel = [r for r in files[0]["relations"] if r["type"] == "ocrIntake"]
            assert [(r["id"], r["project_id"], r["derived"]) for r in rel] == [(intake["id"], P, True)]
        for who in ("tech2", "sm", "viewer"):
            assert await _of_receipt(c, intake["id"], who) == [], who
        # by kind only: both receipts' photos, never a wall photo
        both = (await c.get("/api/media?context_type=ocrIntake", headers=headers("owner"))).json()
        assert {m["id"] for m in both} == {mid, other}
        g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("acc"))).json()
        assert [i["via"] for i in g["items"]] == [["ocrIntake", "project"]] * 2
        # read, not written: the stored row still has only the project link
        row = await op.media_files.find_one({"id": mid})
        assert [r["type"] for r in row["relations"]] == ["project"] and "_money" not in row
    run(monkeypatch, tmp_path, scenario)


def test_a_stored_link_is_not_shown_twice(monkeypatch, tmp_path):
    """What WP-07 should write in ``from-media`` (``link_file``) lives with the read rule."""
    async def scenario(c, op, fake):
        mid, intake = await intake_from_photo(c, "tech")
        assert (await c.post("/api/media/link", headers=headers("tech"), json={
            "media_id": mid, "context_type": "ocrIntake", "context_id": intake["id"]})).status_code == 200
        files = await _of_receipt(c, intake["id"], "owner")
        rel = [r for r in files[0]["relations"] if r["type"] == "ocrIntake"]
        assert len(files) == 1 and len(rel) == 1 and "derived" not in rel[0]
    run(monkeypatch, tmp_path, scenario)


def test_the_photo_of_a_receipt_is_in_use_and_only_the_owner_archives_it(monkeypatch, tmp_path):
    """Р83: a file in use is archived by the Owner only — also when nobody wrote the link."""
    async def scenario(c, op, fake):
        mid, _ = await intake_from_photo(c, "tech")
        assert (await c.get("/api/media/%s" % mid, headers=headers("tech"))).json()["in_use"] is True
        for who in ("tech", "admin"):
            r = await c.post("/api/media/%s/archive" % mid, headers=headers(who, key()), json={"reason": "x"})
            assert r.status_code == 409 and r.json()["detail"]["error_code"] == "MEDIA_IN_USE", r.text
        r = await c.post("/api/media/%s/archive" % mid, headers=headers("owner", key()), json={"reason": "x"})
        assert r.status_code == 200, r.text
    run(monkeypatch, tmp_path, scenario)


def test_an_old_receipt_shows_its_old_photo(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        await op.media_files.insert_one({"id": "old-1", "org_id": ORG, "owner_user_id": "tech",
                                         "stored_filename": "old-1.png", "content_type": "image/png",
                                         "context_type": "ocr_invoice", "context_id": "old-1",
                                         "created_at": "2026-11-01T10:00:00+00:00"})
        await op.ocr_invoice_intake.insert_one({"id": "i-1", "org_id": ORG, "project_id": P,
                                                "media_id": "old-1", "created_by": "tech"})
        for who in ("tech", "acc", "owner"):
            assert [m["id"] for m in await _of_receipt(c, "i-1", who)] == ["old-1"], who
        assert await _of_receipt(c, "i-1", "tech2") == []
        assert await _of_receipt(c, "i-1", "b-owner") == []
    run(monkeypatch, tmp_path, scenario)
