"""
RC90 WP-11 — indexes of the asset collections (no new collection).

* ``wp11_custody_one_accepted`` / ``wp11_custody_one_pending`` — UNIQUE per asset, partial by
  status: at most one responsible person and at most one open handover (FLOW-011: „един
  физически актив да има два активни държателя“ is forbidden).
* ``wp11_vehicle_plate`` — UNIQUE (org_id, plate), only rows with a plate.
* ``wp11_intake_source_key`` — UNIQUE (org_id, source_key), only drafts from a document line:
  a receipt line never makes the same tool twice (Р197).

Startup only; a failure (old duplicate rows) is logged as an alarm and never blocks the
start. Nothing is dropped and no row is changed.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

INDEXES = (
    ("asset_custody", [("org_id", 1), ("unit_id", 1)],
     {"name": "wp11_custody_one_accepted", "unique": True,
      "partialFilterExpression": {"status": "accepted"}}),
    # the status in the key keeps this key pattern different from the first index: servers
    # before 5.0 refuse two indexes with the same keys and only another partial filter
    ("asset_custody", [("org_id", 1), ("unit_id", 1), ("status", 1)],
     {"name": "wp11_custody_one_pending", "unique": True,
      "partialFilterExpression": {"status": "given"}}),
    ("asset_units", [("org_id", 1), ("plate", 1)],
     {"name": "wp11_vehicle_plate", "unique": True,
      "partialFilterExpression": {"plate": {"$type": "string"}}}),
    ("asset_intake_pending", [("org_id", 1), ("source_key", 1)],
     {"name": "wp11_intake_source_key", "unique": True,
      "partialFilterExpression": {"source_key": {"$type": "string"}}}),
)


async def ensure_asset_indexes(db, name: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {"database": name, "created": [], "failed": []}
    for coll, keys, opts in INDEXES:
        try:
            await db[coll].create_index(keys, **opts)
            out["created"].append(opts["name"])
        except Exception as exc:  # noqa: BLE001 — never block the start
            out["failed"].append(opts["name"])
            logger.error("ALARM RC90 WP-11: index %s not created in %s: %s",
                         opts["name"], name, type(exc).__name__)
    return out


async def ensure_asset_indexes_for_installation(op_db, system_db) -> List[Dict[str, Any]]:
    from app.services.invoice_number_uniqueness import installation_database_names
    try:
        names = await installation_database_names(op_db, system_db)
    except Exception as exc:  # noqa: BLE001
        logger.error("ALARM RC90 WP-11: tenant registry unreadable: %s", type(exc).__name__)
        names = [op_db.name]
    return [await ensure_asset_indexes(op_db if n == op_db.name else op_db.client[n], n)
            for n in names]
