"""
RC90 WP-16 — a notification inside the program to the right person.

One writer: the existing ``notifications`` collection through ``site_receipt_match.notify``
(deterministic id per type + subject + person, so a repeat never notifies twice). No email,
no SMS, no outside service.

* only active people of the same company;
* a text with an amount (€, лв, %) never reaches a role without the finance right (Р182, R20);
* ``link`` is the address of the record inside the program.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.services.alarm_rules import COMPANY_ROLES, FINANCE_ROLES

NEUTRAL = "Има предупреждение — подробности при офиса."


async def active_people(tenant, user_ids: Iterable[str]) -> Dict[str, dict]:
    ids = [u for u in dict.fromkeys(user_ids) if u]
    rows = await tenant.users.get_many(ids, {"_id": 0, "id": 1, "role": 1, "is_active": 1})
    return {i: rows[i] for i in ids if i in rows and rows[i].get("is_active") is not False}


async def people_for(tenant, roles: Iterable[str], site_ids: Iterable[str]) -> List[str]:
    """Active people with one of ``roles``: the office for the whole company, the others only
    when they are on one of ``site_ids``."""
    from app.tenancy import project_team
    roles, sites = set(roles), [s for s in dict.fromkeys(site_ids) if s]
    out = [u["id"] for u in await tenant.users.find(
        {"role": {"$in": sorted(roles & set(COMPANY_ROLES))}, "is_active": {"$ne": False}},
        {"_id": 0, "id": 1}).to_list(None)]
    local = roles - set(COMPANY_ROLES)
    if local and sites:
        members: List[str] = []
        for s in sites:
            for uid in await project_team.project_member_ids(tenant, s):
                # one membership rule for reading and for notifying (the date window counts)
                if uid not in members and await project_team.is_member(tenant, uid, s):
                    members.append(uid)
        people = await active_people(tenant, members)
        out += [i for i, u in people.items() if u.get("role") in local]
    return list(dict.fromkeys(out))


async def send(tenant, user_ids: Iterable[str], *, ntype: str, subject: str, title: str,
               message: str, link: str, data: Optional[Dict[str, Any]] = None, session=None) -> int:
    """``subject`` names the thing (record + what happened to it): the same one is told once."""
    from app.permissions.finance_read import MONEY_TEXT
    from app.services.site_receipt_match import notify
    people = await active_people(tenant, user_ids)
    body = {**(data or {}), "link": link}
    full = [i for i, u in people.items() if u.get("role") in FINANCE_ROLES]
    rest = [i for i in people if i not in full]
    sent = await notify(tenant, full, ntype=ntype, subject=subject, title=title, message=message,
                        data=body, session=session) if full else 0
    if rest:
        safe = [NEUTRAL if MONEY_TEXT.search(t or "") else t for t in (title, message)]
        sent += await notify(tenant, rest, ntype=ntype, subject=subject, title=safe[0],
                             message=safe[1], data=body, session=session)
    return sent
