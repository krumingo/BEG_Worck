"""
RC90 WP-09 / CLAUDE.md §4 — the original is stored BEFORE any AI processing.

* :func:`load_original` reads a file the tenant already stored
  (``media_files`` row + the file on disk). AI on a receipt runs only on a
  ``file_id`` that resolves here, so the original always exists first.
* :func:`store_original` stores a photo that arrives as base64 (the asset
  recognition screens) as a ``media_files`` row + file, and only then is the
  photo handed to the AI.

``media_files`` is the existing file collection (FLOW-016 for the test = fields
on ``media_files``, WP-10). Fields written here: the existing ones plus
``sha256`` (new for rows written by this module; WP-10 owns the general
registry fields and duplicate detection).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from app.db import db
from app.services.media.registry import is_archived
from app.tenancy.data_access import TenantData

#: Same folder the existing upload routes write to (media.py, ocr_invoice.py).
UPLOAD_DIR = Path(os.environ.get("BEG_UPLOAD_DIR") or "/app/backend/uploads")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
_DATA_URL = re.compile(r"^data:([a-zA-Z0-9.+/-]+);base64,", re.IGNORECASE)
_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}


class OriginalNotFound(LookupError):
    """No stored original for this file id in this tenant."""


class OriginalArchived(OriginalNotFound):
    """The original is archived (FLOW-029): out of normal use, so AI does not read it."""


def _tenant(org_id: str) -> TenantData:
    return TenantData.for_resolved_org(db, org_id)


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


async def load_original(org_id: str, file_id: str) -> Dict[str, Any]:
    """``{"media": row, "content": bytes, "sha256": hex}`` of a stored original.

    The row is read in THIS tenant only; a file id of another tenant is
    :class:`OriginalNotFound`, as is a missing file on disk. An archived file is
    :class:`OriginalArchived` for every role — its content is not even opened."""
    if not file_id:
        raise OriginalNotFound("no file id")
    media = await _tenant(org_id).media_files.find_one(
        {"id": file_id, "org_id": org_id}, {"_id": 0})
    if not media:
        raise OriginalNotFound("unknown file id")
    if is_archived(media):
        raise OriginalArchived("archived file")
    name = str(media.get("stored_filename") or "")
    if not _SAFE_NAME.match(name):
        raise OriginalNotFound("stored file name is not a plain file name")
    path = UPLOAD_DIR / name
    if not path.is_file():
        raise OriginalNotFound("stored file is missing")
    content = path.read_bytes()
    return {"media": media, "content": content, "sha256": sha256_hex(content)}


def decode_base64_image(data: str) -> bytes:
    raw = (data or "").strip()
    m = _DATA_URL.match(raw)
    if m:
        raw = raw[m.end():]
    try:
        return base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid base64 image") from exc


async def store_original(user: Dict[str, Any], content: bytes, *, context_type: str,
                         media_type: Optional[str] = None,
                         filename: Optional[str] = None) -> Dict[str, Any]:
    """Store one original photo for the user's tenant; returns the ``media_files`` row."""
    from app.services.ai.provider import sniff_image_type
    org_id = user["org_id"]
    mt = media_type or sniff_image_type(content[:16]) or "application/octet-stream"
    file_id = str(uuid.uuid4())
    stored = "%s.%s" % (file_id, _EXT.get(mt, "bin"))
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    (UPLOAD_DIR / stored).write_bytes(content)
    now = datetime.now(timezone.utc).isoformat()
    row = {
        "id": file_id, "org_id": org_id, "owner_user_id": user.get("id"),
        "filename": filename or stored, "stored_filename": stored,
        "url": "/api/media/file/%s" % stored, "content_type": mt,
        "file_size": len(content), "sha256": sha256_hex(content),
        "context_type": context_type, "context_id": file_id, "created_at": now,
    }
    await _tenant(org_id).media_files.insert_one(dict(row))
    return row
