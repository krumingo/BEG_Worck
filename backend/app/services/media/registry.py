"""
RC90 WP-10 — the interim file register on ``media_files`` (FLOW-016, FLOW-029; plan part D
row 17: „за теста — полета на media_files; каноничният W0-06 → след теста“).

No new collection. New FIELDS of a ``media_files`` row (every one optional on old rows):

  file_id            stable id of the file; equals ``id`` (old rows: read as ``id``)
  sha256             SHA-256 of the original bytes (duplicate detection per tenant)
  mime_type          the sniffed type of the bytes (``content_type`` kept as sent)
  size               bytes (``file_size`` kept)
  owner_user_id      "качил" — unchanged field, the first uploader
  also_uploaded_by   [user_id] — others who uploaded the same bytes (duplicate)
  relations          [{type, id, project_id, linked_by, linked_at,
                       removed_at?, removed_by?, removed_reason?}]
                     one file → many records, never a copy (FLOW-029 §Съхранение);
                     unlink = ``removed_at`` on ONE relation (FLOW-016 §Премахване)
  category           FLOW-029 category code (taxonomy.CATEGORIES)
  tags               [tag code] from the tenant's tag list (Master Data, settings row)
  status             FLOW-029 status code (taxonomy.STATUSES)
  comment            short text (FLOW-029 §Права: работник — „кратък коментар“)
  archived_at / archived_by / archive_reason / status_before_archive
  restored_at / restored_by / restore_reason
  updated_at

The old single link ``context_type`` / ``context_id`` stays and is still written for the
first link (old readers keep working); it is read as one relation.

Public helpers for other packages (WP-03/05/07/12 link a photo to their record):
  ``await link_file(user, file_id, rel_type, rel_id, session=None)``
  ``await unlink_file(user, file_id, rel_type, rel_id, reason, session=None)``
  ``await project_file_ids(tenant, project_id)`` / ``file_view(row)``
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException

from app.db import db
from app.services.media import taxonomy as tx
from app.tenancy.data_access import TenantData

SOURCE_FLOW = "FLOW-029"
TAGS_SETTINGS_KEY = "media_tags"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def tenant_of(user: Dict[str, Any]) -> TenantData:
    return TenantData.for_user(db, user)


def refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message,
                                                     **extra})


# ────────────────────────────────────────────────────────────── the record's own context
# rel_type → (collection, author fields). The project of the record is its ``project_id``.
CONTEXT_SOURCES: Dict[str, tuple] = {
    "workReport": ("work_reports", ("user_id",)),
    "dailyReport": ("employee_daily_reports", ("worker_id", "submitted_by", "created_by")),
    "delivery": ("deliveries", ("driver_user_id",)),
    "attendance": ("attendance_entries", ("user_id",)),
    "machine": ("machines", ()),
    "missingSMR": ("missing_smr", ("created_by",)),
    "materialRequest": ("material_requests", ("created_by",)),
    "extraWork": ("extra_work_drafts", ("created_by",)),
    "ocrIntake": ("ocr_invoice_intake", ("created_by",)),
    "supplierInvoice": ("supplier_invoices", ("created_by",)),
}


async def context_record(tenant: TenantData, rel_type: str, rel_id: str,
                         session=None) -> Optional[Dict[str, Any]]:
    src = CONTEXT_SOURCES.get(rel_type)
    if not src:
        return None
    proj = {"_id": 0, "id": 1, "project_id": 1}
    for f in src[1]:
        proj[f] = 1
    kw = {} if session is None else {"session": session}
    return await tenant.collection(src[0]).find_one({"id": rel_id}, proj, **kw)


async def resolve_project(tenant: TenantData, rel_type: str, rel_id: str,
                          session=None) -> Optional[str]:
    if rel_type in ("project", "site"):
        return rel_id
    rec = await context_record(tenant, rel_type, rel_id, session=session)
    return (rec or {}).get("project_id") or None


# ────────────────────────────────────────────────────────────── reading a row
def file_id_of(row: Dict[str, Any]) -> str:
    return row.get("file_id") or row.get("id")


def legacy_relation(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    ct, ci = row.get("context_type"), row.get("context_id")
    if not ct or not ci or ct not in tx.RELATION_TYPES:
        return None
    return {"type": ct, "id": ci, "project_id": ci if ct in ("project", "site") else None,
            "linked_by": row.get("owner_user_id"), "linked_at": row.get("linked_at")
            or row.get("created_at"), "legacy": True}


def all_relations(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    rels = [dict(r) for r in (row.get("relations") or []) if isinstance(r, dict)]
    legacy = legacy_relation(row)
    if legacy and not any(r.get("type") == legacy["type"] and r.get("id") == legacy["id"]
                          for r in rels):
        rels.insert(0, legacy)
    return rels


def active_relations(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [r for r in all_relations(row) if not r.get("removed_at")]


def is_archived(row: Dict[str, Any]) -> bool:
    return row.get("status") == tx.STATUS_ARCHIVED


def in_use(row: Dict[str, Any]) -> bool:
    """Р83: linked to a record beyond a plain project / profile → in use."""
    return any(r.get("type") not in tx.FREE_RELATIONS for r in active_relations(row))


async def with_money(tenant: TenantData, rows: Iterable[Dict[str, Any]],
                     session=None) -> List[Dict[str, Any]]:
    """Copies of the rows with ``_money``: does the file show the sum of a receipt or an
    invoice (BOT6-03, В8)? One query per money collection for all rows — an old photo that
    carries no mark is recognised by the record that holds it. ``_money`` is never stored
    and never leaves the server (``file_view`` drops it).

    BOT6-02: a receipt names its photo in ``media_id``; that IS a link of the file to the
    receipt, so it is read as one more relation (``derived``) when the row has no stored
    one. The photo of every receipt, old ones too, is then seen in the receipt and is „in
    use“ (Р83). Nothing is written.

    fix-10b: ``_buyers`` — the buyers of the receipts that hold the file (``buyer_user_id``,
    WP-07). The office may photograph the receipt for the buyer; the buyer still reads it.
    See ``sees_money_file``."""
    rows = [dict(r) for r in rows]
    ids = [r["id"] for r in rows if r.get("id")]
    held: Set[str] = set()
    kw = {} if session is None else {"session": session}
    receipts: Dict[str, List[Dict[str, Any]]] = {}
    buyers: Dict[str, Set[str]] = {}
    if ids:
        for coll in tx.MONEY_HOLDERS:
            async for doc in tenant.collection(coll).find(
                    {"media_id": {"$in": ids}},
                    {"_id": 0, "id": 1, "media_id": 1, "project_id": 1, "created_by": 1,
                     "created_at": 1, "buyer_user_id": 1}, **kw):
                held.add(doc["media_id"])
                if coll == "ocr_invoice_intake":
                    receipts.setdefault(doc["media_id"], []).append(doc)
                    if doc.get("buyer_user_id"):
                        buyers.setdefault(doc["media_id"], set()).add(doc["buyer_user_id"])
    for r in rows:
        extra = [{"type": "ocrIntake", "id": d["id"], "project_id": d.get("project_id"),
                  "linked_by": d.get("created_by"), "linked_at": d.get("created_at"),
                  "derived": True}
                 for d in receipts.get(r.get("id"), []) if not has_active(r, "ocrIntake", d["id"])]
        if extra:
            r["relations"] = list(r.get("relations") or []) + extra
        r["_buyers"] = buyers.get(r.get("id"), set())
        r["_money"] = (r.get("id") in held or r.get("category") in tx.MONEY_CATEGORIES
                       or r.get("context_type") in tx.MONEY_CONTEXTS
                       or any(x.get("type") in tx.MONEY_RELATIONS for x in active_relations(r)))
    return rows


def uploaders(row: Dict[str, Any]) -> Set[str]:
    out = {row.get("owner_user_id")} | set(row.get("also_uploaded_by") or [])
    out.discard(None)
    return out


def file_view(row: Dict[str, Any], *, full: bool = True) -> Dict[str, Any]:
    """The row as the API shows it: the new fields filled for an old row too."""
    out = {k: v for k, v in row.items() if not k.startswith("_")}
    out["file_id"] = file_id_of(row)
    out["sha256"] = row.get("sha256")
    out["mime_type"] = row.get("mime_type") or row.get("content_type")
    out["size"] = row.get("size") if row.get("size") is not None else row.get("file_size")
    out["category"] = row.get("category") or tx.DEFAULT_CATEGORY
    out["category_label"] = tx.CATEGORIES.get(out["category"], out["category"])
    out["status"] = row.get("status") or tx.STATUS_UPLOADED
    out["status_label"] = tx.STATUSES.get(out["status"], out["status"])
    out["tags"] = list(row.get("tags") or [])
    out["relations"] = all_relations(row) if full else active_relations(row)
    out["in_use"] = in_use(row)
    if not full:
        out.pop("also_uploaded_by", None)
    return out


# ────────────────────────────────────────────────────────────── tags (Master Data)
async def tag_list(tenant: TenantData) -> List[Dict[str, Any]]:
    doc = await tenant.settings.find_one({"key": TAGS_SETTINGS_KEY}, {"_id": 0, "tags": 1})
    tags = (doc or {}).get("tags")
    return list(tags) if isinstance(tags, list) else [dict(t) for t in tx.DEFAULT_TAGS]


def _norm(s: Any) -> str:
    return " ".join(str(s or "").strip().lower().split())


async def resolve_tags(tenant: TenantData, values: Iterable[Any]) -> List[str]:
    """Code, label or alias → code. An unknown tag is refused (no free chaotic text)."""
    known = await tag_list(tenant)
    index: Dict[str, str] = {}
    for t in known:
        code = str(t.get("code"))
        for name in [code, t.get("label")] + list(t.get("aliases") or []):
            if name:
                index[_norm(name)] = code
    out: List[str] = []
    unknown: List[str] = []
    for v in values:
        if v is None or not str(v).strip():
            continue
        code = index.get(_norm(v))
        if code is None:
            unknown.append(str(v))
        elif code not in out:
            out.append(code)
    if unknown:
        raise refuse(400, "MEDIA_TAG_UNKNOWN", "Непознат таг — изберете от списъка",
                     unknown=unknown)
    return out


def validate_tag_list(tags: Any) -> List[Dict[str, Any]]:
    if not isinstance(tags, list) or len(tags) > 300:
        raise refuse(400, "MEDIA_TAGS_INVALID", "Списъкът с тагове е невалиден")
    seen: Dict[str, str] = {}
    out = []
    for t in tags:
        if not isinstance(t, dict):
            raise refuse(400, "MEDIA_TAGS_INVALID", "Списъкът с тагове е невалиден")
        code = str(t.get("code") or "").strip().lower()
        label = str(t.get("label") or "").strip()
        aliases = [str(a).strip() for a in (t.get("aliases") or []) if str(a).strip()]
        if not code or not label or len(code) > 40 or len(label) > 80:
            raise refuse(400, "MEDIA_TAGS_INVALID", "Всеки таг иска код и име")
        for name in [code, label] + aliases:
            n = _norm(name)
            if n in seen and seen[n] != code:
                raise refuse(400, "MEDIA_TAGS_AMBIGUOUS", "Едно име сочи два тага", name=name)
            seen[n] = code
        out.append({"code": code, "label": label, "aliases": aliases})
    return out


# ────────────────────────────────────────────────────────────── audit + transaction
async def audit(session, user, *, action: str, media_id: str, reason: Optional[str],
                diff: Dict[str, Any], key: Optional[str] = None):
    from app.services import project_lifecycle as lifecycle
    return await lifecycle.audit(session, user, action=action, entity_type="media_file",
                                 entity_id=media_id, reason=reason, diff=diff, key=key,
                                 source_flow=SOURCE_FLOW)


async def in_transaction(work):
    from app.services import auth_tx
    return await auth_tx.run_in_transaction(db, work)


# ────────────────────────────────────────────────────────────── relations
def new_relation(rel_type: str, rel_id: str, project_id: Optional[str],
                 user: Dict[str, Any], now: str) -> Dict[str, Any]:
    return {"type": rel_type, "id": rel_id, "project_id": project_id,
            "linked_by": user["id"], "linked_at": now}


def has_active(row: Dict[str, Any], rel_type: str, rel_id: str) -> bool:
    return any(r.get("type") == rel_type and r.get("id") == rel_id
               for r in active_relations(row))


async def link_file(user: Dict[str, Any], file_id: str, rel_type: str, rel_id: str, *,
                    session=None, check_access: bool = True) -> Dict[str, Any]:
    """Add one relation (file → record). Same file, many records, no copy.

    ``check_access``: the caller's right to the TARGET record (deps/media_acl). A package
    that already checked it inside its own write may pass False. With ``session`` the link
    and its AuditEvent join the caller's transaction; without, they get their own."""
    from app.deps.media_acl import MEDIA_CONTEXT_TYPES, enforce_context_access
    if rel_type not in MEDIA_CONTEXT_TYPES:
        raise refuse(400, "INVALID_CONTEXT_TYPE", "Невалиден вид връзка",
                     allowed=MEDIA_CONTEXT_TYPES)
    if not rel_id:
        raise refuse(400, "INCOMPLETE_CONTEXT", "Липсва записът за връзката")
    if check_access:
        await enforce_context_access(user, rel_type, rel_id)
    tenant = tenant_of(user)

    async def work(s):
        row = await tenant.media_files.find_one({"id": file_id}, {"_id": 0}, session=s)
        if not row:
            raise HTTPException(status_code=404, detail="Media file not found")
        if is_archived(row):
            raise refuse(409, "MEDIA_ARCHIVED", "Файлът е архивиран")
        if has_active(row, rel_type, rel_id):
            return file_view(row)
        now = now_iso()
        project_id = await resolve_project(tenant, rel_type, rel_id, session=s)
        rel = new_relation(rel_type, rel_id, project_id, user, now)
        upd: Dict[str, Any] = {"$push": {"relations": rel}, "$set": {"updated_at": now}}
        legacy = legacy_relation(row)
        if legacy and not any(r.get("type") == legacy["type"] and r.get("id") == legacy["id"]
                              for r in (row.get("relations") or [])):
            # keep the old single link as a real relation before adding the new one
            upd["$push"] = {"relations": {"$each": [
                {k: v for k, v in legacy.items() if k != "legacy"}, rel]}}
        if not row.get("context_type"):
            upd["$set"].update({"context_type": rel_type, "context_id": rel_id,
                                "linked_at": now})
        await tenant.media_files.update_one({"id": file_id}, upd, session=s)
        await audit(s, user, action="media.file.link", media_id=file_id, reason=None,
                    diff={"relation": rel})
        fresh = await tenant.media_files.find_one({"id": file_id}, {"_id": 0}, session=s)
        return file_view(fresh)

    if session is not None:
        return await work(session)
    return await in_transaction(work)


