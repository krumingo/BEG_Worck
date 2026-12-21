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
                                 (step 2: also the owning module's own row, by name)
  * :func:`approval_gate` / :func:`approval_checkpoint` — Р118/Р119 (step 2): above the
                                 firm's limit a payment out / a reversal waits for a
                                 second person (:func:`request_approval`,
                                 :func:`decide_approval`, :func:`use_approval`)

Step 2 (subcontractors, writers №18–19): the subcontractor payment and advance rows are
written here (``record_payment(insert_once=True)``) and reversed here
(``reverse_payment(owner_module="subcontractor")``); the module keeps its obligation (cap,
advance) in step around the call.

What is deliberately NOT here yet (open questions to the owner, plan §7 — no new business
rule is added silently, CLAUDE.md §14.5):

  * TODO(П2 step 4/8): account required + active + same tenant inside the service
    (today the routes resolve the account and answer 404 with their own message);
  * DONE in step 2 (Р118/Р119): ``approval_policy`` + the approval store. Debts:
    P2-S2-D1 the store is a payment hook, not the W0-07 runtime (moves there with W0-07);
    P2-S2-D2 an approval never expires; P2-S2-D3 CLOSED (Р119): DELETE /finance/payments
    and the allocation cancel that reverses a payment check the limit too;
    Р131: a partly deducted subcontractor advance is reversed for its undeducted part
    (:func:`reverse_payment_part`);
    P2-S2-D4 an interrupted advance reversal keeps the advance held (not deductible,
    still counted as taken) until the SAME key is sent again; no sweeper;
    P2-S2-D5 no screen for the limit / the approvals (FIXES_2026-11-16 Q5: separate step);
  * TODO(П2 §4.3 p.4, §7 Q7): verified-IBAN / cash-document checks;
  * TODO(П2 step 3–6): the other modules (tranches, hr advances, pay runs) reverse through
    ``reverse_payment(owner_module=…)`` as the subcontractor module does since step 2; the
    FG-45 refusal (``SOURCE_MODULE_REVERSAL_REQUIRED``) stays for every FINANCE caller.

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

import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.models.finance import ACCOUNT_KIND_ACCOUNTABLE
from app.services.invoice_state import PAYMENT_LOCK_STALE_SECONDS, ROW_LOCK_FIELD
from app.services.payment_state import (
    ALLOCATION_CANCELLED, PAYMENT_REVERSAL, PAYMENT_REVERSED, SOURCE_MODULE_REVERSAL_REQUIRED,
    active_allocations, active_payments, opposite_direction, source_module,
)
from app.tenancy.data_access import TenantData

logger = logging.getLogger(__name__)

SOURCE_FLOW = "FLOW-006"

#: The canonical actions this module records (one per operation).
EVENT_PAYMENT_RECORDED = "finance.payment.recorded"
EVENT_TRANSFER_RECORDED = "finance.transfer.recorded"
EVENT_PAYMENT_ALLOCATED = "finance.payment.allocated"
EVENT_ALLOCATION_CANCELLED = "finance.allocation.cancelled"
EVENT_PAYMENT_REVERSED = "finance.payment.reversed"
EVENT_PAYMENT_PARTIALLY_REVERSED = "finance.payment.partially_reversed"
EVENT_DAY_TOTAL_WARNING = "finance.payment.day_total_warning"      # Р205
EVENT_CASH_NEGATIVE_WARNING = "finance.payment.cash_negative_warning"    # Р206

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
    AuditEvent chain (``db``: the same database as the business write). ``warnings``: the
    Р205 / Р206 warnings of the payments recorded under this context (:func:`warnings_of`)."""

    __slots__ = ("user", "db", "tenant", "steps", "warnings")

    def __init__(self, *, user: dict, db, tenant: TenantData, steps=None):
        self.user = user
        self.db = db
        self.tenant = tenant
        self.steps = steps or DEFAULT_STEPS
        self.warnings: List[dict] = []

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


def partial_reversal_id(payment_id: str) -> str:
    """Deterministic id of THE partial-reversal row of a payment (Р131) — at most one."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "beg-payment-partial-reversal:%s" % payment_id))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ═══════════════════════════════════════════════════════════════════ AuditEvent (D-08)
async def record_event(ctx: PaymentContext, action: str, entity_type: str, entity_id: str,
                       reason: Optional[str], diff: dict, idempotency_key: Optional[str], *,
                       scope_type: Optional[str] = None, scope_id: Optional[str] = None,
                       approval_id: Optional[str] = None) -> None:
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
        source_channel="api", approval_id=approval_id,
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
                         source: str,
                         source_ref: Optional[Dict[str, Any]] = None,
                         insert_once: bool = False,
                         now: Optional[str] = None,
                         approval_id: Optional[str] = None) -> dict:
    """Write ONE Inflow/Outflow row of the Payment ledger and its canonical AuditEvent.

    The caller (a route) has already checked permission, the Idempotency-Key (R29), the
    amount (``positive_amount``) and resolved the account — unchanged from before step 1.

    * ``payment_id`` None → a new random id, plain insert (one row per completed key: the
      route's ``_once`` replays a completed key without calling this again);
    * ``payment_id`` given (derived from the key, D5) → an upsert on that id: a retry of the
      same key after a failure never writes a second row, and the event is recorded once.

    * ``insert_once`` (П2 step 2, the subcontractor module): ``payment_id`` is required and
      becomes the row's ``_id`` (SEC-01-C03-C / F-69-01) — one atomic insert; a duplicate
      ``_id`` means this key's row is already there (an earlier or concurrent attempt of
      the same key), not an error. The row is the same document the module wrote before.

    ``extra`` holds the origin fields of the row (``project_id``, ``category``, …), placed
    between ``note`` and ``created_at`` exactly as the routes wrote them. ``source_ref``
    (ids of the module's obligation) and ``approval_id`` (Р118) only go into the event.
    The historical ``audit_logs`` entry (``log_audit``) stays in the route, as before.
    """
    now = now or _now()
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
    if insert_once:
        if payment_id is None:
            raise ValueError("insert_once needs a derived payment_id")
        payment["_id"] = payment_id
        try:
            await tenant.finance_payments.insert_one(payment)
        except DuplicateKeyError as exc:
            pattern = (getattr(exc, "details", None) or {}).get("keyPattern") or {}
            if set(pattern) != {"_id"}:
                raise
    elif payment_id is None:
        await tenant.finance_payments.insert_one(payment)
    else:
        await tenant.finance_payments.update_one({"id": payment_id}, {"$setOnInsert": payment}, upsert=True)
    payment.pop("_id", None)

    diff = {"after": {k: payment.get(k) for k in (
        "direction", "amount", "currency", "date", "method", "account_id")}, "source": source}
    for k in ("project_id", "category"):
        if payment.get(k) is not None:
            diff["after"][k] = payment[k]
    if source_ref:
        diff["source_ref"] = dict(source_ref)
    scope = _project_scope(payment.get("project_id"))
    if approval_id:
        scope["approval_id"] = approval_id
    if payment_id is None:
        await record_event(ctx, EVENT_PAYMENT_RECORDED, "finance.payment", payment["id"], None,
                           diff, idempotency_key, **scope)
    else:
        await record_event_once(ctx, EVENT_PAYMENT_RECORDED, "finance.payment", payment["id"], None,
                                diff, idempotency_key, **scope)
    if direction == "Outflow":
        found = await _warn(ctx, payment["id"], idempotency_key, scope)
        if found:
            payment["payment_warnings"] = _visible(ctx, found)
    return payment


