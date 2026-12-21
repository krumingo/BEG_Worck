"""
RC90 WP-11 — who is responsible for an asset (FLOW-011 „Двуфазно предаване и приемане“).

    handover → ``given`` (Чака приемане) → the receiver → ``accepted`` (Прието)
                                         → ``declined`` (Отказано / Проблем при приемане)
                                         → ``cancelled`` (the giver took it back)
    ``accepted`` → ``released`` when somebody else accepts the asset
    a return accepted by the store → ``returned`` (nobody's; the asset is „На склад“)

* The responsible person is the one ``accepted`` record. While a handover is ``given`` the
  asset keeps its holder, status and location — a scan or a photo never moves them.
* One ``accepted`` and one ``given`` record per asset: unique partial indexes
  (``services/assets/indexes.py``) + one transaction that first writes the asset itself
  (``custody_rev``), so two parallel transitions of one asset are serialized.
* An asset placed at a person before WP-11 (``location_type = employee`` and no custody
  record) has that person as its holder — :func:`holder_id`.
* Every transition: tenant layer, validation, movement row, AuditEvent. A repeated accept or
  the same handover sent again answers with the existing record (safe retry).
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

PENDING, ACCEPTED = "given", "accepted"
DECLINED, CANCELLED, RELEASED, RETURNED = "declined", "cancelled", "released", "returned"

TO_USER, TO_PROJECT, TO_WAREHOUSE, TO_GUEST = "user", "project", "warehouse", "guest"

#: may start / cancel a handover of an asset held by somebody else
MANAGER_ROLES = ("Admin", "Owner", "SiteManager", "Warehousekeeper")
#: FLOW-012 §9.4: a warehouse accepts through its keeper (or Owner/Admin)
STORE_ROLES = ("Admin", "Owner", "Warehousekeeper")
REFUSALS = ("refused", "problem")          # Отказано / Проблем при приемане

#: R20 / Р182: quantities and places, no prices (the purchase price, repair costs)
NO_MONEY_ROLES = ("Worker", "Technician", "Driver", "Warehousekeeper", "Viewer")

ENTITY = "asset_custody"
_TARGET = ("recipient_type", "custodian_user_id", "project_id", "warehouse_id",
           "external_name", "external_phone")
_NAME = {"_id": 0, "id": 1, "first_name": 1, "last_name": 1, "name": 1, "email": 1}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def refuse(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


def user_name(u: Optional[dict]) -> str:
    u = u or {}
    return (u.get("name") or f"{u.get('first_name') or ''} {u.get('last_name') or ''}".strip()
            or (u.get("email") or "").split("@")[0])


def text(v: Any, limit: int = 300) -> Optional[str]:
    return (str(v).strip()[:limit] or None) if v is not None else None


def hide_money(viewer: dict, row: dict, *fields: str) -> dict:
    if viewer.get("role") in NO_MONEY_ROLES:
        for f in fields:
            row[f] = None
    return row


def _kw(session) -> dict:
    return {"session": session} if session is not None else {}


async def _audit(tenant, actor: dict, action: str, rec: dict, holder_before: Optional[str],
                 reason: Optional[str] = None, file_ids: Optional[List[str]] = None) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R2_PROJECT_OPERATIONAL, build_event
    from app.audit.store import record_event
    # a guest's name and phone stay in the record, not in the append-only event
    keep = ("unit_id", "status", "recipient_type", "custodian_user_id", "project_id",
            "warehouse_id", "given_by_user_id", "from_user_id", "due_back_at", "refusal_kind")
    await record_event(tenant._db, build_event(                     # noqa: SLF001
        tenant_id=tenant.org_id, actor_type=ACTOR_HUMAN, actor_id=actor["id"],
        action=action, source_flow="FLOW-011", retention_class=RETENTION_R2_PROJECT_OPERATIONAL,
        entity_type=ENTITY, entity_id=rec["id"], reason=reason, related_file_ids=file_ids or [],
        structured_diff={"before": {"holder_user_id": holder_before},
                         "after": {k: rec.get(k) for k in keep}},
        effective_role_assignments=[actor.get("role") or ""], source_channel="api"))


# ═══════════════════════════════════════════════════════════════════ reads
async def accepted_record(tenant, unit_id: str, session=None) -> Optional[dict]:
    return await tenant.asset_custody.find_one({"unit_id": unit_id, "status": ACCEPTED},
                                               {"_id": 0}, **_kw(session))


async def pending_record(tenant, unit_id: str, session=None) -> Optional[dict]:
    return await tenant.asset_custody.find_one({"unit_id": unit_id, "status": PENDING},
                                               {"_id": 0}, **_kw(session))


def holder_id(unit: dict, record: Optional[dict]) -> Optional[str]:
    """The responsible user of the asset; ``None`` = nobody of the firm (store / guest)."""
    if record:
        return record.get("custodian_user_id")
    if unit.get("location_type") == "employee":
        return unit.get("location_id")
    return None


async def _unit(tenant, unit_id: str, session=None) -> dict:
    unit = await tenant.asset_units.get(unit_id, {"_id": 0}, **_kw(session))
    if not unit:
        raise refuse(404, "Unit not found")
    return unit


async def present(tenant, rec: Optional[dict], viewer: Optional[dict] = None) -> Optional[dict]:
    """A record with names. A guest's phone is shown to the office and to the giver only."""
    if not rec:
        return None
    rec = {k: v for k, v in rec.items() if k != "_id"}
    unit = await tenant.asset_units.get(rec.get("unit_id"), {"_id": 0}) or {}
    item = await tenant.asset_items.get(unit.get("item_id"), {"_id": 0, "name": 1}) or {}
    rec["unit_name"] = item.get("name") or unit.get("plate") or unit.get("qr_id") or rec.get("unit_id")
    rec["qr_id"], rec["unit_kind"] = unit.get("qr_id"), unit.get("kind")
    people = await tenant.users.get_many(
        [rec.get("custodian_user_id"), rec.get("given_by_user_id"), rec.get("from_user_id")], _NAME)
    for fld, out in (("custodian_user_id", "custodian_name"), ("given_by_user_id", "given_by_name"),
                     ("from_user_id", "from_name")):
        uid = rec.get(fld)
        rec[out] = (user_name(people.get(uid)) or uid) if uid else None
    kind = rec.get("recipient_type") or TO_USER
    if kind == TO_GUEST:
        rec["custodian_name"] = rec.get("external_name")
    elif kind == TO_PROJECT:
        rec["project_name"] = (await tenant.projects.get(
            rec.get("project_id"), {"_id": 0, "name": 1}) or {}).get("name")
    elif kind == TO_WAREHOUSE:
        rec["warehouse_name"] = (await tenant.warehouses.get(
            rec.get("warehouse_id"), {"_id": 0, "name": 1}) or {}).get("name")
    if viewer and viewer.get("role") not in MANAGER_ROLES and \
            viewer.get("id") != rec.get("given_by_user_id"):
        rec.pop("external_phone", None)
    rec["overdue"] = is_overdue(rec)
    return rec


