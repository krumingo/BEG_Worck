"""
RC90 WP-15 fix-15b — a counterparty or a client with any history is not deleted (FLOW-032:
„Използван запис … не се изтрива. Позволени са архивиране, merge и корекция с история.“).

The four routes that delete a party: ``DELETE /counterparties/{id}``, ``/clients/{id}``,
``/companies/{id}``, ``/persons/{id}``. Synthetic data only; the same harness as
``test_wp15_01`` (mongomock always, a disposable LOCAL replica set when it is given).

    PYTHONPATH=. pytest tests/test_wp15_02_party_delete.py -q --noconftest -p no:cacheprovider
"""
import re
from pathlib import Path

import pytest

from tests.test_wp15_01_data_quality_audit import (  # noqa: F401 — ``backend`` is a fixture
    DOC_KINDS, EIK, ORG, ORG_B, _doc, _merge, backend, cp, headers, last_event, ok, refused, run)

PARTIES = {
    "clients": ("client", {"first_name": "Иван", "last_name": "Пробен", "is_active": True}),
    "companies": ("company", {"name": "Проба Строй ЕООД", "eik": EIK}),
    "persons": ("person", {"first_name": "Иван", "last_name": "Пробен"}),
}


def _client_doc(collection, cid, kind):
    o = {"id": "d1", "org_id": ORG}
    name = "проба  СТРОЙ еоод" if collection == "companies" else " иван  ПРОБЕН "
    owner_type = "company" if collection == "companies" else "person"
    return {
        "project": [("projects", {**o, "name": "О", "owner_id": cid, "owner_type": owner_type})],
        "project of an older record": [("projects", {**o, "name": "О", "client_id": cid})],
        "sale": [("sales", {**o, "client_id": cid})],
        "invoice line": [("invoice_lines", {**o, "allocations": [
            {"type": "client", "ref_id": cid, "qty": 1}]})],
        "invoice by name": [("invoices", {**o, "direction": "Issued", "counterparty_name": name})],
        "payment by name": [("finance_payments", {**o, "counterparty_name": name})],
        "counterparty": [("counterparties", cp("cp-x", "Свързан", client_id=cid))],
        "warehouse": [("warehouses", {**o, "name": "С", "type": "person", "person_id": cid})],
        "invoice by ЕИК": [("invoices", {**o, "direction": "Issued", "counterparty_eik": EIK})],
        "payment of its invoice": [
            ("invoices", {**o, "direction": "Issued", "counterparty_eik": EIK}),
            ("finance_payments", {**o, "counterparty_name": "друг текст"}),
            ("payment_allocations", {**o, "payment_id": "d1", "invoice_id": "d1"})],
    }[kind]


CLIENT_KINDS = ["project", "project of an older record", "sale", "invoice line", "invoice by name",
                "payment by name", "counterparty", "warehouse"]
CASES = [(c, k) for c in PARTIES for k in CLIENT_KINDS] + [
    ("companies", "invoice by ЕИК"), ("companies", "payment of its invoice")]


async def _snapshot(op):
    return {n: await op[n].find({}, {"_id": 0}).to_list(None)
            for n in sorted(await op.list_collection_names()) if not n.startswith("system.")}


# ═══════════════════════════════════════════════════════ counterparties
@pytest.mark.parametrize("kind", DOC_KINDS)
def test_a_counterparty_with_any_document_is_not_deleted(monkeypatch, backend, kind):
    async def scenario(c, op):
        await op.counterparties.insert_one(cp("cp-s", "Двоен запис", EIK, client_id="cl-9"))
        for coll, doc in _doc("cp-s", kind):
            await op[coll].insert_one(doc)
        before = await _snapshot(op)
        d = refused(await c.delete("/api/counterparties/cp-s", headers=headers("owner")),
                    409, "PARTY_HAS_HISTORY")
        assert d["references"] and d["can_archive"] and d["archive_field"] == "active"
        assert "Архивирайте" in d["message"] and "други записи" not in d["message"]
        assert await _snapshot(op) == before                     # a refusal writes nothing

        # the archive that already exists; afterwards nothing more is offered
        ok(await c.put("/api/counterparties/cp-s", json={"active": False}, headers=headers("owner")))
        d = refused(await c.delete("/api/counterparties/cp-s", headers=headers("owner")),
                    409, "PARTY_HAS_HISTORY")
        assert d["can_archive"] is False and "Вече е в архива" in d["message"]
        assert (await op.counterparties.find_one({"id": "cp-s"}))["active"] is False
    run(monkeypatch, backend, scenario)


