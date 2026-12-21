"""
RC90 WP-15 (fix-15b) — a counterparty or a client with any history is never hard-deleted.

FLOW-032 „Merge и архивиране“: „Използван запис в отчет, фактура, акт, склад, актив или
плащане не се изтрива. Позволени са архивиране, merge и корекция с история.“

One guard for the four routes that delete a party: ``DELETE /counterparties/{id}``,
``/clients/{id}``, ``/companies/{id}`` and ``/persons/{id}``. What counts as history of a
counterparty is exactly what makes its merge the Owner's
(:func:`counterparty_merge.references`) plus an earlier merge; a client has its own list
(:func:`client_references`). With history → 409 ``PARTY_HAS_HISTORY``, nothing is written:
the person archives the record with the existing flag (``active`` / ``is_active``) or merges
it. Without history → the record is deleted and the canonical AuditEvent keeps what it was.

``MASTER_DATA_MODE=enforce`` keeps its W0-03E contract: there the DELETE of a used
counterparty / client archives it by itself, with its own AuditEvent; the history found here
is handed to it, so it never sees less than this module does.
"""
from __future__ import annotations

from typing import Any, Dict

from app.master_data import counterparty_merge as cpm
from app.master_data.deps import MODE_ENFORCE
from app.master_data.legacy_adapter import _mode_or_503
from app.master_data.merge import HISTORY_COLLECTION
from app.master_data.normalize import normalize_name
from app.services.project_lifecycle import refuse
from app.tenancy.data_access import TenantData

SOURCE_FLOW = "FLOW-032"
ERROR_HISTORY = "PARTY_HAS_HISTORY"

#: collection → (AuditEvent entity type, the record named in the message, the archive flag a
#: person can set today). ``persons`` / ``companies`` have no archive in their own routes.
PARTIES = {
    "counterparties": ("counterparty", "Контрагентът", "active"),
    "clients": ("client", "Клиентът", "is_active"),
    "companies": ("company", "Фирмата", None),
    "persons": ("person", "Лицето", None),
}

#: What the AuditEvent keeps of a deleted record: enough to know which one it was. The phone,
#: e-mail, address and free text are deleted with the record — the audit log is immutable.
KEPT = ("name", "first_name", "last_name", "type", "eik", "vat_number", "client_id", "created_at")

#: What stands in the way, for the message. The key is the collection of the reference.
LABELS = {
    "invoices": "фактури", "supplier_invoices": "входящи фактури", "invoice_lines": "редове от фактури",
    "finance_payments": "плащания", "warehouse_batches": "складови партиди",
    "warehouse_transactions": "складови движения", "material_requests": "заявки",
    "ocr_invoice_intake": "бонове и сканирани документи", "subcontractor_packages": "договори",
    "subcontractor_acts": "протоколи и актове", "subcontractor_payments": "плащания към подизпълнител",
    "projects": "обекти", "sales": "продажби", "counterparties": "свързани контрагенти",
    "warehouses": "складове", HISTORY_COLLECTION: "сливания",
}


async def client_references(tenant: TenantData, collection: str, doc: Dict[str, Any]
                            ) -> Dict[str, int]:
    """Stored documents of a client. ``projects.owner_id`` may name a record of any of the
    three client registers whatever ``owner_type`` says, so the id decides; the offers, acts and
    invoices of the client hang on those projects. An invoice or a payment without an id counts
    by ЕИК (a firm) or by name — in doubt it counts."""
    out: Dict[str, int] = {}
    cid = doc["id"]

    async def add(name: str, handle, query: Dict[str, Any]) -> None:
        n = await handle.count_documents(query)
        if n:
            out[name] = n
    await add("projects.owner_id", tenant.projects, {"$or": [{"owner_id": cid}, {"client_id": cid}]})
    await add("sales.client_id", tenant.sales, {"client_id": cid})
    await add("counterparties.client_id", tenant.counterparties, {"client_id": cid})
    await add("invoice_lines.allocations", tenant.invoice_lines,
              {"allocations": {"$elemMatch": {"type": "client", "ref_id": cid}}})
    await add("warehouses.person_id", tenant.warehouses, {"person_id": cid})
    name = doc.get("name") or " ".join(
        x for x in (doc.get("first_name"), doc.get("last_name")) if x)
    papers = await cpm.papers_without_id(tenant, eiks={cpm.eik_key(doc.get("eik"))},
                                         names={normalize_name(name)})
    invoice_ids = papers.pop("invoice_ids")
    out.update(papers)
    paid = await cpm.payments_of(tenant, invoice_ids, {normalize_name(name)})
    if paid:
        out["finance_payments"] = paid
    return out


async def history_of(tenant: TenantData, collection: str, doc: Dict[str, Any]) -> Dict[str, int]:
    if collection != "counterparties":
        return await client_references(tenant, collection, doc)
    out = await cpm.references(tenant, await cpm.family_ids(tenant, doc["id"]))
    merged = await tenant._db[HISTORY_COLLECTION].count_documents(           # noqa: SLF001
        {"tenant_id": tenant.org_id, "entity_type": cpm.ENTITY,
         "$or": [{"source_id": doc["id"]}, {"target_id": doc["id"]}]})
    if merged:
        out[HISTORY_COLLECTION] = merged
    return out


def _why(refs: Dict[str, int]) -> str:
    counts: Dict[str, int] = {}
    for key, n in refs.items():
        label = LABELS.get(key.split(".")[0], "други записи")
        counts[label] = counts.get(label, 0) + n
    return ", ".join("%s – %d" % item for item in counts.items())


async def require_no_history(tenant: TenantData, collection: str, doc: Dict[str, Any]
                             ) -> Dict[str, int]:
    """409 when the record has history. The found references are returned only in ``enforce``,
    for the adapter that archives there (see the module docstring); otherwise ``{}``."""
    refs = await history_of(tenant, collection, doc)
    if not refs:
        return {}
    _entity, who, flag = PARTIES[collection]
    if flag and _mode_or_503() == MODE_ENFORCE:
        return refs
    archived = bool(flag) and doc.get(flag) is False
    if archived:
        advice = "Вече е в архива и остава там."
    elif flag:
        advice = "Архивирайте записа – документите остават, а той не се предлага за нови."
    else:
        advice = "Записът остава в регистъра."
    raise refuse(409, ERROR_HISTORY, "%s не се изтрива, защото има история: %s. %s" % (
        who, _why(refs), advice), references=refs, can_archive=bool(flag) and not archived,
        archive_field=flag)


async def delete_unused(db, tenant: TenantData, user: Dict[str, Any], collection: str,
                        party_id: str) -> Dict[str, Any]:
    """Hard-delete a record without history and keep what it was in one canonical AuditEvent."""
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    gone = await tenant.collection(collection).find_one_and_delete({"id": party_id}, projection={"_id": 0})
    if gone is None:
        raise refuse(404, "PARTY_NOT_FOUND", "Записът не е намерен")
    entity = PARTIES[collection][0]
    await record_event(db, build_event(
        tenant_id=user["org_id"], actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action=entity + ".deleted", source_flow=SOURCE_FLOW,
        retention_class=RETENTION_R1_CRITICAL_BUSINESS, entity_type=entity, entity_id=party_id,
        reason="без история в документите",
        structured_diff={"before": {k: gone[k] for k in KEPT if gone.get(k)}, "after": None},
        effective_role_assignments=[user.get("role") or ""], source_channel="api",
        tool_or_endpoint="DELETE /%s/{id}" % collection))
    return {"ok": True}
