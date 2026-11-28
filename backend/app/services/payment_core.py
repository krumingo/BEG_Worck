"""
П2 step 1 (W0-05 Payment Core; decision Р117) — the ONE writer of the Payment ledger.

Canon: CLAUDE.md §2.5, §7; FLOW-006; FLOW-043 D-03 (one Payment ledger), D-08 (one
AuditEvent envelope). Plan: ``docs/architecture/P2_PAYMENT_CORE_MAP_2026-11-28.md`` §4–§5.

Every real money movement is ONE row in ``finance_payments`` (+ ``payment_allocations``
for the split of a payment over invoices). This module is the only code that writes those
two collections; ``tests/test_p2_00_payment_writers.py`` lists every other writer and the
target list is this file alone.

Step 1 scope: the operations are extracted from ``app/routes/finance.py`` (writers №1–9 of
the map) with the SAME behaviour — same documents, same ids (random or derived from the
Idempotency-Key exactly as before), same HTTP errors, same legacy ``audit_logs`` entry.
The only addition: each operation records ONE canonical W0-04 AuditEvent (D-08) in the
same database, right after the business write succeeded (an event never claims a write
that did not happen; a refused request leaves none). The legacy ``audit_logs`` entries
(``log_audit``) stay where they were, in the routes.

Public operations (the API other modules will call from step 2 on):

  * :func:`record_payment`     — one Inflow/Outflow row (manual, funding, other income /
                                 expense, invoice quick-pay)
  * :func:`transfer`           — two linked rows between own accounts
  * :func:`allocate`           — allocation rows of a payment over invoices
  * :func:`cancel_allocation`  — an allocation becomes ``cancelled`` (never deleted)
  * :func:`reverse_payment`    — the original becomes ``reversed`` + one reversal row

What is deliberately NOT here yet (open questions to the owner, plan §7 — no new business
rule is added silently, CLAUDE.md §14.5):

  * TODO(П2 step 4/8): account required + active + same tenant inside the service
    (today the routes resolve the account and answer 404 with their own message);
  * TODO(П2 §7 Q1/Q2): ``approval_policy(source, amount)`` — payment limit / two-person
    reversal (today only the tranche reversal of Р104 has two persons, outside step 1);
  * TODO(П2 §4.3 p.4, §7 Q7): verified-IBAN / cash-document checks;
  * TODO(П2 step 2–6): ``on_paid`` / ``on_reversed`` source-module callbacks, which
    replace the FG-45 refusal (``SOURCE_MODULE_REVERSAL_REQUIRED``) kept below.

Errors are still raised as ``fastapi.HTTPException`` so the HTTP responses stay byte-for-
byte what they were (debt P2-S1-D1: map domain errors to HTTP in the routes).

Test seams. The FLOW-006 fault-injection suites interrupt individual steps of a reversal
or an allocation cancel by patching names in ``app.routes.finance``. To keep those suites
unchanged, a :class:`PaymentContext` carries ``steps``: the object whose
``write_reversal_row`` / ``record_reversal_event`` / ``record_event_once`` the operations
call. The default is this module's own functions; ``finance.py`` passes delegates to its
historical names (debt P2-S1-D2: move the seams here when the suites are next touched).
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from app.services.invoice_state import PAYMENT_LOCK_STALE_SECONDS, ROW_LOCK_FIELD
from app.services.payment_state import (
    ALLOCATION_CANCELLED, PAYMENT_REVERSAL, PAYMENT_REVERSED, SOURCE_MODULE_REVERSAL_REQUIRED,
    active_allocations, active_payments, opposite_direction, source_module,
)
from app.tenancy.data_access import TenantData

SOURCE_FLOW = "FLOW-006"

#: The canonical actions this module records (one per operation).
EVENT_PAYMENT_RECORDED = "finance.payment.recorded"
EVENT_TRANSFER_RECORDED = "finance.transfer.recorded"
EVENT_PAYMENT_ALLOCATED = "finance.payment.allocated"
EVENT_ALLOCATION_CANCELLED = "finance.allocation.cancelled"
EVENT_PAYMENT_REVERSED = "finance.payment.reversed"

#: The two collections only this module writes.
LEDGER_COLLECTIONS = ("finance_payments", "payment_allocations")


# ═══════════════════════════════════════════════════════════════════ context
class _DefaultSteps:
    """The default implementation of the overridable steps (see module docstring)."""

    async def write_reversal_row(self, ctx: "PaymentContext", original: dict, now: str) -> str:
        return await write_reversal_row(ctx, original, now)

    async def record_reversal_event(self, ctx: "PaymentContext", original: dict,
                                    idempotency_key: Optional[str]) -> None:
        await record_reversal_event(ctx, original, idempotency_key)

    async def record_event_once(self, ctx: "PaymentContext", action: str, entity_type: str,
                                entity_id: str, reason: str, diff: dict,
                                idempotency_key: Optional[str]) -> None:
        await record_event_once(ctx, action, entity_type, entity_id, reason, diff, idempotency_key)


DEFAULT_STEPS = _DefaultSteps()


class PaymentContext:
    """Who writes (the session user), in which tenant (``tenant``: the server-resolved
    TenantData view, Tenant Guard / D-15) and the database handle of the tenant's
    AuditEvent chain (``db``: the same database as the business write)."""

    __slots__ = ("user", "db", "tenant", "steps")

    def __init__(self, *, user: dict, db, tenant: TenantData, steps=None):
        self.user = user
        self.db = db
        self.tenant = tenant
        self.steps = steps or DEFAULT_STEPS

    @property
    def org_id(self) -> str:
        return self.user["org_id"]


# ═══════════════════════════════════════════════════════════════════ ids
def quick_pay_payment_id(org_id: str, invoice_id: str, idempotency_key: str) -> str:
    """D5: the payment of an invoice quick-pay — one per (tenant, invoice, key)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "beg-quick-pay:%s:%s:%s" % (org_id, invoice_id, idempotency_key)))


