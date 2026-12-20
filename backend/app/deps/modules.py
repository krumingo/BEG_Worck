"""
Module access and subscription dependencies.
"""
from fastapi import Depends, HTTPException
from datetime import datetime, timezone
import os

from app.db import db
from app.deps.auth import get_current_user
from app.tenancy.data_access import TenantData

# Subscription Plans Configuration
SUBSCRIPTION_PLANS = {
    "free": {
        "name": "Free Trial",
        "price": 0,
        "stripe_price_id": None,
        "allowed_modules": ["M0", "M1", "M3"],
        "limits": {
            "users": 3,
            "projects": 2,
            "monthly_invoices": 5,
            "storage_mb": 100
        },
        "trial_days": 14,
        "description": "14-day trial with basic features",
    },
    "pro": {
        "name": "Professional",
        "price": 49.00,
        "stripe_price_id": os.environ.get("STRIPE_PRICE_ID_PRO"),
        "allowed_modules": ["M0", "M1", "M2", "M3", "M4", "M5", "M9"],
        "limits": {
            "users": 20,
            "projects": 50,
            "monthly_invoices": 500,
            "storage_mb": 2000
        },
        "trial_days": 0,
        "description": "Full access to all features",
    },
    "enterprise": {
        "name": "Enterprise",
        "price": 149.00,
        "stripe_price_id": os.environ.get("STRIPE_PRICE_ID_ENTERPRISE"),
        "allowed_modules": ["M0", "M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9"],
        "limits": {
            "users": 100,
            "projects": 500,
            "monthly_invoices": 5000,
            "storage_mb": 20000
        },
        "trial_days": 0,
        "description": "Unlimited users and premium support",
        "support_priority": "priority",
        "custom_integrations": True,
    }
}

LIMIT_WARNING_THRESHOLD = 0.8
SUBSCRIPTION_STATUSES = ["trialing", "active", "past_due", "canceled", "incomplete"]

async def check_module_access_for_org(org_id: str, module_code: str) -> tuple:
    """Check if an organization has access to a module based on their subscription."""
    tenant = TenantData.for_resolved_org(db, org_id)
    sub = await tenant.subscriptions.find_one({"org_id": org_id}, {"_id": 0})
    if not sub:
        return False, "No subscription"
    
    plan = SUBSCRIPTION_PLANS.get(sub.get("plan_id", "free"), SUBSCRIPTION_PLANS["free"])
    status = sub.get("status", "")
    trial_ends_at = sub.get("trial_ends_at")
    
    if status == "trialing" and trial_ends_at:
        now = datetime.now(timezone.utc)
        try:
            trial_end_dt = datetime.fromisoformat(trial_ends_at.replace("Z", "+00:00"))
            if now >= trial_end_dt:
                await tenant.subscriptions.update_one(
                    {"org_id": org_id},
                    {"$set": {"status": "past_due", "updated_at": now.isoformat()}}
                )
                status = "past_due"
        except (ValueError, TypeError):
            pass
    
    if status in ["canceled", "past_due", "incomplete"]:
        if module_code == "M0":
            return True, None
        return False, f"Subscription {status}. Please upgrade your plan."
    
    allowed = module_code in plan["allowed_modules"]
    return allowed, None if allowed else "Module not in your current plan"

async def require_module(module_code: str, user: dict) -> dict:
    """Enforce module access for a user's organization."""
    allowed, reason = await check_module_access_for_org(user["org_id"], module_code)
    if not allowed:
        raise HTTPException(status_code=403, detail=reason or f"Module {module_code} not available")
    return user

async def require_m2(user: dict = Depends(get_current_user)):
    return await require_module("M2", user)

async def require_m4(user: dict = Depends(get_current_user)):
    return await require_module("M4", user)

async def require_m5(user: dict = Depends(get_current_user)):
    return await require_module("M5", user)

async def require_m9(user: dict = Depends(get_current_user)):
    return await require_module("M9", user)

