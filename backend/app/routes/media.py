"""
Routes - Media (Photos and files).

RC90 WP-10 (FLOW-016 interim register on ``media_files``, FLOW-029 archive):
  * upload: SHA-256 of the original, sniffed type, duplicate per tenant → the SAME file_id;
  * one file → many records (``relations[]``), unlink removes ONE relation;
  * category / tags (Master Data list) / status, mass tagging;
  * "delete" = archive with a reason, an Idempotency-Key and an AuditEvent; the bytes and
    the row stay; the Owner restores (Р83, Р88);
  * the project gallery (every photo of the project, whatever record brought it).
See ``app/services/media/registry.py`` for the fields.
"""
from fastapi import APIRouter, Body, Depends, Header, HTTPException, UploadFile, File, Form, Query
from fastapi.responses import FileResponse
from typing import Any, Dict, List, Optional
import re
import uuid
from pathlib import Path

from pydantic import BaseModel

from app.db import db
from app.tenancy import project_team
from app.deps.auth import get_current_user, can_manage_project, can_read_project
from app.deps.media_acl import (enforce_media_access, enforce_context_access, MEDIA_CONTEXT_TYPES,
                                check_media_access, sees_money_file)
from app.services.media import registry as reg
from app.services.media import storage
from app.services.media import taxonomy as tx
from app.tenancy.data_access import TenantData, resolve_owner_by_unique_key

router = APIRouter(tags=["Media"])

# ── Constants ──────────────────────────────────────────────────────

# Photos (also the offline photo guard: services/offline_sync_handlers.py imports these)
ALLOWED_MEDIA_TYPES = list(tx.PHOTO_TYPES)
# RC90 WP-10: a document (a PDF invoice / protocol) may be uploaded too — never offline
ALLOWED_FILE_TYPES = ALLOWED_MEDIA_TYPES + list(tx.DOCUMENT_TYPES)
MAX_MEDIA_SIZE_MB = 10
ADMIN_ROLES = ("Admin", "Owner")


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)


class MediaLinkRequest(BaseModel):
    media_id: str
    context_type: str
    context_id: str


class MediaUnlinkRequest(BaseModel):
    context_type: str
    context_id: str
    reason: str


class MediaPatch(BaseModel):
    category: Optional[str] = None
    tags: Optional[List[str]] = None
    status: Optional[str] = None
    comment: Optional[str] = None


class MediaBulkTag(BaseModel):
    file_ids: List[str]
    add: List[str] = []
    remove: List[str] = []


class MediaTagList(BaseModel):
    tags: List[Dict[str, Any]]


def _archived_refusal() -> HTTPException:
    return reg.refuse(410, "MEDIA_ARCHIVED", "Файлът е архивиран")


async def _load(tenant: TenantData, media_id: str, session=None) -> Dict[str, Any]:
    kw = {} if session is None else {"session": session}
    row = await tenant.media_files.find_one({"id": media_id}, {"_id": 0}, **kw)
    if not row:
        raise HTTPException(status_code=404, detail="Media file not found")
    return (await reg.with_money(tenant, [row], session))[0]


async def _manages_a_related_project(user: dict, row: dict) -> bool:
    if user["role"] in ADMIN_ROLES:
        return True
    if user["role"] != "SiteManager":
        return False
    if row["_money"] and user["id"] not in reg.uploaders(row):
        return False        # BOT6-03: he does not see the receipt, so he cannot re-label it
    for pid in {r.get("project_id") for r in reg.active_relations(row)} - {None}:
        if await can_manage_project(user, pid):
            return True
    return False


async def _may_edit(user: dict, row: dict) -> bool:
    """Category / tags / comment: the uploader, a manager of a related project, Admin/Owner."""
    if user.get("role") == "Viewer":
        return False
    return user["id"] in reg.uploaders(row) or await _manages_a_related_project(user, row)


def _upload_problem(content_type: str, content: bytes) -> Optional[HTTPException]:
    if content_type not in ALLOWED_FILE_TYPES:
        return HTTPException(status_code=400, detail={
            "error_code": "INVALID_FILE_TYPE",
            "message": f"File type not allowed. Allowed: {ALLOWED_FILE_TYPES}"})
    if len(content) > MAX_MEDIA_SIZE_MB * 1024 * 1024:
        return HTTPException(status_code=400, detail={
            "error_code": "FILE_TOO_LARGE",
            "message": f"File size exceeds {MAX_MEDIA_SIZE_MB}MB limit"})
    if not content:
        return HTTPException(status_code=400, detail={"error_code": "FILE_EMPTY",
                                                      "message": "Файлът е празен"})
    sniffed = storage.sniff(content)
    # HEIC brands vary; a HEIC we cannot recognise is still accepted as declared
    if sniffed != content_type and not (content_type == "image/heic" and sniffed is None):
        return HTTPException(status_code=400, detail={
            "error_code": "FILE_CONTENT_MISMATCH",
            "message": "Съдържанието на файла не отговаря на вида му"})
    return None


