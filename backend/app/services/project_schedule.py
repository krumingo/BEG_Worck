"""
Е1 „График“ (Р170, FLOW-027) — the project schedule: catalog, generation, recalculation,
manual edits and the immutable baseline.

Source of truth (FLOW-027 „един график за СМР, без втори регистър за задачи“):

* the WORK is the line of an ACCEPTED offer (``offers.lines[]``, immutable once accepted). A
  schedule task POINTS to it (``source.offer_id`` + ``source.line_id``, and the execution
  package of that line when one exists) and never copies its name, quantity or price; the
  screen joins them when it reads;
* the task keeps only what the schedule decides: work type, crew, zone, links, a manual start
  or duration, and the computed current plan (dates, hours, float, critical);
* ``project_schedules`` holds the project start, the revision (every write compares-and-sets
  it) and the current-plan summary. ``forecast`` stays empty — it is Е3;
* ``schedule_baselines`` are immutable snapshots: created once, never updated or deleted —
  there is no writer for that in the code.

Collections (all ``org_id``-keyed, ``app.tenancy.ownership.FAMILY_TASKS``):
``schedule_work_types``, ``project_schedules``, ``schedule_tasks``, ``schedule_baselines``.

Every write: the route checks the right and the tenant, then :func:`app.services.
project_lifecycle.keyed_transaction` — an ``Idempotency-Key`` (none → 428), one MongoDB
transaction for the write and its canonical AuditEvent (source FLOW-027), the same key + body
→ the stored answer. Nothing is hard-deleted: a type is archived (``is_active = false``), a
task whose offer is no longer accepted is deactivated.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.services import schedule_calendar as cal
from app.services import schedule_engine as eng
from app.services.resolve_hourly_rate import resolve_worker_hourly_rate
from app.services.project_lifecycle import audit, now_iso, refuse

SOURCE_FLOW = "FLOW-027"
#: the most people one task may have assigned (Р176)
MAX_ASSIGNEES = 20
#: the longest name of a task added by hand (Р177)
MAX_TASK_NAME = 200
#: the most person-days one task may be given (Р177)
MAX_PERSON_DAYS = 100000
#: why a task left the plan: its offer is no longer accepted (it returns with the offer) or
#: the manager took it out („✕“, Р177 — it returns only with „Върни“)
INACTIVE_OFFER, INACTIVE_MANUAL = "offer_not_accepted", "manual_removed"
#: the three ways to give the work of a task (Р177); at most one per request
EFFORT_FIELDS = ("duration_days", "person_days", "finish_date")
DEFAULT_ID_PREFIX = "default:"

_indexed: set = set()


async def ensure_schedule_indexes(db) -> None:
    """Unique backstops, created once per database before the first write (never inside a
    transaction): one task per offer line per project, one baseline number per project, one
    schedule per project, one type code per tenant."""
    key = db.name
    if key in _indexed:
        return
    await db.schedule_tasks.create_index(
        [("org_id", 1), ("project_id", 1), ("source.line_id", 1)], unique=True,
        name="grafik_task_per_offer_line")
    await db.schedule_baselines.create_index(
        [("org_id", 1), ("project_id", 1), ("version_no", 1)], unique=True,
        name="grafik_baseline_version")
    await db.project_schedules.create_index(
        [("org_id", 1), ("project_id", 1)], unique=True, name="grafik_schedule_per_project")
    await db.schedule_work_types.create_index(
        [("org_id", 1), ("code", 1)], unique=True, name="grafik_work_type_code",
        partialFilterExpression={"code": {"$type": "string"}})
    _indexed.add(key)


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _strip(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if doc is None:
        return None
    doc.pop("_id", None)
    return doc


# ═══════════════════════════════════════════════════════════════════════ catalog
async def list_work_types(tenant, session=None) -> List[Dict[str, Any]]:
    kw = {} if session is None else {"session": session}
    rows = await tenant.schedule_work_types.find({}, {"_id": 0}, **kw).to_list(500)
    return sorted(rows, key=lambda t: (int(t.get("sequence_rank") or 0), t.get("name") or ""))


def virtual_catalog() -> List[Dict[str, Any]]:
    """The default catalog before the tenant's first write (not stored; ids ``default:<code>``)."""
    return [{"id": DEFAULT_ID_PREFIX + t["code"], **t, "virtual": True}
            for t in eng.default_catalog()]


async def ensure_catalog(tenant, user, session) -> List[Dict[str, Any]]:
    """The tenant's catalog; seeded with :func:`eng.default_catalog` on the first write that
    needs it (inside the caller's transaction)."""
    rows = await list_work_types(tenant, session)
    if rows:
        return rows
    now = now_iso()
    docs = [{"id": str(uuid.uuid4()), **t, "created_at": now, "created_by": user["id"],
             "updated_at": now, "updated_by": user["id"]} for t in eng.default_catalog()]
    try:
        await tenant.schedule_work_types.insert_many(docs, session=session)
    except (DuplicateKeyError, BulkWriteError):
        # two first writes at once: the other one seeded the catalog — ask to retry
        raise refuse(409, "CATALOG_CHANGED",
                     "Каталогът току-що беше създаден от друга заявка — опитайте отново")
    return await list_work_types(tenant, session)


async def resolve_type_id(tenant, user, session, type_id: str) -> Dict[str, Any]:
    """A stored type by id, or — for a ``default:<code>`` id of the virtual catalog — the
    seeded type with that code. 404 otherwise."""
    rows = await ensure_catalog(tenant, user, session)
    if type_id.startswith(DEFAULT_ID_PREFIX):
        code = type_id[len(DEFAULT_ID_PREFIX):]
        found = next((t for t in rows if t.get("code") == code), None)
    else:
        found = next((t for t in rows if t["id"] == type_id), None)
    if found is None:
        raise refuse(404, "WORK_TYPE_NOT_FOUND", "Типът работа не е намерен")
    return found


TYPE_FIELDS = ("name", "sequence_rank", "default_overlap", "avg_hourly_rate", "auto_link",
               "keywords", "is_active")


