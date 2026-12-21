"""
BOT-5 (RC90) — static reading of the frontend: menus per role, routes and their guards, the pages
behind a route and the GET calls a page makes.  Code-level only (no browser, no React render).

Limits (written in docs/qa/rc90/BOT-5.md):
  * the menus come from ``rc90_bot5_menu_eval.js`` — a copy of DashboardLayout's filters;
  * the calls of a page are the ``API.get("…")`` literals of the page file and of the
    ``@/components/*`` (not ``ui/``) it imports directly — calls built elsewhere are missed;
  * a route guard is applied by name (see GUARDS); a new guard name makes the test fail loudly.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Set

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
SRC = REPO / "frontend" / "src"
ALL_ROLES = ["Owner", "Admin", "SiteManager", "Technician", "Worker", "Accountant",
             "Warehousekeeper", "Driver", "Viewer"]


def node_available() -> bool:
    return shutil.which("node") is not None


@lru_cache(maxsize=1)
def menus() -> dict:
    out = subprocess.run(["node", str(BACKEND / "tests" / "rc90_bot5_menu_eval.js"), str(SRC)],
                         check=True, capture_output=True, text=True, encoding="utf-8").stdout
    return json.loads(out)


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def routes() -> Dict[str, dict]:
    """path -> {guards: [names], component: name}  (company routes of App.js)."""
    app = read("App.js")
    out: Dict[str, dict] = {}
    for m in re.finditer(r'<Route\s+path="([^"]+)"\s+element=\{(<.*?>)\}\s*/>', app):
        path, el = m.group(1), m.group(2)
        names = re.findall(r"<([A-Z]\w*)", el)
        if not names:
            continue
        out[path] = {"guards": names[:-1], "component": names[-1], "navigate": "<Navigate" in el}
    return out


@lru_cache(maxsize=1)
def imports() -> Dict[str, str]:
    """local name -> file, for ``import D from``, ``import { A, B as C } from`` and ``import D, { A } from``."""
    app = read("App.js")
    out: Dict[str, str] = {}
    for m in re.finditer(r'^import\s+(?:(\w+)\s*,?\s*)?(?:\{([^}]*)\}\s*)?from\s+"@/([^"]+)"', app, re.M):
        default, named, rel = m.groups()
        names = [default] if default else []
        names += [n.split(" as ")[-1].strip() for n in (named or "").split(",") if n.strip()]
        out.update({n: rel for n in names})
    return out


def _roles_of_guard(name: str, role: str) -> Optional[bool]:
    m = menus()
    admin = m["admin_roles"]
    fin = m["finance_roles"]
    people = ["Admin", "Owner", "Accountant", "SiteManager"]       # PEOPLE_VIEW_ROLES (financeAccess.js)
    table = {
        "CompanyProtectedRoute": True, "FieldProtectedRoute": True,
        "AdminRoute": role in admin,
        "OwnerAdminRoute": role in ("Owner", "Admin"),
        "FinanceRoute": role in admin and role in fin,
        "PeopleRoute": role in people,
        "MasterDataRoute": m["roles"][role]["can_read_master_data"],
        "CanonicalWarehouseRoute": m["roles"][role]["can_open_canonical_warehouse"],
        "RoleLanding": role in admin,                         # others are sent to /tech
    }
    return table.get(name)


def guard_verdict(path: str, role: str):
    """('open' | 'redirect' | 'no-route' | 'unknown-guard:<name>', component)."""
    r = routes().get(path)
    if r is None:
        return "no-route", None
    for g in r["guards"]:
        v = _roles_of_guard(g, role)
        if v is None:
            return "unknown-guard:" + g, r["component"]
        if not v:
            return "redirect", r["component"]
    return "open", r["component"]


def page_file(component: str) -> Optional[Path]:
    rel = imports().get(component)
    if not rel:
        return None
    base = SRC / rel
    for cand in (base.with_suffix(".js"), base / "index.js"):
        if cand.exists():
            return cand
    return None


def source_with_children(component: str) -> str:
    f = page_file(component)
    if f is None:
        return ""
    src = f.read_text(encoding="utf-8")
    parts = [src]
    for m in re.finditer(r'import \w+ from "@/(components/(?!ui/)[^"]+)"', src):
        for cand in ((SRC / m.group(1)).with_suffix(".js"), SRC / m.group(1) / "index.js"):
            if cand.exists():
                parts.append(cand.read_text(encoding="utf-8"))
                break
    return "\n".join(parts)


_ID = {"projectId": "prj-a", "userId": "u-worker", "siteId": "prj-a", "clientId": "x1", "id": "x1"}


def _value_for(expr: str) -> str:
    name = expr.split(".")[-1]
    low = name.lower()
    if name in _ID:
        return _ID[name]
    if "month" in low:
        return "2026-12"
    if "year" in low:
        return "2026"
    if any(w in low for w in ("date", "week", "start", "end", "from", "to", "day", "period")):
        return "2026-12-01"
    return "x1"


def get_calls(component: str) -> List[str]:
    """``API.get("/x/${id}?q=1")`` literals of the page -> concrete request paths (``/api`` prefix)."""
    src = source_with_children(component)
    calls: Set[str] = set()
    for m in re.finditer(r"""API\.get\(\s*([`"'])(/[^`"']*)\1""", src):
        p = m.group(2)
        if p.startswith("/${"):
            continue
        p = re.sub(r"\$\{\s*([\w.]+)\s*\}", lambda mm: _value_for(mm.group(1)), p)
        calls.add("/api" + p)
    return sorted(calls)


def labels(lang: str = "bg") -> dict:
    """nav.* labels from the WP-01 part file and the main label file."""
    out = {}
    for rel in (f"i18n/{lang}.json", f"i18n/parts/wp-01.{lang}.json"):
        f = SRC / rel
        if f.exists():
            d = json.loads(f.read_text(encoding="utf-8"))
            out.update(d.get("nav", {}) and {f"nav.{k}": v for k, v in d["nav"].items()})
    return out
