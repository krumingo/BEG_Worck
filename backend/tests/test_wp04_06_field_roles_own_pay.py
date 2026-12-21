"""
RC90 fix-04 / BOT5-03, BOT5-04 (Р182, FLOW-037 §3.4): Работник, Техник и Шофьор не виждат пари за
труда си — нито в собствения си профил, нито в авансите и фишовете. Остават часовете и обектите.
Owner, Admin и Accountant виждат всичко както досега.

    PYTHONPATH=. pytest tests/test_wp04_06_field_roles_own_pay.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot5_common import SECRET_PRICE, SECRET_RATE, SECRET_SALARY, UID, build_world, money_leaks

import server  # noqa: F401  — every router loads at collection, before another file's mock db is in place

FIELD = ("Worker", "Technician", "Driver")
OFFICE_NO_PAY = ("SiteManager", "Warehousekeeper", "Viewer")          # fix-04b
NO_PAY = FIELD + OFFICE_NO_PAY
FINANCE = ("Owner", "Admin", "Accountant")
MODES = ("off", "shadow", "enforce")
PAY_KEYS = ("hourly_rate", "daily_rate", "monthly_salary", "rate_history", "pay_account_id", "akord_price",
            "bonuses", "deductions", "gross_pay", "net_pay", "frozen_hourly_rate", "payslips",
            "payroll_status")


@pytest.fixture(params=MODES)
def world(monkeypatch, request):
    w = build_world(monkeypatch, mode=request.param)
    w.run(w.op.employee_profiles.update_many({}, {"$set": {
        "position": "Зидар", "akord_price": 12.5, "pay_account_id": "acc-x",
        "rate_history": [{"id": "rh", "status": "applied", "new": {"daily_rate": SECRET_RATE}}]}}))
    return w


def _keys(body):
    if isinstance(body, dict):
        for k, v in body.items():
            yield k
            yield from _keys(v)
    elif isinstance(body, list):
        for v in body:
            yield from _keys(v)


# ═══════════════════════════════════════════ BOT5-03 — собственият профил
@pytest.mark.parametrize("path", ["", "/dashboard", "/calendar?month=2026-12"])
def test_01_only_the_finance_roles_see_pay_in_their_own_record(world, path):
    for role in NO_PAY:
        r = world.get(role, "/api/employees/%s%s" % (UID[role], path))
        assert r.status_code == 200, (role, path, r.text[:200])
        body = r.json()
        assert body["money_hidden"] is True
        assert sorted(set(_keys(body)) & set(PAY_KEYS)) == [], (role, path)
        assert money_leaks(body) == [], (role, path)
        for secret in (SECRET_RATE, SECRET_SALARY, SECRET_PRICE):
            assert str(secret) not in r.text, (role, path)


def test_02_the_hours_and_the_person_stay(world):
    for role in NO_PAY:
        me = world.get(role, "/api/employees/" + UID[role]).json()
        assert me["id"] == UID[role] and me["profile"]["position"] == "Зидар"
        dash = world.get(role, "/api/employees/%s/dashboard" % UID[role]).json()
        assert set(dash["hours_summary"]) == {"current_month_days", "current_month_hours", "total_projects"}
        assert dash["profile"]["position"] == "Зидар" and "project_history" in dash
        assert dash["project_history"] or role not in FIELD   # офисът няма обекти в света на бота
        cal = world.get(role, "/api/employees/%s/calendar?month=2026-12" % UID[role]).json()
        if role in FIELD:                                   # само те имат отчети в света на бота
            assert cal["total_hours"] >= 6                  # отчетените часове се виждат
        else:
            assert "total_hours" in cal


def test_03_someone_elses_record_is_still_closed_to_the_field(world):
    for role in FIELD:
        for path in ("", "/dashboard", "/calendar"):
            r = world.get(role, "/api/employees/%s%s" % (UID["Owner"], path))
            assert r.status_code == 403, (role, path)


def test_03b_the_site_manager_still_opens_people_without_pay_the_others_do_not(world):
    for path in ("", "/dashboard", "/calendar"):
        for role in ("Warehousekeeper", "Viewer"):
            assert world.get(role, "/api/employees/%s%s" % (UID["Worker"], path)).status_code == 403
    r = world.get("SiteManager", "/api/employees/%s/dashboard" % UID["Worker"])
    assert r.status_code == 200 and r.json()["money_hidden"] is True         # Р98


def test_04b_a_finance_role_sees_its_own_pay_too(world):
    for role in FINANCE:
        prof = world.get(role, "/api/employees/" + UID[role]).json()["profile"]
        assert prof["hourly_rate"] == SECRET_RATE, role
        dash = world.get(role, "/api/employees/%s/dashboard" % UID[role]).json()
        assert "money_hidden" not in dash and dash["profile"]["hourly_rate"] == SECRET_RATE, role


def test_04_the_finance_roles_still_see_the_pay(world):
    for role in FINANCE:
        prof = world.get(role, "/api/employees/" + UID["Worker"]).json()["profile"]
        assert (prof["hourly_rate"], prof["monthly_salary"]) == (SECRET_RATE, SECRET_SALARY)
        assert prof["rate_history"] and prof["pay_account_id"] == "acc-x"
        dash = world.get(role, "/api/employees/%s/dashboard" % UID["Worker"]).json()
        assert dash["profile"]["hourly_rate"] == SECRET_RATE and dash["payslips"]
        assert "money_hidden" not in dash
        cal = world.get(role, "/api/employees/%s/calendar?month=2026-12" % UID["Worker"]).json()
        assert any("payroll_status" in rep for d in cal["days"] for rep in d["reports"])
        lst = world.get(role, "/api/employees").json()
        me = next(e for e in lst if e["id"] == UID["Worker"])
        assert me["profile"]["hourly_rate"] == SECRET_RATE


# ═══════════════════════════════════════════ BOT5-04 — аванси и фишове
SLIP_PATHS = ("/api/advances", "/api/payslips", "/api/payslips/slip_{u}", "/api/payment-slips",
              "/api/payment-slips/slip_{u}", "/api/payment-slips/slip_{u}/pdf")


def test_05_advances_and_slips_are_closed_to_the_field_even_their_own(world):
    for role in NO_PAY:
        for whose in (UID[role], UID["Owner"]):
            for path in SLIP_PATHS:
                r = world.get(role, path.replace("{u}", whose))
                assert r.status_code == 403, (role, path, whose, r.status_code)
                assert str(SECRET_SALARY) not in r.text and str(SECRET_PRICE) not in r.text


def test_06_the_finance_roles_still_open_advances_and_slips(world):
    me = UID["Technician"]
    for role in FINANCE:
        for path in SLIP_PATHS:
            r = world.get(role, path.replace("{u}", me))
            assert r.status_code == 200, (role, path, r.text[:200])
        assert any(a["user_id"] == me and a["amount"] == SECRET_PRICE
                   for a in world.get(role, "/api/advances").json())
        slips = world.get(role, "/api/payment-slips", params={"employee_id": me}).json()["items"]
        assert [s["earned_amount"] for s in slips] == [SECRET_SALARY]


def test_07_no_payroll_read_leaks_money_to_the_field(world):
    """Всички GET маршрути на hr.py и pay_runs.py — отказ или отговор без пари."""
    import re
    from app.routes import hr, pay_runs
    for router in (hr.router, pay_runs.router):
        for route in router.routes:
            if "GET" not in route.methods:
                continue
            for role in FIELD:
                me = UID[role]
                url = "/api" + re.sub(r"\{(\w+)\}", lambda m: "slip_" + me if m.group(1) in (
                    "slip_id", "payslip_id") else me, route.path)
                r = world.get(role, url, params={"period_start": "2026-12-01", "period_end": "2026-12-31"})
                if r.status_code == 200:
                    assert money_leaks(r.json()) == [], (role, url)
                    assert str(SECRET_SALARY) not in r.text, (role, url)
