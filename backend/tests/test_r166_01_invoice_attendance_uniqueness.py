"""
Р166 (Крум, 06.12.2026) — two backend rules found while importing the pt.123.bg data.

1. Invoice numbers (Р53(1); INV-CN-01 Допълнение C): an incoming invoice is a duplicate only
   for the SAME supplier (ЕИК) + number — different suppliers may share a number; our
   outgoing series is separate. Keys: incoming (org, supplier, invoice_no), outgoing
   (org, direction, invoice_no). Before: one unique index (org_id, invoice_no) and a create
   check on the number alone (400). Now: the same rule on create and edit → 409; partial
   unique indexes per direction; the old index is dropped only when both new ones exist,
   by its exact name and keys; idempotent.
2. Attendance (FLOW-013 „Един човек на няколко обекта“, test „човек на два обекта → коректен
   сбор на часовете“): one entry per worker, OBJECT and day; 4 h + 4 h are two entries and the
   day's hours are summed, with the existing overtime alarm on the total. Before: a unique
   index (org_id, date, user_id) refused the second object's entry. Every reader changed by
   this package is covered here.

Runs on mongomock and, with ``W0_03_REAL_MONGO_URL`` naming a disposable LOCAL MongoDB
(replica set), on it as well (databases ``pay01_*`` / ``r166_*``, dropped afterwards).

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27017/?directConnection=true' \\
        PYTHONPATH=. pytest tests/test_r166_01_invoice_attendance_uniqueness.py -q \\
        --noconftest -p no:cacheprovider
"""
import asyncio
import sys
import uuid
from datetime import datetime, timezone

import pytest
from pymongo.errors import DuplicateKeyError, OperationFailure

import tests.test_pay_01_payment_reversal as h
from tests.test_pay_01_payment_reversal import ORG_A, ORG_B, backend, hdr  # noqa: F401 (fixture)

EIK_1, EIK_2 = "111111111", "222222222"
NO = "0000004711"
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ═══════════════════════════════════════════════════════════════════════ harness
def run(monkeypatch, backend, scenario, mode="off"):
    import httpx

    async def go():
        async with h._Dbs(backend) as (op, sysdb):
            await h._bootstrap_indexes(op)
            await h._seed(op, sysdb)
            app = h._app(monkeypatch, op, sysdb, mode)
            from app.routes import attendance, daily_reports, hr, technician
            for name, mod in list(sys.modules.items()):
                if name.startswith("app.") and getattr(mod, "db", None) not in (None, op):
                    monkeypatch.setattr(mod, "db", op)
            for r in (attendance, daily_reports, hr, technician):
                app.include_router(r.router, prefix="/api")
            from app.services.attendance_uniqueness import ensure_attendance_indexes
            from app.services.invoice_number_uniqueness import ensure_invoice_number_indexes
            from app.services.offline_sync import ensure_sync_indexes
            await ensure_invoice_number_indexes(op, op.name)
            await ensure_attendance_indexes(op, op.name)
            await ensure_sync_indexes(op, op.name)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://r166") as c:
                return await scenario(c, op)
    return asyncio.run(go())


def run_db(backend, scenario):
    """A bare database (no app) for the index migration cases."""
    async def go():
        async with h._Dbs(backend) as (op, _sysdb):
            return await scenario(op)
    return asyncio.run(go())


async def create(c, no=NO, direction="Received", eik=EIK_1, name="Доставчик 1", who="acct-a"):
    body = {"direction": direction, "kind": "Invoice", "invoice_no": no,
            "counterparty_name": name, "issue_date": TODAY, "due_date": "2099-12-31",
            "currency": "EUR", "vat_percent": 20,
            "lines": [{"description": "Лепило", "unit": "бр", "qty": 1, "unit_price": 10}]}
    if eik is not None:
        body["counterparty_eik"] = eik
    return await c.post("/api/finance/invoices", headers=hdr(who), json=body)


async def edit(c, inv_id, who="acct-a", **fields):
    return await c.put("/api/finance/invoices/" + inv_id, headers=hdr(who), json=fields)


async def count(op, **flt):
    return await op.invoices.count_documents({"org_id": ORG_A, **flt})


# ═════════════════════════════════════════════════════════ 1. invoice numbers — create
def test_inv_01_two_suppliers_same_number_both_accepted(monkeypatch, backend):
    async def scenario(c, op):
        r1 = await create(c, eik=EIK_1, name="Доставчик 1")
        r2 = await create(c, eik=EIK_2, name="Доставчик 2")
        assert (r1.status_code, r2.status_code) == (201, 201), (r1.text, r2.text)
        assert await count(op, invoice_no=NO, direction="Received") == 2
    run(monkeypatch, backend, scenario)