def _upload_answer(row: dict, duplicate: bool) -> dict:
    view = reg.file_view(row, full=False)
    return {"id": row["id"], "file_id": view["file_id"], "url": row.get("url"),
            "filename": row.get("filename"), "file_size": view["size"], "size": view["size"],
            "mime_type": view["mime_type"], "sha256": row.get("sha256"),
            "context_type": row.get("context_type"), "context_id": row.get("context_id"),
            "category": view["category"], "tags": view["tags"], "status": view["status"],
            "duplicate": duplicate}


# ── Routes ─────────────────────────────────────────────────────────

@router.post("/media/upload")
async def upload_media(
    file: UploadFile = File(...),
    context_type: str = Form(None),
    context_id: str = Form(None),
    category: str = Form(None),
    tags: str = Form(None),
    comment: str = Form(None),
    user: dict = Depends(get_current_user)
):
    """Upload a photo or a PDF. The same bytes in the same tenant → the same ``file_id``
    (``duplicate: true``); a given context becomes one more relation of that file."""
    tenant = _tenant(user)
    org_id = user["org_id"]

    # Р83: the Viewer only looks
    if user.get("role") == "Viewer":
        raise HTTPException(status_code=403, detail={"error_code": "MEDIA_UPLOAD_FORBIDDEN",
                                                     "message": "Нямате право да качвате снимки"})
    # ── Validate context access BEFORE processing file ─────────────────
    if context_type and context_id:
        if context_type not in MEDIA_CONTEXT_TYPES:
            raise HTTPException(status_code=400, detail={
                "error_code": "INVALID_CONTEXT_TYPE",
                "message": f"Invalid context type. Allowed: {MEDIA_CONTEXT_TYPES}",
            })
        await enforce_context_access(user, context_type, context_id)
    elif context_type or context_id:
        raise HTTPException(status_code=400, detail={
            "error_code": "INCOMPLETE_CONTEXT",
            "message": "Both context_type and context_id must be provided together",
        })
    if category is not None and category not in tx.CATEGORIES:
        raise reg.refuse(400, "MEDIA_CATEGORY_UNKNOWN", "Непозната категория")
    tag_codes = await reg.resolve_tags(tenant, (tags or "").split(",")) if tags else []
    note = (comment or "").strip()[:500] or None

    content_type = (file.content_type or "").lower()
    content = await file.read()
    problem = _upload_problem(content_type, content)
    if problem:
        raise problem

    sha = storage.sha256_hex(content)

    async def duplicate_of(existing: dict) -> dict:
        if reg.is_archived(existing):
            raise reg.refuse(409, "MEDIA_DUPLICATE_ARCHIVED",
                             "Същият файл вече е качен и е архивиран — Собственикът може да го върне",
                             file_id=reg.file_id_of(existing))
        mid = existing["id"]

        async def work(s):
            row = await _load(tenant, mid, s)
            now = reg.now_iso()
            upd: Dict[str, Any] = {"$set": {"updated_at": now}}
            if user["id"] not in reg.uploaders(row):
                upd["$addToSet"] = {"also_uploaded_by": user["id"]}
            await tenant.media_files.update_one({"id": mid}, upd, session=s)
            await reg.audit(s, user, action="media.file.duplicate_upload", media_id=mid,
                            reason=None, diff={"sha256": sha, "context_type": context_type,
                                               "context_id": context_id})
            if context_type and context_id:
                await reg.link_file(user, mid, context_type, context_id, session=s,
                                    check_access=False)
            return await _load(tenant, mid, s)

        return _upload_answer(await reg.in_transaction(work), True)

    existing = await tenant.media_files.find_one({"sha256": sha}, {"_id": 0})
    if existing:
        return await duplicate_of(existing)

    mime = storage.sniff(content) or content_type
    media_id = str(uuid.uuid4())
    filename = f"{media_id}.{storage.EXTENSIONS.get(mime, 'bin')}"
    # the original first (CLAUDE.md §4), after every check passed
    storage.write_original(filename, content)
    file_url = f"/api/media/file/{filename}"
    now = reg.now_iso()
    relations = []
    if context_type and context_id:
        pid = await reg.resolve_project(tenant, context_type, context_id)
        relations.append(reg.new_relation(context_type, context_id, pid, user, now))
    media = {
        "id": media_id,
        "file_id": media_id,
        "org_id": org_id,
        "owner_user_id": user["id"],
        "filename": file.filename,
        "stored_filename": filename,
        "url": file_url,
        "content_type": content_type,
        "mime_type": mime,
        "file_size": len(content),
        "size": len(content),
        "sha256": sha,
        "context_type": context_type,
        "context_id": context_id,
        "relations": relations,
        "category": category or tx.DEFAULT_CATEGORY,
        "tags": tag_codes,
        "status": tx.STATUS_UPLOADED,
        "comment": note,
        "created_at": now,
    }

    async def work(s):
        await tenant.media_files.insert_one(dict(media), session=s)
        await reg.audit(s, user, action="media.file.upload", media_id=media_id, reason=None,
                        diff={"sha256": sha, "size": len(content), "mime_type": mime,
                              "context_type": context_type, "context_id": context_id,
                              "category": media["category"]})
        return media

    try:
        row = await reg.in_transaction(work)
    except Exception as exc:  # the unique (org_id, sha256) index: a parallel same upload won
        if "duplicate key" not in str(exc).lower() and "E11000" not in str(exc):
            raise
        existing = await tenant.media_files.find_one({"sha256": sha}, {"_id": 0})
        if not existing:
            raise
        return await duplicate_of(existing)
    return _upload_answer(row, False)


