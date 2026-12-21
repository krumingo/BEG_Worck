"""
RC90 BOT-6 — WP-10 (files and photos on ``media_files``) checked from the outside, code level.

Canon: FLOW-016 (един ``file_id``, повторно качване със същия checksum = дубликат, unlink маха
само една връзка, tenant isolation), FLOW-029 (нормалното изтриване = архивиране; галерия по
обект; работник без изтриване на чужди файлове), MASTER_PLAN_90 WP-10 "Приемане" (една снимка
два пъти → един file_id; „изтрий“ → файлът остава, статус „Архивирана“; снимка от бон се вижда
и в бона, и в галерията на обекта), Р83 / Р88.

    PYTHONPATH=. pytest --noconftest -q -p no:cacheprovider tests/test_rc90_bot6_media.py
"""
import hashlib
import json
import os

import pytest

from tests.rc90_bot6_common import (ORG, P, P2, events, headers, intake_from_photo, jpeg, key, photo,
                                    run, upload)


# ═════════════════════════════════════════ 1. дубликат по SHA-256
def test_same_file_twice_is_recognised_as_a_duplicate_by_sha256(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        body = photo("same")
        a = await upload(c, "tech", body, context_type="project", context_id=P)
        assert a.status_code == 200, a.text
        a = a.json()
        assert a["sha256"] == hashlib.sha256(body).hexdigest()
        assert a["duplicate"] is False and a["file_id"] == a["id"]
        b = await upload(c, "tech", body, context_type="project", context_id=P)
        assert b.status_code == 200, b.text
        assert b.json()["duplicate"] is True and b.json()["file_id"] == a["file_id"]
        # even under another name and from another person — the BYTES decide
        d = await upload(c, "tech2", body, name="renamed-by-someone-else.png")
        assert d.json()["file_id"] == a["file_id"] and d.json()["duplicate"] is True
        assert await op.media_files.count_documents({}) == 1
        assert len([f for f in os.listdir(tmp_path)]) == 1          # one original on disk
        assert len(await events(op, "media.file.duplicate_upload")) == 2
        # one different byte → a different file
        e = await upload(c, "tech", body + b"!", context_type="project", context_id=P)
        assert e.json()["file_id"] != a["file_id"] and e.json()["duplicate"] is False
    run(monkeypatch, tmp_path, scenario)


def test_the_same_bytes_in_another_firm_are_another_file(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        body = photo("shared-bytes")
        a = (await upload(c, "tech", body)).json()
        b = await upload(c, "b-owner", body)
        assert b.status_code == 200 and b.json()["file_id"] != a["file_id"]
        assert b.json()["duplicate"] is False
        assert (await c.get("/api/media/%s" % a["id"], headers=headers("b-owner"))).status_code == 404
        fn = (await op.media_files.find_one({"id": a["id"]}))["stored_filename"]
        assert (await c.get("/api/media/file/%s" % fn, headers=headers("b-owner"))).status_code in (403, 404)
    run(monkeypatch, tmp_path, scenario)


def test_an_archived_file_uploaded_again_is_not_duplicated_silently(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        body = photo("again")
        a = (await upload(c, "tech", body)).json()
        assert (await c.post("/api/media/%s/archive" % a["id"], headers=headers("tech", key()),
                             json={"reason": "грешна"})).status_code == 200
        r = await upload(c, "tech", body)
        assert r.status_code == 409 and a["id"] in r.text           # told which file it is, no 2nd copy
        assert await op.media_files.count_documents({}) == 1
    run(monkeypatch, tmp_path, scenario)


# ═════════════════════════════════════════ 2. „изтрий“ = архивиране с причина и одит
def test_delete_is_archive_with_reason_and_audit_and_the_file_stays(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        body = photo("del")
        a = (await upload(c, "tech", body, context_type="project", context_id=P)).json()
        url = "/api/media/%s" % a["id"]
        # without a reason → refused, nothing written
        for bad in ({}, {"reason": ""}, {"reason": "   "}):
            r = await c.request("DELETE", url, headers=headers("tech", key()), json=bad)
            assert r.status_code in (400, 422), (bad, r.text)
        r = await c.post(url + "/archive", headers=headers("tech", key()))          # no body at all
        assert r.status_code in (400, 422), r.text
        assert (await op.media_files.find_one({"id": a["id"]}))["status"] != "archived"
        assert await events(op, "media.file.archive") == []
        # with a reason (and the Idempotency-Key) → archived
        r = await c.request("DELETE", url, headers=headers("tech", key()), json={"reason": "размазана снимка"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "archived"
        row = await op.media_files.find_one({"id": a["id"]}, {"_id": 0})
        assert row["status"] == "archived" and row["archive_reason"] == "размазана снимка"
        assert row["archived_by"] == "tech" and row["archived_at"]
        assert (tmp_path / row["stored_filename"]).read_bytes() == body      # NOT physically deleted
        ev = await events(op, "media.file.archive")
        assert len(ev) == 1 and "размазана снимка" in json.dumps(ev[0], ensure_ascii=False)
        assert ev[0]["actor_id"] == "tech" and ev[0]["entity_id"] == a["id"]
        # gone from normal views, kept for Admin on request
        lst = [m["id"] for m in (await c.get("/api/media", headers=headers("admin"))).json()]
        assert a["id"] not in lst
        lst = [m["id"] for m in (await c.get("/api/media?include_archived=true", headers=headers("admin"))).json()]
        assert a["id"] in lst
        assert (await c.get(url, headers=headers("tech2"))).status_code in (403, 410)
        # a second archive is refused
        r = await c.post(url + "/archive", headers=headers("admin", key()), json={"reason": "пак"})
        assert r.status_code == 409
    run(monkeypatch, tmp_path, scenario)


def test_delete_without_idempotency_key_is_refused(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        a = (await upload(c, "tech", photo())).json()
        r = await c.request("DELETE", "/api/media/%s" % a["id"], headers=headers("tech"), json={"reason": "x"})
        assert r.status_code == 428
        assert (await op.media_files.find_one({"id": a["id"]}))["status"] != "archived"
    run(monkeypatch, tmp_path, scenario)


def test_a_worker_cannot_archive_someone_elses_file_and_the_viewer_cannot_at_all(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        a = (await upload(c, "tech", photo())).json()
        for who in ("tech2", "viewer", "outsider", "b-owner"):
            r = await c.post("/api/media/%s/archive" % a["id"], headers=headers(who, key()), json={"reason": "x"})
            assert r.status_code in (403, 404), (who, r.status_code, r.text)
        assert (await op.media_files.find_one({"id": a["id"]}))["status"] != "archived"
        assert (await c.post("/api/media/%s/archive" % a["id"], headers=headers("admin", key()),
                             json={"reason": "офис"})).status_code == 200
    run(monkeypatch, tmp_path, scenario)


def test_only_the_owner_returns_an_archived_file_with_a_reason(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        a = (await upload(c, "admin", photo())).json()
        await c.post("/api/media/%s/archive" % a["id"], headers=headers("admin", key()), json={"reason": "x"})
        url = "/api/media/%s/restore" % a["id"]
        assert (await c.post(url, headers=headers("admin", key()), json={"reason": "y"})).status_code == 403
        assert (await c.post(url, headers=headers("owner", key()), json={})).status_code in (400, 422)
        r = await c.post(url, headers=headers("owner", key()), json={"reason": "трябва"})
        assert r.status_code == 200 and r.json()["status"] != "archived"
        assert len(await events(op, "media.file.restore")) == 1
    run(monkeypatch, tmp_path, scenario)


# ═════════════════════════════════════════ 3. галерия по обект
def test_project_gallery_lists_the_projects_files_with_filters_and_isolation(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        a = (await upload(c, "tech", photo(), context_type="project", context_id=P, category="before")).json()
        b = (await upload(c, "sm", photo(), context_type="project", context_id=P, category="after")).json()
        other = (await upload(c, "owner", photo(), context_type="project", context_id=P2)).json()
        nowhere = (await upload(c, "tech", photo())).json()                  # no context at all
        g = await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("sm"))
        assert g.status_code == 200, g.text
        ids = {i["file_id"] for i in g.json()["items"]}
        assert ids == {a["file_id"], b["file_id"]}                           # not P2's, not the loose one
        assert other["file_id"] not in ids and nowhere["file_id"] not in ids
        assert g.json()["total"] == 2
        # filters: category, uploader
        f = (await c.get("/api/media/gallery?project_id=%s&category=before" % P, headers=headers("sm"))).json()
        assert [i["file_id"] for i in f["items"]] == [a["file_id"]]
        f = (await c.get("/api/media/gallery?project_id=%s&uploaded_by=sm" % P, headers=headers("sm"))).json()
        assert [i["file_id"] for i in f["items"]] == [b["file_id"]]
        # an item shows who/when/category/status (FLOW-029: кой е качил и кога)
        item = [i for i in g.json()["items"] if i["file_id"] == a["file_id"]][0]
        assert item["owner_user_id"] == "tech" and item["created_at"] and item["category"] == "before"
        assert item["status"] and item.get("owner_user_name")
        # a person who is not on the project does not see it
        assert (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("outsider"))).status_code == 403
        # another firm never sees it, whatever the id
        r = await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("b-owner"))
        assert r.status_code in (403, 404) or r.json()["items"] == []
        # archived files leave the gallery
        await c.post("/api/media/%s/archive" % a["id"], headers=headers("tech", key()), json={"reason": "x"})
        g2 = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("sm"))).json()
        assert {i["file_id"] for i in g2["items"]} == {b["file_id"]}
    run(monkeypatch, tmp_path, scenario)


def test_one_file_in_two_projects_is_one_file_and_unlink_drops_only_one_relation(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        a = (await upload(c, "owner", photo(), context_type="project", context_id=P)).json()
        r = await c.post("/api/media/link", headers=headers("owner"),
                         json={"media_id": a["id"], "context_type": "project", "context_id": P2})
        assert r.status_code == 200, r.text
        assert await op.media_files.count_documents({}) == 1                  # no copy
        for pid in (P, P2):
            g = (await c.get("/api/media/gallery?project_id=%s" % pid, headers=headers("owner"))).json()
            assert [i["file_id"] for i in g["items"]] == [a["file_id"]], pid
        r = await c.post("/api/media/%s/unlink" % a["id"], headers=headers("owner"),
                         json={"context_type": "project", "context_id": P, "reason": "сгрешен обект"})
        assert r.status_code == 200, r.text
        assert (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("owner"))).json()["items"] == []
        assert len((await c.get("/api/media/gallery?project_id=%s" % P2, headers=headers("owner"))).json()["items"]) == 1
        assert await op.media_files.count_documents({}) == 1                  # the file itself stays
        r = await c.post("/api/media/%s/unlink" % a["id"], headers=headers("owner"),
                         json={"context_type": "project", "context_id": P2, "reason": ""})
        assert r.status_code in (400, 422)                                   # a reason is required
    run(monkeypatch, tmp_path, scenario)


# ═════════════════════════════════════════ 4. снимка от бон: в бона И в галерията
@pytest.mark.xfail(strict=True, reason="BOT6-02")
def test_receipt_photo_is_seen_in_the_receipt_and_in_the_project_gallery_field_flow(monkeypatch, tmp_path):
    """The field order: the worker photographs (project context, category receipt), the intake
    is made from that photo. The photo must then be a file of the intake AND of the project."""
    async def scenario(c, op, fake):
        mid, intake = await intake_from_photo(c, "tech")
        g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("owner"))).json()
        assert mid in [i["file_id"] for i in g["items"]]                     # in the gallery
        rec = (await c.get("/api/media?context_type=ocrIntake&context_id=%s" % intake["id"],
                           headers=headers("owner"))).json()
        assert mid in [m["id"] for m in rec], "the receipt's photo is not linked to the receipt"
        assert await op.media_files.count_documents({}) == 1
    run(monkeypatch, tmp_path, scenario)


def test_receipt_photo_linked_to_the_receipt_is_visible_in_both_places(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        mid, intake = await intake_from_photo(c, "tech")
        r = await c.post("/api/media/link", headers=headers("tech"),
                         json={"media_id": mid, "context_type": "ocrIntake", "context_id": intake["id"]})
        assert r.status_code == 200, r.text
        assert await op.media_files.count_documents({}) == 1                 # one file, two places
        for who in ("acc", "owner", "tech"):
            rec = (await c.get("/api/media?context_type=ocrIntake&context_id=%s" % intake["id"],
                               headers=headers(who))).json()
            assert [m["id"] for m in rec] == [mid], who
            g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers(who))).json()
            assert [i["file_id"] for i in g["items"]] == [mid], who
    run(monkeypatch, tmp_path, scenario)


@pytest.mark.xfail(strict=True, reason="BOT6-03")
def test_a_colleagues_receipt_photo_is_not_in_the_project_gallery_for_other_workers(monkeypatch, tmp_path):
    """Р200 В8 / R20: a technician sees only the sums of HIS receipts. A receipt photo shows the
    sum. Uploaded the field way (project context, category receipt) and linked to its receipt,
    the colleague on the same project must not see it in the gallery or via the receipt."""
    async def scenario(c, op, fake):
        mid, intake = await intake_from_photo(c, "tech")
        await c.post("/api/media/link", headers=headers("tech"),
                     json={"media_id": mid, "context_type": "ocrIntake", "context_id": intake["id"]})
        for who in ("tech2", "sm", "viewer"):
            g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers(who))).json()
            assert mid not in [i["file_id"] for i in g["items"]], "%s sees a colleague's receipt photo" % who
        r = await c.get("/api/media?context_type=ocrIntake&context_id=%s" % intake["id"], headers=headers("tech2"))
        assert r.status_code in (403, 404) or mid not in [m["id"] for m in r.json()]
    run(monkeypatch, tmp_path, scenario)