def allocation_id(org_id: str, payment_id: str, idempotency_key: str, index: int) -> str:
    """D5: deterministic id of the index-th allocation of an allocate request — one per key."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          "beg-payment-allocation:%s:%s:%s:%d" % (org_id, payment_id, idempotency_key, index)))


def reversal_id(payment_id: str) -> str:
    """Deterministic id of THE reversal row of a payment — at most one per original."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "beg-payment-reversal:%s" % payment_id))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ═══════════════════════════════════════════════════════════════════ AuditEvent (D-08)
async def record_event(ctx: PaymentContext, action: str, entity_type: str, entity_id: str,
                       reason: Optional[str], diff: dict, idempotency_key: Optional[str], *,
                       scope_type: Optional[str] = None, scope_id: Optional[str] = None) -> None:
    """Canonical W0-04 AuditEvent in the same database as the business write (D-08), R1.
    Called after the write (an event must never claim a write that did not happen)."""
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event as append
    event = build_event(
        tenant_id=ctx.org_id, actor_type=ACTOR_HUMAN, actor_id=ctx.user["id"],
        action=action, source_flow=SOURCE_FLOW, retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type=entity_type, entity_id=entity_id, reason=reason, structured_diff=diff,
        scope_type=scope_type, scope_id=scope_id,
        effective_role_assignments=[ctx.user.get("role") or ""], idempotency_key=idempotency_key,
        source_channel="api",
    )
    await append(ctx.db, event)


async def record_event_once(ctx: PaymentContext, action: str, entity_type: str, entity_id: str,
                            reason: Optional[str], diff: dict, idempotency_key: Optional[str],
                            **scope) -> None:
    """F-70-02: the event of a once-per-entity action (a payment recorded under a derived id,
    reversed, an allocation cancelled), recorded exactly once — also on the recovery of an
    interrupted request (event identity: tenant + action + entity id)."""
    from app.audit.store import has_event
    if await has_event(ctx.db, tenant_id=ctx.org_id, action=action, entity_id=entity_id):
        return
    await record_event(ctx, action, entity_type, entity_id, reason, diff, idempotency_key, **scope)


async def _has_keyed_event(ctx: PaymentContext, action: str, entity_id: str, idempotency_key: str) -> bool:
    """The event of THIS key on this entity is already recorded (a retry of the same key)."""
    from app.audit.store import AUDIT_COLLECTION
    found = await ctx.db[AUDIT_COLLECTION].find_one(
        {"tenant_id": ctx.org_id, "action": action, "entity_id": entity_id,
         "idempotency_key": idempotency_key}, {"_id": 0, "event_id": 1})
    return found is not None


def _project_scope(project_id) -> dict:
    if isinstance(project_id, str) and project_id:
        return {"scope_type": "project", "scope_id": project_id}
    return {}


