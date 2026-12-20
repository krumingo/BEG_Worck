"""
RC90 WP-07 — подотчетни пари (Р194, Р123, Р198; FLOW-006 „служебен аванс“).

Source of truth (nothing new, nothing duplicated):
  * the money is the Payment ledger (``finance_payments``) — every move goes through
    ``app.services.payment_core`` (transfer / record_payment), never ``advances``
    (Р121: an advance is a salary advance, deducted only through the pay run);
  * the person's money is ONE personal Cash account in ``financial_accounts`` with
    ``kind = "accountable"`` and ``holder_user_id`` (new fields, no new collection);
  * the account document also keeps ``handovers[]`` — the holder's „Получих“ on money
    given to him (status ``pending`` → ``received``) — and ``settlements[]`` — the
    office's „уреден“ snapshots. Neither is money; the ledger rows are.

Balance of the personal account = opening + inflows − outflows (the rule of
``GET /finance/accounts``):
  * > 0 — the person holds company money → „Връща на Крум“;
  * < 0 — the company owes the person (receipts paid with own money, Р123) →
    „Фирмата дължи“, paid back from the cash desk („Изплати“, Р123).
The report is computed live from the ledger and the receipts (Р198 „отчетите се
смятат живо от документите“).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from app.models.finance import ACCOUNT_KIND_ACCOUNTABLE

ACCOUNTABLE = ACCOUNT_KIND_ACCOUNTABLE

HANDOVER_PENDING = "pending"
HANDOVER_RECEIVED = "received"

#: ``accountable_kind`` on the ledger rows of the personal account (origin field).
KIND_ISSUE = "issue"            # Крум дава пари (каса → човек)
KIND_REIMBURSE = "reimburse"    # Изплати / „Платих му“ (каса → човек, свои пари, Р123)
KIND_RETURN = "return"          # „Върна ми“ (човек → каса)
KIND_RECEIPT = "receipt"        # бон, платен от сметката на човека (служебни / свои)

#: Kinds whose money the holder confirms with „Получих“.
CONFIRMED_KINDS = (KIND_ISSUE, KIND_REIMBURSE)

FINANCE_ROLES = ("Owner", "Admin", "Accountant")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message,
                                                     **extra})


def is_accountable(account: Optional[dict]) -> bool:
    return bool(account) and account.get("kind") == ACCOUNTABLE and bool(account.get("holder_user_id"))


async def check_new_accountable(tenant, kind: Optional[str], holder_user_id: Optional[str],
                                type_: str) -> Dict[str, Any]:
    """The fields of a new accountable account, checked (422 / 404 / 409)."""
    if kind != ACCOUNTABLE or not holder_user_id:
        raise _refuse(422, "ACCOUNTABLE_FIELDS",
                      "Подотчетна сметка иска kind=accountable и holder_user_id")
    if type_ != "Cash":
        raise _refuse(422, "ACCOUNTABLE_CASH_ONLY", "Подотчетната сметка е каса (Cash)")
    holder = await tenant.users.get(holder_user_id, {"_id": 0, "id": 1})
    if not holder:
        raise _refuse(404, "HOLDER_NOT_FOUND", "Няма такъв човек в тази фирма")
    if await accountable_account(tenant, holder_user_id):
        raise _refuse(409, "ACCOUNTABLE_EXISTS", "Човекът вече има подотчетна сметка")
    return {"kind": ACCOUNTABLE, "holder_user_id": holder_user_id, "handovers": [],
            "settlements": []}


async def accountable_account(tenant, holder_user_id: str) -> Optional[dict]:
    if not holder_user_id:
        return None
    return await tenant.financial_accounts.find_one(
        {"kind": ACCOUNTABLE, "holder_user_id": holder_user_id}, {"_id": 0})


def _holder_name(user: Optional[dict]) -> str:
    if not user:
        return ""
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)
    return name or user.get("name") or user.get("email") or user.get("id") or ""


async def ensure_accountable_account(tenant, actor: dict, holder_user_id: str) -> dict:
    """The person's accountable account — created (Cash, EUR, 0) the first time."""
    acc = await accountable_account(tenant, holder_user_id)
    if acc:
        return acc
    holder = await tenant.users.get(holder_user_id, {"_id": 0, "id": 1, "first_name": 1,
                                                     "last_name": 1, "email": 1, "name": 1})
    if not holder:
        raise _refuse(404, "HOLDER_NOT_FOUND", "Няма такъв човек в тази фирма")
    now = _now()
    # Deterministic id: two parallel first uses create ONE account (the second insert
    # hits the same _id and reads the winner).
    acc_id = "acc-accountable-%s" % holder_user_id
    doc = {"_id": "%s:%s" % (tenant.org_id, acc_id), "id": acc_id, "org_id": tenant.org_id,
           "name": "Подотчетни — %s" % _holder_name(holder), "type": "Cash", "currency": "EUR",
           "opening_balance": 0, "active": True, "kind": ACCOUNTABLE,
           "holder_user_id": holder_user_id, "handovers": [], "settlements": [],
           "created_by": actor.get("id"), "created_at": now, "updated_at": now}
    from pymongo.errors import DuplicateKeyError
    try:
        await tenant.financial_accounts.insert_one(doc)
    except DuplicateKeyError:
        pass
    return await accountable_account(tenant, holder_user_id)