def check_type_fields(fields: Dict[str, Any], creating: bool) -> Dict[str, Any]:
    """Validate the editable fields of a work type; 400 with a Bulgarian message."""
    import math
    out: Dict[str, Any] = {}
    for k, v in fields.items():
        if k not in TYPE_FIELDS:
            continue
        if k == "name":
            name = v.strip() if isinstance(v, str) else ""
            if not name or len(name) > 80:
                raise refuse(400, "INVALID_NAME", "Името е задължително (до 80 знака)")
            out[k] = name
        elif k == "sequence_rank":
            if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 1000:
                raise refuse(400, "INVALID_RANK", "Поредността е цяло число 0–1000")
            out[k] = v
        elif k == "default_overlap":
            kind = (v or {}).get("kind") if isinstance(v, dict) else None
            val = (v or {}).get("value") if isinstance(v, dict) else None
            if kind not in ("percent", "days") or isinstance(val, bool) \
                    or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise refuse(400, "INVALID_OVERLAP", "Застъпването е % (0–100) или дни (0–60)")
            if (kind == "percent" and not 0 <= val <= 100) or (kind == "days" and not 0 <= val <= 60):
                raise refuse(400, "INVALID_OVERLAP", "Застъпването е % (0–100) или дни (0–60)")
            out[k] = {"kind": kind, "value": float(val) if kind == "percent" else int(val)}
        elif k == "avg_hourly_rate":
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))
                                  or not math.isfinite(float(v)) or not 0 < v <= 1000):
                raise refuse(400, "INVALID_RATE", "Средната ставка е над 0 и до 1000 €/ч")
            out[k] = None if v is None else round(float(v), 2)
        elif k in ("auto_link", "is_active"):
            if not isinstance(v, bool):
                raise refuse(400, "INVALID_FLAG", "Очаква се да/не")
            out[k] = v
        elif k == "keywords":
            if not isinstance(v, list) or len(v) > 50 or any(
                    not isinstance(x, str) or not x.strip() or len(x) > 40 for x in v):
                raise refuse(400, "INVALID_KEYWORDS", "Ключовите думи са до 50, по до 40 знака")
            out[k] = [x.strip().lower() for x in v]
    if creating:
        for req in ("name", "sequence_rank"):
            if req not in out:
                raise refuse(400, "FIELD_REQUIRED", "Липсва задължително поле: %s" % req)
        out.setdefault("default_overlap", {"kind": "percent", "value": 0.0})
        out.setdefault("avg_hourly_rate", None)
        out.setdefault("auto_link", True)
        out.setdefault("keywords", [])
        out.setdefault("is_active", True)
    return out


# ═══════════════════════════════════════════════════════════════════════ reading
async def project_or_404(tenant, project_id: str, session=None) -> Dict[str, Any]:
    kw = {} if session is None else {"session": session}
    project = await tenant.projects.find_one({"id": project_id}, {"_id": 0}, **kw)
    if project is None:
        raise refuse(404, "PROJECT_NOT_FOUND", "Обектът не е намерен")
    return project


async def offer_lines(tenant, project_id: str, session=None) -> Dict[str, Dict[str, Any]]:
    """``{offer_id: offer}`` of every offer of the project that schedule tasks may point to."""
    kw = {} if session is None else {"session": session}
    rows = await tenant.offers.find({"project_id": project_id},
                                    {"_id": 0, "id": 1, "offer_no": 1, "version": 1,
                                     "status": 1, "title": 1, "lines": 1}, **kw).to_list(500)
    return {o["id"]: o for o in rows}


def is_manual(task: Dict[str, Any]) -> bool:
    """A task added by hand („+ Нова задача“, Р177): it keeps its own name and points to no
    offer line (``source.line_id`` is ``manual:<id>``, so the one-task-per-line index holds)."""
    return (task.get("source") or {}).get("kind") == "manual"


def row_order(tasks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The stable order of the table (Р177): the offer's order (``sort_key``), the tasks
    added by hand last, in the order they were added. A task taken out keeps its place."""
    return sorted(tasks, key=lambda t: (is_manual(t), t.get("sort_key") or "",
                                        t.get("created_at") or "", t.get("id") or ""))


def _line_of(offers: Dict[str, Dict[str, Any]], task: Dict[str, Any]) -> Dict[str, Any]:
    src = task.get("source") or {}
    offer = offers.get(src.get("offer_id")) or {}
    return next((ln for ln in offer.get("lines") or [] if ln.get("id") == src.get("line_id")), {})


def present_task(task: Dict[str, Any], offers: Dict[str, Dict[str, Any]],
                 people: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """A task for the screen: the schedule fields plus the offer line it points to (read
    now, never stored)."""
    line = _line_of(offers, task)
    offer = offers.get((task.get("source") or {}).get("offer_id")) or {}
    out = dict(task)
    out["line"] = {"activity_name": line.get("activity_name"), "qty": line.get("qty"),
                   "unit": line.get("unit"), "activity_type": line.get("activity_type"),
                   "labor_hours_per_unit": line.get("labor_hours_per_unit"),
                   "offer_no": offer.get("offer_no"), "offer_status": offer.get("status")}
    people = people or {}
    out["assignees"] = [{"id": a, "name": (people.get(a) or {}).get("name") or "—",
                         "active": bool((people.get(a) or {}).get("active"))}
                        for a in task.get("assignee_ids") or []]
    return out


# ═══════════════════════════════════════════════════════════════ people and rates (Р176)
def person_name(u: Dict[str, Any]) -> str:
    full = " ".join(x for x in ((u.get("first_name") or "").strip(),
                                (u.get("last_name") or "").strip()) if x)
    return full or (u.get("name") or "").strip() or u.get("id") or "—"


async def tenant_people(tenant, session=None, active_only: bool = True) -> List[Dict[str, Any]]:
    """The tenant's users (id, name, role, active) — the people a task may be assigned to.
    The tenant scope is TenantData's: a user of another tenant is never found."""
    kw = {} if session is None else {"session": session}
    query = {"is_active": True} if active_only else {}
    rows = await tenant.users.find(query, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1,
                                           "name": 1, "role": 1, "is_active": 1},
                                   **kw).to_list(5000)
    return sorted(({"id": u["id"], "name": person_name(u), "role": u.get("role"),
                    "active": bool(u.get("is_active"))} for u in rows if u.get("id")),
                  key=lambda x: x["name"])


async def rate_book(tenant, session=None) -> Dict[str, Any]:
    """Once per recalculation (Р176): the hourly rate of every ACTIVE person of the tenant
    through the single source ``resolve_hourly_rate.resolve_worker_hourly_rate``, and the
    company average — the simple mean of the rates > 0. A changed profile rate shows at the
    next recalculation."""
    rates: Dict[str, float] = {}
    for person in await tenant_people(tenant, session):
        got = await resolve_worker_hourly_rate(person["id"], tenant.org_id)
        rate = eng._num((got or {}).get("rate"))
        if rate is not None and rate > 0:
            rates[person["id"]] = rate
    company = round(sum(rates.values()) / len(rates), 4) if rates else None
    return {"rates": rates, "company_rate": company}


def deadline_of(project: Dict[str, Any]) -> Optional[date]:
    """The deadline of the schedule = the project's „Крайна дата“ (``end_date``) — one source,
    changed only through the project's own edit and rights (Р177)."""
    d = _stored_date(project.get("end_date"))
    return d if cal.in_range(d) else None


def deadline_overrun(deadline: Optional[date], finish: Optional[date]) -> int:
    """Working days the plan ends after the deadline (0 when on time or no deadline)."""
    if deadline is None or finish is None or finish <= deadline:
        return 0
    return cal.workdays_between(deadline + timedelta(days=1), finish)