@router.post("/media/link")
async def link_media(data: MediaLinkRequest, user: dict = Depends(get_current_user)):
    """Link an existing file to one more record (a new relation; the old ones stay)."""
    tenant = _tenant(user)

    if data.context_type not in MEDIA_CONTEXT_TYPES:
        raise HTTPException(status_code=400, detail={
            "error_code": "INVALID_CONTEXT_TYPE",
            "message": f"Invalid context type. Allowed: {MEDIA_CONTEXT_TYPES}",
        })
    media = await _load(tenant, data.media_id)
    if user.get("role") == "Viewer":
        raise HTTPException(status_code=403, detail="Viewer cannot link media")
    # The uploader (also of the same bytes) or Admin/Owner links; legacy: no owner → admin
    owner_user_id = media.get("owner_user_id")
    if not owner_user_id:
        if user["role"] not in ADMIN_ROLES:
            raise HTTPException(status_code=403, detail="Media has no owner; only admin can link")
    elif user["id"] not in reg.uploaders(media) and user["role"] not in ADMIN_ROLES:
        raise HTTPException(status_code=403, detail="Not authorized to link this media")

    view = await reg.link_file(user, data.media_id, data.context_type, data.context_id)
    return {"id": data.media_id, "file_id": view["file_id"],
            "context_type": data.context_type, "context_id": data.context_id,
            "linked": True, "relations": [r for r in view["relations"] if not r.get("removed_at")]}


@router.post("/media/{media_id}/unlink")
async def unlink_media(media_id: str, data: MediaUnlinkRequest,
                       user: dict = Depends(get_current_user)):
    """Remove ONE relation (FLOW-016 §Премахване). The file and its other links stay."""
    tenant = _tenant(user)
    from app.services import project_lifecycle as lifecycle
    why = lifecycle.require_reason(data.reason)
    row = await _load(tenant, media_id)
    if reg.is_archived(row) and user["role"] not in ADMIN_ROLES:
        raise _archived_refusal()
    if not (user["id"] in reg.uploaders(row) or await _manages_a_related_project(user, row)):
        raise HTTPException(status_code=403, detail={"error_code": "MEDIA_ACCESS_DENIED",
                                                     "reason": "Only the uploader or a manager unlinks"})
    view = await reg.unlink_file(user, media_id, data.context_type, data.context_id, why)
    return {"id": media_id, "file_id": view["file_id"], "unlinked": True,
            "relations": [r for r in view["relations"] if not r.get("removed_at")]}


