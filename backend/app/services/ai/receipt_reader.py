"""
RC90 WP-09 — Claude reads a photo / PDF of a receipt or an invoice (В2, Р76,
Р92, Р196, К7 of MASTER_PLAN_90).

    read_receipt(org_id, file_id, user_id)  -> a READING (draft, never a fact)
    apply_reading_to_intake(org_id, intake_id, reading)
                                            -> the ``ocr_invoice_intake`` draft

Order of things (CLAUDE.md §4, §10):

1. the original is already stored — the reading starts from a ``file_id`` of
   the tenant (``media_files`` + file on disk); there is no other entry;
2. AI available for the firm? (key + model + switch, Р76). If not: an empty
   reading with status ``ai_disabled`` and the manual-entry warning — no call;
3. a PDF with a text layer and a text file are sent as TEXT, ЕГН/IBAN replaced
   (Р92); a photo or a scanned PDF is sent as the image/document itself;
4. the answer is constrained to a JSON schema; every line has its own
   confidence 0..1; free text from the answer is redacted again before it is
   stored;
5. the reading only fills the DRAFT (``detected_data`` + ``ai_reading``). The
   review / approval of ``ocr_invoice_intake`` (WP-07) stays the human step.

Statuses of a reading: ``read`` · ``unreadable`` (the AI could not read it —
"Изпрати така — офисът ще я провери") · ``ai_disabled`` · ``refused`` ·
``failed`` · ``unsupported`` (file type the AI cannot take) · ``missing`` · ``archived`` (FLOW-029: refused before any call).
"""
from __future__ import annotations

import io
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.db import db
from app.services.ai import provider
from app.services.ai.files import OriginalArchived, OriginalNotFound, load_original
from app.services.ai.redact import redact_personal
from app.tenancy.data_access import TenantData

logger = logging.getLogger(__name__)

FEATURE = "receipt_read"
READER_VERSION = "wp09-receipt-v1"

STATUS_READ = "read"
STATUS_UNREADABLE = "unreadable"
STATUS_AI_DISABLED = "ai_disabled"
STATUS_REFUSED = "refused"
STATUS_FAILED = "failed"
STATUS_UNSUPPORTED = "unsupported"
STATUS_MISSING = "missing"
STATUS_ARCHIVED = "archived"

MANUAL_WARNING = "Въведете данните ръчно от документа."
AI_DISABLED_WARNING = "AI не е настроен — данните не са разчетени автоматично."
UNREADABLE_WARNING = "Снимката не се чете — изпрати така, офисът ще я провери."
REFUSED_WARNING = "AI отказа да разчете документа."
FAILED_WARNING = "AI е недостъпен в момента — опитай пак или въведи ръчно."
UNSUPPORTED_WARNING = "Този вид файл не може да се разчете от AI (снимка JPG/PNG/WEBP или PDF)."
MISSING_WARNING = "Оригиналът не е намерен — първо се качва файлът."
ARCHIVED_WARNING = "Файлът е архивиран — AI не го чете."
LOW_CONFIDENCE_WARNING = "Някои редове са разчетени с ниска увереност — провери ги."

#: Below this a line is marked for checking.
LOW_CONFIDENCE = 0.6
#: API limits: 5 MB per image, 32 MB per request.
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 30 * 1024 * 1024
IMAGE_MAX_SIDE = 2000

KINDS = ("goods", "fuel", "vehicle", "company_asset", "other")
DOCUMENT_TYPES = ("invoice", "cash_receipt", "proforma", "credit_note", "other")
CURRENCIES = ("EUR", "BGN")


def _nullable(t: str) -> Dict[str, Any]:
    return {"anyOf": [{"type": t}, {"type": "null"}]}


LINE_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "quantity": _nullable("number"),
        "unit": _nullable("string"),
        "unit_price": _nullable("number"),
        "total": _nullable("number"),
        "vat_rate": _nullable("number"),
        "kind": {"type": "string", "enum": list(KINDS)},
        "confidence": {"type": "number"},
    },
    "required": ["description", "quantity", "unit", "unit_price", "total", "vat_rate",
                 "kind", "confidence"],
    "additionalProperties": False,
}