def test_inv_02_same_supplier_same_number_409(monkeypatch, backend):
    async def scenario(c, op):
        assert (await create(c)).status_code == 201
        r = await create(c, name="Друго име, същия ЕИК")
        assert r.status_code == 409, r.text
        assert NO in r.json()["detail"]
        # the ЕИК is compared without surrounding spaces (stored stripped)
        r = await create(c, eik=" %s " % EIK_1)
        assert r.status_code == 409, r.text
        assert await count(op, invoice_no=NO) == 1
    run(monkeypatch, backend, scenario)


def test_inv_03_outgoing_and_incoming_same_number_both_accepted(monkeypatch, backend):
    async def scenario(c, op):
        r1 = await create(c, direction="Issued", eik=None, name="Клиент")
        r2 = await create(c, direction="Received")
        r3 = await create(c, no="INV-77", direction="Received")
        r4 = await create(c, no="INV-77", direction="Issued", eik=None, name="Клиент")
        assert [r.status_code for r in (r1, r2, r3, r4)] == [201] * 4, [r.text for r in (r1, r2, r3, r4)]
    run(monkeypatch, backend, scenario)


def test_inv_04_two_outgoing_same_number_409(monkeypatch, backend):
    async def scenario(c, op):
        assert (await create(c, direction="Issued", eik=None, name="Клиент 1")).status_code == 201
        r = await create(c, direction="Issued", eik=None, name="Клиент 2")
        assert r.status_code == 409, r.text
        # a seeded outgoing number (inv-a1) is taken as well — whatever the client
        r = await create(c, no="inv-a1", direction="Issued", eik=EIK_2, name="Клиент 3")
        assert r.status_code == 409, r.text
        assert await count(op, invoice_no=NO, direction="Issued") == 1
    run(monkeypatch, backend, scenario)


def test_inv_05_supplier_without_eik_legacy_falls_back_to_name(monkeypatch, backend):
    """Р55 makes the ЕИК mandatory; rows without it (legacy) are told apart by the name."""
    async def scenario(c, op):
        assert (await create(c, eik=None, name="Склад Иванов")).status_code == 201
        assert (await create(c, eik=None, name="  склад   ИВАНОВ ")).status_code == 409
        assert (await create(c, eik=None, name="Склад Петров")).status_code == 201
        # a supplier WITH an ЕИК is never "the same" as one without (and no shared record)
        assert (await create(c, eik=EIK_1, name="Склад Иванов")).status_code == 201
    run(monkeypatch, backend, scenario)


def test_inv_06_other_tenant_same_supplier_same_number(monkeypatch, backend):
    async def scenario(c, op):
        assert (await create(c)).status_code == 201
        r = await create(c, who="admin-b")
        assert r.status_code == 201, r.text
    run(monkeypatch, backend, scenario)


# ═══════════════════════════════════════════════════════════ 1. invoice numbers — edit
def test_inv_07_edit_follows_the_same_rule(monkeypatch, backend):
    async def scenario(c, op):
        a = (await create(c, eik=EIK_1, name="Доставчик 1")).json()["id"]
        b = (await create(c, no="B-1", eik=EIK_2, name="Доставчик 2")).json()["id"]
        b2 = (await create(c, no="B-2", eik=EIK_2, name="Доставчик 2")).json()["id"]
        # different supplier → may take the same number
        r = await edit(c, b, invoice_no=NO)
        assert r.status_code == 200, r.text
        # same supplier → 409, nothing changed
        r = await edit(c, b2, invoice_no=NO)
        assert r.status_code == 409, r.text
        assert (await op.invoices.find_one({"id": b2}))["invoice_no"] == "B-2"
        # changing the SUPPLIER onto an existing (supplier, number) pair → 409
        r = await edit(c, a, counterparty_eik=EIK_2)
        assert r.status_code == 409, r.text
        assert (await op.invoices.find_one({"id": a}))["counterparty_eik"] == EIK_1
        # an unrelated edit of an invoice is never refused
        assert (await edit(c, a, notes="бележка")).status_code == 200
        # outgoing: onto an outgoing number → 409; onto a number only incoming use → 200
        o1 = (await create(c, no="O-1", direction="Issued", eik=None, name="Клиент")).json()["id"]
        o2 = (await create(c, no="O-2", direction="Issued", eik=None, name="Клиент")).json()["id"]
        r = await edit(c, o2, invoice_no="O-1")
        assert r.status_code == 409, r.text
        r = await edit(c, o1, invoice_no=NO)
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, scenario)