async def state(tenant, unit_id: str, viewer: dict) -> dict:
    """``custody`` — who is responsible now (``accepted``); ``pending`` — the open handover."""
    unit = await _unit(tenant, unit_id)
    rec = await accepted_record(tenant, unit_id)
    pend = await pending_record(tenant, unit_id)
    hid = holder_id(unit, rec)
    holder = await tenant.users.get(hid, _NAME) if hid else None
    return {"custody": await present(tenant, rec, viewer),
            "pending": await present(tenant, pend, viewer),
            "holder_user_id": hid,
            "holder_name": user_name(holder) if holder else (rec or {}).get("external_name"),
            "can_accept": bool(pend and await may_accept(tenant, viewer, pend)),
            "can_give": hid == viewer["id"] or viewer.get("role") in MANAGER_ROLES or
            not (hid or rec)}


async def history(tenant, unit_id: str, viewer: dict) -> List[dict]:
    """Every handover of the asset, refusals included (FLOW-011: „Историята се пази“)."""
    await _unit(tenant, unit_id)
    rows = await tenant.asset_custody.find({"unit_id": unit_id}, {"_id": 0}).sort(
        "given_at", -1).to_list(200)
    return [await present(tenant, r, viewer) for r in rows]


async def held_unit_ids(tenant, user_id: str) -> List[str]:
    """What a person answers for: his accepted records + the old assets placed at him."""
    held = await tenant.asset_custody.find(
        {"custodian_user_id": user_id, "status": ACCEPTED}, {"_id": 0, "unit_id": 1}).to_list(1000)
    ids = {r["unit_id"] for r in held}
    placed = await tenant.asset_units.find(
        {"location_type": "employee", "location_id": user_id}, {"_id": 0, "id": 1}).to_list(1000)
    rest = [u["id"] for u in placed if u["id"] not in ids]
    if rest:
        others = {r["unit_id"] async for r in tenant.asset_custody.find(
            {"unit_id": {"$in": rest}, "status": ACCEPTED}, {"_id": 0, "unit_id": 1})}
        ids |= {i for i in rest if i not in others}
    return sorted(ids)


