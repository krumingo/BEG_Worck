"""
RC90 WP-15 — data quality, duplicate merge, audit view, project timeline, client sales.

Plan: ``docs/ops/MASTER_PLAN_90.md`` block WP-15. Acceptance:
  * two counterparties with the same ЕИК → review → merge → the history keeps both;
  * „игнорирай“ without a reason → refusal;
  * the object timeline shows the act, the payment and the delivery acceptance in order.

In-process FastAPI app, real JWTs, ``mongomock_motor`` always; with
``W0_03_REAL_MONGO_URL`` (a disposable LOCAL replica set) again against it — there the
production transaction runner is used unchanged (mongomock has no transactions, so the body
runs without a session). Synthetic data only: the ЕГН / IBAN / phone below are made up.

    PYTHONPATH=. pytest tests/test_wp15_01_data_quality_audit.py -q --noconftest -p no:cacheprovider
"""
import asyncio
import importlib
import sys
import uuid

import pytest

ORG, ORG_B = "ORG-WP15", "ORG-WP15-B"
P, P2 = "prj-wp15-p", "prj-wp15-p2"
STAFF = {"owner": "Owner", "admin": "Admin", "acc": "Accountant", "sm": "SiteManager",
         "tech": "Technician", "worker": "Worker", "driver": "Driver"}
DB_PREFIX = "fixtest_wp15_"
EIK = "999888776"                       # synthetic
FAKE_EGN, FAKE_PHONE = "9001010000", "0880000000"
FAKE_IBAN = "BG00TEST00000000000000"


def _real_refusal():
    from tests.test_w0_03c_real_mongo import _refusal
    return _refusal()


@pytest.fixture(params=["mongomock", pytest.param("real", marks=pytest.mark.skipif(
    bool(_real_refusal()), reason=_real_refusal() or "ok"))])
def backend(request):
    return request.param


class _Db:
    def __init__(self, backend):
        self.backend, self.client, self.name = backend, None, DB_PREFIX + uuid.uuid4().hex[:10]

    async def __aenter__(self):
        if self.backend == "real":
            from motor.motor_asyncio import AsyncIOMotorClient
            from tests.test_w0_03c_real_mongo import REAL_URL
            self.client = AsyncIOMotorClient(REAL_URL, serverSelectionTimeoutMS=5000)
        else:
            from mongomock_motor import AsyncMongoMockClient
            self.client = AsyncMongoMockClient()
        return self.client[self.name]

    async def __aexit__(self, *exc):
        if self.backend == "real":
            assert self.name.startswith(DB_PREFIX)
            await self.client.drop_database(self.name)
            self.client.close()


def cp(cid, name, eik=None, org=ORG, **kw):
    doc = {"id": cid, "org_id": org, "name": name, "type": "supplier", "active": True,
           "created_at": "2026-12-01", "updated_at": "2026-12-01", **kw}
    if eik:
        doc["eik"] = eik
    return doc


async def seed(op):
    for org in (ORG, ORG_B):
        await op.organizations.insert_one({"id": org, "name": org})
        await op.subscriptions.insert_one({"org_id": org, "plan_id": "enterprise", "status": "active"})
    for uid, role in STAFF.items():
        await op.users.insert_one({"id": uid, "org_id": ORG, "role": role, "is_active": True,
                                   "email": uid + "@wp15.example", "first_name": uid.title(),
                                   "last_name": "Тест"})
    await op.users.insert_one({"id": "b-owner", "org_id": ORG_B, "role": "Owner", "is_active": True,
                               "email": "b@wp15.example", "first_name": "B", "last_name": "Owner"})
    await op.clients.insert_one({"id": "cl-1", "org_id": ORG, "first_name": "Клиент",
                                 "last_name": "Тестов"})
    await op.companies.insert_one({"id": "co-1", "org_id": ORG, "name": "Възложител Тест ЕООД"})
    await op.projects.insert_many([
        {"id": P, "org_id": ORG, "name": "Обект P", "code": "P-1", "status": "Active",
         "owner_id": "cl-1", "owner_type": "person"},
        {"id": P2, "org_id": ORG, "name": "Обект P2", "code": "P-2", "status": "Active",
         "owner_id": "co-1", "owner_type": "company"}])
    for uid, rip in (("sm", "SiteManager"), ("tech", "Technician"), ("worker", "Worker")):
        await op.project_team.insert_one({"id": "pt-" + uid, "org_id": ORG, "project_id": P,
                                          "user_id": uid, "role_in_project": rip, "active": True})


def headers(uid, key=None):
    from app.deps.auth import create_token
    org = ORG_B if uid.startswith("b-") else ORG
    role = "Owner" if uid.startswith("b-") else STAFF[uid]
    h = {"Authorization": "Bearer " + create_token({"user_id": uid, "org_id": org, "role": role})}
    if key is not None:
        h["Idempotency-Key"] = key
    return h


ROUTERS = ("dq", "audit_view", "counterparties", "clients", "sales", "projects")


def run(monkeypatch, backend, scenario):
    import httpx
    from fastapi import FastAPI
    from app.master_data.deps import ENV_MODE
    monkeypatch.setenv(ENV_MODE, "off")
    monkeypatch.setenv("PERMISSION_SERVICE_MODE", "off")
    mods = [importlib.import_module("app.routes." + r) for r in ROUTERS]
    for name in ("app.services.project_lifecycle", "app.services.auth_tx", "app.audit.store",
                 "app.services.site_receipt_match", "app.services.canonical_material_cost",
                 "app.services.labor_quantity_service", "app.services.labor_downtime_service"):
        importlib.import_module(name)

    async def body():
        async with _Db(backend) as op:
            await seed(op)
            import app.db as appdb
            monkeypatch.setattr(appdb, "db", op)
            for mname, mod in list(sys.modules.items()):
                if mod is None or not (mname == "app" or mname.startswith("app.")):
                    continue
                cur = getattr(mod, "db", None)
                if cur is not None and "Database" in type(cur).__name__:
                    monkeypatch.setattr(mod, "db", op)
            if backend == "mongomock":
                from app.services import auth_tx

                async def no_session(_db, fn):
                    return await fn(None)
                monkeypatch.setattr(auth_tx, "run_in_transaction", no_session)
            app = FastAPI()
            for m in mods:
                app.include_router(m.router, prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://wp15") as c:
                return await scenario(c, op)
    return asyncio.run(body())


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text)
    return r.json()


