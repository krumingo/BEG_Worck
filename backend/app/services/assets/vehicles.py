"""
RC90 WP-11 — company vehicles (Р193): an ``asset_units`` row with ``kind = "vehicle"``.

Fields on the asset (no new collection):
    plate         normalized registration number, unique in the firm
    km, km_date   the odometer now — DERIVED from ``km_readings``
    km_readings   [{id, km, date, source, ref_id, oil_change, out_of_order, void, by, at}]
    oil           {last_km, last_date, interval_km}; last_* are derived from the latest
                  reading marked ``oil_change`` — a new change restarts the counter by itself

A reading comes from a fuel / car receipt (``receipts.py`` calls :func:`sync_receipt`), from
a trip (:func:`record_trip_km`) or by hand. One source document = one reading (``ref_id``),
so a corrected receipt corrects its reading and a rejected one takes it back.

A reading lower than an earlier-dated one is kept and marked ``out_of_order``; it never
turns the odometer back. A wrong high reading is voided by the office with a reason — the
card falls back to the others. Nothing is deleted.

Oil state for WP-16 (alarm „масло“): :func:`oil_state` / :func:`oil_due`.
"""
from __future__ import annotations

import math
import re
import uuid
from datetime import date
from typing import Any, Callable, Dict, List, Optional

from app.services.assets.custody import (NO_MONEY_ROLES, accepted_record, holder_id, now, refuse, text, today,
                                         user_name)

KIND = "vehicle"
ITEM_TYPE = "vehicle"
ENTITY = "asset_unit"

#: Р193(3): „под 1000 км — предупреждение и известие до Крум“
OIL_WARN_KM = 1000
OIL_UNKNOWN, OIL_OK, OIL_DUE_SOON, OIL_OVERDUE = "unknown", "ok", "due_soon", "overdue"

SRC_INITIAL, SRC_MANUAL, SRC_RECEIPT = "initial", "manual", "receipt"
SRC_TRIP_START, SRC_TRIP_END = "trip_start", "trip_end"
MAX_KM = 3_000_000
OIL_NEEDS_KM = "При смяна на масло впишете километрите на колата — от тях се брои следващата смяна"

#: sees the costs of every car; the holder sees those of his own (Р193(2)), a Worker none
MONEY_ROLES = ("Owner", "Admin", "Accountant")
#: may write a reading of a car that is not at them
OFFICE_ROLES = ("Owner", "Admin", "Accountant", "SiteManager", "Warehousekeeper")

LITRES = ("л", "л.", "l", "lt", "ltr", "литър", "литра", "литри")
_LOOKALIKE = str.maketrans("АВЕКМНОРСТУХ", "ABEKMHOPCTYX")


# ═══════════════════════════════════════════════════════════════════ pure rules
def normalize_plate(value: Any) -> Optional[str]:
    v = re.sub(r"[\s\-.]", "", str(value or "")).upper().translate(_LOOKALIKE)
    if not v:
        return None
    if not re.fullmatch(r"[A-Z0-9]{4,10}", v):
        raise refuse(422, "Регистрационният номер е от 4 до 10 букви и цифри")
    return v


def parse_km(value: Any, *, field: str = "Километрите") -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or value < 0 or value > MAX_KM or value != int(value):
        raise refuse(422, "%s са цяло число от 0 до %d" % (field, MAX_KM))
    return int(value)


def parse_date(value: Any) -> str:
    v = text(value, 10) or today()
    try:
        d = date.fromisoformat(v).isoformat()
    except ValueError:
        raise refuse(422, "Датата е във формат ГГГГ-ММ-ДД") from None
    if d > today():
        raise refuse(422, "Датата е в бъдещето")
    return d


def new_unit_fields(item_type: Optional[str]) -> Dict[str, Any]:
    """What a new asset of the type „Превозно средство“ carries, by whatever way it came."""
    if item_type != ITEM_TYPE:
        return {}
    return {"kind": KIND, "plate": None, "km": None, "km_date": None, "km_readings": [],
            "oil": {"last_km": None, "last_date": None, "interval_km": None}}


