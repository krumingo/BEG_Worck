"""
FIX-WH-02 — Р126 routes: who may decide (PERMISSION_SERVICE_MODE off / shadow /
enforce, real MongoDB replica set — the decisions are transactions).

  * the office resolution (``POST /material-matching/receipts/{id}/resolve``) and
    the office inbox: Owner / Admin / Accountant only; Viewer, SiteManager,
    Technician, Warehousekeeper, Driver → 403, nothing written;
  * no Idempotency-Key → 428, nothing written; the same key replays;
  * tenant B's office on tenant A's receipt → 404;
  * the technician's check (``POST /material-matching/invoice-lines/{id}/check``):
    only a SiteManager / Technician member of the project; Owner / Accountant /
    a non-member technician → 403.

    W0_03_REAL_MONGO_URL=... PYTHONPATH=. pytest tests/test_fix_wh_02_routes_permissions.py -q
"""
import asyncio
import uuid

import pytest

import tests.test_pay_01_payment_reversal as h
from tests.test_pay_01_payment_reversal import ORG_A, ORG_B, mode  # noqa: F401  (fixture)
from tests.test_r0_05_pay_run_selected_only import _real_refusal, _token

pytestmark = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")

USERS = dict(h.USERS, **{"wk-a": (ORG_A, "Warehousekeeper"), "drv-a": (ORG_A, "Driver"),
                         "tech2-a": (ORG_A, "Technician")})
MID = "mv-site-receipt-1"
LINE = "il-r126-1"


def hdr(uid, key=None):
    org, role = USERS[uid]
    out = _token(uid, org, role)
    if key is None:
        key = "auto-" + uuid.uuid4().hex
    if key:
        out["Idempotency-Key"] = key
    return out


async def _seed(op, sysdb):
    from app.permissions.catalog import LEGACY_ROLE_MAP
    await h._seed(op, sysdb)
    for uid in ("wk-a", "drv-a", "tech2-a"):
        org, role = USERS[uid]
        await op.users.insert_one({"id": uid, "org_id": org, "role": role, "is_active": True,
                                   "email": uid + "@x", "first_name": uid, "last_name": "T"})
        await sysdb.tenant_memberships.insert_one({"id": "tm_" + uid, "user_id": uid,
                                                   "tenant_id": org, "status": "active"})
        await sysdb.tenant_role_assignments.insert_one({
            "id": "ra_" + uid, "user_id": uid, "tenant_id": org,
            "role_id": LEGACY_ROLE_MAP[role], "scope_type": "company", "scope_id": None,
            "module": None, "permissions": [], "status": "active", "sync_source": "users.role"})
    await op.warehouse_transactions.insert_one({
        "movement_id": MID, "tenant_id": ORG_A, "org_id": ORG_A,
        "action": "receive_from_supplier_to_project", "project_id": "prj-1",
        "item_id": "item-1", "unit": "bag", "quantity": "40", "unit_value": "12.78",
        "total_value": "511.20", "recorded_at": "2026-11-28T08:00:00+00:00",
        "invoice_line_id": None})
    await op.invoice_lines.insert_one({
        "id": LINE, "org_id": ORG_A, "invoice_id": "inv-a1", "description": "Плочки",
        "unit": "m2", "qty": 20, "unit_price": 20, "line_total_ex_vat": 400,
        "cost_category": "Materials",
        "allocations": [{"type": "project", "ref_id": "prj-1", "qty": 20}]})
    await op.project_team.insert_one({"id": "pt-1", "org_id": ORG_A, "project_id": "prj-1",
                                      "user_id": "tech-a", "role_in_project": "Technician",
                                      "active": True, "from_date": None, "to_date": None})


