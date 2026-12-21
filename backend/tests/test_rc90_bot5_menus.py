"""
BOT-5 «Данни и права» — static scenarios over the frontend + the API calls of each page.

WP-01 «Приемане»: «Работникът вижда Днес / Отчет / Часове / Инструменти и никъде сума в €;
техникът не може да отвори /finance»; the master plan's SMOKE rule: «всяка роля отваря всяка
страница от своето меню без 500».

Static = the real sources of frontend/src (menus via rc90_bot5_menu_eval.js, routes and guards via
App.js, page files). Dynamic = the GET calls the page file makes, sent to the whole server.app on
mongomock with that role's JWT. See rc90_bot5_frontend.py for the limits.

    PYTHONPATH=. pytest tests/test_rc90_bot5_menus.py -q --noconftest
"""
from __future__ import annotations

import re

import pytest

pytest.importorskip("mongomock_motor")

from tests import rc90_bot5_frontend as F                      # noqa: E402
from tests.rc90_bot5_common import build_world, money_leaks     # noqa: E402

pytestmark = pytest.mark.skipif(not F.node_available(), reason="node is needed for the menu evaluation")

ROLES = F.ALL_ROLES
MENU = lambda role: F.menus()["roles"][role]                    # noqa: E731


def entries(role, kinds=("desktop", "mobile_tabs", "profile_menu")):
    seen, out = set(), []
    for kind in kinds:
        for it in MENU(role)[kind]:
            if it["to"] not in seen and it["to"] != "/profile":      # /profile = the profile sheet
                seen.add(it["to"])
                out.append(it)
    return out


@pytest.fixture(scope="module")
def world():
    mp = pytest.MonkeyPatch()
    w = build_world(mp)
    yield w
    mp.undo()


# ═══════════════════════════════════════════════ the Worker's four tabs (WP-01)
def test_01_worker_tabs_are_today_report_hours_tools():
    tabs = MENU("Worker")["mobile_tabs"]
    lab = F.labels("bg")
    assert [lab.get(t["labelKey"], t["labelKey"]) for t in tabs[:4]] == ["Днес", "Отчет", "Часове", "Инструменти"]
    assert [t["to"] for t in tabs[:4]] == ["/my-day", "/tech", "/tech/my-money", "/tech/tools"]
    assert len(tabs) <= 5 and tabs[-1]["to"] == "/profile"
    assert not any("finance" in t["to"] or "pay" in t["to"] for t in tabs)


def test_01b_worker_tabs_open_for_the_worker():
    for t in MENU("Worker")["mobile_tabs"]:
        if t["to"] == "/profile":
            continue
        verdict, comp = F.guard_verdict(t["to"], "Worker")
        assert verdict == "open", (t, verdict)
        assert F.page_file(comp) is not None, comp


def test_01c_worker_menus_hold_no_finance_or_pay_entry():
    for it in entries("Worker"):
        assert not re.search(r"finance|pay-?run|payslip|advance|overhead|pricing|turnover|ocr-invoice|contract-payment|/sales",
                             it["to"]), it
    # …except the profile menu's own payslips link, which the layout already hides
    assert "/my-payslips" not in [i["to"] for i in MENU("Worker")["profile_menu"]]


@pytest.mark.parametrize("role", ["Technician", "Worker", "Driver", "Viewer", "Warehousekeeper"])
def test_02_the_field_and_viewer_roles_cannot_open_finance(role):
    for path in ("/finance", "/finance/accounts", "/finance/invoices", "/finance/payments", "/pay-runs",
                 "/advances", "/overhead", "/contract-payments", "/ocr-invoices",
                 "/reports/finance-details", "/finance/analysis", "/pricing", "/sales",
                 "/data/prices", "/data/turnover", "/projects/:projectId/financial"):
        verdict, _ = F.guard_verdict(path, role)
        assert verdict == "redirect", (role, path, verdict)
        assert path not in [it["to"] for it in entries(role)], (role, path)