@router.get("/media/taxonomy")
async def media_taxonomy(user: dict = Depends(get_current_user)):
    """Categories, statuses, relation types and the tenant's tag list for the screens."""
    tenant = _tenant(user)
    return {
        "categories": [{"code": k, "label": v} for k, v in tx.CATEGORIES.items()],
        "statuses": [{"code": k, "label": v, "settable": k in tx.SETTABLE_STATUSES}
                     for k, v in tx.STATUSES.items()],
        "relation_types": [{"code": k, "label": v["label"]} for k, v in tx.RELATION_TYPES.items()],
        "tags": await reg.tag_list(tenant),
        "photo_types": ALLOWED_MEDIA_TYPES, "file_types": ALLOWED_FILE_TYPES,
        "max_size_mb": MAX_MEDIA_SIZE_MB,
    }


@router.get("/media/tags")
async def get_media_tags(user: dict = Depends(get_current_user)):
    return {"tags": await reg.tag_list(_tenant(user))}


@router.put("/media/tags")
async def put_media_tags(data: MediaTagList, user: dict = Depends(get_current_user)):
    """The tenant's tag list (Master Data: code, label, aliases). Admin/Owner."""
    if user["role"] not in ADMIN_ROLES:
        raise HTTPException(status_code=403, detail="Only Admin/Owner manage the tag list")
    tenant = _tenant(user)
    tags = reg.validate_tag_list(data.tags)
    before = await reg.tag_list(tenant)

    async def work(s):
        await tenant.settings.update_one(
            {"key": reg.TAGS_SETTINGS_KEY},
            {"$set": {"tags": tags, "updated_at": reg.now_iso(), "updated_by": user["id"]}},
            upsert=True, session=s)
        await reg.audit(s, user, action="media.tags.update", media_id=reg.TAGS_SETTINGS_KEY,
                        reason=None, diff={"before": [t.get("code") for t in before],
                                           "after": [t["code"] for t in tags]})
        return {"tags": tags}

    return await reg.in_transaction(work)


@router.get("/media/gallery")
async def project_gallery(
    project_id: str,
    category: Optional[str] = None,
    status: Optional[str] = None,
    tag: Optional[str] = None,
    relation_type: Optional[str] = None,
    uploaded_by: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    include_archived: bool = False,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: dict = Depends(get_current_user),
):
    """Every photo / file of a project, whatever record brought it (project, report,
    delivery, receipt, …). Receipt / invoice files only for a finance role, their uploader or
    the buyer of that receipt (В8), also when the file is linked to the project itself. Archived files only for Admin/Owner and only on request."""
    if not await can_read_project(user, project_id):
        raise HTTPException(status_code=403, detail={"error_code": "PROJECT_ACCESS_DENIED",
                                                     "reason": "No access to this project"})
    tenant = _tenant(user)
    by_type = await reg.project_file_ids(tenant, project_id)
    via: Dict[str, List[str]] = {}
    for t, ids in by_type.items():
        for mid in ids:
            via.setdefault(mid, []).append(t)
    if not via:
        return {"items": [], "total": 0, "counts": {"category": {}, "status": {}}}
    flt: Dict[str, Any] = {"id": {"$in": list(via)}}
    if not (include_archived and user["role"] in ADMIN_ROLES):
        flt["status"] = {"$ne": tx.STATUS_ARCHIVED}
    rows = await tenant.media_files.find(flt, {"_id": 0}).sort("created_at", -1).to_list(5000)

    visible = []
    for row in await reg.with_money(tenant, rows):
        if row["_money"] and not sees_money_file(user, row):
            continue
        view = reg.file_view(row, full=user["role"] in ADMIN_ROLES)
        view["via"] = sorted(set(via.get(row["id"], [])))
        visible.append(view)

    counts: Dict[str, Dict[str, int]] = {"category": {}, "status": {}}
    for v in visible:
        counts["category"][v["category"]] = counts["category"].get(v["category"], 0) + 1
        counts["status"][v["status"]] = counts["status"].get(v["status"], 0) + 1

    def keep(v):
        if category and v["category"] != category:
            return False
        if status and v["status"] != status:
            return False
        if tag and tag not in v["tags"]:
            return False
        if relation_type and relation_type not in v["via"]:
            return False
        if uploaded_by and v.get("owner_user_id") != uploaded_by:
            return False
        day = str(v.get("created_at") or "")[:10]
        if date_from and day < date_from:
            return False
        if date_to and day > date_to:
            return False
        return True

    items = [v for v in visible if keep(v)]
    page = items[offset:offset + limit]
    owner_ids = list({v.get("owner_user_id") for v in page} - {None})
    names = {}
    if owner_ids:
        async for u in tenant.users.find({"id": {"$in": owner_ids}},
                                         {"_id": 0, "id": 1, "first_name": 1, "last_name": 1}):
            names[u["id"]] = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
    for v in page:
        v["owner_user_name"] = names.get(v.get("owner_user_id"), "")
    return {"items": page, "total": len(items), "counts": counts}