async def record_handover(tenant, user: dict, dst_account: Optional[dict], *, transfer_id: str,
                          amount: float, date: str, note: Any, source_account_id: str,
                          kind: str = KIND_ISSUE) -> bool:
    """Money moved INTO an accountable account waits for the holder's „Получих“.
    A no-op for any other destination (an ordinary own-account transfer)."""
    if not is_accountable(dst_account) or kind not in CONFIRMED_KINDS:
        return False
    entry = {"transfer_id": transfer_id, "kind": kind, "amount": amount, "date": date,
             "note": note or "", "from_account_id": source_account_id,
             "given_by": user["id"], "given_at": _now(), "status": HANDOVER_PENDING,
             "received_at": None, "received_by": None}
    await tenant.financial_accounts.update_one(
        {"id": dst_account["id"], "handovers.transfer_id": {"$ne": transfer_id}},
        {"$push": {"handovers": entry}, "$set": {"updated_at": _now()}})
    return True


async def confirm_handover(tenant, user: dict, transfer_id: str) -> dict:
    """„Получих“ — only the holder of the account, only a pending handover."""
    acc = await tenant.financial_accounts.find_one(
        {"kind": ACCOUNTABLE, "handovers.transfer_id": transfer_id}, {"_id": 0})
    if not acc:
        raise _refuse(404, "HANDOVER_NOT_FOUND", "Няма такова предаване на пари")
    if acc.get("holder_user_id") != user["id"]:
        raise _refuse(403, "NOT_HOLDER", "Само човекът, който получава парите, потвърждава")
    entry = next(h for h in acc.get("handovers") or [] if h.get("transfer_id") == transfer_id)
    if entry.get("status") == HANDOVER_RECEIVED:
        return {"ok": True, "handover": entry, "already": True}
    now = _now()
    res = await tenant.financial_accounts.update_one(
        {"id": acc["id"], "handovers": {"$elemMatch": {"transfer_id": transfer_id,
                                                       "status": HANDOVER_PENDING}}},
        {"$set": {"handovers.$.status": HANDOVER_RECEIVED, "handovers.$.received_at": now,
                  "handovers.$.received_by": user["id"], "updated_at": now}})
    entry = dict(entry, status=HANDOVER_RECEIVED, received_at=now, received_by=user["id"])
    return {"ok": True, "handover": entry, "already": res.modified_count == 0}


async def account_payments(tenant, account_id: str) -> List[dict]:
    from app.services.payment_state import active_payments
    return await tenant.finance_payments.find(
        active_payments({"account_id": account_id}), {"_id": 0}).sort("date", 1).to_list(5000)


def balance_of(account: dict, payments: List[dict]) -> float:
    opening = account.get("opening_balance", account.get("balance", 0)) or 0
    inflow = sum(p.get("amount") or 0 for p in payments if p.get("direction") == "Inflow")
    outflow = sum(p.get("amount") or 0 for p in payments if p.get("direction") == "Outflow")
    return round(opening + inflow - outflow, 2)