# ═══════════════════════════════════════════════════════════════════ Р205: the day's total
# Р205 (Krum, 21.12.2026, „Само предупреждение“): the limit (Р118) is about ONE payment. When
# the payments out to the same person / counterparty of one day (Bulgarian time, by the
# moment they are recorded) pass the limit TOGETHER and the new one alone does not, the new
# payment goes through at once and carries a warning: in the answer, on its ledger row
# (``payment_warnings``) and as one AuditEvent with the count, the total and the limit.
# Counted: the active Outflow rows of :func:`record_payment` (salary, advance, tranche,
# invoice, …). Not counted: reversed rows; both legs of :func:`transfer` (own accounts, Р132,
# and the accountable cash, Р194); an approved receipt (``receipt_id``) — that money left
# when the thing was bought, its approval day says nothing about it.
WARNING_DAY_TOTAL = "DAY_TOTAL_ABOVE_LIMIT"
PAY_DAY_ZONE = ZoneInfo("Europe/Sofia")
#: fallback names the modules write when the payee has none: they identify nobody
_NO_NAME = frozenset({"", "служител", "работник", "подизпълнител"})


def pay_day(created_at: str) -> tuple:
    """``(day, from, to)``: the Bulgarian calendar day of a UTC ISO moment and its bounds
    as UTC ISO strings (``from`` <= created_at < ``to``), as ``created_at`` is stored."""
    day = datetime.fromisoformat(created_at).astimezone(PAY_DAY_ZONE).date()

    def midnight(d):
        return datetime(d.year, d.month, d.day, tzinfo=PAY_DAY_ZONE).astimezone(timezone.utc).isoformat()
    return day.isoformat(), midnight(day), midnight(day + timedelta(days=1))


def _payee_name(row: dict) -> str:
    name = " ".join(str(row.get("counterparty_name") or "").split()).strip("\"'„“”«» ").casefold()
    return "" if name in _NO_NAME else name


def same_payee(a: dict, b: dict) -> bool:
    """The same person: by ``user_id`` when both rows have one, else by the payee's name
    (a subcontractor, supplier or manual payment row has no user id)."""
    if a.get("user_id") and b.get("user_id"):
        return a["user_id"] == b["user_id"]
    name = _payee_name(a)
    return bool(name) and name == _payee_name(b)


async def _day_total_warning(ctx: PaymentContext, row: dict) -> Optional[dict]:
    tenant = ctx.tenant
    limit = await approval_limit(tenant)
    if limit is None or row.get("transfer_id") or row.get("receipt_id") \
            or approval_policy(row["amount"], limit) != POLICY_NONE:
        return None                             # alone above the limit: the second person (Р118)
    day, start, end = pay_day(row["created_at"])
    rows = await tenant.finance_payments.find(active_payments({
        "direction": "Outflow", "currency": row.get("currency"),
        "created_at": {"$gte": start, "$lt": end},
        "transfer_id": {"$exists": False}, "receipt_id": {"$exists": False}}),
        {"_id": 0, "id": 1, "amount": 1, "partially_reversed_amount": 1, "user_id": 1,
         "counterparty_name": 1}).to_list(None)
    rows = [r for r in rows if r["id"] == row["id"] or same_payee(r, row)]
    total = round(sum(float(r.get("amount") or 0) - float(r.get("partially_reversed_amount") or 0)
                      for r in rows), 2)
    if approval_policy(total, limit) == POLICY_NONE:
        return None
    payee, currency = row.get("counterparty_name") or "", row.get("currency") or "EUR"
    return {
        "code": WARNING_DAY_TOTAL, "payment_id": row["id"], "payee": payee, "day": day,
        "count": len(rows), "total": total, "limit": limit, "currency": currency,
        "message": "%s: %d плащания днес, общо %.2f %s. Заедно са над лимита от %.2f за едно "
                   "плащане. Плащането е записано." % (payee, len(rows), total, currency, limit)}


