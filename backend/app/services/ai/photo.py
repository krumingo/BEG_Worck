"""
RC90 WP-09 — recognition from photos that arrive as base64 (assets screens).

CLAUDE.md §4: the photos are stored as originals (``media_files`` + file)
BEFORE they go to the AI, and only when AI is available for the firm — with AI
off nothing is stored and the caller answers "AI не е настроен".
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.services.ai import provider
from app.services.ai.files import decode_base64_image, store_original

MAX_IMAGE_BYTES = 5 * 1024 * 1024


class PhotoNotSupported(ValueError):
    """Not a JPEG / PNG / GIF / WEBP photo of an accepted size."""


async def recognize_photos(user: Dict[str, Any], images_b64: List[str], *, feature: str,
                           system: str, text: str, context_type: str) -> Dict[str, Any]:
    """``{"data": <JSON object>, "file_ids": [...], "model_and_version": str}``.

    Raises :class:`provider.AINotConfigured`, :class:`PhotoNotSupported`,
    :class:`provider.AIProviderError` (incl. refusal) or ``ValueError`` (the
    answer is not a JSON object)."""
    cfg = await provider.require_ai(user.get("org_id"))
    decoded = []
    for b64 in images_b64:
        content = decode_base64_image(b64)
        mt = provider.sniff_image_type(content[:16])
        if mt not in provider.SUPPORTED_IMAGE_TYPES or len(content) > MAX_IMAGE_BYTES:
            raise PhotoNotSupported("unsupported photo")
        decoded.append((content, mt))
    file_ids: List[str] = []
    blocks: List[Dict[str, Any]] = []
    for content, mt in decoded:
        row = await store_original(user, content, context_type=context_type, media_type=mt)
        file_ids.append(row["id"])
        blocks.append(provider.image_block_from_bytes(content, mt))
    answer = await provider.complete(user.get("org_id"), user_id=user.get("id"), feature=feature,
                                     system=system, text=text, blocks=blocks,
                                     file_id=file_ids[0] if file_ids else None)
    return {"data": provider.parse_json_object(answer), "file_ids": file_ids,
            "model_and_version": provider.model_and_version(cfg["model"])}


def http_error(exc: Exception) -> Optional[tuple]:
    """(status, detail) for the expected failures of :func:`recognize_photos`."""
    if isinstance(exc, provider.AINotConfigured):
        return 503, provider.AI_NOT_CONFIGURED_MESSAGE
    if isinstance(exc, PhotoNotSupported):
        return 400, "Снимката трябва да е JPG, PNG или WEBP до 5 MB"
    if isinstance(exc, provider.AIProviderError):
        return 502, "AI е недостъпен, опитай пак или попълни ръчно"
    if isinstance(exc, ValueError):
        return 502, "AI отговори в невалиден формат, опитай пак"
    return None
