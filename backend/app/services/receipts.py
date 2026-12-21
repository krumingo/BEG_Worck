"""
RC90 WP-07 — бонове и фактури от снимка (Р59, Р123, Р194, Р196, Р197, Р198; В5, В8, В11).

The flow (no new collection, no ``pending_expenses``):

  📷 photo / manual entry
    → a DRAFT in ``ocr_invoice_intake`` (``flow = "receipt"``): kind (📦 стока / ⛽ гориво /
      🚐 кола + subkind), document type (фактура / касов бон), buyer, „Платих с“
      (💵 служебни / 👛 мои / 💳 карта / 🏦 по банка), lines with their destinations
      (one or more projects, 🏢 фирма — имущество, 🚐 колата), „нечетлив“;
    → „Изпрати“ → a Draft supplier invoice in ``invoices`` + its ``invoice_lines``
      (``allocations[]`` per line, Р196(3)/Р197(4)) — a Draft is NOT official (Р99), so
      nothing is cost yet; the project technician checks every line
      (``invoice_line_site_checks``: ✓ / ⚠ част / ✗ не е за обекта; ✓ сам — bought by
      the technician himself, В5; ✓ офис — no technician / company property / the car);
    → the office „✓ Одобри всичко“ (locked while a line is ⏳ / ⚠ / ✗ — Р196(4)):
      the invoice becomes official (Sent → cost by project ONCE, Р123/Р99) and is paid
      by the Payment Core according to „Платих с“:
        💵 служебни → from the holder's accountable account (Р194);
        👛 мои      → from the same personal account — its balance goes below 0 =
                      the company owes the person, paid back from the cash desk („Изплати“,
                      Р123; ``app.services.accountable``);
        💳 карта    → from the chosen company account; no Р118 request at any amount (the
                      money has left) — the office approver ≠ the buyer is the second person;
        🏦 по банка → stays an open supplier invoice, paid later as any other.
  Р198: a receipt sent by the Owner (Крум) is cost at once — approved in the same step.
  Unreadable photo: „Изпрати така — Крум ще провери“ → sent without lines; the office
  enters the lines (keyboard) and only then it can be approved (Р194(2), Р198).

The document of record is the supplier invoice and its lines; the intake keeps the
photo, the draft and the decision trail. Every write: permission, tenant, validation,
Idempotency-Key, AuditEvent (CLAUDE.md §14).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from app.services.ai_proposal import BGN_PER_EUR     # the one fixed official rate (1,95583)

FLOW = "receipt"

#: BOT3-07 (FLOW-006): the ledger, the project cost and the accountable accounts are in EUR.
#: A receipt in BGN is kept as written (``currency``, ``lines``, ``totals``) and counted in
#: EUR: ``totals_eur``, the invoice, its lines and the payment.
LEDGER_CURRENCY = "EUR"

STATUS_DRAFT = "draft"
STATUS_SUBMITTED = "submitted"
STATUS_RETURNED = "returned"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
OPEN_STATUSES = (STATUS_DRAFT, STATUS_SUBMITTED, STATUS_RETURNED)

DOC_GOODS, DOC_FUEL, DOC_VEHICLE = "goods", "fuel", "vehicle"
DOC_KINDS = (DOC_GOODS, DOC_FUEL, DOC_VEHICLE)
DOC_SUBKINDS = {DOC_GOODS: ("purchase", "request"), DOC_FUEL: ("fuel",),
                DOC_VEHICLE: ("repair", "consumables", "oil", "other")}

DOCUMENT_INVOICE, DOCUMENT_CASH_RECEIPT = "invoice", "cash_receipt"
DOCUMENT_TYPES = (DOCUMENT_INVOICE, DOCUMENT_CASH_RECEIPT)

PAID_ACCOUNTABLE, PAID_OWN, PAID_CARD, PAID_BANK = "accountable", "own", "card", "bank"
PAID_WITH = (PAID_ACCOUNTABLE, PAID_OWN, PAID_CARD, PAID_BANK)
#: Р198 „работникът вижда само 💵/👛“
WORKER_PAID_WITH = (PAID_ACCOUNTABLE, PAID_OWN)
#: paid from the person's accountable account at approval
PERSONAL_PAID_WITH = (PAID_ACCOUNTABLE, PAID_OWN)

LINE_MATERIAL, LINE_CONSUMABLE, LINE_TOOL, LINE_MACHINE = "material", "consumable", "tool", "machine"
LINE_KINDS = (LINE_MATERIAL, LINE_CONSUMABLE, LINE_TOOL, LINE_MACHINE)
#: Р197(3): instrument / machine are company property, never project cost
ASSET_LINE_KINDS = (LINE_TOOL, LINE_MACHINE)

DEST_TYPES = ("project", "company_asset", "vehicle")

FINANCE_ROLES = ("Owner", "Admin", "Accountant")
TECHNICIAN_ROLES = ("SiteManager", "Technician")

#: Р59 + Р202 („Без граница“): a shop / fuel cash receipt without a counterparty is taken
#: at ANY amount; a payment to a firm or a person needs a counterparty. The firm MAY set a
#: cap (``organizations.small_receipt_limit_eur``, a positive number); not set = no cap.
SMALL_RECEIPT_LIMIT_DEFAULT = None
SMALL_RECEIPT_SETTING = "small_receipt_limit_eur"

RULE = "RC90_WP07_R194_R196_R198"
EPS = 0.0001


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message,
                                                     **extra})


def refuse_viewer(user: dict) -> None:
    """BOT3-01 (FLOW-002): the Viewer only reads — no receipt is made, changed or sent."""
    if user.get("role") == "Viewer":
        raise refuse(403, "RECEIPT_READ_ONLY", "Ролята „Наблюдател“ само чете — не въвежда бонове")


def is_finance(user: dict) -> bool:
    return user.get("role") in FINANCE_ROLES


# ═══════════════════════════════════════════════════════════════════ validation

def _num(value: Any, *, field: str, minimum: float = 0.0, strict_positive: bool = False,
         required: bool = True) -> Optional[float]:
    if value is None or value == "":
        if required:
            raise refuse(422, "FIELD_REQUIRED", "Липсва стойност", field=field)
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise refuse(422, "NUMBER_REQUIRED", "Стойността трябва да е число", field=field)
    import math
    v = float(value)
    if not math.isfinite(v) or v < minimum or (strict_positive and v <= 0) or v > 1e9:
        raise refuse(422, "NUMBER_OUT_OF_RANGE", "Стойността е извън допустимото", field=field)
    return v


def _text(value: Any, *, field: str, max_len: int = 300) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise refuse(422, "TEXT_REQUIRED", "Стойността трябва да е текст", field=field)
    v = value.strip()
    if len(v) > max_len:
        raise refuse(422, "TEXT_TOO_LONG", "Текстът е твърде дълъг", field=field)
    return v or None


def _date(value: Any, *, field: str) -> Optional[str]:
    v = _text(value, field=field, max_len=10)
    if v is None:
        return None
    try:
        datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        raise refuse(422, "DATE_INVALID", "Датата е във формат ГГГГ-ММ-ДД", field=field)
    return v


def _norm_allocations(raw: Any, *, line_qty: float, field: str) -> List[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise refuse(422, "ALLOCATIONS_LIST", "Разпределението е списък", field=field)
    out = []
    for i, a in enumerate(raw):
        if not isinstance(a, dict):
            raise refuse(422, "ALLOCATION_INVALID", "Невалидно разпределение", field=field)
        typ = a.get("type")
        if typ not in DEST_TYPES:
            raise refuse(422, "ALLOCATION_TYPE", "Обект, фирма — имущество или кола",
                         field="%s[%d].type" % (field, i))
        ref = _text(a.get("ref_id") or a.get("refId"), field="%s[%d].ref_id" % (field, i), max_len=100)
        if not ref:
            raise refuse(422, "ALLOCATION_REF", "Изберете къде отива редът",
                         field="%s[%d].ref_id" % (field, i))
        qty = _num(a.get("qty"), field="%s[%d].qty" % (field, i), strict_positive=True,
                   required=False)
        if qty is None:
            if len(raw) != 1:
                raise refuse(422, "ALLOCATION_QTY", "При делене посочете количество за всеки обект",
                             field="%s[%d].qty" % (field, i))
            qty = line_qty
        out.append({"type": typ, "ref_id": ref, "qty": round(qty, 6), "note": None})
    return out


def split_equally(qty: float, refs: List[str], dest_type: str = "project") -> List[dict]:
    """Р194(3) „поравно“ — the quantity split between destinations; the remainder of the
    rounding stays on the last one, so Σ = qty exactly (Р198 „стотинките се пазят“)."""
    n = len(refs)
    if not n:
        return []
    part = round(qty / n, 6)
    out = [{"type": dest_type, "ref_id": r, "qty": part, "note": None} for r in refs]
    out[-1]["qty"] = round(qty - part * (n - 1), 6)
    return out


def normalize_line(raw: Any, index: int, *, existing: Optional[dict], office: bool,
                   buyer_id: str, header_project: Optional[str],
                   vehicle_id: Optional[str], doc_kind: str) -> dict:
    """One draft line. A field user does not choose the line kind (Р197(2)); a tool /
    machine line is company property and locked for him (Р197(3))."""
    field = "lines[%d]" % index
    if not isinstance(raw, dict):
        raise refuse(422, "LINE_INVALID", "Невалиден ред", field=field)
    description = _text(raw.get("description"), field=field + ".description")
    qty = _num(raw.get("qty", 1), field=field + ".qty", strict_positive=True)
    unit_price = _num(raw.get("unit_price"), field=field + ".unit_price", required=False)
    vat = _num(raw.get("vat_percent", 20), field=field + ".vat_percent")
    if vat is not None and vat > 100:
        raise refuse(422, "VAT_INVALID", "ДДС е между 0 и 100 %", field=field + ".vat_percent")
    kind = (existing or {}).get("line_kind") or LINE_MATERIAL
    if office and raw.get("line_kind") is not None:
        if raw.get("line_kind") not in LINE_KINDS:
            raise refuse(422, "LINE_KIND", "Материал, консуматив, инструмент или машина",
                         field=field + ".line_kind")
        kind = raw["line_kind"]
    elif not office and raw.get("line_kind") is not None and raw.get("line_kind") != kind:
        raise refuse(403, "LINE_KIND_OFFICE_ONLY", "Видът на реда се поправя от офиса (Р197)",
                     field=field + ".line_kind")
    line_id = (existing or {}).get("id") or raw.get("id") or str(uuid.uuid4())
    allocs = _norm_allocations(raw.get("allocations"), line_qty=qty, field=field + ".allocations")
    if not allocs and raw.get("split_projects"):
        refs = raw.get("split_projects")
        if not isinstance(refs, list) or not all(isinstance(r, str) and r for r in refs):
            raise refuse(422, "SPLIT_PROJECTS", "Списък с обекти", field=field + ".split_projects")
        allocs = split_equally(qty, refs)
    holder = None
    if kind in ASSET_LINE_KINDS:
        # Р197(3): 🏢 Фирма — имущество, never project cost; locked for a field user. The
        # holder (Р194(4)) is the buyer unless the office names another person. The tool
        # card itself and the person's responsibility are WP-11 (FLOW-011 „Прието“).
        allocs = [{"type": "company_asset", "ref_id": "company", "qty": qty, "note": None}]
        holder = (existing or {}).get("holder_user_id") or buyer_id
        if office and raw.get("holder_user_id") is not None:
            holder = _text(raw.get("holder_user_id"), field=field + ".holder_user_id", max_len=100)
    if not allocs:
        if doc_kind in (DOC_FUEL, DOC_VEHICLE) and vehicle_id:
            allocs = [{"type": "vehicle", "ref_id": vehicle_id, "qty": qty, "note": None}]
        elif header_project:
            allocs = [{"type": "project", "ref_id": header_project, "qty": qty, "note": None}]
    total = sum(a["qty"] for a in allocs)
    if allocs and total > qty + EPS:
        raise refuse(422, "ALLOCATION_OVER", "Разпределено е повече от количеството",
                     field=field + ".allocations")
    request_id = _text(raw.get("request_id"), field=field + ".request_id", max_len=100)
    return {"id": line_id, "description": description, "unit": _text(raw.get("unit"), field=field + ".unit", max_len=20),
            "qty": qty, "unit_price": unit_price, "vat_percent": vat, "line_kind": kind,
            "allocations": allocs, "request_id": request_id, "holder_user_id": holder,
            "confidence": (existing or {}).get("confidence", raw.get("confidence"))
            if isinstance(raw.get("confidence", (existing or {}).get("confidence")), (int, float))
            else None}


def line_totals(line: dict) -> dict:
    qty = float(line.get("qty") or 0)
    price = float(line.get("unit_price") or 0)
    vat = float(line.get("vat_percent") or 0)
    ex = round(qty * price, 2)
    vat_amount = round(ex * vat / 100, 2)
    return {"ex": ex, "vat": vat_amount, "inc": round(ex + vat_amount, 2)}


def draft_totals(lines: List[dict]) -> dict:
    ex = round(sum(line_totals(l)["ex"] for l in lines), 2)
    inc = round(sum(line_totals(l)["inc"] for l in lines), 2)
    # Р198: ДДС = общо − нето
    return {"subtotal": ex, "vat_amount": round(inc - ex, 2), "total": inc}


def euro_lines(lines: List[dict], currency: Optional[str]) -> List[dict]:
    """The lines with their prices in EUR (BOT3-07). BGN: each price / 1,95583; what the
    rounding of the lines leaves over goes to the biggest ones, so the receipt is worth its
    BGN total / 1,95583 to the cent — what the person really paid."""
    if currency != "BGN":
        return lines
    out = [dict(l, unit_price=round(float(l["unit_price"]) / BGN_PER_EUR, 6),
                original_unit_price=l["unit_price"]) if l.get("unit_price") else dict(l)
           for l in lines]
    target = round(draft_totals(lines)["total"] / BGN_PER_EUR, 2)
    for ln in sorted((l for l in out if l.get("unit_price")), key=lambda l: -line_totals(l)["ex"]):
        diff = round(target - draft_totals(out)["total"], 2)
        if not diff:
            break
        ex = line_totals(ln)["ex"] + round(diff / (1 + float(ln.get("vat_percent") or 0) / 100), 2)
        if ex > 0:
            ln["unit_price"] = round(ex / float(ln["qty"]), 6)
    return out


def money_fields(lines: List[dict], currency: Optional[str]) -> dict:
    """``totals`` as written on the receipt, ``totals_eur`` as counted, and the rate used."""
    return {"totals": draft_totals(lines),
            "totals_eur": draft_totals(euro_lines(lines, currency)) if currency else None,
            "fx_rate": BGN_PER_EUR if currency == "BGN" else None}


# ═══════════════════════════════════════════════════════════════════ reads

async def get_receipt(tenant, receipt_id: str) -> dict:
    doc = await tenant.ocr_invoice_intake.find_one({"id": receipt_id, "flow": FLOW}, {"_id": 0})
    if not doc:
        raise refuse(404, "RECEIPT_NOT_FOUND", "Няма такъв бон")
    return doc


async def receipts_of_buyer(tenant, buyer_id: Optional[str]) -> List[dict]:
    if not buyer_id:
        return []
    return await tenant.ocr_invoice_intake.find(
        {"flow": FLOW, "buyer_user_id": buyer_id}, {"_id": 0}).sort("created_at", 1).to_list(2000)


def receipt_total(doc: dict, *, with_vat: bool = True) -> float:
    """The money the person paid (with VAT — the worker sees the same one number, only
    without the VAT split, Р198), in EUR (BOT3-07)."""
    t = doc.get("totals_eur") or draft_totals(euro_lines(doc.get("lines") or [], doc.get("currency")))
    return t["total"]


async def project_amounts(tenant, doc: dict, *, with_vat: bool = True) -> Dict[str, float]:
    """{project_id: the receipt's amount on it} — from its invoice lines (inc VAT, the
    money the person paid), else from the draft lines."""
    lines = await _invoice_line_docs(tenant, doc) or \
        euro_lines(doc.get("lines") or [], doc.get("currency"))
    out: Dict[str, float] = {}
    for ln in lines:
        t = line_totals(ln)
        qty = float(ln.get("qty") or 0) or 1.0
        for a in ln.get("allocations") or []:
            if a.get("type") != "project":
                continue
            share = min(float(a.get("qty") or qty), qty) / qty
            out[a["ref_id"]] = round(out.get(a["ref_id"], 0) + t["inc"] * share, 2)
    return out


async def _invoice_line_docs(tenant, doc: dict) -> List[dict]:
    inv_id = doc.get("linked_supplier_invoice_id")
    if not inv_id:
        return []
    return await tenant.invoice_lines.find({"invoice_id": inv_id}, {"_id": 0}).sort(
        "line_no", 1).to_list(500)


async def refuse_foreign_media(actor: dict, media: dict) -> None:
    """В8, R20: a receipt is made only from a photo the person may open (the one rule of
    ``deps/media_acl``) — else it would hand him the text or the photo of somebody else's
    receipt. 403 ``MEDIA_ACCESS_DENIED``; an archived file → 409."""
    from app.deps.media_acl import enforce_media_access
    from app.services.media.registry import is_archived
    await enforce_media_access(actor, media, action="download")
    if is_archived(media):
        raise refuse(409, "MEDIA_ARCHIVED", "Файлът е архивиран", field="media_id")


async def media_url_for(tenant, doc: dict, viewer: dict) -> Optional[str]:
    """The photo shows the sum (В8): its address goes to the buyer and the office only."""
    media_id = doc.get("media_id")
    if not media_id or not (is_finance(viewer) or doc.get("buyer_user_id") == viewer.get("id")):
        return None
    m = await tenant.media_files.get(media_id, {"_id": 0, "url": 1})
    return (m or {}).get("url")


_MONEY_LINE_KEYS = ("unit_price", "line_total_ex_vat", "vat_amount", "line_total_inc_vat",
                    "totals", "totals_eur")
_VAT_KEYS = ("vat_percent", "vat_amount", "line_total_ex_vat", "subtotal")


def _strip(obj: Any, keys) -> Any:
    if isinstance(obj, dict):
        return {k: _strip(v, keys) for k, v in obj.items() if k not in keys}
    if isinstance(obj, list):
        return [_strip(v, keys) for v in obj]
    return obj


def view_for(doc: dict, viewer: dict) -> dict:
    """What a viewer sees of one receipt.
      * office (Owner/Admin/Accountant) — everything;
      * the buyer — his own receipt with the sums (Р194, В8); a Worker without the VAT
        split (Р198 „работникът … без ДДС“);
      * anyone else allowed to see it (the project technician) — quantities only (В8,
        R20: no sums of other people's lines)."""
    if is_finance(viewer):
        return doc
    if doc.get("buyer_user_id") == viewer.get("id"):
        if viewer.get("role") == "Worker":
            out = _strip(doc, _VAT_KEYS)
            for f in ("totals", "totals_eur"):
                if isinstance(doc.get(f), dict):
                    out[f] = {"total": doc[f].get("total")}
            return out
        return doc
    return _strip(doc, _MONEY_LINE_KEYS + ("total_amount", "payment_id", "obligation"))


# ═══════════════════════════════════════════════════════════════════ site checks

async def check_state(tenant, doc: dict) -> Dict[str, Any]:
    """Per line × destination: who checks it and the current outcome; and whether the
    office may approve (Р196(4): locked while ⏳ / ⚠ / ✗)."""
    from app.services import site_receipt_match as r126
    lines = await _invoice_line_docs(tenant, doc)
    heads = await r126.current_checks(tenant, [l["id"] for l in lines])
    tech_cache: Dict[str, List[str]] = {}
    rows, blockers, office_open = [], [], []
    for ln in lines:
        for a in ln.get("allocations") or []:
            typ, ref, qty = a.get("type"), a.get("ref_id"), float(a.get("qty") or ln.get("qty") or 0)
            checker = "office"
            if typ == "project":
                if ref not in tech_cache:
                    tech_cache[ref] = await r126.project_technician_ids(tenant, ref)
                checker = "technician" if tech_cache[ref] else "office"
            head = heads.get(r126.check_subject(ln["id"], typ, ref))
            valid = head is not None and abs(float(head.get("allocated_qty") or 0) - qty) <= 1e-6
            status = head["decision"] if valid else "open"
            row = {"invoice_line_id": ln["id"], "description": ln.get("description"),
                   "dest_type": typ, "dest_ref_id": ref, "qty": qty, "checker": checker,
                   "status": status, "check": head if valid else None}
            if status in (r126.DECISION_PARTIAL, r126.DECISION_NOT_HERE):
                blockers.append(dict(row, reason="flagged"))
            elif status == "open" and checker == "technician":
                blockers.append(dict(row, reason="waiting_technician"))
            elif status == "open":
                office_open.append(row)
            rows.append(row)
    return {"checks": rows, "blockers": blockers, "office_open": office_open}


async def approval_state(tenant, doc: dict) -> Dict[str, Any]:
    reasons = []
    if doc.get("status") != STATUS_SUBMITTED:
        reasons.append({"reason": "status", "status": doc.get("status")})
    if not doc.get("linked_supplier_invoice_id"):
        reasons.append({"reason": "no_lines" if not doc.get("unreadable") else "unreadable"})
    state = await check_state(tenant, doc)
    reasons.extend(state["blockers"])
    return {**state, "can_approve": not reasons, "approve_blockers": reasons}


# ═══════════════════════════════════════════════════════════════════ the invoice draft

async def small_receipt_limit(tenant) -> Optional[float]:
    org = await tenant.own_organization({"_id": 0, SMALL_RECEIPT_SETTING: 1}) or {}
    v = org.get(SMALL_RECEIPT_SETTING)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
        return float(v)
    return SMALL_RECEIPT_LIMIT_DEFAULT


async def validate_for_submit(tenant, doc: dict, actor: dict) -> None:
    lines = doc.get("lines") or []
    if not lines:
        raise refuse(422, "LINES_REQUIRED", "Добавете поне един ред или изпратете като нечетлив")
    for i, ln in enumerate(lines):
        if not ln.get("description"):
            raise refuse(422, "LINE_DESCRIPTION", "Редът няма име", field="lines[%d]" % i)
        if not ln.get("unit_price") or ln["unit_price"] <= 0:
            # Р198: „празен бон/ред без цена не се записват“
            raise refuse(422, "LINE_PRICE_REQUIRED", "Редът няма цена", field="lines[%d]" % i)
        total = sum(float(a.get("qty") or 0) for a in ln.get("allocations") or [])
        if abs(total - float(ln["qty"])) > EPS:
            # Р44: the whole line must have a destination before it can be paid
            raise refuse(422, "LINE_NOT_ALLOCATED", "Изберете обект за целия ред",
                         field="lines[%d]" % i)
    from app.routes.invoice_lines import validate_allocation_refs
    for i, ln in enumerate(lines):
        await validate_allocation_refs(tenant, ln["allocations"])
        if ln.get("holder_user_id") and not await tenant.users.get(ln["holder_user_id"],
                                                                   {"_id": 0, "id": 1}):
            raise refuse(422, "HOLDER_NOT_FOUND", "Няма такъв човек за инструмента",
                         field="lines[%d].holder_user_id" % i)
    totals = draft_totals(euro_lines(lines, doc.get("currency")))      # the cap is in EUR
    if doc.get("document_type") == DOCUMENT_CASH_RECEIPT:
        # Р59: a cash receipt without a counterparty — with the file; Р202: no cap unless
        # the firm set one
        if not doc.get("media_id"):
            raise refuse(422, "RECEIPT_FILE_REQUIRED", "Касовият бон иска снимка (Р59)")
        limit = await small_receipt_limit(tenant)
        if limit is not None and not doc.get("supplier_name") and totals["total"] > limit + EPS:
            raise refuse(422, "RECEIPT_OVER_SMALL_LIMIT",
                         "Над %.2f € е нужна фактура с доставчик (Р59)" % limit, limit=limit)
    elif not doc.get("supplier_name"):
        # FLOW-006: an invoice without a counterparty never becomes official
        raise refuse(422, "SUPPLIER_REQUIRED", "Фактурата иска доставчик")
    if actor.get("role") == "Worker" and doc.get("paid_with") not in WORKER_PAID_WITH:
        raise refuse(422, "PAID_WITH_WORKER", "Работникът плаща само със служебни или свои пари")


def _invoice_no(doc: dict) -> str:
    if doc.get("document_type") == DOCUMENT_INVOICE and doc.get("receipt_no"):
        return doc["receipt_no"]
    return "BON-%s" % doc["id"].replace("-", "")[:10].upper()


async def sync_invoice(tenant, actor: dict, doc: dict) -> str:
    """The Draft supplier invoice of the receipt and its ``invoice_lines`` — created on
    the first send, its lines replaced while it is Draft (a returned / corrected
    receipt). Returns the invoice id. Nothing here is official (Draft, Р99)."""
    from app.routes.finance import refuse_duplicate_invoice_no
    from app.routes.invoice_lines import (compute_allocation_stats, compute_line_totals,
                                          recalculate_invoice_totals)
    from app.services.invoice_line_lock import run_transaction
    from app.services.invoice_state import NOT_DRAFT, claim_invoice
    now = _now()
    inv_id = doc.get("linked_supplier_invoice_id")
    issue = doc.get("receipt_date") or _today()
    due = doc.get("due_date") or (issue if doc.get("paid_with") != PAID_BANK else (
        datetime.strptime(issue, "%Y-%m-%d") + timedelta(days=14)).strftime("%Y-%m-%d"))
    invoice_no = _invoice_no(doc)
    vat_rates = [float(l.get("vat_percent") or 0) for l in doc["lines"]]
    in_bgn = doc.get("currency") == "BGN"
    header = {
        "invoice_no": invoice_no, "counterparty_name": doc.get("supplier_name") or "Касов бон",
        "counterparty_eik": doc.get("supplier_eik"), "supplier_counterparty_id": doc.get("supplier_id"),
        "issue_date": issue, "due_date": due, "currency": LEDGER_CURRENCY,
        # BOT3-07: what the receipt says, when it is not in EUR (None otherwise)
        "original_currency": doc["currency"] if in_bgn else None,
        "original_total": draft_totals(doc["lines"])["total"] if in_bgn else None,
        "fx_rate": BGN_PER_EUR if in_bgn else None,
        "vat_percent": max(set(vat_rates), key=vat_rates.count) if vat_rates else 20.0,
        "project_id": doc.get("project_id"),
        "notes": "Бон %s — %s" % (doc["id"], doc.get("note") or ""),
        # RC90 WP-07 origin fields
        "source_intake_id": doc["id"], "document_type": doc.get("document_type"),
        "paid_with": doc.get("paid_with"), "buyer_user_id": doc.get("buyer_user_id"),
        "doc_kind": doc.get("doc_kind"), "doc_subkind": doc.get("doc_subkind"),
        "rc90_flow": FLOW, "updated_at": now,
    }
    if doc.get("document_type") == DOCUMENT_INVOICE:
        # Р166 (1): the supplier's number once per supplier (its own Draft excluded)
        await refuse_duplicate_invoice_no(tenant, {
            "direction": "Received", "invoice_no": invoice_no,
            "counterparty_eik": doc.get("supplier_eik"),
            "counterparty_name": doc.get("supplier_name")}, exclude_id=inv_id)
    line_docs = []
    for i, ln in enumerate(euro_lines(doc["lines"], doc.get("currency"))):
        ld = {"id": ln["id"], "org_id": tenant.org_id, "invoice_id": None, "line_no": i + 1,
              "description": ln["description"], "unit": ln.get("unit"), "qty": ln["qty"],
              "unit_price": ln["unit_price"], "vat_percent": ln.get("vat_percent") or 0,
              "purchased_by_user_id": doc.get("buyer_user_id"),
              "allocations": [dict(a) for a in ln["allocations"]],
              "allocation_type": None, "allocation_ref_id": None,
              "cost_category": ("Materials" if ln.get("line_kind") in (LINE_MATERIAL, LINE_CONSUMABLE)
                                and doc.get("doc_kind") == DOC_GOODS else "Other"),
              "line_kind": ln.get("line_kind"), "request_id": ln.get("request_id"),
              "holder_user_id": ln.get("holder_user_id"),
              "original_unit_price": ln.get("original_unit_price"),            # BGN (BOT3-07)
              "source_intake_id": doc["id"], "scan_line_ref": None, "notes": None,
              "created_at": now, "updated_at": now}
        ld = compute_allocation_stats(compute_line_totals(ld))
        line_docs.append(ld)

    async def body(session):
        nonlocal inv_id
        if inv_id:
            await claim_invoice(tenant, inv_id, session=session, allowed=("Draft",), code=NOT_DRAFT)
            await tenant.invoices.update_one({"id": inv_id, "status": "Draft"},
                                             {"$set": header}, session=session)
            # Draft lines are replaced (a Draft is not a record of anything yet)
            await tenant.invoice_lines.delete_many({"invoice_id": inv_id}, session=session)
        else:
            inv_id = str(uuid.uuid4())
            await tenant.invoices.insert_one({
                "id": inv_id, "org_id": tenant.org_id, "direction": "Received", "kind": "Invoice",
                "status": "Draft", "lines": [], "paid_amount": 0, "remaining_amount": 0,
                "subtotal": 0, "vat_amount": 0, "total": 0, "created_at": now,
                "created_by": actor["id"], **header}, session=session)
        for ld in line_docs:
            await tenant.invoice_lines.insert_one(dict(ld, invoice_id=inv_id), session=session)
        await recalculate_invoice_totals(tenant, inv_id, session=session)

    from app.services.invoice_number_uniqueness import duplicate_message, is_duplicate_key_error
    try:
        await run_transaction(tenant, body)
    except Exception as exc:
        if is_duplicate_key_error(exc):
            raise HTTPException(status_code=409, detail=duplicate_message(
                {"direction": "Received", "invoice_no": invoice_no,
                 "counterparty_name": doc.get("supplier_name")}))
        raise
    return inv_id


async def self_checks(tenant, actor: dict, doc: dict, key: str) -> int:
    """В5 / Р196(3): lines on a project whose technician IS the buyer are confirmed by the
    purchase itself (``self_confirmed``). The office still approves (the second person)."""
    from app.services import site_receipt_match as r126
    buyer = await tenant.users.get(doc.get("buyer_user_id"), {"_id": 0, "id": 1, "role": 1})
    if not buyer or buyer.get("role") not in TECHNICIAN_ROLES:
        return 0
    mine = set(await r126.technician_project_ids(tenant, buyer))
    if not mine:
        return 0
    written = 0
    for ln in await _invoice_line_docs(tenant, doc):
        for a in ln.get("allocations") or []:
            if a.get("type") != "project" or a.get("ref_id") not in mine:
                continue
            subject = r126.check_subject(ln["id"], "project", a["ref_id"])
            head = (await r126.current_checks(tenant, [ln["id"]])).get(subject)
            qty = float(a.get("qty") or ln.get("qty") or 0)
            if head and abs(float(head.get("allocated_qty") or 0) - qty) <= 1e-6:
                continue
            await r126.write_check(tenant, actor, line=ln, dest_type="project", ref_id=a["ref_id"],
                                   qty=qty, decision=r126.DECISION_SELF,
                                   note="купено от техника на обекта (В5)", key=key,
                                   source="system")
            written += 1
    return written


# ═══════════════════════════════════════════════════════════════════ writes

_HEADER_FIELDS = ("doc_kind", "doc_subkind", "document_type", "paid_with", "supplier_name",
                  "supplier_eik", "supplier_id", "receipt_no", "receipt_date", "due_date",
                  "currency", "project_id", "vehicle_id", "note", "unreadable", "total_amount",
                  "media_id", "account_id", "odometer_km")


async def _header(tenant, actor: dict, body: dict, current: dict) -> dict:
    """The receipt header from ``body`` over ``current`` (validated)."""
    from app.services.ocr_invoice import OCR_CURRENCIES
    out = {k: current.get(k) for k in _HEADER_FIELDS}
    for k in _HEADER_FIELDS:
        if k in body:
            out[k] = body[k]
    out["doc_kind"] = out.get("doc_kind") or DOC_GOODS
    if out["doc_kind"] not in DOC_KINDS:
        raise refuse(422, "DOC_KIND", "Вид: стока, гориво или кола", field="doc_kind")
    sub = out.get("doc_subkind")
    if sub is not None and sub not in DOC_SUBKINDS[out["doc_kind"]]:
        raise refuse(422, "DOC_SUBKIND", "Непознат подвид", field="doc_subkind")
    for k in ("supplier_name", "supplier_eik", "supplier_id", "receipt_no", "note",
              "project_id", "vehicle_id", "media_id", "account_id"):
        out[k] = _text(out.get(k), field=k, max_len=500 if k == "note" else 200)
    for k in ("receipt_date", "due_date"):
        out[k] = _date(out.get(k), field=k)
    if out.get("document_type") is None:
        out["document_type"] = DOCUMENT_INVOICE if out.get("supplier_name") else DOCUMENT_CASH_RECEIPT
    if out["document_type"] not in DOCUMENT_TYPES:
        raise refuse(422, "DOCUMENT_TYPE", "Фактура или касов бон", field="document_type")
    if out.get("paid_with") is None and sub == "request":
        out["paid_with"] = PAID_BANK          # Р198: фактура по заявка → 🏦 по банка
    if out.get("paid_with") is not None and out["paid_with"] not in PAID_WITH:
        raise refuse(422, "PAID_WITH", "Платих с: служебни, мои, карта или по банка",
                     field="paid_with")
    if actor.get("role") == "Worker" and out.get("paid_with") not in (None,) + WORKER_PAID_WITH:
        raise refuse(422, "PAID_WITH_WORKER", "Работникът плаща само със служебни или свои пари",
                     field="paid_with")
    cur = out.get("currency")
    if cur is not None:
        cur = str(cur).strip().upper()
        if cur not in OCR_CURRENCIES:
            raise refuse(422, "CURRENCY_INVALID", "Валута: %s" % ", ".join(OCR_CURRENCIES),
                         field="currency")
        out["currency"] = cur
    out["unreadable"] = bool(out.get("unreadable"))
    out["total_amount"] = _num(out.get("total_amount"), field="total_amount", required=False)
    if out.get("odometer_km") is not None:                    # RC90 WP-11 (Р193)
        from app.services.assets.vehicles import parse_km
        out["odometer_km"] = parse_km(out["odometer_km"])
    if out.get("project_id") and not await tenant.projects.get(out["project_id"], {"_id": 0, "id": 1}):
        raise refuse(422, "PROJECT_NOT_FOUND", "Обектът не съществува в тази фирма",
                     field="project_id")
    if out.get("media_id") and out["media_id"] != current.get("media_id"):
        media = await tenant.media_files.get(out["media_id"], {"_id": 0})
        if not media:
            raise refuse(404, "MEDIA_NOT_FOUND", "Снимката не е намерена", field="media_id")
        await refuse_foreign_media(actor, media)
    return out


async def _lines(body: dict, current: dict, *, office: bool, header: dict, buyer_id: str) -> List[dict]:
    if "lines" not in body:
        return current.get("lines") or []
    raw = body.get("lines")
    if not isinstance(raw, list) or len(raw) > 200:
        raise refuse(422, "LINES_LIST", "Редовете са списък (до 200)", field="lines")
    existing = {l["id"]: l for l in current.get("lines") or [] if l.get("id")}
    return [normalize_line(r, i, existing=existing.get(r.get("id")) if isinstance(r, dict) else None,
                           office=office, buyer_id=buyer_id, header_project=header.get("project_id"),
                           vehicle_id=header.get("vehicle_id"), doc_kind=header["doc_kind"])
            for i, r in enumerate(raw)]


def _detected_lines(detected: Optional[dict]) -> List[dict]:
    """WP-09 hook: lines read from the photo (``detected_data.items``) as draft lines with
    their confidence. Until WP-09, nothing is read (manual entry, Р94)."""
    out = []
    for it in (detected or {}).get("items") or []:
        if isinstance(it, dict) and it.get("description"):
            out.append({k: it.get(k) for k in ("description", "unit", "qty", "unit_price",
                                               "vat_percent", "confidence") if it.get(k) is not None})
    return out


async def create_draft(tenant, actor: dict, body: dict, *, intake: Optional[dict] = None) -> dict:
    """A new receipt draft (or an existing OCR intake taken into the receipt flow)."""
    refuse_viewer(actor)
    office = is_finance(actor)
    buyer_id = actor["id"]
    if body.get("buyer_user_id") and body["buyer_user_id"] != actor["id"]:
        if not office:
            raise refuse(403, "BUYER_OFFICE_ONLY", "Само офисът въвежда бон за друг човек")
        if not await tenant.users.get(body["buyer_user_id"], {"_id": 0, "id": 1}):
            raise refuse(404, "BUYER_NOT_FOUND", "Няма такъв човек в тази фирма")
        buyer_id = body["buyer_user_id"]
    base = dict(intake or {})
    if intake:
        detected = intake.get("detected_data") or {}
        for src, dst in (("supplier_name", "supplier_name"), ("invoice_number", "receipt_no"),
                         ("invoice_date", "receipt_date"), ("currency", "currency"),
                         ("total_amount", "total_amount")):
            if detected.get(src) is not None and dst not in body:
                base[dst] = detected[src]
        if "lines" not in body and _detected_lines(detected):
            body = dict(body, lines=_detected_lines(detected))
    header = await _header(tenant, actor, body, base)
    lines = await _lines(body, {}, office=office, header=header, buyer_id=buyer_id)
    now = _now()
    doc = {
        **({k: v for k, v in base.items() if k != "_id"} if intake else {}),
        **header,
        "id": (intake or {}).get("id") or str(uuid.uuid4()),
        "org_id": tenant.org_id, "flow": FLOW, "status": STATUS_DRAFT,
        "buyer_user_id": buyer_id, "buyer_role": (await tenant.users.get(
            buyer_id, {"_id": 0, "role": 1}) or {}).get("role"),
        "lines": lines, **money_fields(lines, header.get("currency")),
        "linked_supplier_invoice_id": None, "linked_expense_id": None,
        "settlement_id": None, "history": [{"at": now, "by": actor["id"], "event": "created"}],
        "created_by": (intake or {}).get("created_by") or actor["id"],
        "created_at": (intake or {}).get("created_at") or now, "updated_at": now,
        "source_type": (intake or {}).get("source_type") or ("photo" if header.get("media_id") else "manual"),
        "rule": RULE,
    }
    if intake:
        await tenant.ocr_invoice_intake.update_one(
            {"id": intake["id"], "flow": {"$exists": False},
             "status": {"$nin": ["approved", "rejected"]}}, {"$set": doc})
        got = await tenant.ocr_invoice_intake.find_one({"id": intake["id"], "flow": FLOW}, {"_id": 0})
        if not got:
            raise refuse(409, "INTAKE_NOT_CONVERTIBLE", "Документът вече е обработен")
        return got
    await tenant.ocr_invoice_intake.insert_one(dict(doc))
    return doc


async def _sync_assets(tenant, actor: dict, doc: dict) -> None:
    """RC90 WP-11: the car's kilometres (Р193) and, once approved, the drafts of the bought
    tools (Р197). Both are idempotent and run again at approval; the receipt itself is
    already saved, so a failure here is an alarm, not a failed receipt."""
    import logging
    from app.services.assets import intake, vehicles
    try:
        await vehicles.sync_receipt(tenant, actor, doc)
        if doc.get("status") == STATUS_APPROVED:
            await intake.drafts_from_invoices(tenant, [doc["linked_supplier_invoice_id"]])
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).error("ALARM RC90 WP-11: assets of receipt %s not synced: %s",
                                          doc.get("id"), type(exc).__name__)


