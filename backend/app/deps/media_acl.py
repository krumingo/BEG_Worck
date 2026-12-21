"""
Media ACL (Access Control List) dependencies.

Central access control for media files.

Access Rules:
1. MUST be same org_id (cross-org access never allowed)
2. Admin/Owner roles can access ALL media in their org
3. Non-admin users:
   - No context (context_type=None): only owner can access
   - With context: must have access to the linked entity

Context-based rules:
  workReport  -> user is author OR has project access (via project_team)
  delivery    -> user is assigned driver OR has project access
  attendance  -> user owns the entry OR is SiteManager of the project
  project     -> user is in project team
  profile     -> user owns the profile (same user_id)
  machine     -> user has project access (machines are project-scoped)
  message     -> user is sender or recipient (future: check message record)
  dailyReport, materialRequest, extraWork
              -> user is the author OR has project access        (RC90 WP-10)
  ocrIntake, supplierInvoice (money records: a receipt / an invoice)
              -> user is the author OR Accountant (Admin/Owner always) - never through
                 project membership (R20, V8: a non-finance role sees only its own receipts)
  [unknown]   -> DENY (safe default)

BOT6-03 (Р200 В8, R20): a photo of a receipt / an invoice shows its sum, so it is read only
by whoever uploaded it, by the buyer of that very receipt (fix-10b: also when the office
photographed it for them) and by a finance role (MEDIA_FINANCE_ROLES), even when the file is
also linked to the project, a report or a delivery. See sees_money_file, registry.with_money.

RC90 WP-10: a file may have several links (``relations[]`` on ``media_files``); a
non-admin reads it when ANY active link allows it, or when they uploaded it (also as a
duplicate). An archived file is for Admin/Owner only.

Actions:
  "meta"     -> view metadata only
  "download" -> serve file bytes
  "link"     -> link media to a context
  "delete"   -> remove media (owner or admin only)
"""
from fastapi import HTTPException
import logging

from app.db import db
from app.deps.auth import can_access_project, can_manage_project
from app.tenancy.data_access import TenantData


def _tenant(user: dict) -> TenantData:
    """The request's tenant — from the server-loaded session user only (W0-03E-A2C)."""
    return TenantData.for_user(db, user)

# Media context types
MEDIA_CONTEXT_TYPES = ["workReport", "delivery", "machine", "attendance", "profile", "message", "project", "site", "missingSMR",
                       # RC90 WP-10: the records a photo / file is linked to in the field flows
                       "dailyReport", "materialRequest", "extraWork", "ocrIntake", "supplierInvoice"]
# RC90 WP-10: records that carry money - reached only by their author or a finance role
MEDIA_MONEY_CONTEXTS = ("ocrIntake", "supplierInvoice")
MEDIA_FINANCE_ROLES = ("Admin", "Owner", "Accountant")

# Security logger
security_logger = logging.getLogger("security")


def log_security_event(event_type: str, user: dict = None, payload: dict = None):
    """
    Log a structured security event for audit trail.
    """
    from datetime import datetime, timezone
    
    event = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event_type,
        "user_id": user.get("id") if user else None,
        "org_id": user.get("org_id") if user else None,
        "role": user.get("role") if user else None,
    }
    
    if payload:
        safe_keys = ["media_id", "stored_filename", "context_type", "context_id", 
                     "action", "reason", "target_context_type", "target_context_id"]
        for key in safe_keys:
            if key in payload:
                event[key] = payload[key]
    
    security_logger.warning(f"SECURITY_EVENT: {event}")