async def unlink_file(user: Dict[str, Any], file_id: str, rel_type: str, rel_id: str,
                      reason: str, *, session=None) -> Dict[str, Any]:
    """Remove ONE relation (FLOW-016 §Премахване): the file and its other links stay."""
    tenant = tenant_of(user)

    async def work(s):
        row = await tenant.media_files.find_one({"id": file_id}, {"_id": 0}, session=s)
        if not row:
            raise HTTPException(status_code=404, detail="Media file not found")
        if not has_active(row, rel_type, rel_id):
            raise refuse(404, "MEDIA_RELATION_NOT_FOUND", "Няма такава връзка")
        now = now_iso()
        rels = [dict(r) for r in (row.get("relations") or [])]
        legacy = legacy_relation(row)
        if legacy and not any(r.get("type") == legacy["type"] and r.get("id") == legacy["id"]
                              for r in rels):
            rels.insert(0, {k: v for k, v in legacy.items() if k != "legacy"})
        removed = None
        for r in rels:
            if r.get("type") == rel_type and r.get("id") == rel_id and not r.get("removed_at"):
                r.update({"removed_at": now, "removed_by": user["id"], "removed_reason": reason})
                removed = r
                break
        upd: Dict[str, Any] = {"relations": rels, "updated_at": now}
        if row.get("context_type") == rel_type and row.get("context_id") == rel_id:
            nxt = next((r for r in rels if not r.get("removed_at")), None)
            upd["context_type"] = nxt["type"] if nxt else None
            upd["context_id"] = nxt["id"] if nxt else None
        await tenant.media_files.update_one({"id": file_id}, {"$set": upd}, session=s)
        await audit(s, user, action="media.file.unlink", media_id=file_id, reason=reason,
                    diff={"relation": removed})
        fresh = await tenant.media_files.find_one({"id": file_id}, {"_id": 0}, session=s)
        return file_view(fresh)

    if session is not None:
        return await work(session)
    return await in_transaction(work)


