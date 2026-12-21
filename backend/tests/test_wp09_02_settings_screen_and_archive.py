"""
RC90 WP-09 (fix-09) — what the Owner's AI screen asks the server for (BOT6-05, Р76)
and an archived original is never read by AI (BOT6-01, FLOW-029).

No request reaches Anthropic: the SDK client is ``wp09_ai_fakes.FakeClient``.
"""
from __future__ import annotations

import logging
import types

import pytest

from tests.test_wp09_01_ai_layer import (ADMIN, ORG_A, OWNER, TECH, TENANT_KEY, TINY_PNG, ai_events,
                                         client_as, configure, env, intake, put_file, put_intake,
                                         run)  # noqa: F401 (env is a fixture)

URL = "/api/ai/settings?with_models=true"


def model(mid, name=None, **caps):
    return types.SimpleNamespace(id=mid, display_name=name,
                                 capabilities={k: {"supported": v} for k, v in caps.items()})


class Denied(Exception):
    status_code = 401


# ════════════════════════════════════════════════════════════ the models come from the provider
def test_positive_the_owner_gets_the_models_of_the_firms_key(env, monkeypatch):
    configure(monkeypatch, env, enabled=False, model="")            # picked before the switch
    env["fake"].model_rows = [
        model("m-photo", "Модел за снимки", image_input=True, structured_outputs=True),
        model("m-no-photo", image_input=False, structured_outputs=True),
        model("m-no-schema", image_input=True, structured_outputs=False),
        types.SimpleNamespace(id="m-unknown")]                      # nothing said about it → offered
    r = client_as(env, OWNER).get(URL)
    assert r.status_code == 200 and TENANT_KEY not in r.text
    body = r.json()
    assert body["models_status"] == "ok" and body["available"] is False
    assert body["models"] == [{"id": "m-photo", "name": "Модел за снимки"},
                              {"id": "m-unknown", "name": "m-unknown"}]
    assert env["fake"].keys == [TENANT_KEY]
    assert env["fake"].calls == [] and ai_events(env) == []         # no model is run


def test_without_a_key_the_provider_is_not_asked(env):
    body = client_as(env, OWNER).get(URL).json()
    assert (body["models_status"], body["models"], body["key_configured"]) == ("no_api_key", [], False)
    assert env["fake"].keys == [] and env["fake"].model_lists == []


def test_the_plain_settings_never_ask_the_provider(env, monkeypatch):
    configure(monkeypatch, env)
    body = client_as(env, OWNER).get("/api/ai/settings").json()
    assert "models" not in body and env["fake"].model_lists == []


@pytest.mark.parametrize("error,status", [(Denied, "invalid_key"), (RuntimeError, "unavailable")])
def test_a_failed_check_says_why_and_leaks_nothing(env, monkeypatch, caplog, error, status):
    configure(monkeypatch, env)
    env["fake"].models_fail = error("request with %s" % TENANT_KEY)
    with caplog.at_level(logging.DEBUG):
        r = client_as(env, OWNER).get(URL)
    assert r.status_code == 200 and r.json()["models_status"] == status and r.json()["models"] == []
    assert TENANT_KEY not in r.text and TENANT_KEY not in caplog.text


@pytest.mark.parametrize("user", [ADMIN, TECH])
def test_forbidden_only_the_owner_asks_for_the_models(env, monkeypatch, user):
    configure(monkeypatch, env)
    assert client_as(env, user).get(URL).status_code == 403
    assert env["fake"].model_lists == []


# ════════════════════════════════════════════════════════════ an archived original
def archive(env, fid):
    run(env["db"]["media_files"].update_one({"id": fid}, {"$set": {"status": "archived"}}))


@pytest.mark.parametrize("user", [OWNER, TECH])
def test_forbidden_an_archived_file_is_refused_before_the_call(env, monkeypatch, user):
    configure(monkeypatch, env)
    fid = put_file(env, TINY_PNG)
    archive(env, fid)
    r = client_as(env, user).post("/api/ai/receipts/read-file", json={"file_id": fid})
    assert r.status_code == 410 and r.json()["detail"]["error_code"] == "MEDIA_ARCHIVED"
    assert env["fake"].calls == [] and ai_events(env) == []


def test_forbidden_a_receipt_with_an_archived_photo_stays_as_it_was(env, monkeypatch):
    configure(monkeypatch, env)
    fid = put_file(env, TINY_PNG)
    iid = put_intake(env, fid)
    archive(env, fid)
    before = intake(env, iid)
    r = client_as(env, TECH).post("/api/ai/receipts/%s/read" % iid)
    assert r.status_code == 410 and env["fake"].calls == [] and ai_events(env) == []
    assert intake(env, iid) == before


def test_positive_a_returned_file_is_read_again(env, monkeypatch):
    configure(monkeypatch, env)
    fid = put_file(env, TINY_PNG)
    archive(env, fid)
    run(env["db"]["media_files"].update_one({"id": fid}, {"$set": {"status": "linked"}}))
    r = client_as(env, TECH).post("/api/ai/receipts/read-file", json={"file_id": fid})
    assert r.status_code == 200 and r.json()["status"] == "read" and len(env["fake"].calls) == 1


def test_the_reader_itself_answers_archived_without_a_call(env, monkeypatch):
    configure(monkeypatch, env)
    fid = put_file(env, TINY_PNG)
    archive(env, fid)
    reading = run(env["reader"].read_receipt(ORG_A, fid, "u-tech"))
    assert reading["status"] == "archived" and reading["lines"] == [] and env["fake"].calls == []


# ════════════════════════════════════════════════════════════ one folder for the originals (BOT6-11)
@pytest.mark.parametrize("media,old,want", [("new", "old", "new"), ("new", None, "new"), (None, "old", "old")])
def test_ai_reads_and_stores_where_the_uploader_does(env, monkeypatch, media, old, want):
    from app.services.media import storage
    configure(monkeypatch, env)
    for name, folder in (("MEDIA_UPLOAD_DIR", media), ("BEG_UPLOAD_DIR", old)):
        monkeypatch.setenv(name, str(env["tmp"] / folder)) if folder else monkeypatch.delenv(name, raising=False)
    fid = put_file(env, None, name="uploaded.png")
    assert storage.write_original("uploaded.png", TINY_PNG).parent.name == want
    assert run(env["files"].load_original(ORG_A, fid))["content"] == TINY_PNG
    row = run(env["files"].store_original(OWNER, TINY_PNG, context_type="assets_ai_intake"))
    assert (env["tmp"] / want / row["stored_filename"]).read_bytes() == TINY_PNG


def test_without_a_setting_the_folder_is_the_one_the_app_always_used(monkeypatch):
    from app.services.media import storage
    for name in ("MEDIA_UPLOAD_DIR", "BEG_UPLOAD_DIR"):
        monkeypatch.delenv(name, raising=False)
    assert storage.upload_dir().as_posix() == "/app/backend/uploads"