def _may_edit(actor: dict, doc: dict) -> bool:
    if is_finance(actor):
        return doc.get("status") in OPEN_STATUSES
    return doc.get("buyer_user_id") == actor["id"] and doc.get("status") in (STATUS_DRAFT, STATUS_RETURNED)


async def update_draft(tenant, actor: dict, doc: dict, body: dict) -> dict:
    """Р197(1): every line is corrected (name, qty, price, remove, add). The buyer while
    draft / returned; the office also after it was sent (e.g. the lines of an unreadable
    photo, Р194(2)) — a sent receipt's Draft invoice is re-synced, its checks of a changed
    allocation fall back to ⏳ by themselves."""
    refuse_viewer(actor)
    if not _may_edit(actor, doc):
        raise refuse(403 if doc.get("buyer_user_id") != actor["id"] and not is_finance(actor) else 409,
                     "RECEIPT_NOT_EDITABLE", "Бонът не може да се поправя сега",
                     receipt_status=doc.get("status"))
    office = is_finance(actor)
    if "buyer_user_id" in body and body["buyer_user_id"] != doc.get("buyer_user_id"):
        raise refuse(422, "BUYER_FIXED", "Купувачът не се сменя — откажете и въведете наново")
    header = await _header(tenant, actor, body, doc)
    lines = await _lines(body, doc, office=office, header=header, buyer_id=doc["buyer_user_id"])
    now = _now()
    update = {**header, "lines": lines, **money_fields(lines, header.get("currency")),
              "updated_at": now}
    if doc.get("status") == STATUS_SUBMITTED and office:
        update["office_entered"] = True
        from app.services.assets.vehicles import check_receipt
        await check_receipt(tenant, {**doc, **update})
        if lines:
            # a sent receipt stays sendable: checked BEFORE anything is saved
            candidate = {**doc, **update}
            if not candidate.get("currency"):
                raise refuse(422, "CURRENCY_REQUIRED", "Изберете валута")
            await validate_for_submit(tenant, candidate, await tenant.users.get(
                doc["buyer_user_id"], {"_id": 0, "id": 1, "role": 1}) or {})
    await tenant.ocr_invoice_intake.update_one(
        {"id": doc["id"], "status": doc["status"], "updated_at": doc.get("updated_at")},
        {"$set": update, "$push": {"history": {"at": now, "by": actor["id"], "event": "edited"}}})
    fresh = await get_receipt(tenant, doc["id"])
    if fresh.get("updated_at") != now:
        raise refuse(409, "RECEIPT_CHANGED", "Бонът току-що е променен — презаредете")
    if fresh["status"] == STATUS_SUBMITTED and fresh.get("lines"):
        inv_id = await sync_invoice(tenant, actor, fresh)
        await tenant.ocr_invoice_intake.update_one({"id": doc["id"]},
                                                   {"$set": {"linked_supplier_invoice_id": inv_id}})
        fresh = await get_receipt(tenant, doc["id"])
    if fresh["status"] == STATUS_SUBMITTED:
        await _sync_assets(tenant, actor, fresh)
    return fresh