READING_SCHEMA = {
    "type": "object",
    "properties": {
        "readable": {"type": "boolean"},
        "document_type": {"type": "string", "enum": list(DOCUMENT_TYPES)},
        "suggested_kind": {"type": "string", "enum": list(KINDS)},
        "supplier_name": _nullable("string"),
        "supplier_eik": _nullable("string"),
        "invoice_number": _nullable("string"),
        "invoice_date": _nullable("string"),
        "currency": {"anyOf": [{"type": "string", "enum": list(CURRENCIES)}, {"type": "null"}]},
        "subtotal_amount": _nullable("number"),
        "vat_amount": _nullable("number"),
        "total_amount": _nullable("number"),
        "confidence": {"type": "number"},
        "lines": {"type": "array", "items": LINE_SCHEMA},
        "notes": _nullable("string"),
    },
    "required": ["readable", "document_type", "suggested_kind", "supplier_name", "supplier_eik",
                 "invoice_number", "invoice_date", "currency", "subtotal_amount", "vat_amount",
                 "total_amount", "confidence", "lines", "notes"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """Ти четеш български касови бележки и фактури за строителна фирма.
Връщаш САМО това, което се вижда в документа. Не измисляй суми, количества, номера или дати.
Ако нещо не се чете — null. Ако документът изобщо не се чете — readable=false и празен списък lines.

Правила:
- lines: всеки ред от документа поотделно (описание, количество, мярка, единична цена, сума, ДДС %).
- confidence на всеки ред и на целия документ: от 0 до 1 — колко си сигурен, че си прочел правилно.
- kind на реда и suggested_kind на документа: goods (материали/стока), fuel (гориво),
  vehicle (за колата: ремонт, части, масло, гуми, винетка, измиване), company_asset (инструмент или машина), other.
- document_type: invoice (фактура), cash_receipt (касов бон), proforma, credit_note, other.
- currency: EUR или BGN само ако е изписана в документа; иначе null.
- invoice_date във формат ГГГГ-ММ-ДД.
- supplier_eik: ЕИК/БУЛСТАТ на продавача, ако се вижда.
- Не преписвай ЕГН, IBAN, телефони или адреси на физически лица — нито в описанията, нито в notes."""

USER_TEXT_IMAGE = "Разчети документа от приложения файл и върни JSON по схемата."
USER_TEXT_FROM_TEXT = "Разчети документа по текста му по-долу и върни JSON по схемата.\n\n--- ТЕКСТ ---\n"


# ── helpers ────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _num(v) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _conf(v) -> float:
    f = _num(v)
    if f is None:
        return 0.0
    if f > 1.0 and f <= 100.0:      # a model answering in percent
        f = f / 100.0
    return round(min(max(f, 0.0), 1.0), 3)


def _text(v, limit: int = 300) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s[:limit] or None


def _empty_reading(status: str, warnings: List[str], *, file_id: Optional[str] = None,
                   sha256: Optional[str] = None, model: Optional[str] = None,
                   method: Optional[str] = None) -> Dict[str, Any]:
    return {
        "status": status, "readable": False, "file_id": file_id, "source_sha256": sha256,
        "input_method": method, "document_type": None, "suggested_kind": None,
        "supplier_name": None, "supplier_eik": None, "invoice_number": None,
        "invoice_date": None, "currency": None, "subtotal_amount": None, "vat_amount": None,
        "total_amount": None, "confidence": 0.0, "lines": [], "notes": None,
        "warnings": warnings, "model_and_version": provider.model_and_version(model) if model else None,
        "reader_version": READER_VERSION, "read_at": _now(),
    }


def normalize_answer(data: Dict[str, Any]) -> Dict[str, Any]:
    """The model's JSON -> the stored reading fields (types checked, free text redacted)."""
    lines = []
    for raw in data.get("lines") or []:
        if not isinstance(raw, dict):
            continue
        desc = redact_personal(_text(raw.get("description")) or "")
        kind = raw.get("kind") if raw.get("kind") in KINDS else "other"
        line = {
            "description": desc, "quantity": _num(raw.get("quantity")),
            "unit": _text(raw.get("unit"), 20), "unit_price": _num(raw.get("unit_price")),
            "total": _num(raw.get("total")), "vat_rate": _num(raw.get("vat_rate")),
            "kind": kind, "confidence": _conf(raw.get("confidence")),
        }
        line["needs_check"] = line["confidence"] < LOW_CONFIDENCE
        if line["description"] or line["total"] is not None:
            lines.append(line)
    cur = data.get("currency")
    return {
        "readable": data.get("readable") is True,
        "document_type": data.get("document_type") if data.get("document_type") in DOCUMENT_TYPES else "other",
        "suggested_kind": data.get("suggested_kind") if data.get("suggested_kind") in KINDS else None,
        "supplier_name": redact_personal(_text(data.get("supplier_name"), 200) or "") or None,
        "supplier_eik": _text(data.get("supplier_eik"), 20),
        "invoice_number": _text(data.get("invoice_number"), 50),
        "invoice_date": _text(data.get("invoice_date"), 20),
        "currency": cur if cur in CURRENCIES else None,
        "subtotal_amount": _num(data.get("subtotal_amount")),
        "vat_amount": _num(data.get("vat_amount")),
        "total_amount": _num(data.get("total_amount")),
        "confidence": _conf(data.get("confidence")),
        "lines": lines,
        "notes": redact_personal(_text(data.get("notes"), 500) or "") or None,
    }


def _shrink_image(content: bytes) -> Optional[bytes]:
    """A JPEG no larger than the API limit, or None when it cannot be made."""
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(content))
        img = img.convert("RGB")
        img.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
        for quality in (85, 70, 55):
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=quality)
            data = out.getvalue()
            if len(data) <= MAX_IMAGE_BYTES:
                return data
    except Exception as exc:                      # noqa: BLE001 — any undecodable image
        logger.info("receipt image could not be shrunk: %s", type(exc).__name__)
    return None


