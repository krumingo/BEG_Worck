"""WP-05 — the material request life cycle (FLOW-020, Р181, Р186, Р188, Р180).

Every write is read → change → compare-and-set on ``revision`` (one document,
no lost update); a concurrent change answers 409 ``REQUEST_CHANGED`` and the
same Idempotency-Key may be repeated.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional

from app.services.deliveries import warehouse_bridge
from app.services.deliveries.common import (
    KeyedOp, audit, check_files, err, now_iso, num, r4, user_name,
)
from app.services.deliveries.constants import (
    ACCEPTOR_ROLES, APPROVED, ARRIVED, CANCELLED, CLAIM_DECISIONS, CLOSED, CREATOR_ROLES,
    DECIDER_ROLES, DELIVERY_MODES, DONE, DRAFT, DRIVER_ROLE, EPS, IN_PROGRESS, LEGACY_WAIT,
    LOAD, MODE_DRIVER, MODE_POOL, MODE_TECH_SELF, NEEDED_WHEN, PART, PICK, RECV, REJECTED,
    REST, REST_DECISIONS, REST_DROP, REST_OTHER, ROAD, SOURCE_SUPPLIER, SOURCE_WAREHOUSE,
    SOURCES, WAIT,
)

ENTITY = "material_request"
IN_FLIGHT = (PICK, LOAD, ROAD, ARRIVED)


# ═══════════════════════════════════════════════════════════════════ reads
def open_rest(line: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rest = line.get("rest")
    return rest if rest and rest.get("decision") is None and rest.get("qty", 0) > EPS else None


def open_claims(line: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [c for c in line.get("claims") or [] if c.get("decision") is None]


def is_wp05(req: Dict[str, Any]) -> bool:
    return req.get("flow") == "wp05"


def derive_status(req: Dict[str, Any]) -> str:
    """The request status from its lines (Р180: delivered only by acceptance)."""
    status = req.get("status")
    if status in (DRAFT, WAIT, REJECTED, CANCELLED, LEGACY_WAIT) or not is_wp05(req):
        return status
    lines = req.get("lines") or []
    if not lines:
        return status
    undecided = any(open_rest(ln) or open_claims(ln) for ln in lines)
    in_flight = [ln for ln in lines if ln.get("stage") in IN_FLIGHT]
    moved = any(ln.get("stage") in (ROAD, ARRIVED) or ln.get("acceptances") for ln in lines)
    if not in_flight and not undecided:
        return DONE
    if not in_flight:
        return PART
    return IN_PROGRESS if moved else APPROVED


def summary(req: Dict[str, Any]) -> Dict[str, Any]:
    """Counters the request card shows (Р186: warnings, the 5-step bar)."""
    lines = req.get("lines") or []
    return {
        "lines": len(lines),
        "untaken": sum(1 for ln in lines if ln.get("stage") == PICK
                       and not ln.get("assigned_driver_id")),
        "open_rests": sum(1 for ln in lines if open_rest(ln)),
        "open_claims": sum(len(open_claims(ln)) for ln in lines),
        "qty_requested": r4(sum(ln.get("qty_requested") or 0 for ln in lines)),
        "qty_fulfilled": r4(sum(ln.get("qty_fulfilled") or 0 for ln in lines)),
    }


def present(req: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in req.items() if k != "_id"}
    if is_wp05(req):
        out["summary"] = summary(req)
    return out


async def get_request(tenant, req_id: str) -> Dict[str, Any]:
    req = await tenant.material_requests.find_one({"id": req_id}, {"_id": 0})
    if not req:
        raise err(404, "REQUEST_NOT_FOUND", "Заявката не е намерена")
    return req


def tx(session) -> Dict[str, Any]:
    return {} if session is None else {"session": session}


async def save(tenant, req: Dict[str, Any], set_fields: Dict[str, Any],
               session=None) -> Dict[str, Any]:
    """Compare-and-set on ``revision``; recomputes the status."""
    rev = req.get("revision") or 0
    new = dict(req, **set_fields)
    status = derive_status(new)
    now = now_iso()
    upd = dict(set_fields, status=status, updated_at=now)
    if status != req.get("status"):
        upd["status_changed_at"] = now
    flt = {"id": req["id"], "revision": rev} if rev else {
        "id": req["id"], "revision": {"$exists": False}}
    res = await tenant.material_requests.update_one(
        flt, {"$set": upd, "$inc": {"revision": 1}}, **tx(session))
    if getattr(res, "matched_count", 1) != 1:
        raise err(409, "REQUEST_CHANGED",
                  "Заявката беше променена междувременно — опитайте отново")
    new.update(upd)
    new["revision"] = rev + 1
    return new


# ═══════════════════════════════════════════════════════════════════ rights
#: Before WP-05 a SiteManager could order for ANY project of the tenant (main,
#: and the ST-01 staging scenarios rely on it). Kept for creating a request so
#: no rule changes silently; Technician / Worker order only for their projects.
LEGACY_ANY_PROJECT_CREATORS = ("SiteManager",)


async def require_member(tenant, user: Dict[str, Any], project_id: str, *,
                         for_create: bool = False) -> None:
    if user.get("role") in DECIDER_ROLES or (
            for_create and user.get("role") in LEGACY_ANY_PROJECT_CREATORS):
        if not await tenant.projects.get(project_id, {"_id": 0, "id": 1}):
            raise err(404, "PROJECT_NOT_FOUND", "Обектът не е намерен")
        return
    from app.tenancy import project_team
    if not await project_team.is_member(tenant, user["id"], project_id):
        raise err(403, "NOT_PROJECT_MEMBER", "Нямате достъп до този обект")


def require_decider(user: Dict[str, Any]) -> None:
    if user.get("role") not in DECIDER_ROLES:
        raise err(403, "DECIDER_ONLY", "Само Собственик/Администратор решава")


# ═══════════════════════════════════════════════════════════════════ create
async def item_of(tenant, item_id: str) -> Optional[Dict[str, Any]]:
    """A confirmed Master item of the tenant (FLOW-032; canonical strict identity)."""
    return await tenant._db["md_item"].find_one(                      # noqa: SLF001
        {"tenant_id": tenant.org_id, "id": item_id},
        ITEM_FIELDS)


ITEM_FIELDS = {"_id": 0, "id": 1, "display_name": 1, "name": 1, "name_bg": 1,
               "canonical_unit": 1, "unit": 1}
ITEM_SCAN = 2000                       # rows ranked in memory for one search


def _item_name(item: Dict[str, Any]) -> str:
    """``display_name`` is the Master Data field (FLOW-032); the others are older rows."""
    return item.get("display_name") or item.get("name_bg") or item.get("name") or item["id"]


async def search_items(tenant, user: Dict[str, Any], q: str = "", limit: int = 20) -> Dict:
    """The confirmed articles of the nomenclature, for the choice at approval (Р186,
    FLOW-032): only the roles that approve. ``q`` is the free text of the field line —
    an article is found by any of its words, the ones sharing more words come first.
    Merged / archived articles are not offered."""
    require_decider(user)
    from app.master_data.normalize import normalize_name
    wanted = normalize_name(q)
    words = [w for w in re.split(r"[^0-9a-zа-я]+", wanted) if len(w) > 1]
    if wanted and not words:
        return {"items": [], "more": False}
    any_word = [{f: {"$regex": re.escape(w), "$options": "i"}} for w in words
                for f in ("display_name", "name_bg", "name", "aliases.value")]
    rows = await tenant._db["md_item"].find(                          # noqa: SLF001
        {"tenant_id": tenant.org_id, "status": {"$in": [None, "active"]},
         "$or": any_word or [{}]}, dict(ITEM_FIELDS, aliases=1)).to_list(ITEM_SCAN)

    def rank(row):
        name = normalize_name(_item_name(row))
        text = " ".join([name] + [normalize_name(a.get("value")) for a in
                                  row.get("aliases") or [] if isinstance(a, dict)])
        return (name != wanted, -sum(1 for w in words if w in text), name)
    rows.sort(key=rank)
    limit = max(1, min(int(limit), 50))
    return {"items": [{"id": r["id"], "name": _item_name(r),
                       "unit": r.get("canonical_unit") or r.get("unit") or "",
                       "exact": bool(wanted) and normalize_name(_item_name(r)) == wanted}
                      for r in rows[:limit]], "more": len(rows) > limit}


async def build_lines(tenant, raw_lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not raw_lines:
        raise err(422, "LINES_REQUIRED", "Заявката трябва да има поне един артикул")
    out = []
    for i, ln in enumerate(raw_lines):
        qty = num(ln.get("qty_requested", ln.get("qty")), "qty_requested")
        item_id = (ln.get("item_id") or "").strip() or None
        name = (ln.get("material_name") or "").strip()
        unit = (ln.get("unit") or "бр").strip()
        if item_id:
            item = await item_of(tenant, item_id)
            if not item:
                raise err(422, "ITEM_NOT_FOUND", "Артикулът не е в номенклатурата",
                          item_id=item_id)
            name = name or _item_name(item)
            unit = item.get("canonical_unit") or item.get("unit") or unit
        if not name:
            raise err(422, "LINE_NAME_REQUIRED", "Артикулът трябва да има име", line=i)
        out.append({
            "id": str(uuid.uuid4()), "material_name": name[:80], "item_id": item_id,
            "category": ln.get("category"), "qty_requested": qty, "qty_fulfilled": 0,
            "qty_dropped": 0, "unit": unit, "unit_requested": (ln.get("unit") or unit),
            "bulky": bool(ln.get("bulky")), "dimension_spec": ln.get("dimension_spec"),
            "notes": ln.get("notes"), "linked_offer_line_id": ln.get("linked_offer_line_id"),
            "sort_order": i, "leg": 0, "stage": None, "acceptances": [], "claims": [],
        })
    return out


async def precheck_create(tenant, user: Dict[str, Any], data: Dict[str, Any]) -> None:
    """The refusals that need no key: role, project, membership (403/404/422
    come before 428 IDEMPOTENCY_KEY_REQUIRED)."""
    if user.get("role") not in CREATOR_ROLES:
        raise err(403, "CREATE_FORBIDDEN", "Нямате право да пускате заявки")
    if not data.get("project_id"):
        raise err(422, "PROJECT_REQUIRED", "Изберете обект")
    await require_member(tenant, user, data["project_id"], for_create=True)


async def create_request(tenant, user: Dict[str, Any], data: Dict[str, Any],
                         op: KeyedOp, request_number: str) -> Dict[str, Any]:
    """Р181: number + status "wait" at once (never a draft from the phone).
    An office user may still save a draft with ``draft: true``."""
    if user.get("role") not in CREATOR_ROLES:
        raise err(403, "CREATE_FORBIDDEN", "Нямате право да пускате заявки")
    project_id = data.get("project_id")
    if not project_id:
        raise err(422, "PROJECT_REQUIRED", "Изберете обект")
    await require_member(tenant, user, project_id, for_create=True)
    from app.services.project_guards import check_project_writable
    await check_project_writable(project_id, user["org_id"], "заявки за материали")
    needed_when = data.get("needed_when")
    if needed_when is not None and needed_when not in NEEDED_WHEN:
        raise err(422, "NEEDED_WHEN_INVALID", "За кога: днес / утре / тази седмица")
    draft = bool(data.get("draft")) and user.get("role") in DECIDER_ROLES + ("SiteManager",)
    lines = await build_lines(tenant, data.get("lines") or [])
    now = now_iso()
    req = {
        "id": op.derived_id("request"), "org_id": user["org_id"], "project_id": project_id,
        "flow": "wp05", "request_number": request_number,
        "status": DRAFT if draft else WAIT,
        "source_channel": data.get("source_channel") or "web",
        "needed_when": needed_when or "today", "needed_date": data.get("needed_date"),
        "stage_name": data.get("stage_name"), "notes": data.get("notes"),
        "source_offer_id": data.get("source_offer_id"),
        "source_offer_type": data.get("source_offer_type"),
        "lines": lines, "created_at": now, "updated_at": now, "status_changed_at": now,
        "created_by": user["id"], "requested_by": user["id"],
        "requested_by_name": user_name(user), "revision": 1,
        "idempotency_ref": op.ref(),
    }
    await tenant.material_requests.insert_one(dict(req))
    await audit(tenant, user=user, action="material_request.created", entity_type=ENTITY,
                entity_id=req["id"], project_id=project_id, op=op,
                endpoint="POST /material-requests",
                diff={"request_number": request_number, "status": req["status"],
                      "lines": [{"name": ln["material_name"], "qty": ln["qty_requested"],
                                 "unit": ln["unit"]} for ln in lines]},
                text="Създадена от %s" % user_name(user))
    return present(req)


async def submit_request(tenant, user, req_id: str, op: KeyedOp) -> Dict[str, Any]:
    req = await get_request(tenant, req_id)
    if req.get("status") != DRAFT:
        raise err(409, "NOT_DRAFT", "Само чернова може да се изпрати")
    if req.get("created_by") != user["id"] and user.get("role") not in DECIDER_ROLES:
        raise err(403, "NOT_AUTHOR", "Само авторът изпраща черновата")
    req = await save(tenant, dict(req, flow="wp05"), {"status": WAIT, "flow": "wp05",
                                                      "submitted_at": now_iso()})
    await audit(tenant, user=user, action="material_request.submitted", entity_type=ENTITY,
                entity_id=req_id, project_id=req["project_id"], op=op,
                endpoint="POST /material-requests/{id}/submit", diff={"status": WAIT},
                text="Изпратена от %s" % user_name(user))
    return present(req)


EDITABLE = ("stage_name", "needed_date", "needed_when", "notes", "lines")


async def update_request(tenant, user, req_id: str, data: Dict[str, Any],
                         op: KeyedOp) -> Dict[str, Any]:
    """PUT no longer changes the status (FLOW-020: approve / reject have their own
    endpoints and rights); only the author or Owner/Admin, only before approval."""
    req = await get_request(tenant, req_id)
    if "status" in data and data.get("status") not in (None, req.get("status")):
        raise err(422, "STATUS_NOT_EDITABLE",
                  "Статусът се сменя само с одобрение / отказ / приемане")
    if req.get("status") not in (DRAFT, WAIT, LEGACY_WAIT):
        raise err(409, "REQUEST_LOCKED", "Одобрена заявка не се редактира")
    if req.get("created_by") != user["id"] and user.get("role") not in DECIDER_ROLES:
        raise err(403, "NOT_AUTHOR", "Само авторът или офисът редактира заявката")
    upd = {k: v for k, v in data.items() if k in EDITABLE and v is not None}
    if "needed_when" in upd and upd["needed_when"] not in NEEDED_WHEN:
        raise err(422, "NEEDED_WHEN_INVALID", "За кога: днес / утре / тази седмица")
    if "lines" in upd:
        upd["lines"] = await build_lines(tenant, upd["lines"])
    req = await save(tenant, req, upd)
    await audit(tenant, user=user, action="material_request.updated", entity_type=ENTITY,
                entity_id=req_id, project_id=req["project_id"], op=op,
                endpoint="PUT /material-requests/{id}", diff={"fields": sorted(upd)},
                text="Редактирана от %s" % user_name(user))
    return present(req)


# ═══════════════════════════════════════════════════════════════════ decide
async def _source(tenant, raw: Dict[str, Any]) -> Dict[str, Any]:
    stype = (raw or {}).get("type")
    if stype not in SOURCES:
        raise err(422, "SOURCE_REQUIRED", "Откъде: склад или доставчик")
    if stype == SOURCE_WAREHOUSE:
        wid = raw.get("warehouse_id")
        wh = await tenant.warehouses.find_one({"id": wid}, {"_id": 0, "id": 1, "type": 1,
                                                            "name": 1}) if wid else None
        if not wh:
            raise err(422, "WAREHOUSE_NOT_FOUND", "Складът не е намерен")
        lt = "central_warehouse" if wh.get("type") in (None, "main", "central",
                                                       "central_warehouse") \
            else "small_warehouse"
        return {"type": stype, "warehouse_id": wid, "location_type": lt,
                "name": wh.get("name")}
    sid = raw.get("supplier_id")
    name = (raw.get("supplier_name") or "").strip()
    if sid:
        cp = await tenant.counterparties.find_one({"id": sid}, {"_id": 0, "id": 1, "name": 1})
        if not cp:
            raise err(422, "SUPPLIER_NOT_FOUND", "Доставчикът не е намерен")
        name = name or cp.get("name") or ""
    if not sid and not name:
        raise err(422, "SUPPLIER_REQUIRED", "Изберете доставчик")
    return {"type": stype, "supplier_id": sid, "supplier_name": name}


async def approve_request(tenant, user, req_id: str, data: Dict[str, Any],
                          op: KeyedOp) -> Dict[str, Any]:
    """Р186: Owner/Admin approves, chooses where from and who brings it. Every line
    must name a confirmed Master item (``item_id``) — the canonical warehouse never
    takes free text (FLOW-032); ``data.items`` maps line_id → item_id for the lines
    the field sent as text."""
    require_decider(user)
    req = await get_request(tenant, req_id)
    if req.get("status") not in (WAIT, LEGACY_WAIT):
        raise err(409, "NOT_WAITING", "Само чакаща заявка се одобрява")
    source = await _source(tenant, data.get("source") or {})
    mode = data.get("delivery_mode") or MODE_POOL
    if mode not in DELIVERY_MODES:
        raise err(422, "DELIVERY_MODE_INVALID", "Кой докарва: шофьорите / шофьор / техникът")
    driver_id = data.get("driver_id")
    if mode == MODE_DRIVER:
        driver = await tenant.users.find_one({"id": driver_id or "", "role": DRIVER_ROLE},
                                             {"_id": 0, "id": 1})
        if not driver:
            raise err(422, "DRIVER_NOT_FOUND", "Изберете шофьор")
    mapping = data.get("items") or {}
    lines = []
    missing = []
    for ln in req.get("lines") or []:
        ln = dict(ln)
        item_id = mapping.get(ln["id"]) or ln.get("item_id")
        item = await item_of(tenant, item_id) if item_id else None
        if not item:
            missing.append(ln["id"])
            continue
        ln["item_id"] = item_id
        ln["unit"] = item.get("canonical_unit") or item.get("unit") or ln.get("unit")
        ln.update(leg=1, qty_open=r4(ln["qty_requested"]), qty_loaded=None, load_status=None,
                  qty_bad=0, load_file_ids=[], delivery_id=None, dispatch_movement_id=None,
                  acceptances=ln.get("acceptances") or [], claims=ln.get("claims") or [],
                  qty_fulfilled=ln.get("qty_fulfilled") or 0,
                  qty_dropped=ln.get("qty_dropped") or 0)
        if mode == MODE_POOL:
            ln.update(stage=PICK, assigned_driver_id=None)
        elif mode == MODE_DRIVER:
            ln.update(stage=LOAD, assigned_driver_id=driver_id)
        else:   # technician brings it himself → straight to acceptance (mockup §4.6)
            ln.update(stage=ARRIVED, assigned_driver_id=None, qty_loaded=ln["qty_open"],
                      load_status="ok")
        lines.append(ln)
    if missing:
        raise err(422, "ITEM_ID_REQUIRED",
                  "Всеки артикул трябва да е от номенклатурата (item_id) преди одобрение",
                  line_ids=missing)
    req = await save(tenant, dict(req, flow="wp05"), {
        "flow": "wp05", "status": APPROVED, "lines": lines, "source": source,
        "delivery_mode": mode, "assigned_driver_id": driver_id if mode == MODE_DRIVER else None,
        "approved_by": user["id"], "approved_at": now_iso()})
    src_txt = "от склада" if source["type"] == SOURCE_WAREHOUSE else \
        "поръчка от %s" % (source.get("supplier_name") or "доставчик")
    who = {MODE_POOL: "шофьорите си разпределят", MODE_DRIVER: "шофьор",
           MODE_TECH_SELF: "техникът сам"}[mode]
    await audit(tenant, user=user, action="material_request.approved", entity_type=ENTITY,
                entity_id=req_id, project_id=req["project_id"], op=op,
                endpoint="POST /material-requests/{id}/approve",
                diff={"source": source, "delivery_mode": mode, "driver_id": driver_id,
                      "items": mapping},
                text="Одобрена от %s → %s, %s" % (user_name(user), src_txt, who))
    return present(req)


async def reject_request(tenant, user, req_id: str, data: Dict[str, Any],
                         op: KeyedOp) -> Dict[str, Any]:
    require_decider(user)
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise err(422, "REASON_REQUIRED", "Напишете причина за отказа")
    req = await get_request(tenant, req_id)
    if req.get("status") not in (WAIT, LEGACY_WAIT):
        raise err(409, "NOT_WAITING", "Само чакаща заявка се отказва")
    req = await save(tenant, req, {"status": REJECTED, "rejected_by": user["id"],
                                   "rejected_at": now_iso(), "rejected_reason": reason})
    await audit(tenant, user=user, action="material_request.rejected", entity_type=ENTITY,
                entity_id=req_id, project_id=req["project_id"], op=op, reason=reason,
                endpoint="POST /material-requests/{id}/reject", diff={"status": REJECTED},
                text="Отказана от %s: %s" % (user_name(user), reason))
    from app.services import decision_notice                      # RC90 fix-14 (FLOW-034)
    await decision_notice.refused(tenant, user, kind="material_request", record_id=req_id, reason=reason,
                                  at=req.get("rejected_at"), about=req.get("request_number"),
                                  people=[req.get("requested_by"), req.get("created_by")])
    return present(req)


def find_line(req: Dict[str, Any], line_id: str) -> Dict[str, Any]:
    for ln in req.get("lines") or []:
        if ln.get("id") == line_id:
            return ln
    raise err(404, "LINE_NOT_FOUND", "Редът не е намерен")


def replace_line(req: Dict[str, Any], line: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [line if ln.get("id") == line["id"] else ln for ln in req.get("lines") or []]


async def assign_line(tenant, user, req_id: str, line_id: str, data: Dict[str, Any],
                      op: KeyedOp) -> Dict[str, Any]:
    """Р188(4): an untaken line is assigned to a driver by the owner."""
    require_decider(user)
    req = await get_request(tenant, req_id)
    line = dict(find_line(req, line_id))
    if line.get("stage") not in (PICK, LOAD) or line.get("delivery_id"):
        raise err(409, "LINE_NOT_FREE", "Редът вече е в курс")
    driver = await tenant.users.find_one({"id": data.get("driver_id") or "",
                                          "role": DRIVER_ROLE}, {"_id": 0, "id": 1,
                                                                  "first_name": 1,
                                                                  "last_name": 1})
    if not driver:
        raise err(422, "DRIVER_NOT_FOUND", "Изберете шофьор")
    line.update(stage=LOAD, assigned_driver_id=driver["id"])
    req = await save(tenant, req, {"lines": replace_line(req, line)})
    await audit(tenant, user=user, action="material_request.line_assigned", entity_type=ENTITY,
                entity_id=req_id, project_id=req["project_id"], op=op,
                endpoint="POST /material-requests/{id}/lines/{line_id}/assign",
                diff={"line_id": line_id, "driver_id": driver["id"]},
                text="%s → възложено на %s" % (line["material_name"], user_name(driver)))
    return present(req)


async def decide_rest(tenant, user, req_id: str, line_id: str, data: Dict[str, Any],
                      op: KeyedOp) -> Dict[str, Any]:
    """Р188(1): only the owner decides a rest — next trip / other supplier / dropped."""
    require_decider(user)
    decision = data.get("decision")
    if decision not in REST_DECISIONS:
        raise err(422, "DECISION_INVALID", "Решение: следващ курс / друг доставчик / отпада")
    req = await get_request(tenant, req_id)
    line = dict(find_line(req, line_id))
    rest = open_rest(line)
    if not rest:
        raise err(409, "NO_OPEN_REST", "Няма остатък за решение")
    if decision != REST_DROP and line.get("stage") in IN_FLIGHT:
        raise err(409, "LEG_IN_FLIGHT",
                  "Част от артикула още пътува — решете след приемането му")
    rest = dict(rest, decision=decision, decided_by=user["id"], decided_at=now_iso())
    history = list(line.get("rests") or []) + [rest]
    line["rest"] = None
    line["rests"] = history
    text = ""
    if decision == REST_DROP:
        line["qty_dropped"] = r4((line.get("qty_dropped") or 0) + rest["qty"])
        if line.get("stage") not in IN_FLIGHT:
            line["stage"] = CLOSED
        text = "отпада"
    else:
        if decision == REST_OTHER:
            line["source"] = await _source(tenant, dict(data.get("source") or {},
                                                        type=SOURCE_SUPPLIER))
            text = "друг доставчик: %s" % line["source"].get("supplier_name")
        else:
            text = "следващ курс"
        line.update(leg=(line.get("leg") or 1) + 1, qty_open=r4(rest["qty"]), stage=PICK,
                    assigned_driver_id=None, delivery_id=None, qty_loaded=None,
                    load_status=None, qty_bad=0, load_file_ids=[], dispatch_movement_id=None,
                    from_rest=True)
        if req.get("delivery_mode") == MODE_TECH_SELF:
            # no driver sees this request: the technician brings the rest too, so it goes
            # straight to acceptance, as at the approval (BOT2-02, Р186)
            line.update(stage=ARRIVED, qty_loaded=line["qty_open"], load_status="ok")
    req = await save(tenant, req, {"lines": replace_line(req, line)})
    await audit(tenant, user=user, action="material_request.rest_decided", entity_type=ENTITY,
                entity_id=req_id, project_id=req["project_id"], op=op,
                endpoint="POST /material-requests/{id}/lines/{line_id}/rest-decision",
                diff={"line_id": line_id, "decision": decision, "qty": rest["qty"]},
                text="Остатък %s %s %s — %s" % (rest["qty"], line["unit"],
                                                line["material_name"], text))
    return present(req)


async def decide_claim(tenant, user, req_id: str, line_id: str, data: Dict[str, Any],
                       op: KeyedOp) -> Dict[str, Any]:
    """Р188(2): damaged goods — claim to the supplier or scrap (company cost).
    The decision is recorded; the stock disposition itself (return_to_supplier /
    write_off with evidence) stays on the canonical warehouse page."""
    require_decider(user)
    decision = data.get("decision")
    if decision not in CLAIM_DECISIONS:
        raise err(422, "DECISION_INVALID", "Решение: рекламация или брак")
    req = await get_request(tenant, req_id)
    line = dict(find_line(req, line_id))
    claims = [dict(c) for c in line.get("claims") or []]
    cid = data.get("claim_id")
    target = next((c for c in claims if c.get("decision") is None
                   and (cid is None or c.get("id") == cid)), None)
    if not target:
        raise err(409, "NO_OPEN_CLAIM", "Няма повредени за решение")
    target.update(decision=decision, decided_by=user["id"], decided_at=now_iso())
    line["claims"] = claims
    req = await save(tenant, req, {"lines": replace_line(req, line)})
    await audit(tenant, user=user, action="material_request.claim_decided", entity_type=ENTITY,
                entity_id=req_id, project_id=req["project_id"], op=op,
                endpoint="POST /material-requests/{id}/lines/{line_id}/claim-decision",
                diff={"line_id": line_id, "claim_id": target["id"], "decision": decision},
                text="Повредени %s %s %s — %s" % (
                    target["qty"], line["unit"], line["material_name"],
                    "рекламация" if decision == "return" else "брак"))
    return present(req)


# ═══════════════════════════════════════════════════════════════════ acceptance
async def require_acceptor(tenant, user, project_id: str,
                           trip: Optional[Dict[str, Any]] = None) -> None:
    """Р186: the technician / site manager of the project, or Owner/Admin; the
    driver NEVER accepts for the site (FLOW-012 §9.4)."""
    if user.get("role") == DRIVER_ROLE or (trip and trip.get("driver_user_id") == user["id"]):
        raise err(403, "DRIVER_CANNOT_ACCEPT", "Шофьорът не може да приеме вместо обекта")
    if user.get("role") not in ACCEPTOR_ROLES:
        raise err(403, "ACCEPT_FORBIDDEN", "Нямате право да приемате доставки")
    await require_member(tenant, user, project_id)


def check_acceptance(req: Dict[str, Any], items: List[Dict[str, Any]],
                     delivery_id: Optional[str]) -> Dict[str, float]:
    """Every refusal of an acceptance, BEFORE anything is written (BOT2-04). Returns
    ``{line_id: counted}`` for the lines whose current leg is not accepted yet (a
    retry of an accepted leg is a no-op)."""
    if not items:
        raise err(422, "LINES_REQUIRED", "Няма редове за приемане")
    counted: Dict[str, float] = {}
    lines = {ln["id"]: ln for ln in req.get("lines") or []}
    for it in items:
        lid = it.get("line_id")
        line = lines.get(lid)
        if not line:
            raise err(404, "LINE_NOT_FOUND", "Редът не е намерен", line_id=lid)
        leg = line.get("leg") or 1
        if lid in counted or any(a.get("leg") == leg for a in line.get("acceptances") or []):
            continue
        if line.get("stage") != ARRIVED:
            raise err(409, "LINE_NOT_UNLOADED", "Артикулът още не е разтоварен на обекта",
                      line_id=lid)
        if delivery_id and line.get("delivery_id") != delivery_id:
            raise err(409, "LINE_NOT_IN_TRIP", "Редът не е от този курс", line_id=lid)
        loaded = r4(line.get("qty_loaded") or 0)
        qty = num(it.get("qty"), "qty", allow_zero=True)
        if qty > loaded + EPS:
            raise err(422, "QTY_EXCEEDS_LOADED", "Приетото е повече от натовареното",
                      line_id=lid, loaded=loaded)
        counted[lid] = qty
    return counted


async def write_acceptance(tenant, user, req: Dict[str, Any], counted: Dict[str, float], *,
                           run, session, delivery_id: Optional[str], note: Optional[str],
                           file_ids: Optional[List[str]]) -> Dict[str, Any]:
    """Count on the site, inside ``warehouse_bridge.atomic``. For each line: the canonical
    acceptance movement, then ``qty_fulfilled`` += counted (the ONLY writer of it,
    Р180); a shortfall becomes a rest for the owner. One acceptance per line and leg.
    Returns ``{"request", "movements", "short"}``; ``req`` itself is not changed."""
    lines = {ln["id"]: dict(ln) for ln in req.get("lines") or []}
    movements, short = [], []
    for lid, qty in counted.items():
        line = lines[lid]
        leg = line.get("leg") or 1
        loaded = r4(line.get("qty_loaded") or 0)
        movement = None
        if qty > EPS:
            if (line.get("source") or req.get("source") or {}).get("type") == SOURCE_WAREHOUSE \
                    and not line.get("dispatch_movement_id"):
                # the technician took it from the warehouse himself: the dispatch first, and
                # only what he brought — nobody loaded the rest, it never left the warehouse
                line["dispatch_movement_id"] = await warehouse_bridge.dispatch(
                    tenant, run, request_doc=req, line=line, qty=qty, actor_id=user["id"],
                    delivery_id=delivery_id or req["id"], leg=leg)
            movement = await warehouse_bridge.accept(
                tenant, run, request_doc=req, line=line, qty=qty, actor_id=user["id"],
                delivery_id=delivery_id, leg=leg, file_ids=file_ids, note=note)
            movements.append(movement)
        acc = {"leg": leg, "delivery_id": delivery_id, "qty": qty,
               "movement_id": movement and movement["movement_id"],
               "movement_action": movement and movement["action"],
               "accepted_by": user["id"], "accepted_at": now_iso(), "note": note,
               "file_ids": list(file_ids or [])}
        line["acceptances"] = list(line.get("acceptances") or []) + [acc]
        line["qty_fulfilled"] = r4((line.get("qty_fulfilled") or 0) + qty)
        shortfall = r4(loaded - qty)
        if shortfall > EPS:
            reason = "липса при приемане" + (" (%s)" % note if note else "")
            rest = open_rest(line)
            if rest:
                line["rest"] = dict(rest, qty=r4(rest["qty"] + shortfall),
                                    reason=rest.get("reason", "") + "; " + reason)
            else:
                line["rest"] = {"qty": shortfall, "reason": reason, "decision": None,
                                "leg": leg, "at": now_iso()}
            short.append("%s: липсват %s %s" % (line["material_name"], shortfall, line["unit"]))
        line["stage"] = REST if open_rest(line) else (
            RECV if line["qty_fulfilled"] + EPS >= line["qty_requested"] else CLOSED)
    new_lines = [lines[ln["id"]] for ln in req.get("lines") or []]
    return {"request": await save(tenant, req, {"lines": new_lines}, session),
            "movements": movements, "short": short}


async def after_acceptance(tenant, user, done: Dict[str, Any], items, *, op: KeyedOp,
                           delivery_id: Optional[str], note: Optional[str],
                           file_ids: Optional[List[str]], endpoint: str) -> None:
    """The history line and the office signal — after the commit."""
    req = done["request"]
    await audit(tenant, user=user, action="material_request.accepted", entity_type=ENTITY,
                entity_id=req["id"], project_id=req["project_id"], op=op,
                endpoint=endpoint, file_ids=file_ids, correlation_id=delivery_id,
                diff={"delivery_id": delivery_id, "items": items, "note": note},
                text="Приета на обекта от %s: %s" % (
                    user_name(user), "; ".join(done["short"]) if done["short"] else "всичко"))
    await warehouse_bridge.signal_receipts(tenant, done["movements"])


async def accept_self(tenant, user, req_id: str, data: Dict[str, Any], op: KeyedOp,
                      request=None) -> Dict[str, Any]:
    """Р180 — acceptance of what the technician brought himself (no trip)."""
    req = await get_request(tenant, req_id)
    await require_acceptor(tenant, user, req["project_id"])
    if req.get("delivery_mode") != MODE_TECH_SELF:
        raise err(409, "ACCEPT_ON_TRIP", "Доставката с курс се приема от курса")
    items = data.get("lines") or []
    note = (data.get("note") or "").strip() or None
    file_ids = [f for f in data.get("file_ids") or [] if isinstance(f, str) and f]
    await check_files(tenant, file_ids)
    counted = check_acceptance(req, items, None)
    if not counted:
        return present(req)                              # a retry: already accepted

    async def body(run, session):
        return await write_acceptance(tenant, user, req, counted, run=run, session=session,
                                      delivery_id=None, note=note, file_ids=file_ids)
    done = await warehouse_bridge.atomic(tenant, [req], user["id"], body, request)
    await after_acceptance(tenant, user, done, items, op=op, delivery_id=None, note=note,
                           file_ids=file_ids, endpoint="POST /material-requests/{id}/accept")
    return present(done["request"])
