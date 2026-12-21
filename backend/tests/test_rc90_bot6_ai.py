"""
RC90 BOT-6 — WP-09 (AI reads receipts) checked from the outside, on code level.

Canon: MASTER_PLAN_90 WP-09 "Приемане" (с тестов ключ снимка на бон → редове със сума и
увереност; без ключ → празна чернова и предупреждение, ръчното въвеждане работи; в изпратения
текст няма ЕГН/IBAN), Р76 (ключ на фирмата в настройките, без ключ AI е изключен), Р92
(ЕГН/IBAN се маскират), CLAUDE.md §4 (оригиналът се пази преди AI), §16 (secrets не в logs/
prompts/frontend), FLOW-040 (AuditEvent без тайни).

The Anthropic SDK is ONLY faked (tests/wp09_ai_fakes.FakeClient). No real request, no real key.

    PYTHONPATH=. pytest --noconftest -q -p no:cacheprovider tests/test_rc90_bot6_ai.py
"""
import hashlib
import json
import logging

import pytest

from tests.rc90_bot6_common import (EGN, ENV_KEY, FAKE_KEY, GOOD, IBAN, IBAN_SPACED, ORG, ORG_B, P,
                                    dump_db, events, headers, intake_from_photo, key, owner_enables_ai,
                                    photo, run, upload)
from tests.wp09_ai_fakes import FakeClient


def _text_sent(fake):
    """Everything that left the server in the LAST request, as one string (text + blocks + system)."""
    return json.dumps(fake.calls[-1], ensure_ascii=False)