async def read_schedule(tenant, project_id: str, include_people: bool = False) -> Dict[str, Any]:
    project = await project_or_404(tenant, project_id)
    schedule = await tenant.project_schedules.find_one({"project_id": project_id}, {"_id": 0})
    deadline = deadline_of(project)
    types = await list_work_types(tenant)
    catalog_seeded = bool(types)
    if not types:
        types = virtual_catalog()
    out: Dict[str, Any] = {"schedule": schedule, "tasks": [], "work_types": types,
                           "catalog_seeded": catalog_seeded, "baselines": [],
                           "forecast": None,
                           "deadline": deadline.isoformat() if deadline else None,
                           "calendar": {"id": cal.CALENDAR_ID,
                                        "covered_years": list(cal.COVERED_YEARS),
                                        "holidays": []}}
    accepted = await tenant.offers.count_documents({"project_id": project_id,
                                                    "status": "Accepted"})
    out["accepted_offers"] = accepted
    if schedule is None:
        return out
    offers = await offer_lines(tenant, project_id)
    tasks = await tenant.schedule_tasks.find({"project_id": project_id}, {"_id": 0}).to_list(5000)
    tasks = row_order(tasks)
    everyone = {p["id"]: p for p in await tenant_people(tenant, active_only=False)}
    out["tasks"] = []
    for no, t in enumerate(tasks, start=1):
        shown = present_task(t, offers, everyone)
        shown["row_no"] = no            # „№“ — stable: the offer's order, manual ones last
        out["tasks"].append(shown)
    if include_people:
        # the people the manager may assign: active users of this tenant only
        out["people"] = [{"id": p["id"], "name": p["name"], "role": p["role"]}
                         for p in everyone.values() if p["active"]]
    out["baselines"] = await list_baselines(tenant, project_id)
    plan = schedule.get("current_plan") or {}
    start, finish = cal.parse_date(plan.get("start")), cal.parse_date(plan.get("finish"))
    # read now, not stored: the deadline changes on the project without touching the plan
    schedule["current_plan"] = {**plan, "deadline_overrun_workdays":
                                deadline_overrun(deadline, finish)}
    if start and finish:
        out["calendar"]["holidays"] = cal.screen_holidays(start, finish)
        out["calendar"]["outside_covered_years"] = not (cal.covers(start) and cal.covers(finish))
    return out


async def list_baselines(tenant, project_id: str) -> List[Dict[str, Any]]:
    rows = await tenant.schedule_baselines.find(
        {"project_id": project_id}, {"_id": 0, "snapshot": 0}).to_list(500)
    return sorted(rows, key=lambda b: b.get("version_no") or 0)


async def get_baseline(tenant, project_id: str, baseline_id: str) -> Dict[str, Any]:
    row = await tenant.schedule_baselines.find_one({"project_id": project_id,
                                                    "id": baseline_id}, {"_id": 0})
    if row is None:
        raise refuse(404, "BASELINE_NOT_FOUND", "Базовият план не е намерен")
    return row


# ═══════════════════════════════════════════════════════════════════ recalculation
def _auto_deps(tasks: List[Dict[str, Any]], types: Dict[str, Dict[str, Any]]) -> None:
    """Re-derive the links of every task whose links were never edited by hand."""
    active = [t for t in tasks if t.get("active", True)]
    auto = eng.default_dependencies(active, types)
    for t in active:
        if (t.get("deps_source") or "auto") == "auto":
            t["predecessors"] = auto.get(t["id"], [])


