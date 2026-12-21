"""
RC90 BOT-6 — static checks: does every screen / button / rule that FLOW-016, FLOW-029 and
WP-09 / WP-10 promise exist in the frontend and the backend? Reads files only (no server, no db).

Canon: MASTER_PLAN_90 WP-09 / WP-10 "Файлове" + "Работа" + "Приемане", Р76 ("ключът в настройките"),
FLOW-029 ("Галерия и филтри", "Какво трябва да вижда Крум"), FLOW-016 (versions, integrity, storage).
A gap that is a missing piece = ``xfail(strict=True, reason="BOT6-NN")`` with the mark „липсва“
in docs/qa/rc90/BOT-6.md.

    PYTHONPATH=. pytest --noconftest -q -p no:cacheprovider tests/test_rc90_bot6_static.py
"""
import json
import pathlib
import re

import pytest

BACKEND = pathlib.Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
SRC = ROOT / "frontend" / "src"


def read(p: pathlib.Path) -> str:
    return p.read_text(encoding="utf-8")


def frontend_files():
    return [p for p in SRC.rglob("*.js") if "__tests__" not in p.parts and "node_modules" not in p.parts]


# ═════════════════════════════════════════ WP-10: the shared uploader and the gallery
def test_the_shared_uploader_exists_is_exported_and_used_by_the_gallery():
    media = SRC / "components" / "media"
    assert (media / "MediaUploader.js").is_file()
    assert "MediaUploader" in read(media / "index.js")
    assert "MediaUploader" in read(media / "ProjectGallery.js")
    props = read(media / "MediaUploader.js")
    for needed in ("contextType", "contextId", "category", "onUploaded"):
        assert needed in props


def test_the_gallery_screen_is_routed_and_in_the_menu_with_both_languages():
    app = read(SRC / "App.js")
    assert re.search(r'path="/photos".{0,160}MediaGalleryPage', app)
    menu = read(SRC / "components" / "DashboardLayout.js")
    assert '"/photos"' in menu and "nav.photos" in menu
    for lang in ("bg", "en"):
        blob = "".join(read(p) for p in (SRC / "i18n").rglob("*.%s.json" % lang))
        assert '"photos"' in blob, "nav.photos is missing in %s" % lang
    bg = json.loads(read(SRC / "i18n" / "parts" / "wp-10.bg.json"))
    en = json.loads(read(SRC / "i18n" / "parts" / "wp-10.en.json"))

    def keys(d, pre=""):
        out = set()
        for k, v in d.items():
            out |= keys(v, pre + k + ".") if isinstance(v, dict) else {pre + k}
        return out
    assert keys(bg) == keys(en), "wp-10 bg/en translation keys differ"


@pytest.mark.xfail(strict=True, reason="BOT6-12")
def test_the_project_page_links_to_the_gallery_of_that_project():
    """MediaGalleryPage: «?project=<id> opens a project directly (links from the project screen)».
    FLOW-029 «галерия по обекти»: from a project one must be able to reach ITS photos."""
    page = read(SRC / "pages" / "ProjectDetailPage.js")
    assert re.search(r"/photos\?project=|ProjectGallery|components/media", page)


@pytest.mark.xfail(strict=True, reason="BOT6-07")
def test_every_screen_that_uploads_a_file_uses_the_shared_uploader():
    """WP-10: «общ компонент за качване, който ползват WP-02/06/08». Screens that still build
    their own FormData and POST to /media/upload or /ocr-invoice/upload."""
    own = []
    for p in frontend_files():
        s = read(p)
        if "components/media" in str(p).replace("\\", "/"):
            continue
        if re.search(r'API\.post\(\s*["\'](?:/media/upload|/ocr-invoice/upload)', s):
            own.append(str(p.relative_to(SRC)).replace("\\", "/"))
    assert not own, "own upload code in: %s" % ", ".join(sorted(own))


# ═════════════════════════════════════════ WP-09: where the firm switches AI on, where a receipt is read
@pytest.mark.xfail(strict=True, reason="BOT6-05")
def test_there_is_a_screen_where_the_owner_puts_the_ai_key_and_model():
    """Р76: «ключът и моделът са в настройките». The API (PUT /api/ai/settings) exists; without a
    screen the Owner cannot enter the key without a tool."""
    hits = [p for p in frontend_files() if re.search(r'["\'`]/ai/settings', read(p))]
    assert hits, "no frontend file calls /ai/settings"