async def mine(tenant, user: dict) -> dict:
    """„Моите инструменти“: what I answer for, what waits for my „Прието“, and what I gave
    but nobody accepted yet (still mine)."""
    ids = await held_unit_ids(tenant, user["id"])
    out_going = await tenant.asset_custody.find(
        {"unit_id": {"$in": ids}, "status": PENDING}, {"_id": 0}).to_list(500) if ids else []
    return {"unit_ids": ids, "incoming": await incoming(tenant, user),
            "outgoing": [await present(tenant, r, user) for r in out_going]}


async def incoming(tenant, user: dict) -> List[dict]:
    """The handovers this person may accept: to him, to a project he runs, to the store."""
    ors: List[dict] = [{"custodian_user_id": user["id"]}]
    if user.get("role") in ("SiteManager", "Technician"):
        from app.services.site_receipt_match import technician_project_ids
        projects = list(await technician_project_ids(tenant, user) or [])
        if projects:
            ors.append({"recipient_type": TO_PROJECT, "project_id": {"$in": projects}})
    if user.get("role") in STORE_ROLES:
        ors.append({"recipient_type": TO_WAREHOUSE})
    rows = await tenant.asset_custody.find({"status": PENDING, "$or": ors}, {"_id": 0}).sort(
        "given_at", -1).to_list(100)
    return [await present(tenant, r, user) for r in rows]


def is_overdue(rec: dict, on: Optional[str] = None) -> bool:
    due = rec.get("due_back_at")
    return bool(due and rec.get("status") == ACCEPTED and due < (on or today()))


async def overdue_returns(tenant, on: Optional[str] = None) -> List[dict]:
    """Assets not back on their date — for WP-16 „просрочено връщане на инструмент“."""
    rows = await tenant.asset_custody.find(
        {"status": ACCEPTED, "due_back_at": {"$type": "string", "$lt": on or today()}},
        {"_id": 0}).sort("due_back_at", 1).to_list(500)
    return [await present(tenant, r) for r in rows]


# ═══════════════════════════════════════════════════════════════════ validation
def _due(value: Any, *, required: bool) -> Optional[str]:
    v = text(value, 10)
    if not v:
        if required:
            raise refuse(422, "Посочете до кога се връща")
        return None
    try:
        d = date.fromisoformat(v)
    except ValueError:
        raise refuse(422, "Срокът за връщане е дата ГГГГ-ММ-ДД") from None
    if d.isoformat() < today():
        raise refuse(422, "Срокът за връщане е минал")
    return d.isoformat()


async def _files(tenant, raw: Any) -> List[str]:
    files = [f for f in raw or [] if isinstance(f, str) and f]
    if len(await tenant.media_files.get_many(files, {"_id": 0, "id": 1})) != len(set(files)):
        raise refuse(404, "Снимката не е намерена")
    return files


