"""
RC90 WP-09 / Р76 — the AI configuration of one firm (tenant).

Р76 (Krum, 09.11.2026): AI works directly with Anthropic with the firm's own
key; "Ключът и моделът са в настройките (никога в кода); без тях AI е
изключен, а ръчните процеси продължават."

Where things live
-----------------
* ``organizations.ai_settings`` (the tenant's OWN row, new field):
  ``enabled`` (bool, default off), ``model`` (str), ``api_key_enc`` (the key,
  encrypted), ``api_key_last4``, ``api_key_set_at``, ``api_key_set_by``,
  ``updated_at``, ``updated_by``.
* Deployment fallback: ``ANTHROPIC_API_KEY`` / ``ANTHROPIC_MODEL`` in the
  server environment. The firm's own value wins over the environment.

The key
-------
* Never in Git, never in a log, never in an API answer, never in an AuditEvent:
  only ``api_key_last4`` and the source ("settings" / "env") are ever shown.
* Stored encrypted (Fernet, AES-128-CBC + HMAC) with a key derived from
  ``SETTINGS_ENCRYPTION_KEY`` (or, when that is not set, ``JWT_SECRET``) taken
  from the server environment. With neither (or one shorter than 32 bytes) a
  key cannot be stored in the settings: :class:`SecretStoreUnavailable`.
* A stored key that cannot be decrypted (the secret was rotated) is treated as
  absent — AI is then "не е настроен", never a 500.
"""
from __future__ import annotations

import base64
import hashlib
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.db import db
from app.tenancy.data_access import TenantData

API_KEY_ENV = "ANTHROPIC_API_KEY"
MODEL_ENV = "ANTHROPIC_MODEL"
SECRET_ENVS = ("SETTINGS_ENCRYPTION_KEY", "JWT_SECRET")
MIN_SECRET_LEN = 32
SETTINGS_FIELD = "ai_settings"
_KDF_CONTEXT = b"beg-work/rc90-wp09/ai-settings/v1"


class SecretStoreUnavailable(RuntimeError):
    """No server secret to encrypt a key with: the key must come from the environment."""


# ── encryption of the stored key ───────────────────────────────────

def _server_secret() -> Optional[bytes]:
    for name in SECRET_ENVS:
        val = (os.environ.get(name) or "").strip()
        if len(val) >= MIN_SECRET_LEN:
            return val.encode("utf-8")
    return None


def _fernet():
    from cryptography.fernet import Fernet
    secret = _server_secret()
    if secret is None:
        raise SecretStoreUnavailable(
            "Ключ в настройките изисква SETTINGS_ENCRYPTION_KEY на сървъра (поне 32 знака)")
    digest = hashlib.sha256(_KDF_CONTEXT + b"\x00" + secret).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def can_store_key() -> bool:
    return _server_secret() is not None


def encrypt_key(api_key: str) -> str:
    return _fernet().encrypt(api_key.encode("utf-8")).decode("ascii")


def decrypt_key(token: Optional[str]) -> str:
    """The stored key, or '' when there is none or it cannot be decrypted."""
    if not token:
        return ""
    try:
        from cryptography.fernet import InvalidToken
        f = _fernet()
        try:
            return f.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            return ""
    except SecretStoreUnavailable:
        return ""


# ── reading the configuration ──────────────────────────────────────

async def stored_settings(org_id: Optional[str]) -> Dict[str, Any]:
    if not org_id:
        return {}
    org = await TenantData.for_resolved_org(db, org_id).own_organization(
        {"_id": 0, SETTINGS_FIELD: 1})
    return dict((org or {}).get(SETTINGS_FIELD) or {})


async def resolve(org_id: Optional[str]) -> Dict[str, Any]:
    """Everything a call needs: ``api_key`` (secret — never return it to a client),
    ``model``, ``enabled`` and where key and model came from."""
    s = await stored_settings(org_id)
    tenant_key = decrypt_key(s.get("api_key_enc"))
    env_key = (os.environ.get(API_KEY_ENV) or "").strip()
    tenant_model = (s.get("model") or "").strip()
    env_model = (os.environ.get(MODEL_ENV) or "").strip()
    return {
        "enabled": s.get("enabled") is True,
        "api_key": tenant_key or env_key,
        "key_source": "settings" if tenant_key else ("env" if env_key else None),
        "model": tenant_model or env_model,
        "model_source": "settings" if tenant_model else ("env" if env_model else None),
        "key_last4": (s.get("api_key_last4") if tenant_key else None),
        "stored_key_unreadable": bool(s.get("api_key_enc")) and not tenant_key,
    }


def public_view(resolved: Dict[str, Any]) -> Dict[str, Any]:
    """What a client may see — never the key."""
    return {
        "enabled": resolved["enabled"],
        "model": resolved["model"] or None,
        "model_source": resolved["model_source"],
        "key_configured": bool(resolved["api_key"]),
        "key_source": resolved["key_source"],
        "key_last4": resolved["key_last4"],
        "stored_key_unreadable": resolved["stored_key_unreadable"],
        "can_store_key": can_store_key(),
        "available": bool(resolved["enabled"] and resolved["api_key"] and resolved["model"]),
    }


# ── changing the configuration ─────────────────────────────────────

async def update(org_id: str, user_id: str, *, enabled: Optional[bool] = None,
                 model: Optional[str] = None, api_key: Optional[str] = None,
                 clear_api_key: bool = False) -> Dict[str, Any]:
    """Apply a change to the tenant's own row. Returns ``(before, after)`` as
    key-free summaries for the AuditEvent."""
    tenant = TenantData.for_resolved_org(db, org_id)
    before = await stored_settings(org_id)
    now = datetime.now(timezone.utc).isoformat()
    sets: Dict[str, Any] = {"%s.updated_at" % SETTINGS_FIELD: now,
                            "%s.updated_by" % SETTINGS_FIELD: user_id}
    unsets: Dict[str, Any] = {}
    if enabled is not None:
        sets["%s.enabled" % SETTINGS_FIELD] = bool(enabled)
    if model is not None:
        sets["%s.model" % SETTINGS_FIELD] = model.strip() or None
    if clear_api_key:
        for f in ("api_key_enc", "api_key_last4", "api_key_set_at", "api_key_set_by"):
            unsets["%s.%s" % (SETTINGS_FIELD, f)] = ""
    elif api_key:
        key = api_key.strip()
        sets["%s.api_key_enc" % SETTINGS_FIELD] = encrypt_key(key)   # may raise SecretStoreUnavailable
        sets["%s.api_key_last4" % SETTINGS_FIELD] = key[-4:]
        sets["%s.api_key_set_at" % SETTINGS_FIELD] = now
        sets["%s.api_key_set_by" % SETTINGS_FIELD] = user_id
    update_doc: Dict[str, Any] = {"$set": sets}
    if unsets:
        update_doc["$unset"] = unsets
    await tenant.update_own_organization(update_doc)
    after = await stored_settings(org_id)
    return {"before": audit_summary(before), "after": audit_summary(after)}


def audit_summary(s: Dict[str, Any]) -> Dict[str, Any]:
    """Key-free summary of stored settings (for AuditEvents)."""
    return {"enabled": s.get("enabled") is True, "model": s.get("model") or None,
            "key_stored": bool(s.get("api_key_enc")), "key_last4": s.get("api_key_last4")}
