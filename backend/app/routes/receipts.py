"""
RC90 WP-07 — бонове от снимка и подотчетни пари (API за WP-08).

The rules are in ``app.services.receipts`` and ``app.services.accountable``; this module
is thin: who may call, the Idempotency-Key (R29, the finance ``_once`` registry), the
answer. The flow that used to stop in ``pending_expenses`` is here — this module never
writes ``pending_expenses`` (FLOW-006 status: „разход от снимка спира в pending_expenses“).

Receipts (any signed-in person of the firm snaps his own; the office decides):
  POST /receipts                                   draft (JSON; manual entry, Р94)
  POST /receipts/photo                             draft from one photo (multipart)
  POST /receipts/from-intake/{intake_id}           an OCR intake taken into the flow
  GET  /receipts/my                                my receipts, with my sums (В8)
  GET  /receipts/inbox                             office: sent receipts + check state
  GET  /receipts/site-checks                       project technician: lines to check
  GET  /receipts/{receipt_id}
  PUT  /receipts/{receipt_id}                      correct the draft (Р197(1))
  POST /receipts/{receipt_id}/submit               „Изпрати“ / „Изпрати така“
  POST /receipts/{receipt_id}/lines/{line_id}/check         technician ✓ / ⚠ / ✗
  POST /receipts/{receipt_id}/lines/{line_id}/office-check  office ✓
  POST /receipts/{receipt_id}/approve              office „✓ Одобри всичко“ (201 / 202)
  POST /receipts/approve-batch                     office: several at once
  POST /receipts/{receipt_id}/return               office: back for correction
  POST /receipts/{receipt_id}/reject               office: refused

Accountable money (Р194):
  GET  /accountable/accounts                       office: every person's account
  POST /accountable/accounts                       office: open one for a person
  GET  /accountable/my                             the person: own account + report
  GET  /accountable/accounts/{account_id}/report   office or the holder
  POST /accountable/issue                          office: give money (каса → човек)
  POST /accountable/handovers/{transfer_id}/received   the holder: „Получих“
  POST /accountable/accounts/{account_id}/reimburse    office: „Изплати“ own money (Р123)
  POST /accountable/accounts/{account_id}/return       office: „Върна ми“
  POST /accountable/accounts/{account_id}/settle       office: „уреден“
"""
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, File, Form, Header, UploadFile

from app.db import db
from app.deps.auth import get_current_user
from app.permissions.money_write import require_finance_read
from app.services import accountable as acc
from app.services import receipts as rc
from app.tenancy.data_access import TenantData

router = APIRouter(tags=["Receipts"])


def _tenant(user: dict) -> TenantData:
    return TenantData.for_user(db, user)


def _fin():
    from app.routes import finance
    return finance


def _key(header: Optional[str]) -> str:
    return _fin()._require_key(header)


def _office(user: dict) -> None:
    if not rc.is_finance(user):
        raise rc.refuse(403, "OFFICE_ONLY", "Само офисът (Owner / Admin / Accountant)")