async def _recipient(tenant, to: dict) -> dict:
    """The record fields of the proposed receiver (validated, of this tenant)."""
    kinds = [k for k in ("custodian_user_id", "project_id", "warehouse_id", "guest") if to.get(k)]
    if len(kinds) != 1:
        raise refuse(422, "Посочете на кого: човек, обект, склад или гост")
    kind = kinds[0]
    base = {k: None for k in _TARGET}
    if kind == "custodian_user_id":
        u = await tenant.users.get(to[kind], {"_id": 0, "id": 1, "is_active": 1})
        if not u or u.get("is_active") is False:
            raise refuse(404, "User not found")
        return {**base, "recipient_type": TO_USER, "custodian_user_id": u["id"]}
    if kind == "project_id":
        if not await tenant.projects.get(to[kind], {"_id": 0, "id": 1}):
            raise refuse(404, "Обектът не е намерен")
        from app.services.site_receipt_match import project_technician_ids
        if not await project_technician_ids(tenant, to[kind]):
            # FLOW-011: left „на обекта“ with nobody to accept it = not transferred
            raise refuse(422, "Обектът няма отговорник, който да приеме инструмента")
        return {**base, "recipient_type": TO_PROJECT, "project_id": to[kind]}
    if kind == "warehouse_id":
        if not await tenant.warehouses.get(to[kind], {"_id": 0, "id": 1}):
            raise refuse(404, "Складът не е намерен")
        return {**base, "recipient_type": TO_WAREHOUSE, "warehouse_id": to[kind]}
    g = to["guest"] if isinstance(to["guest"], dict) else {}
    name, phone, company = text(g.get("name"), 120), text(g.get("phone"), 30), text(g.get("company"), 120)
    if not name:
        raise refuse(422, "Напишете името на госта")
    if not phone or not re.fullmatch(r"\+?[0-9 ()/.\-]+", phone) or len(re.sub(r"\D", "", phone)) < 6:
        raise refuse(422, "Гост без телефон не може да вземе инструмент")
    if not company:
        raise refuse(422, "Напишете фирмата на госта")
    return {**base, "recipient_type": TO_GUEST, "external_name": name, "external_phone": phone,
            "external_company": company}


async def may_accept(tenant, user: dict, rec: dict) -> bool:
    kind = rec.get("recipient_type") or TO_USER
    if kind == TO_USER:
        return rec.get("custodian_user_id") == user["id"]
    if kind == TO_PROJECT:
        from app.services.site_receipt_match import project_technician_ids
        return user["id"] in await project_technician_ids(tenant, rec.get("project_id"))
    if kind == TO_WAREHOUSE:
        return user.get("role") in STORE_ROLES
    # a guest has no login: the giver (or the office) records his confirmation
    return user["id"] == rec.get("given_by_user_id") or user.get("role") in MANAGER_ROLES


def _same_target(a: dict, b: dict) -> bool:
    return all(a.get(k) == b.get(k) for k in _TARGET[1:]) and \
        (a.get("recipient_type") or TO_USER) == (b.get("recipient_type") or TO_USER)


# ═══════════════════════════════════════════════════════════════════ transitions
async def _transaction(tenant, unit_id: str, body) -> Any:
    """``body(session, unit)`` in one transaction that first writes the asset — the lock that
    serializes every custody transition of it. The unique indexes are the last guard."""
    from app.services.invoice_line_lock import run_transaction
    from app.services.invoice_number_uniqueness import is_duplicate_key_error
    out: Dict[str, Any] = {}

    async def _run(session):
        res = await tenant.asset_units.update_one({"id": unit_id}, {"$inc": {"custody_rev": 1}},
                                                  **_kw(session))
        if res.matched_count != 1:
            raise refuse(404, "Unit not found")
        out["result"] = await body(session, await _unit(tenant, unit_id, session))

    try:
        await run_transaction(tenant, _run)
    except Exception as exc:
        if is_duplicate_key_error(exc):
            raise refuse(409, "Друг току-що промени отговорника — презаредете") from None
        raise
    return out["result"]


def _place(rec: dict) -> dict:
    """Where the asset is once the receiver accepted it."""
    kind = rec["recipient_type"]
    if kind == TO_USER:
        return {"location_type": "employee", "location_id": rec["custodian_user_id"], "status": "in_use"}
    if kind == TO_PROJECT:
        return {"location_type": "project", "location_id": rec["project_id"], "status": "in_use"}
    if kind == TO_WAREHOUSE:
        return {"location_type": "warehouse", "location_id": rec["warehouse_id"], "status": "available"}
    return {"location_type": "guest", "location_id": None, "status": "in_use",
            "location_name_cached": rec["external_name"]}


