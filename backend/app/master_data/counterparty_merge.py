"""
RC90 WP-15 — merge of two ``counterparties`` records with a review step and a kept history
(FLOW-032 „Merge и архивиране“, FLOW-033 „дублиран контрагент със същия ЕИК“).

``app/master_data/merge.py`` merges the canonical ``md_*`` records and executes nothing
until the Approval runtime (W0-07) exists. The firm's suppliers live in the operational
collection ``counterparties``, which works with ``MASTER_DATA_MODE=off`` — this module is
the same procedure for THAT collection, with the same principles:

* preview → human confirmation → one transaction; a merge without a preview token, or
  after either record / its references changed, is refused;
* the source record is KEPT whole: it only becomes ``active: false`` + ``merged_into``;
* the target record is not changed: nothing is copied into it silently (the preview says
  which fields only the source has);
* references (invoices, batches) are NOT rewritten: they keep the id they were entered
  with and are resolved to the target when read (:func:`family_ids`);
* both records are stored as they were, in one immutable ``md_merge_history`` event
  (``entity_type`` "legacy.counterparties"), plus the canonical AuditEvent;
* the reversal is a NEW event that names the merge it reverses; the merge event stays.

Rights (FLOW-032): the Admin merges; a change with financial / historical weight — a
source that documents already name — is the Owner's. The office reads the preview.
„Documents“ are invoices, warehouse batches, stock movements, material requests, receipts,
payments and contracts (:func:`references`); in doubt a document counts.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Dict, Iterable, List, Optional

from app.master_data.merge import (HISTORY_COLLECTION, KIND_MERGE, KIND_UNMERGE,
                                   LOCK_COLLECTION)
from app.master_data.normalize import normalize_identifier, normalize_name
from app.services.project_lifecycle import audit, keyed_transaction, now_iso, refuse, require_reason
from app.tenancy.data_access import TenantData

ENTITY = "legacy.counterparties"
SOURCE_FLOW = "FLOW-032"
READ_ROLES = ("Owner", "Admin", "Accountant")
MERGE_ROLES = ("Owner", "Admin")
MAX_CHAIN = 32

#: Identity fields compared in the preview (label for the screen is in the i18n part).
FIELDS = ("name", "type", "eik", "vat_number", "address", "phone", "email", "contact_person",
          "payment_terms_days", "notes", "client_id")


def eik_key(value: Any) -> str:
    """The ЕИК without separators, spaces and the „BG“ of a VAT number typed as ЕИК."""
    key = normalize_identifier(value if isinstance(value, str) else None)
    return key[2:] if key.startswith("BG") and key[2:].isdigit() else key


def is_merged(doc: Optional[Dict[str, Any]]) -> bool:
    return bool((doc or {}).get("merged_into"))


def require_reader(user: Dict[str, Any]) -> None:
    if user.get("role") not in READ_ROLES:
        raise refuse(403, "MERGE_OFFICE_ONLY", "Сливането е за офиса")


async def find_same_eik(tenant: TenantData, eik: Any, *, exclude_id: Optional[str] = None
                        ) -> Optional[Dict[str, Any]]:
    """Another counterparty of the firm with the same ЕИК, however it was typed."""
    key = eik_key(eik)
    if not key:
        return None
    rows = await tenant.counterparties.find(
        {"eik": {"$exists": True}}, {"_id": 0, "id": 1, "name": 1, "eik": 1, "merged_into": 1}
    ).to_list(None)
    same = [r for r in rows if r.get("id") != exclude_id and eik_key(r.get("eik")) == key]
    same.sort(key=is_merged)                       # the live record before a merged one
    return same[0] if same else None


async def family_ids(tenant: TenantData, counterparty_id: str, session=None) -> List[str]:
    """The record and every record merged into it (also through a chain): the ids its
    documents may carry."""
    kw = {} if session is None else {"session": session}
    found, frontier = [counterparty_id], [counterparty_id]
    for _ in range(MAX_CHAIN):
        rows = await tenant.counterparties.find(
            {"merged_into": {"$in": frontier}}, {"_id": 0, "id": 1}, **kw).to_list(None)
        frontier = [r["id"] for r in rows if r["id"] not in found]
        if not frontier:
            return found
        found += frontier
    raise refuse(409, "MERGE_CHAIN_TOO_LONG", "Веригата от слети записи е твърде дълга")


#: The registers whose documents may name a supplier without an id:
#: collection → (id field, ЕИК field or None, name field).
_PAPERS = (("invoices", "supplier_counterparty_id", "counterparty_eik", "counterparty_name"),
           ("ocr_invoice_intake", "supplier_id", "supplier_eik", "supplier_name"),
           ("supplier_invoices", "supplier_id", None, "supplier_name"))


async def papers_without_id(tenant: TenantData, *, eiks: Iterable[str], names: Iterable[str]
                            ) -> Dict[str, Any]:
    """Documents WITHOUT a counterparty id that carry one of the ЕИК, or — with neither an id
    nor a ЕИК — one of the names. ``invoice_ids`` are the invoices among them."""
    eiks, names = set(eiks) - {""}, set(names) - {""}
    out: Dict[str, Any] = {"invoice_ids": set()}
    if not eiks and not names:
        return out
    for coll, id_field, eik_field, name_field in _PAPERS:
        fields = {"_id": 0, "id": 1, name_field: 1, **({eik_field: 1} if eik_field else {})}
        async for r in tenant.collection(coll).find({id_field: {"$in": [None, ""]}}, fields):
            eik = eik_key(r.get(eik_field)) if eik_field else ""
            if eik in eiks if eik else normalize_name(r.get(name_field)) in names:
                key = "%s.%s" % (coll, eik_field if eik else name_field)
                out[key] = out.get(key, 0) + 1
                if coll == "invoices":
                    out["invoice_ids"].add(r["id"])
    return out


async def payments_of(tenant: TenantData, invoice_ids: Iterable[str], names: Iterable[str]) -> int:
    """How many payments are allocated to ``invoice_ids`` or carry one of the names."""
    invoice_ids, names, paid = sorted(invoice_ids), set(names) - {""}, set()
    if invoice_ids:
        paid = {r["payment_id"] async for r in tenant.payment_allocations.find(
            {"invoice_id": {"$in": invoice_ids}}, {"_id": 0, "payment_id": 1})
            if r.get("payment_id")}
    if names:
        paid |= {r["id"] async for r in tenant.finance_payments.find(
            {"counterparty_name": {"$nin": [None, ""]}}, {"_id": 0, "id": 1, "counterparty_name": 1})
            if normalize_name(r["counterparty_name"]) in names}
    return len(paid)


async def references(tenant: TenantData, ids: Iterable[str]) -> Dict[str, int]:
    """How many stored documents name any of ``ids``.

    By id: the registry of legacy references (``legacy_sources``), the canonical stock
    movements (the supplier is their ``source``, or their ``destination`` when goods are
    returned), the material requests and the scanned receipts / invoices.

    A document without the id still belongs to the firm when it carries its ЕИК (Р168: the
    id when there is one, else the ЕИК) or, with neither, its name — the payment ledger stores
    only a name. Two records with one ЕИК therefore BOTH count such a document: nobody
    can tell which of them it meant, so the merge stays the Owner's (fail closed)."""
    from app.master_data import legacy_sources as ls
    from app.services.warehouse_movements.envelope import LocationType
    out: Dict[str, int] = {}
    ids = list(ids)

    def add(name: str, n: int) -> None:
        if n:
            out[name] = out.get(name, 0) + n
    for ref in ls.references_to("counterparties"):
        add("%s.%s" % (ref.collection, ref.field), await tenant.collection(
            ref.collection).count_documents({**dict(ref.where), ref.field: {"$in": ids}}))
    supplier = LocationType.SUPPLIER.value
    add("warehouse_transactions.supplier", await tenant.warehouse_transactions.count_documents(
        {"$or": [{side + ".location_type": supplier, side + ".location_id": {"$in": ids}}
                 for side in ("source", "destination")]}))
    add("material_requests.source.supplier_id", await tenant.material_requests.count_documents(
        {"source.supplier_id": {"$in": ids}}))
    add("ocr_invoice_intake.supplier_id", await tenant.ocr_invoice_intake.count_documents(
        {"supplier_id": {"$in": ids}}))

    own = await tenant.counterparties.find(
        {"id": {"$in": ids}}, {"_id": 0, "name": 1, "eik": 1, "client_id": 1}).to_list(None)
    eiks = {eik_key(r.get("eik")) for r in own} - {""}
    names = {normalize_name(r.get("name")) for r in own} - {""}
    invoice_ids = {r["id"] async for r in tenant.invoices.find(
        {"supplier_counterparty_id": {"$in": ids}}, {"_id": 0, "id": 1})}
    papers = await papers_without_id(tenant, eiks=eiks, names=names)
    invoice_ids |= papers.pop("invoice_ids")
    for name, n in papers.items():
        add(name, n)
    if eiks:
        subs = [r["id"] async for r in tenant.subcontractors.find(
            {"eik": {"$nin": [None, ""]}}, {"_id": 0, "id": 1, "eik": 1})
            if eik_key(r["eik"]) in eiks]
        if subs:                                   # the same firm's contracts as subcontractor
            for ref in ls.references_to("subcontractors"):       # contracts, acts, payments
                add("%s.eik" % ref.collection, await tenant.collection(
                    ref.collection).count_documents({**dict(ref.where), ref.field: {"$in": subs}}))
    clients = sorted({r["client_id"] for r in own if r.get("client_id")})
    if clients:                                    # the same person's contracts as client
        add("projects.client", await tenant.projects.count_documents({"owner_id": {"$in": clients}}))

    add("finance_payments", await payments_of(tenant, invoice_ids, names))
    return out


