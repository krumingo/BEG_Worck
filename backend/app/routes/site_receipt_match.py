"""
FIX-WH-02 — Р126: the office inbox for site receipts without an invoice line
and the technician's check of invoice lines without a site receipt.

  GET  /material-matching/office-inbox              office (Owner/Admin/Accountant)
  POST /material-matching/receipts/{movement_id}/resolve   office, Idempotency-Key
  GET  /material-matching/my-checks                 the project's technician
  POST /material-matching/invoice-lines/{line_id}/check    the project's technician,
                                                           Idempotency-Key

Thin: the rules, the transaction and the AuditEvent are in
``app.services.site_receipt_match``.
"""
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import require_money_write
from app.services import project_lifecycle as lifecycle
from app.services import site_receipt_match as r126
from app.tenancy.data_access import TenantData

router = APIRouter(prefix="/material-matching", tags=["material_matching"])

#: The office routes guarded by ``require_money_write`` (Owner/Admin/Accountant) —
#: checked by tests/test_fix_wh_02_routes_permissions.py, listed for the SEC-01 guard.
R126_ROUTES = {
    ("GET", "/api/material-matching/office-inbox"): "material.site_receipt_inbox.read",
    ("POST", "/api/material-matching/receipts/{movement_id}/resolve"):
        "material.site_receipt_resolve.execute",
}


@router.get("/office-inbox")
async def office_inbox(user: dict = Depends(require_money_write(
        "material.site_receipt_inbox.read", module="warehouse",
        resource_type="site_receipt"))):
    tenant = TenantData.for_user(db, user)
    return await r126.office_inbox(tenant, tenant.org_id)


@router.post("/receipts/{movement_id}/resolve")
async def resolve_receipt(movement_id: str, body: Dict[str, Any] = Body(...),
                          user: dict = Depends(require_money_write(
                              r126.RESOLVE_ACTION, module="warehouse",
                              resource_type="site_receipt")),
                          idempotency_key: Optional[str] = Header(
                              default=None, alias="Idempotency-Key")):
    key = lifecycle.require_key(idempotency_key)
    return await r126.resolve_receipt(user, key, movement_id, body)


@router.get("/my-checks")
async def my_checks(user: dict = Depends(get_current_user)):
    tenant = TenantData.for_user(db, user)
    return await r126.technician_tasks(tenant, user)


@router.post("/invoice-lines/{line_id}/check")
async def check_line(line_id: str, body: Dict[str, Any] = Body(...),
                     user: dict = Depends(get_current_user),
                     idempotency_key: Optional[str] = Header(
                         default=None, alias="Idempotency-Key")):
    key = lifecycle.require_key(idempotency_key)
    return await r126.check_line(user, key, line_id, body)
