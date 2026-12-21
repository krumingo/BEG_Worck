"""
Service - OCR Invoice extraction (v1 rule-based).
Extracts structured fields from raw text using pattern matching.
"""
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from app.db import db
from app.tenancy.data_access import TenantData


# ── Text extraction ─────────────────────────────────────────────────
#
# Р169 / Етап А №7 (FLOW-020, FLOW-038 §8, D-12): before this, every file was
# decoded as UTF-8 / cp1251 text, so a PDF or a photo became mojibake that the
# regexes below parsed into wrong fields with confidence 0.5 and no warning.
# Now:
#   * a PDF with a text layer -> its text through pdfplumber;
#   * a PDF without a text layer (a scan) or a photo -> NO text, empty fields,
#     confidence 0 and the manual-entry warning (D-12: manual entry always works);
#   * a real text file -> UTF-8, else cp1251 (Windows Bulgarian), as before;
#   * any other binary -> nothing read, confidence 0, manual entry.
# Nothing here is an official record: every result is a draft for human review.

MANUAL_ENTRY_WARNING = "Ръчно въвеждане: данните не са разчетени автоматично — въведете ги от документа."
SCAN_PDF_WARNING = "PDF без текстов слой (сканиран документ) — автоматично разчитане няма."
IMAGE_WARNING = "Снимка — автоматично разчитане на снимки още няма."
BINARY_WARNING = "Файлът не е текст, PDF или снимка — не може да бъде прочетен."

# Extraction confidence per method (how sure we are the TEXT is the document's text;
# the field parsing below is rule-based and always goes to human review).
CONFIDENCE_PDF_TEXT = 0.6
CONFIDENCE_UTF8_TEXT = 0.6
CONFIDENCE_CP1251_TEXT = 0.5
PDF_MAX_PAGES = 20

_IMAGE_MAGIC = (
    b"\xff\xd8\xff",            # JPEG
    b"\x89PNG\r\n\x1a\n",       # PNG
    b"GIF87a", b"GIF89a",       # GIF
    b"BM",                      # BMP
    b"II*\x00", b"MM\x00*",     # TIFF
)


