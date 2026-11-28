"""
FIX-PERM-02 + FIX-UI-01 (Р98, Krum 16.11.2026) — the screen shows only what the server allows.

Р98 (``docs/ops/DECISIONS.md`` on ``claude/happy-meitner-bmcnel``): the screen and the server
use ONE permission rule. The 8 role UI bots on the integration v2 branch
(``docs/audit/BOT_RUN_2026-11-15/INTEGRATION_V2_2026-11-16/``) found menus and buttons the
server refuses (343 x 403 on ``GET /assets/intake/locations`` — "Заскладяване" shown to every
non-admin; 136 Accountant / 116 SiteManager 403s) and two contract bugs:

* ``GET /items?page_size=500`` -> 422 (the server allows ``page_size`` <= 100);
* ``GET /settings/payroll-week`` -> 404 "Organization not found" for a company that never saved
  the setting (an empty projection ``{}`` was read as "no organization").

No server permission is widened. The frontend mirror is ``frontend/src/lib/screenAccess.json``
(+ ``screenAccess.js``); the DB-free tests below fail when it drifts from the backend function
each entry names.

Real Mongo (a disposable LOCAL replica set; the ST-01 synthetic tenants; real JWT from
``/api/auth/login``; the whole ``server.app``; off / shadow / enforce):

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27211/?replicaSet=rs0&directConnection=true' \\
        PYTHONPATH=. pytest tests/test_fix_perm_02_screen_access.py -v --noconftest

Without ``W0_03_REAL_MONGO_URL`` only the DB-free tests run.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://127.0.0.1:1")
os.environ.setdefault("DB_NAME", "fp02_unit_never_connected")

BACKEND = Path(__file__).resolve().parent.parent
REPO = BACKEND.parent
FRONTEND_SRC = REPO / "frontend" / "src"
ACCESS_JSON = FRONTEND_SRC / "lib" / "screenAccess.json"

ALL_ROLES = ("Owner", "Admin", "SiteManager", "Accountant", "Technician", "Worker",
             "Warehousekeeper", "Driver", "Viewer")
SETTINGS = ({}, {"technician": True}, {"site_manager": True},
            {"technician": True, "site_manager": True})
MODES = ("off", "shadow", "enforce")
DB_PREFIX_OP, DB_PREFIX_SYS = "fp02_op_", "fp02_sys_"


def _access() -> Dict[str, Any]:
    assert ACCESS_JSON.exists(), "frontend/src/lib/screenAccess.json is missing"
    return json.loads(ACCESS_JSON.read_text(encoding="utf-8"))


def mirror_can_submit(access: Dict[str, Any], role: str, intake: Dict[str, bool]) -> bool:
    """Python copy of screenAccess.js::canSubmitAssetIntake."""
    ai = access["asset_intake"]
    if role in ai["always"]:
        return True
    key = ai["by_setting"].get(role)
    return bool(key and intake.get(key))


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _FakeTenant:
    """Stands in for TenantData: answers own_organization() with a fixed document."""

    def __init__(self, org: Optional[Dict[str, Any]]):
        self._org = org

    async def own_organization(self, projection=None):
        if self._org is None:
            return None
        if projection:
            keep = [k for k, v in projection.items() if v and k != "_id"]
            return {k: self._org[k] for k in keep if k in self._org}
        return dict(self._org)


def _roles_in_source(fn) -> List[str]:
    """The role list of the first ``["role"] (not) in [...]`` check of a route function."""
    src = inspect.getsource(inspect.unwrap(fn))
    m = re.search(r'\["role"\]\s+(?:not\s+)?in\s+[\[\(]([^\]\)]*)[\]\)]', src)
    assert m, "no role check in %s" % fn.__name__
    return sorted(re.findall(r'"([^"]+)"', m.group(1)))


# ═════════════════════════════════════════════════════════════════ 4. payroll-week (DB-free)
def _payroll_week(monkeypatch, org):
    from app.routes import settings
    monkeypatch.setattr(settings, "_tenant", lambda user: _FakeTenant(org))
    return _run(settings.get_payroll_week(user={"id": "u", "org_id": "o", "role": "Accountant"}))


def test_payroll_week_never_saved_returns_the_documented_default(monkeypatch):
    """The organization exists but has no ``payroll_week`` -> the default (Saturday = 6),
    which is what PayRunsPage falls back to (``first_day`` number, default 6)."""
    assert _payroll_week(monkeypatch, {"id": "o", "name": "Фирма"}) == \
        {"first_day": 6, "updated_at": None}


def test_payroll_week_saved_value_is_returned(monkeypatch):
    org = {"id": "o", "payroll_week": {"first_day": 1, "updated_at": "2026-11-16T00:00:00+00:00"}}
    assert _payroll_week(monkeypatch, org) == \
        {"first_day": 1, "updated_at": "2026-11-16T00:00:00+00:00"}


def test_payroll_week_missing_organization_is_still_404(monkeypatch):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        _payroll_week(monkeypatch, None)
    assert exc.value.status_code == 404 and exc.value.detail == "Organization not found"


def test_payroll_week_write_rule_is_unchanged():
    from app.routes import settings
    assert _roles_in_source(settings.update_payroll_week) == ["Admin", "Owner"]


# ═════════════════════════════════════════════════════════════════ 3. /items paging (DB-free)
def test_items_server_limit_is_unchanged_100():
    from app.routes import items
    default = inspect.signature(items.list_items).parameters["page_size"].default
    meta = {type(m).__name__: m for m in getattr(default, "metadata", [])}
    le = getattr(meta.get("Le"), "le", None)
    assert le == 100, "the server limit must stay 100 (FIX-UI-01 fixes the client)"


def test_the_frontend_never_asks_items_for_more_than_the_server_allows():
    bad = []
    for path in FRONTEND_SRC.rglob("*.js"):
        if "__tests__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r'["`]/items\?[^"`]*page_size=(\d+)', text):
            if int(m.group(1)) > 100:
                bad.append("%s: %s" % (path.relative_to(REPO), m.group(0)))
    assert bad == [], bad
    sw = (FRONTEND_SRC / "components" / "sales" / "SalesWindow.js").read_text(encoding="utf-8")
    assert 'fetchAllPages(API.get, "/items")' in sw
    pf = (FRONTEND_SRC / "lib" / "pagedFetch.js").read_text(encoding="utf-8")
    assert "export const MAX_PAGE_SIZE = 100;" in pf


# ═════════════════════════════════════════════════════════════════ 1+2. the mirror (DB-free)
@pytest.mark.parametrize("intake", SETTINGS, ids=lambda s: "+".join(sorted(s)) or "none")
def test_asset_intake_mirror_matches_can_submit(monkeypatch, intake):
    from app.routes import assets_intake_pending as aip
    access = _access()
    monkeypatch.setattr(aip, "_tenant",
                        lambda user: _FakeTenant({"id": "o", "asset_intake_roles": intake}))
    for role in ALL_ROLES:
        server = _run(aip._can_submit({"id": "u", "org_id": "o", "role": role}))
        assert server == mirror_can_submit(access, role, intake), (role, intake)


def test_asset_intake_is_never_open_to_driver_viewer_accountant_even_with_everything_on():
    access = _access()
    every = {"technician": True, "site_manager": True}
    for role in ("Driver", "Viewer", "Accountant"):
        assert mirror_can_submit(access, role, every) is False


def test_static_rules_match_the_backend(monkeypatch):
    from fastapi import HTTPException
    from app.deps import auth
    from app.permissions.money_write import FINANCE_WRITE_ROLES
    from app.routes import (ai_calibration, attendance, auth as auth_routes, clients,
                            counterparties, historical_offers, items, pay_runs, projects,
                            settings, warehouses)
    rules = {k: sorted(v["roles"]) for k, v in _access()["rules"].items()}

    # require_admin (off/shadow: the legacy role check)
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    admitted = []
    for role in ALL_ROLES:
        try:
            _run(auth.require_admin(None, {"id": "u", "org_id": "o", "role": role}))
            admitted.append(role)
        except HTTPException as exc:
            assert exc.status_code == 403
    assert rules["asset_admin"] == sorted(admitted)
    for mod, fn in (("assets_items", "create_asset_item"), ("assets_units", "create_asset_unit"),
                    ("assets_qr", "generate_qr"), ("assets_intake_pending", "list_pending")):
        module = importlib.import_module("app.routes." + mod)
        assert "Depends(require_admin)" in inspect.getsource(getattr(module, fn)), (mod, fn)
    assert "Depends(require_admin)" in inspect.getsource(auth_routes.update_organization)
    assert "Depends(require_admin)" in inspect.getsource(auth_routes.delete_user)

    # can_manage_project — membership granted, the role decides
    from app.tenancy import project_team

    async def member(*a, **k):
        return True
    monkeypatch.setattr(project_team, "is_member", member)
    monkeypatch.setattr(auth, "_team_tenant", lambda user: None)
    managers = [r for r in ALL_ROLES
                if _run(auth.can_manage_project({"id": "u", "org_id": "o", "role": r}, "p"))]
    assert rules["project_manage"] == sorted(managers)
    from app.routes import offer_versions
    assert "can_manage_project(user" in inspect.getsource(offer_versions.list_offer_versions)
    assert "can_manage_project(user" in inspect.getsource(projects.add_team_member)
    # FIX-PERM-03 (R20): the company-wide READ roles of can_read_project
    assert rules["project_read_all"] == sorted(
        ("Accountant",) + tuple(r for r in ALL_ROLES if r in ("Admin", "Owner")))
    assert sorted(auth.PROJECT_READ_COMPANY_ROLES) == rules["project_read_all"]
    for fn in (projects.get_project, projects.list_project_team):
        assert "can_read_project(user" in inspect.getsource(fn), fn.__name__

    # role-list helpers
    assert rules["warehouse_write"] == sorted(
        r for r in ALL_ROLES if warehouses.warehouse_permission({"role": r}))
    for mod in (clients, counterparties):
        assert rules["client_write"] == sorted(
            r for r in ALL_ROLES if mod.finance_permission({"role": r}))
    assert rules["finance_read"] == sorted(FINANCE_WRITE_ROLES)
    # FIX-PERM-04 (R112): the other client-creating routes ask the same helper
    for fn in (clients.create_client, clients.find_or_create_client,
               clients.create_company_client, clients.create_person_client):
        assert "if not finance_permission(user):" in inspect.getsource(fn), fn.__name__
    # FIX-PERM-04 (R67): saving / restoring an offer version is require_money_write with the
    # default roles (FINANCE_WRITE_ROLES) - the panel's "Запази версия" / "Възстанови"
    assert rules["offer_write"] == sorted(FINANCE_WRITE_ROLES)
    for fn in (offer_versions.create_offer_version, offer_versions.restore_offer_version):
        src = inspect.getsource(fn)
        assert "require_money_write(" in src and "roles=" not in src, fn.__name__

    # inline role checks of the routes
    inline = {
        "pay_run_generate": [pay_runs.generate_pay_run],
        "pay_run_create": [pay_runs.create_pay_run, pay_runs.update_pay_run],
        "ai_calibration": [ai_calibration.get_calibration_overview,
                           ai_calibration.get_calibration_categories],
        "historical_offers": [historical_offers.get_historical_analytics,
                              historical_offers.historical_import_confirm],
        "site_manager_screens": [attendance.get_site_attendance_today,
                                 attendance.get_project_day_reports],
        "project_create": [projects.create_project,           # FIX-PERM-04 (R111): + sub-objects
                           projects.create_sub_project, projects.wrap_in_group,
                           projects.add_subproject_to_group],
        "client_write": [projects.create_person, projects.create_company],   # FIX-PERM-04 (R112)
        "user_manage": [auth_routes.create_user, auth_routes.update_user],
        "company_settings_write": [settings.update_payroll_week],
        "item_write": [items.create_item, items.update_item],
        "item_delete": [items.delete_item],
    }
    for rule, fns in inline.items():
        for fn in fns:
            assert rules[rule] == _roles_in_source(fn), (rule, fn.__name__)
    from app.routes import finance
    assert _roles_in_source(finance.get_settings) == rules["finance_read"]


def test_every_nav_path_names_a_known_rule():
    access = _access()
    known = set(access["rules"]) | {"asset_intake"}
    assert set(access["nav_paths"].values()) <= known
    assert access["nav_paths"]["/assets/batch-intake"] == "asset_intake"


def test_the_screens_use_the_mirror():
    """The places the bots hit now ask the shared helper (or the server) first."""
    def src(rel):
        return (FRONTEND_SRC / rel).read_text(encoding="utf-8")
    layout = src("components/DashboardLayout.js")
    assert "...WORKER_NAV.filter(navAllowed)" in layout
    assert "&& navAllowed(c))" in layout
    assert "visibleMobileTabs.map(" in layout and "{mobileTabs.map(" not in layout
    js = src("lib/screenAccess.js")
    assert 'import access from "./screenAccess.json";' in js
    assert "assets_intake_pending.py::_can_submit" in js
    intake = src("pages/AssetsBatchIntakePage.js")
    assert 'API.get("/assets/intake/can-submit")' in intake
    assert "if (!allowed) return;" in intake          # no locations call without the right
    assert "canPreviewPayRun" in src("pages/PayRunsPage.js")
    assert "mayCreate && (" in src("pages/PayRunsPage.js")                  # FIX-PERM-03
    assert "mayAssignSites" in src("pages/EmployeeDetailPage.js")
    assert "if (!canReadFinanceSettings(user?.role)) return;" in src("pages/CompanySettingsPage.js")
    assert "canReadAllProjects(user?.role)) && (" in src("pages/OfferEditorPage.js")
    assert "readOnly={!canWriteOffers(user?.role)}" in src("pages/OfferEditorPage.js")   # FIX-PERM-04
    detail = src("pages/ProjectDetailPage.js")                                           # FIX-PERM-04
    assert "const mayCreateObjects = canCreateProjects(user?.role);" in detail
    assert detail.count("{mayCreateObjects && ") == 2
    assert "const mayPickClient = canWriteClients(user?.role);" in detail
    assert detail.count("{mayPickClient && <Button") == 2
    assert detail.count("setShowClientPicker(true)") == 2
    assert "!mayGenerate" in src("components/AssetQrBlock.js")
    app_js = src("App.js")
    for route, page, guard in (("/ai-calibration", "AICalibrationPage", "OwnerAdminRoute"),
                               ("/historical-offers", "HistoricalOffersPage", "OwnerAdminRoute"),
                               ("/assets/intake-review", "AssetsIntakeReviewPage", "OwnerAdminRoute"),
                               ("/sales", "SalesPage", "FinanceRoute")):
        assert '<Route path="%s" element={<%s><%s /></%s>} />' % (route, guard, page, guard) \
            in app_js, route


# ═════════════════════════════════════════════════════════════════ real Mongo
def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _pm01():
    return _load("fp02_pm01_helpers", "test_pm_01_permission_matrix.py")


ROLE_KEYS = ("owner", "admin", "requester", "accountant", "technician", "warehousekeeper",
             "driver", "viewer")


def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    pm = _pm01()
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX_OP) and sys_name.startswith(DB_PREFIX_SYS)
    import server
    from fastapi.testclient import TestClient

    app = server.app
    app.router.on_startup.clear()
    app.router.on_shutdown.clear()
    seed_mod = pm._load_seed()
    rows: List[Dict[str, Any]] = []
    with TestClient(app, raise_server_exceptions=False) as tc:
        client = tc.portal.call(lambda: pm._make_client(mongo_url))
        op = client[op_name]
        report = tc.portal.call(lambda: seed_mod.seed(op, client[sys_name], pm.SYNTH_PASSWORD))
        a = next(t for t in report["tenants"] if t["key"] == "A")
        users = {u["key"]: u for u in a["users"]}
        tokens = {}
        for key in ROLE_KEYS:
            r = tc.post("/api/auth/login", json={"email": users[key]["email"],
                                                 "password": pm.SYNTH_PASSWORD})
            assert r.status_code == 200, (key, r.text[:200])
            tokens[key] = r.json()["token"]

        def call(key, method, url, **kw):
            kw.setdefault("headers", {})["Authorization"] = "Bearer " + tokens[key]
            resp = tc.request(method, url, **kw)
            try:
                body = resp.json()
            except Exception:                               # noqa: BLE001
                body = None
            return resp.status_code, body

        async def set_org(update):
            await op.organizations.update_one({"id": a["tenant_id"]}, update)

        async def get_org():
            return await op.organizations.find_one({"id": a["tenant_id"]},
                                                   {"_id": 0, "payroll_week": 1})

        for mode in MODES:
            os.environ["PERMISSION_SERVICE_MODE"] = mode
            # 4. payroll-week on an organization that never saved it
            tc.portal.call(lambda: set_org({"$unset": {"payroll_week": ""}}))
            org_doc = tc.portal.call(get_org)
            for key in ROLE_KEYS:
                st, body = call(key, "GET", "/api/settings/payroll-week")
                rows.append({"mode": mode, "role": key, "call": "payroll_week_unset",
                             "status": st, "body": body, "org_doc": org_doc})
            # 3. /items paging contract
            for size in (100, 500):
                st, body = call("owner", "GET", "/api/items?page=1&page_size=%d" % size)
                rows.append({"mode": mode, "role": "owner", "call": "items_%d" % size,
                             "status": st, "body": body})
            # 1. "Заскладяване": the real server answer per role x company setting
            for intake in SETTINGS:
                tc.portal.call(lambda: set_org({"$set": {"asset_intake_roles": intake}}))
                for key in ROLE_KEYS:
                    st, body = call(key, "GET", "/api/assets/intake/locations?type=warehouse")
                    cs, cbody = call(key, "GET", "/api/assets/intake/can-submit")
                    rows.append({"mode": mode, "role": key, "legacy_role": users[key]["role"],
                                 "call": "intake", "intake": intake, "status": st,
                                 "can_submit_status": cs, "can_submit": cbody})
            tc.portal.call(lambda: set_org({"$unset": {"asset_intake_roles": ""}}))
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
    data = {"rows": rows}
    out_json.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    return data


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 1800) -> Dict[str, Any]:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX_OP + suffix, DB_PREFIX_SYS + suffix
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child", "--mongo-url", mongo_url,
           "--out-json", str(out_json)]
    try:
        subprocess.run(cmd, cwd=str(BACKEND), timeout=timeout, check=True,
                       env=pm.child_env(mongo_url, op_name, sys_name))
    finally:
        import pymongo
        c = pymongo.MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
        for name in (op_name, sys_name):
            assert name.startswith((DB_PREFIX_OP, DB_PREFIX_SYS))
            c.drop_database(name)
        c.close()
    return json.loads(out_json.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    url = os.environ.get("W0_03_REAL_MONGO_URL")
    if not url:
        pytest.skip("W0_03_REAL_MONGO_URL not set (a disposable local replica set)")
    return run_in_child(url, tmp_path_factory.mktemp("fp02") / "result.json")


def _rows(run, **flt):
    out = [r for r in run["rows"] if all(r.get(k) == v for k, v in flt.items())]
    assert out, flt
    return out


@pytest.mark.parametrize("mode", MODES)
def test_real_payroll_week_unset_returns_default_for_every_role(run, mode):
    for r in _rows(run, mode=mode, call="payroll_week_unset"):
        assert r["org_doc"] == {}, r["org_doc"]          # exactly the case the bots hit
        assert r["status"] == 200, (mode, r["role"], r["status"], r["body"])
        assert r["body"] == {"first_day": 6, "updated_at": None}


@pytest.mark.parametrize("mode", MODES)
def test_real_items_limit_is_unchanged(run, mode):
    assert _rows(run, mode=mode, call="items_100")[0]["status"] == 200
    assert _rows(run, mode=mode, call="items_500")[0]["status"] == 422


@pytest.mark.parametrize("mode", MODES)
def test_real_intake_server_answer_equals_the_frontend_mirror(run, mode):
    access = _access()
    for r in _rows(run, mode=mode, call="intake"):
        expected = mirror_can_submit(access, r["legacy_role"], r["intake"])
        assert r["status"] == (200 if expected else 403), r
        assert r["can_submit_status"] == 200 and r["can_submit"] == {"allowed": expected}, r


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="FIX-PERM-02 screen access harness")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--mongo-url", default=os.environ.get("W0_03_REAL_MONGO_URL", ""))
    parser.add_argument("--out-json", required=True)
    args = parser.parse_args(argv)
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    _pm01()._check_local(args.mongo_url)
    run_harness(args.mongo_url, Path(args.out_json))
    return 0


if __name__ == "__main__":
    sys.exit(main())
