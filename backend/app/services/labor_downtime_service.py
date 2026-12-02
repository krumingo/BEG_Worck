"""
Service — PR 4 / Р151: the WRITE side of the downtime classification of a labor line
(FLOW-019 "Престой — отделен трудов и финансов слой", FLOW-028, Р100, Р96).

Decisions / canon: Р151 (Krum 02.12.2026 "Сега, в PR 4": by FLOW-019 downtime is recorded
apart from the work; at the approval of the line the approver may classify it as downtime, by
the model of #75 ``/labor-quantities/classify``; a change of the report voids the
classification; downtime is a separate cost type in the profit and in the pay run), Р152,
FLOW-019 ("Платеният престой никога не се скрива в основното СМР и никога не изчезва като
разход"; "AI може да предложи класификация, но човек потвърждава"; "Класификацията на престоя
не решава автоматично дали часовете се плащат на човека"), CLAUDE.md §7 (correction instead of
editing an official record), §8, §14.

Design note
-----------
* Ported from #75 (``routes/labor_quantities.py`` ``classify_line`` on
  claude/lab-02-quantity-approval): the record collection ``labor_line_classifications``
  bound to a line, a re-classification voids the previous record (kept, never overwritten),
  the approver gate, the reason, ``responsible_party``, the W0-04 Idempotency-Key registry
  (R29: no key → 428), an AuditEvent per write.
* Written through the R96 single labor line: a flat line of the "Отчет на труда" service
  (``employee_daily_reports`` with ``worker_id``) — the same ``load_line`` /
  ``require_approver`` / payment lock as LAB-AKORD-01. Old-format rows are not classified
  (step 5 / ОП-2). The cost is NOT computed here: ``labor_cost_reader`` reads the record and
  only labels the line (``cost_type`` DOWNTIME); one reader, one formula.
* Who classifies / voids: the quantity approvers (Admin, Owner, the SiteManager of the line's
  project); never the worker, nor an author / corrector of the line (four-eyes,
  ``self_approval_ids``). Only an APPROVED line, not batched / paid (409; the correction of
  a paid line goes through the pay run reopen / reversal path).
* Only ``DOWNTIME`` is a classification; back to plain labor is the void (the correction
  path) — the record stays with ``status`` void, ``voided_by``, ``void_reason``.
* The record keeps the line's ``fingerprint`` (worker, date, project, activity, hours,
  approved_at). A reset of the approved line (``POST /daily-reports/{id}/reset``, the only way
  an approved line changes) voids its active classification here (``void_for_line_change``,
  AuditEvent ``labor_line.downtime_voided``); the reader also ignores an active record whose
  fingerprint no longer matches (fail closed), so no path can keep a stale classification.
* One active classification per line: ``active_slot`` (= the line id) exists only while the
  record is active; a partial unique index (``offline_sync.UNIQUE_INDEXES``) turns a
  concurrent second active record into 409. Re-classification voids first, then inserts; a
  lost race gives the old record back.
* ``DOWNTIME_UNCLASSIFIED`` and the DQ task of FLOW-019 point 4 are NOT built here (open).
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from app.services import labor_quantity_service as lq
from app.services import labor_report_service as lrs
from app.services.labor_cost_reader import COST_DOWNTIME, line_fingerprint

SOURCE_FLOW = "FLOW-019"
ACTIVE, VOID = "active", "void"
RESPONSIBLE_PARTIES = ("company", "client", "subcontractor", "supplier", "other")


def fingerprint_of(line: dict) -> str:
    return line_fingerprint(line.get("worker_id"), line.get("date"), line.get("project_id"),
                            line.get("smr_type"), line.get("hours"), line.get("approved_at"))


def _public(rec: Optional[dict]) -> Optional[dict]:
    if rec is None:
        return None
    return {k: v for k, v in rec.items() if k not in ("_id", "active_slot", "idempotency_key", "fingerprint")}


async def _get(tenant, org_id: str, rec_id: str) -> Optional[dict]:
    return await tenant.labor_line_classifications.find_one({"org_id": org_id, "id": rec_id}, {"_id": 0})


async def _active(tenant, org_id: str, line_id: str) -> List[dict]:
    return await tenant.labor_line_classifications.find(
        {"org_id": org_id, "line_id": line_id, "status": ACTIVE}, {"_id": 0}).to_list(20)


def _require_approved(line: dict) -> None:
    if lq.line_status(line) != "APPROVED":
        raise lq._err(409, "LINE_NOT_APPROVED", "Като престой се отбелязва само одобрен ред")


async def _refuse_if_quantity(tenant, org_id: str, line: dict) -> None:
    """AUDIT-2 M2 (FLOW-019: „потвърденият престой не увеличава изпълненото количество"): a line
    with an akord quantity (approved, or entered and waiting) is not downtime — 409; the
    quantity is rejected first (a rejection of an approved quantity is its revocation)."""
    rec = await tenant.labor_quantity_approvals.find_one(
        {"org_id": org_id, "report_id": line["id"], "status": {"$in": [lq.APPROVED, lq.PENDING]}},
        {"_id": 0, "id": 1, "status": 1})
    if rec:
        raise lq._err(409, "LINE_HAS_AKORD_QUANTITY",
                      "По реда има количество по акорд (%s) — престой и изпълнено количество не стоят "
                      "на един ред. Първо откажете количеството." % rec["status"], record_id=rec["id"])


def _dup(exc: Exception) -> bool:
    return "duplicate key" in str(exc).lower() or type(exc).__name__ == "DuplicateKeyError"


# ═══════════════════════════════════════════════════════════════════ 1. classify
async def classify(user: dict, data: dict, key: Optional[str]) -> dict:
    lq.require_approver_role(user)                                  # before the key / any read
    tenant, org_id = lq._tenant(user), user["org_id"]
    cost_type = (data.get("cost_type") or COST_DOWNTIME).strip().upper()
    if cost_type != COST_DOWNTIME:
        raise lq._err(422, "INVALID_COST_TYPE",
                      "Класификацията е само „престой“ (DOWNTIME); връщането към труд е отмяна")
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise lq._err(422, "REASON_REQUIRED", "Престоят изисква причина")
    party = (data.get("responsible_party") or "").strip() or None
    if party is not None and party not in RESPONSIBLE_PARTIES:
        raise lq._err(422, "INVALID_RESPONSIBLE_PARTY",
                      "Отговорна страна: " + ", ".join(RESPONSIBLE_PARTIES))

    async def perform(k):
        line = await lq.load_line(tenant, org_id, data["line_id"])
        await lq.require_approver(user, {"worker_id": line["worker_id"]}, line)
        lrs.check_not_paid(line)                                     # batched / paid → 409
        _require_approved(line)
        await _refuse_if_quantity(tenant, org_id, line)              # AUDIT-2 M2
        now = lq._now()
        prev = await _active(tenant, org_id, line["id"])
        for p in prev:                                               # re-classification: void first
            res = await tenant.labor_line_classifications.update_one(
                {"org_id": org_id, "id": p["id"], "status": ACTIVE},
                {"$set": {"status": VOID, "voided_at": now, "voided_by": user["id"],
                          "void_reason": "reclassified"}, "$unset": {"active_slot": ""}})
            if not res.modified_count:
                raise lq._err(409, "CLASSIFICATION_CHANGED", "Класификацията току-що беше променена — презаредете")
        rec = {
            "id": str(uuid.uuid4()), "org_id": org_id, "line_id": line["id"], "report_id": line["id"],
            "entry_id": None, "report_version": int(line.get("report_version") or 0),
            "worker_id": line["worker_id"], "project_id": line.get("project_id"), "date": line.get("date"),
            "smr_type": line.get("smr_type") or "", "hours": line.get("hours"),
            "fingerprint": fingerprint_of(line), "cost_type": COST_DOWNTIME, "reason": reason,
            "responsible_party": party, "status": ACTIVE, "active_slot": line["id"],
            "classified_by": user["id"], "classified_at": now, "replaces": [p["id"] for p in prev],
            "idempotency_key": k,
        }
        try:
            await tenant.labor_line_classifications.insert_one(dict(rec))
        except Exception as exc:
            if not _dup(exc):
                raise
            for p in prev:                                           # give the old one back
                await tenant.labor_line_classifications.update_one(
                    {"org_id": org_id, "id": p["id"], "status": VOID, "void_reason": "reclassified"},
                    {"$set": {"status": ACTIVE, "active_slot": p["line_id"]},
                     "$unset": {"voided_at": "", "voided_by": "", "void_reason": ""}})
            raise lq._err(409, "CLASSIFICATION_CHANGED", "Редът току-що беше класифициран от друг човек — презаредете")
        await lq.audit(user, "labor_line.downtime_reclassified" if prev else "labor_line.downtime_classified",
                       "labor_line_classification", rec["id"], version=rec["report_version"],
                       before={"cost_type": COST_DOWNTIME, "reason": prev[-1].get("reason"),
                               "record_id": prev[-1]["id"]} if prev else {"cost_type": "LABOR"},
                       after={"cost_type": COST_DOWNTIME, "reason": reason, "responsible_party": party,
                              "line_id": line["id"], "hours": line.get("hours")},
                       reason=reason, endpoint="POST /labor-quantities/classify", key=k,
                       project_id=line.get("project_id"), source_flow=SOURCE_FLOW)
        return _public(rec), rec["id"]

    async def replay(ref):
        return _public(await _get(tenant, org_id, ref))

    return await lq.idempotent(user, key, "labor_line.classify", data, perform, replay)


# ═══════════════════════════════════════════════════════════════════ 2. void (correction)
async def void(user: dict, rec_id: str, data: dict, key: Optional[str]) -> dict:
    lq.require_approver_role(user)
    tenant, org_id = lq._tenant(user), user["org_id"]
    reason = (data.get("reason") or "").strip()
    if not reason:
        raise lq._err(422, "REASON_REQUIRED", "Отмяната изисква причина")

    async def perform(k):
        rec = await _get(tenant, org_id, rec_id)
        if not rec:
            raise lq._err(404, "CLASSIFICATION_NOT_FOUND", "Класификацията не е намерена")
        line = await lq.load_line(tenant, org_id, rec["line_id"])
        await lq.require_approver(user, {"worker_id": line["worker_id"]}, line)
        lrs.check_not_paid(line)
        if rec.get("status") != ACTIVE:
            raise lq._err(409, "CLASSIFICATION_NOT_ACTIVE", "Класификацията вече е отменена — презаредете",
                          record_status=rec.get("status"))
        now = lq._now()
        res = await tenant.labor_line_classifications.update_one(
            {"org_id": org_id, "id": rec["id"], "status": ACTIVE},
            {"$set": {"status": VOID, "voided_at": now, "voided_by": user["id"], "void_reason": reason,
                      "void_idempotency_key": k}, "$unset": {"active_slot": ""}})
        if not res.modified_count:
            raise lq._err(409, "CLASSIFICATION_CHANGED", "Класификацията току-що беше променена — презаредете")
        await lq.audit(user, "labor_line.downtime_voided", "labor_line_classification", rec["id"],
                       version=rec.get("report_version"),
                       before={"cost_type": COST_DOWNTIME, "status": ACTIVE},
                       after={"cost_type": "LABOR", "status": VOID, "line_id": line["id"]},
                       reason=reason, endpoint="POST /labor-quantities/classifications/{id}/void", key=k,
                       project_id=line.get("project_id"), source_flow=SOURCE_FLOW)
        return _public(await _get(tenant, org_id, rec["id"])), rec["id"]

    async def replay(ref):
        return _public(await _get(tenant, org_id, ref))

    return await lq.idempotent(user, key, "labor_line.downtime_void", {"id": rec_id, **data}, perform, replay)


async def void_for_line_change(actor: dict, line: dict, reason: str) -> List[str]:
    """A change of the approved line (reset) voids its active classification — kept, with the
    reason and an AuditEvent. Called by the writer of that change."""
    if not line or not line.get("id"):
        return []
    tenant, org_id = lq._tenant(actor), actor["org_id"]
    now, done = lq._now(), []
    for rec in await _active(tenant, org_id, line["id"]):
        res = await tenant.labor_line_classifications.update_one(
            {"org_id": org_id, "id": rec["id"], "status": ACTIVE},
            {"$set": {"status": VOID, "voided_at": now, "voided_by": actor["id"], "void_reason": reason},
             "$unset": {"active_slot": ""}})
        if res.modified_count:
            done.append(rec["id"])
            await lq.audit(actor, "labor_line.downtime_voided", "labor_line_classification", rec["id"],
                           version=rec.get("report_version"),
                           before={"cost_type": COST_DOWNTIME, "status": ACTIVE},
                           after={"cost_type": "LABOR", "status": VOID, "line_id": line["id"]},
                           reason=reason, endpoint="line change", key=None,
                           project_id=line.get("project_id"), source_flow=SOURCE_FLOW)
    return done


# ═══════════════════════════════════════════════════════════════════ 3. the screen
async def list_project(user: dict, project_id: str, date_from: Optional[str], date_to: Optional[str]) -> dict:
    """The approved flat labor lines of a project with their cost type and classification
    history (newest first). A worker sees only his own lines; the cost only finance roles (R31)."""
    from app.services.labor_cost_reader import labor_lines
    tenant, org_id = lq._tenant(user), user["org_id"]
    own_only = not await lq.may_view_project(user, project_id)
    lines = await labor_lines(org_id, project_id=project_id, date_from=date_from, date_to=date_to,
                              include_reported=False)
    lines = [ln for ln in lines if ln.get("format") == "flat"]
    if own_only:
        lines = [ln for ln in lines if ln.get("worker_id") == user["id"]]
    recs = await tenant.labor_line_classifications.find(
        {"org_id": org_id, "line_id": {"$in": [ln["line_id"] for ln in lines]}}, {"_id": 0}).to_list(
        len(lines) * 10 + 10)
    finance = lq.is_finance(user)
    names = await lrs._names(tenant, [ln["worker_id"] for ln in lines] +
                             [r.get(f) for r in recs for f in ("classified_by", "voided_by")])
    items = []
    for ln in sorted(lines, key=lambda x: (x.get("date") or "", x.get("worker_name") or "")):
        hist = sorted((r for r in recs if r.get("line_id") == ln["line_id"]),
                      key=lambda r: str(r.get("classified_at") or ""), reverse=True)
        item: Dict[str, Any] = {
            "line_id": ln["line_id"], "date": ln.get("date"), "worker_id": ln["worker_id"],
            "worker_name": ln.get("worker_name") or names.get(ln["worker_id"], ""),
            "smr_type": ln.get("activity") or "", "hours": ln.get("hours"), "state": ln.get("state"),
            "cost_type": ln.get("cost_type"), "downtime": ln.get("downtime"),
            "downtime_void": ln.get("downtime_void"),
            "history": [dict(_public(r), classified_by_name=names.get(r.get("classified_by"), ""),
                             voided_by_name=names.get(r.get("voided_by"), "")) for r in hist],
        }
        if finance:
            item["cost"] = ln.get("cost")
        items.append(item)
    return {"project_id": project_id, "items": items, "show_cost": finance,
            "responsible_parties": list(RESPONSIBLE_PARTIES),
            "can_classify": user.get("role") in ("Admin", "Owner") or await lq.is_project_site_manager(user, project_id),
            "downtime_hours": round(sum(i["hours"] or 0 for i in items if i["cost_type"] == COST_DOWNTIME), 2)}


__all__ = ["classify", "void", "void_for_line_change", "list_project"]