@pytest.mark.xfail(strict=True, reason="BOT6-06")
def test_there_is_a_button_that_asks_ai_to_read_a_receipt():
    """WP-09 «read_receipt(file_id)» + WP-08 «📷 Снимай фактура»: some screen must call
    /ai/receipts/{id}/read (or read-file) — otherwise the reading is never started by a person
    and the upload route never starts it either."""
    hits = [p for p in frontend_files() if re.search(r'/ai/receipts', read(p))]
    assert hits, "no frontend file calls /ai/receipts"


def test_the_upload_of_a_receipt_never_starts_ai_on_its_own():
    """CLAUDE.md §10 / Р76: AI is a step the person asks for, never a side effect of an upload —
    the routes that store a receipt must not import the AI reader."""
    for rel in ("app/routes/ocr_invoice.py", "app/routes/media.py"):
        s = read(BACKEND / rel)
        assert "receipt_reader" not in s and "services.ai" not in s, rel


def test_no_secret_or_key_value_is_in_the_frontend_or_the_backend_code():
    pat = re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9]{32,}")
    for p in frontend_files() + sorted((BACKEND / "app").rglob("*.py")):
        assert not pat.search(read(p)), "a key-like value is in %s" % p


def test_the_frontend_never_handles_the_key_except_to_send_it_once():
    for p in frontend_files():
        s = read(p)
        if "api_key" in s:
            assert "/ai/settings" in s, "api_key appears in %s without being the settings call" % p


def test_the_anthropic_sdk_is_called_from_one_place_only():
    callers = []
    for p in sorted((BACKEND / "app").rglob("*.py")):
        s = read(p)
        if re.search(r"messages\.create\(|import anthropic|from anthropic", s):
            callers.append(str(p.relative_to(BACKEND)).replace("\\", "/"))
    assert callers == ["app/services/ai/provider.py"], callers


def test_the_old_ai_vendor_is_gone_from_the_requirements():
    req = read(BACKEND / "requirements.txt").lower()
    assert "emergentintegrations" not in req
    assert re.search(r"^anthropic==", req, re.M), "the official SDK is not pinned"


# ═════════════════════════════════════════ config consistency
@pytest.mark.xfail(strict=True, reason="BOT6-11")
def test_one_upload_folder_setting_for_media_ai_and_the_old_receipt_route():
    """Three different ways to name the folder of the originals: MEDIA_UPLOAD_DIR (media),
    BEG_UPLOAD_DIR (AI reader), a literal /app/backend/uploads (ocr_invoice route + its OCR).
    Set one of them and the reader cannot find what the uploader stored."""
    files = read(BACKEND / "app" / "services" / "ai" / "files.py")
    storage = read(BACKEND / "app" / "services" / "media" / "storage.py")
    assert "BEG_UPLOAD_DIR" not in files or "MEDIA_UPLOAD_DIR" in files
    assert "MEDIA_UPLOAD_DIR" in storage
    for rel in ("app/routes/ocr_invoice.py", "app/services/ocr_invoice.py"):
        assert '"/app/backend/uploads' not in read(BACKEND / rel), rel


# ═════════════════════════════════════════ FLOW-016 pieces the interim register does not have
@pytest.mark.xfail(strict=True, reason="BOT6-08")
def test_flow016_a_new_version_of_a_document_never_overwrites_the_old_one():
    """FLOW-016 §Версиониране: document family + current version, нова версия пази кой/кога/причина."""
    s = read(BACKEND / "app" / "routes" / "media.py") + read(BACKEND / "app" / "services" / "media" / "registry.py")
    assert re.search(r"/media/\{media_id\}/versions?|document_family|current_version", s)


@pytest.mark.xfail(strict=True, reason="BOT6-09")
def test_flow016_an_integrity_check_finds_a_missing_or_changed_original():
    """FLOW-016 §Периодична проверка: липсващ/променен файл → alarm + AuditEvent + списък на
    засегнатите записи; `last_verified_at`."""
    s = "".join(read(p) for p in (BACKEND / "app" / "services" / "media").glob("*.py"))
    s += read(BACKEND / "app" / "routes" / "media.py")
    assert re.search(r"last_verified_at|checksum_mismatch|integrity", s)


@pytest.mark.xfail(strict=True, reason="BOT6-10")
def test_flow016_originals_live_in_the_firms_own_storage_provider_not_on_the_app_disk():
    """FLOW-016 / CLAUDE.md §4: customer-managed Storage Provider; browser gets short-lived links."""
    s = read(BACKEND / "app" / "services" / "media" / "storage.py")
    assert re.search(r"class\s+\w*(Provider|Adapter)|def\s+\w*(provider|adapter)|boto3|googleapiclient", s, re.I)