# ═══════════════════════════════════════════════════════════════════ row lock
@asynccontextmanager
async def row_lock(update, exists, row_id: str, busy_code: str, busy_message: str, not_found: str):
    """C01A-1 / Addendum C: a short exclusive lock on ONE row (payment or invoice), taken with
    one atomic conditional write. A concurrent holder → 409 ``busy_code``, nothing written;
    a missing row → 404; a lock older than PAYMENT_LOCK_STALE_SECONDS (crashed holder) can
    be taken over. Always released (by its own token). ``update(filter, change)`` and
    ``exists()`` are the caller's TenantData calls (so every access stays tenant-scoped)."""
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    stale = (now - timedelta(seconds=PAYMENT_LOCK_STALE_SECONDS)).isoformat()
    won = await update(
        {"id": row_id, "$or": [{ROW_LOCK_FIELD: {"$exists": False}},
                               {ROW_LOCK_FIELD + ".at": {"$lt": stale}}]},
        {"$set": {ROW_LOCK_FIELD: {"token": token, "at": now.isoformat()}}})
    if won.modified_count != 1:
        if not await exists():
            raise HTTPException(status_code=404, detail=not_found)
        raise HTTPException(status_code=409, detail={"error_code": busy_code, "message": busy_message})
    try:
        yield
    finally:
        await update({"id": row_id, ROW_LOCK_FIELD + ".token": token},
                     {"$unset": {ROW_LOCK_FIELD: ""}})


def payment_lock(tenant: TenantData, payment_id: str):
    """The row lock of one payment (serialises allocate / cancel / reversal of it)."""
    return row_lock(lambda flt, change: tenant.finance_payments.update_one(flt, change),
                    lambda: tenant.finance_payments.get(payment_id, {"_id": 0, "id": 1}),
                    payment_id, "PAYMENT_BUSY",
                    "Плащането се обработва от друга заявка — опитайте отново", "Payment not found")


# ═══════════════════════════════════════════════════════════════════ record_payment
async def record_payment(ctx: PaymentContext, *, direction: str, amount: float, currency: str,
                         date: str, method: Optional[str], account_id: str,
                         counterparty_name: Any, reference: Any, note: Any,
                         extra: Optional[Dict[str, Any]] = None,
                         payment_id: Optional[str] = None,
                         idempotency_key: Optional[str] = None,
                         source: str) -> dict:
    """Write ONE Inflow/Outflow row of the Payment ledger and its canonical AuditEvent.

    The caller (a route) has already checked permission, the Idempotency-Key (R29), the
    amount (``positive_amount``) and resolved the account — unchanged from before step 1.

    * ``payment_id`` None → a new random id, plain insert (one row per completed key: the
      route's ``_once`` replays a completed key without calling this again);
    * ``payment_id`` given (derived from the key, D5) → an upsert on that id: a retry of the
      same key after a failure never writes a second row, and the event is recorded once.

    ``extra`` holds the origin fields of the row (``project_id``, ``category``, …), placed
    between ``note`` and ``created_at`` exactly as the routes wrote them. The historical
    ``audit_logs`` entry (``log_audit``) stays in the route, after this call, as before.
    """
    now = _now()
    payment: Dict[str, Any] = {
        "id": payment_id or str(uuid.uuid4()),
        "org_id": ctx.org_id,
        "direction": direction,
        "amount": amount,
        "currency": currency,
        "date": date,
        "method": method,
        "account_id": account_id,
        "counterparty_name": counterparty_name,
        "reference": reference,
        "note": note,
    }
    payment.update(extra or {})
    payment["created_at"] = now
    payment["updated_at"] = now
    tenant = ctx.tenant
    if payment_id is None:
        await tenant.finance_payments.insert_one(payment)
    else:
        await tenant.finance_payments.update_one({"id": payment_id}, {"$setOnInsert": payment}, upsert=True)
    payment.pop("_id", None)

    diff = {"after": {k: payment.get(k) for k in (
        "direction", "amount", "currency", "date", "method", "account_id")}, "source": source}
    for k in ("project_id", "category"):
        if payment.get(k) is not None:
            diff["after"][k] = payment[k]
    scope = _project_scope(payment.get("project_id"))
    if payment_id is None:
        await record_event(ctx, EVENT_PAYMENT_RECORDED, "finance.payment", payment["id"], None,
                           diff, idempotency_key, **scope)
    else:
        await record_event_once(ctx, EVENT_PAYMENT_RECORDED, "finance.payment", payment["id"], None,
                                diff, idempotency_key, **scope)
    return payment