async def submit(tenant, actor: dict, doc: dict, key: str) -> dict:
    """„Изпрати“ — the draft goes to the site check and the office. Unreadable photo:
    sent as it is („Изпрати така — Крум ще провери“)."""
    refuse_viewer(actor)
    if doc.get("buyer_user_id") != actor["id"] and not is_finance(actor):
        raise refuse(403, "NOT_BUYER", "Само купувачът изпраща своя бон")
    if doc.get("status") not in (STATUS_DRAFT, STATUS_RETURNED):
        raise refuse(409, "RECEIPT_NOT_DRAFT", "Бонът вече е изпратен", receipt_status=doc.get("status"))
    buyer = await tenant.users.get(doc["buyer_user_id"], {"_id": 0, "id": 1, "role": 1}) or {}
    if not doc.get("paid_with"):
        raise refuse(422, "PAID_WITH_REQUIRED", "Изберете „Платих с“")
    from app.services.assets.vehicles import check_receipt
    await check_receipt(tenant, doc)
    now = _now()
    inv_id = doc.get("linked_supplier_invoice_id")
    if doc.get("unreadable") and not doc.get("lines"):
        if not doc.get("media_id"):
            raise refuse(422, "RECEIPT_FILE_REQUIRED", "Нечетлив бон без снимка не се изпраща")
    else:
        if not doc.get("currency"):
            raise refuse(422, "CURRENCY_REQUIRED", "Изберете валута")
        await validate_for_submit(tenant, doc, buyer)
        inv_id = await sync_invoice(tenant, actor, doc)
    res = await tenant.ocr_invoice_intake.update_one(
        {"id": doc["id"], "status": doc["status"]},
        {"$set": {"status": STATUS_SUBMITTED, "submitted_at": now, "submitted_by": actor["id"],
                  "linked_supplier_invoice_id": inv_id, "return_reason": None, "updated_at": now},
         "$push": {"history": {"at": now, "by": actor["id"], "event": "submitted"}}})
    if res.modified_count != 1:
        raise refuse(409, "RECEIPT_CHANGED", "Бонът току-що е променен — презаредете")
    doc = await get_receipt(tenant, doc["id"])
    await _sync_assets(tenant, actor, doc)
    if inv_id:
        await self_checks(tenant, actor, doc, key)
        from app.services import site_receipt_match as r126
        for ln in await _invoice_line_docs(tenant, doc):
            try:                             # push only, never a decision
                await r126.after_line_allocation(tenant, ln["id"])
            except Exception:                # pragma: no cover - a push must not fail the send
                pass
    return doc