# ═════════════════════════════════════════════════════════ 1. invoice numbers — indexes
def test_inv_08_indexes_refuse_a_direct_duplicate(monkeypatch, backend):
    """The database backstop (a concurrent create): same supplier + number and two outgoing
    numbers are refused by the index; different suppliers / directions are not."""
    async def scenario(c, op):
        base = {"org_id": ORG_A, "status": "Draft"}
        await op.invoices.insert_one({**base, "id": "x1", "direction": "Received",
                                      "invoice_no": "D-1", "counterparty_eik": EIK_1})
        await op.invoices.insert_one({**base, "id": "x2", "direction": "Received",
                                      "invoice_no": "D-1", "counterparty_eik": EIK_2})
        await op.invoices.insert_one({**base, "id": "x3", "direction": "Issued", "invoice_no": "D-1"})
        with pytest.raises(DuplicateKeyError):
            await op.invoices.insert_one({**base, "id": "x4", "direction": "Received",
                                          "invoice_no": "D-1", "counterparty_eik": EIK_1})
        with pytest.raises(DuplicateKeyError):
            await op.invoices.insert_one({**base, "id": "x5", "direction": "Issued", "invoice_no": "D-1"})
        info = await op.invoices.index_information()
        assert "r166_outgoing_invoice_no" in info and "r166_incoming_supplier_invoice_no" in info
        assert "org_id_1_invoice_no_1" not in info
    run(monkeypatch, backend, scenario)


def test_inv_09_migration_drops_the_old_index_once_and_is_idempotent(backend):
    from app.services.invoice_number_uniqueness import ensure_invoice_number_indexes

    async def scenario(op):
        await op.invoices.create_index([("org_id", 1), ("invoice_no", 1)], unique=True, sparse=True)
        # data that obeys the old, stricter rule
        await op.invoices.insert_many([
            {"id": "i1", "org_id": ORG_A, "direction": "Issued", "invoice_no": "1"},
            {"id": "i2", "org_id": ORG_A, "direction": "Received", "invoice_no": "2",
             "counterparty_eik": EIK_1},
            {"id": "i3", "org_id": ORG_A, "direction": "Received", "invoice_no": "3"},
            {"id": "i4", "org_id": ORG_A, "direction": "Issued"},              # draft, no number
        ])
        first = await ensure_invoice_number_indexes(op, "t")
        assert first["failed"] == [] and first["legacy_dropped"] is True
        info = await op.invoices.index_information()
        assert "org_id_1_invoice_no_1" not in info
        second = await ensure_invoice_number_indexes(op, "t")
        assert second["failed"] == [] and second["legacy_dropped"] is False
        assert await op.invoices.count_documents({}) == 4                 # no data touched
    run_db(backend, scenario)


def test_inv_10_old_index_kept_when_a_new_one_cannot_be_built(backend):
    from app.services import invoice_number_uniqueness as m

    class _Refusing:
        """``invoices`` whose create_index refuses the incoming index (e.g. legacy data)."""
        def __init__(self, coll):
            self._c = coll

        async def create_index(self, keys, **opts):
            if opts.get("name") == "r166_incoming_supplier_invoice_no":
                raise OperationFailure("E11000 duplicate key error", code=11000)
            return await self._c.create_index(keys, **opts)

        def __getattr__(self, item):
            return getattr(self._c, item)

    async def scenario(op):
        await op.invoices.create_index([("org_id", 1), ("invoice_no", 1)], unique=True, sparse=True)
        class _Db:
            invoices = _Refusing(op.invoices)
        rep = await m.ensure_invoice_number_indexes(_Db(), "t")
        assert rep["failed"] == ["r166_incoming_supplier_invoice_no"]
        assert rep["legacy_dropped"] is False
        assert "org_id_1_invoice_no_1" in await op.invoices.index_information()
    run_db(backend, scenario)


def test_inv_11_only_the_exact_old_index_is_dropped(backend):
    from app.services.invoice_number_uniqueness import ensure_invoice_number_indexes

    async def scenario(op):
        # the old NAME on other keys is not the old index → kept
        await op.invoices.create_index([("org_id", 1), ("supplier_ref", 1)],
                                       name="org_id_1_invoice_no_1", unique=True)
        rep = await ensure_invoice_number_indexes(op, "t")
        assert rep["failed"] == [] and rep["legacy_dropped"] is False
        assert "org_id_1_invoice_no_1" in await op.invoices.index_information()
    run_db(backend, scenario)