# ═══════════════════════════════════════════════════════════════════ Р206: cash below zero
# Р206 (Krum, 21.12.2026, „Запис + предупреждение“): money out of a cash desk that leaves
# its balance below zero is recorded and warns — also when the desk was already below zero.
# Every Outflow counts, a transfer to another own account too: the desk is short either way.
# Not a bank account; not a person's accountable cash (Р194), where a balance below zero is
# the normal „the company owes the person“ (Р123).
WARNING_CASH_NEGATIVE = "CASH_BALANCE_NEGATIVE"
#: who sees a cash desk and its balance (GET /finance/accounts); others get the text only
CASH_VIEW_ROLES = frozenset({"Owner", "Admin", "Accountant"})


async def account_balance(tenant: TenantData, account: dict) -> float:
    """The balance of a cash / bank account, computed from the ledger: opening + active
    Inflow − active Outflow. The one the accounts screen shows and Р206 warns about."""
    totals = {}
    for direction in ("Inflow", "Outflow"):
        rows = await tenant.finance_payments.aggregate([
            {"$match": active_payments({"account_id": account["id"], "direction": direction})},
            {"$group": {"_id": None, "total": {"$sum": "$amount"}}}]).to_list(1)
        totals[direction] = rows[0]["total"] if rows else 0
    opening = account.get("opening_balance", account.get("balance", 0)) or 0
    return round(opening + totals["Inflow"] - totals["Outflow"], 2)


def is_cash_desk(account: Optional[dict]) -> bool:
    return bool(account) and account.get("kind") != ACCOUNT_KIND_ACCOUNTABLE \
        and (account.get("type") or account.get("account_type")) == "Cash"


async def _cash_negative_warning(ctx: PaymentContext, row: dict) -> Optional[dict]:
    tenant = ctx.tenant
    account = await tenant.financial_accounts.get(row.get("account_id"), {"_id": 0})
    if not is_cash_desk(account):
        return None
    balance = await account_balance(tenant, account)
    if balance >= 0:
        return None
    name, currency = account.get("name") or "Каса", account.get("currency") or "EUR"
    return {
        "code": WARNING_CASH_NEGATIVE, "payment_id": row["id"], "account_id": account["id"],
        "account_name": name, "balance": balance, "currency": currency,
        "message": "„%s“ е на минус след това плащане: %.2f %s. Плащането е записано."
                   % (name, balance, currency)}


# ═══════════════════════════════════════════════════════════════════ warnings (Р205, Р206)
#: warning → (its computation, its AuditEvent, the fields of the warning the event keeps)
_WARNINGS = {
    WARNING_DAY_TOTAL: (_day_total_warning, EVENT_DAY_TOTAL_WARNING,
                        ("day", "count", "total", "limit", "currency")),
    WARNING_CASH_NEGATIVE: (_cash_negative_warning, EVENT_CASH_NEGATIVE_WARNING,
                            ("account_id", "account_name", "balance", "currency")),
}


async def _warn(ctx: PaymentContext, payment_id: str, idempotency_key: Optional[str],
                scope: dict) -> List[dict]:
    """The warnings of an Outflow just written: stored on its ledger row, one AuditEvent each
    (a retry of the same key finds both). Runs after the write, so two concurrent payments
    see each other. The money has already moved: a failure here is logged and never fails
    the request — a retry could pay twice."""
    tenant = ctx.tenant
    try:
        row = await tenant.finance_payments.get(payment_id, {"_id": 0})
        if not row:
            return []
        found = row.get("payment_warnings") or []
        if not found:
            for code, (compute, _event, _keep) in _WARNINGS.items():
                try:
                    warning = await compute(ctx, row)
                except Exception:
                    logger.exception("%s check failed for payment %s", code, payment_id)
                    continue
                if warning:
                    found.append(warning)
            if found:
                await tenant.finance_payments.update_one(
                    {"id": payment_id}, {"$set": {"payment_warnings": found}})
        ctx.warnings.extend(found)
        for warning in found:
            _compute, event, keep = _WARNINGS[warning["code"]]
            await record_event_once(ctx, event, "finance.payment", payment_id, None, {
                **{k: warning[k] for k in keep}, "amount": row["amount"],
                "payee_user_id": row.get("user_id")}, idempotency_key, **scope)
        return found
    except Exception:
        logger.exception("payment warnings failed for payment %s", payment_id)
        return []