async def recompute(tenant, schedule: Dict[str, Any], session, *,
                    tasks: Optional[List[Dict[str, Any]]] = None,
                    offers: Optional[Dict[str, Dict[str, Any]]] = None,
                    types: Optional[List[Dict[str, Any]]] = None,
                    expected_revision: Optional[int] = None,
                    extra_set: Optional[Dict[str, Any]] = None,
                    book: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Norms → durations → automatic links → CPM → dates, written back to every task, and the
    schedule's revision advanced by one (compare-and-set on ``expected_revision``, default the
    revision read). Raises 409 ``DEPENDENCY_CYCLE`` / ``SCHEDULE_CHANGED``."""
    project_id = schedule["project_id"]
    if tasks is None:
        tasks = await tenant.schedule_tasks.find({"project_id": project_id}, {"_id": 0},
                                                 session=session).to_list(5000)
    if offers is None:
        offers = await offer_lines(tenant, project_id, session)
    if types is None:
        types = await list_work_types(tenant, session)
    tmap = {t["id"]: t for t in types}
    _auto_deps(tasks, tmap)
    if book is None:
        book = await rate_book(tenant, session)       # once per recalculation (Р176)
    start = cal.parse_date(schedule.get("project_start")) or _today()
    calendar = cal.WorkCalendar(start)
    active = [t for t in tasks if t.get("active", True)]
    active_ids = {t["id"] for t in active}
    cpm_in = []
    for t in active:
        assignees = t.get("assignee_ids") or []
        if assignees:
            t["crew_size"] = len(assignees)          # the crew IS the assigned people (Р176)
        crew = t.get("crew_size") or 1
        if t.get("effort_input") == "person_days" and t.get("person_days_input"):
            # entered in person-days: the days follow the people (Р177)
            t["duration_override_days"] = min(
                eng.MAX_DURATION_DAYS, eng.days_from_person_days(t["person_days_input"], crew))
        rate, rate_source = eng.task_rate(assignees, book["rates"], book["company_rate"])
        manual = is_manual(t)
        nums = eng.task_numbers({} if manual else _line_of(offers, t), rate, rate_source,
                                crew, t.get("duration_override_days"))
        if manual:
            # no offer line: no norm, quantity or rate — the work is the days the manager gave
            nums.update({"norm_hours_per_unit": None, "norm_source": "manual",
                         "planned_hours": None, "qty_status": "manual", "rate_eur_h": None,
                         "norm_basis": eng.RATE_NONE})
        # person-days are always shown (days × people); not money
        nums["person_days"] = nums["duration_days"] * nums["crew_size"]
        t.update(nums)
        pin = cal.parse_date(t.get("pinned_start"))
        cpm_in.append({"id": t["id"], "duration_days": nums["duration_days"],
                       "predecessors": [d for d in t.get("predecessors") or []
                                        if d.get("predecessor_id") in active_ids],
                       "pinned_index": calendar.index_of(pin) if pin else None})
    try:
        result = eng.compute_cpm(cpm_in)
    except eng.CycleError as exc:
        raise refuse(409, "DEPENDENCY_CYCLE",
                     "Зависимостите образуват кръг — графикът не е променен",
                     task_ids=exc.task_ids)
    now = now_iso()
    for t in tasks:
        r = result["tasks"].get(t["id"]) if t.get("active", True) else None
        if r is not None:
            t.update({"es": r["es"], "ef": r["ef"], "ls": r["ls"], "lf": r["lf"],
                      "total_float_days": r["total_float"], "critical": r["critical"],
                      "current_start": calendar.date_of(r["es"]).isoformat(),
                      "current_finish": calendar.date_of(r["ef"]).isoformat(),
                      "latest_start": calendar.date_of(r["ls"]).isoformat(),
                      "latest_finish": calendar.date_of(r["lf"]).isoformat()})
        else:
            t.update({"critical": False})
        keep = {k: v for k, v in t.items() if k not in ("id", "org_id", "_id")}
        await tenant.schedule_tasks.update_one({"id": t["id"]}, {"$set": keep}, session=session)
    plan = {"start": None, "finish": None, "duration_workdays": 0, "task_count": len(active),
            "critical_count": 0, "total_planned_hours": 0.0, "norm_missing_count": 0,
            "qty_invalid_count": 0}
    if result["finish"] is not None:
        plan.update({"start": calendar.date_of(result["start"]).isoformat(),
                     "finish": calendar.date_of(result["finish"]).isoformat(),
                     "duration_workdays": result["finish"] - result["start"] + 1,
                     "critical_count": sum(1 for r in result["tasks"].values() if r["critical"]),
                     "total_planned_hours": round(sum(t.get("planned_hours") or 0
                                                      for t in active), 2),
                     "norm_missing_count": sum(1 for t in active
                                               if t.get("norm_source") == "missing"),
                     "qty_invalid_count": sum(1 for t in active
                                              if t.get("qty_status") in ("missing", "invalid"))})
    rev = schedule.get("revision") or 0
    expected = rev if expected_revision is None else expected_revision
    res = await tenant.project_schedules.update_one(
        {"id": schedule["id"], "revision": expected},
        {"$set": {"current_plan": plan, "updated_at": now, **(extra_set or {})},
         "$inc": {"revision": 1}}, session=session)
    if res.matched_count != 1:
        raise refuse(409, "SCHEDULE_CHANGED",
                     "Графикът току-що е променен от друг — презаредете и опитайте отново")
    schedule.update({"current_plan": plan, "revision": expected + 1, **(extra_set or {})})
    return {"plan": plan, "tasks": tasks}


# ═══════════════════════════════════════════════════════════════════════ generation
async def generate(tenant, user, project_id: str, body: Dict[str, Any], session,
                   key: str) -> Dict[str, Any]:
    """Build or extend the schedule from the project's ACCEPTED offers.

    * ``offer_ids`` (optional): exactly these offers; each must be an offer of this project in
      status ``Accepted`` (else 409 ``OFFER_NOT_ACCEPTED`` / 404) — the canon generates from
      the accepted offer only (FLOW-027);
    * one task per offer line not yet in the schedule; tasks already there keep every manual
      choice; a task whose offer is no longer accepted is deactivated (not deleted);
    * the type is suggested by keywords, the crew by the hours; links follow the automatic
      order for every task whose links were not edited by hand."""
    project = await project_or_404(tenant, project_id, session)
    offers = await offer_lines(tenant, project_id, session)
    wanted = body.get("offer_ids")
    if wanted is not None:
        for oid in wanted:
            o = offers.get(oid)
            if o is None:
                raise refuse(404, "OFFER_NOT_FOUND", "Офертата не е от този обект")
            if o.get("status") != "Accepted":
                raise refuse(409, "OFFER_NOT_ACCEPTED",
                             "Графикът се генерира само от приета оферта (статус: %s)"
                             % (o.get("status") or "—"), offer_id=oid)
        chosen = [offers[o] for o in wanted]
    else:
        chosen = [o for o in offers.values() if o.get("status") == "Accepted"]
    if not chosen:
        raise refuse(409, "NO_ACCEPTED_OFFER",
                     "Обектът няма приета оферта — графикът се генерира само от приета оферта")
    types = await ensure_catalog(tenant, user, session)
    now = now_iso()
    schedule = await tenant.project_schedules.find_one({"project_id": project_id}, {"_id": 0},
                                                       session=session)
    requested = body.get("project_start")
    if requested is not None:
        requested = cal.parse_date(requested) if isinstance(requested, str) else None
        if not cal.in_range(requested):
            raise refuse(400, "INVALID_DATE", "Невалидна начална дата (години %d–%d)"
                         % (cal.MIN_YEAR, cal.MAX_YEAR))
    # a stored date outside 2000–2100 (or not a date) is skipped, never a 500
    candidates = [requested,
                  cal.parse_date(schedule.get("project_start")) if schedule else None,
                  _stored_date(project.get("planned_start")),
                  _stored_date(project.get("start_date"))]
    start = next((d for d in candidates if cal.in_range(d)), None) or _today()
    start = cal.next_workday(start)
    created_schedule = schedule is None
    if schedule is None:
        schedule = {"id": str(uuid.uuid4()), "project_id": project_id,
                    "calendar_id": cal.CALENDAR_ID, "project_start": start.isoformat(),
                    "revision": 0, "status": "active", "forecast": None,
                    "baseline_count": 0, "latest_baseline": None,
                    "created_at": now, "created_by": user["id"], "updated_at": now}
        await tenant.project_schedules.insert_one(dict(schedule), session=session)
        schedule.pop("_id", None)
    elif body.get("expected_revision") is not None \
            and body["expected_revision"] != schedule.get("revision"):
        raise refuse(409, "SCHEDULE_CHANGED",
                     "Графикът току-що е променен от друг — презаредете и опитайте отново")
    existing = await tenant.schedule_tasks.find({"project_id": project_id}, {"_id": 0},
                                                session=session).to_list(5000)
    by_line = {(t.get("source") or {}).get("line_id"): t for t in existing}
    accepted_ids = {o["id"] for o in offers.values() if o.get("status") == "Accepted"}
    packages = await tenant.execution_packages.find(
        {"project_id": project_id}, {"_id": 0, "id": 1, "offer_line_id": 1},
        session=session).to_list(5000)
    pkg_of_line = {p.get("offer_line_id"): p["id"] for p in packages if p.get("offer_line_id")}
    book = await rate_book(tenant, session)
    created, deactivated, reactivated = [], [], []
    lines_without_id = 0
    for o in sorted(chosen, key=lambda x: (x.get("offer_no") or "", x["id"])):
        for i, line in enumerate(o.get("lines") or []):
            lid = line.get("id")
            if not lid:
                lines_without_id += 1      # a line the schedule cannot point to
                continue
            if lid in by_line:
                old = by_line[lid]
                # the offer is Accepted again: its task comes back, with its manual choices
                # (type, crew, zone, start, duration); its links return to the automatic order
                if not old.get("active", True) and old.get("inactive_reason") == INACTIVE_OFFER \
                        and (old.get("source") or {}).get("offer_id") == o["id"]:
                    old.update({"active": True, "inactive_reason": None, "deps_source": "auto",
                                "predecessors": []})
                    reactivated.append(old["id"])
                continue
            wt_id, wt_src = eng.suggest_work_type(line, types)
            rate, rate_source = eng.task_rate([], book["rates"], book["company_rate"])
            nums = eng.task_numbers(line, rate, rate_source, 1)
            task = {"id": str(uuid.uuid4()), "project_id": project_id,
                    "schedule_id": schedule["id"],
                    "source": {"kind": "offer_line", "offer_id": o["id"],
                               "offer_no": o.get("offer_no"), "offer_version": o.get("version"),
                               "line_id": lid, "execution_package_id": pkg_of_line.get(lid)},
                    "active": True, "inactive_reason": None,
                    "sort_key": "%s-%05d" % (o.get("offer_no") or o["id"],
                                             int(line.get("sort_order") or i)),
                    "work_type_id": wt_id, "work_type_source": wt_src,
                    "crew_size": eng.suggested_crew(nums["planned_hours"]), "zone": None,
                    "assignee_ids": [],
                    "predecessors": [], "deps_source": "auto", "pinned_start": None,
                    "duration_override_days": None, "effort_input": None,
                    "person_days_input": None,
                    "created_at": now, "created_by": user["id"]}
            await tenant.schedule_tasks.insert_one(dict(task), session=session)
            task.pop("_id", None)
            existing.append(task)
            by_line[lid] = task
            created.append(task["id"])
    for t in existing:
        # a task added by hand has no offer: „Обнови от офертите“ never takes it out, and
        # one the manager took out (manual_removed) is not brought back here (Р177)
        if t.get("active", True) and not is_manual(t) \
                and (t.get("source") or {}).get("offer_id") not in accepted_ids:
            t["active"], t["inactive_reason"] = False, INACTIVE_OFFER
            t["predecessors"] = []
            deactivated.append(t["id"])
    # links of the remaining tasks that pointed to a deactivated one are dropped
    gone = set(deactivated)
    for t in existing:
        if gone and any(d.get("predecessor_id") in gone for d in t.get("predecessors") or []):
            t["predecessors"] = [d for d in t["predecessors"] if d.get("predecessor_id") not in gone]
    extra = {"project_start": start.isoformat(), "last_generated_at": now,
             "source_offer_ids": sorted({o["id"] for o in chosen})}
    schedule["project_start"] = start.isoformat()
    out = await recompute(tenant, schedule, session, tasks=existing, offers=offers, types=types,
                          extra_set=extra, book=book)
    await audit(session, user, action="schedule.generate", entity_type="project_schedule",
                entity_id=schedule["id"], reason=body.get("reason") or "генериране от приета оферта",
                key=key, source_flow=SOURCE_FLOW,
                diff={"project_id": project_id, "created_schedule": created_schedule,
                      "offers": extra["source_offer_ids"], "tasks_created": len(created),
                      "tasks_deactivated": deactivated, "tasks_reactivated": reactivated,
                      "lines_without_id": lines_without_id,
                      "project_start": extra["project_start"],
                      "revision_after": schedule["revision"],
                      "plan_after": {k: out["plan"][k] for k in ("start", "finish",
                                                                  "duration_workdays")}})
    return {"schedule_id": schedule["id"], "revision": schedule["revision"],
            "tasks_created": len(created), "tasks_deactivated": len(deactivated),
            "tasks_reactivated": len(reactivated), "lines_without_id": lines_without_id,
            "current_plan": out["plan"]}


def _stored_date(value: Any) -> Optional[date]:
    """A date kept on the project (text or datetime); anything else is None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return cal.parse_date(value) if isinstance(value, str) else None


