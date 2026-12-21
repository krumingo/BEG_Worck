"""
RC90 WP-10 / BOT6-03 (Р200 В8, R20) — снимка на бон или фактура не се вижда от колегите на обекта.

Виждат я качилият я и ролите с достъп до финанси: в галерията, по прекия адрес на файла, в
списъците и по публичния адрес за аватари. Обикновените снимки остават видими за екипа.
Само mongomock. Данните са измислени.

    PYTHONPATH=. pytest --noconftest -q -p no:cacheprovider tests/test_wp10_02_receipt_privacy.py
"""
import pytest

from tests.rc90_bot6_common import ORG, P, headers, intake_from_photo, key, photo, run, upload

TEAM = ("tech2", "sm", "viewer")              # on the project, no finance right
ALLOWED = ("tech", "acc", "admin", "owner")   # the uploader and the finance roles


async def _seen(c, mid, who):
    """Every door to one file: gallery, card, bytes, list of the project, list without a record."""
    row = await c.get("/api/media/%s" % mid, headers=headers("owner"))
    name = row.json()["stored_filename"]
    gallery = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers(who))).json()
    lst = (await c.get("/api/media?context_type=project&context_id=%s" % P, headers=headers(who))).json()
    free = (await c.get("/api/media", headers=headers(who))).json()
    return {
        "gallery": mid in [i["id"] for i in gallery["items"]],
        "card": (await c.get("/api/media/%s" % mid, headers=headers(who))).status_code == 200,
        "file": (await c.get("/api/media/file/%s" % name, headers=headers(who))).status_code == 200,
        "list": mid in [m["id"] for m in lst],
        "free": mid in [m["id"] for m in free],
    }


def _old_row(mid, **kw):
    """A row as the app wrote it before WP-10: one link to the project, no category, no relations."""
    return {"id": mid, "org_id": ORG, "owner_user_id": "tech", "filename": "x.png",
            "stored_filename": mid + ".png", "url": "/api/media/file/%s.png" % mid,
            "content_type": "image/png", "file_size": 9, "context_type": "project", "context_id": P,
            "created_at": "2026-11-01T10:00:00+00:00", **kw}


def test_a_receipt_photo_is_closed_for_the_team_through_every_door(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        # only the project link and the category — no receipt record exists yet
        mid = (await upload(c, "tech", photo(), context_type="project", context_id=P,
                            category="receipt")).json()["id"]
        for who in TEAM:
            assert not any((await _seen(c, mid, who)).values()), (who, await _seen(c, mid, who))
        for who in ALLOWED:
            got = await _seen(c, mid, who)
            assert got["gallery"] and got["card"] and got["file"] and got["list"], (who, got)
        # the counts do not tell either
        g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("tech2"))).json()
        assert g == {"items": [], "total": 0, "counts": {"category": {}, "status": {}}}
        # the address of the avatars asks for no login: a receipt is not served there to anybody
        name = (await op.media_files.find_one({"id": mid}))["stored_filename"]
        assert (await c.get("/api/media/avatar/%s" % name)).status_code == 404
    run(monkeypatch, tmp_path, scenario)


def test_an_ordinary_photo_stays_open_for_the_team(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        mid = (await upload(c, "tech", photo(), context_type="project", context_id=P,
                            category="during")).json()["id"]
        await intake_from_photo(c, "tech")                    # a receipt next to it changes nothing
        for who in TEAM + ("tech", "admin", "owner"):         # the accountant is not on the project
            got = await _seen(c, mid, who)
            assert got["gallery"] and got["card"] and got["file"] and got["list"], (who, got)
        g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("tech2"))).json()
        assert g["total"] == 1 and g["counts"]["category"] == {"during": 1}
        row = (await c.get("/api/media/%s" % mid, headers=headers("tech2"))).json()
        assert not [k for k in list(row) + list(g["items"][0]) if k.startswith("_")]
        me = (await upload(c, "tech2", photo(), context_type="profile", context_id="tech2")).json()
        face = me["url"].replace("/file/", "/avatar/")        # fix-10b: public only while it is carried
        assert (await c.get(face)).status_code == 404
        await op.users.update_one({"id": "tech2"}, {"$set": {"avatar_url": face}})
        assert (await c.get(face)).status_code == 200
    run(monkeypatch, tmp_path, scenario)


@pytest.mark.parametrize("mark", ["intake", "pending_expense", "scan_doc", "category",
                                  "old_receipt_upload", "supplier_invoice"])
