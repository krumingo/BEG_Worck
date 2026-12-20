"""
RC90 WP-04 — В6: the pay of an akord worker's DOWNTIME line (престой на акордник).

Canon: Р151 (downtime is classified by an approver on an approved line, its own cost type),
FLOW-019 („Класификацията на престоя не решава автоматично дали часовете се плащат на човека;
възнаграждението се определя от трудовите правила и FLOW-028"), Р166 open question and the PR 4
STATUS question „престой на акордник — плаща ли се?", answered by Krum on 20.12.2026 as В6
(MASTER_PLAN_90 part C): **paid at the worker's hourly rate only when the downtime is the
company's fault; otherwise it is not paid.**

Why it is needed: an akord line is paid by approved quantity × unit price (CLAUDE §7). A
downtime line has no quantity, so the reader blocked it („Акорд: няма одобрено количество") —
the line could never be paid nor closed.

The rule, applied by ``labor_cost_reader.labor_lines`` to the akord terms BEFORE the costing
(one reader, one formula — the P&L and the pay run read the same amount):

* an approved akord line with an ACTIVE downtime classification (``downtime_terms``, Р151):
  - ``responsible_party == "company"`` → amount = hours × the worker's hourly rate on the day of
    the work (Р158: the rate stored at the line's approval, else today's profile), not blocked;
    no hourly rate → blocked „Акорд престой: няма часова ставка";
  - any other party (client, subcontractor, supplier, other) → amount 0, not blocked (the line
    is closed as unpaid downtime, its cost type stays DOWNTIME);
* a line that already has an approved quantity keeps it (a measured quantity is never
  overridden by the downtime rule);
* every other line is untouched.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional

COMPANY = "company"
BLOCK_NO_RATE = "Акорд престой: няма часова ставка"
NOTE_PAID = "престой по вина на фирмата — по часова ставка (В6)"
NOTE_UNPAID = "престой не по вина на фирмата — не се плаща (В6)"
DEFAULT_DAYS = 22
DEFAULT_HOURS = 8


def _num(value) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def hourly_rate(profile: dict) -> Optional[float]:
    """The worker's hourly rate (Р110: monthly ÷ working days ÷ 8; daily ÷ hours per day)."""
    profile = profile or {}
    hr = _num(profile.get("hourly_rate"))
    if hr and hr > 0:
        return hr
    hpd = _num(profile.get("standard_hours_per_day")) or DEFAULT_HOURS
    dr = _num(profile.get("daily_rate"))
    if dr and dr > 0:
        return dr / max(hpd, 1)
    ms = _num(profile.get("monthly_salary"))
    if ms and ms > 0:
        wd = _num(profile.get("working_days_per_month")) or DEFAULT_DAYS
        return ms / max(wd, 1) / DEFAULT_HOURS
    return None


def _cents(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def apply(akord: Dict[str, dict], downtime: Dict[str, dict], lines: List[dict],
          profiles: Dict[str, dict], *, is_akord, with_rates, day_snapshot) -> None:
    """Rewrite ``akord[line_id]`` for the akord downtime lines (in place). The reader's helpers
    are passed in (``is_akord(profile)``, ``with_rates``, ``day_snapshot``) so this module does
    not import the reader (no cycle) and uses exactly its Р158 rate logic."""
    for ln in lines:
        lid = ln.get("line_id")
        t = downtime.get(lid) or {}
        if not t or t.get("void"):
            continue
        prof = profiles.get(ln.get("worker_id")) or {}
        if not is_akord(prof):
            continue
        cur = akord.get(lid) or {}
        if cur.get("approval_id") and not cur.get("blocked"):
            continue                                   # a measured quantity stays as it is
        new = dict(cur, downtime_rule="V6", responsible_party=t.get("responsible_party"))
        if t.get("responsible_party") == COMPANY:
            rate = hourly_rate(with_rates(prof, day_snapshot([ln])))
            if not rate:
                new.update(amount=0.0, blocked=BLOCK_NO_RATE)
            else:
                new.update(amount=_cents(float(ln.get("hours") or 0) * rate), blocked=None,
                           downtime_hourly_rate=round(rate, 4), downtime_note=NOTE_PAID)
        else:
            new.update(amount=0.0, blocked=None, downtime_note=NOTE_UNPAID)
        akord[lid] = new
