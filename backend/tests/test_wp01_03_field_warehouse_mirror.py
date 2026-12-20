"""
RC90 WP-01 (BOT5-08) — the canonical warehouse screen shows the field delivery rights
the server allows, and only while RC90_FIELD_WAREHOUSE_RIGHTS is on.

  * frontend/src/lib/warehouseCanonicalAccess.json "field_warehouse_grants" is the copy
    of catalog.FIELD_WAREHOUSE_GRANTS (screen actions only);
  * the flag-off "role_actions" block is untouched (pinned by c19 test_f6);
  * flag on: role_actions block ∪ field block == role_actions() with the flag, per role;
  * GET /auth/me tells the screen whether the flag is on (field_warehouse_rights);
  * a refusal of the warehouse gate is HTTP 403 (what the field roles get, flag off).
DB-free.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.permissions import catalog

REPO = Path(__file__).resolve().parents[2]
MIRROR = REPO / "frontend" / "src" / "lib" / "warehouseCanonicalAccess.json"


def _mirror():
    return json.loads(MIRROR.read_text(encoding="utf-8"))


def _screen():
    return {a for a in catalog.ACTIONS
            if a.startswith("warehouse.") and not a.startswith("warehouse.migration.")}


def _all_roles():
    return list(catalog.CANONICAL_ROLES) + list(catalog.LEGACY_ROLES)


def test_the_field_block_is_the_catalog_grants():
    block = _mirror()["field_warehouse_grants"]
    assert block["flag"] == catalog.FIELD_WAREHOUSE_FLAG
    expected = {r: sorted(g & _screen()) for r, g in catalog.FIELD_WAREHOUSE_GRANTS.items()}
    assert {r: sorted(a) for r, a in block["role_actions"].items()} == expected


def test_flag_off_the_plain_block_has_no_field_grant(monkeypatch):
    monkeypatch.delenv(catalog.FIELD_WAREHOUSE_FLAG, raising=False)
    plain = _mirror()["role_actions"]
    assert "driver" not in plain and "LEGACY_TECHNICIAN" not in plain
    assert "warehouse.receive_from_supplier_to_project" not in plain["site_manager"]
    for role_id in _all_roles():                 # the c19 parity, restated with the flag off
        granted = catalog.role_actions(role_id) & _screen()
        assert sorted(plain.get(role_id, [])) == sorted(granted), role_id


def test_flag_on_plain_plus_field_block_is_what_the_server_allows(monkeypatch):
    monkeypatch.setenv(catalog.FIELD_WAREHOUSE_FLAG, "1")
    mirror = _mirror()
    plain, field = mirror["role_actions"], mirror["field_warehouse_grants"]["role_actions"]
    for role_id in _all_roles():
        shown = set(plain.get(role_id, [])) | set(field.get(role_id, []))
        assert shown == catalog.role_actions(role_id) & _screen(), role_id


@pytest.mark.parametrize("value,expected", [(None, False), ("0", False), ("1", True), ("on", True)])
async def test_auth_me_says_whether_the_flag_is_on(monkeypatch, value, expected):
    from app.routes.auth import get_me
    if value is None:
        monkeypatch.delenv(catalog.FIELD_WAREHOUSE_FLAG, raising=False)
    else:
        monkeypatch.setenv(catalog.FIELD_WAREHOUSE_FLAG, value)
    me = await get_me({"id": "u1", "org_id": "o1", "role": "Technician",
                       "password_hash": "x"})
    assert me["field_warehouse_rights"] is expected
    assert "password_hash" not in me


def test_a_refusal_of_the_warehouse_gate_is_403():
    from app.routes.warehouse_canonical import _render_error
    from app.services.warehouse_movements.errors import PermissionDeniedError
    assert _render_error(PermissionDeniedError("no")).status_code == 403
