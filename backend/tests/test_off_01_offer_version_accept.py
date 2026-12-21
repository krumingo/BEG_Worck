"""
OFF-01 — a superseded offer version cannot be accepted; a sent offer is never deleted.

Package: ``docs/architecture/tasks/OFF-01_OFFER_VERSION_ACCEPT_AND_NO_DELETE.md``
(branch ``claude/happy-meitner-bmcnel`` @ 174b4ee). Findings FG-129 (high), FG-130 (medium).
Canon: FLOW-003 „Версии“, „Клиентско одобрение“, „Какво НЕ трябва да позволява“ (стара/заменена
версия да бъде одобрена след публикуване на нова); FLOW-002 (клиентски линк); CLAUDE.md §2.9,
§8, §14; R29 (Idempotency-Key on contractual writes).

  1. new version → the old one is superseded in the same transaction (superseded_by, who,
     when), its review link revoked (kept, not deleted); /accept of the old one → 409
     OFFER_VERSION_SUPERSEDED;
  2. the public /respond on the old link → 409 with a neutral Bulgarian text, no internal ids;
  3. DELETE of a Sent / Rejected / Accepted / Superseded offer, or of a draft that is a new
     version of one → 409 OFFER_IN_USE, nothing changed; an unsent draft is still removable;
  4. accepting the CURRENT version works and writes a canonical AuditEvent with the exact
     version and the approval method (internal and magic link);
  5. a sent offer is cancelled instead (status Cancelled + reason + AuditEvent, link revoked);
  6. Idempotency-Key: missing → 428 nothing written; replay → the first result, written once;
  7. concurrency ×10: new-version ∥ accept of the old one → never both; two new-versions → one;
     new-version ∥ public approve → never both;
  8. forbidden: roles without the right, another tenant, a deployment without transactions.

Every transactional scenario runs on a REAL MongoDB replica set (``W0_03_REAL_MONGO_URL``,
local only), in PERMISSION_SERVICE_MODE off / shadow / enforce. The checks that refuse
before any transaction opens also run on mongomock.

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27017/?replicaSet=rs0' \\
        PYTHONPATH=. pytest tests/test_off_01_offer_version_accept.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import uuid

import pytest

from tests.test_r0_05_pay_run_selected_only import _real_refusal, _token

ORG_A, ORG_B = "ORG-OFF01-A", "ORG-OFF01-B"
USERS = {
    "owner-a": (ORG_A, "Owner"), "admin-a": (ORG_A, "Admin"), "acct-a": (ORG_A, "Accountant"),
    "viewer-a": (ORG_A, "Viewer"), "site-a": (ORG_A, "SiteManager"), "site-x": (ORG_A, "SiteManager"),
    "tech-a": (ORG_A, "Technician"), "admin-b": (ORG_B, "Admin"),
}
MODES = ["off", "shadow", "enforce"]
PRJ_A, PRJ_B = "prj-off01-a", "prj-off01-b"
TOKEN = "tok" + "a" * 21
COLLS = ("offers", "offer_events", "offer_versions", "audit_events", "audit_logs", "audit_idempotency",
         "media_files")
#: OFF-02 R67: in enforce a role refused an offer write leaves a permission-denied audit event
#: (offer writes are significant actions) — "nothing written" compares the business data.
BIZ = ("offers", "offer_events", "offer_versions", "audit_logs", "media_files")

REAL = pytest.param("real", marks=pytest.mark.skipif(bool(_real_refusal()),
                                                     reason=_real_refusal() or "ok"))


@pytest.fixture(params=[REAL])
def backend(request):
    """Transactional scenarios: a real replica set only (mongomock has no transactions)."""
    return request.param


@pytest.fixture(params=["mongomock", REAL])
def any_backend(request):
    return request.param


@pytest.fixture(params=MODES)
def mode(request):
    return request.param


def hdr(uid, key=None):
    """Auth headers; ``key=None`` sends a fresh Idempotency-Key, a string that key, False none."""
    org, role = USERS[uid]
    h = _token(uid, org, role)
    if key is None:
        key = "auto-" + uuid.uuid4().hex
    if key:
        h["Idempotency-Key"] = key
    return h


def pub(key=None):
    """Headers of the public (unauthenticated) review link."""
    if key is None:
        key = "pub-" + uuid.uuid4().hex
    return {"Idempotency-Key": key} if key else {}


# ═══════════════════════════════════════════════════════════════════ harness
class _Dbs:
    def __init__(self, backend):
        tag = uuid.uuid4().hex[:10]
        self.backend, self.client = backend, None
        self.names = ("off01_op_" + tag, "off01_sys_" + tag)

    async def __aenter__(self):
        if self.backend == "real":
            from motor.motor_asyncio import AsyncIOMotorClient
            from tests.test_w0_03c_real_mongo import REAL_URL
            self.client = AsyncIOMotorClient(REAL_URL, serverSelectionTimeoutMS=5000)
        else:
            from mongomock_motor import AsyncMongoMockClient
            self.client = AsyncMongoMockClient()
        return self.client[self.names[0]], self.client[self.names[1]]

    async def __aexit__(self, *exc):
        if self.backend == "real":
            for name in self.names:
                await self.client.drop_database(name)
            self.client.close()


def offer_doc(oid, status="Sent", version=1, org=ORG_A, project=PRJ_A, token=None, parent=None,
              total=1200.0, **extra):
    doc = {
        "id": oid, "org_id": org, "project_id": project, "offer_no": "OFF-0001",
        "title": "Баня", "status": status, "version": version, "parent_offer_id": parent,
        "currency": "EUR", "vat_percent": 20,
        "lines": [{"id": "ln-" + oid, "activity_name": "Плочки", "unit": "m2", "qty": 10,
                   "material_unit_cost": 40, "labor_unit_cost": 60, "line_total": 1000.0}],
        "subtotal": 1000.0, "vat_amount": 200.0, "total": total, "notes": "",
        "created_at": "2026-11-01T10:00:00+00:00", "updated_at": "2026-11-01T10:00:00+00:00",
        "sent_at": "2026-11-02T10:00:00+00:00" if status != "Draft" else None, "accepted_at": None,
    }
    if token:
        doc["review_token"] = token
    doc.update(extra)
    return doc


async def _seed(op, sysdb):
    from app.permissions.catalog import LEGACY_ROLE_MAP
    for org in (ORG_A, ORG_B):
        await op.organizations.insert_one({"id": org, "name": "Org " + org, "phone": "1", "email": "o@x"})
        await op.subscriptions.insert_one({"id": "sub-" + org, "org_id": org, "plan_id": "enterprise",
                                           "status": "active"})
        await sysdb.tenant_registry.insert_one({"id": org, "legacy_org_id": org, "status": "active",
                                                "database_name": op.name})
    for uid, (org, role) in USERS.items():
        await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": True,
                                   "email": uid + "@off01.example", "first_name": uid, "last_name": "T"})
        await sysdb.tenant_memberships.insert_one({"id": "tm_" + uid, "user_id": uid, "tenant_id": org,
                                                   "status": "active"})
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra_" + uid, "user_id": uid, "tenant_id": org, "role_id": LEGACY_ROLE_MAP[role],
            "scope_type": "company", "scope_id": None, "module": None, "permissions": [],
            "status": "active", "sync_source": "users.role"})
    # Addendum A §3: the tenant's file store (media_files — the File Registry W0-06 is not built)
    for fid, org, ctype, cid in (("file-123", ORG_A, None, None), ("file-prj", ORG_A, "project", PRJ_A),
                                 ("file-other-prj", ORG_A, "project", "prj-elsewhere"),
                                 ("file-of-b", ORG_B, None, None)):
        await op.media_files.insert_one({"id": fid, "org_id": org, "owner_user_id": "admin-a",
                                         "filename": fid + ".pdf", "stored_filename": fid + ".pdf",
                                         "context_type": ctype, "context_id": cid})
    for prj, org in ((PRJ_A, ORG_A), (PRJ_B, ORG_B)):
        await op.projects.insert_one({"id": prj, "org_id": org, "code": prj, "name": prj,
                                      "status": "Active"})
    await op.project_team.insert_one({"id": "pt-site-a", "org_id": ORG_A, "project_id": PRJ_A,
                                      "user_id": "site-a", "role_in_project": "SiteManager",
                                      "active": True})


def _app(monkeypatch, op, sysdb, mode):
    from fastapi import FastAPI
    import app.db as appdb
    from app.deps import auth as deps_auth, modules as deps_modules
    from app.master_data.deps import ENV_MODE
    from app.routes import finance as r_finance, offer_versions as r_versions, offers as r_offers
    from app.tenancy import guard, registry, resolver
    from app.utils import audit as u_audit

    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", mode)
    for module in (appdb, deps_auth, deps_modules, r_finance, r_offers, r_versions, u_audit):
        monkeypatch.setattr(module, "db", op)
    # SEC-02 (main ea57121): the finance-read guard on the offer PDF compares the request's
    # tenant database with the permission modules' legacy handle — the same scratch db here
    import importlib
    for name in ("app.permissions.money_write", "app.permissions.finance_read"):
        module = importlib.import_module(name)
        if hasattr(module, "db"):
            monkeypatch.setattr(module, "db", op)
    monkeypatch.setattr(registry, "system_db", sysdb)
    for coll in ("tenant_registry", "tenant_memberships", "tenant_role_assignments"):
        monkeypatch.setattr(registry, coll, sysdb[coll])

    async def _get_db(tenant_id, require_operational=False):
        return op
    monkeypatch.setattr(resolver, "get_tenant_db", _get_db)
    monkeypatch.setattr(guard, "get_tenant_db", _get_db)
    app = FastAPI()
    app.include_router(r_offers.router, prefix="/api")
    app.include_router(r_versions.router, prefix="/api")
    return app


async def _bootstrap_indexes(op):
    from scripts.w0_04_bootstrap_audit_indexes import PLANNED_INDEXES
    for coll, keys, opts in PLANNED_INDEXES:
        await op[coll].create_index(keys, **opts)


def run(monkeypatch, backend, mode, scenario):
    import httpx

    async def go():
        async with _Dbs(backend) as (op, sysdb):
            await _bootstrap_indexes(op)
            await _seed(op, sysdb)
            app = _app(monkeypatch, op, sysdb, mode)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://off01") as c:
                return await scenario(c, op)
    return asyncio.run(go())


async def snap(op, colls=COLLS):
    import bson
    out = {}
    for coll in colls:
        docs = await op[coll].find({}, {"_id": 0}).to_list(None)
        out[coll] = sorted(bson.BSON.encode({k: d[k] for k in sorted(d)}) for d in docs)
    return out


async def get(op, oid):
    return await op.offers.find_one({"id": oid}, {"_id": 0})


async def events(op, action):
    return await op.audit_events.find({"action": action}, {"_id": 0}).to_list(None)


def code(r):
    d = r.json().get("detail")
    return d.get("error_code") if isinstance(d, dict) else None


async def new_version(c, oid, who="admin-a", key=None):
    return await c.post("/api/offers/%s/new-version" % oid, headers=hdr(who, key))


# BOT4-20 (FLOW-003): an internal acceptance needs its written carrier. ``body=None`` = the bare button.
SIGNED = {"approval_method": "signed_pdf", "evidence_file_id": "file-123"}


async def accept(c, oid, who="admin-a", key=None, body=SIGNED):
    return await c.post("/api/offers/%s/accept" % oid, headers=hdr(who, key), json=body)


async def respond(c, token, action="approve", key=None):
    return await c.post("/api/offers/review/%s/respond" % token, headers=pub(key),
                        json={"action": action, "comment": "ok", "client_name": "Иван"})


async def cancel(c, oid, who="admin-a", key=None, reason="клиентът се отказа"):
    body = {"reason": reason} if reason is not None else {}
    return await c.post("/api/offers/%s/cancel" % oid, headers=hdr(who, key), json=body)


# ═══════════════════════════════════════════ 1. FG-129: the old version via /accept
def test_01_superseded_version_cannot_be_accepted(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        r = await new_version(c, "o1")
        assert r.status_code == 200, r.text
        v2 = r.json()
        assert v2["version"] == 2 and v2["parent_offer_id"] == "o1" and v2["status"] == "Draft"
        assert "review_token" not in v2

        old = await get(op, "o1")
        assert old["status"] == "Superseded" and old["superseded_by"] == v2["id"]
        assert old["superseded_by_user"] == "admin-a" and old["superseded_at"]
        assert old["status_before_supersede"] == "Sent"
        assert old["review_token"] == TOKEN                         # kept, not deleted
        assert old["review_token_status"] == "revoked"
        assert old["review_token_revoked_reason"] == "superseded"
        ev = await events(op, "offers.offer.superseded")
        assert len(ev) == 1 and ev[0]["entity_id"] == "o1" and ev[0]["entity_version"] == "1"
        assert ev[0]["structured_diff"]["superseded_by"] == v2["id"]

        before = await snap(op)
        r = await accept(c, "o1")
        assert r.status_code == 409, r.text
        assert code(r) == "OFFER_VERSION_SUPERSEDED"
        after = await snap(op)
        for coll in ("offers", "audit_events", "audit_logs", "offer_events"):
            assert after[coll] == before[coll], coll

        # the old version cannot be versioned again either (the chain has one head)
        r = await new_version(c, "o1")
        assert r.status_code == 409 and code(r) == "OFFER_VERSION_SUPERSEDED", r.text
    run(monkeypatch, backend, mode, scenario)


# ═════════════════════════════════════ 2. FG-129: the old version via the public link
def test_02_superseded_version_cannot_be_approved_by_the_old_link(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        r = await new_version(c, "o1")
        assert r.status_code == 200, r.text
        v2_id = r.json()["id"]
        before = await snap(op)
        for action in ("approve", "reject", "revision"):
            r = await respond(c, TOKEN, action)
            assert r.status_code == 409, r.text
            detail = r.json()["detail"]
            assert detail["error_code"] == "OFFER_VERSION_SUPERSEDED"
            text = r.text
            for internal in (v2_id, "o1", ORG_A, PRJ_A, "admin-a", "superseded_by"):
                assert internal not in text, internal
            assert any("Ѐ" <= ch <= "ӿ" for ch in detail["message"])   # Bulgarian
        after = await snap(op)
        for coll in ("offers", "audit_events", "offer_events"):
            assert after[coll] == before[coll], coll
        # the review page says the version is replaced and shows nothing of it (FG-138)
        g = await c.get("/api/offers/review/" + TOKEN)
        assert g.status_code == 410 and code(g) == "OFFER_VERSION_SUPERSEDED", g.text
        assert (await get(op, "o1"))["status"] == "Superseded"
    run(monkeypatch, backend, mode, scenario)


# ═════════════════════════════════════════════════ 3. FG-130: no delete of a used offer
def test_03_sent_offer_is_never_deleted(monkeypatch, any_backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o-sent", token=TOKEN))
        await op.offers.insert_one(offer_doc("o-rej", status="Rejected", token="t2" + "b" * 22))
        await op.offers.insert_one(offer_doc("o-acc", status="Accepted"))
        await op.offers.insert_one(offer_doc("o-sup", status="Superseded", superseded_by="o-v2"))
        await op.offers.insert_one(offer_doc("o-can", status="Cancelled"))
        await op.offers.insert_one(offer_doc("o-v2", status="Draft", version=2, parent="o-sup"))
        await op.offers.insert_one(offer_doc("o-rev", status="NeedsRevision"))
        # a draft that was sent once (sent_at kept) is a used record too
        await op.offers.insert_one(offer_doc("o-was-sent", status="Draft",
                                             sent_at="2026-11-02T10:00:00+00:00"))
        await op.offers.insert_one(offer_doc("o-draft", status="Draft"))
        before = await snap(op)
        for oid in ("o-sent", "o-rej", "o-acc", "o-sup", "o-can", "o-v2", "o-rev", "o-was-sent"):
            r = await c.delete("/api/offers/" + oid, headers=hdr("admin-a"))
            assert r.status_code == 409, (oid, r.text)
            assert code(r) == "OFFER_IN_USE", oid
        after = await snap(op)
        assert after == before                                   # nothing deleted, nothing written

        # an unsent draft is still removable (unchanged rule)
        r = await c.delete("/api/offers/o-draft", headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        assert await get(op, "o-draft") is None
        # roles: R67 (Krum 09.11.2026) — Owner / Admin / Accountant; every other role 403
        await op.offers.insert_one(offer_doc("o-draft2", status="Draft"))
        for who in ("site-a", "viewer-a", "tech-a"):
            r = await c.delete("/api/offers/o-draft2", headers=hdr(who))
            assert r.status_code == 403, (who, r.text)
        assert await get(op, "o-draft2") is not None
        r = await c.delete("/api/offers/o-draft2", headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
    run(monkeypatch, any_backend, mode, scenario)


# ════════════════════════════════════════════ 4. accepting the CURRENT version works
def test_04_current_version_is_accepted_with_exact_version_evidence(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        r = await new_version(c, "o1")
        v2_id = r.json()["id"]
        r = await c.post("/api/offers/%s/send" % v2_id, headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        v2_token = r.json()["review_token"]
        assert v2_token != TOKEN
        assert (await get(op, v2_id))["review_token_version"] == 2

        r = await accept(c, v2_id, key="acc-1",
                         body={"approval_method": "signed_pdf", "evidence_file_id": "file-123"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "Accepted"
        doc = await get(op, v2_id)
        assert doc["status"] == "Accepted" and doc["accepted_by"] == "admin-a"
        assert doc["approval"]["method"] == "signed_pdf" and doc["approval"]["version"] == 2
        assert doc["approval"]["evidence_file_id"] == "file-123"
        ev = await events(op, "offers.offer.accepted")
        assert len(ev) == 1
        e = ev[0]
        assert e["entity_id"] == v2_id and e["entity_version"] == "2" and e["tenant_id"] == ORG_A
        assert e["source_flow"] == "FLOW-003" and e["actor_id"] == "admin-a"
        assert e["idempotency_key"] == "acc-1" and e["related_file_ids"] == ["file-123"]
        assert e["structured_diff"]["approval_method"] == "signed_pdf"
        assert e["structured_diff"]["total"] == 1200.0

        # replay: the same key → the first result, nothing written twice
        before = await snap(op)
        r2 = await accept(c, v2_id, key="acc-1",
                          body={"approval_method": "signed_pdf", "evidence_file_id": "file-123"})
        assert r2.status_code == 200 and r2.json() == r.json(), r2.text
        after = await snap(op)
        for coll in ("offers", "audit_events", "audit_logs"):
            assert after[coll] == before[coll], coll
        # same key, other request → 409; new key on an accepted offer → 400 (not Sent)
        r3 = await accept(c, v2_id, key="acc-1",
                          body={"approval_method": "signed_pdf", "evidence_file_id": "file-prj"})
        assert r3.status_code == 409 and code(r3) == "IDEMPOTENCY_KEY_REUSED", r3.text
        r4 = await accept(c, v2_id)
        assert r4.status_code == 400, r4.text
        # an unknown approval method is refused before anything is written
        await op.offers.insert_one(offer_doc("o3", token="t3" + "c" * 22))
        r5 = await accept(c, "o3", body={"approval_method": "verbal"})
        assert r5.status_code == 422, r5.text
        assert (await get(op, "o3"))["status"] == "Sent"
        # BOT4-20: no carrier (the bare button or the method named outright) → 422, nothing written
        before = await snap(op)
        for bare in (None, {}, {"approval_method": "internal_unspecified"},
                     {"approval_method": "internal_unspecified", "evidence_file_id": "file-123"},
                     {"note": "потвърди по телефона"}):
            r6 = await accept(c, "o3", body=bare)
            assert r6.status_code == 422 and code(r6) == "APPROVAL_CARRIER_REQUIRED", (bare, r6.text)
        after = await snap(op)
        for coll in ("offers", "audit_events", "audit_logs"):
            assert after[coll] == before[coll], coll
        # the refused key is free: with the signed file the same offer is accepted
        r7 = await accept(c, "o3")
        assert r7.status_code == 200, r7.text
        assert (await get(op, "o3"))["approval"]["method"] == "signed_pdf"
    run(monkeypatch, backend, mode, scenario)


def test_05_current_version_is_approved_by_its_link(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN, review_token_version=1))
        r = await respond(c, TOKEN, "approve", key="p-1")
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "status": "Accepted"}
        doc = await get(op, "o1")
        assert doc["status"] == "Accepted" and doc["approval"]["method"] == "magic_link"
        assert doc["approval"]["version"] == 1 and doc["client_name"] == "Иван"
        ev = await events(op, "offers.offer.client_approved")
        assert len(ev) == 1
        e = ev[0]
        assert e["actor_type"] == "external_principal" and e["entity_version"] == "1"
        assert e["source_channel"] == "magic_link" and e["idempotency_key"] == "p-1"
        assert TOKEN not in str(e)                                   # the link is not logged
        # replay
        before = await snap(op)
        r2 = await respond(c, TOKEN, "approve", key="p-1")
        assert r2.status_code == 200 and r2.json() == r.json()
        assert await snap(op) == before
        # already processed → unchanged 400 text
        r3 = await respond(c, TOKEN, "reject")
        assert r3.status_code == 400, r3.text
        # reject / revision on another current version write their own event
        await op.offers.insert_one(offer_doc("o2", token="t2" + "d" * 22))
        r4 = await respond(c, "t2" + "d" * 22, "revision")
        assert r4.status_code == 200 and r4.json()["status"] == "NeedsRevision", r4.text
        assert len(await events(op, "offers.offer.client_revision_requested")) == 1
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════ 5. cancel instead of delete
def test_06_sent_offer_is_cancelled_not_deleted(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        r = await cancel(c, "o1", reason=None)
        assert r.status_code == 400 and code(r) == "REASON_REQUIRED", r.text
        r = await cancel(c, "o1", reason="   ")
        assert r.status_code == 400 and code(r) == "REASON_REQUIRED", r.text
        for who in ("viewer-a", "site-a", "tech-a"):                   # R67: not a writer
            r = await cancel(c, "o1", who=who)
            assert r.status_code == 403, (who, r.text)
        assert (await get(op, "o1"))["status"] == "Sent"

        r = await cancel(c, "o1", key="c-1")
        assert r.status_code == 200, r.text
        doc = await get(op, "o1")
        assert doc["status"] == "Cancelled" and doc["cancel_reason"] == "клиентът се отказа"
        assert doc["cancelled_by"] == "admin-a" and doc["cancelled_at"]
        assert doc["status_before_cancel"] == "Sent"
        assert doc["review_token"] == TOKEN and doc["review_token_status"] == "revoked"
        assert doc["review_token_revoked_reason"] == "cancelled"
        ev = await events(op, "offers.offer.cancelled")
        assert len(ev) == 1 and ev[0]["reason"] == "клиентът се отказа"
        assert ev[0]["idempotency_key"] == "c-1" and ev[0]["entity_version"] == "1"
        # replay
        before = await snap(op)
        r2 = await cancel(c, "o1", key="c-1")
        assert r2.status_code == 200 and r2.json() == r.json()
        assert await snap(op) == before
        # cancelled: no accept, no client answer, no second cancel
        r = await accept(c, "o1")
        assert r.status_code == 400, r.text
        r = await respond(c, TOKEN, "approve")
        assert r.status_code == 409 and code(r) == "OFFER_NOT_OPEN", r.text
        assert "o1" not in r.text and ORG_A not in r.text
        r = await cancel(c, "o1")
        assert r.status_code == 409 and code(r) == "OFFER_NOT_CANCELLABLE", r.text

        # an accepted offer is not cancelled here (canon silent → debt D-OFF01-3)
        await op.offers.insert_one(offer_doc("o-acc", status="Accepted"))
        r = await cancel(c, "o-acc")
        assert r.status_code == 409 and code(r) == "OFFER_NOT_CANCELLABLE", r.text
        # a never-sent draft is deleted, not cancelled
        await op.offers.insert_one(offer_doc("o-d", status="Draft"))
        r = await cancel(c, "o-d")
        assert r.status_code == 409 and code(r) == "OFFER_NOT_CANCELLABLE", r.text
        # a draft new version (cannot be deleted) can be cancelled
        await op.offers.insert_one(offer_doc("o-v2", status="Draft", version=2, parent="o-x"))
        r = await cancel(c, "o-v2")
        assert r.status_code == 200, r.text
        # another tenant: 404, nothing changed
        r = await cancel(c, "o-acc", who="admin-b")
        assert r.status_code == 404, r.text
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════════════════════════ 6. Idempotency-Key
def test_07_contractual_writes_without_a_key_are_refused(monkeypatch, any_backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        before = await snap(op)
        for r in (await new_version(c, "o1", key=False), await accept(c, "o1", key=False),
                  await cancel(c, "o1", key=False), await respond(c, TOKEN, key=False)):
            assert r.status_code == 428, r.text
            assert code(r) == "IDEMPOTENCY_KEY_REQUIRED"
        assert await snap(op) == before
        # permission and tenant checks still come first (unchanged answers)
        r = await accept(c, "o1", who="site-a", key=False)
        assert r.status_code == 403, r.text
        r = await accept(c, "o1", who="admin-b", key=False)
        assert r.status_code == 404, r.text
        r = await respond(c, "nope" * 6, key=False)
        assert r.status_code == 404, r.text
    run(monkeypatch, any_backend, mode, scenario)


def test_08_without_transactions_nothing_is_written(monkeypatch, mode):
    """A deployment that cannot run transactions refuses the write (503), writes nothing."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        await op.offers.insert_one(offer_doc("od", status="Draft"))
        before = await snap(op, ("offers", "offer_events", "audit_events", "audit_logs"))
        for r in (await new_version(c, "o1"), await accept(c, "o1"), await cancel(c, "o1"),
                  await respond(c, TOKEN),
                  # FG-144 sweep: reject and send are transactions too
                  await c.post("/api/offers/o1/reject", headers=hdr("admin-a"), json={"reason": "x"}),
                  await c.post("/api/offers/od/send", headers=hdr("admin-a"))):
            assert r.status_code == 503, r.text
            assert code(r) == "TRANSACTIONS_UNAVAILABLE"
        assert await snap(op, ("offers", "offer_events", "audit_events", "audit_logs")) == before
        assert not await op.offer_versions.count_documents({})          # no send snapshot
    run(monkeypatch, "mongomock", mode, scenario)


