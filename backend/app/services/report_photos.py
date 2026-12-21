"""
RC90 glue-02 (BOT1-20, FLOW-014 §Снимки и документи / §Какво трябва да вижда Крум) — „рисково СМР
без снимка": hidden work, waterproofing, a defect, a delivery, additional work.

A warning, never a block. It is computed at READ time for the lines on the screen — nothing is
stored, so a photo added after the report takes the mark away by itself. A photo counts when the
line carries it (``file_ids``) or when it is linked to the line as ``dailyReport`` in the register.
The phone warns before the send with the same words (frontend/src/lib/portal/rules.js).
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.services.media import registry as reg

RISKY_WORDS = ("скрит", "хидроизол", "дефект", "доставк", "допълнител")
#: the driver's automatic lines („Доставка (курс)") have their photos in the trip itself
OWN_PHOTOS_SOURCES = ("auto_driver_trips",)


def is_risky(activity: Any) -> bool:
    text = str(activity or "").lower()
    return any(w in text for w in RISKY_WORDS)


async def mark_missing_photos(tenant, rows: List[Dict[str, Any]]) -> None:
    """``photo_missing`` on every risky line of the new format without a photo."""
    risky = [r for r in rows if r.get("source_type") == "new" and is_risky(r.get("smr_type"))
             and r.get("source") not in OWN_PHOTOS_SOURCES and not r.get("file_ids")]
    if not risky:
        return
    ids = [r["id"] for r in risky]
    linked = set()
    async for m in tenant.media_files.find(
            {"$or": [{"context_type": "dailyReport", "context_id": {"$in": ids}},
                     {"relations": {"$elemMatch": {"type": "dailyReport", "id": {"$in": ids}}}}]},
            {"_id": 0, "status": 1, "context_type": 1, "context_id": 1, "relations": 1}):
        if not reg.is_archived(m):
            linked.update(x.get("id") for x in reg.active_relations(m) if x.get("type") == "dailyReport")
    for r in risky:
        if r["id"] not in linked:
            r["photo_missing"] = True