def test_02b_the_finance_roles_do_open_finance():
    for role in ("Owner", "Admin", "Accountant"):
        assert F.guard_verdict("/finance", role)[0] == "open"
    assert F.guard_verdict("/finance", "SiteManager")[0] == "redirect"        # R20: no company finance


def test_02c_the_frontend_finance_roles_equal_the_backend_ones():
    import re as _re
    from app.permissions.money_write import FINANCE_WRITE_ROLES
    src = F.read("lib/financeAccess.js")
    ui = set(_re.findall(r'"([A-Za-z]+)"', _re.search(r"FINANCE_ROLES = \[([^\]]*)\]", src).group(1)))
    assert ui == set(FINANCE_WRITE_ROLES), (ui, set(FINANCE_WRITE_ROLES))


# ═══════════════════════════════════════════════ every menu entry: a route, a guard that admits the role
@pytest.mark.parametrize("role", ROLES)
def test_03_every_menu_entry_has_a_route_and_a_known_guard(role):
    for it in entries(role):
        verdict, comp = F.guard_verdict(it["to"], role)
        assert verdict != "no-route", (role, it, "липсва route в App.js")
        assert not verdict.startswith("unknown-guard"), (role, it, verdict)
        assert F.page_file(comp) is not None, (role, it, comp)


@pytest.mark.parametrize("role", [r if r in ("Owner", "Admin", "SiteManager", "Accountant") else
                                  pytest.param(r, marks=pytest.mark.xfail(strict=True, reason="BOT5-09"))
                                  for r in ROLES])
def test_03b_no_menu_entry_bounces_the_role_away(role, request):
    """A link in the menu must not be bounced to /tech by the route guard (the screen shows
    what the role can open — Р98 / FIX-PERM-02)."""
    bounced = [it["to"] for it in entries(role) if F.guard_verdict(it["to"], role)[0] == "redirect"]
    request.node.user_properties.append(("bounced", bounced))
    assert bounced == [], (role, bounced)


# ═══════════════════════════════════════════════ the pages' own GET calls, with the role's token
def _calls_for(role):
    out = {}
    for it in entries(role):
        verdict, comp = F.guard_verdict(it["to"], role)
        if verdict != "open":
            continue
        calls = F.get_calls(comp)
        if role in ("Worker", "Technician", "Driver") and it["to"] == "/tech/my-money":
            # MyMoneyPage = hours for the field; the pay calls belong to its other branch
            calls = [c for c in calls if "my-pay-summary" not in c and "my-payslips" not in c]
        out[it["to"]] = calls
    return out


@pytest.mark.parametrize("role", ROLES)
def test_04_no_page_of_the_menu_answers_500(world, role):
    bad = []
    for page, calls in _calls_for(role).items():
        for c in calls:
            c = c.split("?${")[0]
            r = world.get(role, c)
            if r.status_code >= 500:
                bad.append((page, c, r.status_code))
    assert bad == [], (role, bad)


# Calls the static scan sees in a page file but the page makes only behind a role condition
# (`seesFinance &&`, `isManager &&`, `OFFICE_ROLES.includes(role)`, `isAdmin &&` …). Each line was
# read in the source on 20.12.2026 (BOT-5); the scan cannot see conditions, so they are listed.
UI_GUARDED = [
    ("SiteManager", "/", ("/cashflow", "/dashboard/pending-payments", "/finance/", "/org/", "/overhead/realtime",
                          "/reports/company-finance")),               # DashboardPage: seesFinance
    ("SiteManager", "/worker-calendar", ("/overhead/realtime",)),   # WorkerCalendarPage: seesMoney
    ("SiteManager", "/data/warehouses", ("/warehouse/value",)),     # WarehousesPage: canReadFinance
    ("SiteManager", "/settings", ("/ai-config/hourly-rates", "/finance/invoice-settings")),   # canReadFinanceSettings
    ("SiteManager", "/users", ("/users/",)),                        # UsersPage: isAdmin («Права»)
    ("SiteManager", "/material-matching", ("/material-matching/office-inbox",)),   # OFFICE_ROLES
    ("Technician", "/material-matching", ("/material-matching/office-inbox",)),    # OFFICE_ROLES
    ("Accountant", "/", ("/attendance/unclear-status", "/reminders/")),            # DashboardPage: isManager
    ("Accountant", "/users", ("/users/",)),                         # UsersPage: isAdmin
    ("Accountant", "/data-quality", ("/dq/assignees",)),            # DataQualityPage: canManage (WP-15)
]


