"""
RC90 WP-01 — deliveries in the field, behind RC90_FIELD_WAREHOUSE_RIGHTS
(canon reader 20.12 for WP-05 (2); CLAUDE §14/§16: a field role acts with its own
rights, never with the approver's):

  * Шофьор (Driver → driver) dispatches warehouse → project; may NOT accept;
  * Техник (Technician → LEGACY_TECHNICIAN) accepts a delivery ONLY on a project where
    they have an active, in-date project_team row; nothing else new;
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


# ===========================================================================
# 1. catalog
# ===========================================================================

@pytest.mark.parametrize("value", [None, "", "0", "false", "off", "no"])
def test_flag_off_keeps_the_catalog_exact(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(FIELD_WAREHOUSE_FLAG, raising=False)
    else:
        monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, value)
    assert role_actions("LEGACY_TECHNICIAN") == {"asset_intake.submit"}   # W0-02 invariant
    assert role_actions("driver") == set()
    assert not catalog.field_warehouse_rights_on()


@pytest.mark.parametrize("value", ["1", "true", "ON", " yes "])
def test_flag_on_gives_the_driver_dispatch_and_the_technician_accept(monkeypatch, value):
    monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, value)
    assert role_actions("driver") == {WRITE, DISPATCH}
    assert ACCEPT not in role_actions("driver")                          # the driver never accepts
    assert role_actions("LEGACY_TECHNICIAN") == {"asset_intake.submit", WRITE, ACCEPT}
    assert DISPATCH not in role_actions("LEGACY_TECHNICIAN")


def test_flag_on_changes_no_other_role_and_never_mutates_the_catalog(monkeypatch):
    before = {r: set(v["actions"]) for r, v in {**CANONICAL_ROLES, **LEGACY_ROLES}.items()}
    monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, "1")
    for role_id, acts in before.items():
        if role_id not in FIELD_WAREHOUSE_GRANTS:
            assert role_actions(role_id) == acts, role_id
    role_actions("driver").add("x.y")                     # a caller mutating the result
    after = {r: set(v["actions"]) for r, v in {**CANONICAL_ROLES, **LEGACY_ROLES}.items()}
    assert after == before
    assert catalog.PERMISSION_MATRIX["LEGACY_TECHNICIAN"] == frozenset({"asset_intake.submit"})
    assert catalog.PERMISSION_MATRIX["driver"] == frozenset()


def test_the_grants_are_warehouse_actions_of_the_catalog_and_hold_no_money():
    for role_id, grants in FIELD_WAREHOUSE_GRANTS.items():
        assert role_id in CANONICAL_ROLES or role_id in LEGACY_ROLES
        assert grants <= set(catalog.ACTIONS)
        assert all(a.startswith("warehouse.") for a in grants)
    assert not (FIELD_WAREHOUSE_GRANTS["driver"] & {ACCEPT})
    assert "LEGACY_TECHNICIAN" in __import__(
        "app.services.warehouse_movements.legacy_gate", fromlist=["x"]).PROJECT_BOUND_ROLES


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

# legacy role, enforce role_id, member of P1?, allowed commands (by hand)
FIELD_ROLES = {
    "Driver": ("Driver", "driver", False, {"dispatch"}),
    "Driver-member": ("Driver", "driver", True, {"dispatch"}),
    # Р27 (write-off from the project, member) is unchanged; accept is new — own project only
    "Technician-member": ("Technician", "LEGACY_TECHNICIAN", True, {"write_off_project", "accept"}),
    "Technician-non-member": ("Technician", "LEGACY_TECHNICIAN", False, set()),
}


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
@pytest.mark.parametrize("role", list(FIELD_ROLES))
@pytest.mark.parametrize("command", [
    "receive", "receive_to_project", "dispatch", "accept", "consume",
    "write_off_warehouse", "write_off_project", "return_to_warehouse", "transfer_w2w"])
async def test_field_roles_in_the_canonical_warehouse(canonical_mongo_db, allow_always_gate,
                                                      monkeypatch, mode, role, command):
    from app.permissions import service as perm
    from app.services.warehouse_movements.errors import PermissionDeniedError
    from app.services.warehouse_movements.service import CommandService
    from tests.test_warehouse_canonical_c22_all_reports_cutover import T, _inp, _patch_dbs, _seed
    from tests.test_warehouse_canonical_c25_cost_at_accept_transit import _Run
    from tests.test_warehouse_canonical_c26a_writeoff_rights_values import _loader, _member
    from tests.test_warehouse_canonical_c26e_r28_all_modes import (
        _command, _count, _ctx, _prepare, _real,
    )

    monkeypatch.setenv(FIELD_WAREHOUSE_FLAG, "1")
    client, db = canonical_mongo_db
    _patch_dbs(monkeypatch, db)
    await _seed(db)
    run = _Run(client, allow_always_gate, db)
    pending = await _prepare(run)
    legacy_role, role_id, member, allowed = FIELD_ROLES[role]
    if member:
        await _member(db)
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