def refused(r, status, code):
    assert r.status_code == status, (r.status_code, r.text)
    detail = r.json()["detail"]
    assert (detail.get("error_code") if isinstance(detail, dict) else detail) == code, detail
    return detail


async def last_event(op, action):
    rows = await op.audit_events.find({"action": action}).sort("sequence", -1).to_list(1)
    return rows[0] if rows else None


# ═══════════════════════════════════════════════════════ 1. merge of duplicates
async def _preview(c, source, target, who="owner"):
    return ok(await c.get("/api/counterparties/merge-preview", headers=headers(who),
                          params={"source_id": source, "target_id": target}))


async def _merge(c, source, target, who="owner", key=None, **over):
    pv = await _preview(c, source, target)
    body = {"source_id": source, "target_id": target, "preview_token": pv["preview_token"],
            "confirm": True, "reason": "една фирма, въведена два пъти", **over}
    return await c.post("/api/counterparties/merge", json=body,
                        headers=headers(who, key or uuid.uuid4().hex))


def test_same_eik_review_merge_history_keeps_both_and_is_reversed(monkeypatch, backend):
    async def scenario(c, op):
        await op.counterparties.insert_many([
            cp("cp-a", "Доставчик Тест ЕООД", EIK, address="Адрес 1"),
            cp("cp-bb", "ДОСТАВЧИК ТЕСТ", "BG " + EIK, address="Адрес 2", email="b@example.invalid"),
            cp("cp-c", "Друга фирма", "111222333"),
            cp("cp-foreign", "Чужда", EIK, org=ORG_B)])
        await op.invoices.insert_many([
            {"id": "inv-1", "org_id": ORG, "supplier_counterparty_id": "cp-a", "total": 10,
             "issue_date": "2026-12-01", "invoice_no": "1", "direction": "Received"},
            {"id": "inv-2", "org_id": ORG, "supplier_counterparty_id": "cp-bb", "total": 5,
             "issue_date": "2026-12-02", "invoice_no": "2", "direction": "Received"}])
        before = await op.counterparties.find_one({"id": "cp-bb"}, {"_id": 0})
        target_before = await op.counterparties.find_one({"id": "cp-a"}, {"_id": 0})

        dup = ok(await c.get("/api/counterparties/duplicates", headers=headers("acc")))
        assert [[m["id"] for m in g["members"]] for g in dup["same_eik"]] == [["cp-a", "cp-bb"]]
        pv = await _preview(c, "cp-bb", "cp-a")
        assert pv["same_eik"] and pv["executable"] and pv["owner_only"]
        assert {x["field"] for x in pv["conflicts"]} == {"name", "eik", "address"}
        assert [x["field"] for x in pv["only_in_source"]] == ["email"]
        assert pv["references"]["source"] == {"invoices.supplier_counterparty_id": 1}
        assert await op.md_merge_history.count_documents({}) == 0      # a review writes nothing

        # a merge without the confirmation / the reason / the key is refused; nothing written
        refused(await _merge(c, "cp-bb", "cp-a", confirm=False), 422, "MERGE_CONFIRM_REQUIRED")
        refused(await _merge(c, "cp-bb", "cp-a", reason="  "), 400, "REASON_REQUIRED")
        refused(await c.post("/api/counterparties/merge", headers=headers("owner"), json={
            "source_id": "cp-bb", "target_id": "cp-a", "preview_token": pv["preview_token"],
            "confirm": True, "reason": "x"}), 428, "IDEMPOTENCY_KEY_REQUIRED")
        # documents name the source → the Owner's decision, not the Admin's (FLOW-032)
        refused(await _merge(c, "cp-bb", "cp-a", who="admin"), 403, "MERGE_OWNER_ONLY")
        refused(await _merge(c, "cp-bb", "cp-a", who="acc"), 403, "MERGE_ADMIN_ONLY")
        refused(await _merge(c, "cp-bb", "cp-a", preview_token="old"), 409, "MERGE_PREVIEW_STALE")
        assert await op.counterparties.find_one({"id": "cp-bb"}, {"_id": 0}) == before

        done = ok(await _merge(c, "cp-bb", "cp-a", key="k-merge"))
        src = await op.counterparties.find_one({"id": "cp-bb"}, {"_id": 0})
        assert src["merged_into"] == "cp-a" and src["active"] is False
        assert {k: src[k] for k in ("name", "eik", "address", "email")} == \
            {k: before[k] for k in ("name", "eik", "address", "email")}          # kept whole
        assert await op.counterparties.find_one({"id": "cp-a"}, {"_id": 0}) == target_before
        assert (await op.invoices.find_one({"id": "inv-2"}))["supplier_counterparty_id"] == "cp-bb"

        # the history keeps BOTH, from either side
        for side in ("cp-a", "cp-bb"):
            h = ok(await c.get("/api/counterparties/%s/merge-history" % side,
                               headers=headers("owner")))["items"]
            assert len(h) == 1 and h[0]["id"] == done["merge_event_id"]
            assert h[0]["source_before"]["name"] == "ДОСТАВЧИК ТЕСТ"
            assert h[0]["target_before"]["name"] == "Доставчик Тест ЕООД"
        assert (await last_event(op, "counterparty.merged"))["entity_id"] == "cp-bb"

        # the documents of both are read under the record that stays
        detail = ok(await c.get("/api/counterparties/cp-a", headers=headers("acc")))
        assert detail["total_invoiced"] == 15 and detail["merged_from"] == ["cp-bb"]
        lst = ok(await c.get("/api/counterparties", headers=headers("acc")))["items"]
        assert {x["id"]: x["invoice_count"] for x in lst} == {"cp-a": 2, "cp-c": 0}
        assert ok(await c.get("/api/counterparties/duplicates",
                              headers=headers("acc")))["same_eik"] == []

        # a merged record is history: no edit, no delete, no second merge
        refused(await c.put("/api/counterparties/cp-bb", json={"name": "Ново"},
                            headers=headers("owner")), 409, "COUNTERPARTY_MERGED")
        refused(await c.delete("/api/counterparties/cp-bb", headers=headers("owner")),
                409, "COUNTERPARTY_MERGED")
        refused(await c.delete("/api/counterparties/cp-a", headers=headers("owner")),
                409, "COUNTERPARTY_HAS_MERGED")
        refused(await _merge(c, "cp-bb", "cp-c"), 409, "MERGE_SOURCE_MERGED")

        # the reversal is a new event; the merge event stays
        refused(await c.post("/api/counterparties/cp-bb/unmerge", json={},
                             headers=headers("owner", "k-u0")), 400, "REASON_REQUIRED")
        ok(await c.post("/api/counterparties/cp-bb/unmerge", json={"reason": "различни фирми"},
                        headers=headers("owner", "k-u1")))
        back = await op.counterparties.find_one({"id": "cp-bb"}, {"_id": 0})
        assert back["active"] is True and not back["merged_into"]
        h = ok(await c.get("/api/counterparties/cp-a/merge-history", headers=headers("owner")))["items"]
        assert [x["kind"] for x in h] == ["merge", "unmerge"]
        assert h[1]["reverses_event_id"] == h[0]["id"]
    run(monkeypatch, backend, scenario)


