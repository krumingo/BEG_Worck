"""
RC90 BOT-6 — shared harness for the platform checks (FLOW-016 / 029 / 042 / 050; WP-09 + WP-10).

Not a test module. Imported by ``test_rc90_bot6_*.py``.

In-process FastAPI app with the REAL routers (media, ai_receipts, ocr_invoice), real JWTs,
``mongomock_motor`` only (no mongod), the Anthropic SDK replaced by ``FakeClient`` — nothing
here reaches the network. Everything is invented: firms, people, ids, keys.
"""
import asyncio
import importlib
import os
import sys
import uuid
from pathlib import Path

import httpx

ORG, ORG_B = "ORG-BOT6", "ORG-BOT6-B"
P, P2 = "prj-bot6-p", "prj-bot6-p2"
ROLES = {"owner": "Owner", "admin": "Admin", "acc": "Accountant", "sm": "SiteManager",
         "tech": "Technician", "tech2": "Technician", "outsider": "Technician", "viewer": "Viewer"}
SECRET = "bot6-test-only-settings-secret-0123456789"
FAKE_KEY = "sk-test-only-bot6-KEY-0000-ZZ99"        # invented, not a real key
ENV_KEY = "sk-test-only-bot6-ENVKEY-1111-QQ77"
EGN = "7523169263"                                 # invented, ЕГН-shaped
IBAN = "BG80BNBG96611020345678"                    # the well-known public example shape
IBAN_SPACED = "BG80 BNBG 9661 1020 3456 78"

GOOD = {
    "readable": True, "document_type": "cash_receipt", "suggested_kind": "goods",
    "supplier_name": "Строймаркет ЕООД", "supplier_eik": "123456789",
    "invoice_number": "0000123", "invoice_date": "2026-12-18", "currency": "EUR",
    "subtotal_amount": 25.0, "vat_amount": 5.0, "total_amount": 30.0, "confidence": 0.9,
    "lines": [
        {"description": "Лепило за плочки 25 кг", "quantity": 2, "unit": "бр", "unit_price": 10.0,
         "total": 20.0, "vat_rate": 20, "kind": "goods", "confidence": 0.95},
        {"description": "Грунд 5 л", "quantity": 1, "unit": "бр", "unit_price": 10.0,
         "total": 10.0, "vat_rate": 20, "kind": "goods", "confidence": 0.35},
    ],
    "notes": None,
}


def photo(tag=None) -> bytes:
    """A distinct 'photo' (PNG magic + body) per call."""
    return b"\x89PNG\r\n\x1a\n" + (tag or uuid.uuid4().hex).encode() * 8


def jpeg(tag=None) -> bytes:
    return b"\xff\xd8\xff\xe0" + (tag or uuid.uuid4().hex).encode() * 8


async def seed(op):
    for org in (ORG, ORG_B):
        await op.organizations.insert_one({"id": org, "name": org})
        await op.subscriptions.insert_one({"org_id": org, "plan_id": "enterprise", "status": "active"})
    for uid, role in ROLES.items():
        await op.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                   "email": uid + "@bot6.example", "first_name": uid, "last_name": "Test"})
    await op.users.insert_one({"id": "b-owner", "org_id": ORG_B, "role": "Owner", "is_active": True,
                               "email": "b-owner@bot6.example", "first_name": "B", "last_name": "Owner"})
    await op.projects.insert_many([
        {"id": P, "org_id": ORG, "name": "Обект P", "code": "P-1", "status": "Active"},
        {"id": P2, "org_id": ORG, "name": "Обект P2", "code": "P-2", "status": "Active"}])
    for uid, rip in (("sm", "SiteManager"), ("tech", "Technician"), ("tech2", "Technician"),
                     ("viewer", "Viewer")):
        await op.project_team.insert_one({"id": "pt-" + uid, "org_id": ORG, "project_id": P,
                                          "user_id": uid, "role_in_project": rip, "active": True})


def headers(uid, key=None):
    from app.deps.auth import create_token
    org = ORG_B if uid.startswith("b-") else ORG
    role = "Owner" if uid.startswith("b-") else ROLES[uid]
    h = {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org, "role": role})}
    if key is not None:
        h["Idempotency-Key"] = key
    return h