async def check_context_access(user: dict, context_type: str, context_id: str) -> tuple:
    """
    Check if user has access to a specific context entity.
    
    Returns:
        (allowed: bool, reason: str or None)
    """
    tenant = _tenant(user)
    user_id = user.get("id")
    user_role = user.get("role")
    org_id = user.get("org_id")
    
    if context_type == "workReport":
        report = await tenant.work_reports.find_one(
            {"id": context_id, "org_id": org_id},
            {"_id": 0, "user_id": 1, "project_id": 1}
        )
        if not report:
            return False, "Work report not found"
        if report.get("user_id") == user_id:
            return True, None
        project_id = report.get("project_id")
        if project_id and await can_access_project(user, project_id):
            return True, None
        return False, "No access to this work report"
    
    elif context_type == "delivery":
        delivery = await tenant.deliveries.find_one(
            {"id": context_id, "org_id": org_id},
            {"_id": 0, "driver_user_id": 1, "project_id": 1}
        )
        if not delivery:
            return False, "Delivery not found"
        if delivery.get("driver_user_id") == user_id:
            return True, None
        project_id = delivery.get("project_id")
        if project_id and await can_access_project(user, project_id):
            return True, None
        return False, "No access to this delivery"
    
    elif context_type == "attendance":
        entry = await tenant.attendance_entries.find_one(
            {"id": context_id, "org_id": org_id},
            {"_id": 0, "user_id": 1, "project_id": 1}
        )
        if not entry:
            return False, "Attendance entry not found"
        if entry.get("user_id") == user_id:
            return True, None
        project_id = entry.get("project_id")
        if project_id and user_role == "SiteManager":
            if await can_manage_project(user, project_id):
                return True, None
        return False, "No access to this attendance entry"
    
    elif context_type == "project":
        if await can_access_project(user, context_id):
            return True, None
        return False, "No access to this project"
    
    elif context_type == "profile":
        if context_id == user_id:
            return True, None
        return False, "Cannot access another user's profile media"
    
    elif context_type == "machine":
        machine = await tenant.machines.find_one(
            {"id": context_id, "org_id": org_id},
            {"_id": 0, "project_id": 1}
        )
        if not machine:
            return False, "Machine not found"
        project_id = machine.get("project_id")
        if project_id and await can_access_project(user, project_id):
            return True, None
        return False, "No access to this machine"
    
    elif context_type == "message":
        # TODO: Implement proper message ACL when messages module is built
        # For now, allow any user in the same org
        return True, None
    
    elif context_type == "site":
        # Site photos: any user in the org can view
        site = await tenant.sites.find_one(
            {"id": context_id, "org_id": org_id},
            {"_id": 0, "id": 1}
        )
        if not site:
            return False, "Site not found"
        return True, None
    
    elif context_type == "missingSMR":
        item = await tenant.missing_smr.find_one(
            {"id": context_id, "org_id": org_id},
            {"_id": 0, "project_id": 1, "created_by": 1}
        )
        if not item:
            return False, "Missing SMR item not found"
        if item.get("created_by") == user_id:
            return True, None
        project_id = item.get("project_id")
        if project_id and await can_access_project(user, project_id):
            return True, None
        return False, "No access to this missing SMR item"
    
    elif context_type in ("dailyReport", "materialRequest", "extraWork") + MEDIA_MONEY_CONTEXTS:
        # RC90 WP-10
        from app.services.media.registry import CONTEXT_SOURCES, context_record
        rec = await context_record(tenant, context_type, context_id)
        if not rec:
            return False, f"{context_type} not found"
        if any(rec.get(f) == user_id for f in CONTEXT_SOURCES[context_type][1]):
            return True, None
        if context_type in MEDIA_MONEY_CONTEXTS:
            if user_role in MEDIA_FINANCE_ROLES:
                return True, None
            return False, "Only the author or a finance role sees this record's files"
        project_id = rec.get("project_id")
        if project_id and await can_access_project(user, project_id):
            return True, None
        return False, f"No access to this {context_type}"

    else:
        return False, f"Unknown context type: {context_type}"


def sees_money_file(user: dict, media: dict) -> bool:
    """Who reads the photo of a receipt / an invoice — the one rule for the card, the bytes,
    the lists and the gallery. ``media`` comes from ``registry.with_money``. The buyer only
    reads: re-labelling and archiving stay with the uploader and the office."""
    from app.services.media import registry as media_registry
    return (user.get("role") in MEDIA_FINANCE_ROLES
            or user.get("id") in media_registry.uploaders(media)
            or user.get("id") in media["_buyers"])