def test_a_receipt_photo_uploaded_for_the_receipt_only_stays_private(monkeypatch, tmp_path):
    """The WP-10 positive control: the SAME rule holds when the photo has only the receipt context."""
    from tests.rc90_bot6_common import seed  # noqa: F401

    async def scenario(c, op, fake):
        await op.ocr_invoice_intake.insert_one({"id": "oi-1", "org_id": ORG, "project_id": P,
                                                "created_by": "tech", "status": "uploaded"})
        a = (await upload(c, "tech", photo(), context_type="ocrIntake", context_id="oi-1", category="receipt")).json()
        for who in ("tech2", "sm", "viewer"):
            g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers(who))).json()
            assert a["file_id"] not in [i["file_id"] for i in g["items"]], who
        g = (await c.get("/api/media/gallery?project_id=%s" % P, headers=headers("acc"))).json()
        assert [i["file_id"] for i in g["items"]] == [a["file_id"]]
    run(monkeypatch, tmp_path, scenario)


@pytest.mark.xfail(strict=True, reason="BOT6-04")
def test_the_old_receipt_upload_route_goes_through_the_file_register(monkeypatch, tmp_path):
    """POST /ocr-invoice/upload is the main 'photograph a receipt' door of OCRInvoicePage.
    Same bytes twice must be ONE file with a SHA-256 (WP-10 acceptance 1)."""
    from app.routes import ocr_invoice as route
    real_path = route.Path
    monkeypatch.setattr(route, "Path", lambda p: tmp_path if str(p) == "/app/backend/uploads" else real_path(p))

    async def scenario(c, op, fake):
        body = photo("old-door")
        for _ in range(2):
            r = await c.post("/api/ocr-invoice/upload", headers=headers("tech"),
                             files={"file": ("bon.png", body, "image/png")}, data={"project_id": P})
            assert r.status_code == 201, r.text
        rows = await op.media_files.find({"org_id": ORG}, {"_id": 0}).to_list(None)
        assert len(rows) == 1, "same receipt photo twice = %d files" % len(rows)
        assert rows[0].get("sha256") == hashlib.sha256(body).hexdigest()
    run(monkeypatch, tmp_path, scenario)