@router.post("/media/bulk-tag")
async def bulk_tag(data: MediaBulkTag, user: dict = Depends(get_current_user)):
    """Mass tagging (FLOW-029 „масово тагване“): all files or none."""
    tenant = _tenant(user)
    if not data.file_ids or len(data.file_ids) > 500:
        raise reg.refuse(400, "MEDIA_BULK_INVALID", "Изберете от 1 до 500 файла")
    add = await reg.resolve_tags(tenant, data.add)
    remove = await reg.resolve_tags(tenant, data.remove)
    rows = []
    for mid in dict.fromkeys(data.file_ids):
        row = await _load(tenant, mid)
        if reg.is_archived(row):
            raise _archived_refusal()
        if not await _may_edit(user, row):
            raise HTTPException(status_code=403, detail={"error_code": "MEDIA_ACCESS_DENIED",
                                                         "reason": "Cannot tag this file",
                                                         "media_id": mid})
        rows.append(row)

    async def work(s):
        now = reg.now_iso()
        changed = []
        for row in rows:
            before = list(row.get("tags") or [])
            after = [t for t in before if t not in remove] + [t for t in add
                                                             if t not in before and t not in remove]
            if after == before:
                continue
            await tenant.media_files.update_one({"id": row["id"]},
                                                {"$set": {"tags": after, "updated_at": now}},
                                                session=s)
            await reg.audit(s, user, action="media.file.update", media_id=row["id"],
                            reason=None, diff={"before": {"tags": before},
                                               "after": {"tags": after}, "bulk": True})
            changed.append(row["id"])
        return {"changed": changed, "count": len(changed)}

    return await reg.in_transaction(work)


@router.patch("/media/{media_id}")
async def patch_media(media_id: str, data: MediaPatch, user: dict = Depends(get_current_user)):
    """Category, tags, comment (uploader / manager / Admin-Owner); status (manager /
    Admin-Owner). „Архивирана“ is not set here — use archive."""
    tenant = _tenant(user)
    row = await _load(tenant, media_id)
    if reg.is_archived(row):
        raise _archived_refusal() if user["role"] not in ADMIN_ROLES else \
            reg.refuse(409, "MEDIA_ARCHIVED", "Файлът е архивиран — първо го върнете")
    if not await _may_edit(user, row):
        raise HTTPException(status_code=403, detail={"error_code": "MEDIA_ACCESS_DENIED",
                                                     "reason": "Cannot edit this file"})
    changes: Dict[str, Any] = {}
    if data.category is not None:
        if data.category not in tx.CATEGORIES:
            raise reg.refuse(400, "MEDIA_CATEGORY_UNKNOWN", "Непозната категория")
        changes["category"] = data.category
    if data.tags is not None:
        changes["tags"] = await reg.resolve_tags(tenant, data.tags)
    if data.comment is not None:
        changes["comment"] = data.comment.strip()[:500] or None
    if data.status is not None:
        if data.status not in tx.SETTABLE_STATUSES:
            raise reg.refuse(400, "MEDIA_STATUS_INVALID",
                             "Непознат статус (архивиране — с бутона „Архивирай“)")
        if not await _manages_a_related_project(user, row):
            raise HTTPException(status_code=403, detail={
                "error_code": "MEDIA_STATUS_FORBIDDEN",
                "reason": "Only a manager of the project or Admin/Owner sets the status"})
        changes["status"] = data.status
    if not changes:
        return reg.file_view(row, full=user["role"] in ADMIN_ROLES)
    before = {k: reg.file_view(row).get(k) for k in changes}

    async def work(s):
        await tenant.media_files.update_one({"id": media_id},
                                            {"$set": {**changes, "updated_at": reg.now_iso()}},
                                            session=s)
        await reg.audit(s, user, action="media.file.update", media_id=media_id, reason=None,
                        diff={"before": before, "after": changes})
        return await _load(tenant, media_id, s)

    return reg.file_view(await reg.in_transaction(work), full=user["role"] in ADMIN_ROLES)