def derive(readings: List[dict], interval_km: Optional[int]) -> Dict[str, Any]:
    """``km`` / ``km_date`` / ``oil`` from the readings; marks the ones out of order."""
    out = sorted((dict(r) for r in readings), key=lambda r: (r["date"], r["km"], r["at"]))
    top: Optional[dict] = None
    for r in out:
        r["out_of_order"] = False
        if r.get("void"):
            continue
        if top is not None and r["km"] < top["km"]:
            r["out_of_order"] = True
        else:
            top = r
    changes = [r for r in out if r.get("oil_change") and not r.get("void")]
    last = changes[-1] if changes else None
    return {"km_readings": out, "km": top["km"] if top else None,
            "km_date": top["date"] if top else None,
            "oil": {"last_km": last["km"] if last else None,
                    "last_date": last["date"] if last else None, "interval_km": interval_km}}


def oil_state(vehicle: dict) -> Dict[str, Any]:
    """``unknown`` / ``ok`` / ``due_soon`` (less than 1000 km left) / ``overdue``, with the
    next change and what is left. WP-16 raises the alarm on ``due_soon`` and ``overdue``."""
    oil = vehicle.get("oil") or {}
    km, last, interval = vehicle.get("km"), oil.get("last_km"), oil.get("interval_km")
    if km is None or last is None or not interval:
        return {"state": OIL_UNKNOWN, "next_km": None, "remaining_km": None}
    next_km = last + interval
    left = next_km - km
    state = OIL_OVERDUE if left <= 0 else OIL_DUE_SOON if left < OIL_WARN_KM else OIL_OK
    return {"state": state, "next_km": next_km, "remaining_km": left}


# ═══════════════════════════════════════════════════════════════════ reads
async def get_vehicle(tenant, vehicle_id: Optional[str]) -> dict:
    v = await tenant.asset_units.get(vehicle_id, {"_id": 0})
    if not v or v.get("kind") != KIND:
        raise refuse(404, "Колата не е намерена")
    return v


async def present(tenant, v: dict, *, readings: int = 0) -> dict:
    item = await tenant.asset_items.get(v.get("item_id"), {"_id": 0, "name": 1, "brand": 1, "model": 1}) or {}
    hid = holder_id(v, await accepted_record(tenant, v["id"]))
    holder = await tenant.users.get(hid, {"_id": 0, "id": 1, "name": 1, "first_name": 1,
                                          "last_name": 1, "email": 1}) if hid else None
    out = {k: v.get(k) for k in ("id", "item_id", "qr_id", "kind", "plate", "status", "km",
                                 "km_date", "is_active", "notes", "purchase_date", "warranty_months")}
    out.update({"name": item.get("name") or v.get("plate"), "brand": item.get("brand"),
                "model": item.get("model"), "holder_user_id": hid,
                "holder_name": user_name(holder) if holder else None,
                "oil": {**(v.get("oil") or {}), **oil_state(v)}})
    if readings:
        out["km_readings"] = list(reversed(v.get("km_readings") or []))[:readings]
    return out


async def list_vehicles(tenant, flt: Optional[dict] = None) -> List[dict]:
    rows = await tenant.asset_units.find(
        {"kind": KIND, "is_active": {"$ne": False}, **(flt or {})}, {"_id": 0, "km_readings": 0}).sort(
        "plate", 1).to_list(500)
    return [await present(tenant, v) for v in rows]


async def oil_due(tenant) -> List[dict]:
    """The cars whose oil change is near or past — for WP-16."""
    return [v for v in await list_vehicles(tenant, {"km": {"$type": "number"}})
            if v["oil"]["state"] in (OIL_DUE_SOON, OIL_OVERDUE)]


async def is_holder(tenant, user: dict, v: dict) -> bool:
    return holder_id(v, await accepted_record(tenant, v["id"])) == user["id"]


async def may_write(tenant, user: dict, v: dict) -> bool:
    return user.get("role") in OFFICE_ROLES or await is_holder(tenant, user, v)


async def may_see_costs(tenant, user: dict, v: dict) -> bool:
    if user.get("role") in MONEY_ROLES:
        return True
    return user.get("role") != "Worker" and await is_holder(tenant, user, v)


# ═══════════════════════════════════════════════════════════════════ writes
async def _audit(tenant, actor: dict, action: str, vehicle_id: str, diff: dict,
                 reason: Optional[str] = None) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R2_PROJECT_OPERATIONAL, build_event
    from app.audit.store import record_event
    await record_event(tenant._db, build_event(                     # noqa: SLF001
        tenant_id=tenant.org_id, actor_type=ACTOR_HUMAN, actor_id=actor["id"], action=action,
        source_flow="FLOW-011", retention_class=RETENTION_R2_PROJECT_OPERATIONAL,
        entity_type=ENTITY, entity_id=vehicle_id, reason=reason, structured_diff=diff,
        effective_role_assignments=[actor.get("role") or ""], source_channel="api"))


