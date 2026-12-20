"""RC90 WP-04 — one dictionary for leave / sick / absence.

The day kinds were spelled in four places (worker calendar ``sick_paid``…, attendance
``SickLeave``/``Vacation``/``Leave``, daily reports ``LEAVE``/``SICK``/``ABSENT_UNEXCUSED``,
dashboard ``болен``/``отпуска``). The canonical codes are the worker-calendar ones; every other
spelling is an alias that ``canonical()`` maps onto them. Labels are bg/en; ``kind`` groups the
codes (work / sick / vacation / absence / rest) and ``paid`` says whether the company pays it.

Only the worker calendar reads this today; the other modules keep their own codes and are a
follow-up (they can call ``canonical()`` without changing what they store).
"""
from typing import Dict, List, Optional

TYPES: List[Dict] = [
    {"code": "working", "kind": "work", "paid": True,
     "label_bg": "Работи", "label_en": "Working", "short_bg": "Работи", "color": "bg-emerald-500"},
    {"code": "sick_paid", "kind": "sick", "paid": True,
     "label_bg": "Болничен (платен от фирмата)", "label_en": "Sick leave (paid by company)",
     "short_bg": "Болн. (пл.)", "color": "bg-red-500"},
    {"code": "sick_unpaid", "kind": "sick", "paid": False,
     "label_bg": "Болничен (НОИ)", "label_en": "Sick leave (social security)",
     "short_bg": "Болн. (НОИ)", "color": "bg-red-300"},
    {"code": "vacation_paid", "kind": "vacation", "paid": True,
     "label_bg": "Платен отпуск", "label_en": "Paid leave", "short_bg": "Отп. (пл.)",
     "color": "bg-amber-500"},
    {"code": "vacation_unpaid", "kind": "vacation", "paid": False,
     "label_bg": "Неплатен отпуск", "label_en": "Unpaid leave", "short_bg": "Отп. (непл.)",
     "color": "bg-amber-300"},
    {"code": "absent_unauthorized", "kind": "absence", "paid": False,
     "label_bg": "Самоотлъчка", "label_en": "Unauthorised absence", "short_bg": "Самоотл.",
     "color": "bg-zinc-700"},
    {"code": "day_off", "kind": "rest", "paid": False,
     "label_bg": "Почивен ден", "label_en": "Day off", "short_bg": "Почивен", "color": "bg-zinc-800/50"},
    {"code": "holiday", "kind": "rest", "paid": False,
     "label_bg": "Официален празник", "label_en": "Public holiday", "short_bg": "Празник",
     "color": "bg-blue-500/50"},
]

CODES = [t["code"] for t in TYPES]

# Other spellings in the code base → the canonical code (compared lower-case, trimmed).
# A bare "sick"/"leave" carries no paid/unpaid information: it maps to the company-paid
# default the calendar page offered first (sick_paid / vacation_paid).
ALIASES: Dict[str, str] = {
    "present": "working", "work": "working", "работи": "working",
    "sick": "sick_paid", "sickleave": "sick_paid", "sick_leave": "sick_paid", "болен": "sick_paid",
    "болничен": "sick_paid",
    "leave": "vacation_paid", "vacation": "vacation_paid", "отпуска": "vacation_paid",
    "отпуск": "vacation_paid",
    "absent": "absent_unauthorized", "absent_unexcused": "absent_unauthorized",
    "самоотлъчка": "absent_unauthorized",
    "off": "day_off", "почивен": "day_off",
    "празник": "holiday",
}


def canonical(code: Optional[str]) -> Optional[str]:
    """The canonical code for any known spelling, or None when it is not a known day kind."""
    if not code:
        return None
    raw = str(code).strip()
    if raw in CODES:
        return raw
    low = raw.lower()
    if low in CODES:
        return low
    return ALIASES.get(low)


def dictionary() -> Dict:
    """What GET /leave-types returns: the types and the alias map."""
    return {"types": [dict(t) for t in TYPES], "aliases": dict(ALIASES), "codes": list(CODES)}