async def report(tenant, account: dict, *, with_vat: bool = True) -> Dict[str, Any]:
    """Р194(6) — the live report of one person's accountable money: received, spent,
    paid with own money, given back / paid back, by document and by project.
    ``with_vat`` False (the worker, Р198) leaves out the VAT split."""
    from app.services import receipts as rc
    payments = await account_payments(tenant, account["id"])
    sums = {"issued": 0.0, "reimbursed": 0.0, "returned": 0.0, "spent_accountable": 0.0,
            "paid_own": 0.0, "other_in": 0.0, "other_out": 0.0}
    for p in payments:
        amt = float(p.get("amount") or 0)
        kind = p.get("accountable_kind")
        if p.get("direction") == "Inflow":
            if kind == KIND_REIMBURSE:
                sums["reimbursed"] += amt
            elif kind == KIND_ISSUE or (kind is None and p.get("transfer_id")):
                sums["issued"] += amt
            else:
                sums["other_in"] += amt
        else:
            if kind == KIND_RETURN:
                sums["returned"] += amt
            elif kind == KIND_RECEIPT and p.get("paid_with") == rc.PAID_OWN:
                sums["paid_own"] += amt
            elif kind == KIND_RECEIPT:
                sums["spent_accountable"] += amt
            else:
                sums["other_out"] += amt
    sums = {k: round(v, 2) for k, v in sums.items()}
    balance = balance_of(account, payments)
    holder = account.get("holder_user_id")
    docs = await rc.receipts_of_buyer(tenant, holder)
    documents, by_project, blockers = [], {}, []
    for d in docs:
        total = rc.receipt_total(d, with_vat=with_vat)
        row = {"id": d["id"], "date": d.get("receipt_date"), "supplier": d.get("supplier_name"),
               "paid_with": d.get("paid_with"), "status": d.get("status"),
               "unreadable": bool(d.get("unreadable")), "total": total,
               "settlement_id": d.get("settlement_id")}
        documents.append(row)
        if d.get("status") in (rc.STATUS_DRAFT, rc.STATUS_SUBMITTED, rc.STATUS_RETURNED):
            if d.get("paid_with") in (rc.PAID_ACCOUNTABLE, rc.PAID_OWN) or d.get("unreadable"):
                blockers.append({"receipt_id": d["id"], "status": d.get("status"),
                                 "unreadable": bool(d.get("unreadable"))})
        if d.get("status") == rc.STATUS_APPROVED:
            for pid, amount in (await rc.project_amounts(tenant, d, with_vat=with_vat)).items():
                by_project[pid] = round(by_project.get(pid, 0) + amount, 2)
    pending = [h for h in account.get("handovers") or [] if h.get("status") == HANDOVER_PENDING]
    out = {
        "account_id": account["id"], "holder_user_id": holder, "name": account.get("name"),
        "currency": account.get("currency", "EUR"), "balance": balance,
        # Р194(6): one big number — who owes whom
        "returns_to_company": max(balance, 0.0), "company_owes": round(max(-balance, 0.0), 2),
        **sums,
        "pending_handovers": pending, "handovers": account.get("handovers") or [],
        "documents": documents, "by_project": by_project,
        "blockers": blockers, "can_settle": not blockers and not pending,
        "settlements": account.get("settlements") or [],
    }
    return out


async def settle(tenant, user: dict, account: dict, *, note: Optional[str], key: str) -> dict:
    """„уреден“ (Р194(7)) — the office approves the report: allowed only when every
    receipt of the holder paid with accountable / own money is decided (no draft,
    sent, returned or unreadable one — Р198) and no handover waits for „Получих“.
    Writes a snapshot in ``settlements[]`` and stamps the approved receipts it covers.
    Moves no money (the person gives back / is paid with return / reimburse)."""
    rep = await report(tenant, account)
    if not rep["can_settle"]:
        raise _refuse(409, "ACCOUNTABLE_NOT_SETTLEABLE",
                      "Има бонове без решение или пари без „Получих“",
                      blockers=rep["blockers"], pending_handovers=rep["pending_handovers"])
    for s in account.get("settlements") or []:
        if s.get("idempotency_key") == key:
            return {"ok": True, "settlement": s, "replayed": True}
    from app.services import receipts as rc
    covered = [d["id"] for d in rep["documents"]
               if d["status"] == rc.STATUS_APPROVED and not d.get("settlement_id")]
    snap = {"id": "stl-" + uuid.uuid4().hex[:12], "at": _now(), "by": user["id"],
            "balance": rep["balance"], "returns_to_company": rep["returns_to_company"],
            "company_owes": rep["company_owes"], "receipt_ids": covered,
            "note": note or "", "idempotency_key": key}
    await tenant.financial_accounts.update_one(
        {"id": account["id"]}, {"$push": {"settlements": snap}, "$set": {"updated_at": _now()}})
    if covered:
        await tenant.ocr_invoice_intake.update_many(
            {"id": {"$in": covered}, "settlement_id": None},
            {"$set": {"settlement_id": snap["id"], "settled_at": snap["at"],
                      "settled_by": user["id"]}})
    return {"ok": True, "settlement": snap}