# ═══════════════════════════════════════════════════════ duplicates (read)
async def duplicate_groups(tenant: TenantData) -> Dict[str, List[Dict[str, Any]]]:
    """``same_eik`` — the same ЕИК, at least two ACTIVE records; ``same_name`` — the same
    normalised name without a contradicting ЕИК: a hint only, a person decides."""
    rows = await tenant.counterparties.find(
        {"active": {"$ne": False}},
        {"_id": 0, "id": 1, "name": 1, "type": 1, "eik": 1, "vat_number": 1, "created_at": 1,
         "merged_into": 1}).to_list(None)
    rows = [r for r in rows if not is_merged(r)]
    by_eik: Dict[str, List[dict]] = {}
    by_name: Dict[str, List[dict]] = {}
    for r in rows:
        r.pop("merged_into", None)
        if eik_key(r.get("eik")):
            by_eik.setdefault(eik_key(r["eik"]), []).append(r)
        if normalize_name(r.get("name")):
            by_name.setdefault(normalize_name(r["name"]), []).append(r)

    def pack(groups):
        return [{"key": k, "members": sorted(m, key=lambda x: (str(x.get("created_at") or ""),
                                                               x["id"]))}
                for k, m in sorted(groups.items()) if len(m) > 1]
    same_name = {k: m for k, m in by_name.items()
                 if len({eik_key(x.get("eik")) for x in m if eik_key(x.get("eik"))}) < 2
                 and any(not eik_key(x.get("eik")) for x in m)}
    return {"same_eik": pack(by_eik), "same_name": pack(same_name)}