def _visible(ctx: PaymentContext, warnings: List[dict]) -> List[dict]:
    """Р206: the balance of a cash desk only for a role that sees the desk."""
    if ctx.user.get("role") in CASH_VIEW_ROLES:
        return [dict(w) for w in warnings]
    return [w if w["code"] != WARNING_CASH_NEGATIVE else {
        **{k: v for k, v in w.items() if k != "balance"},
        "message": "„%s“ е на минус след това плащане. Плащането е записано." % w["account_name"]}
        for w in warnings]


def warnings_of(ctx: PaymentContext) -> dict:
    """``{"payment_warnings": [...]}`` for the answer of a paying route; ``{}`` without any."""
    return {"payment_warnings": _visible(ctx, ctx.warnings)} if ctx.warnings else {}


async def replayed_warnings(ctx: PaymentContext, payment_id: Optional[str]) -> dict:
    """:func:`warnings_of` for a replayed request, read from its ledger row. The modules do not
    copy the warnings on their own records: those have more readers than the ledger."""
    tenant = ctx.tenant
    row = await tenant.finance_payments.get(payment_id, {"_id": 0, "payment_warnings": 1}) \
        if payment_id else None
    found = (row or {}).get("payment_warnings")
    return {"payment_warnings": _visible(ctx, found)} if found else {}