async def schedule_or_404(tenant, project_id: str, session) -> Dict[str, Any]:
    s = await tenant.project_schedules.find_one({"project_id": project_id}, {"_id": 0},
                                                session=session)
    if s is None:
        raise refuse(404, "SCHEDULE_NOT_FOUND", "Обектът още няма график — генерирайте го")
    return s


def _check_revision(schedule: Dict[str, Any], expected: Any) -> int:
    if isinstance(expected, bool) or not isinstance(expected, int):
        raise refuse(400, "REVISION_REQUIRED", "Липсва версията на графика (expected_revision)")
    if expected != schedule.get("revision"):
        raise refuse(409, "SCHEDULE_CHANGED",
                     "Графикът току-що е променен от друг — презаредете и опитайте отново")
    return expected


# ═══════════════════════════════════════════════════════════════════════ manual edits
TASK_FIELDS = ("work_type_id", "crew_size", "zone", "pinned_start", "duration_days",
               "predecessors", "assignee_ids", "name", "person_days", "finish_date")
#: where a request field is kept on the task (for the audit's before / after)
_STORED_AS = {"duration_days": "duration_override_days", "finish_date": "duration_override_days",
              "person_days": "person_days_input"}


def _pick_type(types: Sequence[Dict[str, Any]], wt_id: Any) -> Dict[str, Any]:
    """An active work type by id (or ``default:<code>``); 400 otherwise."""
    found = None
    if isinstance(wt_id, str):
        if wt_id.startswith(DEFAULT_ID_PREFIX):
            found = next((t for t in types if t.get("code") == wt_id[len(DEFAULT_ID_PREFIX):]), None)
        else:
            found = next((t for t in types if t["id"] == wt_id), None)
    if found is None or not found.get("is_active", True):
        raise refuse(400, "INVALID_WORK_TYPE", "Изберете активен тип работа")
    return found


def _task_name(value: Any) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not name or len(name) > MAX_TASK_NAME:
        raise refuse(400, "INVALID_NAME",
                     "Името на задачата е задължително (до %d знака)" % MAX_TASK_NAME)
    return name


async def _check_assignees(tenant, ids: Any, session) -> List[str]:
    """Р176: a list of different ACTIVE users of this tenant (TenantData: another tenant's
    user is never found), at most :data:`MAX_ASSIGNEES`; 400 otherwise."""
    if not isinstance(ids, list) or len(ids) > MAX_ASSIGNEES \
            or any(not isinstance(x, str) or not x.strip() for x in ids) \
            or len(set(ids)) != len(ids):
        raise refuse(400, "INVALID_ASSIGNEES",
                     "Хората са списък от различни потребители (до %d)" % MAX_ASSIGNEES)
    if ids:
        found = await tenant.users.find({"id": {"$in": ids}, "is_active": True},
                                        {"_id": 0, "id": 1}, session=session).to_list(len(ids))
        if len(found) != len(ids):
            raise refuse(400, "INVALID_ASSIGNEES",
                         "Назначават се само активни потребители на фирмата")
    return list(ids)


def _check_crew(c: Any) -> int:
    if isinstance(c, bool) or not isinstance(c, int) or not 1 <= c <= eng.MAX_CREW:
        raise refuse(400, "INVALID_CREW", "Хората са цяло число от 1 до %d" % eng.MAX_CREW)
    return c


def _check_days(d: Any) -> int:
    if isinstance(d, bool) or not isinstance(d, int) or not 1 <= d <= eng.MAX_DURATION_DAYS:
        raise refuse(400, "INVALID_DURATION",
                     "Продължителността е цяло число работни дни (1–%d)" % eng.MAX_DURATION_DAYS)
    return d


def _check_person_days(p: Any) -> float:
    import math
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(float(p)) \
            or not 0 < p <= MAX_PERSON_DAYS:
        raise refuse(400, "INVALID_PERSON_DAYS",
                     "Човекодните са число над 0 (до %d)" % MAX_PERSON_DAYS)
    return round(float(p), 2)


def _one_effort(changes: Dict[str, Any]) -> None:
    given = [k for k in EFFORT_FIELDS if k in changes]
    if len(given) > 1:
        raise refuse(400, "ONE_EFFORT_FIELD",
                     "Въведете само едно от: дни, човекодни или крайна дата")


