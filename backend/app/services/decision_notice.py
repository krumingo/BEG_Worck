"""
RC90 fix-14 — FLOW-034: the person who asked is told that the answer is „не“, with the reason and
the address of the exact record.

One writer: the existing ``notifications`` through ``site_receipt_match.notify`` (deterministic
id, so a repeated refusal of the same decision never notifies twice). The notice is never the
decision: if it cannot be written, the refusal stands and the error goes to the log.

The address: a role with the inbox opens the row in „Моите заявки“ (the decision and its reason);
a field role — its own portal screen. An amount never reaches a role without the money right
(Р182).
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Optional
from urllib.parse import quote

NTYPE = "decision_refused"
INBOX_ROLES = ("Owner", "Admin", "Accountant", "SiteManager")
FINANCE_ROLES = ("Owner", "Admin", "Accountant")

TITLES = {
    "receipt": "Бонът е отказан", "report": "Отчетът е отказан", "late_report": "Закъснелият отчет е отказан",
    "quantity": "Акордното количество е отказано", "material_request": "Заявката за материал е отказана",
    "asset_intake": "Приемането на актив е отказано", "rate": "Смяната на ставка е отказана",
    "payment": "Плащането е отказано", "reversal": "Сторното е отказано",
    "tranche_reversal": "Сторното на транш е отказано",
}
RETURNED_TITLE = "Бонът е върнат за поправка"
HIDDEN = "причината е при офиса"


def target(kind: str, record_id: str, role: Optional[str], day: Optional[str] = None) -> Optional[str]:
    rid = quote(str(record_id), safe="")
    if role in INBOX_ROLES:
        return "/approvals?tab=requests&record=%s:%s" % (kind, rid)
    if kind == "material_request":
        return "/portal/requests/%s" % rid
    if kind == "receipt":
        return "/portal/receipts?id=%s" % rid
    if kind in ("report", "late_report"):
        return "/portal/hours" + ("?date=%s" % day if day else "")
    if kind == "quantity" and role == "Technician":
        return "/tech/labor-quantities"
    return None                                          # no screen of his own: the text says it all


async def refused(tenant, actor: dict, *, kind: str, record_id: str, reason: Optional[str], at: Optional[str],
                  people: Iterable[Any], about: Optional[str] = None, day: Optional[str] = None,
                  returned: bool = False) -> int:
    """``people``: who asked (and whose record it is); the one who refused is never told."""
    try:
        from app.permissions.finance_read import MONEY_TEXT
        from app.services.site_receipt_match import notify
        ids = [p for p in dict.fromkeys(people) if p and p != actor.get("id")]
        if not ids:
            return 0
        users = await tenant.users.find({"id": {"$in": ids}, "is_active": {"$ne": False}},
                                        {"_id": 0, "id": 1, "role": 1}).to_list(len(ids))
        sent = 0
        for u in users:
            text = [x for x in (about, day, (reason or "").strip()) if x]
            if u.get("role") not in FINANCE_ROLES:
                text = [HIDDEN if MONEY_TEXT.search(x) else x for x in text]
            data = {"kind": kind, "record_id": record_id}
            link = target(kind, record_id, u.get("role"), day)
            if link:
                data["link"] = link
            sent += await notify(
                tenant, [u["id"]], ntype=NTYPE, subject="%s:%s:%s" % (kind, record_id, at or ""),
                title=RETURNED_TITLE if returned else TITLES[kind], message=" · ".join(text), data=data)
        return sent
    except Exception:                                    # noqa: BLE001 — the decision is already written
        logging.getLogger("approvals").exception("refusal notice failed: %s %s", kind, record_id)
        return 0
