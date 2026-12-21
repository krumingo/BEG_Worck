"""
RC90 fix-01 — the rights the packages asked for, and the menu that shows only what opens.

* the catalog: exactly the cells of docs/ops/RC90_FIX01_NOTES.md changed; no money for a
  field role (Р182); nothing without a basis in a FLOW or a decision;
* BOT2-10: a receipt on the site carries no price (Р128) — for every role, before the service;
* BOT5-09 / BOT5-10: the menu rules of screenAccess.json against App.js;
* BOT1-16: no „Моите пари“ for the technician and the worker (Р182).

DB-free: PYTHONPATH=. pytest tests/test_rc90_fix01_rights.py -q
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.permissions import catalog
from app.permissions.catalog import ACTIONS, LEGACY_ROLE_MAP, PERMISSION_MATRIX, is_significant_action
from app.routes import warehouse_canonical as route

FE = Path(__file__).resolve().parents[2] / "frontend" / "src"
PROPOSE, PROBLEM, AUDIT = ("master_data.pending.propose", "field_problem.create", "audit.event.read")

# role_id → holds it. Written by hand from the canon, not from the catalog.
EXPECTED = {
    # FLOW-032 "Права": the field user proposes (the accountant was never a proposer)
    PROPOSE: {"owner", "admin", "site_manager", "project_manager", "warehouse", "procurement",
              "office", "worker", "driver", "LEGACY_TECHNICIAN"},
    # Р190 (3): worker, technician, driver; FLOW-037 §3.1/§8: site manager
    PROBLEM: {"owner", "admin", "site_manager", "worker", "driver", "LEGACY_TECHNICIAN"},
    # FLOW-040 §11: Owner, administrator, finance, PM, technical lead, warehouse
    AUDIT: {"owner", "admin", "accountant", "project_manager", "site_manager", "warehouse"},
}
FIELD = ("worker", "driver", "LEGACY_TECHNICIAN")


@pytest.mark.parametrize("action", sorted(EXPECTED))
def test_the_new_cells_are_exactly_the_ones_the_canon_names(action):
    assert action in ACTIONS
    assert {r for r, acts in PERMISSION_MATRIX.items() if action in acts} == EXPECTED[action]


def test_the_field_roles_hold_exactly_this_and_no_money():
    base = {PROPOSE, PROBLEM}
    assert PERMISSION_MATRIX["driver"] == base
    for role in ("worker", "LEGACY_TECHNICIAN"):
        assert PERMISSION_MATRIX[role] == base | {"asset_intake.submit"}
    assert PERMISSION_MATRIX["LEGACY_VIEWER"] == frozenset()
    money = (catalog.MONEY_WRITE_ACTIONS | catalog.SEC02_ACCOUNTANT_READ_ACTIONS
             | catalog.OFFER_WRITE_ACTIONS | catalog.PAYMENT_APPROVAL_ACTIONS
             | {"budget.read", "budget.write"})
    for role in FIELD:
        assert not PERMISSION_MATRIX[role] & money, role


def test_proposing_is_not_deciding_or_reading():
    """FLOW-032: the field proposes; the queue and the decision stay in the office."""
    for role in FIELD:
        assert not PERMISSION_MATRIX[role] & {
            "master_data.pending.read", "master_data.pending.approve", "master_data.pending.reject",
            "master_data.merge.execute", "master_data.unmerge.execute"}, role


def test_what_has_no_basis_was_not_added():
    """FLOW-026 and FLOW-033 name no role; counterparties already have the merge action."""
    refused = {"alarm.read", "alarm.act", "alarm_rule.manage", "dq.issue.read", "dq.issue.assign",
               "dq.issue.ignore", "dq.issue.resolve", "counterparty.merge.execute",
               "counterparty.unmerge.execute"}
    assert not refused & ACTIONS
    assert {"master_data.merge.execute", "master_data.unmerge.execute"} <= ACTIONS


def test_the_audit_right_never_exceeds_what_the_route_shows():
    """The catalog right may not name a role the audit screen treats as "own events only"."""
    from app.services import audit_view
    for legacy, role_id in LEGACY_ROLE_MAP.items():
        if AUDIT in PERMISSION_MATRIX[role_id]:
            assert audit_view.scope_of({"role": legacy}) != audit_view.OWN, legacy


def test_a_refused_problem_report_is_audited():
    assert is_significant_action(PROBLEM)
    assert not is_significant_action(AUDIT)


# ═══════════════════════════════════════════════ BOT2-10 — no price on a site receipt
def _body(**over):
    data = {"action": "receive_from_supplier_to_project", "item_id": "i-1", "unit": "бр",
            "quantity": "4", "idempotency_key": "k-1"}
    data.update(over)
    return route.MovementCommandBody(**data)


@pytest.mark.parametrize("extra", [
    {"unit_value": "100"}, {"unit_value": "0.0001"}, {"unit_value": "-1"},
    {"unit_value": "100", "invoice_line_id": "line-1"},     # the line itself is the price
])
def test_a_price_on_a_site_receipt_is_422_and_tells_no_amount(extra):
    with pytest.raises(HTTPException) as err:
        route.refuse_price_on_site_receipt(_body(**extra))
    assert err.value.status_code == 422
    assert err.value.detail["error_code"] == "SITE_RECEIPT_QUANTITY_ONLY"
    assert not re.search(r"\d", json.dumps(err.value.detail, ensure_ascii=False))


@pytest.mark.parametrize("extra", [{}, {"unit_value": None}, {"unit_value": "0"},
                                   {"unit_value": "0.00"}, {"invoice_line_id": "line-1"}])
def test_a_quantity_only_receipt_passes(extra):
    route.refuse_price_on_site_receipt(_body(**extra))


def test_a_receipt_into_the_warehouse_still_takes_a_price():
    """Р128: the prices the warehouse keeper types on a receipt into the warehouse (Р32) stay."""
    route.refuse_price_on_site_receipt(_body(action="receive_from_supplier", unit_value="12.5"))


def test_the_route_asks_before_the_command_service():
    import inspect
    src = inspect.getsource(route.post_movement)
    assert src.index("refuse_price_on_site_receipt(body)") < src.index("service.execute(")


# ═══════════════════════════════════════════════ the menu
def _access():
    return json.loads((FE / "lib" / "screenAccess.json").read_text(encoding="utf-8"))


def test_the_admin_screens_rule_is_the_route_guard_of_app_js():
    access, app_js = _access(), (FE / "App.js").read_text(encoding="utf-8")
    guard = json.loads(re.search(r"const ADMIN_ROLES = (\[[^\]]*\])", app_js).group(1))
    assert sorted(access["rules"]["admin_screens"]["roles"]) == sorted(guard)
    assert access["nav_paths"]["/"] == access["nav_paths"]["/settings"] == "admin_screens"
    assert 'path="/settings" element={<AdminRoute>' in app_js
    # FinanceRoute has the same line, so it is searched in the body of AdminRoute only
    admin_route = app_js.split("function AdminRoute", 1)[1].split("\nfunction ", 1)[0]
    assert "if (!ADMIN_ROLES.includes(user.role)) return <Navigate to=\"/tech\"" in admin_route
    # the start page is another rule (glue-02): a field role goes to its own portal
    landing = app_js.split("function RoleLanding", 1)[1].split("\nfunction ", 1)[0]
    assert "!ADMIN_ROLES.includes(user.role)) return <Navigate to={fieldHome(user.role)}" in landing


def test_the_payslips_entry_follows_the_finance_roles():
    from app.permissions.money_write import FINANCE_WRITE_ROLES
    access = _access()
    rule = access["nav_paths"]["/my-payslips"]
    assert sorted(access["rules"][rule]["roles"]) == sorted(FINANCE_WRITE_ROLES)
    layout = (FE / "components" / "DashboardLayout.js").read_text(encoding="utf-8")
    assert "PROFILE_MENU.filter((item) => canSeeNavPath(item.to, user?.role))" in layout


@pytest.mark.parametrize("rel", ["pages/TechnicianDashboard.js", "pages/portal/TodayPage.js"])
def test_no_my_money_button_for_the_field(rel):
    """BOT1-16 (Р182): „Пари“ became „Часове“."""
    src = re.sub(r"(?m)^\s*(//|\*|/\*).*$", "", (FE / rel).read_text(encoding="utf-8"))   # code only
    assert "/tech/my-money" not in src and "Моите пари" not in src
