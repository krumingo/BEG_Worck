"""
RC90 WP-09 / Р76 — the ONE AI adapter: Anthropic (Claude), called directly
through the official ``anthropic`` Python SDK (exact version pinned in
``requirements.txt``). Nothing goes through Emergent any more (Р109).

Taken over from the SEC-03 draft (#90, ``app/services/ai_provider.py``) with
three changes for the test of RC90:

* key and model come from the firm's settings first (Р76), the server
  environment second (``app/services/ai/settings.py``);
* no ``ai_usage_ledger``: that collection is not in the allowlist (FLOW-050
  billing is after the test). Every call is still one AuditEvent with the
  token counts, which is what a later ledger can be rebuilt from;
* photos are allowed — every photo path stores the original first
  (``app/services/ai/files.py``, CLAUDE.md §4) and passes its ``file_id``.

Rules (CLAUDE.md §10, §16; FLOW-040 §4.4):

* Without key or model — or while the firm's switch is off (the default) —
  every AI function gets :class:`AINotConfigured` ("AI не е настроен"); the
  caller falls back to its manual / rule-based path, AI is never a single
  point of failure.
* The adapter never writes a business record. Callers return a proposal that a
  person confirms through the normal (permission-checked) write path.
* Text sent to the model is minimised: ЕГН and IBAN are replaced (Р92).
  Nothing of the request, the response or the key is logged.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from typing import Any, Callable, Dict, List, Optional

from app.db import db
from app.services.ai import settings as ai_settings
from app.services.ai.redact import REDACTED, redact_personal  # noqa: F401 (re-export)

logger = logging.getLogger(__name__)

PROVIDER = "anthropic"
AI_NOT_CONFIGURED_MESSAGE = "AI не е настроен"
DEFAULT_MAX_TOKENS = 4000
REQUEST_TIMEOUT_SECONDS = 90.0
#: Optional: ``ANTHROPIC_SERVER_FALLBACK=default`` turns on the server-side
#: refusal fallback (beta ``server-side-fallback-2026-07-01``) for models that
#: support it. Off by default: the model is configuration and not every model
#: accepts the parameter.
FALLBACK_ENV = "ANTHROPIC_SERVER_FALLBACK"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AINotConfigured(RuntimeError):
    """AI is not available for this call (no key / no model / firm switch off)."""

    def __init__(self, reason: str):
        super().__init__(AI_NOT_CONFIGURED_MESSAGE)
        self.reason = reason


class AIProviderError(RuntimeError):
    """The provider call failed. The message never carries request content or the key."""


class AIAuditFailed(AIProviderError):
    """The AuditEvent of a completed call could not be written: the result is not returned."""


class AIRefused(AIProviderError):
    """The model declined (``stop_reason == "refusal"``). Manual entry continues."""


# ── availability ───────────────────────────────────────────────────

async def require_ai(org_id: Optional[str]) -> Dict[str, Any]:
    """The resolved configuration, or :class:`AINotConfigured`."""
    if not org_id:
        raise AINotConfigured("no_tenant")
    cfg = await ai_settings.resolve(org_id)
    if not cfg["api_key"]:
        raise AINotConfigured("no_api_key")
    if not cfg["model"]:
        raise AINotConfigured("no_model")
    if not cfg["enabled"]:
        raise AINotConfigured("disabled_for_tenant")
    return cfg


async def availability(org_id: Optional[str]) -> Dict[str, Any]:
    try:
        await require_ai(org_id)
        return {"available": True, "reason": None}
    except AINotConfigured as exc:
        return {"available": False, "reason": exc.reason, "message": AI_NOT_CONFIGURED_MESSAGE}


def model_and_version(model: Optional[str]) -> str:
    """For AuditEvents (FLOW-040 §4.4): ``anthropic/<configured model>``."""
    return "%s/%s" % (PROVIDER, model or "unconfigured")


# ── content blocks ─────────────────────────────────────────────────

_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)
#: Image types the API accepts.
SUPPORTED_IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")


def sniff_image_type(head: bytes) -> Optional[str]:
    for magic, mt in _MAGIC:
        if head.startswith(magic):
            return mt
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def image_block_from_bytes(content: bytes, media_type: Optional[str] = None) -> Dict[str, Any]:
    mt = media_type or sniff_image_type(content[:16]) or "image/jpeg"
    return {"type": "image", "source": {"type": "base64", "media_type": mt,
                                        "data": base64.standard_b64encode(content).decode("ascii")}}


def pdf_block_from_bytes(content: bytes) -> Dict[str, Any]:
    return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                           "data": base64.standard_b64encode(content).decode("ascii")}}


# ── the call ──────────────────────────────────────────────────────

def _default_client_factory(api_key: str):
    try:
        import anthropic
    except ImportError as exc:  # the pinned SDK is part of requirements.txt
        raise AINotConfigured("sdk_missing") from exc
    return anthropic.AsyncAnthropic(api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS, max_retries=2)


#: Replaced by tests with a fake; production uses the official SDK. Tests never
#: reach Anthropic.
client_factory: Callable[[str], Any] = _default_client_factory


def _usage(response) -> Dict[str, int]:
    u = getattr(response, "usage", None)

    def _n(name):
        try:
            return int(getattr(u, name, 0) or 0)
        except (TypeError, ValueError):
            return 0
    return {"input_tokens": _n("input_tokens"), "output_tokens": _n("output_tokens")}


async def _record_call(org_id: str, user_id: Optional[str], feature: str, outcome: str,
                       model: Optional[str], usage: Dict[str, int],
                       error_type: Optional[str] = None, file_id: Optional[str] = None) -> None:
    """Canonical AuditEvent of one AI call — metadata only: no prompt, no
    response, no personal data, no key."""
    from app.audit.envelope import (ACTOR_HUMAN, RESULT_FAILURE, RESULT_SUCCESS,
                                    RETENTION_R4_AI_CONTENT, build_event)
    from app.audit.store import record_event
    event = build_event(
        tenant_id=org_id, actor_type=ACTOR_HUMAN, actor_id=user_id or "unknown",
        action="ai.call.%s" % outcome, source_flow="FLOW-030",
        retention_class=RETENTION_R4_AI_CONTENT,
        result=RESULT_SUCCESS if outcome == "completed" else RESULT_FAILURE,
        entity_type="ai_call", entity_id=feature,
        # "usage_in"/"usage_out", not "*_tokens": the AuditEvent masker treats
        # any key containing "token" as a credential, and these are plain counts.
        structured_diff={"feature": feature, "outcome": outcome, "file_id": file_id,
                         "usage_in": usage["input_tokens"], "usage_out": usage["output_tokens"]},
        model_and_version=model_and_version(model), source_channel="api",
        tool_or_endpoint="ai.provider.complete:%s" % feature, error_code=error_type,
    )
    await record_event(db, event)


async def complete(org_id: Optional[str], *, user_id: Optional[str], feature: str,
                   system: str, text: str, blocks: Optional[List[Dict[str, Any]]] = None,
                   json_schema: Optional[Dict[str, Any]] = None,
                   max_tokens: int = DEFAULT_MAX_TOKENS,
                   file_id: Optional[str] = None) -> str:
    """One model call; returns the text of the answer.

    ``blocks`` are image/document blocks built from a STORED original (callers
    pass the ``file_id``). ``text`` is redacted before it is sent. With
    ``json_schema`` the answer is constrained to that JSON schema (structured
    outputs, ``output_config.format``).

    Raises :class:`AINotConfigured`, :class:`AIRefused` or
    :class:`AIProviderError` (incl. :class:`AIAuditFailed`).
    """
    cfg = await require_ai(org_id)
    content: List[Dict[str, Any]] = list(blocks or [])
    content.append({"type": "text", "text": redact_personal(text)})
    kwargs: Dict[str, Any] = {
        "model": cfg["model"],
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": content}],
    }
    if json_schema is not None:
        kwargs["output_config"] = {"format": {"type": "json_schema", "schema": json_schema}}
    client = client_factory(cfg["api_key"])
    use_fallback = (os.environ.get(FALLBACK_ENV) or "").strip().lower() == "default"
    try:
        if use_fallback:
            response = await client.beta.messages.create(
                betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        else:
            response = await client.messages.create(**kwargs)
    except Exception as exc:
        # Type only: an SDK error text can echo request details.
        logger.warning("AI provider call failed: %s", type(exc).__name__)
        try:
            await _record_call(org_id, user_id, feature, "failed", cfg["model"],
                               {"input_tokens": 0, "output_tokens": 0}, type(exc).__name__, file_id)
        except Exception as audit_exc:  # the failure stays the provider's
            logger.warning("AI call audit not written: %s", type(audit_exc).__name__)
        raise AIProviderError("AI provider call failed (%s)" % type(exc).__name__) from None

    stop_reason = getattr(response, "stop_reason", None)
    outcome = "refused" if stop_reason == "refusal" else "completed"
    try:
        await _record_call(org_id, user_id, feature, outcome, cfg["model"], _usage(response),
                           None, file_id)
    except Exception as exc:
        logger.warning("AI call audit not written: %s", type(exc).__name__)
        raise AIAuditFailed("AI call could not be recorded (%s)" % type(exc).__name__) from None
    if outcome == "refused":
        raise AIRefused("AI declined the request")
    parts = []
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) == "text":
            parts.append(getattr(block, "text", "") or "")
    return "".join(parts)


MODEL_LIST_TIMEOUT_SECONDS = 15.0


def _supports(capabilities: Any, name: str) -> bool:
    """False only when the provider says the model does NOT support it."""
    cap = capabilities.get(name) if isinstance(capabilities, dict) else getattr(capabilities, name, None)
    val = cap.get("supported") if isinstance(cap, dict) else getattr(cap, "supported", None)
    return val is not False


async def list_models(org_id: Optional[str]) -> Dict[str, Any]:
    """The models the firm's key may use, asked from Anthropic itself (Models
    API) — so no model name lives in the code (Р76). Also the connection check.

    ``{"status": "ok" | "no_api_key" | "invalid_key" | "unavailable", "models":
    [{"id", "name"}]}``. Works while AI is switched off (the model is picked
    before the switch). Sends nothing of the firm, runs no model; without a key
    there is no request. Models that cannot take a photo or a fixed answer
    schema are left out: the receipt reading needs both."""
    cfg = await ai_settings.resolve(org_id)
    if not cfg["api_key"]:
        return {"status": "no_api_key", "models": []}
    models: List[Dict[str, str]] = []
    try:
        client = client_factory(cfg["api_key"])
        async for m in client.models.list(limit=100, timeout=MODEL_LIST_TIMEOUT_SECONDS):
            caps = getattr(m, "capabilities", None)
            if _supports(caps, "image_input") and _supports(caps, "structured_outputs"):
                models.append({"id": m.id, "name": getattr(m, "display_name", None) or m.id})
    except Exception as exc:
        logger.warning("AI model list failed: %s", type(exc).__name__)      # type only, as in complete()
        denied = getattr(exc, "status_code", None) in (401, 403)
        return {"status": "invalid_key" if denied else "unavailable", "models": []}
    return {"status": "ok", "models": models}


def strip_code_fences(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = "\n".join(l for l in text.split("\n") if not l.strip().startswith("```"))
    return text.strip()


def parse_json_object(text: str) -> Dict[str, Any]:
    """The JSON object in a model answer; ``ValueError`` when there is none."""
    parsed = json.loads(strip_code_fences(text))
    if not isinstance(parsed, dict):
        raise ValueError("not a JSON object")
    return parsed