async def _mutate(tenant, vehicle_id: str, change: Callable[[List[dict]], Optional[List[dict]]],
                  fields: Optional[dict] = None) -> Optional[Dict[str, Any]]:
    """Apply ``change`` to the readings and store the derived card in ONE conditional write
    (``km_rev``); a concurrent writer makes it read again. ``None`` = nothing to change."""
    for _ in range(8):
        v = await get_vehicle(tenant, vehicle_id)
        readings = change([dict(r) for r in v.get("km_readings") or []])
        if readings is None and not fields:
            return None
        extra = dict(fields or {})
        interval = extra.pop("interval_km", (v.get("oil") or {}).get("interval_km"))
        new = {**extra, **derive(readings if readings is not None else v.get("km_readings") or [], interval)}
        res = await tenant.asset_units.update_one(
            {"id": vehicle_id, "km_rev": v.get("km_rev")},
            {"$set": {**new, "km_rev": (v.get("km_rev") or 0) + 1}})
        if res.matched_count == 1:
            return {"before": v, "after": {**v, **new}}
    raise refuse(409, "Колата току-що е променена — опитайте отново")


def _reading(actor: dict, km: int, on: str, source: str, ref_id: Optional[str], oil_change: bool,
             note: Optional[str]) -> dict:
    return {"id": str(uuid.uuid4()), "km": km, "date": on, "source": source, "ref_id": ref_id,
            "oil_change": oil_change, "note": note, "by": actor["id"], "at": now()}


async def record_km(tenant, actor: dict, vehicle_id: str, km: int, *, on: str, source: str,
                    ref_id: Optional[str] = None, oil_change: bool = False,
                    note: Optional[str] = None) -> dict:
    """One reading. With ``ref_id`` it replaces the reading of the same document."""
    def change(rows):
        same = next((r for r in rows if ref_id and r.get("ref_id") == ref_id and not r.get("void")), None)
        if same and (same["km"], same["date"], bool(same.get("oil_change"))) == (km, on, oil_change):
            return None
        if same:
            same.update(void=True, void_reason="поправено в документа", void_by=actor["id"], void_at=now())
        return rows + [_reading(actor, km, on, source, ref_id, oil_change, note)]
    out = await _mutate(tenant, vehicle_id, change)
    if out is None:
        return await get_vehicle(tenant, vehicle_id)
    await _audit(tenant, actor, "vehicle.oil_changed" if oil_change else "vehicle.km_recorded",
                 vehicle_id, {"before": {k: out["before"].get(k) for k in ("km", "km_date", "oil")},
                              "after": {**{k: out["after"].get(k) for k in ("km", "km_date", "oil")},
                                        "reading_km": km, "source": source, "ref_id": ref_id}})
    return out["after"]


async def void_reading(tenant, actor: dict, vehicle_id: str, reading_id: str, reason: Any) -> dict:
    """The office takes back a wrong reading; the card is what the others say."""
    reason = text(reason)
    if not reason:
        raise refuse(422, "Напишете защо се маха показанието")

    def change(rows):
        r = next((x for x in rows if x["id"] == reading_id), None)
        if r is None:
            raise refuse(404, "Показанието не е намерено")
        if r.get("void"):
            return None
        r.update(void=True, void_reason=reason, void_by=actor["id"], void_at=now())
        return rows
    out = await _mutate(tenant, vehicle_id, change)
    if out is None:
        return await get_vehicle(tenant, vehicle_id)
    await _audit(tenant, actor, "vehicle.km_voided", vehicle_id, {
        "before": {"km": out["before"].get("km"), "reading_id": reading_id},
        "after": {"km": out["after"].get("km")}}, reason=reason)
    return out["after"]


async def set_interval(tenant, actor: dict, vehicle_id: str, interval_km: Optional[int]) -> dict:
    out = await _mutate(tenant, vehicle_id, lambda rows: None, {"interval_km": interval_km})
    if (out["before"].get("oil") or {}).get("interval_km") != interval_km:
        await _audit(tenant, actor, "vehicle.oil_interval_set", vehicle_id, {
            "before": {"oil": out["before"].get("oil")}, "after": {"oil": out["after"].get("oil")}})
    return out["after"]