def key():
    return "bot6-" + uuid.uuid4().hex


def _patch(monkeypatch, op, upload_dir):
    from app.master_data.deps import ENV_MODE
    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    monkeypatch.setenv("MEDIA_UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", SECRET)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "ANTHROPIC_SERVER_FALLBACK"):
        monkeypatch.delenv(name, raising=False)
    for name in ("app.routes.media", "app.deps.media_acl", "app.services.media.registry",
                 "app.services.project_lifecycle", "app.audit.store", "app.services.auth_tx",
                 "app.routes.ai_receipts", "app.routes.ocr_invoice", "app.services.ai.provider",
                 "app.services.ai.files", "app.services.ai.receipt_reader",
                 "app.services.ai.settings", "app.services.ocr_invoice"):
        importlib.import_module(name)
    import app.db as appdb
    monkeypatch.setattr(appdb, "db", op)
    for mname, mod in list(sys.modules.items()):
        if mod is None or not (mname == "app" or mname.startswith("app.")):
            continue
        cur = getattr(mod, "db", None)
        if cur is not None and "Database" in type(cur).__name__:
            monkeypatch.setattr(mod, "db", op)
    from app.services import auth_tx
    from app.services.ai import files, provider

    async def no_session(_db, body):
        return await body(None)
    monkeypatch.setattr(auth_tx, "run_in_transaction", no_session)
    monkeypatch.setattr(files, "UPLOAD_DIR", Path(upload_dir))
    return provider


def _app():
    from fastapi import FastAPI
    app = FastAPI()
    for mod in ("app.routes.media", "app.routes.ai_receipts", "app.routes.ocr_invoice"):
        app.include_router(importlib.import_module(mod).router, prefix="/api")
    return app


def run(monkeypatch, tmp_path, scenario, fake=None):
    """Run ``scenario(c, op, fake)`` against the in-process app and a fresh mongomock db."""
    from mongomock_motor import AsyncMongoMockClient
    from tests.wp09_ai_fakes import FakeClient
    fake = fake or FakeClient(GOOD)

    async def body():
        op = AsyncMongoMockClient()["bot6_" + uuid.uuid4().hex[:8]]
        await seed(op)
        provider = _patch(monkeypatch, op, tmp_path)
        monkeypatch.setattr(provider, "client_factory", fake)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()),
                                     base_url="http://bot6") as c:
            return await scenario(c, op, fake)
    return asyncio.run(body())


# ── small API helpers ──────────────────────────────────────────────

async def upload(c, who, content, ctype="image/png", name="a.png", **form):
    data = {k: v for k, v in form.items() if v is not None}
    return await c.post("/api/media/upload", headers=headers(who),
                        files={"file": (name, content, ctype)}, data=data)


async def owner_enables_ai(c, *, api_key=FAKE_KEY, model="bot6-test-model"):
    r = await c.put("/api/ai/settings", headers=headers("owner"),
                    json={"enabled": True, "model": model, "api_key": api_key})
    assert r.status_code == 200, r.text
    return r


async def intake_from_photo(c, who, content=None, project_id=P, **form):
    """A receipt photo uploaded the field way, then the intake made from it."""
    up = await upload(c, who, content or photo(), context_type="project", context_id=project_id,
                      category="receipt", **form)
    assert up.status_code == 200, up.text
    mid = up.json()["id"]
    r = await c.post("/api/ocr-invoice/from-media", headers=headers(who),
                     json={"media_id": mid, "project_id": project_id})
    assert r.status_code == 201, r.text
    return mid, r.json()


async def events(op, action=None, regex=None):
    flt = {}
    if action:
        flt["action"] = action
    if regex:
        flt["action"] = {"$regex": regex}
    return await op.audit_events.find(flt, {"_id": 0}).to_list(None)


async def dump_db(op, skip=()):
    """Every document of every collection as one string (to prove a secret is nowhere)."""
    out = []
    for name in await op.list_collection_names():
        if name in skip:
            continue
        for doc in await op[name].find({}, {}).to_list(None):
            out.append("%s:%r" % (name, doc))
    return "\n".join(out)