def test_inv_12_installation_covers_every_tenant_database(backend):
    from app.services.invoice_number_uniqueness import ensure_invoice_number_indexes_for_installation

    async def go():
        async with h._Dbs(backend) as (op, other):             # both dropped afterwards
            await other.tenant_registry.insert_one({"id": "T2", "database_name": other.name})
            await other.invoices.create_index([("org_id", 1), ("invoice_no", 1)], unique=True)
            reps = await ensure_invoice_number_indexes_for_installation(op, other)
            assert [r["database"] for r in reps] == [op.name, other.name]
            assert all(r["failed"] == [] for r in reps)
            info = await other.invoices.index_information()
            assert "r166_incoming_supplier_invoice_no" in info and "org_id_1_invoice_no_1" not in info
    asyncio.run(go())


# ═════════════════════════════════════════════════════════════════════ 2. attendance
def att(uid, project, status="Present", marked_at="08:00", date=TODAY, key=True):
    from app.routes.attendance import attendance_day_key
    doc = {"id": "att-%s-%s-%s" % (uid, project, uuid.uuid4().hex[:6]), "org_id": ORG_A,
           "date": date, "project_id": project, "user_id": uid, "status": status, "note": "",
           "marked_at": date + "T" + marked_at + ":00+00:00", "marked_by_user_id": "admin-a",
           "source": "Web"}
    if key:
        doc["attendance_day_key"] = attendance_day_key(ORG_A, uid, project, date)
    return doc


def report(uid, project, hours, date=TODAY):
    return {"id": "rep-" + uuid.uuid4().hex[:8], "org_id": ORG_A, "worker_id": uid, "date": date,
            "project_id": project, "hours": hours, "status": "SUBMITTED",
            "approval_status": "SUBMITTED", "payroll_status": "none"}


async def mark(c, uid, project, who="admin-a", status="Present"):
    return await c.post("/api/attendance/mark-for-user", headers=hdr(who), json={
        "user_id": uid, "project_id": project, "status": status, "note": "", "source": "Web"})


def test_att_01_two_objects_same_day_accepted_and_day_total(monkeypatch, backend):
    async def scenario(c, op):
        r1 = await mark(c, "tech-a", "prj-1")
        r2 = await mark(c, "tech-a", "prj-a")
        assert (r1.status_code, r2.status_code) == (201, 201), (r1.text, r2.text)
        assert await op.attendance_entries.count_documents({"user_id": "tech-a", "date": TODAY}) == 2
        await op.employee_daily_reports.insert_many([report("tech-a", "prj-1", 4),
                                                     report("tech-a", "prj-a", 4)])
        me = (await c.get("/api/attendance/my-today", headers=hdr("tech-a"))).json()
        assert len(me["entries"]) == 2
        assert {e["project_id"] for e in me["entries"]} == {"prj-1", "prj-a"}
        assert me["day_total_hours"] == 8 and me["day_hours_level"] == "ok"
        assert me["day_projects_count"] == 2
        chk = (await c.get("/api/daily-reports/hours-check", headers=hdr("admin-a"),
                           params={"employee_id": "tech-a", "date": TODAY})).json()
        assert chk["total_hours"] == 8 and chk["level"] == "ok" and chk["projects_count"] == 2
    run(monkeypatch, backend, scenario)


def test_att_02_overtime_alarm_on_the_day_total(monkeypatch, backend):
    """5 h + 5 h on two objects: each object alone is no overtime, the day is (> 8 h)."""
    async def scenario(c, op):
        await op.attendance_entries.insert_many([att("tech-a", "prj-1"), att("tech-a", "prj-a")])
        await op.employee_daily_reports.insert_many([report("tech-a", "prj-1", 5),
                                                     report("tech-a", "prj-a", 5)])
        me = (await c.get("/api/attendance/my-today", headers=hdr("tech-a"))).json()
        assert me["day_total_hours"] == 10 and me["day_hours_level"] == "warning"
        assert any("10.0 часа" in w for w in me["day_hours_warnings"])
        site = (await c.get("/api/attendance/site-today", headers=hdr("admin-a"),
                            params={"project_id": "prj-1"})).json()
        row = next(u for u in site["users"] if u["user_id"] == "tech-a")
        assert row["day_total_hours"] == 10 and row["day_hours_level"] == "warning"
    run(monkeypatch, backend, scenario)