def _doc(cid, kind):
    """One document of every kind that makes a merge the Owner's decision."""
    o, sup = {"id": "d1", "org_id": ORG}, {"location_type": "supplier", "location_id": cid}
    return {
        "invoice by id": [("invoices", {**o, "supplier_counterparty_id": cid})],
        "invoice by ЕИК": [("invoices", {**o, "counterparty_eik": "BG" + EIK})],
        "batch": [("warehouse_batches", {**o, "supplier_id": cid})],
        "receipt into stock": [("warehouse_transactions", {**o, "source": sup})],
        "return to the supplier": [("warehouse_transactions", {**o, "destination": sup})],
        "request": [("material_requests", {**o, "source": {"type": "supplier", "supplier_id": cid}})],
        "scanned receipt": [("ocr_invoice_intake", {**o, "supplier_id": cid})],
        "scanned receipt by ЕИК": [("ocr_invoice_intake", {**o, "supplier_eik": EIK})],
        "supplier invoice": [("supplier_invoices", {**o, "supplier_id": cid})],
        "supplier invoice by name": [("supplier_invoices", {**o, "supplier_name": "двоен запис"})],
        "invoice by name": [("invoices", {**o, "counterparty_name": "ДВОЕН  запис"})],
        "payment by name": [("finance_payments", {**o, "counterparty_name": " двоен  ЗАПИС "})],
        "payment of its invoice": [
            ("invoices", {**o, "supplier_counterparty_id": cid}),
            ("finance_payments", {**o, "counterparty_name": "друг текст"}),
            ("payment_allocations", {**o, "payment_id": "d1", "invoice_id": "d1"})],
        "contract as subcontractor": [
            ("subcontractors", {**o, "eik": EIK}),
            ("subcontractor_packages", {**o, "subcontractor_id": "d1"})],
        "act as subcontractor": [
            ("subcontractors", {**o, "eik": EIK}),
            ("subcontractor_acts", {**o, "subcontractor_id": "d1"})],
        "payment as subcontractor": [
            ("subcontractors", {**o, "eik": EIK}),
            ("subcontractor_payments", {**o, "subcontractor_id": "d1"})],
        "contract as client": [("projects", {**o, "name": "О", "owner_id": "cl-9"})],
    }[kind]


DOC_KINDS = [
    "invoice by id", "invoice by ЕИК", "invoice by name", "supplier invoice",
    "supplier invoice by name", "batch", "receipt into stock", "return to the supplier",
    "request", "scanned receipt", "scanned receipt by ЕИК", "payment by name",
    "payment of its invoice", "contract as subcontractor", "act as subcontractor",
    "payment as subcontractor", "contract as client"]


@pytest.mark.parametrize("kind", DOC_KINDS)
def test_every_kind_of_document_makes_the_merge_the_owners(monkeypatch, backend, kind):
    """FLOW-032 „Права“: payments, contracts and stock movements weigh as much as an invoice."""
    async def scenario(c, op):
        await op.counterparties.insert_many([
            cp("cp-t", "Остава"), cp("cp-s", "Двоен запис", EIK, client_id="cl-9"), cp("cp-f", "Свободен")])
        # the documents of another record and of another firm do not count
        await op.finance_payments.insert_one({"id": "x", "org_id": ORG_B, "counterparty_name": "Двоен запис"})
        await op.warehouse_transactions.insert_many([
            {"id": "x", "org_id": ORG, "source": {"location_type": "warehouse", "location_id": "cp-s"}},
            {"id": "y", "org_id": ORG_B, "source": {"location_type": "supplier", "location_id": "cp-s"}}])
        assert not (await _preview(c, "cp-s", "cp-t"))["owner_only"]
        for coll, doc in _doc("cp-s", kind):
            await op[coll].insert_one(doc)
        pv = await _preview(c, "cp-s", "cp-t")
        assert pv["owner_only"] and pv["references"]["source"], kind
        if kind in ("payment by name", "payment of its invoice"):
            assert pv["references"]["source"]["finance_payments"] == 1
        refused(await _merge(c, "cp-s", "cp-t", who="admin"), 403, "MERGE_OWNER_ONLY")
        ok(await _merge(c, "cp-f", "cp-t", who="admin"))              # no documents → the Admin merges
        ok(await _merge(c, "cp-s", "cp-t"))
    run(monkeypatch, backend, scenario)