def test_an_unmerged_counterparty_keeps_its_merge_history(monkeypatch, backend):
    async def scenario(c, op):
        await op.counterparties.insert_many([cp("cp-t", "Остава"), cp("cp-s", "Слят")])
        ok(await _merge(c, "cp-s", "cp-t"))
        ok(await c.post("/api/counterparties/cp-s/unmerge", json={"reason": "грешка"},
                        headers=headers("owner", "k-u")))
        for cid in ("cp-s", "cp-t"):
            d = refused(await c.delete("/api/counterparties/" + cid, headers=headers("owner")),
                        409, "PARTY_HAS_HISTORY")
            assert d["references"] == {"md_merge_history": 2}
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ clients: the three registers
@pytest.mark.parametrize("collection,kind", CASES)
def test_a_client_with_any_document_is_not_deleted(monkeypatch, backend, collection, kind):
    async def scenario(c, op):
        _entity, fields = PARTIES[collection]
        await op[collection].insert_one({"id": "pt-1", "org_id": ORG, **fields})
        for coll, doc in _client_doc(collection, "pt-1", kind):
            await op[coll].insert_one(doc)
        before = await _snapshot(op)
        d = refused(await c.delete("/api/%s/pt-1" % collection, headers=headers("owner")),
                    409, "PARTY_HAS_HISTORY")
        assert d["references"] and "други записи" not in d["message"]
        assert d["can_archive"] is (collection == "clients")
        assert await _snapshot(op) == before
        if collection == "clients":
            ok(await c.put("/api/clients/pt-1", json={"is_active": False}, headers=headers("owner")))
            assert (await op.clients.find_one({"id": "pt-1"}))["is_active"] is False
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ without history
@pytest.mark.parametrize("collection", ["counterparties", *PARTIES])
def test_without_history_it_is_deleted_and_audited(monkeypatch, backend, collection):
    entity, fields = PARTIES.get(collection, ("counterparty", {"name": "Свободен", "eik": EIK}))

    async def scenario(c, op):
        secret = {"phone": "0880000000", "email": "x@example.invalid", "notes": "бележка"}
        await op[collection].insert_one({"id": "pt-1", "org_id": ORG, **fields, **secret})
        # the documents of another firm, and of a record with an id of its own, do not count
        name = fields.get("name") or "Иван Пробен"
        await op.invoices.insert_many([
            {"id": "x", "org_id": ORG_B, "supplier_counterparty_id": "pt-1", "counterparty_eik": EIK},
            {"id": "y", "org_id": ORG, "supplier_counterparty_id": "cp-other", "counterparty_name": name}])
        await op.projects.insert_one({"id": "x", "org_id": ORG_B, "name": "О", "owner_id": "pt-1"})
        ok(await c.delete("/api/%s/pt-1" % collection, headers=headers("owner")))
        assert await op[collection].count_documents({"id": "pt-1"}) == 0
        ev = await last_event(op, entity + ".deleted")
        assert ev["entity_id"] == "pt-1" and ev["actor_id"] == "owner" and ev["tenant_id"] == ORG
        assert ev["structured_diff"]["before"] == {k: v for k, v in fields.items() if k != "is_active"}
        assert not [v for v in secret.values() if v in repr(ev)]     # the log is immutable
        assert (await c.delete("/api/%s/pt-1" % collection, headers=headers("owner"))).status_code == 404
    run(monkeypatch, backend, scenario)


def test_the_rights_did_not_change(monkeypatch, backend):
    async def scenario(c, op):
        await op.counterparties.insert_one(cp("pt-1", "Свободен"))
        for coll, (_e, fields) in PARTIES.items():
            await op[coll].insert_one({"id": "pt-1", "org_id": ORG, **fields})
        for coll in ("counterparties", *PARTIES):
            for who in ("sm", "tech", "worker", "driver"):
                r = await c.delete("/api/%s/pt-1" % coll, headers=headers(who))
                assert r.status_code == 403, (coll, who, r.status_code)
            assert (await c.delete("/api/%s/pt-1" % coll, headers=headers("b-owner"))).status_code == 404
            assert await op[coll].count_documents({"id": "pt-1"}) == 1
    run(monkeypatch, backend, scenario)


def test_no_other_code_deletes_a_party():
    """Every hard delete of a counterparty / client goes through ``party_delete.delete_unused``."""
    root = Path(__file__).resolve().parent.parent / "app"
    pattern = re.compile(r"(counterparties|clients|companies|persons)\"?\]?\.(delete_one|delete_many|"
                         r"find_one_and_delete)\(")
    found = [p.name for p in root.rglob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert found == []
    guarded = sum(p.read_text(encoding="utf-8").count("party_delete.delete_unused(")
                  for p in (root / "routes").glob("*.py"))
    assert guarded == 4