# ═════════════════════════════════════════ 5. качване: охрана
def test_upload_guard_viewer_type_and_context(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        assert (await upload(c, "viewer", photo())).status_code == 403
        r = await upload(c, "tech", b"MZ\x90\x00" + b"x" * 64, ctype="application/x-msdownload", name="a.exe")
        assert r.status_code in (400, 415, 422)
        r = await upload(c, "tech", photo(), context_type="project")            # half a context
        assert r.status_code == 400
        r = await upload(c, "tech", photo(), context_type="nonsense", context_id="x")
        assert r.status_code == 400
        r = await upload(c, "tech", photo(), context_type="project", context_id=P2)   # not on that project
        assert r.status_code in (403, 404)
        r = await upload(c, "tech", photo(), category="не-съществува")
        assert r.status_code == 400
        assert await op.media_files.count_documents({}) == 0
        # a PDF is allowed as a document; an HTML page pretending to be an image is not
        r = await upload(c, "tech", b"<html><script>x</script></html>", ctype="image/png", name="x.png")
        assert r.status_code in (400, 415, 422) or (r.json().get("mime_type") or "").startswith("image/") is False
    run(monkeypatch, tmp_path, scenario)


def test_files_are_served_only_to_a_signed_in_member_of_the_same_firm(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        a = (await upload(c, "tech", photo(), context_type="project", context_id=P)).json()
        fn = (await op.media_files.find_one({"id": a["id"]}))["stored_filename"]
        assert (await c.get("/api/media/file/%s" % fn)).status_code in (401, 403)           # no URL = no right
        assert (await c.get("/api/media/file/%s" % fn, headers=headers("sm"))).status_code == 200
        assert (await c.get("/api/media/file/%s" % fn, headers=headers("outsider"))).status_code in (403, 404)
        assert (await c.get("/api/media/file/..%2f..%2fetc%2fpasswd", headers=headers("owner"))).status_code in (400, 404)
    run(monkeypatch, tmp_path, scenario)
