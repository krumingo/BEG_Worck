"""
BOT-3 «Пари» — статична проверка: всеки екран, бутон и правило от FLOW-006 / 008 / 024 / 028 / 034
съществува ли във frontend (маршрути в App.js, меню в DashboardLayout.js, страници) и в backend.

Не пуска приложение и не пише в база. Четенето е от файловете на клона.
«Липсва» = още не е качено от пакета, който го държи (WP-08 екрани, WP-13 табло, WP-14 одобрения):
отбелязано като xfail(strict=True) — когато пакетът пристигне, тестът ще започне да «минава
неочаквано» и ще напомни да се махне отметката.

    PYTHONPATH=. pytest tests/test_rc90_bot3_04_static.py -q --noconftest -p no:cacheprovider
"""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "frontend" / "src"
BE = ROOT / "backend" / "app"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _routes(router) -> set:
    return {(m, r.path) for r in router.routes for m in getattr(r, "methods", set())
            if m not in ("HEAD", "OPTIONS")}


# ═══════════════════════════════════════════ backend: адресите съществуват
def test_01_backend_endpoints_of_flow_006_028_exist():
    from app.routes import hr, pay_runs, payment_approvals, receipts
    got = _routes(pay_runs.router) | _routes(hr.router) | _routes(payment_approvals.router) \
        | _routes(receipts.router)
    want = {
        ("POST", "/pay-runs"), ("POST", "/pay-runs/{run_id}/mark-paid"),
        ("GET", "/pay-runs/generate"), ("GET", "/payment-slips"), ("GET", "/payment-slips/{slip_id}"),
        ("POST", "/advances/{advance_id}/apply-deduction"),        # остава като 410
        ("POST", "/advances/{advance_id}/repay"),
        ("POST", "/payment-approvals/{approval_id}/approve"),
        ("POST", "/payment-approvals/{approval_id}/reject"), ("GET", "/payment-approvals"),
        ("PUT", "/settings/payment-approval-limit"),
        ("GET", "/employees/{user_id}/rate-history"),
        ("POST", "/employees/{user_id}/rate-changes/{change_id}/approve"),
        ("POST", "/receipts"), ("POST", "/receipts/{receipt_id}/submit"),
        ("POST", "/receipts/{receipt_id}/approve"), ("POST", "/receipts/approve-batch"),
        ("GET", "/receipts/inbox"), ("GET", "/receipts/my"), ("GET", "/receipts/site-checks"),
        ("POST", "/receipts/{receipt_id}/lines/{line_id}/check"),
        ("POST", "/receipts/{receipt_id}/lines/{line_id}/office-check"),
        ("POST", "/accountable/issue"), ("POST", "/accountable/handovers/{transfer_id}/received"),
        ("POST", "/accountable/accounts/{account_id}/reimburse"),
        ("POST", "/accountable/accounts/{account_id}/settle"), ("GET", "/accountable/my"),
    }
    assert not (want - got), "липсват адреси: %s" % sorted(want - got)


def test_02_finance_payments_has_one_writer_the_payment_core():
    """FLOW-006 / Р117: нито един файл освен payment_core.py не пише във finance_payments."""
    offenders = []
    pat = re.compile(r"finance_payments(\"\])?\.(insert_one|insert_many|update_one|update_many|"
                     r"replace_one|bulk_write|find_one_and_update|delete_one|delete_many)")
    for f in BE.rglob("*.py"):
        if f.name == "payment_core.py":
            continue
        for i, ln in enumerate(_read(f).splitlines(), 1):
            if pat.search(ln) and not ln.lstrip().startswith("#"):
                offenders.append("%s:%d" % (f.relative_to(BE), i))
    assert not offenders, offenders


def test_03_wp07_flow_never_writes_the_dead_ends():
    for name in ("routes/receipts.py", "services/receipts.py", "services/accountable.py"):
        src = _read(BE / name)
        assert "advances.insert" not in src and "advances.update" not in src, name
        assert "pending_expenses.insert" not in src and "pending_expenses.update" not in src, name


def test_04_apply_deduction_is_410_in_code_and_no_screen_calls_it():
    assert "status_code=410" in _read(BE / "routes" / "hr.py")
    hits = [str(f.relative_to(FE)) for f in FE.rglob("*.js") if "apply-deduction" in _read(f)
            and "__tests__" not in str(f)]
    assert hits == []


# ═══════════════════════════════════════════ frontend: фишове и ведомост (WP-04)
def test_05_payslip_dialog_reads_payment_slips_not_the_dead_payslip_path():
    src = _read(FE / "components" / "PayslipDialog.js")
    assert "/payment-slips/" in src
    assert not re.search(r"""["'`]/payslip/""", src)


def test_06_employee_page_opens_the_slip_dialog():
    src = _read(FE / "pages" / "EmployeeDetailPage.js")
    assert "PayslipDialog" in src and "payment-slips" in src


def test_07_pay_runs_page_sends_account_and_handles_second_person():
    src = _read(FE / "pages" / "PayRunsPage.js")
    for needle in ("/mark-paid", "approval_id", "res.status === 202", "PAY_ACCOUNT_REQUIRED",
                   "/finance/accounts"):
        assert needle in src, needle


