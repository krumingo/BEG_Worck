"""
Р169 / Етап А, PR-B — DB-free unit tests.

№7 (FLOW-020, FLOW-038 §8, D-12) — OCR intake text extraction:
  * a PDF with a text layer -> its text (pdfplumber), confidence > 0;
  * a scanned PDF / a photo / a binary -> NO text, empty fields, confidence 0 and
    the manual-entry warning (before: decoded as cp1251, mojibake parsed with 0.5);
  * a UTF-8 / cp1251 text file -> read as before;
  * create_ocr_intake reads the media row in the caller's tenant (before: called
    extract_invoice_text without the tenant -> TypeError on every upload).

№11 (FLOW-015) — /pulse/today regenerates a missing or stale pulse:
  * a project with no pulse today (created today) gets one;
  * a pulse older than PULSE_STALE_MINUTES is regenerated, a fresh one is not;
  * one pulse per site is returned.

    PYTHONPATH=. pytest tests/test_prb_01_ocr_pulse_units.py -q --noconftest
"""
from __future__ import annotations

import asyncio
import io
import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:1")
os.environ.setdefault("DB_NAME", "prb01_unit_never_connected")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ═════════════════════════════════════════════════════════════ fixtures: documents
def _pdf_with_text(text_lines):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for line in text_lines:
        c.drawString(72, y, line)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