def test_att_03_same_object_twice_same_day_rejected(monkeypatch, backend):
    async def scenario(c, op):
        assert (await mark(c, "tech-a", "prj-1")).status_code == 201
        r = await mark(c, "tech-a", "prj-1")
        assert r.status_code == 400, r.text
        assert await op.attendance_entries.count_documents({"user_id": "tech-a"}) == 1
        # the database refuses it too (a concurrent second mark)
        with pytest.raises(DuplicateKeyError):
            await op.attendance_entries.insert_one(att("tech-a", "prj-1"))
        info = await op.attendance_entries.index_information()
        assert "r166_attendance_worker_object_day" in info
        assert "org_id_1_date_1_user_id_1" not in info
    run(monkeypatch, backend, scenario)


def test_att_04_voided_entry_does_not_block_marking_again(monkeypatch, backend):
    """FG-650: a void clears the day key — the new index (partial on it) lets the worker be
    marked again on that object (the old (org, date, user) index refused it)."""
    async def scenario(c, op):
        voided = att("tech-a", "prj-1", key=False)
        voided.update({"status": "voided", "voided_status": "Present"})
        await op.attendance_entries.insert_one(voided)
        r = await mark(c, "tech-a", "prj-1")
        assert r.status_code == 201, r.text
    run(monkeypatch, backend, scenario)


def test_att_05_index_migration(backend):
    from app.services.attendance_uniqueness import ensure_attendance_indexes

    async def scenario(op):
        await op.attendance_entries.create_index([("org_id", 1), ("date", 1), ("user_id", 1)],
                                                 unique=True)
        await op.attendance_entries.insert_many([att("tech-a", "prj-1"), att("tech-b", "prj-1"),
                                                 att("tech-c", None, key=False)])
        # the bug: the old index refuses the worker's second OBJECT of the day
        with pytest.raises(DuplicateKeyError):
            await op.attendance_entries.insert_one(att("tech-a", "prj-a"))
        rep = await ensure_attendance_indexes(op, "t")
        assert rep == {"database": "t", "created": ["r166_attendance_worker_object_day"],
                       "failed": [], "legacy_dropped": True}
        rep = await ensure_attendance_indexes(op, "t")
        assert rep["failed"] == [] and rep["legacy_dropped"] is False
        await op.attendance_entries.insert_one(att("tech-a", "prj-a"))     # second object
        with pytest.raises(DuplicateKeyError):
            await op.attendance_entries.insert_one(att("tech-a", "prj-1"))
        assert await op.attendance_entries.count_documents({}) == 4
    run_db(backend, scenario)


def test_att_06_site_today_per_object(monkeypatch, backend):
    """Marked on prj-1 only, reported on prj-a: on the prj-a list the worker is NOT marked
    (the mark button stays); every entry of the day is listed; for all objects — marked."""
    async def scenario(c, op):
        await op.attendance_entries.insert_one(att("tech-a", "prj-1"))
        await op.employee_daily_reports.insert_one(report("tech-a", "prj-a", 3))
        site = (await c.get("/api/attendance/site-today", headers=hdr("admin-a"),
                            params={"project_id": "prj-a"})).json()
        row = next(u for u in site["users"] if u["user_id"] == "tech-a")
        assert row["marked"] is False and row["attendance"] is None
        assert [e["project_id"] for e in row["attendance_entries"]] == ["prj-1"]
        assert row["day_total_hours"] == 3
        # marking him on prj-a now works and the list shows THIS object's entry
        assert (await mark(c, "tech-a", "prj-a", status="Late")).status_code == 201
        site = (await c.get("/api/attendance/site-today", headers=hdr("admin-a"),
                            params={"project_id": "prj-a"})).json()
        row = next(u for u in site["users"] if u["user_id"] == "tech-a")
        assert row["marked"] is True and row["attendance"]["project_id"] == "prj-a"
        assert row["attendance"]["status"] == "Late"
        assert len(row["attendance_entries"]) == 2
        every = (await c.get("/api/attendance/site-today", headers=hdr("admin-a"))).json()
        row = next(u for u in every["users"] if u["user_id"] == "tech-a")
        assert row["marked"] is True and row["attendance"]["project_id"] == "prj-1"
    run(monkeypatch, backend, scenario)