# ═══════════════════════════════════════════════════════ preview
def _snapshot(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in ("_id", "org_id")}


def _token(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str,
                                     ensure_ascii=False).encode()).hexdigest()


async def _pair(tenant, source_id: str, target_id: str, session=None):
    kw = {} if session is None else {"session": session}
    source = await tenant.counterparties.get(source_id, {"_id": 0}, **kw)
    target = await tenant.counterparties.get(target_id, {"_id": 0}, **kw)
    if not source or not target:
        raise refuse(404, "COUNTERPARTY_NOT_FOUND", "Контрагентът не е намерен")
    return source, target


async def preview(tenant: TenantData, user: Dict[str, Any], source_id: str, target_id: str,
                  session=None) -> Dict[str, Any]:
    """What the merge would do. Writes nothing."""
    require_reader(user)
    source, target = await _pair(tenant, source_id, target_id, session)
    source_ids = await family_ids(tenant, source_id, session)
    refs = {"source": await references(tenant, source_ids),
            "target": await references(tenant, await family_ids(tenant, target_id, session))}
    blocking: List[Dict[str, str]] = []

    def block(code, message):
        blocking.append({"code": code, "message": message})
    if source_id == target_id:
        block("MERGE_SAME_RECORD", "Записът не се слива със себе си")
    if is_merged(source):
        block("MERGE_SOURCE_MERGED", "Първият запис вече е слят")
    if is_merged(target) or target.get("active") is False:
        block("MERGE_TARGET_NOT_ACTIVE", "Записът, който остава, не е активен")
    ks, kt = eik_key(source.get("eik")), eik_key(target.get("eik"))
    if ks and kt and ks != kt:
        block("MERGE_EIK_DIFFERS", "Двата записа са с различен ЕИК — различни фирми")
    owner_only = bool(refs["source"])
    if user.get("role") not in MERGE_ROLES or (owner_only and user.get("role") != "Owner"):
        block("MERGE_OWNER_ONLY" if owner_only else "MERGE_ADMIN_ONLY",
              "По записа има документи — слива само Собственикът" if owner_only
              else "Слива Собственикът или Администраторът")
    conflicts, only_source = [], []
    for f in FIELDS:
        a, b = source.get(f), target.get(f)
        if a in (None, "") or a == b:
            continue
        (only_source if b in (None, "") else conflicts).append(
            {"field": f, "source": a, "target": b})
    return {"source": _snapshot(source), "target": _snapshot(target),
            "same_eik": bool(ks and ks == kt), "conflicts": conflicts,
            "only_in_source": only_source, "references": refs, "blocking": blocking,
            "owner_only": owner_only, "executable": not blocking,
            "effects": ["source_deactivated", "history_keeps_both", "documents_shown_under_target"],
            "not_changed": ["target_record", "documents", "nothing_deleted"],
            "preview_token": _token(_snapshot(source), _snapshot(target), refs)}