async def office_check(tenant, actor: dict, doc: dict, line_id: str, body: dict, key: str) -> dict:
    """✓ the office checks / accepts a line (Р196(3), Р198 „✓ офисът приема ред“).
    Overriding a technician's ⚠ / ✗ needs a note (the correction stays in the history)."""
    from app.services import site_receipt_match as r126
    if not is_finance(actor):
        raise refuse(403, "OFFICE_ONLY", "Само офисът")
    if doc.get("status") != STATUS_SUBMITTED:
        raise refuse(409, "RECEIPT_NOT_SUBMITTED", "Бонът не чака проверка")
    line = next((l for l in await _invoice_line_docs(tenant, doc) if l["id"] == line_id), None)
    if not line:
        raise refuse(404, "INVOICE_LINE_NOT_FOUND", "Няма такъв ред")
    dest_type, ref = body.get("dest_type") or "project", body.get("dest_ref_id") or body.get("project_id")
    alloc = next((a for a in line.get("allocations") or []
                  if a.get("type") == dest_type and a.get("ref_id") == ref), None)
    if not alloc:
        raise refuse(422, "ALLOCATION_NOT_FOUND", "Редът не отива там")
    qty = float(alloc.get("qty") or line.get("qty") or 0)
    head = (await r126.current_checks(tenant, [line_id])).get(r126.check_subject(line_id, dest_type, ref))
    valid = head is not None and abs(float(head.get("allocated_qty") or 0) - qty) <= 1e-6
    note = _text(body.get("note"), field="note", max_len=500)
    if valid and head["decision"] in r126.OK_DECISIONS:
        return {"ok": True, "check": head, "already": True}
    if valid and head["decision"] in (r126.DECISION_PARTIAL, r126.DECISION_NOT_HERE) and not note:
        raise refuse(422, "NOTE_REQUIRED", "Напишете защо приемате реда въпреки бележката")
    check = await r126.write_check(tenant, actor, line=line, dest_type=dest_type, ref_id=ref, qty=qty,
                                   decision=r126.DECISION_OFFICE, note=note, key=key,
                                   corrects=head.get("id") if valid else None)
    return {"ok": True, "check": check}