def _body(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise rc.refuse(422, "BODY_OBJECT", "Тялото на заявката е обект")
    return data


def _reason(data: dict) -> str:
    from app.services.project_lifecycle import require_reason
    return require_reason(data.get("reason"))


async def _visible(tenant: TenantData, user: dict, doc: dict) -> dict:
    """The receipt as this user may see it (404 when he may not see it at all)."""
    if rc.is_finance(user) or doc.get("buyer_user_id") == user["id"]:
        return rc.view_for(doc, user)
    from app.services import site_receipt_match as r126
    mine = set(await r126.technician_project_ids(tenant, user))
    pids = {a.get("ref_id") for ln in doc.get("lines") or [] for a in ln.get("allocations") or []
            if a.get("type") == "project"}
    if mine & pids:
        return rc.view_for(doc, user)
    raise rc.refuse(404, "RECEIPT_NOT_FOUND", "Няма такъв бон")


async def _with_state(tenant: TenantData, user: dict, doc: dict) -> dict:
    out = await _visible(tenant, user, doc)
    out["media_url"] = await rc._media_url(tenant, doc.get("media_id"))
    if doc.get("status") == rc.STATUS_SUBMITTED:
        state = await rc.approval_state(tenant, doc)
        out["checks"] = state["checks"]
        if rc.is_finance(user):
            out["can_approve"] = state["can_approve"]
            out["approve_blockers"] = state["approve_blockers"]
    return out


# ═══════════════════════════════════════════════════════════════════ receipts: create

@router.post("/receipts", status_code=201)
async def create_receipt(data: Dict[str, Any] = Body(...), user: dict = Depends(get_current_user),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    key = _key(idempotency_key)
    body = _body(data)

    async def work():
        return await rc.create_draft(_tenant(user), user, body)

    return await _fin()._once(user, key, "receipts.draft.create", {"body": body}, work)


@router.post("/receipts/photo", status_code=201)
async def receipt_from_photo(file: UploadFile = File(...), project_id: str = Form(None),
                             user: dict = Depends(get_current_user)):
    """📷 one button (Р196(1)): the original photo is kept first (CLAUDE.md §4), then the
    draft. Reading the photo is WP-09; until then the fields stay empty (manual, Р94)."""
    from app.routes.ocr_invoice import upload_invoice
    intake = await upload_invoice(file=file, project_id=project_id, supplier_id=None, user=user)
    tenant = _tenant(user)
    raw = await tenant.ocr_invoice_intake.find_one({"id": intake["id"]}, {"_id": 0})
    body = {"project_id": project_id} if project_id else {}
    body["media_id"] = raw.get("media_id")
    return await rc.create_draft(tenant, user, body, intake=raw)


@router.post("/receipts/from-intake/{intake_id}", status_code=201)
async def receipt_from_intake(intake_id: str, data: Dict[str, Any] = Body(default={}),
                              user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    intake = await tenant.ocr_invoice_intake.find_one({"id": intake_id}, {"_id": 0})
    if not intake or (intake.get("created_by") != user["id"] and not rc.is_finance(user)):
        raise rc.refuse(404, "INTAKE_NOT_FOUND", "Няма такъв документ")
    if intake.get("flow") == rc.FLOW:
        return await _with_state(tenant, user, intake)
    body = dict(_body(data))
    body.setdefault("media_id", intake.get("media_id"))
    body.setdefault("project_id", intake.get("project_id"))
    return await rc.create_draft(tenant, user, body, intake=intake)


# ═══════════════════════════════════════════════════════════════════ receipts: read

@router.get("/receipts/my")
async def my_receipts(status: Optional[str] = None, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    flt: Dict[str, Any] = {"flow": rc.FLOW, "buyer_user_id": user["id"]}
    if status:
        flt["status"] = status
    docs = await tenant.ocr_invoice_intake.find(flt, {"_id": 0}).sort("created_at", -1).to_list(500)
    items = [rc.view_for(d, user) for d in docs]
    return {"items": items, "total": len(items)}


@router.get("/receipts/inbox")
async def receipts_inbox(
    _sec02: dict = Depends(require_finance_read(
        "finance.receipts_inbox.read", module=None, resource_type="receipt")),  # SEC-02 (R20-1): before any read
    status: str = rc.STATUS_SUBMITTED, user: dict = Depends(get_current_user)):
    """The office's box (Р196(4)): photo + buyer + technician side by side; the
    „Одобри всичко“ is locked while a line is ⏳ / ⚠ / ✗."""
    _office(user)
    tenant = _tenant(user)
    docs = await tenant.ocr_invoice_intake.find({"flow": rc.FLOW, "status": status},
                                                {"_id": 0}).sort("submitted_at", 1).to_list(500)
    buyers = await tenant.users.get_many({d.get("buyer_user_id") for d in docs},
                                         {"_id": 0, "id": 1, "first_name": 1, "last_name": 1,
                                          "role": 1})
    items = []
    for d in docs:
        row = await _with_state(tenant, user, d)
        row["buyer"] = buyers.get(d.get("buyer_user_id"))
        items.append(row)
    return {"items": items, "total": len(items),
            "approvable": sum(1 for i in items if i.get("can_approve"))}


@router.get("/receipts/site-checks")
async def receipt_site_checks(user: dict = Depends(get_current_user)):
    """The project technician's lines to check (Р196(3)). Sums only of his own receipts
    (В8); other people's lines: name, unit, quantity."""
    from app.services import site_receipt_match as r126
    tenant = _tenant(user)
    mine = set(await r126.technician_project_ids(tenant, user))
    if not mine:
        return {"items": [], "open": 0}
    docs = await tenant.ocr_invoice_intake.find(
        {"flow": rc.FLOW, "status": rc.STATUS_SUBMITTED,
         "lines.allocations": {"$elemMatch": {"type": "project", "ref_id": {"$in": sorted(mine)}}}},
        {"_id": 0}).sort("submitted_at", 1).to_list(500)
    items, open_count = [], 0
    for d in docs:
        state = await rc.check_state(tenant, d)
        rows = [r for r in state["checks"] if r["dest_type"] == "project" and r["dest_ref_id"] in mine]
        open_count += sum(1 for r in rows if r["status"] == "open")
        view = rc.view_for(d, user)
        items.append({"id": d["id"], "buyer_user_id": d.get("buyer_user_id"),
                      "own": d.get("buyer_user_id") == user["id"],
                      "supplier_name": d.get("supplier_name"), "receipt_date": d.get("receipt_date"),
                      "media_url": await rc._media_url(tenant, d.get("media_id")),
                      "lines": view.get("lines"), "checks": rows})
    return {"items": items, "open": open_count}


@router.get("/receipts/{receipt_id}")
async def get_receipt(receipt_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    return await _with_state(tenant, user, await rc.get_receipt(tenant, receipt_id))


# ═══════════════════════════════════════════════════════════════════ receipts: change

@router.put("/receipts/{receipt_id}")
async def update_receipt(receipt_id: str, data: Dict[str, Any] = Body(...),
                         user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    doc = await rc.get_receipt(tenant, receipt_id)
    await _visible(tenant, user, doc)
    fresh = await rc.update_draft(tenant, user, doc, _body(data))
    return await _with_state(tenant, user, fresh)


@router.post("/receipts/{receipt_id}/submit")
async def submit_receipt(receipt_id: str, user: dict = Depends(get_current_user),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    key = _key(idempotency_key)

    async def work():
        tenant = _tenant(user)
        doc = await rc.submit(tenant, user, await rc.get_receipt(tenant, receipt_id), key)
        if user.get("role") == "Owner" and doc.get("buyer_user_id") == user["id"] \
                and doc.get("linked_supplier_invoice_id"):
            # Р198: „бонове на Крум са разход веднага“ — approved in the same step
            out = await rc.approve(tenant, user, doc, {}, key, _fin()._ctx(user, tenant))
            if out.get("approval_required"):
                return {**doc, "approval_required": True, "payment_approval": out}
            doc = out
        return await _with_state(tenant, user, doc)

    return await _fin()._once(user, key, "receipts.submit", {"receipt_id": receipt_id}, work)


@router.post("/receipts/{receipt_id}/lines/{line_id}/check")
async def technician_check(receipt_id: str, line_id: str, data: Dict[str, Any] = Body(...),
                           user: dict = Depends(get_current_user),
                           idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """✓ Има го / ⚠ част (``qty_present``) / ✗ Няма го — the project technician."""
    from app.services import project_lifecycle as lifecycle
    from app.services import site_receipt_match as r126
    key = lifecycle.require_key(idempotency_key)
    tenant = _tenant(user)
    doc = await rc.get_receipt(tenant, receipt_id)
    if doc.get("status") != rc.STATUS_SUBMITTED:
        raise rc.refuse(409, "RECEIPT_NOT_SUBMITTED", "Бонът не чака проверка")
    if line_id not in {l.get("id") for l in doc.get("lines") or []}:
        raise rc.refuse(404, "INVOICE_LINE_NOT_FOUND", "Няма такъв ред")
    return await r126.check_line(user, key, line_id, _body(data))


@router.post("/receipts/{receipt_id}/lines/{line_id}/office-check")
async def office_check(receipt_id: str, line_id: str, data: Dict[str, Any] = Body(...),
                       user: dict = Depends(get_current_user),
                       idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    key = _key(idempotency_key)
    _office(user)
    body = _body(data)

    async def work():
        tenant = _tenant(user)
        return await rc.office_check(tenant, user, await rc.get_receipt(tenant, receipt_id),
                                     line_id, body, key)

    return await _fin()._once(user, key, "receipts.office_check",
                              {"receipt_id": receipt_id, "line_id": line_id, "body": body}, work)


@router.post("/receipts/approve-batch")
async def approve_batch(data: Dict[str, Any] = Body(...), user: dict = Depends(get_current_user),
                        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„Одобри всичко“ over several receipts: each is approved on its own (its own derived
    key); one that cannot be approved is reported, the others go on."""
    key = _key(idempotency_key)
    _office(user)
    ids = _body(data).get("receipt_ids")
    if not isinstance(ids, list) or not ids or len(ids) > 100 or not all(isinstance(i, str) for i in ids):
        raise rc.refuse(422, "RECEIPT_IDS", "Списък с бонове (до 100)")
    from fastapi import HTTPException
    results = []
    for rid in dict.fromkeys(ids):
        sub_key = "%s:%s" % (key, rid)

        async def work(rid=rid, sub_key=sub_key):
            tenant = _tenant(user)
            return await rc.approve(tenant, user, await rc.get_receipt(tenant, rid), {}, sub_key,
                                    _fin()._ctx(user, tenant))
        try:
            out = await _fin()._once(user, sub_key, "receipts.approve", {"receipt_id": rid, "body": {}}, work)
            results.append({"receipt_id": rid, "ok": not out.get("approval_required"),
                            "status": out.get("status"),
                            "approval_required": bool(out.get("approval_required"))})
        except HTTPException as exc:
            results.append({"receipt_id": rid, "ok": False, "status_code": exc.status_code,
                            "detail": exc.detail})
    return {"results": results, "approved": sum(1 for r in results if r["ok"])}


@router.post("/receipts/{receipt_id}/approve", status_code=201)
async def approve_receipt(receipt_id: str, data: Dict[str, Any] = Body(default={}),
                          user: dict = Depends(get_current_user),
                          idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    key = _key(idempotency_key)
    _office(user)
    body = _body(data)

    async def work():
        tenant = _tenant(user)
        out = await rc.approve(tenant, user, await rc.get_receipt(tenant, receipt_id), body, key,
                               _fin()._ctx(user, tenant))
        if out.get("approval_required"):
            return out
        return await _with_state(tenant, user, out)

    fp = {"receipt_id": receipt_id, "body": body}
    return _fin()._approval_answer(await _fin()._once(user, key, "receipts.approve", fp, work))


@router.post("/receipts/{receipt_id}/return")
async def return_receipt(receipt_id: str, data: Dict[str, Any] = Body(...),
                         user: dict = Depends(get_current_user),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    key = _key(idempotency_key)
    _office(user)
    reason = _reason(_body(data))

    async def work():
        tenant = _tenant(user)
        return await rc.return_receipt(tenant, user, await rc.get_receipt(tenant, receipt_id), reason)

    return await _fin()._once(user, key, "receipts.return", {"receipt_id": receipt_id, "reason": reason}, work)


@router.post("/receipts/{receipt_id}/reject")
async def reject_receipt(receipt_id: str, data: Dict[str, Any] = Body(...),
                         user: dict = Depends(get_current_user),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    key = _key(idempotency_key)
    _office(user)
    reason = _reason(_body(data))

    async def work():
        tenant = _tenant(user)
        return await rc.reject_receipt(tenant, user, await rc.get_receipt(tenant, receipt_id), reason)

    return await _fin()._once(user, key, "receipts.reject", {"receipt_id": receipt_id, "reason": reason}, work)


# ═══════════════════════════════════════════════════════════════════ accountable money

async def _account(tenant: TenantData, account_id: str) -> dict:
    account = await tenant.financial_accounts.get(account_id, {"_id": 0})
    if not acc.is_accountable(account):
        raise rc.refuse(404, "ACCOUNTABLE_NOT_FOUND", "Няма такава подотчетна сметка")
    return account


async def _company_account(tenant: TenantData, account_id: Any, field: str) -> dict:
    account = await tenant.financial_accounts.get(account_id, {"_id": 0}) if isinstance(account_id, str) else None
    if not account or acc.is_accountable(account) or account.get("active") is False:
        raise rc.refuse(422, "COMPANY_ACCOUNT_REQUIRED", "Изберете каса или банка на фирмата",
                        field=field)
    return account


def _amount(value: Any, *, default: Optional[float] = None) -> float:
    from app.services.money_amount import positive_amount
    if value is None and default is not None:
        return round(default, 2)
    return positive_amount(value, places=2)


@router.get("/accountable/accounts")
async def list_accountable(
    _sec02: dict = Depends(require_finance_read(
        "finance.accountable_accounts.read", module=None, resource_type="financial_account")),  # SEC-02 (R20-1): before any read
    user: dict = Depends(get_current_user)):
    _office(user)
    tenant = _tenant(user)
    accounts = await tenant.financial_accounts.find({"kind": acc.ACCOUNTABLE}, {"_id": 0}).to_list(500)
    out = []
    for a in accounts:
        rep = await acc.report(tenant, a)
        out.append({k: rep[k] for k in ("account_id", "holder_user_id", "name", "balance",
                                         "returns_to_company", "company_owes", "can_settle")}
                   | {"pending_handovers": len(rep["pending_handovers"]),
                      "open_receipts": len(rep["blockers"])})
    return {"items": out, "total": len(out)}


@router.post("/accountable/accounts", status_code=201)
async def open_accountable(data: Dict[str, Any] = Body(...), user: dict = Depends(get_current_user)):
    _office(user)
    holder = _body(data).get("holder_user_id")
    if not isinstance(holder, str) or not holder:
        raise rc.refuse(422, "HOLDER_REQUIRED", "Изберете човек")
    return await acc.ensure_accountable_account(_tenant(user), user, holder)


@router.get("/accountable/my")
async def my_accountable(user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    account = await acc.accountable_account(tenant, user["id"])
    if not account:
        return {"account": None, "report": None}
    rep = await acc.report(tenant, account, with_vat=user.get("role") != "Worker")
    return {"account": {"id": account["id"], "name": account.get("name")}, "report": rep}


@router.get("/accountable/accounts/{account_id}/report")
async def accountable_report(account_id: str, user: dict = Depends(get_current_user)):
    tenant = _tenant(user)
    account = await _account(tenant, account_id)
    if not rc.is_finance(user) and account.get("holder_user_id") != user["id"]:
        raise rc.refuse(404, "ACCOUNTABLE_NOT_FOUND", "Няма такава подотчетна сметка")
    return await acc.report(tenant, account, with_vat=user.get("role") != "Worker")


@router.post("/accountable/issue", status_code=201)
async def issue_money(data: Dict[str, Any] = Body(...), user: dict = Depends(get_current_user),
                      idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """Крум дава пари за покупки (Р194(1)): каса/банка → личната сметка на човека.
    Р132: a move between the firm's own accounts — no second person; the holder then
    confirms „Получих“."""
    key = _key(idempotency_key)
    _office(user)
    body = _body(data)
    amount = _amount(body.get("amount"))

    async def work():
        from app.services import payment_core
        tenant = _tenant(user)
        holder = body.get("holder_user_id")
        if not isinstance(holder, str) or not holder:
            raise rc.refuse(422, "HOLDER_REQUIRED", "Изберете човек")
        src = await _company_account(tenant, body.get("from_account_id"), "from_account_id")
        dst = await acc.ensure_accountable_account(tenant, user, holder)
        date = rc._date(body.get("date"), field="date") or rc._today()
        note = rc._text(body.get("note"), field="note", max_len=500) or ""
        written = await payment_core.transfer(
            _fin()._ctx(user, tenant), source_account=src, destination_account=dst, amount=amount,
            date=date, note=note or "Подотчетни пари", idempotency_key=key,
            extra={"accountable_kind": acc.KIND_ISSUE, "accountable_holder": holder})
        await acc.record_handover(tenant, user, dst, transfer_id=written["transfer_id"],
                                  amount=amount, date=date, note=note, source_account_id=src["id"])
        return {"transfer_id": written["transfer_id"], "account_id": dst["id"], "amount": amount,
                "status": acc.HANDOVER_PENDING}

    return await _fin()._once(user, key, "accountable.issue", {"body": body}, work)


@router.post("/accountable/handovers/{transfer_id}/received")
async def handover_received(transfer_id: str, user: dict = Depends(get_current_user)):
    """„Получих“ — only the holder; a repeat answers the same."""
    return await acc.confirm_handover(_tenant(user), user, transfer_id)


@router.post("/accountable/accounts/{account_id}/reimburse", status_code=201)
async def reimburse(account_id: str, data: Dict[str, Any] = Body(default={}),
                    user: dict = Depends(get_current_user),
                    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„Изплати“ (Р123): the company pays back the person's own money from the cash desk,
    through the Payment Core; above the firm's limit a second person approves (Р118, В11)."""
    key = _key(idempotency_key)
    _office(user)
    body = _body(data)

    async def work():
        from app.services import payment_core
        tenant = _tenant(user)
        account = await _account(tenant, account_id)
        owes = round(max(-acc.balance_of(account, await acc.account_payments(tenant, account_id)), 0), 2)
        if owes <= 0:
            raise rc.refuse(409, "NOTHING_OWED", "Фирмата не дължи нищо на човека")
        amount = _amount(body.get("amount"), default=owes)
        if amount > owes + 0.005:
            raise rc.refuse(422, "OVER_OWED", "Повече от дължимото (%.2f)" % owes, owed=owes)
        src = await _company_account(tenant, body.get("from_account_id"), "from_account_id")
        ctx = _fin()._ctx(user, tenant)
        pending, approval_id = await payment_core.approval_checkpoint(
            ctx, action="accountable.reimburse.create", amount=amount,
            currency=src.get("currency", "EUR"),
            request={"account_id": account_id, "body": _fin()._without_approval(body)},
            subject={"type": "accountable_reimburse", "account_id": account_id,
                     "holder_user_id": account["holder_user_id"], "from_account_id": src["id"]},
            approval_id=body.get("approval_id"), idempotency_key=key)
        if pending is not None:
            return pending
        date = rc._date(body.get("date"), field="date") or rc._today()
        written = await payment_core.transfer(
            ctx, source_account=src, destination_account=account, amount=amount, date=date,
            note="Изплатени свои пари (Р123)", idempotency_key=key,
            extra={"accountable_kind": acc.KIND_REIMBURSE,
                   "accountable_holder": account["holder_user_id"],
                   **({"approval_id": approval_id} if approval_id else {})})
        await acc.record_handover(tenant, user, account, transfer_id=written["transfer_id"],
                                  amount=amount, date=date, note="Изплатени свои пари",
                                  source_account_id=src["id"], kind=acc.KIND_REIMBURSE)
        return {"transfer_id": written["transfer_id"], "amount": amount, "account_id": account_id}

    return _fin()._approval_answer(await _fin()._once(
        user, key, "accountable.reimburse", {"account_id": account_id, "body": body}, work))


@router.post("/accountable/accounts/{account_id}/return", status_code=201)
async def return_money(account_id: str, data: Dict[str, Any] = Body(default={}),
                       user: dict = Depends(get_current_user),
                       idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    """„Върна ми“ — the person gives back the money he still holds (човек → каса)."""
    key = _key(idempotency_key)
    _office(user)
    body = _body(data)

    async def work():
        from app.services import payment_core
        tenant = _tenant(user)
        account = await _account(tenant, account_id)
        holds = acc.balance_of(account, await acc.account_payments(tenant, account_id))
        if holds <= 0:
            raise rc.refuse(409, "NOTHING_HELD", "Човекът не държи пари на фирмата")
        amount = _amount(body.get("amount"), default=holds)
        if amount > holds + 0.005:
            raise rc.refuse(422, "OVER_HELD", "Повече от парите у човека (%.2f)" % holds, held=holds)
        dst = await _company_account(tenant, body.get("to_account_id"), "to_account_id")
        date = rc._date(body.get("date"), field="date") or rc._today()
        written = await payment_core.transfer(
            _fin()._ctx(user, tenant), source_account=account, destination_account=dst,
            amount=amount, date=date, note="Върнати подотчетни пари", idempotency_key=key,
            extra={"accountable_kind": acc.KIND_RETURN,
                   "accountable_holder": account["holder_user_id"]})
        return {"transfer_id": written["transfer_id"], "amount": amount, "account_id": account_id}

    return await _fin()._once(user, key, "accountable.return", {"account_id": account_id, "body": body}, work)


@router.post("/accountable/accounts/{account_id}/settle")
async def settle(account_id: str, data: Dict[str, Any] = Body(default={}),
                 user: dict = Depends(get_current_user),
                 idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    key = _key(idempotency_key)
    _office(user)
    note = rc._text(_body(data).get("note"), field="note", max_len=500)
    tenant = _tenant(user)
    return await acc.settle(tenant, user, await _account(tenant, account_id), note=note, key=key)
