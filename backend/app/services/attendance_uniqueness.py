"""Р166 (2) — one attendance entry per worker, OBJECT and day (FLOW-013 „Един човек на
няколко обекта“: 4 h on one object and 4 h on another are two entries; the day's hours are
summed and an alarm is raised on overtime — ``daily_reports.check_employee_hours``).

Before Р166 the startup created a unique index ``(org_id, date, user_id)`` that refused the
second object's entry (the writers already worked per object since FG-640, so the second
mark failed with 400 / was swallowed). It is replaced by a unique index
``(org_id, date, user_id, project_id)``. It is partial on ``attendance_day_key`` — the key
the writers stamp and a VOID clears (FG-650) — so a voided entry never blocks marking the
worker again on that object. The new index is strictly looser than the old one: data that
obeyed the old index always obeys it. It is created first; only when it exists is the old
index dropped — by its exact name AND keys.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from pymongo.errors import OperationFailure

from app.services.invoice_number_uniqueness import index_keys, installation_database_names

logger = logging.getLogger(__name__)

ATTENDANCE_INDEX = (
    [("org_id", 1), ("date", 1), ("user_id", 1), ("project_id", 1)],
    {"name": "r166_attendance_worker_object_day", "unique": True,
     "partialFilterExpression": {"attendance_day_key": {"$type": "string"}}},
)
#: the pre-Р166 index (server.py created it without a name → Mongo's default name)
LEGACY_INDEX_NAME = "org_id_1_date_1_user_id_1"
LEGACY_INDEX_KEYS = [("org_id", 1), ("date", 1), ("user_id", 1)]


async def ensure_attendance_indexes(database, database_name: str = "?") -> Dict[str, Any]:
    """Idempotent, at startup, for one database. A failure is logged (ALARM) and never stops
    the start; the old index is then kept."""
    report: Dict[str, Any] = {"database": database_name, "created": [], "failed": [],
                              "legacy_dropped": False}
    keys, opts = ATTENDANCE_INDEX
    try:
        await database.attendance_entries.create_index(keys, **opts)
        report["created"].append(opts["name"])
    except OperationFailure as exc:                     # DuplicateKeyError is one too
        report["failed"].append(opts["name"])
        logger.critical("ALARM Р166: index %s on %s.attendance_entries NOT created (%s); the "
                        "old index is kept", opts["name"], database_name, exc)
        return report
    info = await database.attendance_entries.index_information()
    if opts["name"] not in info:
        report["failed"].append(opts["name"])
        return report
    legacy = info.get(LEGACY_INDEX_NAME)
    if legacy and index_keys(legacy.get("key", [])) == LEGACY_INDEX_KEYS and legacy.get("unique"):
        await database.attendance_entries.drop_index(LEGACY_INDEX_NAME)
        report["legacy_dropped"] = True
        logger.warning("Р166: dropped the old unique index %s on %s.attendance_entries",
                       LEGACY_INDEX_NAME, database_name)
    return report


async def ensure_attendance_indexes_for_installation(op_db, system_db) -> List[Dict[str, Any]]:
    out = []
    for name in await installation_database_names(op_db, system_db):
        out.append(await ensure_attendance_indexes(
            op_db if name == op_db.name else op_db.client[name], name))
    return out