def _is_image(content: bytes) -> bool:
    if content.startswith(_IMAGE_MAGIC):
        return True
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return True
    # HEIC / HEIF / AVIF (iPhone photos): ISO BMFF box "ftyp" + an image brand.
    return content[4:8] == b"ftyp" and content[8:12] in (
        b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif")


def _is_pdf(content: bytes) -> bool:
    # The header may follow a few junk bytes (the PDF spec allows it within 1024).
    return b"%PDF-" in content[:1024]


def _looks_like_text(content: bytes) -> bool:
    """A text file has no NUL bytes and few control characters."""
    if not content:
        return False
    sample = content[:4096]
    if b"\x00" in sample:
        return False
    control = sum(1 for b in sample if b < 32 and b not in (9, 10, 12, 13))
    return control <= len(sample) * 0.02


def _pdf_text(content: bytes) -> str:
    """The text layer of a PDF (first PDF_MAX_PAGES pages), '' when it has none."""
    import io
    import pdfplumber
    parts = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page in pdf.pages[:PDF_MAX_PAGES]:
            parts.append(page.extract_text() or "")
    return "\n".join(parts).strip()


def extract_text_from_bytes(content: bytes) -> dict:
    """Raw text of an uploaded document, with the method, the confidence and warnings.

    Pure (no database): the result is a draft for human review, never a fact."""
    warnings = []
    if _is_pdf(content):
        try:
            text = _pdf_text(content)
        except Exception as e:                                 # noqa: BLE001 — a broken PDF
            warnings.append(f"PDF не може да бъде отворен: {str(e)[:100]}")
            text = ""
        if text:
            return {"raw_text": text, "confidence": CONFIDENCE_PDF_TEXT,
                    "method": "pdf_text", "warnings": warnings}
        if not warnings:
            warnings.append(SCAN_PDF_WARNING)
        return {"raw_text": "", "confidence": 0.0, "method": "pdf_no_text",
                "warnings": warnings + [MANUAL_ENTRY_WARNING]}
    if _is_image(content):
        return {"raw_text": "", "confidence": 0.0, "method": "image",
                "warnings": [IMAGE_WARNING, MANUAL_ENTRY_WARNING]}
    if _looks_like_text(content):
        try:
            text = content.decode("utf-8")
            if text.startswith("﻿"):
                text = text[1:]
            confidence, method = CONFIDENCE_UTF8_TEXT, "text_utf8"
        except UnicodeDecodeError:
            text = content.decode("cp1251", errors="replace")
            confidence, method = CONFIDENCE_CP1251_TEXT, "text_cp1251"
        if text.strip():
            return {"raw_text": text, "confidence": confidence, "method": method,
                    "warnings": []}
    return {"raw_text": "", "confidence": 0.0, "method": "unreadable",
            "warnings": [BINARY_WARNING if content else "Файлът е празен.",
                         MANUAL_ENTRY_WARNING]}


async def extract_invoice_text(tenant: TenantData, media_id: str = None,
                               file_path: str = None) -> dict:
    """Extract raw text from an uploaded file (see ``extract_text_from_bytes``).

    W0-03E-A2C: the media row is resolved in the caller's tenant, so a media id
    that belongs to another tenant resolves to nothing instead of handing this
    tenant another tenant's uploaded document.
    """
    target_path = None
    if file_path:
        target_path = file_path
    elif media_id:
        media = await tenant.media_files.get(media_id, {"_id": 0, "stored_filename": 1})
        if media:
            # BOT6-04: the register's own folder (MEDIA_UPLOAD_DIR / the same default)
            from app.services.media.storage import upload_dir
            target_path = f"{upload_dir().as_posix()}/{media['stored_filename']}"

    if not (target_path and Path(target_path).exists()):
        return {"raw_text": "", "confidence": 0.0, "method": "missing",
                "warnings": ["Файлът не е намерен", MANUAL_ENTRY_WARNING]}
    try:
        content = Path(target_path).read_bytes()
    except Exception as e:                                     # noqa: BLE001
        return {"raw_text": "", "confidence": 0.0, "method": "unreadable",
                "warnings": [f"Грешка при четене: {str(e)[:100]}", MANUAL_ENTRY_WARNING]}
    return extract_text_from_bytes(content)


# ── Field parsing from raw text ─────────────────────────────────────

def parse_invoice_fields(raw_text: str) -> dict:
    """Parse structured fields from raw invoice text using regex patterns."""
    text = raw_text or ""
    fields = {
        "supplier_name": None, "invoice_number": None, "invoice_date": None,
        "due_date": None, "currency": None, "total_amount": None,
        "vat_amount": None, "subtotal_amount": None, "items": [],
    }

    # Invoice number patterns
    for pattern in [
        r"(?:фактура|invoice|факт\.?)\s*(?:№|#|No\.?|номер)\s*[:.]?\s*([A-Z0-9/-]+\d+)",
        r"(?:№|#)\s*([A-Z0-9/-]+\d{4,})",
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            fields["invoice_number"] = m.group(1).strip()
            break

    # Date patterns (DD.MM.YYYY or DD/MM/YYYY)
    dates = re.findall(r"(\d{1,2}[./]\d{1,2}[./]\d{2,4})", text)
    if dates:
        fields["invoice_date"] = dates[0]
        if len(dates) > 1:
            fields["due_date"] = dates[-1]

    # Amount patterns
    for pattern in [
        r"(?:общо|total|сума|amount|всичко)\s*[:.]?\s*(\d[\d\s.,]+)\s*(?:лв|bgn|eur|€)?",
        r"(\d[\d\s.,]+)\s*(?:лв|bgn)\s*(?:с\s*ддс|incl)",
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            val = m.group(1).replace(" ", "").replace(",", ".")
            try:
                fields["total_amount"] = float(val)
            except ValueError:
                pass
            break

    # VAT
    m = re.search(r"(?:ддс|vat|дд[сc])\s*[:.]?\s*(\d[\d\s.,]+)", text, re.IGNORECASE)
    if m:
        val = m.group(1).replace(" ", "").replace(",", ".")
        try:
            fields["vat_amount"] = float(val)
        except ValueError:
            pass

    # Subtotal
    m = re.search(r"(?:без\s*ддс|subtotal|данъчна\s*основа)\s*[:.]?\s*(\d[\d\s.,]+)", text, re.IGNORECASE)
    if m:
        val = m.group(1).replace(" ", "").replace(",", ".")
        try:
            fields["subtotal_amount"] = float(val)
        except ValueError:
            pass

    # Supplier name (first line that looks like a company name)
    for line in text.split("\n")[:10]:
        line = line.strip()
        if len(line) > 5 and any(k in line.upper() for k in ["ЕООД", "ООД", "ЕТ", "АД", "LTD", "SRL", "GMBH"]):
            fields["supplier_name"] = line[:100]
            break

    # Currency (FIX-SEC-06, CLAUDE §10): only what the text shows; never a default.
    fields["currency"] = detect_currency(text)

    return fields


# FIX-SEC-06: currencies an OCR intake can be confirmed in (the review screen offers these).
OCR_CURRENCIES = ("BGN", "EUR")
CURRENCY_MISSING_WARNING = "Валутата не е разпозната във фактурата — изберете я при прегледа."
_BGN_MARK = re.compile(r"(?<![a-zа-я])(?:лв|лева|bgn)(?![a-zа-я])", re.IGNORECASE)


def detect_currency(text: str) -> "str | None":
    """The currency the invoice text shows, or None when it shows none (or both).

    EUR is detected as before ("eur" / "€"); BGN only from "лв" / "лева" / "BGN" in the text
    (before FIX-SEC-06 BGN was the silent default). A text that shows both (dual display) is
    ambiguous: the first amount could be either, so a human picks the currency at review.
    """
    low = (text or "").lower()
    eur = "eur" in low or "€" in low
    bgn = bool(_BGN_MARK.search(low))
    if eur and bgn:
        return None
    if eur:
        return "EUR"
    if bgn:
        return "BGN"
    return None


# ── Intake management ────────────────────────────────────────────────

async def create_ocr_intake(org_id: str, media_id: str, created_by: str,
                             project_id: str = None, supplier_id: str = None,
                             source_type: str = "upload", file_name: str = "") -> dict:
    """Create intake record and run extraction."""
    tenant = TenantData.for_resolved_org(db, org_id)
    now = datetime.now(timezone.utc).isoformat()

    # Extract text (the media row is read in THIS tenant — W0-03E-A2C).
    extraction = await extract_invoice_text(tenant, media_id=media_id)
    raw_text = extraction["raw_text"]
    confidence = extraction["confidence"]
    warnings = list(extraction["warnings"])

    # Parse fields — only from real text: no text -> every field stays empty (D-12).
    detected = parse_invoice_fields(raw_text)
    detected["raw_text"] = raw_text[:5000]
    detected["extraction_method"] = extraction.get("method")
    if not detected.get("currency"):
        # FIX-SEC-06: no currency (or both) in the text -> left empty for the human review.
        warnings.append(CURRENCY_MISSING_WARNING)

    doc = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "project_id": project_id,
        "supplier_id": supplier_id,
        "media_id": media_id,
        "source_type": source_type,
        "status": "processed" if confidence > 0 else "uploaded",
        "file_name": file_name,
        "detected_data": detected,
        "reviewed_data": None,
        "confidence_score": confidence,
        "warnings": warnings,
        "reviewed_by": None,
        "reviewed_at": None,
        "approved_by": None,
        "approved_at": None,
        "linked_expense_id": None,
        "linked_supplier_invoice_id": None,
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
    }
    await tenant.ocr_invoice_intake.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}
