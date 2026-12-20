"""
RC90 WP-03 — ``scripts/rc90/seed_activities.py``: the two company-wide labor activities
(„Управление", „Доставка (курс)") and the optional В1 switch, idempotent, dry-run writes nothing.

    PYTHONPATH=. pytest tests/test_wp03_02_seed_activities.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import importlib.util
from pathlib import Path

ORG = "ORG-WP03-SEED"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "rc90" / "seed_activities.py"


def _script():
    spec = importlib.util.spec_from_file_location("rc90_seed_activities", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _db():
    from mongomock_motor import AsyncMongoMockClient
    return AsyncMongoMockClient()["wp03_seed"]


def test_seed_is_idempotent_and_dry_run_writes_nothing(monkeypatch):
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    mod = _script()

    async def body():
        db = _db()
        dry = await mod.seed(db, ORG, enable_auto_presence=True, dry_run=True)
        assert dry["activities_created"] == ["Управление", "Доставка (курс)"]
        assert await db.activity_catalog.count_documents({}) == 0
        assert await db.feature_flags.count_documents({}) == 0
        first = await mod.seed(db, ORG)
        assert first["activities_created"] == ["Управление", "Доставка (курс)"] and first["auto_presence"] is None
        second = await mod.seed(db, ORG)
        assert second["activities_created"] == [] and second["activities_existing"] == ["Управление", "Доставка (курс)"]
        rows = await db.activity_catalog.find({}, {"_id": 0}).to_list(None)
        assert sorted((r["name"], r["project_id"], r["system"], r["labor_activity"]) for r in rows) == [
            ("Доставка (курс)", None, True, True), ("Управление", None, True, True)]
        assert await db.feature_flags.count_documents({}) == 0          # flag only on request
    asyncio.run(body())


def test_seed_switches_on_report_auto_presence_with_an_audit_event(monkeypatch):
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    mod = _script()

    async def body():
        db = _db()
        out = await mod.seed(db, ORG, enable_auto_presence=True)
        assert out["auto_presence"] == "switched_on"
        flag = await db.feature_flags.find_one({"module_code": "report_auto_presence"}, {"_id": 0})
        assert flag["enabled"] is True and flag["org_id"] == ORG
        assert await db.audit_events.count_documents({"action": "attendance.report_auto_presence_set"}) == 1
        again = await mod.seed(db, ORG, enable_auto_presence=True)
        assert again["auto_presence"] == "already_on"
        assert await db.audit_events.count_documents({"action": "attendance.report_auto_presence_set"}) == 1
    asyncio.run(body())