def test_merge_replay_isolation_and_different_eik(monkeypatch, backend):
    async def scenario(c, op):
        await op.counterparties.insert_many([
            cp("cp-a", "Фирма Тест", EIK), cp("cp-b", "Фирма  Тест"), cp("cp-c", "Фирма Тест", "111222333"),
            cp("cp-foreign", "Чужда", EIK, org=ORG_B)])
        # different non-empty ЕИК = two firms, whatever the name says
        assert "MERGE_EIK_DIFFERS" in [b["code"] for b in (await _preview(c, "cp-c", "cp-a"))["blocking"]]
        refused(await _merge(c, "cp-c", "cp-a"), 409, "MERGE_EIK_DIFFERS")
        refused(await _merge(c, "cp-a", "cp-a"), 409, "MERGE_SAME_RECORD")
        refused(await c.get("/api/counterparties/merge-preview", headers=headers("owner"),
                            params={"source_id": "cp-foreign", "target_id": "cp-a"}),
                404, "COUNTERPARTY_NOT_FOUND")
        refused(await c.get("/api/counterparties/duplicates", headers=headers("sm")),
                403, "MERGE_OFFICE_ONLY")
        # no documents on the source → the Admin may; the same key twice → one merge
        pv = await _preview(c, "cp-b", "cp-a")
        body = {"source_id": "cp-b", "target_id": "cp-a", "preview_token": pv["preview_token"],
                "confirm": True, "reason": "дубликат"}
        first = ok(await c.post("/api/counterparties/merge", json=body, headers=headers("admin", "k1")))
        again = ok(await c.post("/api/counterparties/merge", json=body, headers=headers("admin", "k1")))
        assert first == again and await op.md_merge_history.count_documents({}) == 1
        # FLOW-033: the same ЕИК typed another way is not created as a second record
        r = await c.post("/api/counterparties", headers=headers("acc"),
                         json={"name": "Пак същата", "type": "supplier", "eik": "BG" + EIK})
        assert r.status_code == 400, r.text
    run(monkeypatch, backend, scenario)


def test_two_opposite_merges_at_once_leave_one_active_record(monkeypatch, backend):
    """A→B and B→A sent together: both previews are valid, only one may happen."""
    if backend != "real":
        pytest.skip("needs real transactions")

    async def scenario(c, op):
        await op.counterparties.insert_many([cp("cp-a", "A", EIK), cp("cp-b", "B", EIK)])
        answers = await asyncio.gather(_merge(c, "cp-a", "cp-b"), _merge(c, "cp-b", "cp-a"))
        assert sorted(r.status_code for r in answers)[0] == 200
        assert sum(r.status_code == 200 for r in answers) == 1, [r.text for r in answers]
        rows = await op.counterparties.find({"org_id": ORG}).to_list(None)
        assert [bool(r.get("merged_into")) for r in rows].count(True) == 1
        assert await op.md_merge_history.count_documents({}) == 1
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 2. data quality
async def _downtime_line(op, line_id="ln-1", **kw):
    await op.employee_daily_reports.insert_one({
        "id": line_id, "org_id": ORG, "worker_id": "worker", "project_id": P, "date": "2026-12-01",
        "smr_type": "Престой", "hours": 3, "status": "Approved", "approval_status": "APPROVED",
        "approved_at": "2026-12-02T08:00:00+00:00", **kw})


async def _site_receipt(op, mid="mv-1", **kw):
    from app.services.site_receipt_match import DIRECT_RECEIPT
    await op.warehouse_transactions.insert_one({
        "id": "wt-" + mid, "org_id": ORG, "action": DIRECT_RECEIPT, "movement_id": mid,
        "movement_kind": DIRECT_RECEIPT, "project_id": P, "item_id": "Лепило", "unit": "бр",
        "quantity": 4, "recorded_at": "2026-12-05T09:00:00+00:00", "ledger_sequence": 1,
        "actor_id": "tech", "actor": "tech", **kw})


async def _issues(c, who="owner", **params):
    return ok(await c.get("/api/dq/issues", headers=headers(who), params=params))


def test_dq_rules_and_ignore_needs_a_reason(monkeypatch, backend):
    async def scenario(c, op):
        await _downtime_line(op)
        await _downtime_line(op, "ln-draft", approval_status="SUBMITTED", status="Submitted")
        await _downtime_line(op, "ln-work", smr_type="Шпакловка")
        await _site_receipt(op)
        await op.dq_issues.insert_one({
            "id": "dq-invoice-allocation-i1", "org_id": ORG, "type": "INVOICE_WITHOUT_ALLOCATION",
            "title": "x", "entity_type": "invoice", "entity_id": "i1", "invoice_no": "77",
            "status": "open", "opened_at": "2026-12-10T00:00:00+00:00", "deadline_days": 3,
            "pending_lines": [{"line_id": "l", "unallocated_qty": 1}]})
        await op.counterparties.insert_many([cp("cp-a", "A", EIK), cp("cp-bb", "B", "BG" + EIK)])
        view = await _issues(c)
        ids = {i["id"]: i for i in view["issues"]}
        assert set(ids) == {"dq-downtime-ln-1", "dq-site-doc-mv-1", "dq-invoice-allocation-i1",
                            "dq-cp-eik-" + EIK}
        assert view["counts"]["open"] == view["counts"]["unassigned"] == 4
        assert ids["dq-downtime-ln-1"]["overdue"] and ids["dq-downtime-ln-1"]["worker_name"] == "Worker Тест"
        assert ids["dq-site-doc-mv-1"]["project_name"] == "Обект P"
        from app.permissions.finance_read import is_money_key
        assert not [k for i in view["issues"] for k in i if is_money_key(k, list(i))]
        assert await op.dq_issues.count_documents({}) == 1                     # a read writes nothing

        iid = "dq-downtime-ln-1"
        url = "/api/dq/issues/%s/" % iid
        for body in ({}, {"reason": ""}, {"reason": "   "}):
            refused(await c.post(url + "ignore", json=body, headers=headers("owner", uuid.uuid4().hex)),
                    400, "REASON_REQUIRED")
        refused(await c.post(url + "ignore", json={"reason": "x"}, headers=headers("owner")),
                428, "IDEMPOTENCY_KEY_REQUIRED")
        refused(await c.post(url + "ignore", json={"reason": "x", "until": "2020-01-01"},
                             headers=headers("owner", "k0")), 422, "UNTIL_INVALID")
        refused(await c.post(url + "ignore", json={"reason": "x"}, headers=headers("tech", "k0t")),
                403, "DQ_OFFICE_ONLY")
        assert await op.dq_issues.count_documents({}) == 1

        ok(await c.post(url + "ignore", json={"reason": "платен по договорка"}, headers=headers("admin", "k1")))
        now = {i["id"]: i for i in (await _issues(c))["issues"]}[iid]
        assert now["status"] == "ignored" and now["ignored"]["by"] == "admin"
        assert now["ignored"]["reason"] == "платен по договорка" and now["ignored"]["permanent"]
        ev = await last_event(op, "dq.issue.ignored")
        assert ev["reason"] == "платен по договорка" and ev["entity_id"] == iid
        # the ignore did not touch the source record
        assert (await op.employee_daily_reports.find_one({"id": "ln-1"}))["approval_status"] == "APPROVED"
        ok(await c.post(url + "reopen", json={"reason": "грешка"}, headers=headers("owner", "k2")))
        assert {i["id"]: i for i in (await _issues(c))["issues"]}[iid]["status"] == "new"
    run(monkeypatch, backend, scenario)


