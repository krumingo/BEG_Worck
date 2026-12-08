"""
Е1 „График“ (Р170, FLOW-027) — the pure scheduling engine.

No database and no I/O: the service (``project_schedule``) reads the records, hands plain
dicts to these functions and writes back what they return. The tests check the engine
directly (CPM on a small example with a known result, the calendar, the norms).

* :data:`DEFAULT_WORK_TYPES` — the starting catalog „Типове работа“ (Р170). Each type has a
  technological order (``sequence_rank``) and a default overlap with its predecessor. Its
  ``avg_hourly_rate`` is kept as stored data but is NOT used any more (Р176): the rate of a
  task is the rate of its assigned people, else the company average (:func:`task_rate`).
* :func:`suggest_work_type` — a type for an offer line by keywords; only a suggestion, the
  manager changes it by hand.
* :func:`task_numbers` — norm → hours → duration: ``labor_hours_per_unit`` of the offer line;
  else (labor €/unit) ÷ (the rate of the assigned people, else the company average — Р176);
  duration = hours ÷ (crew × 8), whole working days, at least one.
* :func:`default_dependencies` — the automatic order: forward by ``sequence_rank``, each task
  after the tasks of the previous rank (same zone when both have one), with the overlap of
  its type.
* :func:`compute_cpm` — forward/backward pass on working-day indices: earliest and latest
  start/finish, total float, the critical path. FS and SS links with a lag in working days
  (negative = overlap) or an overlap in % of the predecessor's duration; an overlap also
  keeps the successor from finishing before its predecessor (finish-to-finish).
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

HOURS_PER_DAY = 8
DEP_TYPES = ("FS", "SS")
MAX_CREW = 200
MAX_LAG_DAYS = 365
MAX_DURATION_DAYS = 2000

# ═══════════════════════════════════════════════════════════════ the catalog (Р170)
#: code, name, sequence_rank, overlap kind ("percent" | "days"), overlap value, auto_link,
#: keywords (lower-case stems, Bulgarian and common Latin). ``auto_link = False``: the type is
#: not chained into the technological order (it runs from the project start; e.g. management).
DEFAULT_WORK_TYPES: Tuple[Tuple[str, str, int, str, float, bool, Tuple[str, ...]], ...] = (
    ("delivery", "Доставка/транспорт", 5, "percent", 0, True,
     ("доставк", "транспорт", "извозв", "превоз", "автокран", "товарен")),
    ("demolition", "Демонтаж/къртене", 10, "percent", 0, True,
     ("демонтаж", "къртене", "кърт", "разбиван", "премахван", "събаря")),
    ("formwork_concrete", "Кофраж/бетон", 20, "percent", 0, True,
     ("кофраж", "бетон", "армир", "арматур", "стомана")),
    ("masonry", "Зидария", 30, "percent", 0, True,
     ("зидар", "зидан", "тухл", "газобетон", "ytong", "итонг", "блокч")),
    ("plumbing", "ВиК", 40, "percent", 20, True,
     ("вик", "в и к", "водопровод", "канализ", "тръб", "смесител", "бойлер", "мивк",
      "тоалет", "казанч", "сифон", "клозет", "душ", "вана", "радиатор", "отоплен")),
    ("electrical", "Електро", 40, "percent", 20, True,
     ("електро", "ел.", "кабел", "контакт", "ключ", "осветл", "табло", "лампа",
      "луни", "проводник")),
    ("fire_stopping", "Пожарни преминавания", 45, "percent", 50, True,
     ("пожар", "огнезащит", "преминаван", "противопожар")),
    ("windows_doors", "Дограма/врати", 50, "percent", 30, True,
     ("дограм", "прозор", "врат", "pvc", "алуминиев", "витрин", "щор")),
    ("waterproofing", "Хидроизолация", 55, "percent", 0, True,
     ("хидроизол", "хидро изол", "битум", "мембран")),
    ("plaster", "Мазилка", 60, "percent", 20, True,
     ("мазилк", "мазане", "измазв", "вароцимент", "гипсова мазилка")),
    ("insulation_facade", "Топлоизолация/фасада", 62, "percent", 20, True,
     ("топлоизол", "фасад", "eps", "xps", "минерална вата", "каменна вата", "стиропор",
      "силикатна", "силиконова мазилка")),
    ("screed", "Замазка", 65, "percent", 0, True,
     ("замазк", "саморазлив", "изравнител")),
    ("drywall", "Гипсокартон/сухо", 70, "percent", 20, True,
     ("гипсокартон", "гк ", "гк-", "окачен", "сухо строител", "профил cw", "профил uw",
      "knauf", "кнауф", "сух")),
    ("skim", "Шпакловка", 80, "percent", 30, True,
     ("шпакл", "шпаклов", "гипсова шпакловка")),
    ("tiles", "Плочки", 85, "percent", 30, True,
     ("плочк", "фаянс", "теракот", "гранитогрес", "фугир", "лепило за плочки")),
    ("stone", "Камък", 87, "percent", 20, True,
     ("камък", "камен", "мрамор", "гранит", "травертин")),
    ("paint", "Боя", 90, "percent", 30, True,
     ("боя", "боядис", "латекс", "грунд", "оцветяв", "лак", "пръскан")),
    ("installations", "Монтажи", 92, "percent", 0, True,
     ("монтаж",)),
    ("yard", "Двор/ограда/планировка", 95, "percent", 0, True,
     ("двор", "оград", "планиров", "озелен", "паваж", "настилк", "тротоар", "бордюр")),
    ("cleaning", "Почистване", 98, "percent", 0, True,
     ("почист", "чистен", "извозване на отпадъ", "отпадъ")),
    ("general", "Общи работи", 0, "percent", 0, False, ("общи работи", "разни", "други")),
    ("management", "Управление/офис", 0, "percent", 0, False,
     ("управлен", "офис", "техническ ръковод", "координац", "надзор")),
)

#: the fallback type of a line no keyword matches
FALLBACK_CODE = "general"

#: Keyword matching order: the most specific first (e.g. „гранитогрес“ → Плочки before
#: „гранит“ → Камък; „демонтаж“ → Демонтаж before „монтаж“ → Монтажи).
_MATCH_ORDER = ("demolition", "tiles", "fire_stopping", "waterproofing", "insulation_facade",
                "drywall", "skim", "screed", "plaster", "masonry", "formwork_concrete",
                "plumbing", "electrical", "windows_doors", "stone", "paint", "yard", "cleaning",
                "delivery", "installations", "management", "general")


def default_catalog() -> List[Dict[str, Any]]:
    """The starting catalog as records (without tenant / id)."""
    return [{"code": code, "name": name, "sequence_rank": rank,
             "default_overlap": {"kind": kind, "value": value},
             "avg_hourly_rate": None, "auto_link": auto, "keywords": list(keys),
             "is_active": True}
            for code, name, rank, kind, value, auto, keys in DEFAULT_WORK_TYPES]


def _norm_text(text: Any) -> str:
    return " %s " % re.sub(r"\s+", " ", str(text or "").lower().replace("ѝ", "и"))


def suggest_work_type(line: Dict[str, Any], types: Sequence[Dict[str, Any]]) -> Tuple[Optional[str], str]:
    """``(work_type_id, source)`` for an offer line. ``source``: ``keyword`` (a keyword of an
    active type matched the name / type / note of the line), ``fallback`` (the „Общи работи“
    type) or ``none`` (the catalog has no active type at all).

    A keyword matches only at the START of a word: „ключ“ is not found in „включително“,
    „монтаж“ not in „демонтаж“, „кран“ not in „екран“. The offer's own default type „Общо“
    is not a signal and is ignored."""
    active = [t for t in types if t.get("is_active", True)]
    if not active:
        return None, "none"
    parts = [line.get("activity_name"), line.get("activity_subtype"), line.get("note")]
    if str(line.get("activity_type") or "").strip().lower() not in ("", "общо"):
        parts.append(line.get("activity_type"))
    text = _norm_text(" ".join(str(p or "") for p in parts))
    order = {c: i for i, c in enumerate(_MATCH_ORDER)}
    # a manager's own type (a code outside the default order) is tried first: it is more
    # specific than the defaults; then the defaults, the most specific first
    ranked = sorted(active, key=lambda t: (order.get(t.get("code"), -1), t.get("name") or ""))
    for t in ranked:
        for kw in t.get("keywords") or []:
            k = str(kw).lower().strip()
            if k and re.search(r"(?<![0-9a-zа-я])" + re.escape(k), text):
                return t["id"], "keyword"
    fb = next((t for t in active if t.get("code") == FALLBACK_CODE), None)
    if fb is not None:
        return fb["id"], "fallback"
    return active[0]["id"], "fallback"


# ═══════════════════════════════════════════════════════════════════ norms and duration
def _num(value: Any) -> Optional[float]:
    """A finite number, or None. A text is read the Bulgarian way too: „12,5“ = 12.5,
    „1 234,5“ / „1.234,5“ = 1234.5 (the last separator is the decimal one)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip().replace("\u00a0", "").replace(" ", "")
        if "," in text:
            if "." in text and text.rfind(".") > text.rfind(","):
                text = text.replace(",", "")                     # 1,234.5
            else:
                text = text.replace(".", "").replace(",", ".")   # 1.234,5 / 12,5
        value = text
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def line_qty(line: Dict[str, Any]) -> Tuple[Optional[float], str]:
    """``(qty, status)`` of an offer line: ``ok`` (a number ≥ 0), ``missing`` (empty) or
    ``invalid`` (not a number, or negative). Only an ``ok`` quantity gives hours."""
    raw = line.get("qty")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, "missing"
    q = _num(raw)
    if q is None or q < 0:
        return None, "invalid"
    return q, "ok"