def _set_effort(task: Dict[str, Any], field: str, value: Any, start: Optional[date]) -> None:
    """Р177: the work of a task, given one way — days, person-days or a finish date — and
    remembered (``effort_input``) so that a change of the people moves the right number:
    entered in person-days → the days follow; entered in days → the person-days follow.
    ``null`` returns the task to the computed duration."""
    if value is None:
        task.update({"duration_override_days": None, "effort_input": None,
                     "person_days_input": None})
        return
    if field == "duration_days":
        task.update({"duration_override_days": _check_days(value), "effort_input": "days",
                     "person_days_input": None})
    elif field == "person_days":
        p = _check_person_days(value)
        days = eng.days_from_person_days(p, task.get("crew_size") or 1)
        if days > eng.MAX_DURATION_DAYS:
            raise refuse(400, "INVALID_PERSON_DAYS", "Твърде много човекодни за толкова хора")
        task.update({"duration_override_days": days, "effort_input": "person_days",
                     "person_days_input": p})
    else:   # finish_date: the working days from the task's start to that date, inclusive
        finish = cal.parse_date(value) if isinstance(value, str) else None
        if not cal.in_range(finish):
            raise refuse(400, "INVALID_FINISH", "Невалидна крайна дата")
        if start is None:
            raise refuse(409, "TASK_NOT_PLANNED", "Задачата още няма начало — обновете графика")
        if finish < start:
            raise refuse(400, "INVALID_FINISH",
                         "Крайната дата е преди началото на задачата (%s)"
                         % start.strftime("%d.%m.%Y"))
        days = cal.workdays_between(start, finish)
        task.update({"duration_override_days": _check_days(max(1, days)),
                     "effort_input": "days", "person_days_input": None})


def _task_answer(t: Dict[str, Any]) -> Dict[str, Any]:
    return {k: t.get(k) for k in ("id", "name", "active", "current_start", "current_finish",
                                  "duration_days", "crew_size", "person_days", "effort_input",
                                  "critical", "assignee_ids", "norm_source", "norm_basis",
                                  "inactive_reason")}


async def update_task(tenant, user, project_id: str, task_id: str, body: Dict[str, Any],
                      session, key: str) -> Dict[str, Any]:
    """A manual change of one task: type, people, zone, start (drag / calendar), the work
    (days, person-days or a finish date — Р177), links, or the name of a task added by hand.
    Everything is recalculated; links edited here stop following the automatic order."""
    schedule = await schedule_or_404(tenant, project_id, session)
    expected = _check_revision(schedule, body.get("expected_revision"))
    tasks = await tenant.schedule_tasks.find({"project_id": project_id}, {"_id": 0},
                                             session=session).to_list(5000)
    task = next((t for t in tasks if t["id"] == task_id), None)
    if task is None:
        raise refuse(404, "TASK_NOT_FOUND", "Задачата не е от този график")
    if not task.get("active", True):
        raise refuse(409, "TASK_INACTIVE", "Задачата е махната от графика — върнете я първо")
    changes = {k: body[k] for k in TASK_FIELDS if k in body}
    if not changes:
        raise refuse(400, "NOTHING_TO_CHANGE", "Няма промяна")
    _one_effort(changes)
    types = await ensure_catalog(tenant, user, session)

    def stored(k):
        return task.get(_STORED_AS.get(k, k))
    before = {k: stored(k) for k in changes}
    before["effort_input"] = task.get("effort_input")
    if "name" in changes:
        if not is_manual(task):
            raise refuse(400, "NAME_FROM_OFFER",
                         "Името идва от реда на офертата — сменя се само при ръчна задача")
        task["name"] = _task_name(changes["name"])
    if "work_type_id" in changes:
        found = _pick_type(types, changes["work_type_id"])
        task["work_type_id"], task["work_type_source"] = found["id"], "manual"
    if "assignee_ids" in changes:
        ids = await _check_assignees(tenant, changes["assignee_ids"], session)
        task["assignee_ids"] = ids
        if ids:
            task["crew_size"] = len(ids)
    if "crew_size" in changes:
        if task.get("assignee_ids"):
            raise refuse(400, "CREW_FROM_ASSIGNEES",
                         "Броят хора идва от назначените — махнете назначените, за да въведете "
                         "брой ръчно")
        task["crew_size"] = _check_crew(changes["crew_size"])
    if "zone" in changes:
        z = changes["zone"]
        if z is not None and (not isinstance(z, str) or len(z) > 60):
            raise refuse(400, "INVALID_ZONE", "Зоната е текст до 60 знака")
        task["zone"] = (z or "").strip() or None
    if "pinned_start" in changes:
        p = changes["pinned_start"]
        if p is None:
            task["pinned_start"] = None
        else:
            d = cal.parse_date(p) if isinstance(p, str) else None
            if not cal.in_range(d):
                raise refuse(400, "INVALID_DATE", "Невалидна начална дата")
            task["pinned_start"] = cal.next_workday(d).isoformat()
    for field in EFFORT_FIELDS:
        if field in changes:
            start = cal.parse_date(task.get("pinned_start") if "pinned_start" in changes
                                   and task.get("pinned_start") else task.get("current_start"))
            _set_effort(task, field, changes[field], start)
    if "predecessors" in changes:
        try:
            deps = eng.validate_dependencies(
                task_id, changes["predecessors"],
                [t["id"] for t in tasks if t.get("active", True)])
        except ValueError as exc:
            raise refuse(400, "INVALID_DEPENDENCY", str(exc))
        task["predecessors"], task["deps_source"] = deps, "manual"
    out = await recompute(tenant, schedule, session, tasks=tasks, types=types,
                          expected_revision=expected)
    after_task = next(t for t in out["tasks"] if t["id"] == task_id)
    after = {k: after_task.get(_STORED_AS.get(k, k)) for k in changes}
    after["effort_input"] = after_task.get("effort_input")
    await audit(session, user, action="schedule.task.update", entity_type="schedule_task",
                entity_id=task_id, reason=body.get("reason"), key=key, source_flow=SOURCE_FLOW,
                diff={"project_id": project_id, "before": before, "after": after,
                      "dates_after": {"start": after_task.get("current_start"),
                                      "finish": after_task.get("current_finish")},
                      "revision_after": schedule["revision"]})
    return {"revision": schedule["revision"], "current_plan": out["plan"],
            "task": _task_answer(after_task)}


