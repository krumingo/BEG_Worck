"""
RC90 WP-10 — photos and files on ``media_files`` (FLOW-016 interim register, FLOW-029).

Plan: ``docs/ops/MASTER_PLAN_90.md`` (branch ``docs/master-plan-90``) block WP-10. Acceptance:
  * one photo uploaded twice → ONE ``file_id`` (SHA-256 per tenant);
  * "delete" → the file stays on disk, status "Архивирана" (reason, Idempotency-Key, AuditEvent);
  * a receipt photo is seen in the receipt AND in the project gallery.
Plus: relations (link adds, unlink removes one), Р83 (Viewer does not upload; a file in use is
archived only by the Owner), Р88 (only the Owner restores), tags from the tenant list only,
status only by a manager, tenant isolation, sniffed type.

Same harness as ``test_lab_r96_rules.py``: in-process FastAPI app with the real media router,
real JWTs, ``mongomock_motor`` always and, with ``W0_03_REAL_MONGO_URL`` naming a disposable
LOCAL MongoDB replica set, again against it (one fresh database per test, dropped after).
On mongomock the transaction runner calls the body without a session (mongomock has none);
on the real replica set the production ``auth_tx.run_in_transaction`` runs unchanged.

    PYTHONPATH=. pytest tests/test_wp10_01_media_register.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import importlib
import os
import sys
import uuid

import pytest

ORG, ORG_B = "ORG-WP10", "ORG-WP10-B"
P, P2 = "prj-wp10-p", "prj-wp10-p2"
OI = "oi-wp10-1"            # a receipt intake of P, made by "tech"
DR = "dr-wp10-1"            # a daily report line of P for "tech"
STAFF = {"owner": "Owner", "admin": "Admin", "sm": "SiteManager", "tech": "Technician",
         "tech2": "Technician", "outsider": "Technician", "viewer": "Viewer",
         "acc": "Accountant"}
DB_PREFIX = "fixtest_wp10_"


def _real_refusal():
    from tests.test_w0_03c_real_mongo import _refusal
    return _refusal()


@pytest.fixture(params=["mongomock", pytest.param("real", marks=pytest.mark.skipif(
    bool(_real_refusal()), reason=_real_refusal() or "ok"))])
def backend(request):
    return request.param


class _Db:
    def __init__(self, backend):
        self.backend, self.client, self.name = backend, None, DB_PREFIX + uuid.uuid4().hex[:10]

    async def __aenter__(self):
        if self.backend == "real":
            from motor.motor_asyncio import AsyncIOMotorClient
            from tests.test_w0_03c_real_mongo import REAL_URL
            self.client = AsyncIOMotorClient(REAL_URL, serverSelectionTimeoutMS=5000)
        else:
            from mongomock_motor import AsyncMongoMockClient
            self.client = AsyncMongoMockClient()
        return self.client[self.name]

    async def __aexit__(self, *exc):
        if self.backend == "real":
            assert self.name.startswith(DB_PREFIX)
            await self.client.drop_database(self.name)
            self.client.close()


async def seed(op):
    for org in (ORG, ORG_B):
        await op.organizations.insert_one({"id": org, "name": org})
        await op.subscriptions.insert_one({"org_id": org, "plan_id": "enterprise", "status": "active"})
    for uid, role in STAFF.items():
        await op.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                   "email": uid + "@wp10.example", "first_name": uid,
                                   "last_name": "Test"})
    await op.users.insert_one({"id": "b-owner", "org_id": ORG_B, "role": "Owner", "is_active": True,
                               "email": "b-owner@wp10.example", "first_name": "B",
                               "last_name": "Owner"})
    await op.projects.insert_many([
        {"id": P, "org_id": ORG, "name": "Обект P", "code": "P-1", "status": "Active"},
        {"id": P2, "org_id": ORG, "name": "Обект P2", "code": "P-2", "status": "Active"}])
    for uid, rip in (("sm", "SiteManager"), ("tech", "Technician"), ("tech2", "Technician"),
                     ("viewer", "Viewer")):
        await op.project_team.insert_one({"id": "pt-" + uid, "org_id": ORG, "project_id": P,
                                          "user_id": uid, "role_in_project": rip, "active": True})
    await op.ocr_invoice_intake.insert_one({"id": OI, "org_id": ORG, "project_id": P,
                                            "created_by": "tech", "status": "pending"})
    await op.employee_daily_reports.insert_one({"id": DR, "org_id": ORG, "project_id": P,
                                                "worker_id": "tech", "submitted_by": "tech",
                                                "created_by": "tech", "status": "Draft",
                                                "date": "2026-12-20", "hours": 8})


def headers(uid, key=None):
    from app.deps.auth import create_token
    org = ORG_B if uid.startswith("b-") else ORG
    role = "Owner" if uid.startswith("b-") else STAFF[uid]
    h = {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org, "role": role})}
    if key is not None:
        h["Idempotency-Key"] = key
    return h


def _patch(monkeypatch, op, backend, upload_dir):
    from app.master_data.deps import ENV_MODE
    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    monkeypatch.setenv("MEDIA_UPLOAD_DIR", str(upload_dir))
    for name in ("app.routes.media", "app.deps.media_acl", "app.services.media.registry",
                 "app.services.project_lifecycle", "app.audit.store", "app.services.auth_tx"):
        importlib.import_module(name)
    import app.db as appdb
    monkeypatch.setattr(appdb, "db", op)
    for mname, mod in list(sys.modules.items()):
        if mod is None or not (mname == "app" or mname.startswith("app.")):
            continue
        cur = getattr(mod, "db", None)
        if cur is not None and "Database" in type(cur).__name__:
            monkeypatch.setattr(mod, "db", op)
    if backend == "mongomock":
        from app.services import auth_tx

        async def no_session(_db, body):
            return await body(None)
        monkeypatch.setattr(auth_tx, "run_in_transaction", no_session)


def _app():
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(importlib.import_module("app.routes.media").router, prefix="/api")
    return app


def run(monkeypatch, backend, tmp_path, scenario):
    import httpx

    async def body():
        async with _Db(backend) as op:
            await seed(op)
            _patch(monkeypatch, op, backend, tmp_path)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()),
                                         base_url="http://wp10") as c:
                return await scenario(c, op)
    return asyncio.run(body())


# ─────────────────────────────────────────────────────────── helpers
def jpeg(tag=None):
    return b"\xff\xd8\xff\xe0" + (tag or uuid.uuid4().hex).encode() * 8


PNG = b"\x89PNG\r\n\x1a\n" + b"png-body" * 8


async def upload(c, who, content, ctype="image/jpeg", name="a.jpg", **form):
    data = {k: v for k, v in form.items() if v is not None}
    return await c.post("/api/media/upload", headers=headers(who),
                        files={"file": (name, content, ctype)}, data=data)


async def events(op, action, entity_id=None):
    flt = {"action": action}
    if entity_id:
        flt["entity_id"] = entity_id
    return await op.audit_events.find(flt, {"_id": 0}).to_list(None)


def key():
    return "wp10-" + uuid.uuid4().hex


# ═══════════════════════════════════════════════════════════ acceptance 1: one file_id
def test_same_photo_twice_is_one_file_id(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        body = jpeg()
        r1 = await upload(c, "tech", body, context_type="project", context_id=P)
        assert r1.status_code == 200, r1.text
        a = r1.json()
        assert a["duplicate"] is False and a["file_id"] == a["id"]
        assert len(a["sha256"]) == 64 and a["size"] == len(body) and a["mime_type"] == "image/jpeg"
        assert a["status"] == "uploaded" and a["category"] == "general"
        r2 = await upload(c, "tech", body, context_type="project", context_id=P)
        assert r2.status_code == 200, r2.text
        assert r2.json()["duplicate"] is True and r2.json()["file_id"] == a["file_id"]
        assert await op.media_files.count_documents({}) == 1
        row = await op.media_files.find_one({}, {"_id": 0})
        assert len(row["relations"]) == 1                       # the same link is not doubled
        assert len(await events(op, "media.file.upload", a["id"])) == 1
        assert len(await events(op, "media.file.duplicate_upload", a["id"])) == 1
        assert len(os.listdir(tmp_path)) == 1                   # one original on disk
    run(monkeypatch, backend, tmp_path, scenario)


def test_same_bytes_from_another_person_and_record_reuse_the_file(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        body = jpeg()
        a = (await upload(c, "tech", body)).json()
        r = await upload(c, "tech2", body, context_type="project", context_id=P)
        assert r.status_code == 200, r.text
        assert r.json()["file_id"] == a["file_id"] and r.json()["duplicate"] is True
        row = await op.media_files.find_one({"id": a["id"]}, {"_id": 0})
        assert row["also_uploaded_by"] == ["tech2"]
        assert [(x["type"], x["id"], x["project_id"]) for x in row["relations"]] == [("project", P, P)]
        g = await c.get("/api/media/" + a["id"], headers=headers("tech2"))
        assert g.status_code == 200, g.text
        # FLOW-029 §Права: the second uploader reads the file but never archives the first one's
        r = await c.post("/api/media/%s/archive" % a["id"], headers=headers("tech2", key()),
                         json={"reason": "моя е"})
        assert r.status_code == 403, r.text
        assert (await op.media_files.find_one({"id": a["id"]}))["status"] == "uploaded"
    run(monkeypatch, backend, tmp_path, scenario)


def test_same_bytes_in_another_tenant_is_another_file(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        body = jpeg()
        a = (await upload(c, "tech", body)).json()
        b = await upload(c, "b-owner", body)
        assert b.status_code == 200, b.text
        assert b.json()["duplicate"] is False and b.json()["file_id"] != a["file_id"]
        assert (await c.get("/api/media/" + a["id"], headers=headers("b-owner"))).status_code == 404
    run(monkeypatch, backend, tmp_path, scenario)


# ═══════════════════════════════════════════════════════════ acceptance 2: delete = archive
def test_delete_archives_and_the_file_stays_on_disk(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        a = (await upload(c, "tech", jpeg(), context_type="project", context_id=P)).json()
        url = "/api/media/" + a["id"]
        r = await c.request("DELETE", url, headers=headers("tech"), json={"reason": "грешна"})
        assert r.status_code == 428, r.text                     # no key → nothing written
        r = await c.request("DELETE", url, headers=headers("tech", key()), json={})
        assert r.status_code == 400 and "REASON_REQUIRED" in r.text
        k = key()
        r = await c.request("DELETE", url, headers=headers("tech", k), json={"reason": "размазана"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "archived"
        again = await c.request("DELETE", url, headers=headers("tech", k), json={"reason": "размазана"})
        assert again.status_code == 200 and again.json() == r.json()   # replay, nothing new
        row = await op.media_files.find_one({"id": a["id"]}, {"_id": 0})
        assert row["status"] == "archived" and row["archive_reason"] == "размазана"
        assert row["archived_by"] == "tech" and row["status_before_archive"] == "uploaded"
        assert (tmp_path / row["stored_filename"]).exists()
        assert len(await events(op, "media.file.archive", a["id"])) == 1
        assert (await c.get(url, headers=headers("tech"))).status_code == 410
        assert (await c.get("/api/media/file/" + row["stored_filename"],
                            headers=headers("tech"))).status_code == 410
        assert (await c.get(url, headers=headers("admin"))).json()["status"] == "archived"
        lst = (await c.get("/api/media", headers=headers("admin"))).json()
        assert a["id"] not in [m["id"] for m in lst]
        lst = (await c.get("/api/media?include_archived=true", headers=headers("admin"))).json()
        assert a["id"] in [m["id"] for m in lst]
        r = await c.post(url + "/archive", headers=headers("admin", key()), json={"reason": "x"})
        assert r.status_code == 409 and "MEDIA_ALREADY_ARCHIVED" in r.text
        # the same bytes again → refused with the file id, no second file
        d = await upload(c, "tech", (tmp_path / row["stored_filename"]).read_bytes())
        assert d.status_code == 409 and d.json()["detail"]["file_id"] == a["id"]
        assert await op.media_files.count_documents({}) == 1
    run(monkeypatch, backend, tmp_path, scenario)


def test_others_cannot_archive_and_a_file_in_use_is_owner_only(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        a = (await upload(c, "tech", jpeg(), context_type="dailyReport", context_id=DR)).json()
        url = "/api/media/%s/archive" % a["id"]
        r = await c.post(url, headers=headers("tech2", key()), json={"reason": "x"})
        assert r.status_code == 403, r.text
        r = await c.post(url, headers=headers("tech", key()), json={"reason": "x"})
        assert r.status_code == 409 and "MEDIA_IN_USE" in r.text      # Р83
        r = await c.post(url, headers=headers("admin", key()), json={"reason": "x"})
        assert r.status_code == 409 and "MEDIA_IN_USE" in r.text
        r = await c.post(url, headers=headers("owner", key()), json={"reason": "дубликат"})
        assert r.status_code == 200, r.text
        ev = await events(op, "media.file.archive", a["id"])
        assert len(ev) == 1 and ev[0]["structured_diff"]["in_use"] is True
    run(monkeypatch, backend, tmp_path, scenario)


def test_only_the_owner_restores_with_reason(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        a = (await upload(c, "admin", jpeg())).json()
        await c.patch("/api/media/" + a["id"], headers=headers("admin"), json={"status": "for_report"})
        await c.post("/api/media/%s/archive" % a["id"], headers=headers("admin", key()),
                     json={"reason": "x"})
        url = "/api/media/%s/restore" % a["id"]
        assert (await c.post(url, headers=headers("admin", key()), json={"reason": "y"})).status_code == 403
        assert (await c.post(url, headers=headers("owner"), json={"reason": "y"})).status_code == 428
        assert (await c.post(url, headers=headers("owner", key()), json={})).status_code == 400
        r = await c.post(url, headers=headers("owner", key()), json={"reason": "нужна е"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "for_report"                       # back where it was
        row = await op.media_files.find_one({"id": a["id"]}, {"_id": 0})
        assert row["restored_by"] == "owner" and row["restore_reason"] == "нужна е"
        assert len(await events(op, "media.file.restore", a["id"])) == 1
        r = await c.post(url, headers=headers("owner", key()), json={"reason": "z"})
        assert r.status_code == 409
    run(monkeypatch, backend, tmp_path, scenario)


# ═══════════════════════════════════════════════════════════ acceptance 3: receipt + gallery
def test_receipt_photo_is_seen_in_the_receipt_and_in_the_project_gallery(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        a = (await upload(c, "tech", jpeg(), context_type="ocrIntake", context_id=OI,
                          category="receipt")).json()
        row = await op.media_files.find_one({"id": a["id"]}, {"_id": 0})
        assert row["relations"][0]["project_id"] == P                   # resolved from the intake
        rec = (await c.get("/api/media?context_type=ocrIntake&context_id=" + OI,
                           headers=headers("owner"))).json()
        assert [m["file_id"] for m in rec] == [a["file_id"]]
        for who in ("owner", "admin", "acc", "tech"):                   # finance roles + author
            g = await c.get("/api/media/gallery?project_id=" + P, headers=headers(who))
            assert g.status_code == 200, (who, g.text)
            items = g.json()["items"]
            assert [i["file_id"] for i in items] == [a["file_id"]], who
            assert items[0]["via"] == ["ocrIntake"]
        for who in ("tech2", "sm", "viewer"):                           # В8 / R20: not via the project
            g = await c.get("/api/media/gallery?project_id=" + P, headers=headers(who))
            assert g.status_code == 200 and g.json()["items"] == [], who
        assert (await c.get("/api/media/" + a["id"], headers=headers("tech2"))).status_code == 403
        assert (await c.get("/api/media/gallery?project_id=" + P,
                            headers=headers("outsider"))).status_code == 403
    run(monkeypatch, backend, tmp_path, scenario)


def test_gallery_has_old_rows_and_record_photos_with_filters(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        await op.media_files.insert_one({   # an old row: one link, none of the new fields
            "id": "old-1", "org_id": ORG, "owner_user_id": "tech", "filename": "o.jpg",
            "stored_filename": "old-1.jpg", "url": "/api/media/file/old-1.jpg",
            "content_type": "image/jpeg", "file_size": 10, "context_type": "project",
            "context_id": P, "created_at": "2026-11-01T10:00:00+00:00"})
        d = (await upload(c, "tech", jpeg(), context_type="dailyReport", context_id=DR,
                          category="during")).json()
        other = (await upload(c, "admin", jpeg(), context_type="project", context_id=P2)).json()
        g = (await c.get("/api/media/gallery?project_id=" + P, headers=headers("sm"))).json()
        ids = {i["file_id"]: i for i in g["items"]}
        assert set(ids) == {"old-1", d["file_id"]} and other["file_id"] not in ids
        assert ids["old-1"]["category"] == "general" and ids["old-1"]["status"] == "uploaded"
        assert ids["old-1"]["size"] == 10 and ids[d["file_id"]]["via"] == ["dailyReport"]
        assert g["counts"]["category"] == {"general": 1, "during": 1}
        f = (await c.get("/api/media/gallery?project_id=%s&category=during" % P,
                         headers=headers("sm"))).json()
        assert [i["file_id"] for i in f["items"]] == [d["file_id"]]
        f = (await c.get("/api/media/gallery?project_id=%s&date_to=2026-11-30" % P,
                         headers=headers("sm"))).json()
        assert [i["file_id"] for i in f["items"]] == ["old-1"]
    run(monkeypatch, backend, tmp_path, scenario)


# ═══════════════════════════════════════════════════════════ relations
def test_link_adds_a_relation_and_unlink_removes_only_one(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        a = (await upload(c, "tech", jpeg(), context_type="project", context_id=P)).json()
        r = await c.post("/api/media/link", headers=headers("tech"),
                         json={"media_id": a["id"], "context_type": "dailyReport", "context_id": DR})
        assert r.status_code == 200, r.text
        assert [(x["type"], x["id"]) for x in r.json()["relations"]] == [("project", P), ("dailyReport", DR)]
        row = await op.media_files.find_one({"id": a["id"]}, {"_id": 0})
        assert row["context_type"] == "project"                        # the old link is kept
        r = await c.post("/api/media/link", headers=headers("tech2"),
                         json={"media_id": a["id"], "context_type": "project", "context_id": P2})
        assert r.status_code == 403
        u = "/api/media/%s/unlink" % a["id"]
        assert (await c.post(u, headers=headers("tech"), json={
            "context_type": "project", "context_id": P, "reason": " "})).status_code == 400
        r = await c.post(u, headers=headers("tech"),
                         json={"context_type": "project", "context_id": P, "reason": "не е за обекта"})
        assert r.status_code == 200, r.text
        assert [(x["type"], x["id"]) for x in r.json()["relations"]] == [("dailyReport", DR)]
        row = await op.media_files.find_one({"id": a["id"]}, {"_id": 0})
        removed = [x for x in row["relations"] if x.get("removed_at")]
        assert len(removed) == 1 and removed[0]["removed_reason"] == "не е за обекта"
        assert row["context_type"] == "dailyReport"
        assert len(await events(op, "media.file.unlink", a["id"])) == 1
        assert len(await events(op, "media.file.link", a["id"])) == 1
    run(monkeypatch, backend, tmp_path, scenario)


def test_an_old_single_link_becomes_a_relation_when_linked_again(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        await op.media_files.insert_one({
            "id": "old-2", "org_id": ORG, "owner_user_id": "tech", "filename": "o.jpg",
            "stored_filename": "old-2.jpg", "content_type": "image/jpeg", "file_size": 5,
            "context_type": "project", "context_id": P, "created_at": "2026-11-02T10:00:00+00:00"})
        r = await c.post("/api/media/link", headers=headers("tech"),
                         json={"media_id": "old-2", "context_type": "dailyReport", "context_id": DR})
        assert r.status_code == 200, r.text
        row = await op.media_files.find_one({"id": "old-2"}, {"_id": 0})
        assert [(x["type"], x["id"]) for x in row["relations"]] == [("project", P), ("dailyReport", DR)]
    run(monkeypatch, backend, tmp_path, scenario)


# ═══════════════════════════════════════════════════════════ tags, status, rights
def test_tags_come_from_the_tenant_list_only(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        r = await upload(c, "tech", jpeg(), tags="хаос")
        assert r.status_code == 400 and "MEDIA_TAG_UNKNOWN" in r.text
        a = (await upload(c, "tech", jpeg(), tags="Фасада, баня")).json()   # label + alias
        assert a["tags"] == ["facade", "bathroom"]
        new = {"tags": [{"code": "scaffold", "label": "Скеле", "aliases": ["скеле"]}]}
        assert (await c.put("/api/media/tags", headers=headers("tech"), json=new)).status_code == 403
        r = await c.put("/api/media/tags", headers=headers("admin"), json=new)
        assert r.status_code == 200, r.text
        assert len(await events(op, "media.tags.update")) == 1
        b = (await upload(c, "tech", jpeg())).json()
        r = await c.post("/api/media/bulk-tag", headers=headers("tech"),
                         json={"file_ids": [b["id"]], "add": ["скеле"]})
        assert r.status_code == 200 and r.json()["count"] == 1, r.text
        r = await c.post("/api/media/bulk-tag", headers=headers("tech"),
                         json={"file_ids": [b["id"]], "add": ["facade"]})
        assert r.status_code == 400                                       # no longer in the list
        bad = {"tags": [{"code": "a", "label": "Едно"}, {"code": "b", "label": "едно"}]}
        assert (await c.put("/api/media/tags", headers=headers("admin"), json=bad)).status_code == 400
        tax = (await c.get("/api/media/taxonomy", headers=headers("viewer"))).json()
        assert [t["code"] for t in tax["tags"]] == ["scaffold"]
        assert "receipt" in [x["code"] for x in tax["categories"]]
    run(monkeypatch, backend, tmp_path, scenario)


def test_status_is_set_by_a_manager_not_by_the_uploader(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        a = (await upload(c, "tech", jpeg(), context_type="project", context_id=P)).json()
        url = "/api/media/" + a["id"]
        r = await c.patch(url, headers=headers("tech"), json={"category": "after", "comment": "готово"})
        assert r.status_code == 200 and r.json()["category"] == "after", r.text
        r = await c.patch(url, headers=headers("tech"), json={"status": "for_act"})
        assert r.status_code == 403 and "MEDIA_STATUS_FORBIDDEN" in r.text
        r = await c.patch(url, headers=headers("sm"), json={"status": "archived"})
        assert r.status_code == 400
        r = await c.patch(url, headers=headers("sm"), json={"status": "for_act"})
        assert r.status_code == 200 and r.json()["status"] == "for_act", r.text
        assert (await c.patch(url, headers=headers("tech2"), json={"category": "other"})).status_code == 403
        assert (await c.patch(url, headers=headers("viewer"), json={"category": "other"})).status_code == 403
        assert len(await events(op, "media.file.update", a["id"])) == 2
    run(monkeypatch, backend, tmp_path, scenario)


def test_upload_guard(monkeypatch, backend, tmp_path):
    async def scenario(c, op):
        r = await upload(c, "viewer", jpeg(), context_type="project", context_id=P)
        assert r.status_code == 403 and "MEDIA_UPLOAD_FORBIDDEN" in r.text       # Р83
        r = await upload(c, "outsider", jpeg(), context_type="project", context_id=P)
        assert r.status_code == 403
        r = await upload(c, "tech", PNG, ctype="image/jpeg")
        assert r.status_code == 400 and "FILE_CONTENT_MISMATCH" in r.text
        r = await upload(c, "tech", b"<svg/>", ctype="image/svg+xml", name="x.svg")
        assert r.status_code == 400 and "INVALID_FILE_TYPE" in r.text
        r = await upload(c, "tech", jpeg(), category="nonsense")
        assert r.status_code == 400
        r = await upload(c, "tech", b"%PDF-1.4 test", ctype="application/pdf", name="f.pdf")
        assert r.status_code == 200 and r.json()["mime_type"] == "application/pdf", r.text
        r = await upload(c, "tech", PNG, ctype="image/png", name="../../x.png")
        assert r.status_code == 200
        assert "/" not in (await op.media_files.find_one({"id": r.json()["id"]}))["stored_filename"]
        assert await op.media_files.count_documents({}) == 2
    run(monkeypatch, backend, tmp_path, scenario)


def test_the_gallery_index_keeps_one_file_per_sha_on_real_mongo(monkeypatch, backend, tmp_path):
    if backend != "real":
        pytest.skip("partial unique index: real MongoDB only")

    async def scenario(c, op):
        from app.services.media.indexes import ensure_media_indexes
        rep = await ensure_media_indexes(op)
        assert rep["failed"] == [] and "wp10_media_sha256" in rep["created"]
        await op.media_files.insert_one({"id": "x1", "org_id": ORG, "sha256": "a" * 64})
        await op.media_files.insert_one({"id": "x0", "org_id": ORG})           # old row, no sha
        await op.media_files.insert_one({"id": "x00", "org_id": ORG})
        await op.media_files.insert_one({"id": "xb", "org_id": ORG_B, "sha256": "a" * 64})
        with pytest.raises(Exception) as err:
            await op.media_files.insert_one({"id": "x2", "org_id": ORG, "sha256": "a" * 64})
        assert "E11000" in str(err.value) or "duplicate" in str(err.value).lower()
    run(monkeypatch, backend, tmp_path, scenario)