# ════════════════════════════════════════════════════════════════════ 7. concurrency
ROUNDS = 10


def test_09_new_version_races_accept_of_the_old_one(monkeypatch, backend, mode):
    async def scenario(c, op):
        for i in range(ROUNDS):
            oid = "race-%d" % i
            await op.offers.insert_one(offer_doc(oid, token="tr%02d" % i + "e" * 20))
            a, b = await asyncio.gather(new_version(c, oid), accept(c, oid))
            ok = [r for r in (a, b) if r.status_code == 200]
            assert len(ok) == 1, (i, a.status_code, a.text, b.status_code, b.text)
            doc = await get(op, oid)
            children = await op.offers.count_documents({"parent_offer_id": oid})
            if a.status_code == 200:                    # the new version won
                assert doc["status"] == "Superseded" and children == 1
                assert b.status_code == 409, b.text
                assert not await op.audit_events.count_documents(
                    {"action": "offers.offer.accepted", "entity_id": oid})
            else:                                       # the acceptance won
                assert doc["status"] == "Accepted" and not doc.get("superseded_by")
                assert children == 0
                assert a.status_code == 409, a.text
    run(monkeypatch, backend, mode, scenario)


def test_10_two_new_versions_only_one_wins(monkeypatch, backend, mode):
    async def scenario(c, op):
        for i in range(ROUNDS):
            oid = "twin-%d" % i
            await op.offers.insert_one(offer_doc(oid))
            a, b = await asyncio.gather(new_version(c, oid), new_version(c, oid))
            codes = sorted((a.status_code, b.status_code))
            assert codes == [200, 409], (i, a.text, b.text)
            assert await op.offers.count_documents({"parent_offer_id": oid}) == 1
            win = a if a.status_code == 200 else b
            assert (await get(op, oid))["superseded_by"] == win.json()["id"]
            assert len([e for e in await events(op, "offers.offer.superseded")
                        if e["entity_id"] == oid]) == 1
    run(monkeypatch, backend, mode, scenario)