# ═══════════════════════════════════════════════════════ writes
async def _serialise(tenant: TenantData, session) -> int:
    """The next history position of this firm. Every merge / unmerge writes this one
    document inside its transaction, so two of them conflict and run one after the other
    (A→B together with B→C cannot both pass their checks)."""
    kw = {} if session is None else {"session": session}
    raw = tenant._db                                         # noqa: SLF001 — tenant_id-keyed store
    lock_id = "legacy-merge:%s:%s" % (tenant.org_id, ENTITY)
    await raw[LOCK_COLLECTION].update_one(
        {"_id": lock_id, "tenant_id": tenant.org_id}, {"$inc": {"sequence": 1}},
        upsert=True, **kw)
    doc = await raw[LOCK_COLLECTION].find_one({"_id": lock_id, "tenant_id": tenant.org_id}, **kw)
    return int(doc["sequence"])


async def _history_insert(tenant: TenantData, event: Dict[str, Any], session) -> None:
    kw = {} if session is None else {"session": session}
    await tenant._db[HISTORY_COLLECTION].insert_one(dict(event), **kw)      # noqa: SLF001


async def merge(tenant: TenantData, user: Dict[str, Any], key: str, *, source_id: str,
                target_id: str, preview_token: str, confirm: Any, reason: Any) -> Dict[str, Any]:
    if user.get("role") not in MERGE_ROLES:
        raise refuse(403, "MERGE_ADMIN_ONLY", "Слива Собственикът или Администраторът")
    if confirm is not True:
        raise refuse(422, "MERGE_CONFIRM_REQUIRED", "Потвърдете прегледа преди сливането")
    reason = require_reason(reason)

    async def work(session):
        sequence = await _serialise(tenant, session)
        pv = await preview(tenant, user, source_id, target_id, session)
        if pv["blocking"]:
            b = pv["blocking"][0]
            raise refuse(403 if b["code"] in ("MERGE_OWNER_ONLY", "MERGE_ADMIN_ONLY") else 409,
                         b["code"], b["message"], blocking=pv["blocking"])
        if pv["preview_token"] != preview_token:
            raise refuse(409, "MERGE_PREVIEW_STALE",
                         "Записите се промениха след прегледа — прегледайте отново")
        now = now_iso()
        event_id = str(uuid.uuid4())
        kw = {} if session is None else {"session": session}
        res = await tenant.counterparties.update_one(
            {"id": source_id, "merged_into": {"$in": [None, ""]}},
            {"$set": {"active": False, "merged_into": target_id, "merged_at": now,
                      "merged_by": user["id"], "merge_event_id": event_id, "updated_at": now}}, **kw)
        if res.matched_count != 1:
            raise refuse(409, "MERGE_SOURCE_MERGED", "Първият запис вече е слят")
        await _history_insert(tenant, {
            "id": event_id, "tenant_id": tenant.org_id, "entity_type": ENTITY, "kind": KIND_MERGE,
            "sequence": sequence, "source_id": source_id, "target_id": target_id,
            "source_before": pv["source"], "target_before": pv["target"],
            "references": pv["references"], "conflicts": pv["conflicts"],
            "only_in_source": pv["only_in_source"], "reason": reason, "actor_id": user["id"],
            "occurred_at": now, "preview_token": preview_token}, session)
        await audit(session, user, action="counterparty.merged", entity_type="counterparty",
                    entity_id=source_id, reason=reason, key=key, source_flow=SOURCE_FLOW,
                    diff={"merge_event_id": event_id, "target_id": target_id,
                          "source_name": pv["source"].get("name"),
                          "target_name": pv["target"].get("name"),
                          "references": pv["references"]["source"],
                          "active": {"before": pv["source"].get("active", True), "after": False}})
        return {"ok": True, "merge_event_id": event_id, "source_id": source_id,
                "target_id": target_id}
    return await keyed_transaction(user, key, "counterparty.merge.execute", {
        "source_id": source_id, "target_id": target_id, "preview_token": preview_token,
        "reason": reason}, work)