# ═══════════════════════════════════════════════════════════════════ receipts (WP-07)
async def check_receipt(tenant, doc: dict) -> None:
    """Before a receipt is sent: kilometres need the car they were read from, and an oil change
    needs its kilometres — the next change is counted from them (Р193(3))."""
    oil_change = doc.get("doc_kind") == "vehicle" and doc.get("doc_subkind") == "oil"
    if doc.get("odometer_km") is None:
        if oil_change:
            raise refuse(422, OIL_NEEDS_KM)
        return
    if not doc.get("vehicle_id"):
        raise refuse(422, "Изберете колата, за която са километрите")
    await get_vehicle(tenant, doc["vehicle_id"])


async def sync_receipt(tenant, actor: dict, doc: dict) -> None:
    """The receipt's reading on its car — called by WP-07 when a receipt is sent, corrected
    or rejected. An oil-change receipt (``vehicle`` / ``oil``) restarts the oil counter."""
    active = doc.get("status") in ("submitted", "approved") and doc.get("odometer_km") is not None
    target = doc.get("vehicle_id") if active else None
    stale = await tenant.asset_units.find(
        {"km_readings.ref_id": doc["id"], "id": {"$ne": target}}, {"_id": 0, "id": 1}).to_list(50)
    for u in stale:
        def take_back(rows):
            mine = [r for r in rows if r.get("ref_id") == doc["id"] and not r.get("void")]
            for r in mine:
                r.update(void=True, void_reason="бонът е отказан или е за друга кола",
                         void_by=actor["id"], void_at=now())
            return rows if mine else None
        out = await _mutate(tenant, u["id"], take_back)
        if out:
            await _audit(tenant, actor, "vehicle.km_voided", u["id"], {
                "before": {"km": out["before"].get("km")},
                "after": {"km": out["after"].get("km"), "receipt_id": doc["id"]}})
    if target:
        await record_km(tenant, actor, target, int(doc["odometer_km"]),
                        on=min(doc.get("receipt_date") or today(), today()), source=SRC_RECEIPT,
                        ref_id=doc["id"],
                        oil_change=doc.get("doc_kind") == "vehicle" and doc.get("doc_subkind") == "oil")


# ═══════════════════════════════════════════════════════════════════ trips (WP-05)
async def record_trip_km(tenant, actor: dict, vehicle_id: str, trip_id: str, moment: str, km: int) -> dict:
    """``km_start`` / ``km_end`` of a driver's trip, on the trip and on the car."""
    from app.services.deliveries.constants import TRIP_KIND
    if moment not in ("start", "end"):
        raise refuse(422, "Километри при тръгване или при край на курса")
    trip = await tenant.deliveries.find_one({"id": trip_id, "kind": TRIP_KIND}, {"_id": 0})
    if not trip:
        raise refuse(404, "Курсът не е намерен")
    if trip.get("driver_user_id") != actor["id"] and actor.get("role") not in ("Owner", "Admin"):
        raise refuse(403, "Това не е твоят курс")
    await get_vehicle(tenant, vehicle_id)
    if trip.get("vehicle_unit_id") not in (None, vehicle_id):
        raise refuse(409, "Курсът е с друга кола")
    start, end = (km, trip.get("km_end")) if moment == "start" else (trip.get("km_start"), km)
    if start is not None and end is not None and end < start:
        raise refuse(422, "Километрите в края са по-малко от тези при тръгване")
    res = await tenant.deliveries.update_one(
        {"id": trip_id, "vehicle_unit_id": {"$in": [None, vehicle_id]}},
        {"$set": {"vehicle_unit_id": vehicle_id, "km_" + moment: km}})
    if res.matched_count != 1:
        raise refuse(409, "Курсът е с друга кола")
    return await record_km(tenant, actor, vehicle_id, km, on=trip.get("work_date") or today(),
                           source=SRC_TRIP_START if moment == "start" else SRC_TRIP_END,
                           ref_id="%s:%s" % (trip_id, moment))