def test_11_new_version_races_the_public_approval(monkeypatch, backend, mode):
    async def scenario(c, op):
        for i in range(ROUNDS):
            oid, tok = "pub-%d" % i, "tp%02d" % i + "f" * 20
            await op.offers.insert_one(offer_doc(oid, token=tok))
            a, b = await asyncio.gather(new_version(c, oid), respond(c, tok, "approve"))
            ok = [r for r in (a, b) if r.status_code == 200]
            assert len(ok) == 1, (i, a.status_code, a.text, b.status_code, b.text)
            doc = await get(op, oid)
            if a.status_code == 200:
                assert doc["status"] == "Superseded"
                assert b.status_code == 409 and code(b) == "OFFER_VERSION_SUPERSEDED", b.text
            else:
                assert doc["status"] == "Accepted" and not doc.get("superseded_by")
                assert await op.offers.count_documents({"parent_offer_id": oid}) == 0
    run(monkeypatch, backend, mode, scenario)


# ═════════════════════════════════════════════════════════════════════ 8. forbidden
def test_12_forbidden_roles_and_other_tenant(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        await op.offers.insert_one(offer_doc("ob", org=ORG_B, project=PRJ_B))
        before = await snap(op, BIZ)
        # R67 (Krum 09.11.2026): offers are written only by Owner / Admin / Accountant
        for who in ("site-a", "viewer-a", "tech-a"):
            assert (await accept(c, "o1", who=who)).status_code == 403, who
        for who in ("site-a", "site-x", "viewer-a", "tech-a"):        # the project manager too
            assert (await new_version(c, "o1", who=who)).status_code == 403, who
        for r in (await accept(c, "o1", who="admin-b"), await new_version(c, "o1", who="admin-b"),
                  await accept(c, "ob"), await new_version(c, "ob"), await cancel(c, "ob")):
            assert r.status_code == 404, r.text
        assert await snap(op, BIZ) == before
        # the Accountant may version (R67)
        r = await new_version(c, "o1", who="acct-a")
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, mode, scenario)