async def _no_dq(c):
    """Who is refused by GET /dq/issues."""
    out = set()
    for uid in STAFF:
        r = await c.get("/api/dq/issues", headers=headers(uid))
        if r.status_code == 403:
            assert r.json()["detail"]["error_code"] == "DQ_NOT_ASSIGNED"
            out.add(uid)
        else:
            ok(r)
    return out


def test_dq_only_owner_and_admin_manage_and_the_accountant_sees_the_invoice_problems(monkeypatch, backend):
    """FLOW-033 §4 „отговорник“: an invoice without allocation names the accountant's role as
    responsible; the rest of the center is Owner / Admin."""
    async def scenario(c, op):
        await _downtime_line(op)
        await op.dq_issues.insert_one({
            "id": "dq-invoice-allocation-i1", "org_id": ORG, "type": "INVOICE_WITHOUT_ALLOCATION",
            "status": "open", "owner_role": "accountant", "entity_type": "invoice", "entity_id": "i1",
            "invoice_no": "7", "opened_at": "2026-12-10T08:00:00+00:00", "deadline_days": 3,
            "pending_lines": ["l1"]})
        for who in ("owner", "admin"):
            r = await _issues(c, who)
            assert len(r["issues"]) == 2 and r["can_manage"]
        acc = await _issues(c, "acc")
        assert [i["id"] for i in acc["issues"]] == ["dq-invoice-allocation-i1"] and not acc["can_manage"]
        assert await _no_dq(c) == {"sm", "tech", "worker", "driver"}
        url = "/api/dq/issues/dq-invoice-allocation-i1/"
        for path, body in (("assign", {"assigned_to": "tech"}), ("ignore", {"reason": "x"}),
                           ("reopen", {"reason": "x"})):
            refused(await c.post(url + path, json=body, headers=headers("acc", "a-" + path)),
                    403, "DQ_OFFICE_ONLY")
        refused(await c.get("/api/dq/assignees", headers=headers("acc")), 403, "DQ_OFFICE_ONLY")
        # a named person takes it over from the role
        ok(await c.post(url + "assign", json={"assigned_to": "tech"}, headers=headers("admin", "a-1")))
        assert [i["id"] for i in (await _issues(c, "tech"))["issues"]] == ["dq-invoice-allocation-i1"]
        assert (await _issues(c, "acc"))["issues"] == []
        refused(await c.post(url + "resolve", json={}, headers=headers("acc", "a-2")),
                404, "DQ_ISSUE_NOT_FOUND")
    run(monkeypatch, backend, scenario)