# ═══════════════════════════════════════════════════════════════════ statistics (Р193(2))
def _month_km(v: dict, month: str) -> int:
    # the last oil change typed when the car was entered is history: counting from it would
    # put the kilometres of many months into the first one
    rows = [r for r in v.get("km_readings") or [] if not r.get("void") and not r.get("out_of_order")
            and not (r.get("source") == SRC_INITIAL and r.get("oil_change"))]
    before = [r["km"] for r in rows if r["date"][:7] < month]
    inside = [r["km"] for r in rows if r["date"][:7] == month]
    if not inside:
        return 0
    return max(inside) - (max(before) if before else min(inside))


async def stats(tenant, v: dict, month: str, viewer: dict) -> Dict[str, Any]:
    """The month of one car: costs by kind (only officially entered invoices, Р99), km,
    litres, l/100 km, € per km. The amounts are the car's part of each document.

    Р182: a field role sees the amounts of HIS OWN receipts only (``scope = "own"``) — a
    receipt of the previous driver or of the office is not in his documents or sums, and there
    is no € per km, which would be of a part. Kilometres and litres are not money."""
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise refuse(422, "Месецът е във формат ГГГГ-ММ")
    from app.services.ai_proposal import BGN_PER_EUR
    from app.services.invoice_allocation import RECEIVED_LINE_FIELDS, received_line_allocations
    lines = await tenant.invoice_lines.find(
        {"allocations": {"$elemMatch": {"type": "vehicle", "ref_id": v["id"]}}},
        {"_id": 0, "invoice_id": 1, "qty": 1, "unit": 1, "allocations": 1}).to_list(10000)
    invoices = await tenant.invoices.find(
        {"id": {"$in": sorted({l["invoice_id"] for l in lines})}, "issue_date": {"$regex": "^" + month}},
        {"_id": 0, "issue_date": 1, "invoice_no": 1, "counterparty_name": 1, "doc_kind": 1,
         "doc_subkind": 1, "status": 1, "currency": 1, "source_intake_id": 1,
         **RECEIVED_LINE_FIELDS}).to_list(2000) if lines else []
    parts = await received_line_allocations(tenant, tenant.org_id, invoices)
    own_only = viewer.get("role") in NO_MONEY_ROLES
    own = {r["id"] for r in await tenant.ocr_invoice_intake.find(
        {"id": {"$in": [i["source_intake_id"] for i in invoices if i.get("source_intake_id")]},
         "buyer_user_id": viewer["id"]}, {"_id": 0, "id": 1}).to_list(2000)} if own_only and invoices else set()
    docs, by_kind, litres = [], {}, 0.0
    for inv in sorted(invoices, key=lambda i: i.get("issue_date") or ""):
        mine = [p for p in parts.get(inv["id"]) or [] if p["type"] == "vehicle" and p["ref_id"] == v["id"]]
        if not mine:
            continue
        kind = "fuel" if inv.get("doc_kind") == "fuel" else inv.get("doc_subkind") or "other"
        if kind == "fuel":
            litres += sum(float(a.get("qty") or l.get("qty") or 0) for l in lines
                          if l["invoice_id"] == inv["id"] and
                          str(l.get("unit") or "").strip().lower() in LITRES
                          for a in l["allocations"] if a.get("type") == "vehicle" and a.get("ref_id") == v["id"])
        if own_only and inv.get("source_intake_id") not in own:
            continue
        rate = BGN_PER_EUR if inv.get("currency") == "BGN" else 1       # one currency: EUR
        ex = round(sum(p["ex"] for p in mine) / rate, 2)
        inc = round(sum(p["inc"] for p in mine) / rate, 2)
        docs.append({"invoice_id": inv["id"], "receipt_id": inv.get("source_intake_id"),
                     "date": inv.get("issue_date"), "number": inv.get("invoice_no"),
                     "supplier": inv.get("counterparty_name"), "kind": kind, "ex_vat": ex, "inc_vat": inc})
        by_kind[kind] = round(by_kind.get(kind, 0) + inc, 2)
    km = _month_km(v, month)
    total = round(sum(by_kind.values()), 2)
    return {"vehicle_id": v["id"], "month": month, "scope": "own" if own_only else "all", "km": km, "by_kind": by_kind, "total": total, "currency": "EUR",
            "litres": round(litres, 2), "documents": docs,
            "litres_per_100km": round(litres / km * 100, 1) if km and litres else None,
            "cost_per_km": round(total / km, 2) if km and total and not own_only else None}