def build_input(content: bytes) -> Dict[str, Any]:
    """What is sent for this file: ``{"method", "blocks", "text"}`` or ``{"method": "unsupported"}``.

    Text first (Р92 can only be enforced on text): a PDF with a text layer or a
    text file goes as redacted text; a photo or a scanned PDF as itself."""
    from app.services.ocr_invoice import _is_image, _is_pdf, extract_text_from_bytes
    if _is_pdf(content):
        extracted = extract_text_from_bytes(content)
        if extracted.get("method") == "pdf_text" and extracted.get("raw_text"):
            return {"method": "pdf_text", "blocks": [],
                    "text": USER_TEXT_FROM_TEXT + extracted["raw_text"][:60000]}
        if len(content) > MAX_PDF_BYTES:
            return {"method": "unsupported"}
        return {"method": "pdf_document", "blocks": [provider.pdf_block_from_bytes(content)],
                "text": USER_TEXT_IMAGE}
    if _is_image(content):
        mt = provider.sniff_image_type(content[:16])
        if mt in provider.SUPPORTED_IMAGE_TYPES and len(content) <= MAX_IMAGE_BYTES:
            return {"method": "image", "blocks": [provider.image_block_from_bytes(content, mt)],
                    "text": USER_TEXT_IMAGE}
        small = _shrink_image(content)
        if small is None:
            return {"method": "unsupported"}
        return {"method": "image_resized", "blocks": [provider.image_block_from_bytes(small, "image/jpeg")],
                "text": USER_TEXT_IMAGE}
    extracted = extract_text_from_bytes(content)
    if extracted.get("method", "").startswith("text_") and extracted.get("raw_text"):
        return {"method": "text", "blocks": [], "text": USER_TEXT_FROM_TEXT + extracted["raw_text"][:60000]}
    return {"method": "unsupported"}


# ── the reading ────────────────────────────────────────────────────

