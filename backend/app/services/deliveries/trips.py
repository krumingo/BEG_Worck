"""WP-05 — the driver's trip on ``deliveries`` (FLOW-012 §2.2/§3, Р186–Р188, Р192).

    take (✋) → load per article (Р187) → [invoice photo] → depart
    → unload per project ("предал на техника") → technician accepts (Р180)
    → 🏁 day close → report for review (Р188(5), WP-03 adapter)

A driver has at most one active trip (loading / on road). The trip document
keeps a copy of each carried line (request, line, leg, loaded quantity, the
dispatch movement) and one stop per project.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.services.deliveries import driver_day, requests as rq, warehouse_bridge
from app.services.deliveries.common import (
    KeyedOp, audit, check_files, err, in_tx, load_user, next_trip_number, now_iso, num, r4, user_name,
)
from app.services.deliveries.constants import (
    APPROVED, ARRIVED, CLOSED, DECIDER_ROLES, DRIVER_ROLE, EPS, IN_PROGRESS, LOAD, LOAD_DMG,
    LOAD_MISS, LOAD_OK, LOAD_PART, LOAD_STATUSES, LOAD_WRONG, MODE_TECH_SELF, PART, PICK, REST, ROAD, SOURCE_SUPPLIER,
    SOURCE_WAREHOUSE, TRIP_CANCELLED, TRIP_DONE, TRIP_KIND, TRIP_LOADING, TRIP_ON_ROAD,
)

ENTITY = "delivery_trip"
REST_REASON = {LOAD_DMG: "повредено при товарене", LOAD_WRONG: "грешен артикул",
               LOAD_MISS: "липсва при товарене", LOAD_PART: "натоварено частично",
               LOAD_OK: "натоварено частично"}


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _minutes_between(a: str, b: str) -> int:
    da = datetime.fromisoformat(a)
    db_ = datetime.fromisoformat(b)
    return max(int((db_ - da).total_seconds() // 60), 0)


def require_driver(user: Dict[str, Any]) -> None:
    if user.get("role") != DRIVER_ROLE:
        raise err(403, "DRIVER_ONLY", "Само шофьор")


async def get_trip(tenant, trip_id: str) -> Dict[str, Any]:
    trip = await tenant.deliveries.find_one({"id": trip_id, "kind": TRIP_KIND}, {"_id": 0})
    if not trip:
        raise err(404, "TRIP_NOT_FOUND", "Курсът не е намерен")
    return trip


def require_own(trip: Dict[str, Any], user: Dict[str, Any]) -> None:
    if trip.get("driver_user_id") != user["id"]:
        raise err(403, "NOT_YOUR_TRIP", "Това не е твоят курс")


async def save_trip(tenant, trip: Dict[str, Any], set_fields: Dict[str, Any],
                    session=None) -> Dict[str, Any]:
    rev = trip.get("revision") or 0
    upd = dict(set_fields, updated_at=now_iso())
    projects = []
    for ln in upd.get("lines", trip.get("lines")) or []:
        if ln["project_id"] not in projects:
            projects.append(ln["project_id"])
    upd["project_ids"] = projects
    upd["project_id"] = projects[0] if projects else None   # media_acl reads project_id
    res = await tenant.deliveries.update_one({"id": trip["id"], "revision": rev},
                                             {"$set": upd, "$inc": {"revision": 1}},
                                             **rq.tx(session))
    if getattr(res, "matched_count", 1) != 1:
        raise err(409, "TRIP_CHANGED", "Курсът беше променен междувременно — опитайте отново")
    out = dict(trip, **upd)
    out["revision"] = rev + 1
    return out


async def active_trip(tenant, driver_id: str) -> Optional[Dict[str, Any]]:
    return await tenant.deliveries.find_one(
        {"kind": TRIP_KIND, "driver_user_id": driver_id,
         "status": {"$in": [TRIP_LOADING, TRIP_ON_ROAD]}}, {"_id": 0})


def trip_line(trip: Dict[str, Any], request_id: str, line_id: str) -> Dict[str, Any]:
    for ln in trip.get("lines") or []:
        if ln["request_id"] == request_id and ln["line_id"] == line_id:
            return ln
    raise err(404, "TRIP_LINE_NOT_FOUND", "Артикулът не е в този курс")


def _replace_trip_line(trip, new_ln):
    return [new_ln if (ln["request_id"], ln["line_id"]) == (new_ln["request_id"],
                                                            new_ln["line_id"]) else ln
            for ln in trip.get("lines") or []]


# ═══════════════════════════════════════════════════════════════════ take / release
async def take(tenant, user, data: Dict[str, Any], op: KeyedOp) -> Dict[str, Any]:
    """✋ — take free lines (or the lines the owner assigned to me) into my trip;
    ``all: true`` takes the whole request (Р192(1))."""
    require_driver(user)
    req = await rq.get_request(tenant, data.get("request_id") or "")
    if not rq.is_wp05(req) or req.get("delivery_mode") == MODE_TECH_SELF:
        raise err(409, "NOT_FOR_DRIVERS", "Тази заявка не се кара от шофьор")
    wanted = set(data.get("line_ids") or [])
    take_all = bool(data.get("all"))
    if not wanted and not take_all:
        raise err(422, "LINES_REQUIRED", "Изберете артикули")
    trip = await active_trip(tenant, user["id"])
    if trip and trip["status"] != TRIP_LOADING:
        raise err(409, "TRIP_ON_ROAD", "Имаш курс на път — разтовари първо")
    # everything is checked before a trip is opened (BOT2-03)
    if req.get("status") not in (APPROVED, IN_PROGRESS, PART):
        raise err(409, "REQUEST_NOT_OPEN", "Заявката не е одобрена или вече е приключена")
    for lid in wanted:
        rq.find_line(req, lid)
    trip_id = trip["id"] if trip else op.derived_id("trip")
    taken, held, new_req_lines = [], 0, []
    for ln in req.get("lines") or []:
        ln = dict(ln)
        pick = take_all or ln["id"] in wanted
        mine = ln.get("assigned_driver_id") in (None, user["id"])
        free = ln.get("stage") in (PICK, LOAD) and not ln.get("delivery_id") and mine
        if pick and trip and ln.get("delivery_id") == trip_id:
            held += 1                                   # already in my trip
        elif pick and free:
            ln.update(stage=LOAD, assigned_driver_id=user["id"], delivery_id=trip_id)
            taken.append(ln)
        elif pick and not take_all:
            raise err(409, "LINE_TAKEN", "Артикулът вече е взет от друг", line_id=ln["id"])
        new_req_lines.append(ln)
    if not taken:
        if held:
            return {"trip": trip, "request": rq.present(req), "taken": 0}
        raise err(409, "LINE_TAKEN", "Няма свободни артикули в тази заявка")
    src = req.get("source") or {}
    tlines = list((trip or {}).get("lines") or [])
    for ln in taken:
        tlines.append({"request_id": req["id"], "request_number": req.get("request_number"),
                       "line_id": ln["id"], "leg": ln.get("leg") or 1,
                       "project_id": req["project_id"], "item_id": ln.get("item_id"),
                       "material_name": ln["material_name"], "unit": ln["unit"],
                       "bulky": ln.get("bulky"), "source": ln.get("source") or src,
                       "qty_planned": r4(ln.get("qty_open") or 0), "qty_loaded": None,
                       "load_status": None, "qty_bad": 0, "file_ids": [],
                       "dispatch_movement_id": None, "stage": LOAD})
    new_trip = None if trip else {
        "id": trip_id, "org_id": user["org_id"], "kind": TRIP_KIND,
        "trip_number": await next_trip_number(tenant), "driver_user_id": user["id"],
        "driver_name": user_name(user), "vehicle_unit_id": data.get("vehicle_unit_id"),
        "status": TRIP_LOADING, "lines": tlines, "stops": [], "invoice_file_ids": [],
        "work_date": _today(), "created_at": now_iso(), "created_by": user["id"],
        "revision": 1, "project_id": req["project_id"], "project_ids": [req["project_id"]]}

    async def write(session):
        saved = await rq.save(tenant, req, {"lines": new_req_lines}, session)
        if new_trip:
            await tenant.deliveries.insert_one(dict(new_trip), **rq.tx(session))
            return saved, new_trip
        return saved, await save_trip(tenant, trip, {"lines": tlines}, session)
    req, trip = await in_tx(tenant, write)
    if new_trip:
        await audit(tenant, user=user, action="delivery_trip.created", entity_type=ENTITY,
                    entity_id=trip["id"], project_id=None, op=op,
                    endpoint="POST /deliveries/take", diff={"trip_number": trip["trip_number"]},
                    text="Курс %s отворен от %s" % (trip["trip_number"], user_name(user)))
    names = ", ".join("%s %s %s" % (ln["material_name"], ln.get("qty_open"), ln["unit"])
                      for ln in taken)
    await audit(tenant, user=user, action="material_request.lines_taken",
                entity_type=rq.ENTITY, entity_id=req["id"], project_id=req["project_id"],
                op=op, endpoint="POST /deliveries/take", correlation_id=trip["id"],
                diff={"trip_id": trip["id"], "line_ids": [ln["id"] for ln in taken]},
                text="%s взе %s" % (user_name(user), names))
    return {"trip": trip, "request": rq.present(req), "taken": len(taken)}


async def _cancel_empty(tenant, trip, session=None) -> Dict[str, Any]:
    """BOT2-03: a trip without a single line is not a trip — it is closed as cancelled
    (never deleted), so it holds neither the next trip nor „Приключвам за днес"."""
    return await save_trip(tenant, trip, {"lines": [], "status": TRIP_CANCELLED,
                                          "cancelled_at": now_iso()}, session)