# ═══════════════════════════════════════════════════════════════════ transfer
async def transfer(ctx: PaymentContext, *, source_account: dict, destination_account: dict,
                   amount: float, date: str, note: Any,
                   idempotency_key: Optional[str] = None) -> dict:
    """Move money between two own accounts: an Outflow from the source and an Inflow to the
    destination, linked by ``transfer_id``, written together; one canonical event."""
    org = ctx.org_id
    from_id, to_id = source_account["id"], destination_account["id"]
    transfer_id = str(uuid.uuid4())
    now = _now()
    out_entry = {
        "id": str(uuid.uuid4()), "org_id": org, "direction": "Outflow", "amount": amount,
        "currency": source_account.get("currency", "EUR"), "date": date, "method": "Transfer",
        "account_id": from_id, "counterparty_name": f"Прехвърляне към {destination_account.get('name', '')}",
        "reference": transfer_id, "note": note, "transfer_id": transfer_id,
        "created_at": now, "updated_at": now,
    }
    in_entry = {
        "id": str(uuid.uuid4()), "org_id": org, "direction": "Inflow", "amount": amount,
        "currency": destination_account.get("currency", "EUR"), "date": date, "method": "Transfer",
        "account_id": to_id, "counterparty_name": f"Прехвърляне от {source_account.get('name', '')}",
        "reference": transfer_id, "note": note, "transfer_id": transfer_id,
        "created_at": now, "updated_at": now,
    }
    tenant = ctx.tenant
    await tenant.finance_payments.insert_many([out_entry, in_entry])
    await record_event(ctx, EVENT_TRANSFER_RECORDED, "finance.transfer", transfer_id, None, {
        "after": {"amount": amount, "date": date, "from_account_id": from_id, "to_account_id": to_id,
                  "payment_ids": [out_entry["id"], in_entry["id"]]}}, idempotency_key)
    return {"transfer_id": transfer_id, "out": out_entry, "in": in_entry}


# ═══════════════════════════════════════════════════════════════════ allocate
async def allocate(ctx: PaymentContext, payment_id: str, targets: Iterable[dict],
                   idempotency_key: str, *, now: Optional[str] = None) -> List[dict]:
    """Write the allocation rows of one payment and their canonical event.

    ``targets``: ``[{"id", "invoice_id", "amount"}]`` — ids derived from the key
    (:func:`allocation_id`), validated by the caller under the payment / invoice locks (D5:
    everything is checked BEFORE the first write). Each row is an upsert on its id, so a
    retry of the same key finds the rows it already wrote; the event is recorded once per
    (payment, key)."""
    now = now or _now()
    tenant = ctx.tenant
    results = []
    for t in targets:
        allocation = {
            "id": t["id"],
            "org_id": ctx.org_id,
            "payment_id": payment_id,
            "invoice_id": t["invoice_id"],
            "amount_allocated": t["amount"],
            "allocated_at": now,
        }
        await tenant.payment_allocations.update_one(
            {"id": t["id"]}, {"$setOnInsert": dict(allocation)}, upsert=True)
        results.append(allocation)
    if results and not await _has_keyed_event(ctx, EVENT_PAYMENT_ALLOCATED, payment_id, idempotency_key):
        await record_event(ctx, EVENT_PAYMENT_ALLOCATED, "finance.payment", payment_id, None, {
            "after": {"allocations": [{"id": a["id"], "invoice_id": a["invoice_id"],
                                       "amount_allocated": a["amount_allocated"]} for a in results]}},
            idempotency_key)
    return results


# ═══════════════════════════════════════════════════════════════════ cancel_allocation
async def cancel_allocation(ctx: PaymentContext, invoice_id: str, allocation: dict, reason: str,
                            idempotency_key: Optional[str], *, retry: bool) -> bool:
    """An allocation becomes ``cancelled`` (PAY-01: nothing is deleted). One conditional write
    decides the winner. Returns False — nothing written, no event — when the allocation was
    already cancelled and this is not the retry of an interrupted request; otherwise True,
    with the canonical event recorded exactly once (F-70-02)."""
    allocation_id = allocation["id"]
    tenant = ctx.tenant
    won = await tenant.payment_allocations.update_one(
        active_allocations({"id": allocation_id, "invoice_id": invoice_id}),
        {"$set": {"status": ALLOCATION_CANCELLED, "cancelled_at": _now(), "cancelled_by": ctx.user["id"],
                  "cancel_reason": reason}})
    if won.modified_count != 1 and not retry:
        return False
    await ctx.steps.record_event_once(
        ctx, EVENT_ALLOCATION_CANCELLED, "finance.payment_allocation", allocation_id, reason,
        {"status": {"before": "active", "after": ALLOCATION_CANCELLED},
         "invoice_id": invoice_id, "payment_id": allocation["payment_id"],
         "amount_allocated": allocation.get("amount_allocated")}, idempotency_key)
    return True


