"""
RC90 WP-04 — the money side of paying a Pay Run (FLOW-028 → FLOW-006).

Canon: CLAUDE.md §2.5 / §7 (one Payment ledger; FLOW-028 creates obligations, the real payment
is FLOW-006), Р117 (Payment Core is the one writer of ``finance_payments``), Р118 (the firm's
limit: above it a payment waits for ANOTHER person), Р120 (the salary is paid from each worker's
own account, Каса or Банка; without an account the slip does not become paid), В11 (test limit
1 000 € — a setting value, not code).

What lives here (called by ``routes/pay_runs.py`` ``mark-paid``):

* :func:`resolve_accounts` — Р120: the account of every row that pays money now. Per row:
  ``accounts[employee_id]`` of the request → the request's ``account_id`` → the worker's
  ``employee_profiles.pay_account_id``. No account → 422 ``PAY_ACCOUNT_REQUIRED`` naming the
  workers; an account that is not this tenant's / inactive → 422 ``PAY_ACCOUNT_INVALID``.
  Nothing is picked silently any more (the old code took "the first Cash account").
* :func:`payout_request` — the exact request a Р118 approval is bound to (run id + version +
  every row's amount and account), and the per-run Idempotency-Key derived from it.
* :func:`needs_second_person` — Р118 is about ONE payment: each worker's salary is its own
  movement (Р120), so the run waits when ANY row's payment is above the limit.
* :func:`write_salary_outflows` — one Outflow per (run, worker) through
  ``payment_core.record_payment`` (deterministic id → upsert, a retry never writes twice; one
  canonical AuditEvent per row, D-08).

Nothing here changes ``payment_core.py`` (WP-04 rule: its public functions only).
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from app.services import payment_core
from app.tenancy.data_access import TenantData

PAYOUT_ACTION = "pay_run.mark_paid"
SOURCE = "pay_run_salary"
CATEGORY = "Заплата"

#: account types that are real money places for a salary (FLOW-006 Каса / Банка)
CASH_TYPES = ("cash", "каса")


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message, **extra})


def _name(row: dict) -> str:
    return (" ".join(filter(None, [row.get("first_name"), row.get("last_name")])) or "Служител").strip()


def paying_rows(run: dict) -> List[dict]:
    """The rows that move money now (paid_now > 0)."""
    return [er for er in run.get("employee_rows", []) or []
            if round(float(er.get("paid_now_amount") or 0), 2) > 0]


def method_of(account: dict) -> str:
    """The ledger ``method`` of a payment from this account (as the old code wrote it)."""
    return "Cash" if (account.get("type") or account.get("account_type") or "").lower() in CASH_TYPES \
        else "BankTransfer"


def payment_method_label(accounts: Dict[str, dict]) -> str:
    """The run-level ``payment_method`` shown in the UI: cash / bank_transfer / mixed."""
    kinds = {method_of(a) for a in accounts.values()}
    if not kinds:
        return ""
    if kinds == {"Cash"}:
        return "cash"
    if kinds == {"BankTransfer"}:
        return "bank_transfer"
    return "mixed"


async def resolve_accounts(tenant: TenantData, org_id: str, run: dict, *,
                           account_id: Optional[str], per_row: Optional[Dict[str, str]]) -> Dict[str, dict]:
    """Р120: {employee_id: account doc} for every row that pays money now — read-only."""
    rows = paying_rows(run)
    per_row = {k: v for k, v in (per_row or {}).items() if isinstance(v, str) and v.strip()}
    eids = [er.get("employee_id") for er in rows]
    profiles = {}
    if eids:
        for p in await tenant.employee_profiles.find(
                {"org_id": org_id, "user_id": {"$in": eids}},
                {"_id": 0, "user_id": 1, "pay_account_id": 1}).to_list(len(eids) + 5):
            profiles[p["user_id"]] = p
    chosen: Dict[str, str] = {}
    missing: List[dict] = []
    for er in rows:
        eid = er.get("employee_id")
        acc = per_row.get(eid) or (account_id or "").strip() or (profiles.get(eid) or {}).get("pay_account_id")
        if acc:
            chosen[eid] = acc
        else:
            missing.append({"employee_id": eid, "name": _name(er)})
    if missing:
        raise _err(422, "PAY_ACCOUNT_REQUIRED",
                   "Изберете сметка (Каса или Банка) за: " + ", ".join(m["name"] for m in missing)
                   + " — без сметка заплатата не става платена (Р120)", employees=missing)
    ids = sorted(set(chosen.values()))
    found = {}
    if ids:
        for a in await tenant.financial_accounts.find(
                {"org_id": org_id, "id": {"$in": ids}}, {"_id": 0}).to_list(len(ids) + 5):
            found[a["id"]] = a
    bad = [{"employee_id": eid, "account_id": acc} for eid, acc in chosen.items()
           if acc not in found or found[acc].get("active") is False]
    if bad:
        raise _err(422, "PAY_ACCOUNT_INVALID",
                   "Сметката не е намерена или е неактивна", accounts=bad)
    return {eid: found[acc] for eid, acc in chosen.items()}


def payout_request(run: dict, accounts: Dict[str, dict]) -> dict:
    """The exact payment a Р118 approval is bound to — any change (amount, account, version)
    makes it another request."""
    return {"pay_run_id": run["id"], "version": run.get("version") or 1,
            "rows": sorted([er.get("employee_id"), round(float(er.get("paid_now_amount") or 0), 2),
                            accounts[er.get("employee_id")]["id"]] for er in paying_rows(run))}


def derived_key(request: dict) -> str:
    """The per-run Idempotency-Key of a mark-paid without one: the same payment → the same key
    (a retry finds its own pending approval); a changed payment → another key."""
    digest = hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest()
    return "pay-run:%s:%s" % (request["pay_run_id"], digest[:24])


def total_of(run: dict) -> float:
    return round(sum(round(float(er.get("paid_now_amount") or 0), 2) for er in paying_rows(run)), 2)


def largest_payment(run: dict) -> float:
    return max([round(float(er.get("paid_now_amount") or 0), 2) for er in paying_rows(run)] or [0.0])


async def needs_second_person(tenant: TenantData, run: dict) -> Tuple[bool, Optional[float]]:
    """Р118 + Р120: (True, limit) when any single salary payment of the run is above the limit."""
    limit = await payment_core.approval_limit(tenant)
    return (payment_core.approval_policy(largest_payment(run), limit)
            == payment_core.POLICY_SECOND_PERSON), limit


def payout_subject(run: dict, accounts: Dict[str, dict]) -> dict:
    return {"type": "pay_run", "pay_run_id": run["id"], "pay_run_number": run.get("number"),
            "period_start": run.get("period_start"), "period_end": run.get("period_end"),
            "employees": len(accounts), "largest_payment": largest_payment(run),
            "accounts": sorted({a["id"] for a in accounts.values()})}


def salary_payment_id(run_id: str, employee_id: Any) -> str:
    """Deterministic id of the one salary Outflow per (run, employee) — idempotency key.
    (The same uuid5 the route used before WP-04, so a resumed old run still finds its rows.)"""
    import uuid
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "beg-pay-run:%s:salary:%s" % (run_id, employee_id)))


async def write_salary_outflows(ctx: "payment_core.PaymentContext", run: dict, accounts: Dict[str, dict],
                                now: str, *, idempotency_key: Optional[str] = None,
                                approval_id: Optional[str] = None) -> List[str]:
    """One Outflow per (run, employee) with paid > 0, from that employee's account, through the
    Payment Core. Returns the payment ids (in row order)."""
    run_id = run["id"]
    run_label = ("Заплата " + str(run.get("number", ""))).strip()
    ids = []
    for er in paying_rows(run):
        eid = er.get("employee_id")
        account = accounts[eid]
        pid = salary_payment_id(run_id, eid)
        await payment_core.record_payment(
            ctx, direction="Outflow", amount=round(float(er.get("paid_now_amount") or 0), 2),
            currency=account.get("currency") or "EUR", date=now[:10], method=method_of(account),
            account_id=account["id"], counterparty_name=_name(er), reference=run_id, note=run_label,
            extra={"category": CATEGORY, "user_id": eid, "pay_run_id": run_id},
            payment_id=pid, idempotency_key=idempotency_key, source=SOURCE,
            source_ref={"pay_run_id": run_id, "employee_id": eid, "pay_run_number": run.get("number")},
            now=now, approval_id=approval_id)
        ids.append(pid)
    return ids