def _pdf_without_text():
    """A 'scan': a page with only a drawing, no text layer."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.rect(100, 100, 300, 400, fill=1)
    c.showPage()
    c.save()
    return buf.getvalue()


def _png():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), (200, 200, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), (10, 20, 30)).save(buf, format="JPEG")
    return buf.getvalue()


HEIC_HEAD = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64


# ═════════════════════════════════════════════════════════════ №7 extraction
def test_pdf_with_a_text_layer_is_read_through_pdfplumber():
    from app.services.ocr_invoice import extract_text_from_bytes, parse_invoice_fields
    pdf = _pdf_with_text(["Invoice No 0000123456", "Date 05.12.2026", "Total: 1500.00 EUR"])
    out = extract_text_from_bytes(pdf)
    assert out["method"] == "pdf_text"
    assert out["confidence"] > 0
    assert "0000123456" in out["raw_text"] and "%PDF" not in out["raw_text"]
    fields = parse_invoice_fields(out["raw_text"])
    assert fields["invoice_number"] == "0000123456"
    assert fields["invoice_date"] == "05.12.2026"
    assert fields["total_amount"] == 1500.0
    assert fields["currency"] == "EUR"


@pytest.mark.parametrize("make,method", [
    (_pdf_without_text, "pdf_no_text"),
    (_png, "image"),
    (_jpeg, "image"),
    (lambda: HEIC_HEAD, "image"),
    (lambda: bytes(range(256)) * 8, "unreadable"),
    (lambda: b"", "unreadable"),
])
def test_scan_photo_or_binary_gives_no_text_zero_confidence_and_manual_entry(make, method):
    from app.services.ocr_invoice import (MANUAL_ENTRY_WARNING, extract_text_from_bytes,
                                          parse_invoice_fields)
    out = extract_text_from_bytes(make())
    assert out["method"] == method
    assert out["raw_text"] == ""
    assert out["confidence"] == 0.0
    assert MANUAL_ENTRY_WARNING in out["warnings"]
    fields = parse_invoice_fields(out["raw_text"])
    assert all(fields[k] is None for k in ("supplier_name", "invoice_number", "invoice_date",
                                           "total_amount", "vat_amount", "currency"))


def test_a_photo_is_never_decoded_as_cp1251_text():
    """The bug: JPEG bytes decoded as cp1251 gave 'text' with confidence 0.5."""
    from app.services.ocr_invoice import extract_text_from_bytes
    jpeg = _jpeg()
    assert jpeg.decode("cp1251", errors="replace")      # the old path "succeeded"
    assert extract_text_from_bytes(jpeg)["confidence"] == 0.0


def test_a_broken_pdf_gives_manual_entry_not_an_error():
    from app.services.ocr_invoice import MANUAL_ENTRY_WARNING, extract_text_from_bytes
    out = extract_text_from_bytes(b"%PDF-1.4\n garbage that is not a pdf")
    assert out["raw_text"] == "" and out["confidence"] == 0.0
    assert MANUAL_ENTRY_WARNING in out["warnings"]


def test_utf8_and_cp1251_text_files_are_read_as_before():
    from app.services.ocr_invoice import extract_text_from_bytes
    text = "Фирма Тест ЕООД\nФактура № 12345\nОбщо: 1500.00 лв"
    u = extract_text_from_bytes(("﻿" + text).encode("utf-8"))
    assert u["method"] == "text_utf8" and u["raw_text"] == text and u["confidence"] > 0
    w = extract_text_from_bytes(text.encode("cp1251"))
    assert w["method"] == "text_cp1251" and w["raw_text"] == text and w["confidence"] > 0


class _FakeMedia:
    def __init__(self, rows):
        self.rows = rows
        self.asked = []

    async def get(self, media_id, projection=None):
        self.asked.append(media_id)
        return self.rows.get(media_id)


class _FakeIntakes:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        self.docs.append(dict(doc))


class _FakeTenant:
    def __init__(self, org_id, media):
        self.org_id = org_id
        self.media_files = _FakeMedia(media)
        self.ocr_invoice_intake = _FakeIntakes()


def _intake_with_file(monkeypatch, tmp_path, content, media_in_tenant=True):
    from app.services import ocr_invoice
    stored = "m1.bin"
    (tmp_path / stored).write_bytes(content)
    tenant = _FakeTenant("org-A", {"m1": {"stored_filename": stored}} if media_in_tenant else {})
    monkeypatch.setattr(ocr_invoice.TenantData, "for_resolved_org",
                        classmethod(lambda cls, db, org_id: tenant))
    real_path = ocr_invoice.Path

    def _path(p):
        p = str(p)
        if p.startswith("/app/backend/uploads/"):
            return real_path(tmp_path / p.rsplit("/", 1)[1])
        return real_path(p)
    monkeypatch.setattr(ocr_invoice, "Path", _path)
    doc = _run(ocr_invoice.create_ocr_intake("org-A", "m1", "u1", file_name="f"))
    return tenant, doc


def test_intake_of_a_photo_is_empty_with_zero_confidence_and_the_warning(monkeypatch, tmp_path):
    from app.services.ocr_invoice import MANUAL_ENTRY_WARNING
    tenant, doc = _intake_with_file(monkeypatch, tmp_path, _jpeg())
    assert tenant.media_files.asked == ["m1"]          # read in the caller's tenant
    assert doc["confidence_score"] == 0.0 and doc["status"] == "uploaded"
    assert MANUAL_ENTRY_WARNING in doc["warnings"]
    d = doc["detected_data"]
    assert d["raw_text"] == "" and d["extraction_method"] == "image"
    assert d["invoice_number"] is None and d["total_amount"] is None
    assert tenant.ocr_invoice_intake.docs[0]["id"] == doc["id"]


def test_intake_of_a_text_pdf_is_processed(monkeypatch, tmp_path):
    _t, doc = _intake_with_file(monkeypatch, tmp_path,
                                _pdf_with_text(["Invoice No 0000777777", "Total: 99.50 EUR"]))
    assert doc["status"] == "processed" and doc["confidence_score"] > 0
    assert doc["detected_data"]["invoice_number"] == "0000777777"
    assert doc["detected_data"]["extraction_method"] == "pdf_text"


def test_forbidden_a_media_of_another_tenant_reads_nothing(monkeypatch, tmp_path):
    """The media row is not in this tenant -> nothing is read, manual entry."""
    from app.services.ocr_invoice import MANUAL_ENTRY_WARNING
    tenant, doc = _intake_with_file(monkeypatch, tmp_path,
                                    _pdf_with_text(["Invoice No 0000123456"]),
                                    media_in_tenant=False)
    assert doc["confidence_score"] == 0.0 and doc["detected_data"]["raw_text"] == ""
    assert MANUAL_ENTRY_WARNING in doc["warnings"]


# ═════════════════════════════════════════════════════════════ №11 pulse
def _iso(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def test_pulse_staleness_rule():
    from app.routes.pulse import PULSE_STALE_MINUTES, _pulse_is_stale
    now = datetime.now(timezone.utc)
    assert PULSE_STALE_MINUTES == 30
    assert not _pulse_is_stale({"generated_at": _iso(5)}, now)
    assert _pulse_is_stale({"generated_at": _iso(31)}, now)
    assert _pulse_is_stale({}, now) and _pulse_is_stale({"generated_at": "x"}, now)
    naive = (now - timedelta(minutes=5)).replace(tzinfo=None).isoformat()
    assert not _pulse_is_stale({"generated_at": naive}, now)


def test_one_pulse_per_site_keeps_the_latest():
    from app.routes.pulse import _one_per_site
    rows = [{"site_id": "P1", "generated_at": _iso(40), "v": "old"},
            {"site_id": "P1", "generated_at": _iso(1), "v": "new"},
            {"site_id": "P2", "generated_at": _iso(3), "v": "p2"}]
    out = {p["site_id"]: p["v"] for p in _one_per_site(rows)}
    assert out == {"P1": "new", "P2": "p2"}


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, n):
        return list(self.rows)


class _Pulses:
    def __init__(self, rows):
        self.rows = rows
        self.filters = []

    def find(self, flt, projection=None):
        self.filters.append(flt)
        return _Cursor([r for r in self.rows if r["org_id"] == flt["org_id"]
                        and r["date"] == flt["date"]])


class _PulseTenant:
    def __init__(self, rows):
        self.site_pulses = _Pulses(rows)


def _today(monkeypatch, stored, active):
    from app.routes import pulse
    generated = []

    async def fake_generate(org_id, site_id, date):
        generated.append(site_id)
        return {"org_id": org_id, "site_id": site_id, "date": date,
                "generated_at": datetime.now(timezone.utc).isoformat(), "v": "regenerated"}

    async def fake_active(org_id):
        return list(active)

    tenant = _PulseTenant(stored)
    monkeypatch.setattr(pulse, "_tenant", lambda user: tenant)
    monkeypatch.setattr(pulse, "generate_pulse", fake_generate)
    monkeypatch.setattr(pulse, "active_pulse_project_ids", fake_active)
    fn = pulse.get_today_pulses.__wrapped__        # the handler under strip_pulse_for_non_finance
    out = _run(fn(user={"id": "u", "org_id": "org-A", "role": "Owner"}))
    return out, generated, tenant


def _row(site, minutes_ago, org="org-A"):
    return {"org_id": org, "site_id": site,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "generated_at": _iso(minutes_ago), "v": "stored"}


def test_no_pulse_yet_generates_every_active_project(monkeypatch):
    out, gen, _t = _today(monkeypatch, [], ["P1", "P2"])
    assert sorted(gen) == ["P1", "P2"] and out["total"] == 2


def test_a_project_created_today_gets_its_pulse(monkeypatch):
    """The bug: once any pulse existed today, a new project stayed without one."""
    out, gen, _t = _today(monkeypatch, [_row("P1", 5)], ["P1", "P2"])
    assert gen == ["P2"]
    by = {p["site_id"]: p["v"] for p in out["items"]}
    assert by == {"P1": "stored", "P2": "regenerated"}


def test_a_stale_pulse_is_regenerated_a_fresh_one_is_not(monkeypatch):
    out, gen, _t = _today(monkeypatch, [_row("P1", 45), _row("P2", 2)], ["P1", "P2"])
    assert gen == ["P1"]
    by = {p["site_id"]: p["v"] for p in out["items"]}
    assert by == {"P1": "regenerated", "P2": "stored"}


def test_fresh_pulses_are_returned_without_regeneration(monkeypatch):
    out, gen, _t = _today(monkeypatch, [_row("P1", 1), _row("P2", 29)], ["P1", "P2"])
    assert gen == [] and out["total"] == 2


def test_forbidden_another_tenants_pulse_is_never_read(monkeypatch):
    """Only the caller's org is queried; another org's fresh pulse does not count."""
    out, gen, t = _today(monkeypatch, [_row("P1", 1, org="org-B")], ["P1"])
    assert all(f["org_id"] == "org-A" for f in t.site_pulses.filters)
    assert gen == ["P1"] and out["items"][0]["org_id"] == "org-A"