#: where the rate of a task comes from (Р176): its assigned people, the company average, none
RATE_ASSIGNED, RATE_COMPANY, RATE_NONE = "assigned", "company", "none"
NORM_FROM_RATE = {RATE_ASSIGNED: "worker_rate", RATE_COMPANY: "company_rate"}


def task_rate(assignee_ids: Sequence[str], worker_rates: Dict[str, float],
              company_rate: Optional[float]) -> Tuple[Optional[float], str]:
    """``(rate €/h, rate_source)`` of a task (Р176, Крум 08.12.2026): „зависи от назначения
    човек — ако няма назначен, средната за фирмата“.

    The simple mean of the rates > 0 of the assigned people (``assigned``); with nobody
    assigned, or nobody assigned having a rate, the company average (``company``); else
    ``none``. ``worker_rates`` / ``company_rate`` are read once per recalculation through
    the single source ``services.resolve_hourly_rate``."""
    known = [worker_rates[a] for a in assignee_ids or [] if (worker_rates.get(a) or 0) > 0]
    if known:
        return round(sum(known) / len(known), 4), RATE_ASSIGNED
    if company_rate is not None and company_rate > 0:
        return company_rate, RATE_COMPANY
    return None, RATE_NONE


def task_numbers(line: Dict[str, Any], rate: Optional[float], rate_source: str, crew_size: int,
                 duration_override: Optional[int] = None) -> Dict[str, Any]:
    """Norm, planned hours and duration of one task.

    ``norm_source``: ``offer`` (``labor_hours_per_unit`` of the line — always first),
    ``worker_rate`` / ``company_rate`` ((labor €/unit) ÷ the rate of the assigned people /
    the company average, :func:`task_rate`) or ``missing`` (no hours on the line and no rate
    or no labor price — the duration is one day and the screen marks it; nothing is
    invented). ``rate_eur_h`` is the rate actually used (money: hidden without the finance
    right); ``norm_basis`` (assigned / company / none) says where it came from — not
    ``rate_*``: SEC-02 reads every ``rate_*`` key as money, and this one stays visible. A
    quantity that is empty, not a number or negative gives no hours either (``qty_status`` ``missing`` / ``invalid``) — never a
    silent 0 or negative hours. A manual duration (a stretched bar) wins over the computed
    one and is marked ``duration_source = manual``."""
    qty, qty_status = line_qty(line)
    norm = _num(line.get("labor_hours_per_unit"))
    source, used_rate, used_source = None, None, RATE_NONE
    if norm is not None and norm > 0:
        source = "offer"
    else:
        labor = _num(line.get("labor_unit_cost"))
        if labor is not None and labor > 0 and rate is not None and rate > 0 \
                and rate_source in NORM_FROM_RATE:
            norm, source = labor / rate, NORM_FROM_RATE[rate_source]
            used_rate, used_source = round(rate, 2), rate_source
        else:
            norm, source = None, "missing"
    hours = round(qty * norm, 2) if norm is not None and qty is not None else None
    crew = max(1, int(crew_size or 1))
    computed = max(1, math.ceil(hours / (crew * HOURS_PER_DAY) - 1e-9)) if hours else 1
    if duration_override:
        duration, dsource = int(duration_override), "manual"
    else:
        duration, dsource = computed, ("computed" if hours else "minimum")
    return {"norm_hours_per_unit": round(norm, 4) if norm is not None else None,
            "norm_source": source, "planned_hours": hours, "crew_size": crew,
            "computed_duration_days": computed, "duration_days": duration,
            "duration_source": dsource, "qty_status": qty_status,
            "rate_eur_h": used_rate, "norm_basis": used_source}


