"""
Create a new company (organization) in BEG_Work.

Usage:
  python scripts/create_company.py --name "Фирма ООД" --admin-email "admin@firma.bg" --admin-password "SecurePass123!"

RC90 WP-01 (FLOW-050, master plan "тестовата фирма без лимит"):
  ... --test-firm                      the new company is the RC90 test firm
  python scripts/create_company.py --test-firm-org-id <org_id>
                                       mark an EXISTING company as the test firm
The test firm gets an active "enterprise" subscription (all modules M0–M9, so the 8 roles
can be tried) with ``limits_override.users = None`` (no user limit) and ``test_firm = True``,
and every module feature flag enabled. Idempotent; a second run changes nothing. The
Start/Control/Pro packages of FLOW-050 come after the test.
"""
import asyncio
import argparse
from motor.motor_asyncio import AsyncIOMotorClient
from datetime import datetime, timezone
from passlib.context import CryptContext
import os
import uuid
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Load .env from backend root
from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env")

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


TEST_FIRM_PLAN = "enterprise"
TEST_FIRM_PERIOD_DAYS = 365


async def mark_test_firm(db, org_id, *, actor_id="script:create_company", now=None):
    """Make ``org_id`` the RC90 test firm (see the module doc). Returns what changed.

    Writes only existing collections: ``subscriptions`` (fields ``test_firm``,
    ``limits_override``) and ``feature_flags``, plus one legacy audit entry."""
    from datetime import timedelta
    from app.constants import MODULES
    from app.utils.audit import log_audit
    from app.tenancy.data_access import TenantData
    org = await TenantData.for_resolved_org(db, org_id).own_organization({"_id": 0, "id": 1, "name": 1})
    if not org:
        raise ValueError(f"organization {org_id!r} not found")
    now_dt = now or datetime.now(timezone.utc)
    stamp = now_dt.isoformat()
    before = await db.subscriptions.find_one({"org_id": org_id}, {"_id": 0})
    wanted = {"plan_id": TEST_FIRM_PLAN, "status": "active", "test_firm": True,
              "limits_override": {"users": None}, "trial_ends_at": None}
    changed = before is None or any(before.get(k) != v for k, v in wanted.items())
    if changed:
        await db.subscriptions.update_one(
            {"org_id": org_id},
            {"$set": {**wanted, "current_period_start": stamp,
                      "current_period_end": (now_dt + timedelta(days=TEST_FIRM_PERIOD_DAYS)).isoformat(),
                      "updated_at": stamp},
             "$setOnInsert": {"id": str(uuid.uuid4()), "org_id": org_id, "created_at": stamp,
                              "stripe_customer_id": None, "stripe_subscription_id": None}},
            upsert=True)
    flags_enabled = 0
    for code, meta in MODULES.items():
        res = await db.feature_flags.update_one(
            {"org_id": org_id, "module_code": code, "enabled": {"$ne": True}},
            {"$set": {"enabled": True, "updated_at": stamp, "updated_by": actor_id}})
        flags_enabled += res.modified_count
        if not await db.feature_flags.find_one({"org_id": org_id, "module_code": code}, {"_id": 1}):
            await db.feature_flags.insert_one({
                "id": str(uuid.uuid4()), "org_id": org_id, "module_code": code,
                "module_name": meta["name"], "description": meta["description"],
                "enabled": True, "updated_at": stamp, "updated_by": actor_id})
            flags_enabled += 1
    if changed or flags_enabled:
        await log_audit(org_id, actor_id, actor_id, "test_firm_marked", "organization", org_id,
                        {"before": {k: (before or {}).get(k) for k in wanted},
                         "after": wanted, "feature_flags_enabled": flags_enabled},
                        db_handle=db)
    return {"org_id": org_id, "subscription_changed": changed, "feature_flags_enabled": flags_enabled}


async def create_company(name, admin_email, admin_password, db_url=None, test_firm=False):
    client = AsyncIOMotorClient(db_url or os.environ.get("MONGO_URL", "mongodb://localhost:27017"))
    db = client[os.environ.get("DB_NAME", "begwork")]
    system_db = client[os.environ.get("BEG_SYSTEM_DB", "begwork_system")]

    # 1-3. W0-03E-A2B: the canonical tenant onboarding path (organization, admin
    # user, Tenant Registry record, membership and assignment, one tenant id
    # generated server-side). The same path POST /billing/signup uses.
    from app.tenancy.onboarding import OnboardingRefused, onboard_tenant
    try:
        created = await onboard_tenant(
            db, system_db, org_name=name, owner_email=admin_email,
            owner_password_hash=pwd_context.hash(admin_password), owner_first_name="Admin",
            owner_last_name=name.split()[0], owner_role="Admin",
            organization_extra={"plan": "pro", "modules": {"m0": True, "m1": True, "m2": True,
                                                           "m3": True, "m4": True, "m5": True},
                                "max_users": 50, "max_projects": 100},
            plan="pro")
    except OnboardingRefused as exc:
        print(f"ГРЕШКА: {exc}")
        return False
    org_id = created["tenant"]["id"]
    user_id = created["owner"]["id"]
    now = datetime.now(timezone.utc).isoformat()

    # 4. Create employee profile
    profile = {
        "id": str(uuid.uuid4()),
        "org_id": org_id,
        "user_id": user_id,
        "position": "Управител",
        "pay_type": "Monthly",
        "active": True,
        "created_at": now,
    }
    await db.employee_profiles.insert_one(profile)

    # 5. Create default financial accounts
    for acc_name, acc_type in [("Каса", "cash"), ("Банкова сметка", "bank")]:
        await db.financial_accounts.insert_one({
            "id": str(uuid.uuid4()),
            "org_id": org_id,
            "name": acc_name,
            "type": acc_type,
            "currency": "EUR",
            "balance": 0,
            "active": True,
            "created_at": now,
        })

    if test_firm:
        result = await mark_test_firm(db, org_id, actor_id=user_id)
        print(f"   Тестова фирма: абонамент {TEST_FIRM_PLAN}, без лимит на потребителите ({result})")

    print(f"Фирма '{name}' създадена успешно!")
    print(f"   Org ID: {org_id}")
    print(f"   Admin: {admin_email}")
    print(f"   Login URL: /login")
    return True


async def _mark_existing(org_id, db_url=None):
    client = AsyncIOMotorClient(db_url or os.environ.get("MONGO_URL", "mongodb://localhost:27017"))
    db = client[os.environ.get("DB_NAME", "begwork")]
    try:
        result = await mark_test_firm(db, org_id)
    except ValueError as exc:
        print(f"ГРЕШКА: {exc}")
        return False
    print(f"Тестова фирма {org_id}: {result}")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Създай нова фирма в BEG_Work")
    parser.add_argument("--name", help="Име на фирмата")
    parser.add_argument("--admin-email", help="Email на администратора")
    parser.add_argument("--admin-password", help="Парола на администратора")
    parser.add_argument("--test-firm", action="store_true",
                        help="RC90: новата фирма е тестовата (без лимит на потребителите)")
    parser.add_argument("--test-firm-org-id",
                        help="RC90: направи СЪЩЕСТВУВАЩА фирма тестова (без лимит); друго не се пипа")
    args = parser.parse_args()
    if args.test_firm_org_id:
        ok = asyncio.run(_mark_existing(args.test_firm_org_id))
    else:
        if not (args.name and args.admin_email and args.admin_password):
            parser.error("--name, --admin-email и --admin-password са задължителни за нова фирма")
        ok = asyncio.run(create_company(args.name, args.admin_email, args.admin_password,
                                        test_firm=args.test_firm))
    sys.exit(0 if ok else 1)