async def unmerge(tenant: TenantData, user: Dict[str, Any], key: str, *, source_id: str,
                  reason: Any) -> Dict[str, Any]:
    """Take the merge back: the source becomes what it was; the history gets a second event."""
    if user.get("role") not in MERGE_ROLES:
        raise refuse(403, "MERGE_ADMIN_ONLY", "Отменя Собственикът или Администраторът")
    reason = require_reason(reason)

    async def work(session):
        sequence = await _serialise(tenant, session)
        kw = {} if session is None else {"session": session}
        source = await tenant.counterparties.get(source_id, {"_id": 0}, **kw)
        if not source:
            raise refuse(404, "COUNTERPARTY_NOT_FOUND", "Контрагентът не е намерен")
        if not is_merged(source):
            raise refuse(409, "NOT_MERGED", "Записът не е слят")
        if user.get("role") != "Owner" and await references(
                tenant, await family_ids(tenant, source_id, session)):
            raise refuse(403, "MERGE_OWNER_ONLY",
                         "По записа има документи — отменя само Собственикът")
        event = await tenant._db[HISTORY_COLLECTION].find_one(            # noqa: SLF001
            {"tenant_id": tenant.org_id, "id": source.get("merge_event_id"), "kind": KIND_MERGE},
            {"_id": 0}, **kw)
        if not event:
            raise refuse(409, "MERGE_HISTORY_MISSING", "Липсва историята на сливането")
        now, event_id = now_iso(), str(uuid.uuid4())
        was_active = (event.get("source_before") or {}).get("active", True)
        await tenant.counterparties.update_one(
            {"id": source_id, "merge_event_id": event["id"]},
            {"$set": {"active": was_active, "merged_into": None, "updated_at": now,
                      "unmerged_at": now, "unmerged_by": user["id"]}}, **kw)
        await _history_insert(tenant, {
            "id": event_id, "tenant_id": tenant.org_id, "entity_type": ENTITY,
            "kind": KIND_UNMERGE, "sequence": sequence, "source_id": source_id,
            "target_id": source["merged_into"], "reverses_event_id": event["id"],
            "reason": reason, "actor_id": user["id"], "occurred_at": now}, session)
        await audit(session, user, action="counterparty.unmerged", entity_type="counterparty",
                    entity_id=source_id, reason=reason, key=key, source_flow=SOURCE_FLOW,
                    diff={"reverses_event_id": event["id"], "target_id": source["merged_into"],
                          "active": {"before": False, "after": was_active}})
        return {"ok": True, "unmerge_event_id": event_id, "source_id": source_id}
    return await keyed_transaction(user, key, "counterparty.unmerge.execute",
                                   {"source_id": source_id, "reason": reason}, work)


async def history(tenant: TenantData, user: Dict[str, Any], counterparty_id: str) -> List[Dict[str, Any]]:
    """Every merge / unmerge that names this record as source or target, oldest first,
    with both records as they were."""
    require_reader(user)
    if not await tenant.counterparties.get(counterparty_id, {"_id": 0, "id": 1}):
        raise refuse(404, "COUNTERPARTY_NOT_FOUND", "Контрагентът не е намерен")
    rows = await tenant._db[HISTORY_COLLECTION].find(                     # noqa: SLF001
        {"tenant_id": tenant.org_id, "entity_type": ENTITY,
         "$or": [{"source_id": counterparty_id}, {"target_id": counterparty_id}]},
        {"_id": 0, "preview_token": 0}).sort("sequence", 1).to_list(500)
    users = await tenant.users.get_many({r.get("actor_id") for r in rows},
                                        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1})
    for r in rows:
        u = users.get(r.get("actor_id")) or {}
        r["actor_name"] = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or None
    return rows