def days_from_person_days(person_days: float, crew_size: int) -> int:
    """Р177: work entered in person-days → whole working days for the crew,
    ⌈person-days ÷ people⌉, at least one."""
    crew = max(1, int(crew_size or 1))
    return max(1, math.ceil(float(person_days) / crew - 1e-9))


def suggested_crew(hours: Optional[float]) -> int:
    """A first crew size for a new task: 1 person up to 5 days of work, 2 up to 20 days of
    one person, else 3. Only a starting value — the manager sets the real one."""
    if not hours:
        return 1
    days = hours / HOURS_PER_DAY
    return 1 if days <= 5 else (2 if days <= 20 else 3)


# ═══════════════════════════════════════════════════════════════════ automatic order
def overlap_dependency(pred_id: str, overlap: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The link from a predecessor with the type's default overlap: percent → ``overlap_percent``
    (the successor starts when the predecessor is (100 − p) % done); days → FS with a negative
    lag."""
    kind = (overlap or {}).get("kind") or "percent"
    value = _num((overlap or {}).get("value")) or 0
    if kind == "days" and value:
        return {"predecessor_id": pred_id, "type": "FS", "lag_days": -int(round(value)),
                "overlap_percent": None}
    if kind == "percent" and value > 0:
        return {"predecessor_id": pred_id, "type": "FS", "lag_days": 0,
                "overlap_percent": round(min(value, 100), 2)}
    return {"predecessor_id": pred_id, "type": "FS", "lag_days": 0, "overlap_percent": None}


def default_dependencies(tasks: Sequence[Dict[str, Any]],
                         types: Dict[str, Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """``{task_id: [dependency]}`` — the automatic technological order.

    Tasks of a chained type (``auto_link``) are grouped by ``sequence_rank``; every task
    follows the tasks of the closest LOWER rank that has a task it may follow — one of the
    same zone, or one without a zone (a task without a zone follows the whole previous
    rank). A rank with tasks of other zones only is skipped, so a task of floor 2 is never
    left without a predecessor because the rank below has work on floor 1 only. Equal ranks
    run in parallel. The overlap is the successor type's default."""
    chained = []
    for t in tasks:
        wt = types.get(t.get("work_type_id") or "") or {}
        if wt.get("auto_link", True) and wt:
            chained.append((int(wt.get("sequence_rank") or 0), t, wt))
    ranks = sorted({r for r, _t, _w in chained})
    by_rank: Dict[int, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    for r, t, wt in chained:
        by_rank.setdefault(r, []).append((t, wt))
    out: Dict[str, List[Dict[str, Any]]] = {t["id"]: [] for t in tasks}
    for i, r in enumerate(ranks):
        for t, wt in by_rank[r]:
            zone = (t.get("zone") or "").strip()
            preds: List[Dict[str, Any]] = []
            for lower in reversed(ranks[:i]):
                preds = [p for p, _pw in by_rank[lower]
                         if not zone or not (p.get("zone") or "").strip()
                         or (p.get("zone") or "").strip() == zone]
                if preds:
                    break
            out[t["id"]] = [overlap_dependency(p["id"], wt.get("default_overlap"))
                            for p in preds]
    return out


# ═══════════════════════════════════════════════════════════════════════════ CPM
class CycleError(ValueError):
    """The dependencies form a cycle; ``task_ids`` are the tasks on it."""

    def __init__(self, task_ids: List[str]):
        self.task_ids = task_ids
        super().__init__("dependency cycle: %s" % ", ".join(task_ids))


def _finish_guard(dep: Dict[str, Any]) -> bool:
    """An OVERLAP link (a % overlap, or FS with a negative lag) also keeps the successor from
    finishing before its predecessor (finish-to-finish, lag 0): a short plaster after a long
    plumbing job starts in the overlap but ends with it, never before it. A plain SS link
    set by hand stays a pure SS."""
    pct = _num(dep.get("overlap_percent"))
    if pct is not None and pct > 0:
        return True
    kind = dep.get("type") if dep.get("type") in DEP_TYPES else "FS"
    return kind == "FS" and int(dep.get("lag_days") or 0) < 0


def _lag(dep: Dict[str, Any], pred_duration: int) -> Tuple[str, int]:
    """``(kind, lag)`` of a link, in working days. An overlap in % is an SS link whose lag is
    the not-overlapped part of the predecessor."""
    pct = _num(dep.get("overlap_percent"))
    if pct is not None and pct > 0:
        return "SS", max(0, math.ceil(pred_duration * (1 - min(pct, 100) / 100.0) - 1e-9))
    kind = dep.get("type") if dep.get("type") in DEP_TYPES else "FS"
    return kind, int(dep.get("lag_days") or 0)


def topological_order(tasks: Sequence[Dict[str, Any]]) -> List[str]:
    ids = [t["id"] for t in tasks]
    known = set(ids)
    preds = {t["id"]: [d["predecessor_id"] for d in t.get("predecessors") or []
                       if d.get("predecessor_id") in known] for t in tasks}
    succ: Dict[str, List[str]] = {i: [] for i in ids}
    indeg = {i: 0 for i in ids}
    for i, ps in preds.items():
        for p in ps:
            succ[p].append(i)
            indeg[i] += 1
    queue = [i for i in ids if indeg[i] == 0]
    order: List[str] = []
    while queue:
        n = queue.pop(0)
        order.append(n)
        for s in succ[n]:
            indeg[s] -= 1
            if indeg[s] == 0:
                queue.append(s)
    if len(order) != len(ids):
        raise CycleError(sorted(i for i in ids if indeg[i] > 0))
    return order


def compute_cpm(tasks: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Critical path on working-day indices.

    Each task: ``id``, ``duration_days`` (≥ 1), ``predecessors`` ([{predecessor_id, type,
    lag_days, overlap_percent}]) and optionally ``pinned_index`` (a manual start = "start no
    earlier than"). Index 0 is the project start; a task occupies ``[es, ef]`` inclusive.

    Returns ``{"tasks": {id: {es, ef, ls, lf, total_float, critical}}, "finish": max ef,
    "start": min es}``. Raises :class:`CycleError` on a cycle."""
    by_id = {t["id"]: t for t in tasks}
    order = topological_order(tasks)
    res: Dict[str, Dict[str, Any]] = {}
    for tid in order:
        t = by_id[tid]
        d = max(1, int(t.get("duration_days") or 1))
        es = 0
        pin = t.get("pinned_index")
        for dep in t.get("predecessors") or []:
            p = res.get(dep.get("predecessor_id"))
            if p is None:
                continue
            kind, lag = _lag(dep, p["d"])
            es = max(es, p["ef"] + 1 + lag if kind == "FS" else p["es"] + lag)
            if _finish_guard(dep):
                es = max(es, p["ef"] - d + 1)     # FF: finish on or after the predecessor
        if pin is not None:
            # a pinned start: never earlier than the links allow (they win), else the pin;
            # a pin may also be BEFORE the project start (a negative index)
            has_links = any(dep.get("predecessor_id") in res for dep in t.get("predecessors") or [])
            es = max(es, int(pin)) if has_links else int(pin)
        res[tid] = {"es": es, "ef": es + d - 1, "d": d}
    if not res:
        return {"tasks": {}, "finish": None, "start": None}
    finish = max(r["ef"] for r in res.values())
    start = min(r["es"] for r in res.values())
    succs: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {tid: [] for tid in by_id}
    for t in tasks:
        for dep in t.get("predecessors") or []:
            if dep.get("predecessor_id") in by_id:
                succs[dep["predecessor_id"]].append((t["id"], dep))
    for tid in reversed(order):
        r = res[tid]
        lf = finish
        for sid, dep in succs[tid]:
            s = res[sid]
            kind, lag = _lag(dep, r["d"])
            if kind == "FS":
                lf = min(lf, s["ls"] - 1 - lag)
            else:   # SS: this task may start no later than the successor's latest start − lag
                lf = min(lf, s["ls"] - lag + r["d"] - 1)
            if _finish_guard(dep):              # FF: finish no later than the successor
                lf = min(lf, s["lf"])
        r["lf"] = lf
        r["ls"] = lf - r["d"] + 1
    out = {}
    for tid, r in res.items():
        tf = r["ls"] - r["es"]
        out[tid] = {"es": r["es"], "ef": r["ef"], "ls": r["ls"], "lf": r["lf"],
                    "total_float": tf, "critical": tf <= 0}
    return {"tasks": out, "finish": finish, "start": start}


def validate_dependencies(task_id: str, deps: Iterable[Dict[str, Any]],
                          known_ids: Iterable[str]) -> List[Dict[str, Any]]:
    """Normalise and check a dependency list from a request. Raises ``ValueError`` with a
    user-facing (Bulgarian) message."""
    known = set(known_ids)
    out, seen = [], set()
    for dep in deps or []:
        if not isinstance(dep, dict):
            raise ValueError("Невалидна зависимост")
        pid = dep.get("predecessor_id")
        if not isinstance(pid, str) or pid not in known:
            raise ValueError("Предходната задача не е от този график")
        if pid == task_id:
            raise ValueError("Задача не може да зависи от себе си")
        if pid in seen:
            raise ValueError("Една и съща предходна задача е посочена два пъти")
        seen.add(pid)
        kind = dep.get("type") or "FS"
        if kind not in DEP_TYPES:
            raise ValueError("Видът на връзката е FS или SS")
        lag = dep.get("lag_days", 0)
        if lag is None:
            lag = 0
        if isinstance(lag, bool) or not isinstance(lag, int) or abs(lag) > MAX_LAG_DAYS:
            raise ValueError("Отместването е цяло число работни дни (до ±%d)" % MAX_LAG_DAYS)
        pct = dep.get("overlap_percent")
        if pct is not None:
            if isinstance(pct, bool) or not isinstance(pct, (int, float)) \
                    or not math.isfinite(float(pct)) or not 0 <= float(pct) <= 100:
                raise ValueError("Застъпването е между 0 и 100 %")
            pct = round(float(pct), 2) or None
        out.append({"predecessor_id": pid, "type": kind, "lag_days": lag,
                    "overlap_percent": pct})
    return out