async def check_media_access(user: dict, media: dict, action: str = "meta") -> tuple:
    """
    Check if user can access a media item.
    
    Args:
        user: Current user dict (from get_current_user)
        media: Media record dict (from db.media_files)
        action: One of "meta", "download", "link", "delete"
    
    Returns:
        (allowed: bool, reason: str or None)
    """
    # Rule 0: Legacy safety - missing org_id
    if not media.get("org_id"):
        if user.get("role") in ["Admin", "Owner"]:
            return True, None
        return False, "Media record is corrupted (missing org_id)"
    
    # Rule 1: Must be same org
    if media.get("org_id") != user.get("org_id"):
        return False, "Media belongs to different organization"
    
    # Rule 2: Admin/Owner can access everything in their org
    if user.get("role") in ["Admin", "Owner"]:
        return True, None
    
    user_id = user.get("id")
    owner_user_id = media.get("owner_user_id")

    # Rule 3: Legacy safety - missing owner_user_id
    if not owner_user_id:
        return False, "Media record is corrupted (missing owner)"

    # RC90 WP-10 (FG-558, R88): an archived file is for Admin/Owner only
    from app.services.media import registry as media_registry
    if media_registry.is_archived(media):
        return False, "Media is archived"

    # Rule 4a: Owner always has access to their own media
    if owner_user_id == user_id:
        return True, None

    # Rule 4b: Delete (archive) action requires ownership or admin - a second uploader of
    # the same bytes never archives the first uploader's file (FLOW-029 §Права)
    if action == "delete":
        return False, "Only owner or admin can delete media"

    # RC90 WP-10: whoever uploaded the same bytes reads the file - they hold it already
    if user_id in media_registry.uploaders(media):
        return True, None

    # BOT6-03: the sum on a receipt / an invoice - no link opens it to the project team
    if "_money" not in media:
        media = (await media_registry.with_money(_tenant(user), [media]))[0]
    if media["_money"]:
        if sees_money_file(user, media):
            return True, None
        return False, "Receipt / invoice file: only its uploader, its buyer or a finance role"

    # Rule 4c/4d (RC90 WP-10): any active link the user can reach
    relations = media_registry.active_relations(media)
    if not relations:
        return False, "Media has no context; only owner can access"
    reason = None
    for rel in relations:
        allowed, reason = await check_context_access(user, rel.get("type"), rel.get("id"))
        if allowed:
            return True, None
    return False, reason


async def readable_media(user: dict, rows: list) -> list:
    """The rows this user may read - for a screen that lists ``media_files`` itself."""
    from app.services.media import registry as media_registry
    rows = await media_registry.with_money(_tenant(user), rows)
    return [r for r in rows if (await check_media_access(user, r))[0]]


async def enforce_media_access(user: dict, media: dict, action: str = "meta"):
    """
    Enforce media access - raises HTTPException if denied.
    Logs security event before denying.
    """
    allowed, reason = await check_media_access(user, media, action)
    if not allowed:
        log_security_event(
            "MEDIA_ACCESS_DENIED",
            user=user,
            payload={
                "media_id": media.get("id"),
                "stored_filename": media.get("stored_filename"),
                "context_type": media.get("context_type"),
                "context_id": media.get("context_id"),
                "action": action,
                "reason": reason,
            }
        )
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "MEDIA_ACCESS_DENIED",
                "reason": reason or "Access denied",
                "action": action,
            }
        )


async def enforce_context_access(user: dict, context_type: str, context_id: str):
    """
    Enforce context access - raises HTTPException if denied.
    Used to verify user can access a target context before linking media to it.
    """
    # Admin/Owner can access any context in their org
    if user.get("role") in ["Admin", "Owner"]:
        return
    
    allowed, reason = await check_context_access(user, context_type, context_id)
    if not allowed:
        log_security_event(
            "CONTEXT_ACCESS_DENIED",
            user=user,
            payload={
                "target_context_type": context_type,
                "target_context_id": context_id,
                "reason": reason,
            }
        )
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "CONTEXT_ACCESS_DENIED",
                "reason": reason or "Access denied to target context",
                "context_type": context_type,
            }
        )