async def create_task(tenant, user, project_id: str, body: Dict[str, Any], session,
                      key: str) -> Dict[str, Any]:
    """„+ Нова задача“ (Р177): a task outside the offer. Its name is kept on the task
    (``source.kind = manual``); type (else „Общи работи“, outside the chain), the work as days OR
    person-days, people (assigned or a number) and links are optional."""
    schedule = await schedule_or_404(tenant, project_id, session)
    expected = _check_revision(schedule, body.get("expected_revision"))
    name = _task_name(body.get("name"))
    _one_effort({k: body[k] for k in EFFORT_FIELDS if k in body})
    if body.get("finish_date") is not None:
        raise refuse(400, "INVALID_FINISH", "Новата задача се въвежда с дни или човекодни")
    types = await ensure_catalog(tenant, user, session)
    tasks = await tenant.schedule_tasks.find({"project_id": project_id}, {"_id": 0},
                                             session=session).to_list(5000)
    task_id = str(uuid.uuid4())
    if body.get("work_type_id") is not None:
        wt_id, wt_src = _pick_type(types, body["work_type_id"])["id"], "manual"
    else:
        # no type chosen → „Общи работи“, outside the automatic chain: a task added by hand
        # follows only the links the manager gives it. A type guessed from its name could
        # chain it by rank against those links (e.g. „Скеле — монтаж и демонтаж“ → Демонтаж,
        # rank 10, ahead of the masonry it was linked after → a cycle)
        wt_id, wt_src = eng.suggest_work_type({}, types)
    ids = await _check_assignees(tenant, body.get("assignee_ids") or [], session)
    if ids and body.get("crew_size") is not None:
        raise refuse(400, "CREW_FROM_ASSIGNEES",
                     "Броят хора идва от назначените — не въвеждайте и брой")
    crew = len(ids) if ids else _check_crew(body.get("crew_size") or 1)
    deps, deps_source = [], "auto"
    if body.get("predecessors"):
        try:
            deps = eng.validate_dependencies(task_id, body["predecessors"],
                                             [t["id"] for t in tasks if t.get("active", True)])
        except ValueError as exc:
            raise refuse(400, "INVALID_DEPENDENCY", str(exc))
        deps_source = "manual"
    manual_count = sum(1 for t in tasks if is_manual(t))
    now = now_iso()
    task = {"id": task_id, "project_id": project_id, "schedule_id": schedule["id"],
            "name": name,
            "source": {"kind": "manual", "offer_id": None, "line_id": "manual:" + task_id},
            "active": True, "inactive_reason": None,
            "sort_key": "manual-%05d" % (manual_count + 1),
            "work_type_id": wt_id, "work_type_source": wt_src, "crew_size": crew, "zone": None,
            "assignee_ids": ids, "predecessors": deps, "deps_source": deps_source,
            "pinned_start": None, "duration_override_days": None, "effort_input": None,
            "person_days_input": None, "created_at": now, "created_by": user["id"]}
    for field in ("duration_days", "person_days"):
        if body.get(field) is not None:
            _set_effort(task, field, body[field], None)
    await tenant.schedule_tasks.insert_one(dict(task), session=session)
    task.pop("_id", None)
    tasks.append(task)
    out = await recompute(tenant, schedule, session, tasks=tasks, types=types,
                          expected_revision=expected)
    after = next(t for t in out["tasks"] if t["id"] == task_id)
    await audit(session, user, action="schedule.task.create", entity_type="schedule_task",
                entity_id=task_id, reason=body.get("reason"), key=key, source_flow=SOURCE_FLOW,
                diff={"project_id": project_id,
                      "after": {k: after.get(k) for k in (
                          "name", "work_type_id", "crew_size", "assignee_ids", "effort_input",
                          "duration_override_days", "person_days_input", "predecessors",
                          "current_start", "current_finish")},
                      "revision_after": schedule["revision"]})
    return {"revision": schedule["revision"], "current_plan": out["plan"],
            "task": _task_answer(after)}


async def set_task_active(tenant, user, project_id: str, task_id: str, active: bool,
                          reason: Optional[str], body: Dict[str, Any], session,
                          key: str) -> Dict[str, Any]:
    """„✕“ / „Върни“ (Р177). Taking a task out never deletes it: ``active = false`` with
    ``inactive_reason = manual_removed``, the reason, who and when; links to it are skipped
    by the CPM. „Върни“ brings back only a task the manager took out — one whose offer is no
    longer accepted returns with the offer („Обнови от офертите“), never here."""
    schedule = await schedule_or_404(tenant, project_id, session)
    expected = _check_revision(schedule, body.get("expected_revision"))
    tasks = await tenant.schedule_tasks.find({"project_id": project_id}, {"_id": 0},
                                             session=session).to_list(5000)
    task = next((t for t in tasks if t["id"] == task_id), None)
    if task is None:
        raise refuse(404, "TASK_NOT_FOUND", "Задачата не е от този график")
    now = now_iso()
    if not active:
        if not task.get("active", True):
            raise refuse(409, "TASK_INACTIVE", "Задачата вече е махната от графика")
        task.update({"active": False, "inactive_reason": INACTIVE_MANUAL,
                     "removed_reason": reason, "removed_by": user["id"], "removed_at": now})
        action = "schedule.task.deactivate"
    else:
        if task.get("active", True):
            raise refuse(409, "TASK_ACTIVE", "Задачата е в графика")
        if task.get("inactive_reason") != INACTIVE_MANUAL:
            raise refuse(409, "TASK_NOT_RESTORABLE",
                         "Задачата е изключена, защото офертата ѝ не е приета — връща се с "
                         "приемането на офертата")
        task.update({"active": True, "inactive_reason": None, "restored_by": user["id"],
                     "restored_at": now})
        action = "schedule.task.restore"
    out = await recompute(tenant, schedule, session, tasks=tasks, expected_revision=expected)
    after = next(t for t in out["tasks"] if t["id"] == task_id)
    await audit(session, user, action=action, entity_type="schedule_task", entity_id=task_id,
                reason=reason, key=key, source_flow=SOURCE_FLOW,
                diff={"project_id": project_id, "active_after": active,
                      "inactive_reason_after": after.get("inactive_reason"),
                      "revision_after": schedule["revision"],
                      "plan_after": {k: out["plan"][k] for k in ("start", "finish",
                                                                  "duration_workdays")}})
    return {"revision": schedule["revision"], "current_plan": out["plan"],
            "task": _task_answer(after)}


async def update_settings(tenant, user, project_id: str, body: Dict[str, Any], session,
                          key: str) -> Dict[str, Any]:
    """The project start date of the schedule; everything moves with it."""
    schedule = await schedule_or_404(tenant, project_id, session)
    expected = _check_revision(schedule, body.get("expected_revision"))
    d = cal.parse_date(body.get("project_start")) if isinstance(body.get("project_start"), str) else None
    if not cal.in_range(d):
        raise refuse(400, "INVALID_DATE", "Невалидна начална дата")
    before = schedule.get("project_start")
    schedule["project_start"] = cal.next_workday(d).isoformat()
    out = await recompute(tenant, schedule, session, expected_revision=expected,
                          extra_set={"project_start": schedule["project_start"]})
    await audit(session, user, action="schedule.settings.update", entity_type="project_schedule",
                entity_id=schedule["id"], reason=body.get("reason"), key=key,
                source_flow=SOURCE_FLOW,
                diff={"project_id": project_id, "before": {"project_start": before},
                      "after": {"project_start": schedule["project_start"]},
                      "revision_after": schedule["revision"]})
    return {"revision": schedule["revision"], "current_plan": out["plan"]}


