"""
RC90 WP-10 — indexes on ``media_files`` (no new collection).

* ``wp10_media_sha256`` — UNIQUE (org_id, sha256), partial: only rows that carry a SHA-256
  (new uploads). Two parallel uploads of the same bytes cannot both become files: the loser
  gets the duplicate answer (``routes/media.py``). Old rows have no ``sha256`` → untouched.
* ``wp10_media_relation_project`` — (org_id, relations.project_id) for the project gallery.

Startup only; a failure is logged as an alarm, never a failed start (same rule as the
Р166 invoice indexes). Nothing is dropped.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

SHA_INDEX = ([("org_id", 1), ("sha256", 1)],
             {"name": "wp10_media_sha256", "unique": True,
              "partialFilterExpression": {"sha256": {"$type": "string"}}})
PROJECT_INDEX = ([("org_id", 1), ("relations.project_id", 1)],
                 {"name": "wp10_media_relation_project"})


async def ensure_media_indexes(db, name: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {"database": name or getattr(db, "name", ""), "created": [], "failed": []}
    for keys, opts in (SHA_INDEX, PROJECT_INDEX):
        try:
            await db.media_files.create_index(keys, **opts)
            out["created"].append(opts["name"])
        except Exception as exc:  # noqa: BLE001 — never block the start
            out["failed"].append(opts["name"])
            logger.error("ALARM RC90 WP-10: media index %s not created in %s: %s",
                         opts["name"], out["database"], type(exc).__name__)
    return out


async def ensure_media_indexes_for_installation(op_db, system_db) -> List[Dict[str, Any]]:
    from app.services.invoice_number_uniqueness import installation_database_names
    reports = []
    try:
        names = await installation_database_names(op_db, system_db)
    except Exception as exc:  # noqa: BLE001
        logger.error("ALARM RC90 WP-10: tenant registry unreadable: %s", type(exc).__name__)
        names = [op_db.name]
    for name in names:
        reports.append(await ensure_media_indexes(
            op_db if name == op_db.name else op_db.client[name], name))
    return reports