def test_08_wp04_labels_used_by_the_screens_exist_in_bg_and_en():
    used = set()
    for name in ("pages/PayRunsPage.js", "components/PayslipDialog.js", "pages/EmployeeDetailPage.js",
                 "components/RateHistoryPanel.js", "pages/AdvancesPage.js", "pages/WorkerCalendarPage.js"):
        used |= set(re.findall(r"""\bt\(\s*["'](wp04\.[A-Za-z0-9_.]+)["']""", _read(FE / name)))
    assert used, "няма ключове — регулярният израз е счупен"

    def has(tree, key):
        cur = tree
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return key in tree           # плоски ключове с точки
            cur = cur[part]
        return True
    for lang in ("bg", "en"):
        tree = json.loads(_read(FE / "i18n" / "parts" / ("wp-04.%s.json" % lang)))
        missing = sorted(k for k in used if not has(tree, k))
        assert not missing, (lang, missing)


def test_09_routes_and_menu_of_finance_screens():
    app = _read(FE / "App.js")
    layout = _read(FE / "components" / "DashboardLayout.js")
    for path in ("/pay-runs", "/advances", "/overhead", "/finance"):
        assert 'path="%s"' % path in app, path
        assert 'to: "%s"' % path in layout, path
    for path in ("/pay-runs", "/advances", "/overhead"):
        line = next(l for l in app.splitlines() if 'path="%s"' % path in l)
        assert "FinanceRoute" in line, "%s не е само за финансови роли" % path


def test_10_overhead_page_mounts_the_fixed_expenses_tab():
    assert "FixedExpensesTab" in _read(FE / "pages" / "OverheadPage.js")


# ═══════════════════════════════════════════ «ЛИПСВА» — чака пакета, който го държи
@pytest.mark.xfail(strict=True, reason="BOT3-09")
def test_11_screen_for_receipts_inbox_exists():
    """WP-08: кутия на офиса «Одобри всичко» (Р196(4)) — маршрут + меню. Липсва."""
    app = _read(FE / "App.js")
    assert re.search(r'path="/(receipts|bonove|expenses-inbox)[^"]*"', app)


@pytest.mark.xfail(strict=True, reason="BOT3-10")
def test_12_screen_for_accountable_money_exists():
    """WP-08: подотчетни сметки с «Получих», отчет, «Изплати» (Р194, Р123). Липсва."""
    hits = [f for f in FE.rglob("*.js") if "__tests__" not in str(f)
            and "/accountable/" in _read(f)]
    assert hits, "никой екран не вика /accountable/*"


@pytest.mark.xfail(strict=True, reason="BOT3-11")
def test_13_screen_for_payment_approvals_exists():
    """WP-14 / FLOW-034: екран «Одобрения на плащания» — вторият човек (Р118) одобрява от екран.
    Днес /payment-approvals не се вика от нито един екран; 202 от ведомостта само показва
    съобщение «чака втори човек». (rc90/fix-04: «Аванси» чете списъка, но не одобрява —
    търси се екран, който вика …/approve.)"""
    hits = [f for f in FE.rglob("*.js") if "__tests__" not in str(f)
            and re.search(r"payment-approvals/[^\n]*approve", _read(f))]
    assert hits


@pytest.mark.xfail(strict=True, reason="BOT3-12")
def test_14_menu_has_an_approvals_inbox_entry():
    """WP-14 / FLOW-034: входяща кутия «Одобрения» в менюто."""
    layout = _read(FE / "components" / "DashboardLayout.js")
    assert re.search(r'to:\s*"/(approvals|inbox|decisions)[^"]*"', layout)


@pytest.mark.xfail(strict=True, reason="BOT3-13")
def test_15_technician_dashboard_no_longer_uses_the_dead_end_photo_invoice():
    """WP-07/WP-03: старият /technician/photo-invoice → pending_expenses е задънена улица
    (FLOW-006 §Статус). Екранът на техника още го вика."""
    assert "photo-invoice" not in _read(FE / "pages" / "TechnicianDashboard.js")


@pytest.mark.xfail(strict=True, reason="BOT3-14")
def test_16_old_pending_expenses_approve_is_gone_from_backend():
    """WP-03 маха старите /pending-expenses и /technician/photo-invoice «когато WP-05 и WP-07
    имат новите» — новите вече са. Старото одобрение само сменя статус, не прави разход."""
    src = _read(BE / "routes" / "technician.py")
    assert "/pending-expenses" not in src and "/technician/photo-invoice" not in src


@pytest.mark.xfail(strict=True, reason="BOT3-15")
def test_17_project_finance_dashboard_exists():
    """WP-13 / FLOW-008: таблото по Р105/Р106 (3 реда паричен поток, под-табла труд и материали).
    Липсва маршрут за такова табло."""
    app = _read(FE / "App.js")
    assert re.search(r'path="/projects/:[A-Za-z]+/(finance|money|cashflow)[^"]*"', app)