def test_dq_assign_resolve_and_the_assigned_person(monkeypatch, backend):
    async def scenario(c, op):
        await _downtime_line(op)
        url = "/api/dq/issues/dq-downtime-ln-1/"
        assert await _no_dq(c) == {"sm", "tech", "worker", "driver"}     # nobody has one yet
        # the accountant is responsible for the invoices without allocation: an empty page today
        assert (await _issues(c, "acc"))["issues"] == []
        refused(await c.post(url + "assign", json={"assigned_to": "b-owner"},
                             headers=headers("owner", "k0")), 422, "ASSIGNEE_INVALID")
        ok(await c.post(url + "assign", json={"assigned_to": "tech", "due_at": "2099-01-31"},
                        headers=headers("owner", "k1")))
        mine = await _issues(c, "tech")
        assert [i["status"] for i in mine["issues"]] == ["in_progress"] and not mine["can_manage"]
        assert mine["issues"][0]["due_at"] == "2099-01-31" and not mine["issues"][0]["overdue"]
        assert await op.notifications.count_documents({"user_id": "tech", "type": "dq_issue_assigned"}) == 1
        assert await _no_dq(c) == {"sm", "worker", "driver"}
        assert len((await _issues(c, "admin"))["issues"]) == 1

        # „Решено“ is refused while the record still has the problem
        refused(await c.post(url + "resolve", json={}, headers=headers("tech", "k2")),
                409, "DQ_SOURCE_STILL_OPEN")
        refused(await c.post(url + "resolve", json={}, headers=headers("sm", "k2s")),
                404, "DQ_ISSUE_NOT_FOUND")
        line = await op.employee_daily_reports.find_one({"id": "ln-1"}, {"_id": 0})
        from app.services.labor_downtime_service import fingerprint_of
        cls = {"id": "c1", "org_id": ORG, "line_id": "ln-1", "status": "active", "cost_type": "DOWNTIME",
               "reason": "няма ток", "fingerprint": fingerprint_of(line), "responsible_party": None}
        await op.labor_line_classifications.insert_one(dict(cls))
        only = (await _issues(c))["issues"]
        assert [i["why"] for i in only] == ["without_party"]          # a party is still missing
        await op.labor_line_classifications.update_one({"id": "c1"}, {"$set": {"responsible_party": "client"}})
        assert (await _issues(c))["issues"] == []
        ok(await c.post(url + "resolve", json={"note": "отбелязан"}, headers=headers("tech", "k3")))
        refused(await c.post(url + "resolve", json={}, headers=headers("tech", "k4")),
                409, "DQ_ALREADY_RESOLVED")
        # „Решено“: the person keeps their (now empty) page and their closed problem
        assert (await _issues(c, "tech"))["issues"] == []
        assert len((await _issues(c, "tech", include_closed=True))["issues"]) == 1
        closed = (await _issues(c, include_closed=True))["issues"]
        assert [(i["status"], i["confirmed"]) for i in closed] == [("resolved", True)]

        # the problem comes back (the line changed) → new, without the old decision
        await op.labor_line_classifications.delete_many({})
        await op.employee_daily_reports.update_one(
            {"id": "ln-1"}, {"$set": {"approved_at": "2026-12-15T08:00:00+00:00"}})
        again = (await _issues(c))["issues"][0]
        assert again["status"] == "new" and again["assigned_to"] is None
        ok(await c.post(url + "ignore", json={"reason": "втори път"}, headers=headers("owner", "k5")))
        doc = await op.dq_issues.find_one({"id": "dq-downtime-ln-1"})
        assert doc["assigned_to"] is None and doc["resolved_at"] is None and doc["status"] == "open"
        # another firm sees nothing and cannot act
        assert (await _issues(c, "b-owner"))["issues"] == []
        refused(await c.post(url + "ignore", json={"reason": "x"}, headers=headers("b-owner", "k6")),
                404, "DQ_ISSUE_NOT_FOUND")
    run(monkeypatch, backend, scenario)


def test_dq_ignore_keeps_the_invoice_source_status(monkeypatch, backend):
    """``status`` of an INVOICE_WITHOUT_ALLOCATION row belongs to invoice_allocation: an
    ignore must not make its sync open a second one or miss the resolve."""
    async def scenario(c, op):
        iid = "dq-invoice-allocation-i1"
        await op.dq_issues.insert_one({
            "id": iid, "org_id": ORG, "type": "INVOICE_WITHOUT_ALLOCATION", "title": "x",
            "entity_type": "invoice", "entity_id": "i1", "status": "open",
            "opened_at": "2026-12-10T00:00:00+00:00", "pending_lines": []})
        ok(await c.post("/api/dq/issues/%s/ignore" % iid, json={"reason": "временно", "until": "2099-01-01"},
                        headers=headers("admin", "k1")))
        doc = await op.dq_issues.find_one({"id": iid})
        assert doc["status"] == "open" and doc["dq_status"] == "ignored"
        from datetime import datetime, timezone
        from app.services.data_quality import live_issues, overlay
        from app.tenancy.data_access import TenantData
        live = (await live_issues(TenantData.for_resolved_org(op, ORG)))[iid]
        after = overlay(live, doc, datetime(2099, 1, 2, tzinfo=timezone.utc))
        assert after["status"] == "new" and after["ignore_expired"]
        assert overlay(live, doc, datetime(2099, 1, 1, 12, tzinfo=timezone.utc))["status"] == "ignored"
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 3. audit view
async def _event(op, action, actor="owner", org=ORG, **kw):
    from app.audit.envelope import build_event
    from app.audit.store import record_event
    kw.setdefault("source_flow", "FLOW-012")
    return await record_event(op, build_event(tenant_id=org, actor_type="human", actor_id=actor,
                                              action=action, retention_class="R1", **kw))


async def _audit(c, who, **params):
    return ok(await c.get("/api/audit/events", headers=headers(who), params=params))


def test_audit_masks_personal_data_for_everyone(monkeypatch, backend):
    async def scenario(c, op):
        await _event(op, "user.update", entity_type="user", entity_id="worker",
                     reason="ЕГН %s, тел. %s и +359 88 000 0000" % (FAKE_EGN, FAKE_PHONE),
                     structured_diff={"egn": {"before": None, "after": FAKE_EGN}, "iban": FAKE_IBAN,
                                      "contact": {"phone": FAKE_PHONE}, "note": "сметка " + FAKE_IBAN,
                                      "doc_id": "0b1c2d3e-0000-4000-8000-900102000012",
                                      "invoice_no": "0000000123", "date": "2026-12-20", "other_no": "0012345678"})
        page = await _audit(c, "owner", entity_type="user", entity_id="worker")
        text = str(page)
        for secret in (FAKE_EGN, FAKE_PHONE, FAKE_IBAN, "88 000 0000"):
            assert secret not in text, secret
        diff = page["items"][0]["diff"]
        # ids, numbers of documents and dates stay readable
        assert diff["doc_id"] == "0b1c2d3e-0000-4000-8000-900102000012"
        assert (diff["invoice_no"], diff["other_no"]) == ("0000000123", "0012345678") and diff["date"] == "2026-12-20"
        assert page["items"][0]["actor_name"] == "Owner Тест"
        # the stored event is untouched (append-only)
        from app.audit.store import verify_tenant_chain
        assert (await verify_tenant_chain(op, ORG))[0]
    run(monkeypatch, backend, scenario)


