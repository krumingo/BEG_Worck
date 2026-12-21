"""
RC90 WP-01 — deliveries in the field, behind RC90_FIELD_WAREHOUSE_RIGHTS
(canon reader 20.12 for WP-05 (2); orchestrator decision 20.12 on Р186 / Р128 — the list
is rc90/wp-05 services/deliveries/constants.py::WP01_REQUIRED_GRANTS; CLAUDE §14/§16: a
field role acts with its own rights, never with the approver's):

  * Шофьор (Driver → driver) dispatches warehouse → project; may NOT accept (Р186);
  * Техник (Technician → LEGACY_TECHNICIAN) accepts from the warehouse, receives from a
    supplier on the site (Р128) and brings it himself (dispatch, Р186) — ONLY on a project
    where they have an active, in-date project_team row (Р28);
  * Техн. ръководител (SiteManager → site_manager) receives from a supplier on the site —
    own projects only, like every write of the role;
  * flag off: the catalog is exactly what it was (W0-02 invariant, Р28 matrix).

1. catalog (DB-free): flag off / on, nobody else changes, route gate.
2. the Р28 matrix of the canonical warehouse for Driver and Technician with the flag on,
   off / shadow / enforce, on the assignments the product really creates (company scope,
   permissions []). Expected outcomes are written by hand. Real Mongo (replica set): the
   rows run where the warehouse gate runs (WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO=1) and
   skip elsewhere, like every canonical warehouse suite.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.permissions import catalog
from app.permissions.catalog import (
    CANONICAL_ROLES, FIELD_WAREHOUSE_FLAG, FIELD_WAREHOUSE_GRANTS, LEGACY_ROLES, role_actions,
)

pytest_plugins = ["tests.warehouse_canonical_conftest"]

WRITE = "warehouse.write_command"
DISPATCH = "warehouse.dispatch_to_project"
ACCEPT = "warehouse.accept_delivery"
RECEIVE_TP = "warehouse.receive_from_supplier_to_project"

# The flag-off sets. RC90 fix-01: + propose (FLOW-032 "Права") and report a problem (Р190).
DRIVER_BASE = {"master_data.pending.propose", "field_problem.create"}
TECHNICIAN_BASE = DRIVER_BASE | {"asset_intake.submit"}

# WP01_REQUIRED_GRANTS of rc90/wp-05 (legacy role → actions), by hand.
WP05_REQUIRED = {
    "Driver": {DISPATCH},
    "Technician": {ACCEPT, RECEIVE_TP, DISPATCH},
    "SiteManager": {RECEIVE_TP},
}


# ===========================================================================
# 1. catalog
# ===========================================================================

@pytest.mark.parametrize("value", [None, "", "0", "false", "off", "no"])
def test_flag_off_keeps_the_catalog_exact(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(FIELD_WAREHOUSE_FLAG, raising=False)
    else:
        monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, value)
    assert role_actions("LEGACY_TECHNICIAN") == TECHNICIAN_BASE            # W0-02 invariant + fix-01
    assert role_actions("driver") == DRIVER_BASE
    assert role_actions("site_manager") == CANONICAL_ROLES["site_manager"]["actions"]
    assert RECEIVE_TP not in role_actions("site_manager")
    assert not catalog.field_warehouse_rights_on()


@pytest.mark.parametrize("value", ["1", "true", "ON", " yes "])
def test_flag_on_gives_the_field_delivery_rights(monkeypatch, value):
    monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, value)
    assert role_actions("driver") == DRIVER_BASE | {WRITE, DISPATCH}
    assert ACCEPT not in role_actions("driver")                          # the driver never accepts
    assert RECEIVE_TP not in role_actions("driver")                      # nor receives on the site
    assert role_actions("LEGACY_TECHNICIAN") == TECHNICIAN_BASE | {WRITE, ACCEPT,
                                                                    RECEIVE_TP, DISPATCH}
    assert role_actions("site_manager") == CANONICAL_ROLES["site_manager"]["actions"] | {RECEIVE_TP}


def test_flag_on_covers_what_wp05_waits_for(monkeypatch):
    monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, "1")
    for legacy, needed in WP05_REQUIRED.items():
        held = role_actions(catalog.LEGACY_ROLE_MAP[legacy])
        assert needed <= held, legacy
        assert WRITE in held, legacy                    # the route gate of the commands


def test_flag_off_wp05_roles_lack_the_new_actions(monkeypatch):
    monkeypatch.delenv(FIELD_WAREHOUSE_FLAG, raising=False)
    assert not WP05_REQUIRED["Driver"] & role_actions("driver")
    assert not WP05_REQUIRED["Technician"] & role_actions("LEGACY_TECHNICIAN")
    assert not WP05_REQUIRED["SiteManager"] & role_actions("site_manager")


def test_flag_on_changes_no_other_role_and_never_mutates_the_catalog(monkeypatch):
    before = {r: set(v["actions"]) for r, v in {**CANONICAL_ROLES, **LEGACY_ROLES}.items()}
    monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, "1")
    for role_id, acts in before.items():
        if role_id not in FIELD_WAREHOUSE_GRANTS:
            assert role_actions(role_id) == acts, role_id
    role_actions("driver").add("x.y")                     # a caller mutating the result
    after = {r: set(v["actions"]) for r, v in {**CANONICAL_ROLES, **LEGACY_ROLES}.items()}
    assert after == before
    assert catalog.PERMISSION_MATRIX["LEGACY_TECHNICIAN"] == frozenset(TECHNICIAN_BASE)
    assert catalog.PERMISSION_MATRIX["driver"] == frozenset(DRIVER_BASE)


def test_the_grants_are_warehouse_actions_of_the_catalog_and_hold_no_money():
    for role_id, grants in FIELD_WAREHOUSE_GRANTS.items():
        assert role_id in CANONICAL_ROLES or role_id in LEGACY_ROLES
        assert grants <= set(catalog.ACTIONS)
        assert all(a.startswith("warehouse.") for a in grants)
    assert not (FIELD_WAREHOUSE_GRANTS["driver"] & {ACCEPT, RECEIVE_TP})
    bound = __import__(
        "app.services.warehouse_movements.legacy_gate", fromlist=["x"]).PROJECT_BOUND_ROLES
    # every role that may accept / receive on a site is project-bound (own projects only)
    for role_id, grants in FIELD_WAREHOUSE_GRANTS.items():
        if grants & {ACCEPT, RECEIVE_TP}:
            assert role_id in bound, role_id


@pytest.mark.parametrize("flag,role,allowed", [
    (False, "Driver", False), (False, "Technician", False),
    (True, "Driver", True), (True, "Technician", True),
    (True, "Worker", False), (True, "Viewer", False),
])
async def test_the_route_gate_follows_the_flag(monkeypatch, flag, role, allowed):
    from app.services.warehouse_movements.legacy_gate import catalog_legacy_check
    if flag:
        monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, "1")
    else:
        monkeypatch.delenv(FIELD_WAREHOUSE_FLAG, raising=False)
    check = catalog_legacy_check(WRITE)
    assert await check({"id": "u1", "role": role}, None) is allowed


# ===========================================================================
# 2. the canonical warehouse, all three modes (real Mongo)
# ===========================================================================

SM_MEMBER = {"accept", "consume", "write_off_project", "return_to_warehouse"}   # c26e, flag off

# legacy role, enforce role_id, team row on P1 (role_in_project) or None,
# allowed commands with the flag OFF, allowed with the flag ON (by hand)
FIELD_ROLES = {
    "Driver": ("Driver", "driver", None, set(), {"dispatch"}),
    "Driver-member": ("Driver", "driver", "Driver", set(), {"dispatch"}),
    # Р27 (write-off from the project, member) is unchanged; the three new ones — own project only
    "Technician-member": ("Technician", "LEGACY_TECHNICIAN", "Technician", {"write_off_project"},
                          {"write_off_project", "accept", "receive_to_project", "dispatch"}),
    "Technician-non-member": ("Technician", "LEGACY_TECHNICIAN", None, set(), set()),
    "SiteManager-member": ("SiteManager", "site_manager", "SiteManager", SM_MEMBER,
                           SM_MEMBER | {"receive_to_project"}),
    "SiteManager-non-member": ("SiteManager", "site_manager", None, set(), set()),
}


@pytest.mark.parametrize("flag", ["off", "on"])
@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
@pytest.mark.parametrize("role", list(FIELD_ROLES))
@pytest.mark.parametrize("command", [
    "receive", "receive_to_project", "dispatch", "accept", "consume",
    "write_off_warehouse", "write_off_project", "return_to_warehouse", "transfer_w2w"])
async def test_field_roles_in_the_canonical_warehouse(canonical_mongo_db, allow_always_gate,
                                                      monkeypatch, flag, mode, role, command):
    from app.permissions import service as perm
    from app.services.warehouse_movements.errors import PermissionDeniedError
    from app.services.warehouse_movements.service import CommandService
    from tests.test_warehouse_canonical_c22_all_reports_cutover import T, _inp, _patch_dbs, _seed
    from tests.test_warehouse_canonical_c25_cost_at_accept_transit import _Run
    from tests.test_warehouse_canonical_c26a_writeoff_rights_values import _loader, _member
    from tests.test_warehouse_canonical_c26e_r28_all_modes import (
        _command, _count, _ctx, _prepare, _real,
    )

    if flag == "on":
        monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, "1")
    else:
        monkeypatch.delenv(FIELD_WAREHOUSE_FLAG, raising=False)
    client, db = canonical_mongo_db
    _patch_dbs(monkeypatch, db)
    await _seed(db)
    run = _Run(client, allow_always_gate, db)
    pending = await _prepare(run)
    legacy_role, role_id, team_role, allowed_off, allowed_on = FIELD_ROLES[role]
    allowed = allowed_on if flag == "on" else allowed_off
    if team_role:
        await _member(db, role_in_project=team_role)
    monkeypatch.setattr(perm, "_load_assignments", _loader(_real(role_id)))
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", mode)
    svc = CommandService(client)
    action, kw = _command(command, pending)
    inp = _inp(action, T, quantity=Decimal("1"), **kw)
    before = await _count(db)
    if command in allowed:
        res = await svc.execute(_ctx(mode, legacy_role), db, run.coll, inp)
        assert res.movement_id
        assert await _count(db) > before
    else:
        with pytest.raises(PermissionDeniedError):
            await svc.execute(_ctx(mode, legacy_role), db, run.coll, inp)
        assert await _count(db) == before                       # nothing written