async def _archive(media_id: str, reason: Optional[str], user: dict,
                   idempotency_key: Optional[str]) -> dict:
    """FLOW-029: „изтриване“ = архивиране. The row and the bytes stay; status, reason, who
    and when are written with the AuditEvent ``media.file.archive`` in one transaction.
    A file linked to a record (in use, Р83) is archived only by the Owner."""
    from app.services import project_lifecycle as lifecycle
    tenant = _tenant(user)
    key = lifecycle.require_key(idempotency_key)
    why = lifecycle.require_reason(reason)

    async def work(session):
        row = await _load(tenant, media_id, session)
        await enforce_media_access(user, row, action="delete")
        if reg.is_archived(row):
            raise reg.refuse(409, "MEDIA_ALREADY_ARCHIVED", "Файлът вече е архивиран")
        if reg.in_use(row) and user["role"] != "Owner":
            raise reg.refuse(409, "MEDIA_IN_USE", "Файлът е свързан със запис — архивира го само Собственикът",
                             relations=[{"type": r.get("type"), "id": r.get("id")}
                                        for r in reg.active_relations(row)])
        now = reg.now_iso()
        before = row.get("status") or tx.STATUS_UPLOADED
        res = await tenant.media_files.update_one(
            {"id": media_id, "status": {"$ne": tx.STATUS_ARCHIVED}},
            {"$set": {"status": tx.STATUS_ARCHIVED, "status_before_archive": before,
                      "archive_reason": why, "archived_at": now, "archived_by": user["id"],
                      "updated_at": now}}, session=session)
        if res.matched_count != 1:
            raise reg.refuse(409, "MEDIA_ALREADY_ARCHIVED", "Файлът вече е архивиран")
        await reg.audit(session, user, action="media.file.archive", media_id=media_id,
                        reason=why, key=key,
                        diff={"before": {"status": before}, "after": {"status": tx.STATUS_ARCHIVED},
                              "in_use": reg.in_use(row)})
        return {"ok": True, "archived": media_id, "id": media_id, "status": tx.STATUS_ARCHIVED}

    return await lifecycle.keyed_transaction(user, key, "media.file.archive",
                                             {"media_id": media_id, "reason": why}, work)