def test_audit_visibility_by_role_and_search_is_audited(monkeypatch, backend):
    async def scenario(c, op):
        await _event(op, "delivery_trip.accepted", "tech", entity_type="delivery", entity_id="t1",
                     scope_type="project", scope_id=P,
                     structured_diff={"text": "Прието, 120.50 € общо", "total_amount": 120.5, "qty": 3})
        await _event(op, "delivery_trip.accepted", entity_type="delivery", entity_id="t2",
                     scope_type="project", scope_id=P2)
        await _event(op, "finance.payment.create", entity_type="payment", entity_id="p1",
                     source_flow="FLOW-006", scope_type="project", scope_id=P)
        await _event(op, "pay_run.create", entity_type="pay_run", entity_id="r1", source_flow="FLOW-028")
        await _event(op, "attendance.voided", "worker", entity_type="attendance", entity_id="a1")
        await _event(op, "delivery_trip.accepted", "b-owner", org=ORG_B, entity_id="t9", entity_type="delivery")

        async def seen(who, **p):
            return {i["entity_id"] for i in (await _audit(c, who, **p))["items"]
                    if i["action"] != "audit.search"}
        assert await seen("owner") == {"t1", "t2", "p1", "r1", "a1"}
        assert await seen("admin") == {"t1", "t2", "p1", "a1"}                 # no pay events
        assert await seen("acc") == {"p1", "r1"}
        assert await seen("sm") == {"t1"}                                      # own project, no finance
        assert await seen("tech") == {"t1"}
        assert await seen("worker") == {"a1"} and await seen("driver") == set()
        assert await seen("b-owner") == {"t9"}

        sm = (await _audit(c, "sm"))["items"][0]
        assert sm["diff"]["qty"] == 3 and "120" not in str(sm)                 # no amount, key or text
        assert "120.5" in str((await _audit(c, "owner", entity_id="t1"))["items"][0])

        # FLOW-040 §12: the Owner's whole-firm search is itself an event; a history tab is not
        q = {"action": "audit.search", "tenant_id": ORG}
        n = await op.audit_events.count_documents(q)
        await _audit(c, "owner", action="pay_run")
        ev = await last_event(op, "audit.search")
        assert await op.audit_events.count_documents(q) == n + 1
        assert ev["structured_diff"]["filters"] == {"action": "pay_run"} and ev["actor_id"] == "owner"
        await _audit(c, "owner", entity_id="t1")
        await _audit(c, "owner", project_id=P)
        await _audit(c, "admin")
        assert await op.audit_events.count_documents(q) == n + 1

        assert await seen("sm", project_id=P) == {"t1"}
        refused(await c.get("/api/audit/events", headers=headers("sm"), params={"project_id": P2}),
                404, "PROJECT_NOT_FOUND")
        refused(await c.get("/api/audit/events", headers=headers("owner"), params={"date_from": "вчера"}),
                422, "DATE_INVALID")
        first = await _audit(c, "admin", limit=2)
        second = await _audit(c, "admin", limit=100, before=first["next_before"])
        both = [i["sequence"] for i in first["items"] + second["items"]]
        assert len(first["items"]) == 2 and both == sorted(set(both), reverse=True)
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 4. timeline, client, sales
async def _commercial(op):
    await op.offers.insert_one({"id": "of-1", "org_id": ORG, "project_id": P, "offer_no": "OFF-1",
                                "title": "Т", "status": "Accepted", "subtotal": 1000.0,
                                "accepted_at": "2026-12-01T10:00:00+00:00", "accepted_by": "owner"})
    await op.client_acts.insert_many([
        {"id": "act-1", "org_id": ORG, "project_id": P, "act_number": "ACT-0001", "status": "Accepted",
         "act_date": "2026-12-08", "accepted_at": "2026-12-08T15:00:00+00:00", "subtotal": 400.0,
         "total": 480.0, "lines": []},
        {"id": "act-2", "org_id": ORG, "project_id": P, "act_number": "ACT-0002", "status": "Draft",
         "act_date": "2026-12-09", "subtotal": 1.0, "total": 1.2, "lines": []}])
    await op.invoices.insert_many([
        {"id": "inv-1", "org_id": ORG, "project_id": P, "direction": "Issued", "invoice_no": "0000000001",
         "status": "Sent", "issue_date": "2026-12-08", "created_at": "2026-12-08T16:00:00+00:00",
         "subtotal": 400.0, "total": 480.0, "paid_amount": 200.0},
        {"id": "inv-d", "org_id": ORG, "project_id": P, "direction": "Issued", "invoice_no": "2",
         "status": "Draft", "issue_date": "2026-12-09", "subtotal": 9.0, "total": 9.0},
        {"id": "inv-s", "org_id": ORG, "project_id": P, "direction": "Received", "invoice_no": "S-1",
         "status": "Sent", "issue_date": "2026-12-03", "subtotal": 50.0, "total": 60.0}])
    await op.finance_payments.insert_many([
        {"id": "pay-1", "org_id": ORG, "direction": "Inflow", "amount": 200.0, "date": "2026-12-12",
         "created_at": "2026-12-12T09:00:00+00:00"},
        {"id": "pay-r", "org_id": ORG, "direction": "Inflow", "amount": 7.0, "date": "2026-12-11",
         "status": "reversed"}])
    await op.payment_allocations.insert_many([
        {"id": "al-1", "org_id": ORG, "payment_id": "pay-1", "invoice_id": "inv-1", "amount_allocated": 200.0},
        {"id": "al-r", "org_id": ORG, "payment_id": "pay-r", "invoice_id": "inv-1", "amount_allocated": 7.0}])