# ── RC90 WP-01 (FLOW-050, CLAUDE.md §11): the test firm has no user limit ──────────────
# FLOW-050 replaces the old free/pro/enterprise limits with fixed-price plans and UNLIMITED
# users and objects; the Start/Control/Pro packages come after the test. For the test only
# the subscription document of the test firm carries (new fields on ``subscriptions``):
#   limits_override  {"users": None, ...}  None = no limit; a non-negative int replaces the
#                                           plan's number. Unknown keys / bad values ignored.
#   test_firm        True                  marks the RC90 test firm (display, report).
# Written only by scripts/create_company.py --test-firm / --test-firm-org-id.
LIMITS_OVERRIDE_FIELD = "limits_override"
TEST_FIRM_FIELD = "test_firm"


def _valid_override(value) -> bool:
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and value >= 0)


def effective_limits(sub) -> dict:
    """The plan limits of a subscription document with its ``limits_override`` applied.

    No subscription → the free plan's limits (unchanged legacy behavior). A limit of
    ``None`` means unlimited; callers must test ``limit is None`` before comparing."""
    free = SUBSCRIPTION_PLANS["free"]["limits"]
    if not sub:
        return dict(free)
    plan = SUBSCRIPTION_PLANS.get(sub.get("plan_id", "free"), SUBSCRIPTION_PLANS["free"])
    limits = dict(plan.get("limits", free))
    override = sub.get(LIMITS_OVERRIDE_FIELD)
    if isinstance(override, dict):
        for key, value in override.items():
            if key in limits and _valid_override(value):
                limits[key] = value
    return limits


async def get_plan_limits(org_id: str, db_handle=None) -> dict:
    """Get the limits for an organization's current plan (``None`` = unlimited)."""
    _db = db if db_handle is None else db_handle
    # W0-03E-A2C + W0-02 PR-04: the tenant view is bound to the handle this
    # caller gave us, so the read and the write stay in the SAME tenant database.
    tenant = TenantData.for_resolved_org(_db, org_id)
    sub = await tenant.subscriptions.find_one({"org_id": org_id}, {"_id": 0})
    return effective_limits(sub)

async def enforce_limit(org_id: str, resource_type: str, db_handle=None):
    """Enforce usage limits for creating resources.

    W0-02 PR-04: a migrated enforce route passes its tenant-resolved handle
    (`db_handle`) so the count and the plan are read from the SAME tenant
    database the write goes to. Default (None) is the legacy global handle.
    """
    _db = db if db_handle is None else db_handle
    # W0-03E-A2C + W0-02 PR-04: the tenant view is bound to the handle this
    # caller gave us, so the read and the write stay in the SAME tenant database.
    tenant = TenantData.for_resolved_org(_db, org_id)
    limits = await get_plan_limits(org_id, db_handle=_db)
    
    if resource_type == "users":
        count = await tenant.users.count_documents({"org_id": org_id})
        limit = limits.get("users", 3)
        if limit is not None and count >= limit:  # RC90 WP-01: None = unlimited
            raise HTTPException(
                status_code=403,
                detail={"code": "LIMIT_USERS_EXCEEDED", "message": f"User limit ({limit}) reached. Please upgrade your plan.", "current": count, "limit": limit}
            )
    elif resource_type == "projects":
        count = await tenant.projects.count_documents({"org_id": org_id})
        limit = limits.get("projects", 2)
        if limit is not None and count >= limit:  # RC90 WP-01: None = unlimited
            raise HTTPException(
                status_code=403,
                detail={"code": "LIMIT_PROJECTS_EXCEEDED", "message": f"Project limit ({limit}) reached. Please upgrade your plan.", "current": count, "limit": limit}
            )
    elif resource_type == "invoices":
        now = datetime.now(timezone.utc)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        count = await tenant.invoices.count_documents({"org_id": org_id, "created_at": {"$gte": month_start}})
        limit = limits.get("monthly_invoices", 5)
        if limit is not None and count >= limit:  # RC90 WP-01: None = unlimited
            raise HTTPException(
                status_code=403,
                detail={"code": "LIMIT_INVOICES_EXCEEDED", "message": f"Monthly invoice limit ({limit}) reached. Please upgrade your plan.", "current": count, "limit": limit}
            )