@router.post("/media/{media_id}/archive")
async def archive_media(media_id: str, body: Optional[dict] = Body(None),
                        user: dict = Depends(get_current_user),
                        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    return await _archive(media_id, (body or {}).get("reason"), user, idempotency_key)


@router.post("/media/{media_id}/restore")
async def restore_media(media_id: str, body: Optional[dict] = Body(None),
                        user: dict = Depends(get_current_user),
                        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Р88: only the Owner returns an archived file, with a reason and an AuditEvent."""
    from app.services import project_lifecycle as lifecycle
    if user["role"] != "Owner":
        raise HTTPException(status_code=403, detail={"error_code": "MEDIA_RESTORE_OWNER_ONLY",
                                                     "reason": "Only the Owner restores a file"})
    tenant = _tenant(user)
    key = lifecycle.require_key(idempotency_key)
    why = lifecycle.require_reason((body or {}).get("reason"))

    async def work(session):
        row = await _load(tenant, media_id, session)
        if not reg.is_archived(row):
            raise reg.refuse(409, "MEDIA_NOT_ARCHIVED", "Файлът не е архивиран")
        now = reg.now_iso()
        back = row.get("status_before_archive") or tx.STATUS_UPLOADED
        res = await tenant.media_files.update_one(
            {"id": media_id, "status": tx.STATUS_ARCHIVED},
            {"$set": {"status": back, "restored_at": now, "restored_by": user["id"],
                      "restore_reason": why, "updated_at": now}}, session=session)
        if res.matched_count != 1:
            raise reg.refuse(409, "MEDIA_NOT_ARCHIVED", "Файлът не е архивиран")
        await reg.audit(session, user, action="media.file.restore", media_id=media_id,
                        reason=why, key=key,
                        diff={"before": {"status": tx.STATUS_ARCHIVED}, "after": {"status": back}})
        return {"ok": True, "restored": media_id, "id": media_id, "status": back}

    return await lifecycle.keyed_transaction(user, key, "media.file.restore",
                                             {"media_id": media_id, "reason": why}, work)


@router.get("/media/{media_id}")
async def get_media(media_id: str, user: dict = Depends(get_current_user)):
    """Get media file metadata"""
    tenant = _tenant(user)
    media = await _load(tenant, media_id)
    # FG-558: an archived file's metadata is for Admin/Owner only
    if reg.is_archived(media) and user["role"] not in ADMIN_ROLES:
        raise _archived_refusal()

    # ACL check: enforces org isolation, owner/admin access, and context-based rules
    await enforce_media_access(user, media, action="meta")

    out = reg.file_view(media, full=user["role"] in ADMIN_ROLES)
    owner_user_id = media.get("owner_user_id")
    if owner_user_id:
        owner = await tenant.users.find_one({"id": owner_user_id}, {"_id": 0, "first_name": 1, "last_name": 1})
        out["owner_user_name"] = f"{owner.get('first_name', '')} {owner.get('last_name', '')}".strip() if owner else ""
    else:
        out["owner_user_name"] = "(unknown)"
    return out


async def _is_current_avatar(tenant: TenantData, filename: str) -> bool:
    """Does somebody of this firm carry this file as their photo now? The address is kept as
    ``/api/media/avatar/<name>`` or, by the older screens, ``/api/media/file/<name>`` (also
    with the host in front); ``employee_profiles`` is the fallback of the technician screens."""
    carries = {"avatar_url": {"$regex": "/%s$" % re.escape(filename)}}
    for coll in ("users", "employee_profiles"):
        if await tenant.collection(coll).find_one(carries, {"_id": 0, "org_id": 1}):
            return True
    return False


@router.get("/media/avatar/{filename}")
async def serve_avatar(filename: str):
    """Serve avatar/profile image without auth (public).

    fix-10b: only the photo somebody of that firm carries NOW (``avatar_url``). A replaced
    photo, or any other photo, is not served here: it stays behind ``/media/file`` for its
    uploader, the person and Admin/Owner. The address of the current photo is still open
    without a login (FG-540, #91) — moving every avatar screen to an authenticated image is
    outside this package."""
    file_path = storage.safe_path(filename)
    if file_path is None:
        raise HTTPException(status_code=400, detail="Invalid filename")
    # BOT6-03: this address asks for no login, so it must not be a way around the rule for
    # receipts — a receipt / an invoice / a document is never an avatar
    owner, row = await resolve_owner_by_unique_key(
        db, "media_files", "stored_filename", filename, {"_id": 0})
    if not row or reg.is_archived(row) or not await _is_current_avatar(owner, filename):
        raise HTTPException(status_code=404, detail="File not found")
    row = (await reg.with_money(owner, [row]))[0]
    mime = str(row.get("mime_type") or row.get("content_type") or "")
    if row["_money"] or mime in tx.DOCUMENT_TYPES:
        raise HTTPException(status_code=404, detail="File not found")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(file_path, media_type="image/jpeg")


@router.get("/media/file/{filename}")
async def serve_media_file(filename: str, user: dict = Depends(get_current_user)):
    """Serve media file content"""
    tenant = _tenant(user)
    # ── Path traversal protection (bare name, resolved inside the upload directory) ──
    file_path = storage.safe_path(filename)
    if file_path is None:
        raise HTTPException(status_code=400, detail="Invalid filename")

    media = await tenant.media_files.find_one({"stored_filename": filename}, {"_id": 0})
    if not media:
        raise HTTPException(status_code=404, detail="Media not found or access denied")
    if reg.is_archived(media) and user["role"] not in ADMIN_ROLES:
        raise _archived_refusal()

    # Enforce context-based ACL for download action
    await enforce_media_access(user, media, action="download")

    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(file_path, media_type=media.get("mime_type") or media.get("content_type")
                        or "application/octet-stream")


@router.get("/media")
async def list_media(
    context_type: Optional[str] = None,
    context_id: Optional[str] = None,
    include_archived: bool = False,
    user: dict = Depends(get_current_user)
):
    """List media files for the organization, optionally filtered by context (the old
    single link or any active relation). Archived files: Admin/Owner, on request."""
    tenant = _tenant(user)
    org_id = user["org_id"]
    user_id = user["id"]
    user_role = user["role"]

    # BOT6-02: the photo a receipt names in ``media_id`` is a file of that receipt
    held: List[Dict[str, Any]] = []
    if context_type == "ocrIntake":
        held = [{"id": {"$in": [i for i in await tenant.ocr_invoice_intake.distinct(
            "media_id", {"id": context_id} if context_id else {}) if i]}}]

    clauses: List[Dict[str, Any]] = []
    if context_type and context_id:
        clauses.append({"$or": [
            {"context_type": context_type, "context_id": context_id},
            {"relations": {"$elemMatch": {"type": context_type, "id": context_id,
                                          "removed_at": {"$exists": False}}}}] + held})
    elif context_type:
        clauses.append({"$or": [{"context_type": context_type},
                                {"relations.type": context_type}] + held})
    elif context_id:
        clauses.append({"$or": [{"context_id": context_id}, {"relations.id": context_id}]})
    if not (include_archived and user_role in ADMIN_ROLES):
        clauses.append({"status": {"$ne": tx.STATUS_ARCHIVED}})
    if user_role not in ADMIN_ROLES and user_role != "SiteManager" and not context_id:
        # Technician/Driver/Accountant without a record: their own uploads
        clauses.append({"$or": [{"owner_user_id": user_id}, {"also_uploaded_by": user_id}]})
    query: Dict[str, Any] = {"$and": clauses} if clauses else {}

    media_list = await tenant.media_files.find(query, {"_id": 0}).sort("created_at", -1).to_list(200)

    media_list = await reg.with_money(tenant, media_list)
    if user_role in ADMIN_ROLES:
        return [reg.file_view(m) for m in media_list[:100]]

    # ── Post-filter for ACL compliance ─────────────────────────────────
    # Old rows (one link, no relations[]): the batch-prefetched fast check, no N+1.
    # Rows with relations[] and receipts (В8): the full check.
    context_ids_by_type: Dict[str, set] = {}
    for media in media_list:
        if media.get("relations"):
            continue
        ctx_type, ctx_id = media.get("context_type"), media.get("context_id")
        if ctx_type and ctx_id:
            context_ids_by_type.setdefault(ctx_type, set()).add(ctx_id)

    prefetched: Dict[str, Any] = {}
    user_project_ids = set()
    # W0-03E-A2: one relation accessor; the tenant predicate is applied last.
    team_memberships = await project_team.user_rows(
        project_team.tenant_for_org(db, org_id), user_id, {"_id": 0, "project_id": 1},
        active_only=False, limit=500)
    for tm in team_memberships:
        user_project_ids.add(tm.get("project_id"))

    for ctx, coll, fields in (("workReport", "work_reports", {"user_id": 1}),
                              ("delivery", "deliveries", {"driver_user_id": 1}),
                              ("attendance", "attendance_entries", {"user_id": 1}),
                              ("machine", "machines", {})):
        if ctx in context_ids_by_type:
            rows = await tenant.collection(coll).find(
                {"id": {"$in": list(context_ids_by_type[ctx])}},
                {"_id": 0, "id": 1, "project_id": 1, **fields}).to_list(500)
            prefetched[ctx] = {r["id"]: r for r in rows}

    def check_access_fast(media: dict) -> bool:
        owner_user_id = media.get("owner_user_id")
        ctx_type = media.get("context_type")
        ctx_id = media.get("context_id")
        if owner_user_id == user_id:
            return True
        if not owner_user_id or not ctx_type or not ctx_id:
            return False
        if ctx_type == "workReport":
            report = prefetched.get("workReport", {}).get(ctx_id)
            return bool(report) and (report.get("user_id") == user_id
                                     or report.get("project_id") in user_project_ids)
        if ctx_type == "delivery":
            delivery = prefetched.get("delivery", {}).get(ctx_id)
            return bool(delivery) and (delivery.get("driver_user_id") == user_id
                                       or delivery.get("project_id") in user_project_ids)
        if ctx_type == "attendance":
            entry = prefetched.get("attendance", {}).get(ctx_id)
            return bool(entry) and (entry.get("user_id") == user_id or (
                user_role == "SiteManager" and entry.get("project_id") in user_project_ids))
        if ctx_type == "project":
            return ctx_id in user_project_ids
        if ctx_type == "profile":
            return ctx_id == user_id
        if ctx_type == "machine":
            machine = prefetched.get("machine", {}).get(ctx_id)
            return bool(machine) and machine.get("project_id") in user_project_ids
        if ctx_type == "message":
            return True
        return False

    filtered_list = []
    for media in media_list:
        if media.get("relations") or media["_money"]:
            allowed, _ = await check_media_access(user, media, action="meta")
        else:
            allowed = check_access_fast(media)
        if allowed:
            filtered_list.append(reg.file_view(media, full=False))
        if len(filtered_list) >= 100:
            break
    return filtered_list


@router.delete("/media/{media_id}")
async def delete_media(media_id: str, body: Optional[dict] = Body(None),
                       reason: Optional[str] = None,
                       user: dict = Depends(get_current_user),
                       idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """RC90 WP-10 (FLOW-029, CLAUDE.md §2 rule 9): DELETE never deletes — it ARCHIVES.

    Same as ``POST /media/{id}/archive``: a reason (body or ``?reason=``) and an
    Idempotency-Key are required; the row and the bytes stay."""
    why = (body or {}).get("reason") if (body or {}).get("reason") is not None else reason
    return await _archive(media_id, why, user, idempotency_key)