def test_timeline_act_payment_and_delivery_in_order(monkeypatch, backend):
    async def scenario(c, op):
        await _commercial(op)
        await op.deliveries.insert_one({
            "id": "trip-1", "org_id": ORG, "kind": "trip", "trip_number": "TR-0001",
            "stops": [{"project_id": P, "accepted_at": "2026-12-10T11:00:00+00:00", "accepted_by": "tech"},
                      {"project_id": P2, "accepted_at": "2026-12-10T12:00:00+00:00", "accepted_by": "tech"}],
            "lines": [{"project_id": P, "material_name": "Гипс", "unit": "бр", "qty_accepted": 5,
                       "acceptance_movement_id": "mv-trip"}]})
        await _site_receipt(op, "mv-trip", recorded_at="2026-12-10T11:00:00+00:00")     # covered by the trip
        await _site_receipt(op, "mv-2", recorded_at="2026-12-05T09:00:00+00:00")
        await _event(op, "project.paused", entity_type="project", entity_id=P, reason="няма достъп",
                     source_flow="FLOW-001", occurred_at="2026-12-13T08:00:00+00:00")

        url = "/api/projects/%s/timeline" % P
        view = ok(await c.get(url, headers=headers("owner")))
        kinds = [e["kind"] for e in view["events"]]
        assert kinds == ["offer.accepted", "invoice.received", "site.receipt", "act.accepted",
                         "invoice.issued", "delivery.accepted", "payment.in", "project.paused"]
        assert [e["at"] for e in view["events"]] == sorted(e["at"] for e in view["events"])
        pay = view["events"][6]
        assert pay["amount"] == {"value": 200.0, "currency": "EUR"} and pay["params"]["no"] == "0000000001"
        assert view["events"][5]["params"]["items"] == [{"name": "Гипс", "qty": 5, "unit": "бр"}]
        assert view["events"][5]["by_name"] == "Tech Тест"

        # no money for the technical people: neither the finance rows nor an amount
        tech = ok(await c.get(url, headers=headers("tech")))
        assert [e["kind"] for e in tech["events"]] == [
            "offer.accepted", "site.receipt", "act.accepted", "delivery.accepted", "project.paused"]
        assert not [e for e in tech["events"] if "amount" in e] and not tech["finance"]
        for who, prj in (("worker", P), ("driver", P), ("sm", P2)):
            refused(await c.get("/api/projects/%s/timeline" % prj, headers=headers(who)),
                    403, "PROJECT_ACCESS_DENIED")
        refused(await c.get(url, headers=headers("b-owner")), 404, "PROJECT_NOT_FOUND")
    run(monkeypatch, backend, scenario)


def test_client_profile_and_sales_overview(monkeypatch, backend):
    async def scenario(c, op):
        await _commercial(op)
        s = ok(await c.get("/api/clients/cl-1/summary", headers=headers("acc")))
        assert (s["totals"]["total_revenue"], s["totals"]["total_paid"],
                s["totals"]["total_outstanding"]) == (480.0, 200.0, 280.0)
        assert [i["id"] for i in s["invoices"]] == ["inv-1"]                  # no draft, no supplier invoice
        assert s["invoices"][0]["invoice_no"] == "0000000001"
        assert [o["id"] for o in s["offers"]] == ["of-1"] and len(s["acts"]) == 2
        # a firm of ``companies`` has a profile too
        co = ok(await c.get("/api/clients/co-1/summary", headers=headers("acc")))
        assert co["client"]["type"] == "company" and [p["id"] for p in co["projects"]] == [P2]
        # without the money right: the profile without sums
        sm = ok(await c.get("/api/clients/cl-1/summary", headers=headers("sm")))
        assert "totals" not in sm and "total" not in sm["invoices"][0] and len(sm["projects"]) == 1
        assert (await c.get("/api/clients/cl-1/summary", headers=headers("b-owner"))).status_code == 404

        o = ok(await c.get("/api/sales/overview", headers=headers("acc")))
        assert o["clients"] == [{
            "client_id": "cl-1", "client_name": "Клиент Тестов", "projects": 1, "offers_sent": 0,
            "offers_sent_net": 0.0, "offers_accepted": 1, "offers_accepted_net": 1000.0, "acts": 1,
            "acts_net": 400.0, "invoiced_gross": 480.0, "received_gross": 200.0, "due_gross": 280.0,
            "overdue_gross": 0.0}]
        assert (await c.get("/api/sales/overview", headers=headers("sm"))).status_code == 403
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════ 5. field proposal (BOT5-11)
def test_the_register_of_the_clients_is_closed_to_the_field(monkeypatch, backend):
    """BOT4-13 (Р184, FLOW-010 §3.2): the owner of the object and his phone."""
    async def scenario(c, op):
        await op.users.insert_many([
            {"id": u, "org_id": ORG, "role": r, "is_active": True, "email": u + "@wp15.example"}
            for u, r in (("viewer", "Viewer"), ("ware", "Warehousekeeper"))])
        monkeypatch.setitem(STAFF, "viewer", "Viewer")
        monkeypatch.setitem(STAFF, "ware", "Warehousekeeper")
        await op.clients.update_one({"id": "cl-1"}, {"$set": {
            "phone": FAKE_PHONE, "phone_normalized": FAKE_PHONE, "is_active": True}})
        await op.companies.update_one({"id": "co-1"}, {"$set": {"phone": FAKE_PHONE}})
        paths = ("/projects/%s/client-info" % P2, "/clients/search/unified", "/clients", "/clients/cl-1",
                 "/clients/by-phone/" + FAKE_PHONE, "/clients/cl-1/summary", "/clients/cl-1/projects")
        for path in paths:
            for who in ("worker", "driver", "viewer", "ware"):
                r = await c.get("/api" + path, headers=headers(who))
                assert r.status_code == 403 and FAKE_PHONE not in r.text, (who, path, r.text)
            for who in ("owner", "admin", "acc", "sm", "tech"):
                ok(await c.get("/api" + path, headers=headers(who)))
        assert ok(await c.get("/api" + paths[0], headers=headers("tech")))["client"]["phone"] == FAKE_PHONE
    run(monkeypatch, backend, scenario)


def test_field_channel_is_a_proposal_only():
    from app.master_data import pending
    from app.master_data.models import MasterDataInvalid
    doc = pending.build_pending(tenant_id=ORG, entity_type="item", raw_value="Лепило Х",
                                source_channel=pending.SOURCE_FIELD, created_by="tech")
    assert doc["status"] == "pending" and doc["resolved_entity_id"] is None
    with pytest.raises(MasterDataInvalid):
        pending.build_pending(tenant_id=ORG, entity_type="item", raw_value="x",
                              source_channel="manual", created_by="tech")