def test_att_07_unclear_status_any_object_clears(monkeypatch, backend):
    async def scenario(c, op):
        # Present on one object, Absent on another (Absent written last)
        await op.attendance_entries.insert_many([att("tech-a", "prj-1", "Present", "08:00"),
                                                 att("tech-a", "prj-a", "Absent", "09:00")])
        r = (await c.get("/api/attendance/unclear-status", headers=hdr("admin-a"))).json()
        assert "tech-a" not in [u["user_id"] for u in r["unclear"]]
    run(monkeypatch, backend, scenario)


def test_att_08_hours_check_absence_on_any_object(monkeypatch, backend):
    async def scenario(c, op):
        await op.attendance_entries.insert_many([att("tech-a", "prj-1", "Present", "08:00"),
                                                 att("tech-a", "prj-a", "SickLeave", "09:00")])
        chk = (await c.get("/api/daily-reports/hours-check", headers=hdr("admin-a"),
                           params={"employee_id": "tech-a", "date": TODAY})).json()
        assert chk["absence_conflict"] is True and chk["absence_status"] == "SickLeave"
    run(monkeypatch, backend, scenario)


def test_att_09_work_report_draft_links_this_objects_presence(monkeypatch, backend):
    async def scenario(c, op):
        a1, a2 = att("tech-a", "prj-1", marked_at="08:00"), att("tech-a", "prj-a", marked_at="12:00")
        await op.attendance_entries.insert_many([a1, a2])
        r = await c.post("/api/work-reports/draft", headers=hdr("tech-a"),
                         json={"project_id": "prj-a", "date": TODAY})
        assert r.status_code == 201, r.text
        assert r.json()["attendance_entry_id"] == a2["id"]
    run(monkeypatch, backend, scenario)


def test_att_10_employee_calendar_keeps_both_objects(monkeypatch, backend):
    """A month with more than 31 entries is read whole; a day keeps both objects."""
    async def scenario(c, op):
        month = TODAY[:7]
        rows = []
        for day in range(1, 29):
            d = "%s-%02d" % (month, day)
            rows += [att("tech-a", "prj-1", "Absent", "08:00", date=d),
                     att("tech-a", "prj-a", "Present", "12:00", date=d)]
        await op.attendance_entries.insert_many(rows)                    # 56 > 31
        cal = (await c.get("/api/employees/tech-a/calendar", headers=hdr("admin-a"),
                           params={"month": month})).json()
        days = [d for d in cal["days"] if d.get("attendance_entries")]
        assert len(days) == 28
        first = days[0]
        assert {e["project_id"] for e in first["attendance_entries"]} == {"prj-1", "prj-a"}
        assert first["attendance"]["status"] == "Present"
        assert first["attendance"]["project_code"] == "prj-1, prj-a"
        assert cal["total_present"] == 28
    run(monkeypatch, backend, scenario)


def test_att_11_employee_dashboard_reads_every_entry(monkeypatch, backend):
    """Last 30 days, three objects a day: 75 entries — the old read stopped at 60."""
    async def scenario(c, op):
        from datetime import timedelta
        start = datetime.now(timezone.utc)
        rows = [att("tech-a", p, date=(start - timedelta(days=n)).strftime("%Y-%m-%d"))
                for n in range(25) for p in ("prj-1", "prj-a", "prj-1x")]
        await op.attendance_entries.insert_many(rows)
        r = await c.get("/api/employees/tech-a/dashboard", headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        got = r.json().get("attendance", [])
        assert len(got) == 75
        assert {a["project_id"] for a in got if a.get("date") == TODAY} == {"prj-1", "prj-a", "prj-1x"}
    run(monkeypatch, backend, scenario)


def test_att_12_technician_roster_shows_this_objects_status(monkeypatch, backend):
    async def scenario(c, op):
        await op.site_daily_rosters.insert_one({
            "id": "ros-1", "org_id": ORG_A, "project_id": "prj-a", "date": TODAY,
            "workers": [{"worker_id": "tech-a", "worker_name": "tech-a"}]})
        await op.attendance_entries.insert_many([att("tech-a", "prj-a", "Present", "08:00"),
                                                 att("tech-a", "prj-1", "Absent", "09:00")])
        r = await c.get("/api/technician/site/prj-a/roster", headers=hdr("admin-a"),
                        params={"date": TODAY})
        assert r.status_code == 200, r.text
        assert r.json()["workers"][0]["status"] == "Present"
        r = await c.get("/api/technician/site/prj-a/roster/enriched", headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        w = next(x for x in r.json()["workers"] if x["worker_id"] == "tech-a")
        assert w["status"] == "Present", w
    run(monkeypatch, backend, scenario)