async def auto_order(tenant, user, project_id: str, body: Dict[str, Any], session,
                     key: str) -> Dict[str, Any]:
    """„Подреди автоматично“: every task returns to the automatic order — manual links,
    starts and durations are cleared (crew, type and zone stay)."""
    schedule = await schedule_or_404(tenant, project_id, session)
    expected = _check_revision(schedule, body.get("expected_revision"))
    tasks = await tenant.schedule_tasks.find({"project_id": project_id}, {"_id": 0},
                                             session=session).to_list(5000)
    cleared = 0
    for t in tasks:
        if t.get("deps_source") == "manual" or t.get("pinned_start") or t.get("duration_override_days"):
            cleared += 1
        t.update({"deps_source": "auto", "pinned_start": None, "duration_override_days": None,
                  "effort_input": None, "person_days_input": None})
    out = await recompute(tenant, schedule, session, tasks=tasks, expected_revision=expected)
    await audit(session, user, action="schedule.auto_order", entity_type="project_schedule",
                entity_id=schedule["id"], reason=body.get("reason"), key=key,
                source_flow=SOURCE_FLOW,
                diff={"project_id": project_id, "tasks_reset": cleared,
                      "revision_after": schedule["revision"]})
    return {"revision": schedule["revision"], "current_plan": out["plan"], "tasks_reset": cleared}


# ═══════════════════════════════════════════════════════════════════════ baseline
async def create_baseline(tenant, user, project_id: str, reason: str, body: Dict[str, Any],
                          session, key: str) -> Dict[str, Any]:
    """„Запиши като базов план“: an immutable snapshot of the current plan, numbered per
    project, with the reason and the author. The current plan stays separate and keeps
    changing; the baseline never does (FLOW-027)."""
    schedule = await schedule_or_404(tenant, project_id, session)
    # the baseline is a snapshot of the plan the manager SAW: a stale screen → 409
    _check_revision(schedule, body.get("expected_revision"))
    tasks = await tenant.schedule_tasks.find({"project_id": project_id, "active": True},
                                             {"_id": 0}, session=session).to_list(5000)
    if not tasks:
        raise refuse(409, "EMPTY_SCHEDULE", "Графикът няма задачи — няма какво да се запише")
    offers = await offer_lines(tenant, project_id, session)
    last = await tenant.schedule_baselines.find(
        {"project_id": project_id}, {"_id": 0, "version_no": 1},
        session=session).sort("version_no", -1).to_list(1)
    version_no = (last[0]["version_no"] if last else 0) + 1
    now = now_iso()
    snap_tasks = []
    for t in sorted(tasks, key=lambda x: (x.get("current_start") or "", x.get("sort_key") or "")):
        line = _line_of(offers, t)
        snap_tasks.append({
            "task_id": t["id"], "source": t.get("source"),
            "activity_name": line.get("activity_name") or t.get("name"), "qty": line.get("qty"),
            "unit": line.get("unit"), "work_type_id": t.get("work_type_id"),
            "planned_hours": t.get("planned_hours"), "crew_size": t.get("crew_size"),
            "duration_days": t.get("duration_days"), "start": t.get("current_start"),
            "finish": t.get("current_finish"), "critical": t.get("critical"),
            "predecessors": t.get("predecessors") or []})
    plan = schedule.get("current_plan") or {}
    baseline = {"id": str(uuid.uuid4()), "project_id": project_id, "schedule_id": schedule["id"],
                "version_no": version_no, "reason": reason, "created_at": now,
                "created_by": user["id"], "schedule_revision": schedule.get("revision"),
                "project_start": schedule.get("project_start"),
                "start": plan.get("start"), "finish": plan.get("finish"),
                "duration_workdays": plan.get("duration_workdays"),
                "task_count": len(snap_tasks), "immutable": True,
                "snapshot": {"tasks": snap_tasks, "current_plan": plan}}
    await tenant.schedule_baselines.insert_one(dict(baseline), session=session)
    summary = {"id": baseline["id"], "version_no": version_no, "created_at": now,
               "start": baseline["start"], "finish": baseline["finish"]}
    # the schedule only points to its latest baseline; its revision is not advanced — the
    # current plan did not change
    await tenant.project_schedules.update_one(
        {"id": schedule["id"]}, {"$set": {"latest_baseline": summary},
                                 "$inc": {"baseline_count": 1}}, session=session)
    await audit(session, user, action="schedule.baseline.create",
                entity_type="schedule_baseline", entity_id=baseline["id"], reason=reason,
                key=key, source_flow=SOURCE_FLOW,
                diff={"project_id": project_id, "version_no": version_no,
                      "schedule_revision": schedule.get("revision"), "task_count": len(snap_tasks),
                      "start": baseline["start"], "finish": baseline["finish"]})
    baseline.pop("_id", None)
    return {k: v for k, v in baseline.items() if k != "snapshot"}


# ═══════════════════════════════════════════════════════════════════════ catalog writes
async def create_work_type(tenant, user, fields: Dict[str, Any], session, key: str):
    await ensure_catalog(tenant, user, session)
    data = check_type_fields(fields, creating=True)
    rows = await list_work_types(tenant, session)
    if any((t.get("name") or "").lower() == data["name"].lower() for t in rows):
        raise refuse(409, "WORK_TYPE_EXISTS", "Тип с това име вече има")
    now = now_iso()
    doc = {"id": str(uuid.uuid4()), "code": None, **data, "created_at": now,
           "created_by": user["id"], "updated_at": now, "updated_by": user["id"]}
    await tenant.schedule_work_types.insert_one(dict(doc), session=session)
    await audit(session, user, action="schedule.work_type.create", entity_type="schedule_work_type",
                entity_id=doc["id"], reason=None, key=key, source_flow=SOURCE_FLOW,
                diff={"after": data})
    doc.pop("_id", None)
    return doc


async def update_work_type(tenant, user, type_id: str, fields: Dict[str, Any], session, key: str):
    current = await resolve_type_id(tenant, user, session, type_id)
    data = check_type_fields(fields, creating=False)
    if not data:
        raise refuse(400, "NOTHING_TO_CHANGE", "Няма промяна")
    if "name" in data:
        rows = await list_work_types(tenant, session)
        if any(t["id"] != current["id"] and (t.get("name") or "").lower() == data["name"].lower()
               for t in rows):
            raise refuse(409, "WORK_TYPE_EXISTS", "Тип с това име вече има")
    before = {k: current.get(k) for k in data}
    now = now_iso()
    await tenant.schedule_work_types.update_one(
        {"id": current["id"]}, {"$set": {**data, "updated_at": now, "updated_by": user["id"]}},
        session=session)
    await audit(session, user, action="schedule.work_type.update", entity_type="schedule_work_type",
                entity_id=current["id"], reason=fields.get("reason"), key=key,
                source_flow=SOURCE_FLOW, diff={"before": before, "after": data})
    return {**current, **data, "updated_at": now, "updated_by": user["id"]}


def plain_types(types: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [_strip(dict(t)) for t in types]
