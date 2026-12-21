"""
RC90 WP-09 — AI layer: Claude reads receipts / invoices; Emergent removed.

MASTER_PLAN_90 WP-09 + В2 (Krum 20.12.2026: "Claude чете снимки на бележки с
фирмения ключ — да"), Р76 (key and model in the settings, never in the code;
without them AI is off and manual entry continues), Р92 (ЕГН / IBAN hidden
before AI), CLAUDE.md §4 (the original is stored before AI), §10 (AI writes
only drafts), Р109 (no Emergent).

Every case has its positive and its forbidden side. DB-free (mongomock); the
Anthropic SDK is replaced by tests/wp09_ai_fakes.FakeClient — no test reaches
the network.

    PYTHONPATH=. pytest --noconftest -q -p no:cacheprovider tests/test_wp09_01_ai_layer.py
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import pathlib
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from app.deps.auth import get_current_user
from tests.wp09_ai_fakes import TINY_PNG, FakeClient

BACKEND = pathlib.Path(__file__).resolve().parents[1]
ORG_A, ORG_B = "org-wp09-a", "org-wp09-b"
OWNER = {"id": "u-owner", "org_id": ORG_A, "role": "Owner", "email": "o@a.test", "name": "O"}
ADMIN = {"id": "u-admin", "org_id": ORG_A, "role": "Admin", "email": "a@a.test", "name": "A"}
TECH = {"id": "u-tech", "org_id": ORG_A, "role": "Technician", "email": "t@a.test", "name": "T"}
TECH2 = {"id": "u-tech2", "org_id": ORG_A, "role": "Technician", "email": "t2@a.test", "name": "T2"}
OWNER_B = {"id": "u-owner-b", "org_id": ORG_B, "role": "Owner", "email": "o@b.test", "name": "OB"}
SECRET = "wp09-test-only-settings-secret-0123456789"
TENANT_KEY = "test-only-tenant-key-wp09-AB12"
ENV_KEY = "test-only-env-key-wp09-CD34"
EGN = "8001010008"
IBAN = "BG80BNBG96611020345678"

GOOD_ANSWER = {
    "readable": True, "document_type": "cash_receipt", "suggested_kind": "goods",
    "supplier_name": "Строймаркет ЕООД", "supplier_eik": "123456789",
    "invoice_number": "0000123", "invoice_date": "2026-12-18", "currency": "EUR",
    "subtotal_amount": 25.0, "vat_amount": 5.0, "total_amount": 30.0, "confidence": 0.92,
    "lines": [
        {"description": "Лепило за плочки 25 кг", "quantity": 2, "unit": "бр", "unit_price": 10.0,
         "total": 20.0, "vat_rate": 20, "kind": "goods", "confidence": 0.95},
        {"description": "Грунд 5 л", "quantity": 1, "unit": "бр", "unit_price": 10.0,
         "total": 10.0, "vat_rate": 20, "kind": "goods", "confidence": 0.88},
    ],
    "notes": None,
}


def run(coro):
    return asyncio.run(coro)


# ════════════════════════════════════════════════════════════ fixtures
@pytest.fixture
def env(monkeypatch, tmp_path):
    """A mongomock db wired into every WP-09 module, nothing configured, the SDK faked."""
    from app.routes import ai_receipts, ocr_invoice
    from app.services import ocr_invoice as ocr_service
    from app.services.ai import files, provider, receipt_reader
    from app.services.ai import settings as ai_settings
    db = AsyncMongoMockClient()["wp09_%s" % os.urandom(4).hex()]
    for mod in (ai_settings, provider, files, receipt_reader, ai_receipts, ocr_invoice, ocr_service):
        monkeypatch.setattr(mod, "db", db)
    monkeypatch.setenv("MEDIA_UPLOAD_DIR", str(tmp_path))
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "SETTINGS_ENCRYPTION_KEY", "JWT_SECRET",
                 "ANTHROPIC_SERVER_FALLBACK"):
        monkeypatch.delenv(name, raising=False)
    fake = FakeClient(GOOD_ANSWER)
    monkeypatch.setattr(provider, "client_factory", fake)
    run(db["organizations"].insert_many([{"id": ORG_A, "name": "A"}, {"id": ORG_B, "name": "B"}]))
    return {"db": db, "fake": fake, "tmp": tmp_path, "provider": provider,
            "settings": ai_settings, "reader": receipt_reader, "files": files}


def configure(monkeypatch, env, *, org=ORG_A, enabled=True, model="configured-model-wp09",
              key=TENANT_KEY, secret=SECRET):
    """The firm's own settings, as the Owner's PUT /ai/settings stores them."""
    if secret:
        monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", secret)
    s = env["settings"]
    run(s.update(org, "u-owner", enabled=enabled, model=model, api_key=key))


def client_as(env, user, routers=("ai",)):
    from app.routes import ai_receipts, ocr_invoice
    app = FastAPI()
    if "ai" in routers:
        app.include_router(ai_receipts.router, prefix="/api")
    if "ocr" in routers:
        app.include_router(ocr_invoice.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def put_file(env, content, *, org=ORG_A, owner="u-tech", name=None, ext="png"):
    fid = "f-%s" % os.urandom(4).hex()
    stored = name or "%s.%s" % (fid, ext)
    if content is not None:
        (env["tmp"] / stored).write_bytes(content)
    run(env["db"]["media_files"].insert_one({
        "id": fid, "org_id": org, "owner_user_id": owner, "filename": stored,
        "stored_filename": stored, "content_type": "image/png", "context_type": "ocr_invoice"}))
    return fid


def put_intake(env, file_id, *, org=ORG_A, created_by="u-tech", status="uploaded", detected=None):
    iid = "i-%s" % os.urandom(4).hex()
    run(env["db"]["ocr_invoice_intake"].insert_one({
        "id": iid, "org_id": org, "media_id": file_id, "status": status, "created_by": created_by,
        "detected_data": detected or {"supplier_name": None, "invoice_number": None, "total_amount": None,
                                      "currency": None, "items": [], "raw_text": ""},
        "reviewed_data": None, "confidence_score": 0.0,
        "warnings": ["Валутата не е разпозната във фактурата — изберете я при прегледа."]}))
    return iid


def intake(env, iid):
    return run(env["db"]["ocr_invoice_intake"].find_one({"id": iid}, {"_id": 0}))


def ai_events(env):
    return run(env["db"]["audit_events"].find({"action": {"$regex": "^ai\\.call\\."}}, {"_id": 0}).to_list(None))


# ════════════════════════════════════════════════════════════ Р109: no Emergent
APP_FILES = sorted((BACKEND / "app").rglob("*.py")) + [BACKEND / "server.py"]
AI_FILES = sorted((BACKEND / "app" / "services" / "ai").glob("*.py")) + [BACKEND / "app" / "routes" / "ai_receipts.py"]
MODEL_ID = re.compile(r"""["'](?:gpt-\d[\w.-]*|o\d-[\w-]+|claude-[a-z0-9.-]*\d[\w.-]*)["']""", re.I)
KEY_LIKE = re.compile(r"sk-ant-[\w-]{8,}|sk-emergent-[\w-]{8,}|sk-[A-Za-z0-9]{20,}")


def test_no_emergent_integration_is_left_in_the_application():
    hits = [str(p.relative_to(BACKEND)) for p in APP_FILES
            if re.search(r"emergentintegrations|EMERGENT_LLM_KEY|EMERGENT_API_KEY",
                         p.read_text(encoding="utf-8"))]
    assert hits == []


@pytest.mark.parametrize("rel", ["app/routes/assets_ai_intake.py", "app/routes/assets_batch_intake.py",
                                 "app/services/ai_proposal.py", "app/routes/smr_analysis.py"])
def test_the_old_ai_paths_name_no_model_and_no_key(rel):
    """Р76: the model is configuration. The four former Emergent callers carry no model id."""
    src = (BACKEND / rel).read_text(encoding="utf-8")
    assert MODEL_ID.findall(src) == [] and not KEY_LIKE.search(src)


def test_the_ai_layer_has_no_model_id_and_no_key_in_the_code():
    for p in AI_FILES:
        src = p.read_text(encoding="utf-8")
        assert MODEL_ID.findall(src) == [], p.name
        assert not KEY_LIKE.search(src), p.name


def test_the_official_sdk_is_pinned_and_unused_vendor_sdks_are_gone():
    lines = (BACKEND / "requirements.txt").read_text().splitlines()
    pins = [l.strip() for l in lines if l.strip().lower().startswith("anthropic")]
    assert len(pins) == 1 and re.fullmatch(r"anthropic==\d+\.\d+\.\d+", pins[0]), pins
    names = {re.sub(r"[-_.]+", "-", l.split("==")[0]).lower() for l in lines if "==" in l}
    for gone in ("emergentintegrations", "litellm", "openai", "google-genai", "google-generativeai",
                 "tiktoken", "tokenizers", "huggingface-hub"):
        assert gone not in names, gone


def test_the_router_is_registered_inside_the_wp09_anchor():
    src = (BACKEND / "server.py").read_text(encoding="utf-8")
    block = src.split("# === RC90 WP-09 ROUTERS BEGIN ===")[1].split("# === RC90 WP-09 ROUTERS END ===")[0]
    assert "ai_receipts_router" in block and "include_router(ai_receipts_router)" in block


# ════════════════════════════════════════════════════════════ Р92 redaction
@pytest.mark.parametrize("text", [
    "ЕГН %s" % EGN, "800101 0008", "80-01-01-0008", "IBAN %s" % IBAN, "bg80 bnbg 9661 1020 3456 78",
    "BG80.BNBG.9661.1020.3456.78", "ID 8001010000",           # bad checksum — still hidden
])
def test_personal_ids_are_redacted(text):
    from app.services.ai.redact import REDACTED, redact_personal
    out = redact_personal(text)
    assert REDACTED in out and EGN not in out and "96611020" not in out.replace(" ", "")


@pytest.mark.parametrize("text", ["Сума 1250,50 EUR", "ЕИК 123456789", "фактура 0000123 от 18.12.2026",
                                  "2 бр по 10.00"])
def test_ordinary_amounts_and_short_ids_stay_readable(text):
    from app.services.ai.redact import redact_personal
    assert redact_personal(text) == text


# ════════════════════════════════════════════════════════════ Р76 availability
def test_forbidden_ai_is_off_by_default_even_with_key_and_model(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    monkeypatch.setenv("ANTHROPIC_MODEL", "env-model")
    with pytest.raises(env["provider"].AINotConfigured) as exc:
        run(env["provider"].complete(ORG_A, user_id="u", feature="t", system="s", text="x"))
    assert exc.value.reason == "disabled_for_tenant" and str(exc.value) == "AI не е настроен"
    assert env["fake"].keys == [] and env["fake"].calls == [] and ai_events(env) == []


@pytest.mark.parametrize("key,model,reason", [(None, "m", "no_api_key"), (TENANT_KEY, "", "no_model")])
def test_forbidden_without_key_or_model_nothing_leaves_the_server(env, monkeypatch, key, model, reason):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", SECRET)
    run(env["settings"].update(ORG_A, "u-owner", enabled=True, model=model, api_key=key))
    with pytest.raises(env["provider"].AINotConfigured) as exc:
        run(env["provider"].complete(ORG_A, user_id="u", feature="t", system="s", text="x"))
    assert exc.value.reason == reason and env["fake"].calls == []


def test_forbidden_another_firms_settings_do_not_enable_ai(env, monkeypatch):
    configure(monkeypatch, env, org=ORG_B)
    assert run(env["provider"].availability(ORG_A))["available"] is False
    assert run(env["provider"].availability(ORG_B))["available"] is True


def test_positive_the_firms_key_and_model_win_and_the_text_is_redacted(env, monkeypatch, caplog):
    configure(monkeypatch, env)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    monkeypatch.setenv("ANTHROPIC_MODEL", "env-model")
    env["fake"].answer = '{"ok": 1}'
    out = run(env["provider"].complete(ORG_A, user_id="u-7", feature="smr_ai_proposal", system="s",
                                       text="Иван, ЕГН %s, IBAN %s, мазилка 12 м2" % (EGN, IBAN)))
    assert out == '{"ok": 1}'
    assert env["fake"].keys == [TENANT_KEY]
    sent = env["fake"].calls[0]
    assert sent["model"] == "configured-model-wp09" and sent["system"] == "s"
    body = env["fake"].sent_text()
    assert EGN not in body and IBAN not in body and "мазилка 12 м2" in body
    assert TENANT_KEY not in caplog.text
    [ev] = ai_events(env)
    assert ev["action"] == "ai.call.completed" and ev["tenant_id"] == ORG_A and ev["actor_id"] == "u-7"
    assert ev["model_and_version"] == "anthropic/configured-model-wp09"
    assert ev["structured_diff"]["usage_in"] == 120 and ev["structured_diff"]["usage_out"] == 45
    dumped = json.dumps(ev, default=str, ensure_ascii=False)
    for secret in ("мазилка", "Иван", TENANT_KEY, EGN, '{\\"ok\\"'):
        assert secret not in dumped, secret


def test_positive_the_environment_is_the_deployment_fallback(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
    monkeypatch.setenv("ANTHROPIC_MODEL", "env-model")
    run(env["settings"].update(ORG_A, "u-owner", enabled=True))
    run(env["provider"].complete(ORG_A, user_id="u", feature="t", system="s", text="x"))
    assert env["fake"].keys == [ENV_KEY] and env["fake"].calls[0]["model"] == "env-model"


def test_forbidden_a_provider_failure_is_audited_and_never_leaks(env, monkeypatch, caplog):
    configure(monkeypatch, env)
    env["fake"].fail = RuntimeError("upstream echo: ЕГН %s %s" % (EGN, TENANT_KEY))
    with pytest.raises(env["provider"].AIProviderError) as exc:
        run(env["provider"].complete(ORG_A, user_id="u", feature="t", system="s", text="x"))
    assert EGN not in str(exc.value) and TENANT_KEY not in str(exc.value)
    assert EGN not in caplog.text and TENANT_KEY not in caplog.text
    [ev] = ai_events(env)
    assert ev["action"] == "ai.call.failed" and ev["error_code"] == "RuntimeError"


def test_a_refusal_is_audited_and_raised(env, monkeypatch):
    configure(monkeypatch, env)
    env["fake"].stop_reason = "refusal"
    with pytest.raises(env["provider"].AIRefused):
        run(env["provider"].complete(ORG_A, user_id="u", feature="t", system="s", text="x"))
    assert [e["action"] for e in ai_events(env)] == ["ai.call.refused"]


def test_the_optional_server_fallback_uses_the_beta_endpoint(env, monkeypatch):
    configure(monkeypatch, env)
    monkeypatch.setenv("ANTHROPIC_SERVER_FALLBACK", "default")
    run(env["provider"].complete(ORG_A, user_id="u", feature="t", system="s", text="x"))
    sent = env["fake"].calls[0]
    assert sent["betas"] == ["server-side-fallback-2026-07-01"] and sent["fallbacks"] == "default"


# ════════════════════════════════════════════════════════════ the key in the settings
def test_the_key_is_stored_encrypted_and_never_shown(env, monkeypatch):
    configure(monkeypatch, env)
    org = run(env["db"]["organizations"].find_one({"id": ORG_A}, {"_id": 0}))
    assert TENANT_KEY not in json.dumps(org, default=str)
    assert org["ai_settings"]["api_key_last4"] == "AB12" and org["ai_settings"]["enabled"] is True
    r = client_as(env, OWNER).get("/api/ai/settings")
    assert r.status_code == 200 and TENANT_KEY not in r.text
    body = r.json()
    assert body["key_configured"] and body["key_source"] == "settings" and body["key_last4"] == "AB12"
    assert body["available"] is True and body["model"] == "configured-model-wp09"


def test_forbidden_a_key_cannot_be_stored_without_a_server_secret(env):
    c = client_as(env, OWNER)
    r = c.put("/api/ai/settings", json={"api_key": TENANT_KEY})
    assert r.status_code == 409 and r.json()["detail"]["error_code"] == "AI_KEY_STORE_UNAVAILABLE"
    org = run(env["db"]["organizations"].find_one({"id": ORG_A}, {"_id": 0}))
    assert "api_key_enc" not in (org.get("ai_settings") or {})
    assert c.put("/api/ai/settings", json={"enabled": True, "model": "m"}).status_code == 200


def test_a_rotated_secret_turns_ai_off_instead_of_failing(env, monkeypatch):
    configure(monkeypatch, env)
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", "another-secret-of-at-least-32-characters!")
    view = run(env["settings"].resolve(ORG_A))
    assert view["api_key"] == "" and view["stored_key_unreadable"] is True
    assert run(env["provider"].availability(ORG_A)) == {
        "available": False, "reason": "no_api_key", "message": "AI не е настроен"}


@pytest.mark.parametrize("user", [ADMIN, TECH])
def test_forbidden_only_the_owner_changes_the_ai_settings(env, monkeypatch, user):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", SECRET)
    r = client_as(env, user).put("/api/ai/settings", json={"enabled": True})
    assert r.status_code == 403
    assert "ai_settings" not in run(env["db"]["organizations"].find_one({"id": ORG_A}, {"_id": 0}))


def test_forbidden_a_technician_cannot_read_the_ai_settings_but_sees_the_status(env):
    c = client_as(env, TECH)
    assert c.get("/api/ai/settings").status_code == 403
    assert c.get("/api/ai/status").json() == {
        "available": False, "reason": "no_api_key", "message": "AI не е настроен"}


def test_positive_the_owner_switches_ai_with_a_key_free_audit_event(env, monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", SECRET)
    c = client_as(env, OWNER)
    r = c.put("/api/ai/settings", json={"enabled": True, "model": "m-1", "api_key": TENANT_KEY})
    assert r.status_code == 200 and r.json()["available"] is True and TENANT_KEY not in r.text
    [ev] = run(env["db"]["audit_events"].find({"action": "settings.ai.updated"}, {"_id": 0}).to_list(None))
    assert ev["actor_id"] == "u-owner" and TENANT_KEY not in json.dumps(ev, default=str)
    assert ev["structured_diff"]["after"] == {"enabled": True, "model": "m-1", "key_stored": True,
                                              "key_last4": "AB12"}
    r = c.put("/api/ai/settings", json={"clear_api_key": True, "enabled": False})
    assert r.json()["key_configured"] is False and r.json()["available"] is False


def test_forbidden_key_and_clear_together_or_a_key_with_spaces(env, monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", SECRET)
    c = client_as(env, OWNER)
    assert c.put("/api/ai/settings", json={"api_key": TENANT_KEY, "clear_api_key": True}).status_code == 422
    assert c.put("/api/ai/settings", json={"api_key": "abc def ghi jkl"}).status_code == 422


# ════════════════════════════════════════════════════════════ read_receipt -> ocr_invoice_intake
def test_positive_a_receipt_photo_becomes_lines_with_confidence_in_the_draft(env, monkeypatch):
    configure(monkeypatch, env)
    fid = put_file(env, TINY_PNG)
    iid = put_intake(env, fid)
    r = client_as(env, TECH).post("/api/ai/receipts/%s/read" % iid)
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["ai_status"] == "read" and doc["status"] == "processed"
    d = doc["detected_data"]
    assert [l["description"] for l in d["items"]] == ["Лепило за плочки 25 кг", "Грунд 5 л"]
    assert [l["confidence"] for l in d["items"]] == [0.95, 0.88]
    assert d["total_amount"] == 30.0 and d["currency"] == "EUR" and d["supplier_name"] == "Строймаркет ЕООД"
    assert doc["confidence_score"] == 0.92
    assert doc["reviewed_data"] is None                            # the human review is untouched
    assert "Валутата не е разпозната във фактурата — изберете я при прегледа." not in doc["warnings"]
    reading = doc["ai_reading"]
    assert reading["file_id"] == fid and reading["suggested_kind"] == "goods"
    assert reading["source_sha256"] == hashlib.sha256(TINY_PNG).hexdigest()
    assert reading["input_method"] == "image"
    sent = env["fake"].calls[0]
    blocks = sent["messages"][0]["content"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    [ev] = ai_events(env)
    assert ev["structured_diff"]["feature"] == "receipt_read" and ev["structured_diff"]["file_id"] == fid


def test_positive_without_ai_the_draft_stays_empty_with_a_warning_and_manual_entry_works(env):
    fid = put_file(env, TINY_PNG)
    iid = put_intake(env, fid)
    r = client_as(env, TECH, routers=("ai", "ocr")).post("/api/ai/receipts/%s/read" % iid)
    assert r.status_code == 200
    doc = r.json()
    assert doc["ai_status"] == "ai_disabled" and doc["status"] == "uploaded"
    assert doc["detected_data"]["items"] == [] and doc["ai_reading"]["lines"] == []
    assert "AI не е настроен — данните не са разчетени автоматично." in doc["warnings"]
    assert env["fake"].calls == []                                  # nothing left the server
    rv = client_as(env, ADMIN, routers=("ocr",)).put(
        "/api/ocr-invoice/%s/review" % iid, json={"supplier_name": "Ръчно", "total_amount": 12.5,
                                                   "currency": "EUR"})
    assert rv.status_code == 200 and rv.json()["status"] == "reviewed"
    assert rv.json()["reviewed_data"]["total_amount"] == 12.5


def test_r92_a_pdf_with_text_is_sent_as_redacted_text_only(env, monkeypatch):
    from app.services import ocr_invoice as ocr_service
    configure(monkeypatch, env)
    monkeypatch.setattr(ocr_service, "_pdf_text",
                        lambda content: "Фактура 0000123\nКупувач Иван ЕГН %s\nIBAN %s\nОбщо 30 EUR" % (EGN, IBAN))
    fid = put_file(env, b"%PDF-1.4 fake text pdf", ext="pdf")
    reading = run(env["reader"].read_receipt(ORG_A, fid, "u-tech"))
    assert reading["status"] == "read" and reading["input_method"] == "pdf_text"
    content = env["fake"].calls[0]["messages"][0]["content"]
    assert [b["type"] for b in content] == ["text"]                # no document block
    text = env["fake"].sent_text()
    assert EGN not in text and IBAN not in text and "Общо 30 EUR" in text


def test_a_scanned_pdf_goes_as_a_document(env, monkeypatch):
    from app.services import ocr_invoice as ocr_service
    configure(monkeypatch, env)
    monkeypatch.setattr(ocr_service, "_pdf_text", lambda content: "")
    fid = put_file(env, b"%PDF-1.4 scanned", ext="pdf")
    reading = run(env["reader"].read_receipt(ORG_A, fid, "u-tech"))
    assert reading["input_method"] == "pdf_document"
    assert env["fake"].calls[0]["messages"][0]["content"][0]["source"]["media_type"] == "application/pdf"


def test_the_answer_is_redacted_again_before_it_is_stored(env, monkeypatch):
    configure(monkeypatch, env)
    ans = dict(GOOD_ANSWER, notes="Купувач ЕГН %s" % EGN,
               lines=[dict(GOOD_ANSWER["lines"][0], description="Превод IBAN %s" % IBAN)])
    env["fake"].answer = ans
    reading = run(env["reader"].read_receipt(ORG_A, put_file(env, TINY_PNG), "u-tech"))
    dumped = json.dumps(reading, ensure_ascii=False)
    assert EGN not in dumped and IBAN not in dumped


def test_an_unreadable_photo_is_marked_for_the_office(env, monkeypatch):
    configure(monkeypatch, env)
    env["fake"].answer = dict(GOOD_ANSWER, readable=False, lines=[], total_amount=None, confidence=0.1)
    iid = put_intake(env, put_file(env, TINY_PNG))
    doc = client_as(env, TECH).post("/api/ai/receipts/%s/read" % iid).json()
    assert doc["ai_status"] == "unreadable" and doc["ai_reading"]["confidence"] == 0.0
    assert "Снимката не се чете — изпрати така, офисът ще я провери." in doc["warnings"]
    assert doc["status"] == "uploaded" and doc["detected_data"]["items"] == []


def test_low_confidence_lines_are_marked_for_checking(env, monkeypatch):
    configure(monkeypatch, env)
    env["fake"].answer = dict(GOOD_ANSWER, lines=[dict(GOOD_ANSWER["lines"][0], confidence=45)])
    reading = run(env["reader"].read_receipt(ORG_A, put_file(env, TINY_PNG), "u-tech"))
    [line] = reading["lines"]
    assert line["confidence"] == 0.45 and line["needs_check"] is True        # percent -> 0..1
    assert "Някои редове са разчетени с ниска увереност — провери ги." in reading["warnings"]


def test_ai_does_not_overwrite_a_more_confident_rule_based_value(env, monkeypatch):
    configure(monkeypatch, env)
    env["fake"].answer = dict(GOOD_ANSWER, confidence=0.5, invoice_number="AI-1")
    iid = put_intake(env, put_file(env, TINY_PNG),
                     detected={"invoice_number": "RULE-7", "supplier_name": None, "items": []})
    run(env["db"]["ocr_invoice_intake"].update_one({"id": iid}, {"$set": {"confidence_score": 0.6}}))
    doc = client_as(env, TECH).post("/api/ai/receipts/%s/read" % iid).json()
    assert doc["detected_data"]["invoice_number"] == "RULE-7"           # kept
    assert doc["detected_data"]["supplier_name"] == "Строймаркет ЕООД"   # empty -> filled
    assert doc["confidence_score"] == 0.6


@pytest.mark.parametrize("status,answer", [
    ("failed", "this is not json"),
    ("failed", RuntimeError("boom")),
])
def test_a_failed_reading_falls_back_to_manual(env, monkeypatch, status, answer):
    configure(monkeypatch, env)
    if isinstance(answer, Exception):
        env["fake"].fail = answer
    else:
        env["fake"].answer = answer
    reading = run(env["reader"].read_receipt(ORG_A, put_file(env, TINY_PNG), "u-tech"))
    assert reading["status"] == status and reading["lines"] == []
    assert "Въведете данните ръчно от документа." in reading["warnings"]


def test_heic_or_other_files_are_not_sent(env, monkeypatch):
    configure(monkeypatch, env)
    heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
    reading = run(env["reader"].read_receipt(ORG_A, put_file(env, heic, ext="heic"), "u-tech"))
    assert reading["status"] == "unsupported" and env["fake"].calls == []


def test_a_big_photo_is_shrunk_below_the_api_limit(env, monkeypatch):
    from PIL import Image
    configure(monkeypatch, env)
    img = Image.frombytes("RGB", (1500, 1500), os.urandom(1500 * 1500 * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert len(buf.getvalue()) > 5 * 1024 * 1024
    reading = run(env["reader"].read_receipt(ORG_A, put_file(env, buf.getvalue()), "u-tech"))
    assert reading["input_method"] == "image_resized"
    block = env["fake"].calls[0]["messages"][0]["content"][0]
    assert block["source"]["media_type"] == "image/jpeg"
    assert len(base64.b64decode(block["source"]["data"])) <= 5 * 1024 * 1024


def test_forbidden_no_original_no_reading(env, monkeypatch):
    configure(monkeypatch, env)
    missing = put_file(env, None)                                       # row without the file
    assert run(env["reader"].read_receipt(ORG_A, missing, "u"))["status"] == "missing"
    theirs = put_file(env, TINY_PNG, org=ORG_B)
    assert run(env["reader"].read_receipt(ORG_A, theirs, "u"))["status"] == "missing"
    sneaky = put_file(env, None, name="../etc/passwd")
    assert run(env["reader"].read_receipt(ORG_A, sneaky, "u"))["status"] == "missing"
    assert env["fake"].calls == []


def test_forbidden_reading_someone_elses_receipt_or_another_firms(env, monkeypatch):
    configure(monkeypatch, env)
    iid = put_intake(env, put_file(env, TINY_PNG), created_by="u-tech")
    assert client_as(env, TECH2).post("/api/ai/receipts/%s/read" % iid).status_code == 403
    assert client_as(env, OWNER_B).post("/api/ai/receipts/%s/read" % iid).status_code == 404
    assert client_as(env, ADMIN).post("/api/ai/receipts/%s/read" % iid).status_code == 200   # the office may
    assert len(env["fake"].calls) == 1


def test_forbidden_a_finalized_intake_is_not_read_again(env, monkeypatch):
    configure(monkeypatch, env)
    iid = put_intake(env, put_file(env, TINY_PNG), status="approved")
    assert client_as(env, TECH).post("/api/ai/receipts/%s/read" % iid).status_code == 409
    assert env["fake"].calls == []


def test_read_file_returns_a_reading_and_writes_nothing(env, monkeypatch):
    configure(monkeypatch, env)
    fid = put_file(env, TINY_PNG, owner="u-tech")
    r = client_as(env, TECH).post("/api/ai/receipts/read-file", json={"file_id": fid})
    assert r.status_code == 200 and r.json()["status"] == "read" and len(r.json()["lines"]) == 2
    assert run(env["db"]["ocr_invoice_intake"].count_documents({})) == 0
    assert client_as(env, TECH2).post("/api/ai/receipts/read-file", json={"file_id": fid}).status_code == 403
    assert client_as(env, OWNER_B).post("/api/ai/receipts/read-file", json={"file_id": fid}).status_code == 404


# ════════════════════════════════════════════════════════════ the former Emergent callers
def test_ai_proposal_falls_back_to_rules_when_ai_is_off_and_uses_claude_when_on(env, monkeypatch):
    from app.services import ai_proposal as ap

    async def _no_calibration(*a, **k):
        return {"source": None, "factor": 1.0}
    monkeypatch.setattr("app.routes.ai_calibration.get_calibration_factor", _no_calibration)
    off = run(ap.get_ai_proposal("Мазилка", "m2", 10, None, ORG_A, "u-1"))
    assert off["provider"] == "rule-based"
    assert off["fallback_reason"] == "AI не е настроен, използван rule-based engine"
    configure(monkeypatch, env)
    env["fake"].answer = {"activity_type": "Мокри процеси", "activity_subtype": "Мазилка",
                          "material_price_per_unit": 19.5583, "labor_price_per_unit": 39.1166,
                          "materials": [], "related_smr": []}
    on = run(ap.get_ai_proposal("Мазилка", "m2", 10, None, ORG_A, "u-1"))
    assert on["provider"] == "llm" and on["pricing"]["material_price_per_unit"] == 10.0
    assert [e["structured_diff"]["feature"] for e in ai_events(env)] == ["smr_ai_proposal"]


def _assets_client(env, monkeypatch, user=ADMIN):
    from app.routes import assets_ai_intake
    from app.master_data import intake_hooks

    async def _observe(*a, **k):
        return None
    monkeypatch.setattr(intake_hooks, "observe_ai_asset", _observe)
    app = FastAPI()
    app.include_router(assets_ai_intake.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def test_forbidden_asset_photo_ai_without_ai_stores_nothing(env, monkeypatch):
    c = _assets_client(env, monkeypatch)
    r = c.post("/api/assets/ai-intake", json={"image_base64": base64.b64encode(TINY_PNG * 3).decode()})
    assert r.status_code == 503 and r.json()["detail"] == "AI не е настроен"
    assert run(env["db"]["media_files"].count_documents({})) == 0 and list(env["tmp"].iterdir()) == []


def test_positive_asset_photo_ai_stores_the_original_before_the_call(env, monkeypatch):
    configure(monkeypatch, env)
    seen = {}

    def answer(kw):
        seen["files_at_call"] = len(list(env["tmp"].iterdir()))   # the stored original on disk
        return {"name": "Ъглошлайф", "type": "tool", "brand": "Bosch", "confidence": 88}
    env["fake"].answer = answer
    photo = TINY_PNG * 3
    r = _assets_client(env, monkeypatch).post(
        "/api/assets/ai-intake", json={"image_base64": "data:image/png;base64," + base64.b64encode(photo).decode()})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "Ъглошлайф" and len(body["source_file_ids"]) == 1
    assert seen["files_at_call"] == 1                                    # stored BEFORE the AI call
    row = run(env["db"]["media_files"].find_one({"id": body["source_file_ids"][0]}, {"_id": 0}))
    assert row["org_id"] == ORG_A and row["sha256"] == hashlib.sha256(photo).hexdigest()
    assert (env["tmp"] / row["stored_filename"]).read_bytes() == photo


def test_forbidden_asset_photo_ai_refuses_a_non_image(env, monkeypatch):
    configure(monkeypatch, env)
    r = _assets_client(env, monkeypatch).post(
        "/api/assets/ai-intake", json={"image_base64": base64.b64encode(b"not an image " * 20).decode()})
    assert r.status_code == 400 and env["fake"].calls == []
    assert run(env["db"]["media_files"].count_documents({})) == 0


def test_forbidden_asset_photo_ai_keeps_its_role_check(env, monkeypatch):
    configure(monkeypatch, env)
    r = _assets_client(env, monkeypatch, user=TECH).post(
        "/api/assets/ai-intake", json={"image_base64": base64.b64encode(TINY_PNG * 3).decode()})
    assert r.status_code == 403 and env["fake"].calls == []