async def _audit_cancelled(tenant, user, trip, op, endpoint: str) -> None:
    await audit(tenant, user=user, action="delivery_trip.cancelled", entity_type=ENTITY,
                entity_id=trip["id"], project_id=None, op=op, endpoint=endpoint,
                diff={"trip_number": trip.get("trip_number")},
                text="Курс %s е празен — отменен" % trip.get("trip_number"))


async def release(tenant, user, trip_id: str, data: Dict[str, Any], op: KeyedOp) -> Dict:
    """↩ — give back a line I took and have not departed with (stays for another)."""
    trip = await get_trip(tenant, trip_id)
    require_own(trip, user)
    if trip["status"] != TRIP_LOADING:
        raise err(409, "TRIP_DEPARTED", "Курсът вече е тръгнал")
    tln = trip_line(trip, data.get("request_id") or "", data.get("line_id") or "")
    req = await rq.get_request(tenant, tln["request_id"])
    line = dict(rq.find_line(req, tln["line_id"]))
    left = [ln for ln in trip["lines"] if (ln["request_id"], ln["line_id"]) !=
            (tln["request_id"], tln["line_id"])]

    async def write(session):
        if line.get("delivery_id") == trip["id"]:
            line.update(stage=PICK, assigned_driver_id=None, delivery_id=None)
            await rq.save(tenant, req, {"lines": rq.replace_line(req, line)}, session)
        if left:
            return await save_trip(tenant, trip, {"lines": left}, session)
        return await _cancel_empty(tenant, trip, session)
    trip = await in_tx(tenant, write)
    await audit(tenant, user=user, action="material_request.line_released",
                entity_type=rq.ENTITY, entity_id=req["id"], project_id=req["project_id"],
                op=op, endpoint="POST /deliveries/{id}/release", correlation_id=trip["id"],
                diff={"trip_id": trip["id"], "line_id": line["id"]},
                text="%s остава за друг (%s)" % (line["material_name"], user_name(user)))
    if not left:
        await _audit_cancelled(tenant, user, trip, op, "POST /deliveries/{id}/release")
    return {"trip": trip}