async def _complete(tenant, actor: dict, unit: dict, rec: dict, session, *, insert: bool,
                    action: str, extra: Optional[dict] = None) -> dict:
    """The ONE place where the responsibility changes: old holder out, new one in, the asset
    moved, the movement written. The previous record is released first, so the unique index
    never sees two ``accepted``; without transactions a lost claim is undone."""
    ts = now()
    previous = await accepted_record(tenant, unit["id"], session)
    store = rec["recipient_type"] == TO_WAREHOUSE
    done = {**rec, **(extra or {}), "status": RETURNED if store else ACCEPTED, "accepted_at": ts,
            "accepted_by_user_id": actor["id"], "from_user_id": holder_id(unit, previous),
            "released_at": ts if store else None}
    if rec["recipient_type"] == TO_PROJECT:
        done["custodian_user_id"] = actor["id"]           # the site's responsible who accepted
    if previous:
        await tenant.asset_custody.update_one(
            {"id": previous["id"], "status": ACCEPTED},
            {"$set": {"status": RELEASED, "released_at": ts, "released_by_custody_id": rec["id"]}},
            **_kw(session))
    try:
        if insert:
            await tenant.asset_custody.insert_one(dict(done), **_kw(session))
        else:
            res = await tenant.asset_custody.update_one(
                {"id": rec["id"], "status": PENDING},
                {"$set": {k: v for k, v in done.items() if k not in ("id", "org_id")}}, **_kw(session))
            if res.matched_count != 1:
                raise refuse(409, "Предаването вече не чака приемане")
    except Exception:
        if session is None and previous:
            await tenant.asset_custody.update_one(
                {"id": previous["id"]}, {"$set": {"status": ACCEPTED, "released_at": None},
                                         "$unset": {"released_by_custody_id": ""}})
        raise
    place = _place(done)
    change: Dict[str, Any] = {"$set": place}
    if "location_name_cached" not in place:
        change["$unset"] = {"location_name_cached": ""}
    await tenant.asset_units.update_one({"id": unit["id"]}, change, **_kw(session))
    await tenant.asset_movements.insert_one({
        "id": str(uuid.uuid4()), "org_id": tenant.org_id, "unit_id": unit["id"], "action": action,
        "from_type": unit.get("location_type"), "from_id": unit.get("location_id"),
        "to_type": place["location_type"], "to_id": place["location_id"],
        "to_name_cached": place.get("location_name_cached"),
        "by_user": rec["given_by_user_id"], "accepted_by": actor["id"], "by_name": user_name(actor),
        "custody_id": rec["id"], "note": rec.get("note"), "at": ts}, **_kw(session))
    return {"record": done, "holder_before": done["from_user_id"]}


async def handover(tenant, actor: dict, unit_id: str, to: dict, *, note: Any = None,
                   due_back_at: Any = None, system: bool = False) -> dict:
    """„Предай“ — a proposal; the present holder keeps the responsibility until „Прието“.
    When the giver IS the receiver (takes it himself; the keeper receives a return) the act
    is the acceptance. ``system`` — the office's intake approval: it has no giver and always
    waits for the person's own „Прието“."""
    await _unit(tenant, unit_id)
    target = await _recipient(tenant, to)
    kind = target["recipient_type"]
    due = _due(due_back_at, required=kind == TO_GUEST)
    direct = not system and (
        (kind == TO_USER and target["custodian_user_id"] == actor["id"]) or
        (kind == TO_WAREHOUSE and actor.get("role") in STORE_ROLES))
    action = {TO_WAREHOUSE: "return"}.get(kind, "take" if direct else "handover")

    async def body(session, unit):
        if unit.get("status") == "written_off":
            raise refuse(409, "Активът е бракуван")
        current = await accepted_record(tenant, unit_id, session)
        hid = holder_id(unit, current)
        pend = await pending_record(tenant, unit_id, session)
        if kind == TO_USER and hid == target["custodian_user_id"] and (current or not direct):
            if direct and not pend:
                return {"record": current, "holder_before": hid, "repeat": True}
            raise refuse(409, "Активът вече е при този човек")
        if not (system or direct) and (hid or current) and hid != actor["id"] and \
                actor.get("role") not in MANAGER_ROLES:
            raise refuse(403, "Само този, при когото е, или офисът може да го предаде")
        if pend:
            if not _same_target(pend, target):
                raise refuse(409, "Има предаване, което чака приемане")
            if not direct:
                return {"record": pend, "holder_before": hid, "repeat": True}
            return await _complete(tenant, actor, unit, {**target, **pend}, session, insert=False,
                                   action=action)
        rec = {"id": str(uuid.uuid4()), "org_id": tenant.org_id, "unit_id": unit_id, **target,
               "status": PENDING, "given_by_user_id": actor["id"], "from_user_id": hid,
               "given_at": now(), "accepted_at": None, "released_at": None, "note": text(note),
               "due_back_at": due}
        if direct:
            return await _complete(tenant, actor, unit, rec, session, insert=True, action=action)
        await tenant.asset_custody.insert_one(dict(rec), **_kw(session))
        return {"record": rec, "holder_before": hid}

    out = await _transaction(tenant, unit_id, body)
    rec = out["record"]
    if not out.get("repeat"):
        await _audit(tenant, actor, "asset_custody.given" if rec["status"] == PENDING
                     else "asset_custody.accepted", rec, out["holder_before"])
    return rec