async def _finish(tenant, actor: dict, doc: dict, status: str, reason: str, event: str,
                  from_status=(STATUS_SUBMITTED,)) -> dict:
    now = _now()
    res = await tenant.ocr_invoice_intake.update_one(
        {"id": doc["id"], "status": {"$in": list(from_status)}},
        {"$set": {"status": status, "return_reason" if status == STATUS_RETURNED else "rejection_reason": reason,
                  "decided_by": actor["id"], "decided_at": now, "updated_at": now},
         "$push": {"history": {"at": now, "by": actor["id"], "event": event, "reason": reason}}})
    if res.modified_count != 1:
        raise refuse(409, "RECEIPT_NOT_SUBMITTED", "Бонът не чака решение")
    return await get_receipt(tenant, doc["id"])


async def return_receipt(tenant, actor: dict, doc: dict, reason: str) -> dict:
    """Връща за поправка — the reason is visible to the person (Р198)."""
    if not is_finance(actor):
        raise refuse(403, "OFFICE_ONLY", "Само офисът")
    out = await _finish(tenant, actor, doc, STATUS_RETURNED, reason, "returned")
    await _tell_buyer(tenant, actor, out, reason, returned=True)
    return out


async def _tell_buyer(tenant, actor: dict, doc: dict, reason: str, returned: bool = False) -> None:
    """RC90 fix-14 (FLOW-034): the buyer learns the answer and why."""
    from app.services import decision_notice
    await decision_notice.refused(tenant, actor, kind="receipt", record_id=doc["id"], reason=reason,
                                  at=doc.get("decided_at"), people=[doc.get("buyer_user_id")],
                                  about=doc.get("supplier_name"), returned=returned)