# ────────────────────────────────────────────────────────────── the project gallery
async def project_file_ids(tenant: TenantData, project_id: str) -> Dict[str, Set[str]]:
    """Every media id that belongs to the project, by the relation type that brings it.

    Sources: relations with this project_id (new rows); the old single link to the
    project; the old single link to a record of the project (work report, delivery, …);
    a receipt intake of the project (``ocr_invoice_intake.media_id``)."""
    by_type: Dict[str, Set[str]] = {}

    def add(t: str, mid: Optional[str]):
        if mid:
            by_type.setdefault(t, set()).add(mid)

    async for row in tenant.media_files.find(
            {"relations": {"$elemMatch": {"project_id": project_id,
                                          "removed_at": {"$exists": False}}}},
            {"_id": 0, "id": 1, "relations": 1}):
        for r in row.get("relations") or []:
            if r.get("project_id") == project_id and not r.get("removed_at"):
                add(r.get("type") or "project", row["id"])
    async for row in tenant.media_files.find(
            {"context_type": {"$in": ["project", "site"]}, "context_id": project_id},
            {"_id": 0, "id": 1, "context_type": 1, "context_id": 1, "relations": 1}):
        if has_active(row, row["context_type"], project_id):
            add(row["context_type"], row["id"])
    for rel_type, (coll, _authors) in CONTEXT_SOURCES.items():
        ids = await tenant.collection(coll).distinct("id", {"project_id": project_id})
        if not ids:
            continue
        async for row in tenant.media_files.find(
                {"context_type": rel_type, "context_id": {"$in": ids}},
                {"_id": 0, "id": 1, "context_type": 1, "context_id": 1, "relations": 1}):
            if has_active(row, rel_type, row["context_id"]):
                add(rel_type, row["id"])
    async for intake in tenant.ocr_invoice_intake.find(
            {"project_id": project_id, "media_id": {"$exists": True}},
            {"_id": 0, "media_id": 1}):
        add("ocrIntake", intake.get("media_id"))
    return by_type