async def relocate(tenant, actor: dict, unit_id: str, action: str, *, to_type: Optional[str] = None,
                   to_id: Optional[str] = None, status: Optional[str] = None, note: Any = None,
                   only_free: bool = False) -> str:
    """The physical place / state only (left at a site, sent to repair) — never the holder.
    An asset held only through its old ``employee`` place gets its record first, so moving it
    does not lose the responsible person. ``only_free`` — the office's correction of a place:
    refused while somebody answers for the asset. Returns the movement id."""
    movement = str(uuid.uuid4())

    async def body(session, unit):
        current = await accepted_record(tenant, unit_id, session)
        hid = holder_id(unit, current)
        if only_free and (hid or current or await pending_record(tenant, unit_id, session)):
            raise refuse(409, "Активът има отговорник — сменете го с „Предай“ и „Прието“")
        new = {k: v for k, v in (("location_type", to_type), ("location_id", to_id),
                                 ("status", status)) if v}
        ts = now()
        if to_type and hid and not current:
            await tenant.asset_custody.insert_one({
                "id": str(uuid.uuid4()), "org_id": tenant.org_id, "unit_id": unit_id,
                **{k: None for k in _TARGET}, "recipient_type": TO_USER, "custodian_user_id": hid,
                "status": ACCEPTED, "given_by_user_id": hid, "from_user_id": None,
                "given_at": ts, "accepted_at": ts, "accepted_by_user_id": None, "released_at": None,
                "note": "отговорник от мястото на актива преди WP-11", "due_back_at": None}, **_kw(session))
        change: Dict[str, Any] = {"$set": new}
        if to_type:
            change["$unset"] = {"location_name_cached": ""}
        await tenant.asset_units.update_one({"id": unit_id}, change, **_kw(session))
        await tenant.asset_movements.insert_one({
            "id": movement, "org_id": tenant.org_id, "unit_id": unit_id, "action": action,
            "from_type": unit.get("location_type"), "from_id": unit.get("location_id"),
            "to_type": to_type or unit.get("location_type"), "to_id": to_id or unit.get("location_id"),
            "by_user": actor["id"], "by_name": user_name(actor), "note": text(note), "at": ts},
            **_kw(session))
        return movement
    return await _transaction(tenant, unit_id, body)


async def _get(tenant, custody_id: str) -> dict:
    rec = await tenant.asset_custody.get(custody_id, {"_id": 0})
    if not rec:
        raise refuse(404, "Not found")
    rec.setdefault("recipient_type", TO_USER)              # records from before WP-11
    return rec


async def accept(tenant, actor: dict, custody_id: str, confirmation: Optional[dict] = None) -> dict:
    """„Прието“ — only the receiver, and only here the responsibility changes. A guest has no
    login: his confirmation (signed paper / photo, or how he confirmed) is mandatory."""
    rec = await _get(tenant, custody_id)
    if rec["status"] in (ACCEPTED, RETURNED) and rec.get("accepted_by_user_id") == actor["id"]:
        return rec                                                       # a retry
    if not await may_accept(tenant, actor, rec):
        raise refuse(403, "Само получателят може да приеме")
    if rec["status"] != PENDING:
        raise refuse(400, "Предаването вече не чака приемане")
    conf = confirmation or {}
    files, note = await _files(tenant, conf.get("file_ids")), text(conf.get("note"))
    if rec["recipient_type"] == TO_GUEST and not files and not note:
        raise refuse(422, "Гостът приема с подпис, снимка или бележка как е потвърдил")
    extra = {"acceptance_note": note, "acceptance_file_ids": files}

    async def body(session, unit):
        return await _complete(tenant, actor, unit, rec, session, insert=False, extra=extra,
                               action="return" if rec["recipient_type"] == TO_WAREHOUSE else "handover")
    out = await _transaction(tenant, rec["unit_id"], body)
    await _audit(tenant, actor, "asset_custody.accepted", out["record"], out["holder_before"],
                 file_ids=files)
    return out["record"]