# ═════════════════════════════════════════════ Addendum A (07.11) — audit OFF79-01/02
def _snapshot(oid, n=1, total=12.0):
    return {"id": "ver-%s-%d" % (oid, n), "org_id": ORG_A, "project_id": PRJ_A, "offer_id": oid,
            "version_number": n, "created_at": "2026-11-01T09:00:00+00:00", "created_by": "admin-a",
            "note": "old", "is_auto_backup": False,
            "snapshot_json": {"title": "Баня", "currency": "EUR", "vat_percent": 20, "notes": "",
                              "lines": [{"id": "ln-x", "activity_name": "Плочки", "unit": "m2",
                                         "qty": 1, "material_unit_cost": 5, "labor_unit_cost": 5,
                                         "line_total": 10.0}],
                              "subtotal": 10.0, "vat_amount": 2.0, "total": total}}


def test_13_restore_and_snapshot_delete_only_on_an_unsent_draft(monkeypatch, any_backend, mode):
    """OFF79-01 = D-OFF01-7: restore rewrote a Sent offer 1200 → 12 and the client accepted 12."""
    async def scenario(c, op):
        used = {"o-sent": dict(status="Sent", token=TOKEN),
                "o-acc": dict(status="Accepted"),
                "o-sup": dict(status="Superseded", superseded_by="o-v2"),
                "o-can": dict(status="Cancelled"),
                "o-rej": dict(status="Rejected"),
                "o-v2": dict(status="Draft", version=2, parent="o-sup"),
                "o-was-sent": dict(status="Draft", sent_at="2026-11-02T10:00:00+00:00")}
        for oid, kw in used.items():
            await op.offers.insert_one(offer_doc(oid, **kw))
            await op.offer_versions.insert_one(_snapshot(oid, 1))
            await op.offer_versions.insert_one(_snapshot(oid, 2))
        before = await snap(op)
        for oid in used:
            r = await c.post("/api/offers/%s/versions/1/restore" % oid, headers=hdr("admin-a"))
            assert r.status_code == 409 and code(r) == "OFFER_IN_USE", (oid, r.text)
            r = await c.delete("/api/offers/%s/versions/1" % oid, headers=hdr("admin-a"))
            assert r.status_code == 409 and code(r) == "OFFER_IN_USE", (oid, r.text)
        assert await snap(op) == before                    # 1200 stays 1200, no snapshot gone
        assert (await get(op, "o-sent"))["total"] == 1200.0

        # a never-sent draft: restore and snapshot delete still work (unchanged rule)
        await op.offers.insert_one(offer_doc("o-d", status="Draft"))
        await op.offer_versions.insert_one(_snapshot("o-d", 1))
        await op.offer_versions.insert_one(_snapshot("o-d", 2))
        r = await c.post("/api/offers/o-d/versions/1/restore", headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        assert (await get(op, "o-d"))["total"] == 12.0
        r = await c.delete("/api/offers/o-d/versions/2", headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
    run(monkeypatch, any_backend, mode, scenario)


def test_14_accepted_offer_gets_no_new_version(monkeypatch, backend, mode):
    """D-OFF01-2 (FLOW-003 „След приемане … само при ново възлагане/анекс“; FLOW-005)."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o-acc", status="Accepted"))
        before = await snap(op)
        r = await new_version(c, "o-acc")
        assert r.status_code == 409 and code(r) == "OFFER_ACCEPTED_USE_ANNEX", r.text
        after = await snap(op)          # the refused key stays recorded as failed (W0-04)
        for coll in ("offers", "offer_events", "audit_events", "audit_logs"):
            assert after[coll] == before[coll], coll

        # Sent v1 → v2 → v1 Superseded; v2 sent and accepted → exactly one accepted version
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        v2 = (await new_version(c, "o1")).json()["id"]
        assert (await get(op, "o1"))["status"] == "Superseded"
        assert (await c.post("/api/offers/%s/send" % v2, headers=hdr("admin-a"))).status_code == 200
        assert (await accept(c, v2)).status_code == 200
        assert (await accept(c, "o1")).status_code == 409
        assert (await new_version(c, v2)).status_code == 409
        chain = await op.offers.count_documents({"id": {"$in": ["o1", v2]}, "status": "Accepted"})
        assert chain == 1

        # Draft and Rejected may be versioned; the old one is superseded
        for oid, st in (("o-dr", "Draft"), ("o-rj", "Rejected")):
            await op.offers.insert_one(offer_doc(oid, status=st))
            r = await new_version(c, oid)
            assert r.status_code == 200, (oid, r.text)
            old = await get(op, oid)
            assert old["status"] == "Superseded" and old["status_before_supersede"] == st
    run(monkeypatch, backend, mode, scenario)


def test_15_accept_evidence_must_be_a_file_of_this_tenant(monkeypatch, backend, mode):
    """D-OFF01-5 / OFF79-02 (CLAUDE.md §2.6): the evidence file must exist in this tenant's
    file store and be linked (or linkable) to the offer's project."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        before = await snap(op)
        for fid, want in (("file-of-nobody", "EVIDENCE_FILE_NOT_FOUND"),
                          ("file-of-b", "EVIDENCE_FILE_NOT_FOUND"),
                          ("file-other-prj", "EVIDENCE_FILE_NOT_LINKABLE")):
            r = await accept(c, "o1", body={"approval_method": "signed_pdf", "evidence_file_id": fid})
            assert r.status_code == 422 and code(r) == want, (fid, r.text)
            assert ORG_B not in r.text
        after = await snap(op)
        for coll in ("offers", "audit_events", "audit_logs", "media_files"):
            assert after[coll] == before[coll], coll
        r = await accept(c, "o1", body={"approval_method": "signed_pdf", "evidence_file_id": "file-prj"})
        assert r.status_code == 200, r.text
        assert (await get(op, "o1"))["approval"]["evidence_file_id"] == "file-prj"
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════ audit OFF79-03 / legacy pairs (orchestrator, 07.11, after 449c1f4)
def test_16_restore_or_edit_racing_send_never_leaves_a_sent_offer_unlike_its_snapshot(
        monkeypatch, backend, mode):
    """OFF79-03: restore read „Draft“, then wrote unconditionally — racing /send it left the
    offer Sent at 12 while the send snapshot said 1200. Every draft write is now a CAS.

    Codex F-79 (test_16 timing): the two orderings that matter are FORCED with pause hooks
    placed right after each side has read the offer — never left to the scheduler:
      * send_first — the rival pauses after its read, /send commits, the rival resumes and
        must lose its CAS (409 OFFER_IN_USE);
      * rival_first — /send pauses after its read (before its transaction), the rival
        commits, /send resumes and must lose its CAS (409 OFFER_CHANGED);
    plus free races, where only the invariant is checked."""
    import app.routes.offer_versions as r_versions
    import app.routes.offers as r_offers
    gate = {}

    def hooked(original):
        async def hook(*args, side, **kw):
            g = gate.get(side)
            if g:
                g["reached"].set()
                await g["go"].wait()
            return await original(*args, **kw)
        return hook
    tx, used, can = r_offers._in_transaction, r_versions._draft_was_used, r_offers.can_edit_offer
    send_hook, used_hook, can_hook = hooked(tx), hooked(used), hooked(can)
    monkeypatch.setattr(r_offers, "_in_transaction", lambda body: send_hook(body, side="send"))
    monkeypatch.setattr(r_versions, "_draft_was_used",
                        lambda tenant, offer: used_hook(tenant, offer, side="rival"))
    monkeypatch.setattr(r_offers, "can_edit_offer",
                        lambda user, offer: can_hook(user, offer, side="rival"))

    async def ordered(paused_side, paused_call, other_call):
        """Start the paused side, wait until it has read the offer, run the other side to the
        end, then let the paused side finish."""
        g = gate[paused_side] = {"reached": asyncio.Event(), "go": asyncio.Event()}
        task = asyncio.ensure_future(paused_call)
        await asyncio.wait_for(g["reached"].wait(), 10)
        other = await other_call
        g["go"].set()
        paused = await task
        gate.pop(paused_side)
        return paused, other

    async def scenario(c, op):
        stats = {"restore": 0, "send": 0, "lines": 0}
        orderings = {"send_first": 0, "rival_first": 0}
        for i in range(ROUNDS):
            for rival in ("restore", "lines"):
                for order in ("send_first", "rival_first", "free"):
                    oid = "rr-%s-%s-%d" % (rival, order, i)
                    await op.offers.insert_one(offer_doc(oid, status="Draft"))
                    await op.offer_versions.insert_one(_snapshot(oid, 1, total=12.0))
                    if rival == "restore":
                        other = c.post("/api/offers/%s/versions/1/restore" % oid, headers=hdr("admin-a"))
                    else:
                        other = c.put("/api/offers/%s/lines" % oid, headers=hdr("admin-a"), json={
                            "lines": [{"activity_name": "Плочки", "unit": "m2", "qty": 1,
                                       "material_unit_cost": 5, "labor_unit_cost": 5}]})
                    send = c.post("/api/offers/%s/send" % oid, headers=hdr("admin-a"))
                    if order == "send_first":
                        o, s = await ordered("rival", other, send)
                    elif order == "rival_first":
                        s, o = await ordered("send", send, other)
                    else:
                        s, o = await asyncio.gather(send, other)
                    # the rival either loses (409 / 403 once the offer is Sent) or finished
                    # before /send read the offer — then the send sends the rival's result
                    assert s.status_code in (200, 409) and o.status_code in (200, 403, 409), (
                        i, rival, order, s.status_code, s.text, o.status_code, o.text)
                    assert 200 in (s.status_code, o.status_code)
                    doc = await get(op, oid)
                    sent_snaps = await op.offer_versions.find(
                        {"offer_id": oid, "is_auto_backup": True, "snapshot_json.status": "Sent"},
                        {"_id": 0}).to_list(None)
                    assert _consistent(doc), doc
                    if s.status_code == 200:
                        stats["send"] += 1
                        assert doc["status"] == "Sent"
                        assert len(sent_snaps) == 1
                        assert sent_snaps[0]["snapshot_json"]["total"] == doc["total"], (rival, doc["total"])
                        assert sent_snaps[0]["snapshot_json"]["lines"] == doc["lines"]
                        if o.status_code != 200:
                            assert doc["total"] == 1200.0
                            if o.status_code == 409:
                                assert code(o) == "OFFER_IN_USE", o.text
                    else:
                        stats[rival] += 1
                        assert doc["status"] == "Draft" and doc["total"] != 1200.0
                        assert sent_snaps == []
                        assert code(s) == "OFFER_CHANGED", s.text
                    # the forced orderings have exactly one possible outcome
                    if order == "send_first":
                        orderings[order] += 1
                        assert s.status_code == 200 and o.status_code == 409, (rival, s.text, o.text)
                        assert code(o) == "OFFER_IN_USE"
                    elif order == "rival_first":
                        orderings[order] += 1
                        assert o.status_code == 200 and s.status_code == 409, (rival, s.text, o.text)
                        assert code(s) == "OFFER_CHANGED"
        assert stats["send"] > 0
        assert stats["restore"] > 0 and stats["lines"] > 0
        assert orderings == {"send_first": 2 * ROUNDS, "rival_first": 2 * ROUNDS}
    run(monkeypatch, backend, mode, scenario)


def test_17_a_legacy_pair_never_ends_with_two_accepted_versions(monkeypatch, backend, mode):
    """A v1/v2 pair linked before OFF-01 (v1 not marked superseded): once one version of the
    family is accepted, the other → 409 OFFER_FAMILY_ALREADY_ACCEPTED (internal + public)."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("ov1", token=TOKEN))
        await op.offers.insert_one(offer_doc("ov2", version=2, parent="ov1", status="Accepted"))
        before = await snap(op)
        # FG-135 (Addendum B): ov1 has a newer version → it is superseded, whatever ov2 is
        r = await accept(c, "ov1")
        assert r.status_code == 409 and code(r) == "OFFER_VERSION_SUPERSEDED", r.text
        r = await respond(c, TOKEN)
        assert r.status_code == 409 and code(r) == "OFFER_VERSION_SUPERSEDED", r.text
        assert "ov2" not in r.text and ORG_A not in r.text
        after = await snap(op)
        for coll in ("offers", "offer_events", "audit_events", "audit_logs"):
            assert after[coll] == before[coll], coll
        # a three-version chain: the accepted one is the root, the caller the grandchild
        await op.offers.insert_one(offer_doc("ow1", status="Accepted", offer_no="OFF-0009"))
        await op.offers.insert_one(offer_doc("ow2", version=2, parent="ow1", status="Rejected"))
        await op.offers.insert_one(offer_doc("ow3", version=3, parent="ow2", token="tw3" + "z" * 21))
        r = await accept(c, "ow3")
        assert r.status_code == 409 and code(r) == "OFFER_FAMILY_ALREADY_ACCEPTED", r.text

        # races: two Sent versions of one legacy family, accepted at once → exactly one
        for i in range(ROUNDS):
            a1, a2 = "lg1-%d" % i, "lg2-%d" % i
            t1, t2 = "tl1%02d" % i + "y" * 19, "tl2%02d" % i + "y" * 19
            await op.offers.insert_one(offer_doc(a1, token=t1))
            await op.offers.insert_one(offer_doc(a2, version=2, parent=a1, token=t2))
            x, y = await asyncio.gather(accept(c, a1), respond(c, t2))
            assert sorted((x.status_code, y.status_code)) == [200, 409], (i, x.text, y.text)
            loser = x if x.status_code == 409 else y
            assert code(loser) in ("OFFER_FAMILY_ALREADY_ACCEPTED", "OFFER_VERSION_SUPERSEDED"), loser.text
            assert y.status_code == 200          # FG-135: only the newest version can win
            assert await op.offers.count_documents({"id": {"$in": [a1, a2]},
                                                    "status": "Accepted"}) == 1
    run(monkeypatch, backend, mode, scenario)


def _consistent(doc):
    sub = round(sum(l.get("line_total", 0) for l in doc.get("lines", [])), 2)
    vat = round(sub * (doc.get("vat_percent") or 0) / 100, 2)
    return doc["subtotal"] == sub and doc["vat_amount"] == vat and doc["total"] == round(sub + vat, 2)


def test_18_every_write_with_derived_totals_is_one_cas(monkeypatch, backend, mode):
    """OFF79-04: PUT /offers/{id} {"vat_percent": 9} wrote the VAT, then the totals in a second,
    unchecked write — racing /send it left a Sent offer with VAT 9 and total 1200 (≠ 1090).
    Every draft write with derived totals is now ONE CAS (Draft filter + updated_at)."""
    async def scenario(c, op):
        lines_body = {"lines": [{"activity_name": "Плочки", "unit": "m2", "qty": 20,
                                 "material_unit_cost": 40, "labor_unit_cost": 60}]}
        for i in range(3 * ROUNDS):     # the race is narrow: 30 rounds per mode
            # header PUT ∥ send
            oid = "vat-%d" % i
            await op.offers.insert_one(offer_doc(oid, status="Draft"))
            p, s = await asyncio.gather(
                c.put("/api/offers/" + oid, headers=hdr("admin-a"), json={"vat_percent": 9}),
                c.post("/api/offers/%s/send" % oid, headers=hdr("admin-a")))
            assert p.status_code in (200, 403, 409) and s.status_code in (200, 409), (
                i, p.text, s.text)
            assert 200 in (p.status_code, s.status_code)
            doc = await get(op, oid)
            assert _consistent(doc), doc
            if s.status_code == 200:
                snapdoc = await op.offer_versions.find_one({"offer_id": oid}, {"_id": 0})
                assert snapdoc["snapshot_json"]["total"] == doc["total"]
                assert snapdoc["snapshot_json"]["vat_percent"] == doc["vat_percent"]
                # PUT lost → VAT 20 / 1200; PUT finished first → sent at VAT 9 / 1090
                want = {20: 1200.0, 9: 1090.0}[doc["vat_percent"]]
                assert doc["total"] == want
                assert (p.status_code == 200) == (doc["vat_percent"] == 9)
            else:
                assert doc["status"] == "Draft" and doc["vat_percent"] == 9 and doc["total"] == 1090.0
                assert p.json()["total"] == 1090.0

            # header PUT ∥ lines PUT: the stored totals always match the stored lines and VAT
            oid = "mix-%d" % i
            await op.offers.insert_one(offer_doc(oid, status="Draft"))
            p, l = await asyncio.gather(
                c.put("/api/offers/" + oid, headers=hdr("admin-a"), json={"vat_percent": 9}),
                c.put("/api/offers/%s/lines" % oid, headers=hdr("admin-a"), json=lines_body))
            assert 200 in (p.status_code, l.status_code), (i, p.text, l.text)
            for r in (p, l):
                assert r.status_code in (200, 409), r.text
                if r.status_code == 409:
                    assert code(r) == "OFFER_IN_USE"
            assert _consistent(await get(op, oid)), await get(op, oid)

        # a header PUT without VAT still keeps the totals (one write, consistent)
        await op.offers.insert_one(offer_doc("t-only", status="Draft"))
        r = await c.put("/api/offers/t-only", headers=hdr("admin-a"), json={"title": "Кухня"})
        assert r.status_code == 200 and r.json()["title"] == "Кухня" and _consistent(r.json())
        # a stale write on a sent offer → 403 (unchanged: only drafts are edited)
        await op.offers.insert_one(offer_doc("t-sent", token="tts" + "w" * 21))
        r = await c.put("/api/offers/t-sent", headers=hdr("admin-a"), json={"vat_percent": 9})
        assert r.status_code == 403, r.text
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Addendum B (07.11) — FLOW Guard pass 14
def test_19_a_version_with_a_newer_one_in_its_family_is_never_accepted(monkeypatch, backend, mode):
    """FG-135: a legacy pair (v1 Sent 1200, v2 Sent 1500, v1 never marked superseded) — the
    client accepted v1 by its old link. Any version that has a newer version (a child) in its
    family → 409 OFFER_VERSION_SUPERSEDED, whatever the child's status. No data migration."""
    async def scenario(c, op):
        for child_status in ("Sent", "Draft", "Rejected", "Cancelled"):
            p, k = "lp-" + child_status, "lc-" + child_status
            tok = ("tp" + child_status + "q" * 24)[:24]
            await op.offers.insert_one(offer_doc(p, token=tok))
            await op.offers.insert_one(offer_doc(k, version=2, parent=p, status=child_status,
                                                 total=1500.0))
            before = await snap(op)
            r = await accept(c, p)
            assert r.status_code == 409 and code(r) == "OFFER_VERSION_SUPERSEDED", (child_status, r.text)
            for action in ("approve", "reject", "revision"):
                r = await respond(c, tok, action)
                assert r.status_code == 409 and code(r) == "OFFER_VERSION_SUPERSEDED", (action, r.text)
                assert k not in r.text and ORG_A not in r.text
            r = await new_version(c, p)                 # one head per chain
            assert r.status_code == 409 and code(r) == "OFFER_VERSION_SUPERSEDED", r.text
            after = await snap(op)
            for coll in ("offers", "offer_events", "audit_events", "audit_logs"):
                assert after[coll] == before[coll], (child_status, coll)
            assert (await get(op, p))["status"] == "Sent"          # legacy row untouched
        # the newest version itself is accepted normally
        r = await accept(c, "lc-Sent")
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, mode, scenario)


def test_20_delete_racing_send_never_deletes_a_sent_offer(monkeypatch, backend, mode):
    """FG-136: DELETE ∥ send hard-deleted a just-sent offer and send answered 500."""
    async def scenario(c, op):
        for i in range(ROUNDS):
            oid = "ds-%d" % i
            await op.offers.insert_one(offer_doc(oid, status="Draft"))
            s, d = await asyncio.gather(c.post("/api/offers/%s/send" % oid, headers=hdr("admin-a")),
                                        c.delete("/api/offers/" + oid, headers=hdr("admin-a")))
            assert s.status_code in (200, 404, 409) and d.status_code in (200, 409), (
                i, s.status_code, s.text, d.status_code, d.text)
            doc = await get(op, oid)
            if s.status_code == 200:
                assert doc is not None and doc["status"] == "Sent", i
                assert d.status_code == 409 and code(d) == "OFFER_IN_USE"
            else:
                assert d.status_code == 200 and doc is None
                assert not await op.offer_versions.count_documents({"offer_id": oid})
                assert not await op.offer_events.count_documents({"offer_id": oid})
    run(monkeypatch, backend, mode, scenario)


def test_21_signed_pdf_needs_its_file_and_verified_email_its_proof(monkeypatch, backend, mode):
    """FG-137: signed_pdf without evidence_file_id was accepted (200)."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        before = await snap(op)
        r = await accept(c, "o1", body={"approval_method": "signed_pdf"})
        assert r.status_code == 422 and code(r) == "EVIDENCE_FILE_REQUIRED", r.text
        r = await accept(c, "o1", body={"approval_method": "verified_email",
                                        "evidence_file_id": "file-prj"})
        assert r.status_code == 422 and code(r) == "VERIFIED_EMAIL_NOT_SUPPORTED", r.text
        after = await snap(op)
        for coll in ("offers", "audit_events", "audit_logs"):
            assert after[coll] == before[coll], coll
        r = await accept(c, "o1", body={"approval_method": "signed_pdf", "evidence_file_id": "file-prj"})
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, mode, scenario)


def test_22_a_closed_link_shows_no_offer_content(monkeypatch, backend, mode):
    """FG-138 (first part): a revoked / superseded link returned the whole old offer with prices.
    Now: a neutral answer, no title, lines, prices or totals."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o-sup", token=TOKEN))
        await new_version(c, "o-sup")
        await op.offers.insert_one(offer_doc("o-can", token="tcan" + "k" * 20))
        await cancel(c, "o-can")
        await op.offers.insert_one(offer_doc("o-leg", token="tleg" + "k" * 20))
        await op.offers.insert_one(offer_doc("o-leg2", version=2, parent="o-leg"))
        for tok, want in ((TOKEN, "OFFER_VERSION_SUPERSEDED"), ("tcan" + "k" * 20, "OFFER_NOT_OPEN"),
                          ("tleg" + "k" * 20, "OFFER_VERSION_SUPERSEDED")):
            g = await c.get("/api/offers/review/" + tok)
            assert g.status_code == 410, g.text
            assert code(g) == want
            for leak in ("Плочки", "1200", "1000", "Баня", "lines", "total", "OFF-0001", ORG_A):
                assert leak not in g.text, (tok, leak)
        # an open link still shows the offer
        await op.offers.insert_one(offer_doc("o-open", token="topn" + "k" * 20))
        g = await c.get("/api/offers/review/" + "topn" + "k" * 20)
        assert g.status_code == 200 and g.json()["total"] == 1200.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════ R43 (Krum, 07.11.2026; FG-138 part 2): the client view of an offer