# ═══════════════════════════════════════════════════════════════════ loading
def _load_values(tln: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    status = data.get("status")
    if status not in LOAD_STATUSES:
        raise err(422, "LOAD_STATUS_INVALID",
                  "Изберете: натоварено / липсва / повредено / грешен артикул")
    planned = r4(tln.get("qty_planned") or 0)
    file_ids = list(data.get("file_ids") or [])
    bad = 0.0
    if status == LOAD_MISS:
        loaded = 0.0
    elif status in (LOAD_DMG, LOAD_WRONG):
        bad = num(data.get("qty_bad", data.get("qty")), "qty_bad")
        loaded = num(data.get("qty_loaded", 0), "qty_loaded", allow_zero=True)
        if status == LOAD_DMG and not file_ids:
            raise err(422, "PHOTO_REQUIRED", "При повредено снимката е задължителна (Р187)")
    else:
        loaded = num(data.get("qty", data.get("qty_loaded", planned)), "qty")
    if loaded + bad > planned + EPS:
        raise err(422, "QTY_EXCEEDS_REQUESTED", "Повече от поисканото", planned=planned)
    if status == LOAD_OK and loaded + EPS < planned:
        status = LOAD_PART
    return {"load_status": status, "qty_loaded": r4(loaded), "qty_bad": r4(bad),
            "file_ids": file_ids}


async def load(tenant, user, trip_id: str, data: Dict[str, Any], op: KeyedOp) -> Dict:
    trip = await get_trip(tenant, trip_id)
    require_own(trip, user)
    if trip["status"] != TRIP_LOADING:
        raise err(409, "TRIP_DEPARTED", "Курсът вече е тръгнал")
    items = data.get("lines") if isinstance(data.get("lines"), list) else [data]
    tlines = list(trip["lines"])
    texts = []
    for it in items:
        tln = dict(trip_line(trip, it.get("request_id") or "", it.get("line_id") or ""))
        tln.update(_load_values(tln, it))
        tlines = [tln if (ln["request_id"], ln["line_id"]) == (tln["request_id"],
                                                               tln["line_id"]) else ln
                  for ln in tlines]
        texts.append("%s: %s %s (%s)" % (tln["material_name"], tln["qty_loaded"], tln["unit"],
                                         tln["load_status"]))
    await check_files(tenant, [f for it in items for f in it.get("file_ids") or []])
    trip = await save_trip(tenant, trip, {"lines": tlines})
    await audit(tenant, user=user, action="delivery_trip.loaded", entity_type=ENTITY,
                entity_id=trip["id"], project_id=trip.get("project_id"), op=op,
                endpoint="POST /deliveries/{id}/load", diff={"items": items},
                file_ids=[f for it in items for f in it.get("file_ids") or []],
                text="Товарене: " + "; ".join(texts))
    return {"trip": trip}


async def load_all(tenant, user, trip_id: str, op: KeyedOp) -> Dict:
    """"✓ Всичко качено": every unmarked line fully loaded (Р198)."""
    trip = await get_trip(tenant, trip_id)
    require_own(trip, user)
    if trip["status"] != TRIP_LOADING:
        raise err(409, "TRIP_DEPARTED", "Курсът вече е тръгнал")
    tlines = []
    for ln in trip["lines"]:
        ln = dict(ln)
        if ln.get("load_status") is None:
            ln.update(load_status=LOAD_OK, qty_loaded=r4(ln["qty_planned"]), qty_bad=0)
        tlines.append(ln)
    trip = await save_trip(tenant, trip, {"lines": tlines})
    await audit(tenant, user=user, action="delivery_trip.loaded", entity_type=ENTITY,
                entity_id=trip["id"], project_id=trip.get("project_id"), op=op,
                endpoint="POST /deliveries/{id}/load-all", diff={"all": True},
                text="Всичко качено")
    return {"trip": trip}


async def _attach_invoice(tenant, req_id: str, file_ids: List[str]) -> None:
    """Р188(3): the trip's invoice photo belongs to its supplier requests; the
    site receipt carries it to the office (Р128 „закачи цена от документ")."""
    req = await rq.get_request(tenant, req_id)
    merged = list(dict.fromkeys(list(req.get("invoice_file_ids") or []) + list(file_ids)))
    if merged != list(req.get("invoice_file_ids") or []):
        await rq.save(tenant, req, {"invoice_file_ids": merged})


async def invoice(tenant, user, trip_id: str, data: Dict[str, Any], op: KeyedOp) -> Dict:
    """Р188(3): the driver photographs the invoice / receipt at the supplier; it is
    tied to the requests of the trip. The document itself (OCR, lines, price) is
    the invoice module's (WP-07/WP-09) — here only the file ids."""
    trip = await get_trip(tenant, trip_id)
    require_own(trip, user)
    file_ids = [f for f in data.get("file_ids") or [] if isinstance(f, str) and f]
    if not file_ids:
        raise err(422, "FILE_REQUIRED", "Снимка на фактурата")
    await check_files(tenant, file_ids)
    merged = list(dict.fromkeys(list(trip.get("invoice_file_ids") or []) + file_ids))
    trip = await save_trip(tenant, trip, {"invoice_file_ids": merged})
    for req_id in sorted({ln["request_id"] for ln in trip["lines"]
                          if (ln.get("source") or {}).get("type") == SOURCE_SUPPLIER}):
        await _attach_invoice(tenant, req_id, merged)
    await audit(tenant, user=user, action="delivery_trip.invoice_photo", entity_type=ENTITY,
                entity_id=trip["id"], project_id=trip.get("project_id"), op=op,
                endpoint="POST /deliveries/{id}/invoice", file_ids=file_ids,
                diff={"file_ids": file_ids,
                      "request_ids": sorted({ln["request_id"] for ln in trip["lines"]})},
                text="Снимана фактура")
    return {"trip": trip}


# ═══════════════════════════════════════════════════════════════════ depart
def _from_supplier(tlines: List[Dict[str, Any]]) -> bool:
    return any((t.get("source") or {}).get("type") == SOURCE_SUPPLIER for t in tlines)


def _loaded_text(line, tln, loaded: float) -> str:
    planned = r4(tln.get("qty_planned") or 0)
    return "%s %s/%s %s%s" % (
        line["material_name"], loaded, planned, line["unit"],
        "" if planned - loaded <= EPS else " (%s)" % REST_REASON[tln["load_status"]])


def _departed_line(line: Dict[str, Any], tln: Dict[str, Any], trip_id: str, loaded: float,
                   now: str) -> Dict[str, Any]:
    """The request line after „тръгвам": what is missing is a rest, the damaged a claim."""
    line = dict(line)
    shortfall = r4(r4(tln.get("qty_planned") or 0) - loaded)
    if shortfall > EPS:
        line["rest"] = {"qty": shortfall, "decision": None, "leg": tln["leg"],
                        "reason": REST_REASON[tln["load_status"]], "at": now}
    if tln.get("qty_bad", 0) > EPS and tln["load_status"] == LOAD_DMG:
        claims = list(line.get("claims") or [])
        claims.append({"id": "%s-c%d" % (line["id"], len(claims) + 1),
                       "qty": tln["qty_bad"], "file_ids": tln.get("file_ids") or [],
                       "reason": "повредено при товарене", "decision": None,
                       "leg": tln["leg"], "delivery_id": trip_id, "at": now})
        line["claims"] = claims
    line.update(qty_loaded=loaded, load_status=tln["load_status"],
                qty_bad=tln.get("qty_bad") or 0, load_file_ids=tln.get("file_ids") or [],
                dispatch_movement_id=tln.get("dispatch_movement_id"))
    line["stage"] = ROAD if loaded > EPS else (REST if rq.open_rest(line) else CLOSED)
    return line


async def depart(tenant, user, trip_id: str, data: Dict[str, Any], op: KeyedOp,
                 request=None) -> Dict:
    """"🚚 Натоварено — тръгвам": shortfalls become rests, damaged become claims,
    loaded warehouse lines are dispatched (canonical, in transit)."""
    trip = await get_trip(tenant, trip_id)
    require_own(trip, user)
    if trip["status"] != TRIP_LOADING:
        if trip["status"] == TRIP_ON_ROAD and trip.get("departed_at"):
            return {"trip": trip}                       # retry of the same departure
        raise err(409, "TRIP_DEPARTED", "Курсът вече е тръгнал")
    if not trip.get("lines"):
        raise err(422, "TRIP_EMPTY", "Няма артикули в курса")
    unmarked = [ln["line_id"] for ln in trip["lines"] if ln.get("load_status") is None]
    if unmarked:
        raise err(409, "LINES_NOT_MARKED", "Отбележи всеки артикул преди тръгване",
                  line_ids=unmarked)
    from_supplier = any((ln.get("source") or {}).get("type") == SOURCE_SUPPLIER
                        and (ln.get("qty_loaded") or 0) > EPS for ln in trip["lines"])
    without_invoice = from_supplier and not trip.get("invoice_file_ids")
    if without_invoice and not data.get("without_invoice"):
        raise err(409, "INVOICE_PHOTO_MISSING",
                  "Няма снимка на фактурата — снимай или тръгни без нея (Крум ще види)")
    now = now_iso()
    by_request: Dict[str, List[Dict[str, Any]]] = {}
    for ln in trip["lines"]:
        by_request.setdefault(ln["request_id"], []).append(ln)
    reqs = {req_id: await rq.get_request(tenant, req_id) for req_id in by_request}

    async def body(run, session):
        """All dispatches, the requests and the trip — or nothing (BOT2-05): one line
        without stock keeps the whole trip in „товари се"."""
        tlines, texts = [], {}
        for req_id, tls in by_request.items():
            req, texts[req_id] = dict(reqs[req_id]), []
            for tln in tls:
                tln, line = dict(tln), dict(rq.find_line(req, tln["line_id"]))
                mine = line.get("delivery_id") == trip["id"]
                loaded = r4(tln.get("qty_loaded") or 0)
                if (mine and loaded > EPS and not tln.get("dispatch_movement_id")
                        and (tln.get("source") or {}).get("type") == SOURCE_WAREHOUSE):
                    tln["dispatch_movement_id"] = await warehouse_bridge.dispatch(
                        tenant, run, request_doc=req, line=dict(line, source=tln.get("source")),
                        qty=loaded, actor_id=user["id"], delivery_id=trip["id"],
                        leg=tln.get("leg") or 1)
                if mine and line.get("stage") == LOAD:
                    line = _departed_line(line, tln, trip["id"], loaded, now)
                    req["lines"] = rq.replace_line(req, line)
                    texts[req_id].append(_loaded_text(line, tln, loaded))
                tln["stage"] = ROAD if loaded > EPS else CLOSED
                tlines.append(tln)
            upd_req = {"lines": req["lines"]}
            if trip.get("invoice_file_ids") and _from_supplier(tls):
                # Р188(3): the invoice photo of the trip belongs to its supplier requests.
                upd_req["invoice_file_ids"] = list(dict.fromkeys(
                    list(req.get("invoice_file_ids") or []) + list(trip["invoice_file_ids"])))
            await rq.save(tenant, reqs[req_id], upd_req, session)
        stops = []
        for tln in tlines:
            if tln["stage"] == ROAD and tln["project_id"] not in [s["project_id"] for s in stops]:
                stops.append({"project_id": tln["project_id"], "unloaded_at": None,
                              "unloaded_by": None, "accepted_at": None, "accepted_by": None})
        upd = {"lines": tlines, "stops": stops, "departed_at": now,
               "work_date": _today(),          # the day it is driven, not taken (BOT2-06)
               "departed_without_invoice": bool(without_invoice),
               "status": TRIP_ON_ROAD if stops else TRIP_DONE}
        if not stops:
            upd.update(ended_at=now, minutes=0, allocation=[])
        return texts, await save_trip(tenant, trip, upd, session)

    texts, trip = await warehouse_bridge.atomic(tenant, list(reqs.values()), user["id"], body,
                                                request)
    for req_id, tls in by_request.items():
        if not texts[req_id]:
            continue
        project_id = reqs[req_id]["project_id"]
        src = tls[0].get("source") or {}
        src_txt = "склад" if src.get("type") == SOURCE_WAREHOUSE else \
            (src.get("supplier_name") or "доставчик")
        await audit(tenant, user=user, action="material_request.loaded",
                    entity_type=rq.ENTITY, entity_id=req_id, project_id=project_id,
                    op=op, endpoint="POST /deliveries/{id}/depart",
                    correlation_id=trip["id"], diff={"trip_id": trip["id"]},
                    text="Натоварено от %s (%s): %s" % (user_name(user), src_txt,
                                                        "; ".join(texts[req_id])))
        if without_invoice and _from_supplier(tls):
            await audit(tenant, user=user, action="material_request.no_invoice_photo",
                        entity_type=rq.ENTITY, entity_id=req_id, project_id=project_id, op=op,
                        endpoint="POST /deliveries/{id}/depart", correlation_id=trip["id"],
                        diff={"trip_id": trip["id"]},
                        text="⚠ Тръгнал без снимка на фактурата")
    stops = trip["stops"]
    await audit(tenant, user=user, action="delivery_trip.departed", entity_type=ENTITY,
                entity_id=trip["id"], project_id=trip.get("project_id"), op=op,
                endpoint="POST /deliveries/{id}/depart",
                diff={"stops": [s["project_id"] for s in stops],
                      "without_invoice": bool(without_invoice)},
                text="Натоварено — тръгвам")
    return {"trip": trip}


# ═══════════════════════════════════════════════════════════════════ unload
async def unload(tenant, user, trip_id: str, project_id: str, op: KeyedOp) -> Dict:
    """"✓ Разтоварих — предадох на техника": the lines wait for acceptance; the
    project's technicians are notified. After the last stop the trip time is
    split equally between its projects (Р188(5))."""
    trip = await get_trip(tenant, trip_id)
    require_own(trip, user)
    if trip["status"] != TRIP_ON_ROAD:
        raise err(409, "TRIP_NOT_ON_ROAD", "Курсът не е на път")
    stop = next((s for s in trip.get("stops") or [] if s["project_id"] == project_id), None)
    if not stop:
        raise err(404, "STOP_NOT_FOUND", "Този обект не е в курса")
    if stop.get("unloaded_at"):
        return {"trip": trip}
    now = now_iso()
    tlines = []
    by_request: Dict[str, List[str]] = {}
    for ln in trip["lines"]:
        ln = dict(ln)
        if ln["project_id"] == project_id and ln["stage"] == ROAD:
            ln["stage"] = ARRIVED
            by_request.setdefault(ln["request_id"], []).append(ln["line_id"])
        tlines.append(ln)
    for req_id, line_ids in by_request.items():
        req = await rq.get_request(tenant, req_id)
        new_lines = []
        names = []
        for ln in req["lines"]:
            ln = dict(ln)
            if ln["id"] in line_ids and ln.get("delivery_id") == trip["id"] \
                    and ln.get("stage") == ROAD:
                ln["stage"] = ARRIVED
                names.append("%s %s %s" % (ln["material_name"], ln.get("qty_loaded"), ln["unit"]))
            new_lines.append(ln)
        req = await rq.save(tenant, req, {"lines": new_lines})
        await audit(tenant, user=user, action="material_request.unloaded",
                    entity_type=rq.ENTITY, entity_id=req_id, project_id=project_id, op=op,
                    endpoint="POST /deliveries/{id}/stops/{project_id}/unload",
                    correlation_id=trip["id"], diff={"trip_id": trip["id"]},
                    text="Разтоварено на обекта от %s: %s — чака приемане от техника" % (
                        user_name(user), ", ".join(names)))
    stops = [dict(s, unloaded_at=now, unloaded_by=user["id"]) if s["project_id"] == project_id
             else s for s in trip["stops"]]
    upd: Dict[str, Any] = {"lines": tlines, "stops": stops}
    if all(s.get("unloaded_at") for s in stops):
        minutes = _minutes_between(trip["departed_at"], now)
        # a trip over midnight belongs to the day it ends: that day can still be closed
        upd.update(status=TRIP_DONE, ended_at=now, minutes=minutes, work_date=_today(),
                   allocation=driver_day.split_equally(minutes,
                                                       [s["project_id"] for s in stops]))
    trip = await save_trip(tenant, trip, upd)
    await audit(tenant, user=user, action="delivery_trip.unloaded", entity_type=ENTITY,
                entity_id=trip["id"], project_id=project_id, op=op,
                endpoint="POST /deliveries/{id}/stops/{project_id}/unload",
                diff={"project_id": project_id, "allocation": trip.get("allocation")},
                text="Разтоварих — предадох на техника")
    await _notify_technicians(tenant, trip, project_id)
    return {"trip": trip}


async def _notify_technicians(tenant, trip, project_id):
    from app.services.site_receipt_match import notify
    from app.tenancy import project_team
    try:
        member_ids = await project_team.project_member_ids(tenant, project_id)
        rows = await tenant.users.find({"id": {"$in": member_ids},
                                        "role": {"$in": ["Technician", "SiteManager"]}},
                                       {"_id": 0, "id": 1}).to_list(200)
        await notify(tenant, [r["id"] for r in rows], ntype="delivery_to_accept",
                     subject="%s:%s" % (trip["id"], project_id),
                     title="📥 Доставка за приемане",
                     message="Курс %s: разтоварено на обекта — приеми и преброй" %
                     trip.get("trip_number"),
                     data={"trip_id": trip["id"], "project_id": project_id,
                           "link": "/deliveries/%s" % trip["id"]})
    except Exception:                                  # noqa: BLE001 — push only
        import logging
        logging.getLogger("wp05").exception("delivery notification failed")


# ═══════════════════════════════════════════════════════════════════ accept
async def accept_stop(tenant, user, trip_id: str, project_id: str, data: Dict[str, Any],
                      op: KeyedOp, request=None) -> Dict:
    """"✓ Приех" — the technician counts on the site (Р180, Р186)."""
    trip = await get_trip(tenant, trip_id)
    await rq.require_acceptor(tenant, user, project_id, trip)
    stop = next((s for s in trip.get("stops") or [] if s["project_id"] == project_id), None)
    if not stop:
        raise err(404, "STOP_NOT_FOUND", "Този обект не е в курса")
    if not stop.get("unloaded_at"):
        raise err(409, "STOP_NOT_UNLOADED", "Шофьорът още не е разтоварил тук")
    items = data.get("lines") or []
    note = (data.get("note") or "").strip() or None
    file_ids = [f for f in data.get("file_ids") or [] if isinstance(f, str) and f]
    await check_files(tenant, file_ids)
    by_request: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        tln = trip_line(trip, it.get("request_id") or "", it.get("line_id") or "")
        if tln["project_id"] != project_id:
            raise err(409, "LINE_NOT_IN_STOP", "Артикулът не е за този обект")
        by_request.setdefault(tln["request_id"], []).append(
            {"line_id": tln["line_id"], "qty": it.get("qty")})
    if not by_request:
        raise err(422, "LINES_REQUIRED", "Няма редове за приемане")
    # every request is checked first — a refusal of any line writes nothing (BOT2-04)
    reqs = {req_id: await rq.get_request(tenant, req_id) for req_id in by_request}
    counted = {req_id: rq.check_acceptance(reqs[req_id], its, trip["id"])
               for req_id, its in by_request.items()}

    async def body(run, session):
        done = {}
        for req_id, req in reqs.items():
            if counted[req_id]:
                done[req_id] = await rq.write_acceptance(
                    tenant, user, req, counted[req_id], run=run, session=session,
                    delivery_id=trip["id"], note=note, file_ids=file_ids)
        after = {req_id: done[req_id]["request"] if req_id in done else req
                 for req_id, req in reqs.items()}
        tlines = []
        for tln in trip["lines"]:
            tln = dict(tln)
            if tln["line_id"] in [i["line_id"] for i in by_request.get(tln["request_id"], [])]:
                ln = rq.find_line(after[tln["request_id"]], tln["line_id"])
                acc = next((a for a in ln.get("acceptances") or []
                            if a.get("leg") == tln["leg"]), None)
                if acc:
                    tln.update(stage="accepted", qty_accepted=acc["qty"],
                               acceptance_movement_id=acc.get("movement_id"))
            tlines.append(tln)
        left = [t for t in tlines if t["project_id"] == project_id and t["stage"] == ARRIVED]
        stops = [dict(s, accepted_at=now_iso(), accepted_by=user["id"], note=note,
                      file_ids=file_ids)
                 if s["project_id"] == project_id and not left else s for s in trip["stops"]]
        return done, await save_trip(tenant, trip, {"lines": tlines, "stops": stops}, session)

    done, trip = await warehouse_bridge.atomic(tenant, list(reqs.values()), user["id"], body,
                                               request)
    for req_id, res in done.items():
        await rq.after_acceptance(tenant, user, res, by_request[req_id], op=op,
                                  delivery_id=trip["id"], note=note, file_ids=file_ids,
                                  endpoint="POST /deliveries/{id}/stops/{project_id}/accept")
    await audit(tenant, user=user, action="delivery_trip.accepted", entity_type=ENTITY,
                entity_id=trip["id"], project_id=project_id, op=op, file_ids=file_ids,
                endpoint="POST /deliveries/{id}/stops/{project_id}/accept",
                diff={"project_id": project_id, "items": items, "note": note},
                text="Прието на обекта от %s" % user_name(user))
    return {"trip": trip}


# ═══════════════════════════════════════════════════════════════════ day close
async def day_close(tenant, user, data: Dict[str, Any], op: KeyedOp) -> Dict:
    """"🏁 Приключвам за днес" (Р188(5), Р189): refused while a trip is unfinished;
    the day's trips go to WP-03's ``create_driver_day_report``. A trip after the close is
    closed by pressing it again (BOT2-07)."""
    require_driver(user)
    date = data.get("date") or _today()
    if date != _today():
        raise err(422, "DAY_CLOSE_TODAY_ONLY", "Денят се приключва само за днес")
    trip = await active_trip(tenant, user["id"])
    if trip and trip["status"] == TRIP_LOADING and not trip.get("lines"):   # left from before
        trip = await _cancel_empty(tenant, trip)
        await _audit_cancelled(tenant, user, trip, op, "POST /deliveries/day-close")
        trip = await active_trip(tenant, user["id"])
    if trip:
        raise err(409, "TRIP_UNFINISHED", "Имаш незавършен курс — разтовари първо")
    trips = await tenant.deliveries.find(
        {"kind": TRIP_KIND, "driver_user_id": user["id"], "status": TRIP_DONE,
         "work_date": date}, {"_id": 0}).sort("departed_at", 1).to_list(200)
    closed = [t for t in trips if t.get("day_closed_at")]
    if closed and len(closed) == len(trips):
        return {"date": date, "report": closed[0].get("day_report"), "trips": len(trips),
                "replay": True}
    driver = await load_user(tenant, user["id"]) or user
    report = await driver_day.close_day(
        tenant, driver, date, [t for t in trips if not t.get("day_closed_at")], closed,
        over_8_confirmed=bool(data.get("over_8_confirmed")),
        idempotency_key=op.ref(), actor=user, pause_reason=data.get("pause_reason"))
    now = now_iso()
    for t in trips:         # every trip shows the report of the whole day
        await save_trip(tenant, t, {"day_closed_at": t.get("day_closed_at") or now,
                                    "day_report": report})
    await audit(tenant, user=user, action="delivery_trip.day_closed", entity_type="driver_day",
                entity_id="%s:%s" % (user["id"], date), project_id=None, op=op,
                endpoint="POST /deliveries/day-close",
                diff={"date": date, "trips": [t["id"] for t in trips],
                      "split": report.get("split"), "total_hours": report.get("total_hours"),
                      "impl": report.get("impl")},
                text="🏁 Денят е приключен: %s ч" % report.get("total_hours"))
    return {"date": date, "report": report, "trips": len(trips), "replay": False}


# ═══════════════════════════════════════════════════════════════════ reads
async def pool(tenant, user) -> List[Dict[str, Any]]:
    """Р192(1): requests with free lines, or lines I hold / was assigned."""
    rows = await tenant.material_requests.find(
        {"flow": "wp05", "status": {"$in": ["approved", "in_progress", "part"]},
         "delivery_mode": {"$ne": MODE_TECH_SELF}}, {"_id": 0}).sort(
        "approved_at", 1).to_list(500)
    out = []
    for r in rows:
        free = [ln for ln in r.get("lines") or [] if ln.get("stage") in (PICK, LOAD)
                and not ln.get("delivery_id")
                and ln.get("assigned_driver_id") in (None, user["id"])]
        mine = [ln for ln in r.get("lines") or [] if ln.get("assigned_driver_id") == user["id"]
                and ln.get("stage") == LOAD]
        if free or mine:
            p = await tenant.projects.get(r["project_id"], {"_id": 0, "name": 1, "code": 1})
            out.append(dict(rq.present(r), project_name=(p or {}).get("name"),
                            project_code=(p or {}).get("code"), free_lines=len(free)))
    return out


async def to_accept(tenant, user) -> List[Dict[str, Any]]:
    """Р190 "Доставки (брой за приемане)": unloaded stops on my projects."""
    from app.tenancy import project_team
    flt: Dict[str, Any] = {"kind": TRIP_KIND, "lines.stage": ARRIVED}
    if user.get("role") not in DECIDER_ROLES:
        ids = await project_team.assigned_project_ids(tenant, user["id"])
        flt["project_ids"] = {"$in": ids}
    rows = await tenant.deliveries.find(flt, {"_id": 0}).sort("departed_at", -1).to_list(200)
    out = []
    for t in rows:
        for s in t.get("stops") or []:
            lines = [ln for ln in t["lines"] if ln["project_id"] == s["project_id"]
                     and ln["stage"] == ARRIVED]
            if s.get("unloaded_at") and lines and (
                    user.get("role") in DECIDER_ROLES or s["project_id"] in flt.get(
                        "project_ids", {}).get("$in", [])):
                out.append({"trip_id": t["id"], "trip_number": t.get("trip_number"),
                            "driver_name": t.get("driver_name"),
                            "project_id": s["project_id"], "unloaded_at": s["unloaded_at"],
                            "lines": lines})
    # technician brings it himself (no trip)
    rq_flt: Dict[str, Any] = {"flow": "wp05", "delivery_mode": MODE_TECH_SELF,
                              "lines.stage": ARRIVED}
    if user.get("role") not in DECIDER_ROLES:
        rq_flt["project_id"] = {"$in": flt["project_ids"]["$in"]}
    for r in await tenant.material_requests.find(rq_flt, {"_id": 0}).to_list(200):
        out.append({"trip_id": None, "request_id": r["id"],
                    "request_number": r.get("request_number"), "project_id": r["project_id"],
                    "lines": [ln for ln in r["lines"] if ln.get("stage") == ARRIVED]})
    return out
