"""
Е1 „График“ (Р170, FLOW-027) — the working calendar of a project schedule.

``BG-WORKDAYS``: Monday–Friday, minus the official public holidays of Bulgaria. Pure and
stdlib-only (no database, no I/O), so the CPM engine and the tests use exactly one calendar.

Holidays — Кодекс на труда, чл. 154:

* 1 Jan, 3 Mar, 1 May, 6 May, 24 May, 6 Sep, 22 Sep, 24–26 Dec;
* Orthodox Easter: Good Friday, Holy Saturday, Easter Sunday and Easter Monday;
* чл. 154(2): when one of the fixed holidays (not Easter) falls on a Saturday or a Sunday, the
  first working day after it is a holiday as well; for 24–26 Dec, one such working day per
  holiday that fell on the weekend.

Only 2026 and 2027 are listed (Р170 scope). A date outside them is a plain Mon–Fri calendar —
``covers()`` says so, and the API returns that fact instead of guessing (CLAUDE.md §10).
A government decision that moves a working day (e.g. a bridge day) is not in the law and is
not here; it is a later, explicit calendar change.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional

CALENDAR_ID = "BG-WORKDAYS"
COVERED_YEARS = (2026, 2027)

#: Orthodox Easter Sunday (computed by the Julian Meeus algorithm, checked against the
#: published church calendar): 12 Apr 2026, 2 May 2027.
_EASTER = {2026: date(2026, 4, 12), 2027: date(2027, 5, 2)}

_FIXED = ((1, 1, "Нова година"), (3, 3, "Освобождението на България"),
          (5, 1, "Ден на труда"), (5, 6, "Гергьовден"),
          (5, 24, "Ден на светите братя Кирил и Методий"),
          (9, 6, "Съединението на България"), (9, 22, "Независимостта на България"))
_CHRISTMAS = ((12, 24, "Бъдни вечер"), (12, 25, "Рождество Христово"),
              (12, 26, "Рождество Христово"))


def orthodox_easter(year: int) -> date:
    """Orthodox Easter Sunday (Gregorian date), Meeus' Julian algorithm + 13 days."""
    a, b, c = year % 4, year % 7, year % 19
    d = (19 * c + 15) % 30
    e = (2 * a + 4 * b - d + 34) % 7
    month = (d + e + 114) // 31
    day = (d + e + 114) % 31 + 1
    return date(year, month, day) + timedelta(days=13)


def _build(year: int) -> Dict[date, str]:
    out: Dict[date, str] = {}
    easter = _EASTER[year]
    for delta, name in ((-2, "Велики петък"), (-1, "Велика събота"),
                        (0, "Великден"), (1, "Великден (понеделник)")):
        out[easter + timedelta(days=delta)] = name

    def next_free_workday(day: date) -> date:
        while day.weekday() >= 5 or day in out:
            day += timedelta(days=1)
        return day

    shifted: List[tuple] = []
    for month, day, name in _FIXED + _CHRISTMAS:
        d = date(year, month, day)
        out.setdefault(d, name)
        if d.weekday() >= 5:
            shifted.append((d, name))
    # чл. 154(2): one working day off after each fixed holiday that fell on the weekend,
    # assigned in date order so two of them never land on the same day.
    for d, name in sorted(shifted):
        sub = next_free_workday(d + timedelta(days=1))
        out[sub] = "%s (почивен ден по чл. 154(2) КТ)" % name
    return out


HOLIDAYS: Dict[date, str] = {}
for _y in COVERED_YEARS:
    HOLIDAYS.update(_build(_y))


def covers(day: date) -> bool:
    return day.year in COVERED_YEARS


def is_workday(day: date) -> bool:
    return day.weekday() < 5 and day not in HOLIDAYS


def next_workday(day: date) -> date:
    """``day`` itself when it is a working day, else the first working day after it."""
    while not is_workday(day):
        day += timedelta(days=1)
    return day


class WorkCalendar:
    """Working-day arithmetic from an anchor (the project start, moved to a working day).

    Index 0 is the anchor; index ``n`` is the n-th working day after it. Negative indices are
    working days before the anchor (a task pinned before the project start is still placed).
    """

    def __init__(self, anchor: date):
        self.anchor = next_workday(anchor)
        self._fwd: List[date] = [self.anchor]
        self._back: List[date] = []

    def date_of(self, index: int) -> date:
        if index >= 0:
            while len(self._fwd) <= index:
                self._fwd.append(next_workday(self._fwd[-1] + timedelta(days=1)))
            return self._fwd[index]
        while len(self._back) < -index:
            d = (self._back[-1] if self._back else self.anchor) - timedelta(days=1)
            while not is_workday(d):
                d -= timedelta(days=1)
            self._back.append(d)
        return self._back[-index - 1]

    def index_of(self, day: date) -> int:
        """The working-day index of ``day``; a non-working day maps to the next working day."""
        day = next_workday(day)
        if day >= self.anchor:
            i = 0
            while self.date_of(i) < day:
                i += 1
            return i
        i = -1
        while self.date_of(i) > day:
            i -= 1
        return i


def holidays_between(start: date, end: date) -> List[Dict[str, str]]:
    """The listed holidays in [start, end], for the screen."""
    return [{"date": d.isoformat(), "name": n} for d, n in sorted(HOLIDAYS.items())
            if start <= d <= end]


#: the years a schedule date may fall in (a typo such as 9999-12-31 is refused, never a 500)
MIN_YEAR, MAX_YEAR = 2000, 2100
#: the holidays the screen gets reach this far around the plan: a bar dragged or stretched
#: past the plan's finish (or before its start) still skips them
SCREEN_MARGIN_DAYS = 366


def in_range(day: Optional[date]) -> bool:
    return day is not None and MIN_YEAR <= day.year <= MAX_YEAR


def screen_holidays(start: date, finish: date) -> List[Dict[str, str]]:
    """The holidays for the screen: the plan's range plus :data:`SCREEN_MARGIN_DAYS` on
    each side, so a drag or a stretch beyond the current finish never counts a holiday as
    a working day."""
    pad = timedelta(days=SCREEN_MARGIN_DAYS)
    return holidays_between(start - pad, finish + pad)


def parse_date(value: Optional[str]) -> Optional[date]:
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def workdays(days: Iterable[date]) -> List[date]:
    return [d for d in days if is_workday(d)]


def workdays_between(start: date, finish: date) -> int:
    """Working days in [start, finish], both included (0 when finish < start) — „Край“
    typed on the screen becomes this many days of work (Р177)."""
    if finish < start:
        return 0
    n, d = 0, start
    while d <= finish:
        if is_workday(d):
            n += 1
        d += timedelta(days=1)
    return n
