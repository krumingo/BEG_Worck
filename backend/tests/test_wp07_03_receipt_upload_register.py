"""RC90 fix-07 · BOT6-04 (FLOW-016, CLAUDE.md §2.6): the old receipt door
``POST /api/ocr-invoice/upload`` (and ``POST /api/receipts/photo``, which stands on it) uses the
one file register of ``/api/media/upload`` — same tenant, role, type, size and content checks,
one file per content, and no second register. HTTP over mongomock, no network."""
import hashlib

import pytest

from tests.rc90_bot6_common import ORG, ORG_B, P, headers, jpeg, photo, run, upload

URL = "/api/ocr-invoice/upload"


async def send(c, who, content, ctype="image/png", name="bon.png", **data):
    return await c.post(URL, headers=headers(who), files={"file": (name, content, ctype)}, data=data)


async def rows(op, coll, org=ORG):
    return await op[coll].find({"org_id": org}, {"_id": 0}).to_list(None)


def test_01_one_file_in_the_register_linked_to_its_receipt(monkeypatch, tmp_path):
    async def sc(c, op, fake):
        body = photo("a")
        first = await send(c, "tech", body, project_id=P)
        assert first.status_code == 201, first.text
        again = await send(c, "tech2", body, project_id=P)              # another person, same photo
        # the register's own door gives the same file for the same content
        media = await upload(c, "tech", body)
        assert again.status_code == 201 and media.status_code == 200
        one, two = first.json(), again.json()
        assert one["media_id"] == two["media_id"] == media.json()["file_id"]
        assert (one["media_duplicate"], two["media_duplicate"]) == (False, True)
        [row] = await rows(op, "media_files")
        assert row["sha256"] == hashlib.sha256(body).hexdigest() and row["file_id"] == row["id"]
        assert (row["category"], row["mime_type"], row["size"]) == ("receipt", "image/png", len(body))
        assert row["owner_user_id"] == "tech" and row["also_uploaded_by"] == ["tech2"]
        assert [(r["type"], r["id"], r["project_id"]) for r in row["relations"]] == \
            [("ocrIntake", one["id"], P), ("ocrIntake", two["id"], P)]
        assert (tmp_path / row["stored_filename"]).read_bytes() == body
        assert await op.audit_events.count_documents({"action": "media.file.upload"}) == 1
        assert await op.audit_events.count_documents({"action": "media.file.link"}) == 2
        # В8: a colleague of the project does not see the photo; the office does
        for who, seen in (("sm", 0), ("acc", 1)):
            g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers(who))).json()
            assert len(g["items"]) == seen, who
    run(monkeypatch, tmp_path, sc)


@pytest.mark.parametrize("who,content,ctype,name,data,status,code", [
    ("viewer", photo("v"), "image/png", "a.png", {}, 403, "MEDIA_UPLOAD_FORBIDDEN"),
    ("tech", b"MZ" + b"x" * 40, "application/x-msdownload", "a.exe", {}, 400, "INVALID_FILE_TYPE"),
    ("tech", b"text", "text/plain", "a.txt", {}, 400, "INVALID_FILE_TYPE"),
    ("tech", b"<html></html>", "image/png", "a.png", {}, 400, "FILE_CONTENT_MISMATCH"),
    ("tech", b"", "image/png", "a.png", {}, 400, "FILE_EMPTY"),
    ("tech", photo("big") + b"0" * (10 * 1024 * 1024), "image/png", "a.png", {}, 400, "FILE_TOO_LARGE"),
    ("tech", photo("p"), "image/png", "a.png", {"project_id": "no-such"}, 404, "PROJECT_NOT_FOUND"),
    ("b-owner", photo("p"), "image/png", "a.png", {"project_id": P}, 404, "PROJECT_NOT_FOUND"),
], ids=["viewer", "exe", "text", "html-as-png", "empty", "too-big", "no-project", "foreign-project"])
def test_02_the_same_checks_and_nothing_written(monkeypatch, tmp_path, who, content, ctype, name,
                                                 data, status, code):
    async def sc(c, op, fake):
        r = await send(c, who, content, ctype, name, **data)
        assert r.status_code == status and r.json()["detail"]["error_code"] == code, r.text
        assert await op.media_files.count_documents({}) == 0
        assert await op.ocr_invoice_intake.count_documents({}) == 0
        assert list(tmp_path.iterdir()) == []
    run(monkeypatch, tmp_path, sc)


def test_03_two_firms_with_the_same_photo_have_two_files(monkeypatch, tmp_path):
    async def sc(c, op, fake):
        body = jpeg("same")
        a = await send(c, "tech", body, "image/jpeg", "a.jpg")
        b = await send(c, "b-owner", body, "image/jpeg", "b.jpg")
        assert a.status_code == b.status_code == 201
        assert a.json()["media_id"] != b.json()["media_id"] and b.json()["media_duplicate"] is False
        assert len(await rows(op, "media_files")) == len(await rows(op, "media_files", ORG_B)) == 1
    run(monkeypatch, tmp_path, sc)


def test_04_the_photo_button_of_the_receipts_uses_the_same_register(monkeypatch, tmp_path):
    async def sc(c, op, fake):
        from app.routes import receipts
        monkeypatch.setattr(receipts, "db", op)
        c._transport.app.include_router(receipts.router, prefix="/api")
        body = photo("btn")
        got = [await c.post("/api/receipts/photo", headers=headers("tech"),
                            files={"file": ("bon.png", body, "image/png")}, data={"project_id": P})
               for _ in range(2)]
        assert [r.status_code for r in got] == [201, 201], got[0].text
        [row] = await rows(op, "media_files")
        assert {r.json()["media_id"] for r in got} == {row["id"]}
        assert [r.json()["status"] for r in got] == ["draft", "draft"]
    run(monkeypatch, tmp_path, sc)