# ═════════════════════════════════════════ 1. без ключ → AI изключен, ръчното работи
def test_no_key_reading_is_ai_disabled_with_warning_and_manual_entry_works(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        st = await c.get("/api/ai/status", headers=headers("tech"))
        assert st.status_code == 200 and st.json()["available"] is False
        mid, intake = await intake_from_photo(c, "tech")
        r = await c.post("/api/ai/receipts/%s/read" % intake["id"], headers=headers("tech"))
        assert r.status_code == 200, r.text            # Р76: never a 500
        d = r.json()
        assert d["ai_status"] == "ai_disabled"
        assert d["ai_reading"]["status"] == "ai_disabled" and d["ai_reading"]["lines"] == []
        assert any("AI не е настроен" in w for w in d["warnings"])
        assert any("ръчно" in w for w in d["warnings"])
        assert (d["detected_data"].get("items") or []) == []          # empty draft
        assert d["detected_data"].get("total_amount") in (None, 0)
        assert fake.calls == []                                       # nothing left the server
        # manual entry continues: review → saved
        rv = await c.put("/api/ocr-invoice/%s/review" % intake["id"], headers=headers("tech"),
                         json={"supplier_name": "Магазин", "total_amount": 12.5, "currency": "EUR",
                               "items": [{"description": "Винтове", "total": 12.5}]})
        assert rv.status_code == 200, rv.text
        assert rv.json()["status"] == "reviewed" and rv.json()["reviewed_data"]["total_amount"] == 12.5
        # read-file route: same answer, writes nothing
        rf = await c.post("/api/ai/receipts/read-file", headers=headers("tech"), json={"file_id": mid})
        assert rf.status_code == 200 and rf.json()["status"] == "ai_disabled"
    run(monkeypatch, tmp_path, scenario)


def test_switch_off_or_missing_model_keeps_ai_off_even_with_a_key(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        # key stored but switch off (the default) → off
        r = await c.put("/api/ai/settings", headers=headers("owner"),
                        json={"model": "bot6-test-model", "api_key": FAKE_KEY})
        assert r.status_code == 200 and r.json()["available"] is False
        assert (await c.get("/api/ai/status", headers=headers("tech"))).json()["available"] is False
        # switch on but no model → off
        await c.put("/api/ai/settings", headers=headers("owner"), json={"enabled": True, "model": ""})
        assert (await c.get("/api/ai/status", headers=headers("tech"))).json()["available"] is False
        _, intake = await intake_from_photo(c, "tech")
        d = (await c.post("/api/ai/receipts/%s/read" % intake["id"], headers=headers("tech"))).json()
        assert d["ai_status"] == "ai_disabled" and fake.calls == []
    run(monkeypatch, tmp_path, scenario)


# ═════════════════════════════════════════ 2. мокнат ключ → снимка → редове с увереност
def test_mock_key_receipt_photo_gives_lines_with_amount_and_confidence(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        mid, intake = await intake_from_photo(c, "tech")
        r = await c.post("/api/ai/receipts/%s/read" % intake["id"], headers=headers("tech"))
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["ai_status"] == "read"
        items = d["detected_data"]["items"]
        assert [i["total"] for i in items] == [20.0, 10.0]
        assert all(0.0 <= i["confidence"] <= 1.0 for i in items)
        assert items[0]["confidence"] == 0.95 and items[0]["needs_check"] is False
        assert items[1]["confidence"] == 0.35 and items[1]["needs_check"] is True   # uncertain → flagged
        assert d["detected_data"]["total_amount"] == 30.0 and d["detected_data"]["currency"] == "EUR"
        assert any("ниска увереност" in w for w in d["warnings"])
        # the photo itself went to the model as an image block, not as text
        blocks = fake.calls[-1]["messages"][0]["content"]
        assert any(b.get("type") == "image" for b in blocks)
        # the reading is a DRAFT: nothing reviewed/approved by the AI
        assert d["status"] in ("processed", "uploaded") and d["reviewed_data"] is None
        assert d["approved_by"] is None and d["linked_expense_id"] is None
        # the firm's key (not an env one) was the one used
        assert fake.keys == [FAKE_KEY]
    run(monkeypatch, tmp_path, scenario)


def test_read_file_returns_the_reading_without_writing_a_draft(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        up = await upload(c, "tech", photo(), context_type="project", context_id=P, category="receipt")
        r = await c.post("/api/ai/receipts/read-file", headers=headers("tech"),
                         json={"file_id": up.json()["file_id"]})
        d = r.json()
        assert r.status_code == 200 and d["status"] == "read" and len(d["lines"]) == 2
        assert d["lines"][1]["needs_check"] is True
        assert await op.ocr_invoice_intake.count_documents({}) == 0
    run(monkeypatch, tmp_path, scenario)


def test_unreadable_photo_is_marked_for_the_office_not_invented(monkeypatch, tmp_path):
    bad = dict(GOOD, readable=False, lines=[], total_amount=None, confidence=0.0)

    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        _, intake = await intake_from_photo(c, "tech")
        d = (await c.post("/api/ai/receipts/%s/read" % intake["id"], headers=headers("tech"))).json()
        assert d["ai_status"] == "unreadable"
        assert any("Снимката не се чете" in w for w in d["warnings"])
        assert (d["detected_data"].get("items") or []) == []
    run(monkeypatch, tmp_path, scenario, fake=FakeClient(bad))


def test_provider_failure_or_refusal_falls_back_to_manual(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        _, intake = await intake_from_photo(c, "tech")
        r = await c.post("/api/ai/receipts/%s/read" % intake["id"], headers=headers("tech"))
        assert r.status_code == 200 and r.json()["ai_status"] == "failed"
        assert any("ръчно" in w for w in r.json()["warnings"])
        rv = await c.put("/api/ocr-invoice/%s/review" % intake["id"], headers=headers("tech"),
                         json={"total_amount": 5.0, "currency": "EUR"})
        assert rv.status_code == 200
    run(monkeypatch, tmp_path, scenario, fake=FakeClient(GOOD, fail=RuntimeError("upstream down")))


# ═════════════════════════════════════════ 3. ЕГН / IBAN не отиват към AI (Р92)
def _put_text_original(op, tmp_path, text):
    import asyncio  # noqa: F401
    name = "txt-%s.txt" % key()
    (tmp_path / name).write_bytes(text.encode("utf-8"))
    return name


def test_text_sent_to_ai_has_no_egn_and_no_iban(monkeypatch, tmp_path):
    receipt_text = (
        "Строймаркет ЕООД ЕИК 123456789\nКасов бон 0000123\n"
        "Клиент: Иван Тестов ЕГН %s\nIBAN %s\nIBAN (с интервали) %s\n"
        "ЕГН със разделители 75-23-16-92-63\nЛепило 2 x 10.00 = 20.00 EUR\nОбщо 30.00 EUR\n"
        % (EGN, IBAN, IBAN_SPACED))

    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        name = _put_text_original(op, tmp_path, receipt_text)
        await op.media_files.insert_one({
            "id": "f-txt", "org_id": ORG, "owner_user_id": "tech", "filename": name,
            "stored_filename": name, "content_type": "text/plain", "context_type": "ocr_invoice"})
        r = await c.post("/api/ai/receipts/read-file", headers=headers("tech"), json={"file_id": "f-txt"})
        assert r.status_code == 200 and r.json()["status"] == "read"
        sent = _text_sent(fake)
        compact = sent.replace(" ", "").replace("-", "")
        assert EGN not in compact and IBAN not in compact, "personal id left the server"
        assert "[скрито]" in sent                       # replaced, not just dropped
        assert "Лепило" in sent                         # the receipt content itself still goes
        # the system prompt asks the model not to copy personal data
        assert "ЕГН" in fake.calls[-1]["system"]
    run(monkeypatch, tmp_path, scenario)


def test_personal_ids_in_the_answer_are_redacted_before_they_are_stored(monkeypatch, tmp_path):
    leaky = json.loads(json.dumps(GOOD))
    leaky["lines"][0]["description"] = "Лепило, клиент ЕГН %s" % EGN
    leaky["notes"] = "плащане към %s" % IBAN
    leaky["supplier_name"] = "Иван Тестов %s" % EGN

    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        _, intake = await intake_from_photo(c, "tech")
        d = (await c.post("/api/ai/receipts/%s/read" % intake["id"], headers=headers("tech"))).json()
        stored = json.dumps(d, ensure_ascii=False)
        assert EGN not in stored and IBAN not in stored
        everything = await dump_db(op)
        assert EGN not in everything and IBAN not in everything
    run(monkeypatch, tmp_path, scenario, fake=FakeClient(leaky))


# ═════════════════════════════════════════ 4. ключът никога не излиза
def test_the_key_is_never_returned_logged_or_audited(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    async def scenario(c, op, fake):
        put = await owner_enables_ai(c)
        responses = [put.text]
        for who in ("owner", "admin"):
            g = await c.get("/api/ai/settings", headers=headers(who))
            assert g.status_code == 200
            responses.append(g.text)
            body = g.json()
            assert body["key_configured"] is True and body["key_last4"] == FAKE_KEY[-4:]
            assert "api_key" not in body and "api_key_enc" not in body
        responses.append((await c.get("/api/ai/status", headers=headers("tech"))).text)
        # use the key (success), then a failing call that carries the key in its message
        _, intake = await intake_from_photo(c, "tech")
        responses.append((await c.post("/api/ai/receipts/%s/read" % intake["id"], headers=headers("tech"))).text)
        fake.fail = RuntimeError("401 invalid x-api-key %s" % FAKE_KEY)
        _, intake2 = await intake_from_photo(c, "tech")
        responses.append((await c.post("/api/ai/receipts/%s/read" % intake2["id"], headers=headers("tech"))).text)
        for text in responses:
            assert FAKE_KEY not in text
        # nothing in the database holds the plaintext (the settings carry only the ciphertext)
        assert FAKE_KEY not in await dump_db(op)
        org = await op.organizations.find_one({"id": ORG})
        assert org["ai_settings"]["api_key_enc"] and org["ai_settings"]["api_key_enc"] != FAKE_KEY
        # AuditEvents: settings change + every call are recorded, key-free
        evs = await events(op)
        assert any(e["action"] == "settings.ai.updated" for e in evs)
        assert any(e["action"].startswith("ai.call.") for e in evs)
        assert FAKE_KEY not in json.dumps(evs, default=str)
        diff = [e for e in evs if e["action"] == "settings.ai.updated"][0]["structured_diff"]
        assert diff["after"]["key_stored"] is True and diff["after"]["key_last4"] == FAKE_KEY[-4:]
        # clearing the key
        cl = await c.put("/api/ai/settings", headers=headers("owner"), json={"clear_api_key": True})
        assert cl.json()["key_configured"] is False and cl.json()["available"] is False
    run(monkeypatch, tmp_path, scenario)
    assert FAKE_KEY not in caplog.text            # not in any log line of the run


def test_env_key_is_a_fallback_and_is_not_shown(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_KEY)
        monkeypatch.setenv("ANTHROPIC_MODEL", "bot6-env-model")
        await c.put("/api/ai/settings", headers=headers("owner"), json={"enabled": True})
        g = (await c.get("/api/ai/settings", headers=headers("owner"))).json()
        assert g["key_source"] == "env" and g["available"] is True
        assert ENV_KEY not in json.dumps(g)
    run(monkeypatch, tmp_path, scenario)


def test_only_the_owner_changes_ai_settings_and_staff_below_admin_cannot_read_them(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        for who in ("admin", "acc", "sm", "tech", "viewer"):
            r = await c.put("/api/ai/settings", headers=headers(who),
                            json={"enabled": True, "model": "m", "api_key": FAKE_KEY})
            assert r.status_code == 403, (who, r.text)
        for who in ("acc", "sm", "tech", "viewer"):
            assert (await c.get("/api/ai/settings", headers=headers(who))).status_code == 403, who
        assert (await c.get("/api/ai/settings", headers=headers("admin"))).status_code == 200
        # another firm's Owner changes only ITS own settings
        r = await c.put("/api/ai/settings", headers=headers("b-owner"),
                        json={"enabled": True, "model": "m", "api_key": FAKE_KEY})
        assert r.status_code == 200
        assert (await c.get("/api/ai/status", headers=headers("tech"))).json()["available"] is False
        a = await op.organizations.find_one({"id": ORG})
        assert not (a.get("ai_settings") or {}).get("api_key_enc")
    run(monkeypatch, tmp_path, scenario)


# ═════════════════════════════════════════ 5. оригиналът се пази преди AI
def test_the_original_is_stored_before_the_ai_call_and_survives_failure(monkeypatch, tmp_path):
    seen = {}

    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        content = photo("orig")
        up = await upload(c, "tech", content, context_type="project", context_id=P, category="receipt")
        row = up.json()
        mid = row["id"]
        stored = tmp_path / (await op.media_files.find_one({"id": mid}))["stored_filename"]

        def answer(kw):
            # at call time the original must already be on disk and registered with its SHA-256
            seen["file"] = stored.exists() and stored.read_bytes() == content
            seen["row"] = op_sync_row.get("sha")
            return GOOD
        op_sync_row = {"sha": row["sha256"]}
        fake.answer = answer
        mi = await c.post("/api/ocr-invoice/from-media", headers=headers("tech"),
                          json={"media_id": mid, "project_id": P})
        r = await c.post("/api/ai/receipts/%s/read" % mi.json()["id"], headers=headers("tech"))
        assert r.status_code == 200 and r.json()["ai_status"] == "read"
        assert seen["file"] is True
        assert r.json()["ai_reading"]["source_sha256"] == hashlib.sha256(content).hexdigest() == row["sha256"]
        # a failing AI call does not touch the original
        fake.answer, fake.fail = GOOD, RuntimeError("down")
        r2 = await c.post("/api/ai/receipts/%s/read" % mi.json()["id"], headers=headers("tech"))
        assert r2.json()["ai_status"] == "failed"
        assert stored.read_bytes() == content
        assert (await op.media_files.find_one({"id": mid}))["sha256"] == row["sha256"]
    run(monkeypatch, tmp_path, scenario)


def test_no_original_no_reading_and_no_call(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        await op.media_files.insert_one({"id": "f-ghost", "org_id": ORG, "owner_user_id": "tech",
                                         "stored_filename": "ghost.png", "filename": "ghost.png"})
        r = await c.post("/api/ai/receipts/read-file", headers=headers("tech"), json={"file_id": "f-ghost"})
        assert r.status_code == 200 and r.json()["status"] == "missing"
        r = await c.post("/api/ai/receipts/read-file", headers=headers("tech"), json={"file_id": "nope"})
        assert r.status_code == 404
        assert fake.calls == []
    run(monkeypatch, tmp_path, scenario)


def test_the_ai_cannot_read_another_firms_or_another_workers_file(monkeypatch, tmp_path):
    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        up = await upload(c, "tech", photo(), context_type="project", context_id=P)
        fid = up.json()["file_id"]
        # another worker of the same firm — В8: only own files
        assert (await c.post("/api/ai/receipts/read-file", headers=headers("tech2"),
                             json={"file_id": fid})).status_code == 403
        # office may
        assert (await c.post("/api/ai/receipts/read-file", headers=headers("acc"),
                             json={"file_id": fid})).status_code == 200
        # another firm: not found, even as its Owner
        assert (await c.post("/api/ai/receipts/read-file", headers=headers("b-owner"),
                             json={"file_id": fid})).status_code == 404
    run(monkeypatch, tmp_path, scenario)


@pytest.mark.xfail(strict=True, reason="BOT6-01")
def test_an_archived_original_is_not_read_by_ai(monkeypatch, tmp_path):
    """FLOW-029: archived = hidden from normal use. A reading of an archived file should be refused."""
    async def scenario(c, op, fake):
        await owner_enables_ai(c)
        up = await upload(c, "tech", photo(), category="receipt")
        fid = up.json()["file_id"]
        a = await c.post("/api/media/%s/archive" % fid, headers=headers("tech", key()), json={"reason": "грешна"})
        assert a.status_code == 200, a.text
        r = await c.post("/api/ai/receipts/read-file", headers=headers("tech"), json={"file_id": fid})
        assert r.status_code in (404, 409, 410) or r.json().get("status") in ("missing", "archived"), r.text
        assert fake.calls == []
    run(monkeypatch, tmp_path, scenario)