async def reject_receipt(tenant, actor: dict, doc: dict, reason: str) -> dict:
    """Отказ — the Draft invoice is cancelled (kept, never deleted)."""
    if not is_finance(actor):
        raise refuse(403, "OFFICE_ONLY", "Само офисът")
    await _refuse_if_entered(tenant, doc)
    out = await _finish(tenant, actor, doc, STATUS_REJECTED, reason, "rejected")
    await _cancel_draft_invoice(tenant, actor, doc, "Бонът е отказан: %s" % reason)
    await _sync_assets(tenant, actor, out)
    await _tell_buyer(tenant, actor, out, reason)
    return out


async def withdraw_receipt(tenant, actor: dict, doc: dict, reason: str) -> dict:
    """The buyer takes back his OWN receipt before the office has approved it."""
    if doc.get("buyer_user_id") != actor["id"]:
        raise refuse(403, "OFFICE_ONLY", "Само офисът отказва чужд бон")
    await _refuse_if_entered(tenant, doc)
    out = await _finish(tenant, actor, doc, STATUS_REJECTED, reason, "withdrawn",
                        from_status=(STATUS_DRAFT, STATUS_RETURNED, STATUS_SUBMITTED))
    await _cancel_draft_invoice(tenant, actor, doc, "Бонът е оттеглен: %s" % reason)
    await _sync_assets(tenant, actor, out)
    return out