def _ui_guarded(role, page, call):
    return any(r == role and p == page and call.startswith(pref)
               for r, p, prefs in UI_GUARDED for pref in prefs)


@pytest.mark.parametrize("role", [r if r != "SiteManager" else
                                  pytest.param(r, marks=pytest.mark.xfail(strict=True, reason="BOT5-10"))
                                  for r in ROLES])
def test_04b_no_page_of_the_menu_calls_what_the_server_refuses(world, role, request):
    """A 403/401 on a call of a page the role's menu shows = a menu entry the server refuses (the
    343×403 «Заскладяване» finding of the 8-role UI bots, FIX-PERM-02). Calls behind a role
    condition in the page are in UI_GUARDED."""
    refused = []
    for page, calls in _calls_for(role).items():
        for c in calls:
            c = c.split("?${")[0]
            short = c.replace("/api", "", 1)
            if _ui_guarded(role, page, short):
                continue
            r = world.get(role, c)
            if r.status_code in (401, 403):
                refused.append((page, short, r.status_code))
    assert refused == [], (role, refused)


@pytest.mark.parametrize("role", [pytest.param(r, marks=pytest.mark.xfail(strict=True, reason="BOT5-02"))
                                  for r in ("Worker", "Technician", "Driver")])
def test_04c_the_field_pages_get_no_money_from_their_calls(world, role):
    leaks = []
    for page, calls in _calls_for(role).items():
        for c in calls:
            c = c.split("?${")[0]
            r = world.get(role, c)
            if r.status_code == 200:
                m = money_leaks(r.json())
                if m:
                    leaks.append((page, c.replace("/api", ""), m))
    assert leaks == [], (role, leaks)


# ═══════════════════════════════════════════════ «никъде сума в €» in the field pages' source
MONEY_RE = re.compile(r"€|currency|formatCurrency|\beur\(|labor_cost|hourly_rate|earned_amount|monthly_salary")
GUARD_RE = re.compile(r"isFieldRole|canReadFinance|includes\(user\??\.role\)|FINANCE_ROLES|canSeeMoney")


def _money_lines(rel):
    lines = F.read(rel).splitlines()
    out = []
    for i, ln in enumerate(lines):
        if ln.strip().startswith(("//", "*", "/*")):
            continue
        if MONEY_RE.search(ln):
            window = "\n".join(lines[max(0, i - 4): i + 1])
            if not GUARD_RE.search(window):
                out.append((rel, i + 1, ln.strip()[:110]))
    return out


@pytest.mark.parametrize("rel", [
    pytest.param("pages/MyDayPage.js", marks=pytest.mark.xfail(strict=True, reason="BOT5-02")),
    "pages/TechnicianDashboard.js", "pages/MyToolsPage.js", "pages/AttendanceHistoryPage.js"])
def test_05_the_worker_pages_render_no_amount_without_a_role_guard(rel):
    assert _money_lines(rel) == [], _money_lines(rel)


def _function_body(src, header):
    start = src.index(header)
    i = src.index("{", src.index(")", start))
    depth = 0
    for k in range(i, len(src)):
        depth += src[k] == "{"
        depth -= src[k] == "}"
        if depth == 0:
            return src[start:k + 1]
    raise AssertionError("unbalanced " + header)


def test_05b_my_money_page_turns_into_hours_for_a_field_role():
    src = F.read("pages/MyMoneyPage.js")
    assert re.search(r"if \(isFieldRole\(user\?\.role\)\) return <MyHoursView", src)
    body = _function_body(src, "export function MyHoursView")
    code = "\n".join(l for l in body.splitlines() if not l.strip().startswith(("//", "*", "/*")))
    assert not re.search(r"€|\beur\(|currency|hourly_rate|_amount|earned|salary", code), "MyHoursView prints an amount"