async def read_receipt(org_id: str, file_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """Read one stored original. Never raises for an expected outcome: the
    status of the returned reading says what happened."""
    try:
        original = await load_original(org_id, file_id)
    except OriginalArchived:
        return _empty_reading(STATUS_ARCHIVED, [ARCHIVED_WARNING, MANUAL_WARNING], file_id=file_id)
    except OriginalNotFound:
        return _empty_reading(STATUS_MISSING, [MISSING_WARNING, MANUAL_WARNING], file_id=file_id)
    sha = original["sha256"]
    try:
        cfg = await provider.require_ai(org_id)
    except provider.AINotConfigured:
        return _empty_reading(STATUS_AI_DISABLED, [AI_DISABLED_WARNING, MANUAL_WARNING],
                              file_id=file_id, sha256=sha)
    payload = build_input(original["content"])
    if payload["method"] == "unsupported":
        return _empty_reading(STATUS_UNSUPPORTED, [UNSUPPORTED_WARNING, MANUAL_WARNING],
                              file_id=file_id, sha256=sha, model=cfg["model"])
    try:
        answer = await provider.complete(
            org_id, user_id=user_id, feature=FEATURE, system=SYSTEM_PROMPT,
            text=payload["text"], blocks=payload["blocks"], json_schema=READING_SCHEMA,
            file_id=file_id)
        data = normalize_answer(provider.parse_json_object(answer))
    except provider.AINotConfigured:
        return _empty_reading(STATUS_AI_DISABLED, [AI_DISABLED_WARNING, MANUAL_WARNING],
                              file_id=file_id, sha256=sha)
    except provider.AIRefused:
        return _empty_reading(STATUS_REFUSED, [REFUSED_WARNING, MANUAL_WARNING], file_id=file_id,
                              sha256=sha, model=cfg["model"], method=payload["method"])
    except (provider.AIProviderError, ValueError):
        return _empty_reading(STATUS_FAILED, [FAILED_WARNING, MANUAL_WARNING], file_id=file_id,
                              sha256=sha, model=cfg["model"], method=payload["method"])

    readable = data["readable"] and (bool(data["lines"]) or data["total_amount"] is not None)
    warnings: List[str] = []
    if not readable:
        warnings += [UNREADABLE_WARNING, MANUAL_WARNING]
    elif any(l["needs_check"] for l in data["lines"]) or data["confidence"] < LOW_CONFIDENCE:
        warnings.append(LOW_CONFIDENCE_WARNING)
    reading = _empty_reading(STATUS_READ if readable else STATUS_UNREADABLE, warnings,
                             file_id=file_id, sha256=sha, model=cfg["model"], method=payload["method"])
    reading.update(data)
    reading["readable"] = readable
    if not readable:
        reading["confidence"] = 0.0
    return reading


# ── into the draft ─────────────────────────────────────────────────

_DOC_FIELDS = ("supplier_name", "invoice_number", "invoice_date", "currency",
               "total_amount", "vat_amount", "subtotal_amount")
FINAL_STATUSES = ("approved", "rejected")


class IntakeNotFound(LookupError):
    pass


class IntakeFinalized(RuntimeError):
    pass


async def apply_reading_to_intake(org_id: str, intake_id: str, reading: Dict[str, Any]) -> Dict[str, Any]:
    """Write a reading into the tenant's ``ocr_invoice_intake`` DRAFT and return it.

    New fields on ``ocr_invoice_intake``: ``ai_reading`` (the whole reading),
    ``ai_status``. On a ``read``: ``detected_data`` gets the AI values (over
    the rule-based ones when the AI is at least as confident, otherwise only
    into empty fields) and ``detected_data.items`` = the lines with their
    confidence; ``confidence_score`` = the higher of the two. ``reviewed_data``
    and the review / approval are never touched."""
    from app.services.ocr_invoice import CURRENCY_MISSING_WARNING
    tenant = TenantData.for_resolved_org(db, org_id)
    doc = await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": org_id}, {"_id": 0})
    if not doc:
        raise IntakeNotFound(intake_id)
    if doc.get("status") in FINAL_STATUSES:
        raise IntakeFinalized(doc.get("status"))

    detected = dict(doc.get("detected_data") or {})
    warnings = [w for w in (doc.get("warnings") or []) if isinstance(w, str)]
    sets: Dict[str, Any] = {"ai_reading": reading, "ai_status": reading["status"], "updated_at": _now()}
    if reading["status"] == STATUS_READ:
        old_conf = _num(doc.get("confidence_score")) or 0.0
        ai_wins = reading["confidence"] >= old_conf
        for f in _DOC_FIELDS:
            val = reading.get(f)
            if val is None:
                continue
            if ai_wins or detected.get(f) in (None, "", []):
                detected[f] = val
        detected["items"] = [dict(l) for l in reading["lines"]]
        detected["supplier_eik"] = detected.get("supplier_eik") or reading.get("supplier_eik")
        detected["extraction_method"] = "ai_%s" % (reading.get("input_method") or "unknown")
        sets["detected_data"] = detected
        sets["confidence_score"] = max(old_conf, reading["confidence"])
        if doc.get("status") == "uploaded":
            sets["status"] = "processed"
        if detected.get("currency"):
            warnings = [w for w in warnings if w != CURRENCY_MISSING_WARNING]
    for w in reading.get("warnings") or []:
        if w not in warnings:
            warnings.append(w)
    sets["warnings"] = warnings
    await tenant.ocr_invoice_intake.update_one({"id": intake_id, "org_id": org_id}, {"$set": sets})
    return await tenant.ocr_invoice_intake.find_one({"id": intake_id, "org_id": org_id}, {"_id": 0})

