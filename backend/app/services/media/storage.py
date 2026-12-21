"""
RC90 WP-10 — where the original bytes of a media file live (FLOW-016, FLOW-029).

Interim store: the local upload directory the app always used (``/app/backend/uploads``),
overridable with ``MEDIA_UPLOAD_DIR``; the older ``BEG_UPLOAD_DIR`` works when only it is
set. The AI reader (``services/ai/files.py``) uses the same :func:`upload_dir` (BOT6-11).
The customer-managed Storage Provider of FLOW-016 / CLAUDE.md §4 is W0-06 and is decided
after the test (plan part D, row 17).

Rules kept here:
  * the original is written ONCE, before any AI/OCR reads it (CLAUDE.md §4);
  * nothing in this module removes a file: archive keeps the bytes (FLOW-029 §Статуси);
  * a stored name never carries a path (no ``/``, ``\\``, ``..``), and the resolved path
    must stay inside the upload directory.
"""
import hashlib
import os
from pathlib import Path
from typing import Optional

UPLOAD_DIR_ENV = "MEDIA_UPLOAD_DIR"
OLD_UPLOAD_DIR_ENV = "BEG_UPLOAD_DIR"
DEFAULT_UPLOAD_DIR = "/app/backend/uploads"


def upload_dir() -> Path:
    return Path(os.environ.get(UPLOAD_DIR_ENV) or os.environ.get(OLD_UPLOAD_DIR_ENV)
                or DEFAULT_UPLOAD_DIR)


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def safe_path(stored_filename: str) -> Optional[Path]:
    """The on-disk path of a stored name, or None for anything that is not a bare name."""
    name = str(stored_filename or "")
    if not name or "/" in name or "\\" in name or ".." in name or name.startswith("."):
        return None
    root = upload_dir().resolve()
    path = (root / name).resolve()
    if path.parent != root:
        return None
    return path


def write_original(stored_filename: str, content: bytes) -> Path:
    """Write the original once (temp file + rename). An existing file is never overwritten."""
    path = safe_path(stored_filename)
    if path is None:
        raise ValueError("invalid stored filename")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as fh:
        fh.write(content)
    os.replace(tmp, path)
    return path


# Magic bytes → the type the content really is (the declared Content-Type must match).
def sniff(content: bytes) -> Optional[str]:
    head = content[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"hevc", b"heim", b"heis",
                                               b"mif1", b"msf1"):
        return "image/heic"
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    return None


EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
              "image/heic": "heic", "application/pdf": "pdf"}