INTERNAL_COST_KEYS = ("material_unit_cost", "labor_unit_cost", "line_material_cost",
                      "line_labor_cost", "labor_hours_per_unit")


def test_23_the_client_sees_only_the_combined_unit_price(monkeypatch, backend, mode):
    """R43: the client sees only the combined unit price, quantity, value and VAT. The
    material/labour split is internal — in the review page, the respond answer and the PDF."""
    async def scenario(c, op):
        doc = offer_doc("o1", token=TOKEN)
        doc["lines"][0].update({"line_material_cost": 400.0, "line_labor_cost": 600.0,
                                "labor_hours_per_unit": 1.5, "material_unit_cost": 40.0,
                                "labor_unit_cost": 60.0})
        await op.offers.insert_one(doc)
        g = await c.get("/api/offers/review/" + TOKEN)
        assert g.status_code == 200, g.text
        body = g.json()
        for key in INTERNAL_COST_KEYS:
            assert key not in g.text, key
        line = body["lines"][0]
        assert line["unit_price"] == 100.0 and line["qty"] == 10 and line["line_total"] == 1000.0
        assert body["subtotal"] == 1000.0 and body["vat_amount"] == 200.0 and body["total"] == 1200.0
        r = await respond(c, TOKEN, "revision")
        assert r.status_code == 200 and not any(k in r.text for k in INTERNAL_COST_KEYS)

        # the offer PDF (the document sent to the client) has no material/labour columns
        # OFF79-06: never skipped — reportlab and pdfplumber are pinned in requirements.txt,
        # so a missing one fails here instead of hiding the R43 check
        p = await c.get("/api/offers/o1/pdf", headers=hdr("admin-a"))
        assert p.status_code == 200, p.text[:300]
        import io
        import pdfplumber
        with pdfplumber.open(io.BytesIO(p.content)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        assert "100.00" in text and "1000.00" in text, text
        for word in ("Мат.", "Труд", "40.00", "60.00", "400.00", "600.00"):
            assert word not in text, (word, text)
    run(monkeypatch, backend, mode, scenario)


# ═══════════════ audit OFF79-05 (same class as ACT77-01): a brand-new tenant database
def test_24_a_fresh_tenant_takes_concurrent_first_offer_writes(monkeypatch, backend, mode):
    """OFF79-05: on a tenant without audit_logs / offer_events, reject ∥ new-version failed
    with "Collection namespace audit_logs is already in use" from the new-version
    transaction — MongoDB creates a missing collection implicitly inside a transaction.
    Every round starts with those collections absent (a fresh tenant), ×60."""
    async def scenario(c, op):
        bad = []
        for i in range(60):
            for coll in ("audit_logs", "offer_events"):
                await op[coll].drop()
            oid, tok = "fr-%d" % i, "tfr%02d" % i + "x" * 19
            await op.offers.insert_one(offer_doc(oid, token=tok))
            rs = await asyncio.gather(
                c.post("/api/offers/%s/reject" % oid, headers=hdr("admin-a"), json={"reason": "скъпо"}),
                new_version(c, oid),
                respond(c, tok, "revision"))
            if any(r.status_code >= 500 for r in rs):
                bad.append((i, [(r.status_code, r.text[:160]) for r in rs]))
            assert await op.offers.count_documents({"parent_offer_id": oid}) <= 1
        assert bad == [], bad
    run(monkeypatch, backend, mode, scenario)


# ═══════════════ FLOW Guard FG-144 (high): the internal reject is a CAS in a transaction
async def reject(c, oid, who="admin-a", key=None, reason="скъпо"):
    return await c.post("/api/offers/%s/reject" % oid, headers=hdr(who, key), json={"reason": reason})


def test_25_internal_reject_is_one_cas_with_key_and_audit_event(monkeypatch, backend, mode):
    """FG-144: reject wrote status=Rejected with no status condition, no transaction, no key and
    no AuditEvent — client approve ∥ internal reject → both 200, final Rejected with
    accepted_at set (1 in 120)."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o1", token=TOKEN))
        before = await snap(op)
        r = await reject(c, "o1", key=False)
        assert r.status_code == 428 and code(r) == "IDEMPOTENCY_KEY_REQUIRED", r.text
        for who in ("site-a", "viewer-a", "tech-a"):                  # R67: not a writer
            assert (await reject(c, "o1", who=who)).status_code == 403, who
        after = await snap(op)
        for coll in BIZ:
            assert after[coll] == before[coll], coll
        r = await reject(c, "o1", key="rj-1")
        assert r.status_code == 200 and r.json()["status"] == "Rejected", r.text
        doc = await get(op, "o1")
        assert doc["reject_reason"] == "скъпо" and doc["rejected_by"] == "admin-a"
        ev = await events(op, "offers.offer.rejected")
        assert len(ev) == 1 and ev[0]["reason"] == "скъпо" and ev[0]["entity_version"] == "1"
        assert ev[0]["idempotency_key"] == "rj-1"
        before = await snap(op)
        r2 = await reject(c, "o1", key="rj-1")                      # replay
        assert r2.status_code == 200 and r2.json() == r.json()
        assert await snap(op) == before
        # a superseded version (also a legacy parent with a child) is not rejected
        await op.offers.insert_one(offer_doc("lp", token="tlp" + "r" * 21))
        await op.offers.insert_one(offer_doc("lc", version=2, parent="lp"))
        r = await reject(c, "lp")
        assert r.status_code == 409 and code(r) == "OFFER_VERSION_SUPERSEDED", r.text

        # ×100: client approve ∥ internal reject → exactly one wins, the state is the winner's
        for i in range(100):
            oid, tok = "ar-%d" % i, "tar%03d" % i + "r" * 18
            await op.offers.insert_one(offer_doc(oid, token=tok))
            a, b = await asyncio.gather(respond(c, tok, "approve"), reject(c, oid))
            assert sorted((a.status_code, b.status_code))[0] == 200, (i, a.text, b.text)
            assert [a.status_code, b.status_code].count(200) == 1, (i, a.text, b.text)
            assert all(x.status_code in (200, 400, 409) for x in (a, b)), (i, a.text, b.text)
            doc = await get(op, oid)
            if a.status_code == 200:
                assert doc["status"] == "Accepted" and not doc.get("reject_reason")
                assert doc.get("rejected_by") is None
            else:
                assert doc["status"] == "Rejected" and doc.get("accepted_at") is None
                assert "approval" not in doc
            n_acc = await op.audit_events.count_documents({"entity_id": oid, "action": "offers.offer.client_approved"})
            n_rej = await op.audit_events.count_documents({"entity_id": oid, "action": "offers.offer.rejected"})
            assert n_acc + n_rej == 1, (i, n_acc, n_rej)
    run(monkeypatch, backend, mode, scenario)


# ═══════════════ FLOW Guard FG-149 (low): opening the link is not an edit of the offer
def test_26_a_client_view_never_makes_a_concurrent_write_lose(monkeypatch, backend, mode):
    """FG-149: the public review view bumped updated_at with no condition, so a client merely
    opening the link made a concurrent new-version lose its CAS (409 OFFER_STATE_CHANGED).
    The view writes only last_viewed_at ($max) and view_count ($inc), which no CAS filter uses."""
    async def scenario(c, op):
        await op.offers.insert_one(offer_doc("o0", token="tv0" + "v" * 21))
        before = await get(op, "o0")
        g = await c.get("/api/offers/review/" + "tv0" + "v" * 21)
        assert g.status_code == 200, g.text
        after = await get(op, "o0")
        assert after["updated_at"] == before["updated_at"]               # not an edit
        assert after["view_count"] == 1 and after["last_viewed_at"]
        await c.get("/api/offers/review/" + "tv0" + "v" * 21)
        assert (await get(op, "o0"))["view_count"] == 2
        for i in range(20):
            oid, tok = "vw-%d" % i, "tvw%02d" % i + "v" * 19
            await op.offers.insert_one(offer_doc(oid, token=tok))
            rs = await asyncio.gather(c.get("/api/offers/review/" + tok), new_version(c, oid),
                                      c.get("/api/offers/review/" + tok))
            nv = rs[1]
            assert nv.status_code == 200, (i, nv.text)          # never a 409 because of a view
            for g in (rs[0], rs[2]):
                assert g.status_code in (200, 410), (i, g.text)  # 410 once it is superseded
    run(monkeypatch, backend, mode, scenario)



# ═════════════════ Codex F-79-01 [P2]: the public unit price is the exact contract price
def test_27_the_client_unit_price_is_exact_and_matches_the_line_value(monkeypatch, backend, mode):
    """F-79-01: client_line rounded the combined unit price to 2 decimals and kept the line
    value: qty 100, 5 + 7.345 → shown 12.34 next to 1234.50 (100 × 12.34 = 1234.00). The price
    is now the exact sum of the internal components (Decimal), shown with as many decimals as
    it has (at least 2), in the review payload and the PDF; the sent values are not touched."""
    async def scenario(c, op):
        import io
        import re
        import pdfplumber
        from decimal import Decimal
        for qty, mu, lu, shown in ((100, 5, 7.345, "12.345"), (3, 0.1, 0.2, "0.30"),
                                   (7, 1.2345, 0.0001, "1.2346"), (10, 40, 60, "100.00"),
                                   (2.5, 10, 0.5, "10.50")):
            r = await c.post("/api/offers", headers=hdr("admin-a"), json={
                "project_id": PRJ_A, "title": "Дробна цена", "vat_percent": 20,
                "lines": [{"activity_name": "Мазилка", "unit": "m2", "qty": qty,
                           "material_unit_cost": mu, "labor_unit_cost": lu}]})
            assert r.status_code == 201, r.text
            oid = r.json()["id"]
            stored = (await get(op, oid))["lines"][0]
            s = await c.post("/api/offers/%s/send" % oid, headers=hdr("admin-a"))
            assert s.status_code == 200, s.text
            sent = await get(op, oid)
            assert sent["lines"][0]["line_total"] == stored["line_total"]      # untouched
            g = await c.get("/api/offers/review/" + s.json()["review_token"])
            assert g.status_code == 200, g.text
            line = g.json()["lines"][0]
            assert line["unit_price_text"] == shown, (qty, mu, lu, line)
            assert Decimal(line["unit_price_text"]) == Decimal(repr(mu)) + Decimal(repr(lu))
            assert line["line_total"] == stored["line_total"]
            # what the client reads adds up: qty × shown price = shown line value (to the cent)
            assert (Decimal(str(qty)) * Decimal(line["unit_price_text"])).quantize(Decimal("0.01")) \
                == Decimal("%.2f" % line["line_total"]), line
            for key in INTERNAL_COST_KEYS:
                assert key not in g.text, key                                # R43 still holds
            p = await c.get("/api/offers/%s/pdf" % oid, headers=hdr("admin-a"))
            assert p.status_code == 200, p.text[:300]
            with pdfplumber.open(io.BytesIO(p.content)) as pdf:
                text = "\n".join(page.extract_text() or "" for page in pdf.pages)
            assert re.search(r"(?<![\d.])%s(?![\d])" % re.escape(shown), text), (shown, text)
            assert "%.2f" % stored["line_total"] in text, text
            qty_shown = ("%s" % qty) if "." in str(qty) else "%d.0" % qty
            assert qty_shown in text, (qty_shown, text)                       # exact quantity
            if shown == "12.345":
                assert not re.search(r"(?<![\d.])12\.34(?![\d])", text), text   # never 12.34
    run(monkeypatch, backend, mode, scenario)