# ═══════════════════════════════════════════════════════════════════ reverse_payment
def source_module_refusal(payment: Optional[dict]) -> Optional[HTTPException]:
    """PAY-01-C01 Addendum A (FG-45): a payment owned by another module (pay run, hr
    advance/loan/repayment, subcontractor) is reversed in that module, not here → 409.
    TODO(П2 step 2–6): replaced by the module's ``on_reversed`` callback."""
    module = source_module(payment)
    if module is None:
        return None
    return HTTPException(status_code=409, detail={
        "error_code": SOURCE_MODULE_REVERSAL_REQUIRED, "source_module": module,
        "message": "Плащането е създадено от друг модул (%s) — сторнирайте го там" % module})


async def record_reversal_event(ctx: PaymentContext, original: dict, idempotency_key: Optional[str]) -> None:
    await ctx.steps.record_event_once(
        ctx, EVENT_PAYMENT_REVERSED, "finance.payment", original["id"],
        original.get("reversal_reason") or "", {
            "status": {"before": "active", "after": PAYMENT_REVERSED},
            "amount": original.get("amount"), "direction": original.get("direction"),
            "account_id": original.get("account_id"),
            "reversal_payment_id": original.get("reversed_by_payment_id") or reversal_id(original["id"]),
        }, idempotency_key)


async def write_reversal_row(ctx: PaymentContext, original: dict, now: str) -> str:
    """Write the reversal row of an already-reversed original. Upsert on the deterministic
    id, so a retry after a crash completes the pair and never writes a second one."""
    rev_id = original.get("reversed_by_payment_id") or reversal_id(original["id"])
    entry = {
        "org_id": original["org_id"],
        "direction": opposite_direction(original.get("direction")),
        "amount": original.get("amount", 0),
        "currency": original.get("currency", "EUR"),
        "date": now[:10],
        "method": original.get("method"),
        "account_id": original.get("account_id"),
        "counterparty_name": original.get("counterparty_name", ""),
        "reference": original.get("reference", ""),
        "note": "Сторно: %s" % (original.get("reversal_reason") or ""),
        "status": PAYMENT_REVERSAL,
        "reverses_payment_id": original["id"],
        "reversal_reason": original.get("reversal_reason"),
        "created_by": ctx.user["id"],
        "created_at": now,
        "updated_at": now,
    }
    for k in ("project_id", "category", "transfer_id", "user_id"):
        if original.get(k) is not None:
            entry[k] = original[k]
    tenant = ctx.tenant
    await tenant.finance_payments.update_one(
        {"id": rev_id, "org_id": original["org_id"]}, {"$setOnInsert": entry}, upsert=True)
    return rev_id


async def reverse_payment(ctx: PaymentContext, payment_id: str, reason: str,
                          idempotency_key: Optional[str]) -> Optional[dict]:
    """Reverse ONE active payment (FLOW-006 §Корекции, Р23: never deleted, never edited).
    One atomic conditional write decides the winner; a payment already reversed (or a
    reversal row) matches nothing → None. The original becomes ``reversed``, one reversal
    row with the opposite direction is added, one canonical event.

    C01A-1: a payment owned by another module is NEVER reversed here, whoever the caller is
    (409 SOURCE_MODULE_REVERSAL_REQUIRED). The origin fields are written once, at creation,
    so this read cannot race with the write below.
    TODO(П2 §7 Q2): ``approval_id`` / two-person reversal policy — not decided."""
    from pymongo import ReturnDocument
    tenant = ctx.tenant
    refusal = source_module_refusal(await tenant.finance_payments.get(payment_id, {"_id": 0}))
    if refusal is not None:
        raise refusal
    now = _now()
    rev_id = reversal_id(payment_id)
    original = await tenant.finance_payments.find_one_and_update(
        active_payments({"id": payment_id}),
        {"$set": {"status": PAYMENT_REVERSED, "reversed_by_payment_id": rev_id,
                  "reversed_at": now, "reversed_by": ctx.user["id"],
                  "reversal_reason": reason, "updated_at": now}},
        return_document=ReturnDocument.AFTER)
    if not original:
        return None
    original.pop("_id", None)
    await ctx.steps.write_reversal_row(ctx, original, now)
    await ctx.steps.record_reversal_event(ctx, original, idempotency_key)
    return {"payment_id": payment_id, "reversal_payment_id": rev_id}


async def repair_reversal(ctx: PaymentContext, payment: dict, idempotency_key: Optional[str] = None) -> None:
    """A reversed original whose reversal row and/or canonical AuditEvent is missing (an
    interrupted request) gets them now — the retry completes the pair AND its audit, each
    exactly once (deterministic row id + upsert; event identity = action + payment id)."""
    if payment.get("status") == PAYMENT_REVERSED:
        await ctx.steps.write_reversal_row(ctx, payment, _now())
        await ctx.steps.record_reversal_event(ctx, payment, idempotency_key)