# ═══════════════════════════════════════════════════════════════════ transfer
async def transfer(ctx: PaymentContext, *, source_account: dict, destination_account: dict,
                   amount: float, date: str, note: Any,
                   idempotency_key: Optional[str] = None,
                   extra: Optional[Dict[str, Any]] = None) -> dict:
    """Move money between two own accounts: an Outflow from the source and an Inflow to the
    destination, linked by ``transfer_id``, written together; one canonical event.

    RC90 WP-07: ``extra`` (optional) holds origin fields written on BOTH legs (e.g. the
    accountable-cash kind of the move, Р194) — absent, the rows are exactly as before."""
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
    for leg in (out_entry, in_entry):
        for k, v in (extra or {}).items():
            leg.setdefault(k, v)
    tenant = ctx.tenant
    await tenant.finance_payments.insert_many([out_entry, in_entry])
    await record_event(ctx, EVENT_TRANSFER_RECORDED, "finance.transfer", transfer_id, None, {
        "after": {"amount": amount, "date": date, "from_account_id": from_id, "to_account_id": to_id,
                  "payment_ids": [out_entry["id"], in_entry["id"]]}}, idempotency_key)
    await _warn(ctx, out_entry["id"], idempotency_key, {})       # Р206: the source desk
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
    П2 step 2: the subcontractor module reverses through ``reverse_payment(owner_module=
    "subcontractor")`` (POST /subcontractor-payments/{id}/reversal)."""
    module = source_module(payment)
    if module is None:
        return None
    return HTTPException(status_code=409, detail={
        "error_code": SOURCE_MODULE_REVERSAL_REQUIRED, "source_module": module,
        "message": "Плащането е създадено от друг модул (%s) — сторнирайте го там" % module})


PAYMENT_OWNER_MISMATCH = "PAYMENT_OWNER_MISMATCH"


def owner_mismatch(row: Optional[dict], owner_module: str) -> HTTPException:
    """AUDIT-2 (Р104/Р117): a module names itself to reverse its OWN row; a row of another
    module, or a finance-owned row (no owner), is never reversed that way → 409."""
    return HTTPException(status_code=409, detail={
        "error_code": PAYMENT_OWNER_MISMATCH, "source_module": source_module(row),
        "requested_by_module": owner_module,
        "message": "Плащането не е на този модул — не може да се сторнира оттук"})


async def record_reversal_event(ctx: PaymentContext, original: dict, idempotency_key: Optional[str]) -> None:
    await ctx.steps.record_event_once(
        ctx, EVENT_PAYMENT_REVERSED, "finance.payment", original["id"],
        original.get("reversal_reason") or "", {
            "status": {"before": "active", "after": PAYMENT_REVERSED},
            "amount": original.get("amount"), "direction": original.get("direction"),
            "account_id": original.get("account_id"),
            "reversal_payment_id": original.get("reversed_by_payment_id") or reversal_id(original["id"]),
            **({"approval_id": original["reversal_approval_id"]}
               if original.get("reversal_approval_id") else {}),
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
    for k in ("project_id", "category", "transfer_id", "user_id",
              # П2 step 2: the subcontractor module's link (its own reversal, never finance's)
              "subcontractor_payment_id", "subcontractor_advance",
              # FIX-PAY-02: a contract tranche's reversal row names its tranche too (traceability)
              "contract_payment_id", "tranche_index"):
        if original.get(k) is not None:
            entry[k] = original[k]
    tenant = ctx.tenant
    await tenant.finance_payments.update_one(
        {"id": rev_id, "org_id": original["org_id"]}, {"$setOnInsert": entry}, upsert=True)
    return rev_id


async def reverse_payment(ctx: PaymentContext, payment_id: str, reason: str,
                          idempotency_key: Optional[str], *, owner_module: Optional[str] = None,
                          approval_id: Optional[str] = None) -> Optional[dict]:
    """Reverse ONE active payment (FLOW-006 §Корекции, Р23: never deleted, never edited).
    One atomic conditional write decides the winner; a payment already reversed (or a
    reversal row) matches nothing → None. The original becomes ``reversed``, one reversal
    row with the opposite direction is added, one canonical event.

    C01A-1: a payment owned by another module is NEVER reversed by a finance caller (409
    SOURCE_MODULE_REVERSAL_REQUIRED). П2 step 2: the owning module itself reverses its row
    here by naming itself (``owner_module`` == ``source_module(row)``, e.g. "subcontractor")
    — one reversal mechanism for every flow; the module keeps its obligation in step around
    this call. The origin fields are written once, at creation, so this read cannot race
    with the write below.

    ``approval_id`` (Р118/Р119): the approved second-person request this reversal executes;
    the module checked it with :func:`require_approval` before calling. Kept on the original
    (``reversal_approval_id``) and in the event."""
    from pymongo import ReturnDocument
    tenant = ctx.tenant
    row = await tenant.finance_payments.get(payment_id, {"_id": 0})
    if owner_module is None:
        refusal = source_module_refusal(row)
        if refusal is not None:
            raise refusal
    elif row is not None and source_module(row) != owner_module:
        raise owner_mismatch(row, owner_module)   # AUDIT-2: a module reverses ONLY its own row
    now = _now()
    rev_id = reversal_id(payment_id)
    change = {"status": PAYMENT_REVERSED, "reversed_by_payment_id": rev_id,
              "reversed_at": now, "reversed_by": ctx.user["id"],
              "reversal_reason": reason, "updated_at": now}
    if approval_id:
        change["reversal_approval_id"] = approval_id
    original = await tenant.finance_payments.find_one_and_update(
        active_payments({"id": payment_id, "partial_reversal_payment_id": {"$exists": False}}),
        {"$set": change}, return_document=ReturnDocument.AFTER)
    if not original:
        return None
    original.pop("_id", None)
    await ctx.steps.write_reversal_row(ctx, original, now)
    await ctx.steps.record_reversal_event(ctx, original, idempotency_key)
    return {"payment_id": payment_id, "reversal_payment_id": rev_id}


async def reverse_payment_part(ctx: PaymentContext, payment_id: str, amount: float, reason: str,
                               idempotency_key: Optional[str], *, owner_module: str,
                               approval_id: Optional[str] = None) -> dict:
    """Р131 (Krum, Q78): reverse PART of one active payment — the subcontractor advance of
    which some was already deducted on acts. The original stays counted (the deducted part
    was really paid) and is marked ``partially_reversed_amount`` (never edited otherwise);
    ONE counted row in the opposite direction for ``amount`` is added (its id derived from
    the original: at most one), + ONE canonical event. A retry of an interrupted call
    completes the row and the event, each exactly once, with the amount stored on the
    original. Only the owning module calls it (``owner_module`` == the row's module); a
    finance caller is refused as for a full reversal (FG-45)."""
    from pymongo import ReturnDocument
    tenant = ctx.tenant
    row = await tenant.finance_payments.get(payment_id, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail="Payment not found")
    if source_module(row) != owner_module:
        raise owner_mismatch(row, owner_module)   # AUDIT-2: a module reverses ONLY its own row
    rid, now = partial_reversal_id(payment_id), _now()
    amount = round(float(amount), 2)
    if row.get("partial_reversal_payment_id") != rid:
        if not (0 < amount < float(row.get("amount") or 0) - _LIMIT_CENT):
            raise ValueError("a partial reversal is > 0 and below the payment's amount")
        change = {"partial_reversal_payment_id": rid, "partially_reversed_amount": amount,
                  "partially_reversed_at": now, "partially_reversed_by": ctx.user["id"],
                  "partial_reversal_reason": reason, "updated_at": now}
        if approval_id:
            change["partial_reversal_approval_id"] = approval_id
        won = await tenant.finance_payments.find_one_and_update(
            active_payments({"id": payment_id, "partial_reversal_payment_id": {"$exists": False}}),
            {"$set": change}, return_document=ReturnDocument.AFTER, projection={"_id": 0})
        row = won or await tenant.finance_payments.get(payment_id, {"_id": 0})
        if row.get("partial_reversal_payment_id") != rid:
            raise HTTPException(status_code=409, detail={
                "error_code": "PAYMENT_ALREADY_REVERSED", "message": "Плащането вече е сторнирано"})
    amount = float(row["partially_reversed_amount"])
    entry = {"id": rid, "org_id": ctx.org_id, "direction": opposite_direction(row["direction"]),
             "amount": amount, "currency": row.get("currency"), "date": now[:10],
             "method": row.get("method"), "account_id": row.get("account_id"),
             "counterparty_name": row.get("counterparty_name"), "reference": row.get("reference"),
             "note": "Частично сторно: %s" % (row.get("partial_reversal_reason") or reason),
             "partial_reversal_of": payment_id, "created_at": now, "updated_at": now}
    for k in ("project_id", "subcontractor_payment_id", "subcontractor_advance"):
        if row.get(k) is not None:
            entry[k] = row[k]
    await tenant.finance_payments.update_one({"id": rid}, {"$setOnInsert": entry}, upsert=True)
    await record_event_once(ctx, EVENT_PAYMENT_PARTIALLY_REVERSED, "finance.payment", payment_id,
                            row.get("partial_reversal_reason") or reason, {
                                "before": {"amount": row.get("amount")},
                                "reversed_amount": amount,
                                "kept_amount": round(float(row["amount"]) - amount, 2),
                                "direction": row.get("direction"), "account_id": row.get("account_id"),
                                "partial_reversal_payment_id": rid,
                                **({"approval_id": row["partial_reversal_approval_id"]}
                                   if row.get("partial_reversal_approval_id") else {}),
                            }, idempotency_key, **_project_scope(row.get("project_id")))
    return {"payment_id": payment_id, "reversal_payment_id": rid, "amount": amount}


async def repair_reversal(ctx: PaymentContext, payment: dict, idempotency_key: Optional[str] = None) -> None:
    """A reversed original whose reversal row and/or canonical AuditEvent is missing (an
    interrupted request) gets them now — the retry completes the pair AND its audit, each
    exactly once (deterministic row id + upsert; event identity = action + payment id)."""
    if payment.get("status") == PAYMENT_REVERSED:
        await ctx.steps.write_reversal_row(ctx, payment, _now())
        await ctx.steps.record_reversal_event(ctx, payment, idempotency_key)


# ═══════════════════════════════════════════════════════════════════ Approval (Р118 / Р119)
# Р118 (Krum, 28.11.2026, Q66): the amount above which ONE payment waits for a SECOND
# person (Owner, Admin or Accountant — never the one who asked) is a setting of the firm;
# off by default (no second person: the role rights and the audit stay). Changing it is an
# important, audited action; only Owner/Admin change it (FIXES_2026-11-16 Q2: the
# Accountant pays and must not switch off the control over themselves).
# Р119 (Q67): a reversal needs the second person only above the same limit.
# FIXES_2026-11-16 Q3/Q4: the subcontractor payment and advance, and the finance module's
# own payments (manual payment, invoice quick-pay), all check the one limit, here.
#
# The approval is a small record in ``payment_approvals`` (tenant-owned, FAMILY_PAYMENTS),
# bound to the EXACT request (CLAUDE §8: action + request fingerprint + amount):
#
#   request (over the limit, no approval_id)  → ``pending``  (202 to the caller)
#   another person approves / rejects          → ``approved`` / ``rejected``
#   the same request again WITH approval_id    → ``used`` (once; then the money moves)
#
# W0-07 (the canonical DQ/Approval runtime) does not exist yet; this store is the payment
# hook it will take over (debt P2-S2-D1). Nothing here moves money.
POLICY_NONE = "none"
POLICY_SECOND_PERSON = "second_person"
APPROVAL_PENDING, APPROVAL_APPROVED = "pending", "approved"
APPROVAL_REJECTED, APPROVAL_USED = "rejected", "used"
APPROVAL_LIMIT_SETTING = "payment_approval_limit"
EVENT_APPROVAL_LIMIT_CHANGED = "finance.payment_approval_limit.changed"
EVENT_APPROVAL_REQUESTED = "finance.payment_approval.requested"
EVENT_APPROVAL_APPROVED = "finance.payment_approval.approved"
EVENT_APPROVAL_REJECTED = "finance.payment_approval.rejected"
EVENT_APPROVAL_USED = "finance.payment_approval.used"
EVENT_APPROVAL_RELEASED = "finance.payment_approval.released"
_APPROVAL_ENTITY = "finance.payment_approval"
_LIMIT_CENT = 0.005


def _limit_doc_id(org_id: str) -> str:
    return "%s_%s" % (APPROVAL_LIMIT_SETTING, org_id)


def _key_ref(ctx: PaymentContext, key: Optional[str]) -> str:
    """The caller's Idempotency-Key as the money writes register it (user + key)."""
    return "%s:%s" % (ctx.user["id"], (key or "").strip())


def _valid_limit(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return round(value, 2) if value > 0 and value == value and value != float("inf") else None


async def approval_limit(tenant: TenantData) -> Optional[float]:
    """The firm's limit (Р118), or None when the setting is off (the default)."""
    doc = await tenant.settings.find_one({"_id": _limit_doc_id(tenant.org_id)},
                                         {"_id": 0, "limit": 1})
    return _valid_limit((doc or {}).get("limit"))


def approval_policy(amount: float, limit: Optional[float]) -> str:
    """Р118/Р119: ``second_person`` when the amount is ABOVE the limit; ``none`` when it is
    at or below it, or when the limit is off."""
    if limit is None:
        return POLICY_NONE
    return POLICY_SECOND_PERSON if float(amount) > limit + _LIMIT_CENT else POLICY_NONE


async def set_approval_limit(ctx: PaymentContext, limit: Optional[float], reason: str,
                             idempotency_key: str) -> dict:
    """Turn the limit on / change it / turn it off (``None``). The caller checked the role
    (Owner/Admin) and the reason. An unchanged value writes nothing and records nothing; a
    change is written, then ONE canonical event (before → after), also when a retry of the
    same key finds its write done but its event missing."""
    tenant, doc_id = ctx.tenant, _limit_doc_id(ctx.org_id)
    key = _key_ref(ctx, idempotency_key)
    current = await tenant.settings.find_one({"_id": doc_id}, {"_id": 0}) or {}
    if current.get("last_key") == key:                  # a retry of THIS change
        before, after = _valid_limit(current.get("previous_limit")), _valid_limit(current.get("limit"))
    else:
        before, after = _valid_limit(current.get("limit")), limit
        if before == after:
            return {"limit": after, "enabled": after is not None, "changed": False}
        now = _now()
        await tenant.settings.update_one({"_id": doc_id}, {"$set": {
            "org_id": ctx.org_id, "limit": after, "previous_limit": before, "last_key": key,
            "reason": reason, "updated_by": ctx.user["id"], "updated_at": now}}, upsert=True)
    if not await _has_keyed_event(ctx, EVENT_APPROVAL_LIMIT_CHANGED, doc_id, idempotency_key):
        await record_event(ctx, EVENT_APPROVAL_LIMIT_CHANGED, "finance.payment_approval_limit",
                           doc_id, reason, {"before": {"limit": before}, "after": {"limit": after}},
                           idempotency_key)
    return {"limit": after, "enabled": after is not None, "changed": True}


def _approval_error(code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=409, detail={"error_code": code, "message": message, **extra})


class ApprovalGate:
    """What the limit says about one request: ``required`` (over the limit, or the caller
    brought an approval) and the verified ``approval`` it brought, if any."""

    __slots__ = ("required", "approval", "limit")

    def __init__(self, required: bool, approval: Optional[dict], limit: Optional[float]):
        self.required, self.approval, self.limit = required, approval, limit

    @property
    def approval_id(self) -> Optional[str]:
        return (self.approval or {}).get("id")

    @property
    def must_ask(self) -> bool:
        """Over the limit and no approval brought → a pending approval is created (202)."""
        return self.required and self.approval is None


async def approval_gate(ctx: PaymentContext, *, action: str, amount: float, request: Any,
                        approval_id: Any, idempotency_key: str) -> ApprovalGate:
    """Read-only check, BEFORE any write. An ``approval_id`` brought by the caller is always
    verified (approved by another person, for THIS action, THIS exact request and amount,
    not used by another key) — else 409, nothing written."""
    limit = await approval_limit(ctx.tenant)
    if approval_id is None or approval_id == "":
        return ApprovalGate(approval_policy(amount, limit) == POLICY_SECOND_PERSON, None, limit)
    if not isinstance(approval_id, str):
        raise _approval_error("APPROVAL_INVALID", "Невалидно одобрение")
    from app.audit.idempotency import request_fingerprint
    tenant = ctx.tenant
    appr = await tenant.payment_approvals.find_one({"id": approval_id}, {"_id": 0})
    if not appr:
        raise _approval_error("APPROVAL_INVALID", "Одобрението не е намерено")
    if (appr.get("action") != action or appr.get("request_fingerprint") != request_fingerprint(request)
            or abs(float(appr.get("amount") or 0) - float(amount)) > _LIMIT_CENT):
        raise _approval_error("APPROVAL_MISMATCH",
                              "Одобрението е за друго плащане — сумата или данните се различават")
    status = appr.get("status")
    if status == APPROVAL_USED and appr.get("used_by_key") == _key_ref(ctx, idempotency_key):
        return ApprovalGate(True, appr, limit)            # a retry of the request that used it
    if status == APPROVAL_USED:
        raise _approval_error("APPROVAL_ALREADY_USED", "Одобрението вече е използвано")
    if status != APPROVAL_APPROVED:
        raise _approval_error("APPROVAL_NOT_APPROVED", "Плащането още не е одобрено от втори човек",
                              approval_status=status)
    return ApprovalGate(True, appr, limit)


async def request_approval(ctx: PaymentContext, *, approval_id: str, action: str, amount: float,
                           currency: str, request: Any, subject: Dict[str, Any],
                           limit: Optional[float], idempotency_key: str) -> dict:
    """The pending approval of one request over the limit (its id derived from the caller's
    key: a retry never creates a second one) + one canonical event. No money moves."""
    from app.audit.idempotency import request_fingerprint
    now = _now()
    doc = {"_id": approval_id, "id": approval_id, "org_id": ctx.org_id,
           "status": APPROVAL_PENDING, "action": action, "amount": round(float(amount), 2),
           "currency": currency, "limit": limit, "subject": subject, "request": request,
           "request_fingerprint": request_fingerprint(request),
           "requested_by": ctx.user["id"], "requested_by_email": ctx.user.get("email", ""),
           "requested_at": now, "idempotency_key": idempotency_key}
    tenant = ctx.tenant
    try:
        await tenant.payment_approvals.insert_one(doc)
    except DuplicateKeyError as exc:
        pattern = (getattr(exc, "details", None) or {}).get("keyPattern") or {}
        if set(pattern) != {"_id"}:
            raise
    stored = await tenant.payment_approvals.find_one({"id": approval_id}, {"_id": 0})
    await record_event_once(ctx, EVENT_APPROVAL_REQUESTED, _APPROVAL_ENTITY, approval_id, None,
                            {"after": {"status": APPROVAL_PENDING, "action": action,
                                       "amount": stored["amount"], "limit": limit},
                             "subject": subject}, idempotency_key, **_project_scope(subject.get("project_id")))
    return stored


async def decide_approval(ctx: PaymentContext, approval_id: str, *, approve: bool,
                          reason: str, idempotency_key: str) -> dict:
    """The second person's answer. Approve: never the person who asked (Р118 „друг човек“)
    → 409 APPROVAL_SAME_PERSON. Only a ``pending`` approval is decided (one atomic
    conditional write decides between concurrent answers); the same answer again by the
    same person returns the decision. One canonical event."""
    from pymongo import ReturnDocument
    tenant, uid = ctx.tenant, ctx.user["id"]
    target = APPROVAL_APPROVED if approve else APPROVAL_REJECTED
    appr = await tenant.payment_approvals.find_one({"id": approval_id}, {"_id": 0})
    if not appr:
        raise HTTPException(status_code=404, detail="Approval not found")
    if approve and appr.get("requested_by") == uid:
        raise _approval_error("APPROVAL_SAME_PERSON",
                              "Плащането се одобрява от друг човек, не от този, който го е поискал")
    if appr.get("status") == APPROVAL_PENDING:
        flt = {"id": approval_id, "status": APPROVAL_PENDING}
        if approve:
            flt["requested_by"] = {"$ne": uid}
        won = await tenant.payment_approvals.find_one_and_update(flt, {"$set": {
            "status": target, "decided_by": uid, "decided_at": _now(), "decision_reason": reason}},
            return_document=ReturnDocument.AFTER, projection={"_id": 0})
        appr = won or await tenant.payment_approvals.find_one({"id": approval_id}, {"_id": 0})
    decided_here = appr.get("decided_by") == uid and (
        appr.get("status") == target or (approve and appr.get("status") == APPROVAL_USED))
    if not decided_here:
        raise _approval_error("APPROVAL_NOT_PENDING", "Одобрението вече е решено",
                              approval_status=appr.get("status"))
    await record_event_once(ctx, EVENT_APPROVAL_APPROVED if approve else EVENT_APPROVAL_REJECTED,
                            _APPROVAL_ENTITY, approval_id, reason or None,
                            {"before": {"status": APPROVAL_PENDING}, "after": {"status": target},
                             "requested_by": appr.get("requested_by"), "amount": appr.get("amount"),
                             "action": appr.get("action")}, idempotency_key,
                            **_project_scope((appr.get("subject") or {}).get("project_id")))
    return appr


async def use_approval(ctx: PaymentContext, approval_id: str, idempotency_key: str) -> None:
    """The FIRST write of an approved request: the approval becomes ``used`` by this key
    (one atomic conditional write; a second key → 409, a retry of the same key → no-op)."""
    key, tenant = _key_ref(ctx, idempotency_key), ctx.tenant
    res = await tenant.payment_approvals.update_one(
        {"id": approval_id, "$or": [{"status": APPROVAL_APPROVED},
                                    {"status": APPROVAL_USED, "used_by_key": key}]},
        {"$set": {"status": APPROVAL_USED, "used_by_key": key, "used_by": ctx.user["id"],
                  "used_at": _now()}})
    if res.matched_count == 0:
        raise _approval_error("APPROVAL_ALREADY_USED", "Одобрението вече е използвано")
    if not await _has_keyed_event(ctx, EVENT_APPROVAL_USED, approval_id, idempotency_key):
        await record_event(ctx, EVENT_APPROVAL_USED, _APPROVAL_ENTITY, approval_id, None,
                           {"before": {"status": APPROVAL_APPROVED}, "after": {"status": APPROVAL_USED}},
                           idempotency_key, approval_id=approval_id)


async def release_approval(ctx: PaymentContext, approval_id: str, idempotency_key: str) -> None:
    """The request that used the approval was refused before any money moved (e.g. the
    package cap): the approval is ``approved`` again, so the corrected request can use it."""
    key, tenant = _key_ref(ctx, idempotency_key), ctx.tenant
    res = await tenant.payment_approvals.update_one(
        {"id": approval_id, "status": APPROVAL_USED, "used_by_key": key},
        {"$set": {"status": APPROVAL_APPROVED},
         "$unset": {"used_by_key": "", "used_by": "", "used_at": ""}})
    if res.modified_count:
        await record_event(ctx, EVENT_APPROVAL_RELEASED, _APPROVAL_ENTITY, approval_id, None,
                           {"before": {"status": APPROVAL_USED}, "after": {"status": APPROVAL_APPROVED}},
                           idempotency_key, approval_id=approval_id)


def pending_approval_response(approval: dict) -> dict:
    """The 202 body of a request that waits for the second person."""
    return {"approval_required": True, "status": APPROVAL_PENDING, "approval": approval,
            "message": "Сумата е над лимита на фирмата (%.2f) — плащането чака одобрение от "
                       "друг човек (Owner, Admin или счетоводител)" % float(approval.get("limit") or 0)}


def approval_request_id(ctx: PaymentContext, action: str, idempotency_key: str) -> str:
    """The pending approval of one keyed request — the same id on every attempt of the key."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "beg-payment-approval:%s:%s:%s" % (
        ctx.org_id, action, _key_ref(ctx, idempotency_key))))


async def approval_checkpoint(ctx: PaymentContext, *, action: str, amount: float, currency: str,
                              request: Any, subject: Dict[str, Any], approval_id: Any,
                              idempotency_key: str):
    """Р118 for a route whose work already runs once per key (finance ``_once``): call it
    right before the first write. Returns ``(pending_response, None)`` when the request
    must wait for the second person (only the pending approval is written), else
    ``(None, approval_id)`` — the approval it brought is now ``used`` by this key."""
    gate = await approval_gate(ctx, action=action, amount=amount, request=request,
                               approval_id=approval_id, idempotency_key=idempotency_key)
    if gate.must_ask:
        appr = await request_approval(
            ctx, approval_id=approval_request_id(ctx, action, idempotency_key), action=action,
            amount=amount, currency=currency, request=request, subject=subject,
            limit=gate.limit, idempotency_key=idempotency_key)
        return pending_approval_response(appr), None
    if gate.approval_id:
        await use_approval(ctx, gate.approval_id, idempotency_key)
    return None, gate.approval_id
