"""WP-05 → canonical warehouse (FLOW-009, Rule B, Р17/Р18/Р180).

The ONLY place the delivery module writes ``warehouse_transactions``, and only
through ``CommandService.execute_atomic`` (the one writer; all movements of one
departure / acceptance and the request and trip documents commit together):

  * warehouse source — at "Натоварено — тръгвам" a ``dispatch_warehouse_to_project``
    of the LOADED quantity (the lot goes "в път", no project cost); at the site
    acceptance an ``accept_project_delivery`` of the COUNTED quantity against
    that dispatch (project cost, Rule B). An unaccepted remainder stays in
    transit as the canonical transit discrepancy.
  * supplier source — no warehouse stock exists to dispatch; the driver's
    "Натоварено — тръгвам" is only a trip status. The site acceptance is the
    canonical direct delivery ``receive_from_supplier_to_project``: QUANTITY
    ONLY, 0 € cost, no temporary cost (Р128 / Р130 correct Р126 (а)). The office
    gets the Р128 signal „дошло е количество, закачи цена от документ"
    (``site_receipt_match``), closed only by an invoice line, an existing
    warehouse issue (Р127) or "материал на възложителя" (Р130). The invoice
    photo of the trip goes with the receipt (Р188(3)) to help the office.

Rights (FLOW-002 / Р28, canon answer 20.12): the canonical gate decides the
movement for the REAL person acting — the same person is the actor of the audit.
No delegated authority. The catalog grants are WP-01's (``WP01_REQUIRED_GRANTS``
in constants): Driver ``warehouse.dispatch_to_project``; Technician
``warehouse.accept_delivery`` / ``warehouse.receive_from_supplier_to_project``
(project-bound: only on projects of his team) and ``dispatch_to_project`` when he
brings it himself. Until WP-01 is merged those roles are refused by the gate
(403, nothing written). The module's business checks stay on top: the driver is
the trip's driver, the technician is a member, the driver never accepts.
Movement idempotency keys are deterministic per (request line, leg, step), so a
retried request never writes twice.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import HTTPException

from app.services.deliveries.common import err, load_user
from app.services.deliveries.constants import SOURCE_SUPPLIER, SOURCE_WAREHOUSE

UNKNOWN_SUPPLIER = "unknown_supplier"


def _fmt(q: float) -> Decimal:
    return Decimal(str(round(float(q), 4)))


async def _actor_ctx(tenant, request_doc: Dict[str, Any], actor_id: str, request=None):
    """The Permission Service context of the person acting (never another's)."""
    from app.permissions.deps import MODE_ENFORCE, current_mode
    from app.tenancy.guard import LegacyCompatContext
    if not request_doc.get("approved_by"):
        raise err(409, "REQUEST_NOT_APPROVED",
                  "Заявката не е одобрена — складово движение не може да се запише")
    actor = await load_user(tenant, actor_id)
    if not actor:
        raise err(403, "ACTOR_UNKNOWN", "Непознат потребител")
    mode = current_mode()
    if mode == MODE_ENFORCE:
        from app.tenancy.guard import get_tenant_context
        if request is None:
            raise err(503, "AUTHORITY_CONTEXT_UNAVAILABLE",
                      "Липсва контекст на заявката за проверка на правата")
        ctx = await get_tenant_context(request, actor)
        ctx.mode = mode
        return ctx
    return LegacyCompatContext(actor, mode=mode)


def _render(exc) -> HTTPException:
    from app.routes.warehouse_canonical import _render_error
    return _render_error(exc)


async def atomic(tenant, request_docs, actor_id: str, body, request=None):
    """All movements of one action of ``actor_id`` and the documents ``body`` saves, in ONE
    transaction (BOT2-04 / BOT2-05): a refusal or a failure leaves nothing in the
    warehouse. ``body(run, session)`` — see ``CommandService.execute_atomic``."""
    from app.db import client as mongo_client
    from app.services.warehouse_movements import WarehouseMovementError
    from app.services.warehouse_movements.service import CommandService
    ctx = None
    for doc in request_docs:
        ctx = await _actor_ctx(tenant, doc, actor_id, request)
    client = getattr(tenant, "transaction_client", None) or mongo_client
    service = CommandService(client, strict_master_identity=True)
    try:
        return await service.execute_atomic(
            ctx=ctx, tenant_db=tenant._db,                           # noqa: SLF001
            tenant_collection=tenant.warehouse_transactions, body=body)
    except WarehouseMovementError as exc:
        raise _render(exc) from exc
    except ValueError as exc:
        raise err(400, "BAD_REQUEST", str(exc))


def warehouse_location(source: Dict[str, Any]):
    from app.services.warehouse_movements import LocationKey, LocationType
    lt = source.get("location_type") or "central_warehouse"
    return LocationKey(LocationType(lt), source["warehouse_id"])


async def dispatch(tenant, run, *, request_doc, line, qty: float, actor_id: str,
                   delivery_id: str, leg: int) -> str:
    """Warehouse → in transit for the project of the request, inside :func:`atomic`.
    Returns movement_id."""
    from app.services.warehouse_movements import CanonicalAction
    from app.services.warehouse_movements.service import CommandInput
    source = line.get("source") or request_doc.get("source") or {}
    if source.get("type") != SOURCE_WAREHOUSE:
        raise err(500, "WP05_INTERNAL", "dispatch only for a warehouse source")
    inp = CommandInput(
        action=CanonicalAction.DISPATCH_WAREHOUSE_TO_PROJECT, tenant_id=tenant.org_id,
        actor_id=actor_id, item_id=line["item_id"], unit=line["unit"], quantity=_fmt(qty),
        source=warehouse_location(source), project_id=request_doc["project_id"],
        idempotency_key="wp05:%s:%s:%d:dispatch" % (request_doc["id"], line["id"], leg),
        request_id=request_doc["id"], delivery_id=delivery_id,
        correlation_id=delivery_id,
        notes="WP-05 курс %s, заявка %s" % (delivery_id, request_doc.get("request_number")))
    return (await run(inp)).movement_id


async def accept(tenant, run, *, request_doc, line, qty: float, actor_id: str,
                 delivery_id: Optional[str], leg: int,
                 file_ids=None, note: Optional[str] = None) -> Dict[str, Any]:
    """The site acceptance movement (only this raises ``qty_fulfilled``), inside
    :func:`atomic`; the office signal of a supplier receipt is sent after the commit
    (:func:`signal_receipts`)."""
    from app.services.warehouse_movements import CanonicalAction, LocationKey, LocationType
    from app.services.warehouse_movements.service import CommandInput
    source = line.get("source") or request_doc.get("source") or {}
    project_loc = LocationKey(LocationType.PROJECT, request_doc["project_id"])
    files = list(file_ids or [])
    if source.get("type") == SOURCE_SUPPLIER:
        # Р188(3): the invoice photo of the trip helps the office attach the price.
        files += [f for f in request_doc.get("invoice_file_ids") or [] if f not in files]
    common = dict(tenant_id=tenant.org_id, actor_id=actor_id, item_id=line["item_id"],
                  unit=line["unit"], quantity=_fmt(qty), request_id=request_doc["id"],
                  delivery_id=delivery_id, correlation_id=delivery_id or request_doc["id"],
                  file_ids=files or None,
                  notes=("WP-05 приемане, заявка %s%s" % (
                      request_doc.get("request_number"), (" — " + note) if note else "")))
    if source.get("type") == SOURCE_WAREHOUSE:
        dispatch_id = line.get("dispatch_movement_id")
        if not dispatch_id:
            raise err(409, "DISPATCH_MISSING", "Няма изпращане от склада за този артикул")
        inp = CommandInput(
            action=CanonicalAction.ACCEPT_PROJECT_DELIVERY, destination=project_loc,
            dispatch_movement_id=dispatch_id, accepted_quantity=_fmt(qty),
            idempotency_key="wp05:%s:%s:%d:accept" % (request_doc["id"], line["id"], leg),
            **common)
        action = CanonicalAction.ACCEPT_PROJECT_DELIVERY.value
    elif source.get("type") == SOURCE_SUPPLIER:
        inp = CommandInput(
            action=CanonicalAction.RECEIVE_FROM_SUPPLIER_TO_PROJECT,
            source=LocationKey(LocationType.SUPPLIER,
                               source.get("supplier_id") or UNKNOWN_SUPPLIER),
            destination=project_loc, unit_value=Decimal("0"),
            idempotency_key="wp05:%s:%s:%d:receive" % (request_doc["id"], line["id"], leg),
            **common)
        action = CanonicalAction.RECEIVE_FROM_SUPPLIER_TO_PROJECT.value
    else:
        raise err(409, "SOURCE_MISSING", "Заявката няма избран източник (склад / доставчик)")
    res = await run(inp)
    return {"movement_id": res.movement_id, "action": action, "replay": res.replay}


async def signal_receipts(tenant, movements) -> None:
    """Р128: „дошло е количество, закачи цена от документ" for the office — once per new
    supplier receipt, after the transaction."""
    from app.services.site_receipt_match import after_site_receipt
    from app.services.warehouse_movements import CanonicalAction
    for mv in movements:
        if mv["replay"] or mv["action"] != CanonicalAction.RECEIVE_FROM_SUPPLIER_TO_PROJECT.value:
            continue
        try:
            await after_site_receipt(tenant, mv["movement_id"])
        except Exception:                      # noqa: BLE001 — notification only
            import logging
            logging.getLogger("wp05").exception("site receipt notification failed")
