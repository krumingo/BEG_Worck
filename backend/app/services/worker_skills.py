"""
Р171 (Krum, 07.12.2026; FLOW-048 §5) — „Умения“: what each worker can do, with a level in %.

Source of truth (CLAUDE.md §14):

* ``skill_work_types``    — the tenant's catalog „Типове работа“ for skills: code, name,
  keywords (plain words that classify report activity text — never a regex), sort, generic
  (classifies only what no craft type matched), active. Seeded once per
  tenant with the 24 types of Р171 on the FIRST write (before that, the default catalog is shown
  virtually, ids ``default:<code>``). A type is renamed / edited / deactivated, never deleted.
* ``worker_skills``       — the CONFIRMED level (0–100 %) of one worker for one work type. One
  record per (tenant, worker, type); removal = ``active: false``. This is what counts.
* ``worker_skill_history`` — append-only: every create / level change / removal, with who, when,
  old → new and the required reason. The canonical AuditEvent is written in the same
  transaction.

The SUGGESTION (:func:`suggest_levels`) is read-only: it classifies the worker's APPROVED report
lines (``employee_daily_reports`` through ``report_normalizer`` — the activity text is
``smr_type`` / old-format ``work_description``) by the catalog keywords and turns the hours into
a %. It never writes a level: FLOW-048 §5 — „Skill Matrix се одобрява и променя ръчно от Крум …
история … не променят автоматично Skill Matrix“.

The worker id is the employee card's id: ``users.id`` (``/employees/:userId``).
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from app.services.project_lifecycle import audit, now_iso, refuse, require_reason

SOURCE_FLOW = "FLOW-048"

# ═══════════════════════════════════════════════════════════ the suggestion formula (Р171)
# Р171 (Krum, 07.12.2026): suggested % = min(100, round(hours / 400 × 100)) over the APPROVED
# reports of the last 24 months; when the last report of that type is older than 12 months the %
# is multiplied by 2/3 (rounded). Change these here only — nowhere else repeats them.
SKILL_FULL_HOURS = 400            # hours of approved work of one type that suggest 100 %
SKILL_LOOKBACK_MONTHS = 24        # only reports of the last 24 months count
SKILL_STALE_AFTER_MONTHS = 12     # last report of the type older than this → decay
SKILL_STALE_FACTOR = (2, 3)       # … the % × 2/3
SKILL_MAX_LEVEL = 100

# ═══════════════════════════════════════════════════════════ the default catalog (Р171)
#: code, name, keywords, generic.
#: A keyword is a plain word or phrase (no regex — PR #106 review), matched case-insensitively
#: at the START of a word: „шпакл“ finds „Шпакловка“, never „Изшпакл…“. In double quotes it must
#: be the whole word: „"вик"“ finds „ВиК“, not „Виктор“.
#: Classification: the CRAFT types first (in catalog order), the GENERIC ones („Управление/офис“,
#: „Доставка/транспорт“, „Склад“, „Монтажи“, „Общи работи“) only when no craft matched — so
#: „Доставка и монтаж на гипсокартон“ is drywall, „Шпакловка офис“ is skim.
DEFAULT_WORK_TYPES: Tuple[Tuple[str, str, Tuple[str, ...], bool], ...] = (
    ("rent_people", "Под наем (хора)", ("под наем",), False),
    ("management", "Управление/офис",
     ("офис", "управлен", "сметк", "оферт", "снабд", "администрат", "бюджет"), True),
    ("delivery", "Доставка/транспорт",
     ("доставк", "превоз", "транспорт", '"кола"', '"коли"', "шофьор", "курс", "материал"), True),
    ("warehouse", "Склад", ("склад",), True),
    ("demolition", "Демонтаж/къртене", ("демонт", "разбив", "къртен", "извозв"), False),
    ("fire_stopping", "Пожарни преминавания", ("пожар",), False),
    ("waterproofing", "Хидроизолация", ("хидроизол",), False),
    ("insulation_facade", "Топлоизолация/фасада",
     ("топлоизол", "изолац", "шумоизол", "звукоизол", "фасад", "xps", "eps", "стрех"), False),
    ("stone", "Камък", ("камък", "камъни", '"каменна облицовка"', "каменни"), False),
    ("skim", "Шпакловка", ("шпакл", "шкурен", "шлайф", '"q2"', '"q3"'), False),
    ("paint", "Боя", ("боя", "бояд", "латекс", "грунд"), False),
    ("plaster", "Мазилка", ("мазилк", "орнамент", "микроцимент"), False),
    ("tiles", "Плочки",
     ("плочк", "пкочк", "фаянс", "гранитогр", "фуг", "теракот", "первази"), False),
    ("drywall", "Гипсокартон/сухо",
     ("гипсокарт", '"гк"', "окачен", "растер", "обшивк", "таван", "профил", "шитрок",
      "куфар"), False),
    ("masonry", "Зидария", ("зидари", "итонг", "тухл", "зида"), False),
    ("screed", "Замазка", ("замазк", "стъпал"), False),
    ("yard", "Двор/ограда/планировка", ("оград", "планировк", "навес", "двор"), False),
    ("formwork_concrete", "Кофраж/бетон",
     ("кофраж", "бетон", "арматур", "армир", "фундамент", '"основи"'), False),
    ("plumbing", "ВиК",
     ('"вик"', '"в и к"', "водопр", "канализ", "сифон", "бойлер", "санитар", "тоалет", "мивк",
      "тръб"), False),
    ("electrical", "Електро",
     ("електр", "ел.", "кабел", "контакт", "осветл", "ключ", "табло", "табла", "led"), False),
    ("windows_doors", "Дограма/врати", ("догра", "врат", "обръщан", "прозор"), False),
    ("installations", "Монтажи", ("монтаж",), True),
    ("cleaning", "Почистване", ("почист", "почиатв"), False),
    ("general", "Общи работи",
     ('"обща работа"', "общи", "общо", "помощ", "найлон", "подреждане"), True),
)

#: codes of the default GENERIC types — a stored default type without the ``generic`` field
#: (seeded before this field existed) is generic when its code is here
GENERIC_CODES = frozenset(code for code, _n, _k, generic in DEFAULT_WORK_TYPES if generic)

#: the bucket of activity text no type matches — shown, never stored as a skill
OTHER_LABEL = "Друго"
VIRTUAL_PREFIX = "default:"

MAX_NAME = 80
MAX_KEYWORDS = 40
MAX_KEYWORD_LEN = 60
MAX_NOTE = 500
MAX_SORT = 100000


# ═══════════════════════════════════════════════════════════ pure helpers (no database)
def default_catalog() -> List[Dict[str, Any]]:
    """The 24 Р171 types as records (without tenant / id), in the classification order."""
    return [{"code": code, "name": name, "keywords": list(keys), "sort": (i + 1) * 10,
             "generic": generic, "active": True, "is_default": True}
            for i, (code, name, keys, generic) in enumerate(DEFAULT_WORK_TYPES)]


def virtual_catalog() -> List[Dict[str, Any]]:
    """The default catalog before the tenant's first write (nothing stored)."""
    return [{"id": VIRTUAL_PREFIX + t["code"], **t} for t in default_catalog()]


