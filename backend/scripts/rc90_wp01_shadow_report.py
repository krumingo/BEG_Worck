"""
RC90 WP-01 (FLOW-002, master plan WP-01: "PERMISSION_SERVICE_MODE=shadow на :8091 и отчет
за отказите") — the report of the shadow comparison.

In ``shadow`` the legacy role check still decides every response; the Permission Service is
evaluated beside it and ``app/permissions/deps.py`` writes one log line per guarded call:

  PERMISSION_SHADOW_MISMATCH category=OLD_ALLOW_NEW_DENY action=... route=... legacy_role=...
                             reason=... scope=.../...
  PERMISSION_SHADOW category=SHADOW_EVALUATION_FAILED action=... route=... (unverified)
  PERMISSION_SHADOW category=OLD_ALLOW_NEW_ALLOW action=... route=...

This script reads those lines (a ``docker logs`` dump, or stdin) and writes a Markdown
report: totals per category and, for every mismatch / failure, one row per
(category, action, legacy role, route template, reason) with the count. It reads text
only — no database, no network, nothing is written except the report.

    docker logs begwork-test-backend 2>&1 | python scripts/rc90_wp01_shadow_report.py - -o report.md
    python scripts/rc90_wp01_shadow_report.py backend.log

``OLD_ALLOW_NEW_DENY`` = the Permission Service would refuse what users get today (a gap in
the catalog or in the role assignments — must be zero before ``enforce``);
``OLD_DENY_NEW_ALLOW`` = it would allow what is refused today (a widening — must be zero).
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from typing import Dict, Iterable, List, Tuple

LINE = re.compile(r"PERMISSION_SHADOW(?:_MISMATCH)?\s+category=(?P<category>\S+)\s+"
                  r"action=(?P<action>\S+)\s+route=(?P<route>\S+)(?P<rest>.*)$")
FIELD = re.compile(r"(\w+)=(\S+)")
# An id segment of a path: a UUID, a long hex/number, or a mixed id with digits.
_ID_SEGMENT = re.compile(r"^(?:[0-9a-fA-F-]{16,}|\d+|[A-Za-z]+[-_][\w-]*\d[\w-]*)$")

PROBLEM = ("OLD_ALLOW_NEW_DENY", "OLD_DENY_NEW_ALLOW", "SHADOW_EVALUATION_FAILED")


def route_template(route: str) -> str:
    """``/api/projects/3f2a…/team`` → ``/api/projects/{id}/team`` (counts group by shape)."""
    return "/".join("{id}" if seg and _ID_SEGMENT.match(seg) else seg for seg in route.split("/"))


def parse(lines: Iterable[str]) -> List[Dict[str, str]]:
    out = []
    for raw in lines:
        m = LINE.search(raw.rstrip("\n"))
        if not m:
            continue
        rec = {"category": m["category"], "action": m["action"],
               "route": route_template(m["route"]), "legacy_role": "", "reason": ""}
        for key, value in FIELD.findall(m["rest"]):
            if key in ("legacy_role", "reason", "scope"):
                rec[key] = value
        out.append(rec)
    return out


def summarize(records: List[Dict[str, str]]) -> Tuple[Counter, Counter]:
    totals = Counter(r["category"] for r in records)
    rows = Counter((r["category"], r["action"], r.get("legacy_role", ""), r["route"],
                    r.get("reason", "")) for r in records if r["category"] in PROBLEM)
    return totals, rows


def render(records: List[Dict[str, str]], source: str) -> str:
    totals, rows = summarize(records)
    lines = ["# RC90 WP-01 — отчет за отказите в режим shadow", "",
             f"Източник: `{source}` · редове PERMISSION_SHADOW: **{len(records)}**", "",
             "| Категория | Брой |", "|---|---:|"]
    for cat, n in sorted(totals.items()):
        lines.append(f"| {cat} | {n} |")
    if not totals:
        lines.append("| (няма редове — режимът `shadow` включен ли е?) | 0 |")
    lines += ["", "## Разминавания и непроверени", ""]
    if not rows:
        lines.append("Няма — новата проверка казва същото като старата.")
    else:
        lines += ["| Категория | Действие | Роля (стара) | Адрес | Причина | Брой |",
                  "|---|---|---|---|---|---:|"]
        for (cat, action, role, route, reason), n in sorted(
                rows.items(), key=lambda kv: (PROBLEM.index(kv[0][0]), -kv[1], kv[0])):
            lines.append(f"| {cat} | `{action}` | {role or '—'} | `{route}` | {reason or '—'} | {n} |")
    gaps = sum(n for (cat, *_), n in rows.items() if cat == "OLD_ALLOW_NEW_DENY")
    widen = sum(n for (cat, *_), n in rows.items() if cat == "OLD_DENY_NEW_ALLOW")
    lines += ["", f"Готово за `enforce`: **{'да' if not gaps and not widen else 'не'}** "
                  f"(OLD_ALLOW_NEW_DENY = {gaps}, OLD_DENY_NEW_ALLOW = {widen}).", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("log", help="лог файл или '-' за stdin")
    ap.add_argument("-o", "--out", help="запиши отчета тук (иначе stdout)")
    args = ap.parse_args(argv)
    if args.log == "-":
        records, source = parse(sys.stdin), "stdin"
    else:
        with open(args.log, encoding="utf-8", errors="replace") as fh:
            records, source = parse(fh), args.log
    report = render(records, source)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(report)
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