def test_an_old_receipt_photo_is_recognised_without_a_migration(monkeypatch, tmp_path, mark):
    async def scenario(c, op, fake):
        row = _old_row("old-1")
        if mark == "intake":
            await op.ocr_invoice_intake.insert_one({"id": "i-1", "org_id": ORG, "project_id": P,
                                                    "media_id": "old-1", "created_by": "tech"})
        elif mark == "pending_expense":
            await op.pending_expenses.insert_one({"id": "e-1", "org_id": ORG, "project_id": P,
                                                  "media_id": "old-1", "amount": 12})
        elif mark == "scan_doc":
            await op.scan_docs.insert_one({"id": "s-1", "org_id": ORG, "media_id": "old-1"})
        elif mark == "category":
            row["category"] = "receipt"
        elif mark == "old_receipt_upload":
            row.update({"context_type": "ocr_invoice", "context_id": "old-1"})
            await op.ocr_invoice_intake.insert_one({"id": "i-1", "org_id": ORG, "project_id": P,
                                                    "media_id": "old-1", "created_by": "tech"})
        else:
            row["relations"] = [{"type": "project", "id": P, "project_id": P},
                                {"type": "supplierInvoice", "id": "inv-1", "project_id": P}]
        before = dict(row)
        await op.media_files.insert_one(row)
        (tmp_path / "old-1.png").write_bytes(photo())
        for who in TEAM:
            assert not any((await _seen(c, "old-1", who)).values()), (who, mark)
        for who in ALLOWED:
            got = await _seen(c, "old-1", who)
            assert got["gallery"] and got["card"] and got["file"], (who, mark, got)
        assert await op.media_files.find_one({"id": "old-1"}, {"_id": 0}) == before   # nothing written
    run(monkeypatch, tmp_path, scenario)


def test_an_old_photo_held_by_no_record_of_this_firm_stays_an_ordinary_photo(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        await op.media_files.insert_one(_old_row("old-1"))
        await op.ocr_invoice_intake.insert_one({"id": "i-b", "org_id": "ORG-BOT6-B", "media_id": "old-1"})
        assert (await c.get("/api/media/old-1", headers=headers("tech2"))).status_code == 200
    run(monkeypatch, tmp_path, scenario)


def test_the_site_manager_cannot_open_a_receipt_by_relabelling_it(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        mid, intake = await intake_from_photo(c, "tech")
        await c.post("/api/media/link", headers=headers("tech"),
                     json={"media_id": mid, "context_type": "ocrIntake", "context_id": intake["id"]})
        for r in (await c.patch("/api/media/%s" % mid, headers=headers("sm"), json={"category": "general"}),
                  await c.post("/api/media/bulk-tag", headers=headers("sm"),
                               json={"file_ids": [mid], "add": ["roof"]}),
                  await c.post("/api/media/%s/unlink" % mid, headers=headers("sm"),
                               json={"context_type": "ocrIntake", "context_id": intake["id"], "reason": "x"}),
                  await c.post("/api/media/%s/archive" % mid, headers=headers("sm", key()),
                               json={"reason": "x"})):
            assert r.status_code == 403, r.text
        # even its uploader does not open it while a receipt holds it
        assert (await c.patch("/api/media/%s" % mid, headers=headers("tech"),
                              json={"category": "general"})).status_code == 200
        for who in TEAM:
            assert not any((await _seen(c, mid, who)).values()), who
    run(monkeypatch, tmp_path, scenario)


def test_whoever_uploaded_the_same_bytes_sees_them(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        body = photo()
        form = dict(context_type="project", context_id=P, category="receipt")
        mid = (await upload(c, "tech", body, **form)).json()["id"]
        assert (await upload(c, "tech2", body, **form)).json()["id"] == mid
        assert (await _seen(c, mid, "tech2"))["file"] and not (await _seen(c, mid, "sm"))["file"]
    run(monkeypatch, tmp_path, scenario)


def test_an_offer_pdf_without_a_link_is_not_open_for_the_team(monkeypatch, tmp_path):
    """rc90/fix-12 uploads the signed offer without a link so that the team does not see prices."""
    async def scenario(c, op, fake):
        up = (await upload(c, "acc", b"%PDF-1.4\nsigned offer", "application/pdf", "offer.pdf")).json()
        for who in TEAM + ("tech",):
            assert not any((await _seen(c, up["id"], who)).values()), who
        assert (await _seen(c, up["id"], "acc"))["file"] and (await _seen(c, up["id"], "owner"))["file"]
        assert (await c.get(up["url"].replace("/file/", "/avatar/"))).status_code == 404
    run(monkeypatch, tmp_path, scenario)


def test_readable_media_is_the_same_rule_for_other_screens(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        from app.deps.media_acl import readable_media
        await op.media_files.insert_many([_old_row("wall"), _old_row("bon", category="receipt")])
        rows = await op.media_files.find({}, {"_id": 0}).to_list(None)

        def user(uid, role):
            return {"id": uid, "org_id": ORG, "role": role}
        assert [r["id"] for r in await readable_media(user("tech2", "Technician"), rows)] == ["wall"]
        assert len(await readable_media(user("tech", "Technician"), rows)) == 2
        assert len(await readable_media(user("acc", "Accountant"), rows)) == 1   # not on the project
    run(monkeypatch, tmp_path, scenario)