def _round_half_up(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def months_back(day: date, months: int) -> date:
    """``day`` minus whole calendar months (the day clamped to the month's length)."""
    total = day.year * 12 + (day.month - 1) - months
    year, month = divmod(total, 12)
    month += 1
    if month == 12:
        last = 31
    else:
        last = (date(year, month + 1, 1) - date(year, month, 1)).days
    return date(year, month, min(day.day, last))


def suggested_percent(hours: Any, last_date: Optional[str], today: date) -> Tuple[int, bool]:
    """``(percent, stale)`` — Р171: min(100, round(hours / 400 × 100)); × 2/3 (rounded) when
    the last report of the type is older than 12 months. Rounding is half-up."""
    h = Decimal(str(hours or 0))
    if h <= 0:
        return 0, False
    pct = min(SKILL_MAX_LEVEL, _round_half_up(h * 100 / SKILL_FULL_HOURS))
    stale = False
    last = parse_day(last_date)
    if last is not None and last < months_back(today, SKILL_STALE_AFTER_MONTHS):
        num, den = SKILL_STALE_FACTOR
        pct = _round_half_up(Decimal(pct) * num / den)
        stale = True
    return pct, stale


def parse_day(value: Any) -> Optional[date]:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


#: what a keyword may hold: letters, digits, spaces and . - / + (no regex syntax at all)
_KEYWORD_TEXT = re.compile(r"[\w .\-/+]+")


def keyword_pattern(keyword: Any) -> Optional[str]:
    """The regex of ONE keyword, built only from escaped text (no user regex → no ReDoS):
    the keyword at the start of a word; in double quotes, the whole word. ``None`` when the
    keyword is not plain text (e.g. a regex left by an older catalog)."""
    if not isinstance(keyword, str):
        return None
    k = keyword.strip()
    whole = len(k) >= 2 and k[0] == '"' and k[-1] == '"'
    core = k[1:-1].strip() if whole else k
    if not core or len(core) > MAX_KEYWORD_LEN or not _KEYWORD_TEXT.fullmatch(core):
        return None
    body = r"\s+".join(re.escape(part) for part in core.split())
    return r"(?<!\w)" + body + (r"(?!\w)" if whole else "")


def is_generic(t: Dict[str, Any]) -> bool:
    """A generic type („Управление/офис“, „Доставка/транспорт“ …) only classifies text no craft
    type matched. A default type stored before the field existed is read by its code."""
    if "generic" in t:
        return bool(t.get("generic"))
    return bool(t.get("is_default")) and t.get("code") in GENERIC_CODES


def compile_types(types: Sequence[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Any]]:
    """The ACTIVE types in classification order — the craft types, then the generic ones, each
    by ``sort`` then name — with one compiled, case-insensitive pattern each. A type without a
    valid keyword never matches."""
    def order(t):
        return (is_generic(t), int(t.get("sort") or 0), str(t.get("name") or ""))
    out = []
    for t in sorted((t for t in types if t.get("active", True)), key=order):
        parts = [p for p in (keyword_pattern(k) for k in t.get("keywords") or []) if p]
        if parts:
            out.append((t, re.compile("|".join("(?:%s)" % p for p in parts), re.IGNORECASE)))
    return out


def classify(text: Any, compiled: Sequence[Tuple[Dict[str, Any], Any]]) -> Optional[Dict[str, Any]]:
    """The first type (crafts before generic ones) whose keywords match ``text``
    (``None`` = „Друго“)."""
    s = str(text or "")
    if not s.strip():
        return None
    for t, pattern in compiled:
        if pattern.search(s):
            return t
    return None


def aggregate(lines: Sequence[Dict[str, Any]], types: Sequence[Dict[str, Any]],
              today: date) -> Dict[str, Any]:
    """Hours, last date and suggested % per type from report lines (already APPROVED and in
    the window). ``other`` — the hours no type matched („Друго“)."""
    compiled = compile_types(types)
    per: Dict[str, Dict[str, Any]] = {}
    other = {"hours": Decimal(0), "lines": 0, "last_date": None}
    for ln in lines:
        try:
            hours = Decimal(str(ln.get("hours") or 0))
        except ArithmeticError:            # junk hours in an old report → the line is skipped
            continue
        if not hours.is_finite() or hours <= 0:
            continue
        day = ln.get("date")
        day = day[:10] if isinstance(day, str) else ""
        t = classify(ln.get("smr_type"), compiled)
        bucket = other if t is None else per.setdefault(t["id"], {
            "work_type_id": t["id"], "code": t.get("code"), "name": t.get("name"),
            "hours": Decimal(0), "lines": 0, "last_date": None})
        bucket["hours"] += hours
        bucket["lines"] += 1
        if day and (bucket["last_date"] is None or day > bucket["last_date"]):
            bucket["last_date"] = day
    items = []
    for b in per.values():
        pct, stale = suggested_percent(b["hours"], b["last_date"], today)
        items.append({**b, "hours": float(round(b["hours"], 2)), "suggested_percent": pct,
                      "stale": stale})
    items.sort(key=lambda x: (-x["hours"], str(x["name"])))
    return {"items": items,
            "other": {"label": OTHER_LABEL, "hours": float(round(other["hours"], 2)),
                      "lines": other["lines"], "last_date": other["last_date"]}}


def formula() -> Dict[str, Any]:
    return {"full_hours": SKILL_FULL_HOURS, "lookback_months": SKILL_LOOKBACK_MONTHS,
            "stale_after_months": SKILL_STALE_AFTER_MONTHS,
            "stale_factor": "%d/%d" % SKILL_STALE_FACTOR, "decision": "Р171"}


# ═══════════════════════════════════════════════════════════ validation
def check_level(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise refuse(400, "INVALID_LEVEL", "Нивото е цяло число от 0 до 100")
    if isinstance(value, float):
        if not value.is_integer():
            raise refuse(400, "INVALID_LEVEL", "Нивото е цяло число от 0 до 100")
        value = int(value)
    if value < 0 or value > SKILL_MAX_LEVEL:
        raise refuse(400, "INVALID_LEVEL", "Нивото е цяло число от 0 до 100")
    return value


def check_note(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > MAX_NOTE:
        raise refuse(400, "INVALID_NOTE", "Бележката е текст до %d знака" % MAX_NOTE)
    return value.strip()


def check_keywords(value: Any) -> List[str]:
    """Plain words / phrases only (letters, digits, spaces, . - / +; optionally in double quotes
    for a whole word) — a regex is refused, so no keyword can stall the server (ReDoS)."""
    if not isinstance(value, list) or len(value) > MAX_KEYWORDS:
        raise refuse(400, "INVALID_KEYWORDS",
                     "Ключовите думи са списък (до %d)" % MAX_KEYWORDS)
    out: List[str] = []
    for k in value:
        if not isinstance(k, str) or keyword_pattern(k) is None:
            raise refuse(400, "INVALID_KEYWORDS",
                         "Ключова дума: само букви, цифри, интервал и . - / + (до %d знака; "
                         "в кавички — цяла дума): %s" % (MAX_KEYWORD_LEN, str(k)[:60]))
        if k.strip() not in out:
            out.append(k.strip())
    return out


def check_type_fields(fields: Dict[str, Any], *, creating: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if creating or "name" in fields:
        name = fields.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_NAME:
            raise refuse(400, "INVALID_NAME", "Името е задължително (до %d знака)" % MAX_NAME)
        out["name"] = name.strip()
    if creating or "keywords" in fields:
        out["keywords"] = check_keywords(fields.get("keywords", []))
    if "sort" in fields:
        s = fields["sort"]
        if isinstance(s, bool) or not isinstance(s, int) or not 0 <= s <= MAX_SORT:
            raise refuse(400, "INVALID_SORT", "Редът е цяло число от 0 до %d" % MAX_SORT)
        out["sort"] = s
    if "generic" in fields:
        if not isinstance(fields["generic"], bool):
            raise refuse(400, "INVALID_GENERIC", "generic е да/не")
        out["generic"] = fields["generic"]
    if "active" in fields:
        if not isinstance(fields["active"], bool):
            raise refuse(400, "INVALID_ACTIVE", "active е да/не")
        if creating and fields["active"] is False:
            raise refuse(400, "INVALID_ACTIVE", "Нов тип е активен")
        out["active"] = fields["active"]
    return out


# ═══════════════════════════════════════════════════════════ database
_indexed: set = set()


async def ensure_indexes(db) -> None:
    """Unique backstops, created once per database before the first write (never inside a
    transaction): one type code per tenant, one skill record per (tenant, worker, type)."""
    key = db.name
    if key in _indexed:
        return
    await db.skill_work_types.create_index(
        [("org_id", 1), ("code", 1)], unique=True, name="r171_skill_type_code")
    await db.worker_skills.create_index(
        [("org_id", 1), ("worker_id", 1), ("work_type_id", 1)], unique=True,
        name="r171_skill_per_worker_type")
    await db.worker_skill_history.create_index(
        [("org_id", 1), ("worker_id", 1), ("at", -1)], name="r171_skill_history_by_worker")
    _indexed.add(key)


def _strip(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if doc is None:
        return None
    doc = dict(doc)
    doc.pop("_id", None)
    return doc


async def stored_types(tenant, session=None) -> List[Dict[str, Any]]:
    kw = {} if session is None else {"session": session}
    rows = await tenant.skill_work_types.find({}, {"_id": 0}, **kw).to_list(None)
    rows.sort(key=lambda t: (int(t.get("sort") or 0), str(t.get("name") or "")))
    return rows


async def catalog(tenant) -> Tuple[List[Dict[str, Any]], bool]:
    """``(types, seeded)`` — the stored catalog, or the virtual default one."""
    rows = await stored_types(tenant)
    if not rows:
        return virtual_catalog(), False
    return [{**t, "generic": is_generic(t)} for t in rows], True


async def ensure_catalog(tenant, user, session, key: str) -> List[Dict[str, Any]]:
    """Seed the 24 default types once per tenant (idempotent: nothing when any type exists;
    the unique ``(org_id, code)`` index stops a parallel second seed)."""
    rows = await stored_types(tenant, session)
    if rows:
        return rows
    now = now_iso()
    docs = [{"id": str(uuid.uuid4()), **t, "created_at": now, "created_by": user["id"],
             "updated_at": now, "updated_by": user["id"]} for t in default_catalog()]
    await tenant.skill_work_types.insert_many([dict(d) for d in docs], session=session)
    await audit(session, user, action="skills.work_types.seed", entity_type="skill_work_type",
                entity_id="catalog", reason="Р171: начален каталог „Типове работа“",
                key=key, source_flow=SOURCE_FLOW,
                diff={"seeded_codes": [d["code"] for d in docs]})
    return [_strip(d) for d in docs]


async def resolve_type(tenant, user, session, key: str, type_id: str) -> Dict[str, Any]:
    """A type of THIS tenant by id; a virtual ``default:<code>`` id seeds the catalog first."""
    rows = await ensure_catalog(tenant, user, session, key)
    if isinstance(type_id, str) and type_id.startswith(VIRTUAL_PREFIX):
        code = type_id[len(VIRTUAL_PREFIX):]
        hit = next((t for t in rows if t.get("code") == code), None)
    else:
        hit = next((t for t in rows if t.get("id") == type_id), None)
    if hit is None:
        raise refuse(404, "WORK_TYPE_NOT_FOUND", "Няма такъв тип работа")
    return hit


async def create_type(tenant, user, fields: Dict[str, Any], session, key: str):
    data = check_type_fields(fields, creating=True)
    reason = require_reason(fields.get("reason"))        # PR #106 review: like the levels
    rows = await ensure_catalog(tenant, user, session, key)
    if any((t.get("name") or "").lower() == data["name"].lower() for t in rows):
        raise refuse(409, "WORK_TYPE_EXISTS", "Тип с това име вече има")
    data.setdefault("sort", max([int(t.get("sort") or 0) for t in rows] + [0]) + 10)
    now = now_iso()
    doc = {"id": str(uuid.uuid4()), "code": "custom_" + uuid.uuid4().hex[:10], "active": True,
           "generic": False, "is_default": False, **data, "created_at": now, "created_by": user["id"],
           "updated_at": now, "updated_by": user["id"]}
    await tenant.skill_work_types.insert_one(dict(doc), session=session)
    await audit(session, user, action="skills.work_type.create", entity_type="skill_work_type",
                entity_id=doc["id"], reason=reason, key=key,
                source_flow=SOURCE_FLOW, diff={"after": data})
    return _strip(doc)


async def update_type(tenant, user, type_id: str, fields: Dict[str, Any], session, key: str):
    data = check_type_fields(fields, creating=False)
    reason = require_reason(fields.get("reason"))        # PR #106 review: like the levels
    current = await resolve_type(tenant, user, session, key, type_id)
    if "generic" in data and "generic" not in current:
        current = {**current, "generic": is_generic(current)}
    data = {k: v for k, v in data.items() if current.get(k) != v}
    if not data:
        raise refuse(400, "NOTHING_TO_CHANGE", "Няма промяна")
    if "name" in data:
        rows = await stored_types(tenant, session)
        if any(t["id"] != current["id"] and (t.get("name") or "").lower() == data["name"].lower()
               for t in rows):
            raise refuse(409, "WORK_TYPE_EXISTS", "Тип с това име вече има")
    before = {k: current.get(k) for k in data}
    now = now_iso()
    await tenant.skill_work_types.update_one(
        {"id": current["id"]}, {"$set": {**data, "updated_at": now, "updated_by": user["id"]}},
        session=session)
    await audit(session, user, action="skills.work_type.update", entity_type="skill_work_type",
                entity_id=current["id"], reason=reason, key=key,
                source_flow=SOURCE_FLOW, diff={"before": before, "after": data})
    return {**current, **data, "updated_at": now, "updated_by": user["id"]}


async def require_worker(tenant, worker_id: str) -> Dict[str, Any]:
    """The worker is a user of THIS tenant (another tenant's id → 404)."""
    w = await tenant.users.find_one({"id": worker_id},
                                    {"_id": 0, "id": 1, "first_name": 1, "last_name": 1})
    if not w:
        raise refuse(404, "WORKER_NOT_FOUND", "Няма такъв служител")
    return w


def _actor_name(user: Dict[str, Any]) -> str:
    name = ("%s %s" % (user.get("first_name") or "", user.get("last_name") or "")).strip()
    return name or user.get("name") or user.get("email") or user.get("id") or ""


async def _history(tenant, user, session, key, *, worker_id, wtype, skill_id, action,
                   old_level, new_level, old_note, new_note, reason):
    now = now_iso()
    row = {"id": str(uuid.uuid4()), "worker_id": worker_id, "work_type_id": wtype["id"],
           "work_type_name": wtype.get("name"), "skill_id": skill_id, "action": action,
           "old_level": old_level, "new_level": new_level, "old_note": old_note,
           "new_note": new_note, "reason": reason, "by": user["id"],
           "by_name": _actor_name(user), "at": now, "idempotency_key": key}
    await tenant.worker_skill_history.insert_one(dict(row), session=session)
    await audit(session, user, action="worker_skill." + action, entity_type="worker_skill",
                entity_id=skill_id, reason=reason, key=key, source_flow=SOURCE_FLOW,
                diff={"worker_id": worker_id, "work_type_id": wtype["id"],
                      "level": {"old": old_level, "new": new_level},
                      "note": {"old": old_note, "new": new_note}})
    return _strip(row)


async def set_skill(tenant, user, worker_id: str, type_id: str, fields: Dict[str, Any],
                    session, key: str) -> Dict[str, Any]:
    """Create, change or re-activate the CONFIRMED level of one worker for one type."""
    level = check_level(fields.get("level"))
    reason = require_reason(fields.get("reason"))
    note_given = "note" in fields
    note = check_note(fields.get("note"))
    await require_worker(tenant, worker_id)
    wtype = await resolve_type(tenant, user, session, key, type_id)
    current = await tenant.worker_skills.find_one(
        {"worker_id": worker_id, "work_type_id": wtype["id"]}, {"_id": 0}, session=session)
    now = now_iso()
    if current is None:
        if not wtype.get("active", True):
            raise refuse(409, "WORK_TYPE_INACTIVE", "Типът работа е деактивиран")
        doc = {"id": str(uuid.uuid4()), "worker_id": worker_id, "work_type_id": wtype["id"],
               "level": level, "note": note, "active": True, "created_at": now,
               "created_by": user["id"], "updated_at": now, "updated_by": user["id"],
               "version": 1}
        await tenant.worker_skills.insert_one(dict(doc), session=session)
        action, old_level, old_note = "create", None, None
    else:
        was_active = current.get("active", True)
        if not was_active and not wtype.get("active", True):
            raise refuse(409, "WORK_TYPE_INACTIVE", "Типът работа е деактивиран")
        new_note = note if note_given else (current.get("note") or "")
        if was_active and current.get("level") == level and (current.get("note") or "") == new_note:
            raise refuse(400, "NOTHING_TO_CHANGE", "Нивото и бележката са същите")
        action = "update" if was_active else "reactivate"
        old_level = current.get("level") if was_active else None
        old_note = current.get("note") if was_active else None
        note = new_note
        version = int(current.get("version") or 1) + 1
        await tenant.worker_skills.update_one(
            {"id": current["id"]},
            {"$set": {"level": level, "note": note, "active": True, "updated_at": now,
                      "updated_by": user["id"], "version": version}}, session=session)
        doc = {**current, "level": level, "note": note, "active": True, "updated_at": now,
               "updated_by": user["id"], "version": version}
    hist = await _history(tenant, user, session, key, worker_id=worker_id, wtype=wtype,
                          skill_id=doc["id"], action=action, old_level=old_level,
                          new_level=level, old_note=old_note, new_note=note, reason=reason)
    return {"skill": {**_strip(doc), "work_type_name": wtype.get("name")}, "history": hist}


async def remove_skill(tenant, user, worker_id: str, type_id: str, fields: Dict[str, Any],
                       session, key: str) -> Dict[str, Any]:
    """Removal = ``active: false`` (never a delete), with a reason and a history row."""
    reason = require_reason(fields.get("reason"))
    await require_worker(tenant, worker_id)
    wtype = await resolve_type(tenant, user, session, key, type_id)
    current = await tenant.worker_skills.find_one(
        {"worker_id": worker_id, "work_type_id": wtype["id"]}, {"_id": 0}, session=session)
    if current is None or not current.get("active", True):
        raise refuse(404, "SKILL_NOT_FOUND", "Работникът няма потвърдено такова умение")
    now = now_iso()
    version = int(current.get("version") or 1) + 1
    await tenant.worker_skills.update_one(
        {"id": current["id"]},
        {"$set": {"active": False, "updated_at": now, "updated_by": user["id"],
                  "version": version}}, session=session)
    hist = await _history(tenant, user, session, key, worker_id=worker_id, wtype=wtype,
                          skill_id=current["id"], action="remove",
                          old_level=current.get("level"), new_level=None,
                          old_note=current.get("note"), new_note=None, reason=reason)
    return {"skill": {**current, "active": False, "updated_at": now, "version": version,
                      "work_type_name": wtype.get("name")}, "history": hist}


async def list_skills(tenant, worker_id: str, types: Sequence[Dict[str, Any]]):
    names = {t["id"]: t for t in types}
    rows = await tenant.worker_skills.find({"worker_id": worker_id, "active": True},
                                           {"_id": 0}).to_list(None)
    out = []
    for r in rows:
        t = names.get(r.get("work_type_id")) or {}
        out.append({**r, "work_type_name": t.get("name"), "work_type_code": t.get("code"),
                    "work_type_active": t.get("active", True), "sort": t.get("sort", 0)})
    out.sort(key=lambda r: (int(r.get("sort") or 0), str(r.get("work_type_name") or "")))
    return out


async def list_history(tenant, worker_id: str, limit: int = 500):
    rows = await tenant.worker_skill_history.find(
        {"worker_id": worker_id}, {"_id": 0, "idempotency_key": 0}).to_list(None)
    rows.sort(key=lambda r: str(r.get("at") or ""), reverse=True)
    return rows[:limit]


#: the business day is Bulgaria's (DST-aware), not the UTC one
LOCAL_TZ = ZoneInfo("Europe/Sofia")


def _today() -> date:
    return datetime.now(LOCAL_TZ).date()


async def suggest_levels(tenant, worker_id: str, types: Sequence[Dict[str, Any]],
                         today: Optional[date] = None) -> Dict[str, Any]:
    """Read-only: the suggested % per type from the worker's APPROVED report lines of the last
    24 months. Writes nothing."""
    from app.services.report_normalizer import fetch_normalized_report_lines
    today = today or _today()
    date_from = months_back(today, SKILL_LOOKBACK_MONTHS).isoformat()
    lines = await fetch_normalized_report_lines(
        org_id=tenant.org_id, date_from=date_from, date_to=today.isoformat(),
        worker_id=worker_id, status_filter="APPROVED")
    lines = [ln for ln in lines if (ln.get("status") or "").upper() == "APPROVED"]
    out = aggregate(lines, types, today)
    out.update({"period": {"date_from": date_from, "date_to": today.isoformat()},
                "formula": formula(), "source": "employee_daily_reports (APPROVED)"})
    return out