async def _close_pending(tenant, rec: dict, fields: dict) -> dict:
    async def body(session, unit):
        res = await tenant.asset_custody.update_one(
            {"id": rec["id"], "status": PENDING}, {"$set": {**fields, "released_at": now()}},
            **_kw(session))
        if res.matched_count != 1:
            raise refuse(409, "Предаването вече не чака приемане")
        return {**rec, **fields}
    return await _transaction(tenant, rec["unit_id"], body)


async def decline(tenant, actor: dict, custody_id: str, *, reason: Any, kind: str = "refused",
                  file_ids: Any = None) -> dict:
    """„Отказвам“ / „Проблем“ — with a reason; whoever was responsible stays so."""
    rec = await _get(tenant, custody_id)
    if not await may_accept(tenant, actor, rec):
        raise refuse(403, "Само получателят може да откаже")
    if rec["status"] != PENDING:
        raise refuse(400, "Предаването вече не чака приемане")
    if kind not in REFUSALS:
        raise refuse(422, "Отказ или проблем при приемане")
    reason = text(reason)
    if not reason:
        raise refuse(422, "Напишете защо отказвате")
    files = await _files(tenant, file_ids)
    out = await _close_pending(tenant, rec, {
        "status": DECLINED, "refusal_kind": kind, "refusal_reason": reason,
        "refusal_file_ids": files, "declined_by_user_id": actor["id"]})
    await _audit(tenant, actor, "asset_custody.declined", out, rec.get("from_user_id"),
                 reason=reason, file_ids=files)
    return out


async def cancel(tenant, actor: dict, custody_id: str) -> dict:
    """The giver (or the office) withdraws a handover nobody has accepted."""
    rec = await _get(tenant, custody_id)
    if actor["id"] not in (rec.get("given_by_user_id"), rec.get("from_user_id")) and \
            actor.get("role") not in MANAGER_ROLES:
        raise refuse(403, "Само предаващият или офисът може да отмени предаването")
    if rec["status"] != PENDING:
        raise refuse(400, "Предаването вече не чака приемане")
    out = await _close_pending(tenant, rec, {"status": CANCELLED, "cancelled_by_user_id": actor["id"]})
    await _audit(tenant, actor, "asset_custody.cancelled", out, rec.get("from_user_id"))
    return out


async def alerts(tenant, *, pending_before: str) -> dict:
    pending = await tenant.asset_custody.find(
        {"status": PENDING, "given_at": {"$lte": pending_before}}, {"_id": 0}).sort(
        "given_at", 1).to_list(100)
    units = await tenant.asset_units.find(
        {"location_type": "project"},
        {"_id": 0, "id": 1, "item_id": 1, "qr_id": 1, "location_id": 1}).to_list(500)
    covered = {c["unit_id"] async for c in tenant.asset_custody.find(
        {"unit_id": {"$in": [u["id"] for u in units]}, "status": ACCEPTED},
        {"_id": 0, "unit_id": 1})} if units else set()
    free = [u for u in units if u["id"] not in covered]
    items = await tenant.asset_items.get_many([u.get("item_id") for u in free], {"_id": 0, "name": 1})
    projects = await tenant.projects.get_many([u.get("location_id") for u in free], {"_id": 0, "name": 1})
    return {"pending_old": [await present(tenant, r) for r in pending],
            "overdue_returns": await overdue_returns(tenant),
            "no_custodian": [{
                "unit_id": u["id"],
                "unit_name": (items.get(u.get("item_id")) or {}).get("name") or u.get("qr_id") or u["id"],
                "project_name": (projects.get(u.get("location_id")) or {}).get("name")
                or u.get("location_id")} for u in free]}