def run(monkeypatch, mode, scenario):
    import httpx

    async def go():
        async with h._Dbs("real") as (op, sysdb):
            await h._bootstrap_indexes(op)
            await _seed(op, sysdb)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import site_receipt_match as routes
            from app.services import project_lifecycle, site_receipt_match
            import sys
            for mod in (routes, project_lifecycle, site_receipt_match):
                monkeypatch.setattr(mod, "db", op)
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            app.include_router(routes.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://wh02") as c:
                return await scenario(c, op)
    return asyncio.run(go())


CLIENT = {"kind": "client_supplied", "note": "Доставено от клиента"}
RESOLVE = "/api/material-matching/receipts/%s/resolve" % MID
CHECK = "/api/material-matching/invoice-lines/%s/check" % LINE


@pytest.mark.parametrize("who", ["viewer-a", "site-a", "tech-a", "wk-a", "drv-a"])
def test_non_office_roles_cannot_resolve_or_read_the_inbox(monkeypatch, mode, who):
    async def scenario(c, op):
        r = await c.post(RESOLVE, json=CLIENT, headers=hdr(who))
        assert r.status_code == 403, r.text
        r = await c.get("/api/material-matching/office-inbox", headers=hdr(who))
        assert r.status_code == 403, r.text
        assert await op.site_receipt_resolutions.count_documents({}) == 0
    run(monkeypatch, mode, scenario)


@pytest.mark.parametrize("who", ["acct-a", "owner-a", "admin-a"])
def test_office_resolves_once_key_required_and_replayed(monkeypatch, mode, who):
    async def scenario(c, op):
        r = await c.post(RESOLVE, json=CLIENT, headers=hdr(who, key=False))
        assert r.status_code == 428, r.text
        inbox = (await c.get("/api/material-matching/office-inbox", headers=hdr(who))).json()
        assert [e["movement_id"] for e in inbox["receipts"]] == [MID]
        assert inbox["receipts"][0]["status_label"] == "чака цена от документ"
        r1 = await c.post(RESOLVE, json=CLIENT, headers=hdr(who, key="k-1"))
        r2 = await c.post(RESOLVE, json=CLIENT, headers=hdr(who, key="k-1"))
        assert r1.status_code == r2.status_code == 200, (r1.text, r2.text)
        assert r1.json() == r2.json()
        r3 = await c.post(RESOLVE, json=CLIENT, headers=hdr(who, key="k-2"))
        assert r3.status_code == 409 and r3.json()["detail"]["error_code"] == \
            "RECEIPT_ALREADY_RESOLVED"
        assert await op.site_receipt_resolutions.count_documents({}) == 1
        assert await op.audit_events.count_documents(
            {"action": "material.site_receipt.resolve"}) == 1
        inbox = (await c.get("/api/material-matching/office-inbox", headers=hdr(who))).json()
        assert inbox["receipts"] == []
    run(monkeypatch, mode, scenario)


@pytest.mark.parametrize("body", [{"kind": "other", "explanation": "Платено в брой"},
                                  {"kind": "other"}])
def test_r130_other_explanation_is_refused_422(monkeypatch, mode, body):
    """Р130 — „друго обяснение" is removed from the API: 422, nothing written,
    the receipt stays in the office inbox."""
    async def scenario(c, op):
        r = await c.post(RESOLVE, json=body, headers=hdr("acct-a"))
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error_code"] == "RESOLUTION_REMOVED"
        assert await op.site_receipt_resolutions.count_documents({}) == 0
        assert await op.audit_events.count_documents(
            {"action": "material.site_receipt.resolve"}) == 0
        inbox = (await c.get("/api/material-matching/office-inbox", headers=hdr("acct-a"))).json()
        assert [e["movement_id"] for e in inbox["receipts"]] == [MID]
    run(monkeypatch, mode, scenario)


def test_other_tenant_office_gets_404(monkeypatch, mode):
    async def scenario(c, op):
        r = await c.post(RESOLVE, json=CLIENT, headers=hdr("admin-b"))
        assert r.status_code == 404, r.text
        inbox = (await c.get("/api/material-matching/office-inbox", headers=hdr("admin-b"))).json()
        assert inbox["receipts"] == []
        assert await op.site_receipt_resolutions.count_documents({}) == 0
    run(monkeypatch, mode, scenario)


@pytest.mark.parametrize("who", ["owner-a", "acct-a", "tech2-a", "viewer-a", "admin-b"])
def test_only_the_project_technician_checks_a_line(monkeypatch, mode, who):
    async def scenario(c, op):
        r = await c.post(CHECK, json={"project_id": "prj-1", "decision": "confirmed"},
                         headers=hdr(who))
        assert r.status_code == 403, r.text
        assert await op.invoice_line_site_checks.count_documents({}) == 0
    run(monkeypatch, mode, scenario)


def test_project_technician_confirms_and_rejects_with_flag(monkeypatch, mode):
    async def scenario(c, op):
        tasks = (await c.get("/api/material-matching/my-checks", headers=hdr("tech-a"))).json()
        assert [t["invoice_line_id"] for t in tasks["tasks"]] == [LINE]
        body = {"project_id": "prj-1", "decision": "not_for_this_project",
                "note": "За обект Б"}
        r1 = await c.post(CHECK, json=body, headers=hdr("tech-a", key="c-1"))
        r2 = await c.post(CHECK, json=body, headers=hdr("tech-a", key="c-1"))
        assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json()
        assert await op.invoice_line_site_checks.count_documents({}) == 1
        inbox = (await c.get("/api/material-matching/office-inbox", headers=hdr("acct-a"))).json()
        assert [f["invoice_line_id"] for f in inbox["wrong_project_flags"]] == [LINE]
        assert await op.notifications.count_documents(
            {"type": "material_invoice_line_wrong_project", "org_id": ORG_A}) >= 1
        # a correction is a new record naming the current one
        cid = r1.json()["check"]["id"]
        r3 = await c.post(CHECK, json={"project_id": "prj-1", "decision": "confirmed",
                                       "corrects_check_id": cid}, headers=hdr("tech-a"))
        assert r3.status_code == 200, r3.text
        assert await op.invoice_line_site_checks.count_documents({}) == 2
        inbox = (await c.get("/api/material-matching/office-inbox", headers=hdr("acct-a"))).json()
        assert inbox["wrong_project_flags"] == []
    run(monkeypatch, mode, scenario)


def test_office_routes_carry_their_action_first():
    """SEC-01 shape: the R126 office routes are guarded by require_money_write with
    their own catalog action, as the first dependency (Owner/Admin/Accountant)."""
    import server
    from app.routes.site_receipt_match import R126_ROUTES
    from app.permissions.catalog import CANONICAL_ROLES
    seen = {}
    for route in server.app.routes:
        for method in getattr(route, "methods", ()) or ():
            if (method, route.path) in R126_ROUTES:
                first = route.dependant.dependencies[0].call
                seen[(method, route.path)] = getattr(first, "sec01_action", None)
    assert seen == R126_ROUTES
    for action in R126_ROUTES.values():
        holders = {r for r, v in CANONICAL_ROLES.items() if action in v["actions"]}
        assert holders == {"owner", "admin", "accountant"}, (action, holders)