async def _refuse_if_entered(tenant, doc: dict) -> None:
    """An approval that stopped half-way has already made the invoice official (and its tools
    may be in the asset queue): a refusal now would leave a refused receipt that is bought."""
    inv = await tenant.invoices.get(doc.get("linked_supplier_invoice_id") or "", {"_id": 0, "status": 1})
    if inv and inv.get("status") not in ("Draft", "Cancelled"):
        raise refuse(409, "RECEIPT_APPROVAL_STARTED", "Одобрението на бона е започнало — довършете го "
                     "или анулирайте фактурата му, преди да го откажете")


async def _cancel_draft_invoice(tenant, actor: dict, doc: dict, reason: str) -> None:
    if doc.get("linked_supplier_invoice_id"):
        await tenant.invoices.update_one(
            {"id": doc["linked_supplier_invoice_id"], "status": "Draft"},
            {"$set": {"status": "Cancelled", "cancelled_at": _now(), "cancelled_by": actor["id"],
                      "cancel_reason": reason}})


async def payment_account(tenant, actor: dict, doc: dict, body: dict) -> Optional[dict]:
    """The account that pays the receipt at approval (None = 🏦 по банка, paid later)."""
    from app.services import accountable as acc
    pw = doc.get("paid_with")
    if pw in PERSONAL_PAID_WITH:
        return await acc.ensure_accountable_account(tenant, actor, doc["buyer_user_id"])
    if pw == PAID_CARD:
        account_id = body.get("account_id") or doc.get("account_id")
        account = await tenant.financial_accounts.get(account_id) if account_id else None
        if not account or acc.is_accountable(account) or account.get("active") is False:
            raise refuse(422, "CARD_ACCOUNT_REQUIRED", "Изберете фирмената сметка на картата")
        return account
    return None


