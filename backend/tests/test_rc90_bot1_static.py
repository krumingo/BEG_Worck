"""
RC90 BOT-1 „Терен" — статична проверка по FLOW-013 / 014 / 019 / 037: всеки екран, бутон и правило
от FLOW-а и от „Приемане" на WP-02 / WP-03 съществува ли във frontend и в backend.

Чете само файловете на хранилището (без сървър, без база). Което го няма е
``xfail(strict=True, reason="BOT1-NN ...")`` — когато пакетът го достави, тестът минава (XPASS),
``strict`` го прави грешка и поправящият commit маха маркера. Каквото вече го има, е обикновен
тест и остава защитено.

Пакет по картата на плана (MASTER_PLAN_90 B2): порталът (екрани) е WP-02 — той идва във вълна 2,
затова липсите му са очаквани, но са записани, за да ги види проверката след сливането.

    PYTHONPATH=. pytest tests/test_rc90_bot1_static.py -q --noconftest -p no:cacheprovider
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
FE = ROOT / "frontend" / "src"
BE = ROOT / "backend" / "app"


def text(path):
    p = pathlib.Path(path)
    return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def any_file_contains(base, needle, suffixes=(".js", ".jsx", ".py")):
    for p in pathlib.Path(base).rglob("*"):
        if p.suffix in suffixes and p.is_file() and needle in text(p):
            return True
    return False


# ═══════════════════════════════════════════════════════════════════ какво вече го има
def test_backend_routes_of_wp03_are_registered_in_the_server():
    server = text(ROOT / "backend" / "server.py")
    assert "labor_reports" in server
    src = text(BE / "routes" / "labor_reports.py")
    for path in ("/labor/day-report", "/labor/team-report", "/labor/quick-management", "/labor/late-pending",
                 "/labor/lines/{line_id}/confirm-late", "/labor/lines/{line_id}/reject-late",
                 "/labor/lines/{line_id}/move", "/labor/system-activities"):
        assert path in src, path


def test_the_office_screen_can_confirm_and_reject_a_late_report_and_shows_the_stamp():
    page = text(FE / "pages" / "AllReportsPage.js")
    assert "/confirm-late" in page and "/reject-late" in page
    assert "filedStamp(r, t)" in page and "LATEPENDING" in page
    assert "filed_by_name" in text(FE / "lib" / "filedStamp.js")      # one text for both tables
    bg = text(FE / "i18n" / "parts" / "wp-03.bg.json")
    assert "отчетен от техник {{name}}" in bg and "Закъснял — чака офиса" in bg


def test_r101_the_clock_start_stop_is_gone_from_my_day():
    page = text(FE / "pages" / "MyDayPage.js")
    assert "clock-removed-note" in page


def test_the_four_forbidden_old_money_routes_of_the_technician_are_only_deprecated_until_wp05_wp07():
    src = text(BE / "routes" / "technician.py")
    assert src.count("deprecated=True") >= 5


# ═══════════════════════════════════════════════════════════════════ WP-02 — порталът (вълна 2)
PORTAL_SCREENS = ["Today", "Report", "Hours", "Team", "QuickManagement", "SelectSite", "SiteMap", "Check", "Stats"]


@pytest.mark.xfail(strict=True, reason="BOT1-11 FLOW-037 / WP-02: няма frontend/src/pages/portal/ (9 екрана на портала)")
def test_portal_folder_has_the_nine_screens_of_wp02():
    folder = FE / "pages" / "portal"
    assert folder.is_dir()
    names = " ".join(p.name for p in folder.glob("*.js"))
    for screen in PORTAL_SCREENS:
        assert screen.lower() in names.lower(), screen


@pytest.mark.xfail(strict=True, reason="BOT1-12 FLOW-037 / WP-02: App.js няма маршрути на портала (Днес / Отчет / Часове / Екип / Проверка …)")
def test_app_js_routes_the_portal():
    app = text(FE / "App.js")
    assert re.search(r'path="/(portal|tech/(report|hours|team|check|stats|manage))', app)


@pytest.mark.xfail(strict=True, reason="BOT1-13 FLOW-037 / WP-02: 4 бутона „Идва скоро“ още стоят в TechnicianDashboard.js")
def test_technician_dashboard_has_no_coming_soon_buttons():
    assert "Идва скоро" not in text(FE / "pages" / "TechnicianDashboard.js")


@pytest.mark.xfail(strict=True, reason="BOT1-14 FLOW-013/037 / WP-02: никой екран не вика /labor/day-report, /labor/team-report, /labor/quick-management — няма „Потвърждавам“ над 8 ч, ⚡ Управление, групов отчет")
@pytest.mark.parametrize("endpoint", ["/labor/day-report", "/labor/team-report", "/labor/quick-management"])
def test_a_frontend_screen_calls_the_new_report_endpoints(endpoint):
    assert any_file_contains(FE, endpoint, (".js", ".jsx"))


@pytest.mark.xfail(strict=True, reason="BOT1-15 FLOW-037 / Р184 / WP-02 + WP-12: проектът няма полета за описание на мястото и координати (карта на обекта, бутон „Навигация“)")
def test_project_has_site_description_and_coordinates_for_the_site_map():
    for needle in ("latitude", "geo_lat", "site_lat", "access_description", "site_description"):
        if any_file_contains(BE, needle, (".py",)):
            return
    raise AssertionError("no coordinates / site description fields")


@pytest.mark.xfail(strict=True, reason="BOT1-16 FLOW-037 / Р182: техникът и работникът още имат бутон „Моите пари“ (/tech/my-money) — върху rc90/int + WP-03; WP-01 не е в базата")
def test_field_roles_have_no_money_button():
    page = text(FE / "pages" / "TechnicianDashboard.js")
    assert "/tech/my-money" not in page


# ═══════════════════════════════════════════════════════════════════ FLOW-014 — дневен отчет
@pytest.mark.xfail(strict=True, reason="BOT1-17 FLOW-014 / WP-03 + WP-02: няма статус „Коригиран“ на отчетния ред (план: „Строим … статус Коригиран“)")
def test_report_status_corrected_exists():
    assert "Коригиран" in text(BE / "services" / "labor_report_service.py") or \
        any_file_contains(FE / "pages", "Коригиран", (".js",))


@pytest.mark.xfail(strict=True, reason="BOT1-18 FLOW-014 / няма пакет по картата: бутон „+ Желание / промяна от инвеститора“ в дневния отчет липсва (нито екран, нито Change Request от отчет)")
def test_daily_report_has_the_investor_wish_button():
    assert any_file_contains(FE, "Желание", (".js", ".json"))


@pytest.mark.xfail(strict=True, reason="BOT1-19 FLOW-014 / WP-02 + WP-10: няма PDF / експорт на дневния отчет")
def test_daily_report_pdf_export_exists():
    for name in ("AllReportsPage.js", "WorkReportReviewPage.js"):
        if re.search(r"pdf|exportReport|window\.print", text(FE / "pages" / name), re.I):
            return
    assert re.search(r"daily-reports/.*/pdf|report.*pdf", text(BE / "routes" / "daily_reports.py"), re.I)


@pytest.mark.xfail(strict=True, reason="BOT1-20 FLOW-014 / WP-02 + WP-10: няма предупреждение за рисково СМР (скрито, хидроизолация, дефект, доставка) без снимка")
def test_risky_smr_without_photo_warns():
    hay = text(BE / "services" / "labor_report_service.py") + text(BE / "routes" / "technician.py")
    assert re.search(r"скрито СМР|risky|photo_required|без снимка", hay, re.I)


# ═══════════════════════════════════════════════════════════════════ FLOW-013 / 019
@pytest.mark.xfail(strict=True, reason="BOT1-21 FLOW-019 / WP-03: некласифициран престой не се записва като DOWNTIME_UNCLASSIFIED / dq_issues (labor_downtime_service.py:41 „NOT built here (open)“)")
def test_unclassified_downtime_writes_a_data_quality_issue():
    src = text(BE / "services" / "labor_downtime_service.py") + text(BE / "services" / "labor_report_service.py")
    code = "\n".join(line for line in src.splitlines() if not line.lstrip().startswith(("#", "*", '"""')))
    assert "DOWNTIME_UNCLASSIFIED" in code.replace("NOT built here", "") and "dq_issues" in code


@pytest.mark.xfail(strict=True, reason="BOT1-22 FLOW-013 / няма пакет по картата (най-близо WP-16): няма централен контрол след срока — „Няма го / за проверка“ с аларма и задача, после „Самоотлъчка“")
def test_central_presence_control_job_exists():
    hay = "".join(text(p) for p in BE.rglob("*.py"))
    assert re.search(r"central_control|presence_control|central_presence|auto_unexcused|mark_unexcused", hay)
