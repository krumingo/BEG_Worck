"""
RC90 WP-03 — seed the company-wide labor activities „Управление" and „Доставка (курс)" in
``activity_catalog`` (Р190; Р188(5) driver trips) and, optionally, switch on В1
(``report_auto_presence``: the report creates the presence on its own object).

Idempotent: an activity already there (same ``code``) is left as it is; running twice writes
nothing the second time. No new collection. Meant for the TEST tenant (:8091) — never run it
against production without Krum's „да".

Usage (from ``backend/``):
  python scripts/rc90/seed_activities.py --org-id <tenant id> [--enable-auto-presence] [--dry-run]

Environment: ``MONGO_URL`` and ``DB_NAME`` (as ``scripts/create_company.py``).
"""
import argparse
import asyncio
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

SCRIPT_ACTOR = "script:rc90/seed_activities"


def _activities():
    from app.services.labor_report_service import SYSTEM_ACTIVITIES
    return SYSTEM_ACTIVITIES


async def seed(db, org_id: str, enable_auto_presence: bool = False, dry_run: bool = False) -> dict:
    """Ensure the two activities (and optionally the flag) for one tenant; returns what changed."""
    from app.services.labor_report_service import REPORT_AUTO_PRESENCE
    from app.tenancy.data_access import TenantData
    tenant = TenantData.for_resolved_org(db, org_id)
    now = datetime.now(timezone.utc).isoformat()
    out = {"org_id": org_id, "activities_created": [], "activities_existing": [], "auto_presence": None,
           "dry_run": dry_run}
    for a in _activities():
        row = await tenant.activity_catalog.find_one({"org_id": org_id, "code": a["code"]}, {"_id": 0, "id": 1})
        if row:
            out["activities_existing"].append(a["name"])
            continue
        out["activities_created"].append(a["name"])
        if not dry_run:
            await tenant.activity_catalog.insert_one({
                "id": str(uuid.uuid4()), "org_id": org_id, "project_id": None, "code": a["code"],
                "name": a["name"], "default_unit": "hours", "default_material_unit_cost": 0,
                "default_labor_unit_cost": 0, "active": True, "system": True, "labor_activity": True,
                "created_at": now, "updated_at": now, "created_by": SCRIPT_ACTOR})
    if enable_auto_presence:
        flag = await tenant.feature_flags.find_one({"org_id": org_id, "module_code": REPORT_AUTO_PRESENCE},
                                                   {"_id": 0, "enabled": 1})
        out["auto_presence"] = "already_on" if (flag or {}).get("enabled") is True else "switched_on"
        if not dry_run and out["auto_presence"] == "switched_on":
            await tenant.feature_flags.update_one(
                {"org_id": org_id, "module_code": REPORT_AUTO_PRESENCE},
                {"$set": {"enabled": True, "updated_at": now, "updated_by": SCRIPT_ACTOR},
                 "$setOnInsert": {"created_at": now}}, upsert=True)
            from app.audit.envelope import ACTOR_SYSTEM, RETENTION_R1_CRITICAL_BUSINESS, build_event
            from app.audit.store import record_event
            await record_event(db, build_event(
                tenant_id=org_id, actor_type=ACTOR_SYSTEM, actor_id=SCRIPT_ACTOR,
                action="attendance.report_auto_presence_set", source_flow="FLOW-013",
                retention_class=RETENTION_R1_CRITICAL_BUSINESS, entity_type="feature_flag",
                entity_id=REPORT_AUTO_PRESENCE, reason="RC90 В1 (20.12.2026) — тестова фирма",
                structured_diff={"enabled": True}, effective_role_assignments=[], idempotency_key=None,
                source_channel="script"))
    return out


async def _main(args) -> None:
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"))
    try:
        db = client[os.environ.get("DB_NAME", "begwork")]
        print(await seed(db, args.org_id, args.enable_auto_presence, args.dry_run))
    finally:
        client.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--org-id", required=True)
    p.add_argument("--enable-auto-presence", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    asyncio.run(_main(p.parse_args()))