async def approve(tenant, actor: dict, doc: dict, body: dict, key: str, ctx) -> dict:
    """„✓ Одобри всичко“ (Р196(4)): the office-checked lines are confirmed, the invoice
    becomes official — cost by project once (Р123) — and is paid per „Платих с“."""
    from app.routes.finance import update_invoice_status
    from app.services import payment_core
    from app.services import site_receipt_match as r126
    from app.services.invoice_allocation import ensure_payable
    if not is_finance(actor):
        raise refuse(403, "OFFICE_ONLY", "Само офисът одобрява бонове")
    owner_self = doc.get("buyer_user_id") == actor["id"]
    if owner_self and actor.get("role") != "Owner":
        # К1 / Р100: another person approves; the one exception is Крум's own receipt (Р198)
        raise refuse(403, "FOUR_EYES", "Своя бон одобрява друг човек")
    state = await approval_state(tenant, doc)
    if owner_self:
        state["approve_blockers"] = [b for b in state["approve_blockers"]
                                     if b.get("reason") not in ("waiting_technician", "flagged")]
    if state["approve_blockers"]:
        raise refuse(409, "RECEIPT_NOT_APPROVABLE", "Има редове ⏳ / ⚠ / ✗ или няма редове",
                     blockers=state["approve_blockers"])
    invoice = await tenant.invoices.get(doc["linked_supplier_invoice_id"], {"_id": 0})
    # A retry after a failure between „official“ and „paid“ resumes (the payment ids are
    # derived from the key, so nothing is written twice); anything else must be a Draft.
    resuming = bool(invoice) and invoice.get("status") != "Draft" and \
        invoice.get("approved_by") and invoice.get("approval_key") == key
    if not invoice or (invoice.get("status") != "Draft" and not resuming):
        raise refuse(409, "INVOICE_NOT_DRAFT", "Фактурата на бона вече не е чернова")
    await ensure_payable(tenant, invoice)                    # Р44: every line allocated 100 %
    account = await payment_account(tenant, actor, doc, body)
    amount = round(float(invoice.get("total") or 0), 2)
    # Решение на оркестратора 20.12 (Р118, В5): a receipt paid with the company card does
    # NOT go through the Р118 second-person request at any amount — the money has already
    # left. The second person is this office approval, never the buyer (FOUR_EYES above;
    # the one exception is Крум's own receipt, Р198). The 1 000 € limit stays for
    # „Изплати“ (accountable reimburse) and pay runs (WP-04).
    approval_id = None
    # the office-type checks still open are done by this „Одобри всичко“
    for row in state["office_open"]:
        line = next(l for l in await _invoice_line_docs(tenant, doc) if l["id"] == row["invoice_line_id"])
        await r126.write_check(tenant, actor, line=line, dest_type=row["dest_type"],
                               ref_id=row["dest_ref_id"], qty=row["qty"],
                               decision=r126.DECISION_OFFICE, note="Одобри всичко", key=key)
    now = _now()
    if not resuming:
        res = await tenant.invoices.update_one({"id": invoice["id"], "status": "Draft"}, {"$set": {
            "status": "Sent", "sent_at": now, "updated_at": now, "approved_by": actor["id"],
            "approved_at": now, "approval_key": key}})
        if res.matched_count == 0:
            raise refuse(409, "INVOICE_NOT_DRAFT", "Фактурата на бона вече не е чернова")
    payment_id = None
    if account is not None and amount > 0:
        from app.services import accountable as acc
        payment_id = payment_core.quick_pay_payment_id(tenant.org_id, invoice["id"], key)
        alloc_id = payment_core.allocation_id(tenant.org_id, payment_id, key, 0)
        payment = await payment_core.record_payment(
            ctx, direction="Outflow", amount=amount, currency=invoice.get("currency", "EUR"),
            date=invoice.get("issue_date") or _today(),
            method="Card" if doc["paid_with"] == PAID_CARD else "Cash", account_id=account["id"],
            counterparty_name=invoice.get("counterparty_name", ""), reference=invoice.get("invoice_no"),
            note="Бон %s" % doc["id"],
            extra={"paid_with": doc["paid_with"], "receipt_id": doc["id"],
                   "buyer_user_id": doc["buyer_user_id"],
                   **({"accountable_kind": acc.KIND_RECEIPT} if acc.is_accountable(account) else {})},
            payment_id=payment_id, idempotency_key=key, source="receipt_approval",
            source_ref={"receipt_id": doc["id"], "invoice_id": invoice["id"]},
            approval_id=approval_id)
        await payment_core.allocate(ctx, payment_id, [
            {"id": alloc_id, "invoice_id": invoice["id"], "amount": amount}], key,
            now=payment["created_at"])
        await update_invoice_status(tenant, invoice["id"])
    rule = "R198_owner_receipt_cost_at_once" if owner_self else "R196_office_approve_all"
    await tenant.ocr_invoice_intake.update_one({"id": doc["id"], "status": STATUS_SUBMITTED}, {
        "$set": {"status": STATUS_APPROVED, "approved_by": actor["id"], "approved_at": now,
                 "payment_id": payment_id, "approval_rule": rule, "updated_at": now,
                 "payment_approval_id": approval_id},
        "$push": {"history": {"at": now, "by": actor["id"], "event": "approved", "rule": rule}}})
    await payment_core.record_event(
        ctx, "finance.receipt.approved", "ocr_invoice_intake", doc["id"], rule,
        {"after": {"status": STATUS_APPROVED, "invoice_id": invoice["id"], "amount": amount,
                   "paid_with": doc["paid_with"], "payment_id": payment_id,
                   "account_id": account["id"] if account else None}}, key)
    out = await get_receipt(tenant, doc["id"])
    await _sync_assets(tenant, actor, out)
    return out
