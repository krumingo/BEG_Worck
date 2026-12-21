"""RC90 fix-07 · BOT4-17 (FLOW-004 → FLOW-006): the invoice made from an accepted act.

  * its lines, VAT rate and discount do not change while it is tied to the act (409, clear
    text, nothing written) — from the finance screen and from ``/invoice-lines``;
  * the same rows sent again, and every other field of the draft, are accepted;
  * cancelled invoice / deleted draft → the act is „не е фактуриран“ again: it can be invoiced
    once more, or reversed.

The whole chain offer → act → confirm → invoice runs over HTTP. ``client_acts`` and the
AuditEvent chain need MongoDB transactions, which mongomock has not: here the body runs
without a session (one request at a time). With ``W0_03_REAL_MONGO_URL`` the same scenarios
also run on a real replica set.
"""
import pytest

from tests.rc90_bot4_support import (ORG_A, accepted_act, code_of, events, hdr, invoice_of, ok, run,
                                     real)

BACKENDS = ["mock", pytest.param("real", marks=real)]
SAME = [{"description": "Шпакловка", "unit": "m2", "qty": 40, "unit_price": 10},
        {"description": "Боядисване", "unit": "m2", "qty": 20, "unit_price": 5}]


def go(monkeypatch, scenario, backend):
    if backend == "mock":
        from app.services import client_acts

        async def no_session(_db, body):
            return await body(None)

        async def no_collections(_db):
            return None
        # mongomock answers None when the update itself makes the filter stop matching
        # (status Draft → Accepted); MongoDB answers the updated document
        import mongomock.collection as mm
        plain = mm.Collection.find_one_and_update

        def after(self, flt, update, projection=None, sort=None, upsert=False,
                  return_document=False, **kw):
            old = self.find_one(flt)
            if old is None or not return_document:
                return plain(self, flt, update, projection=projection, sort=sort, upsert=upsert,
                             return_document=return_document, **kw)
            self.update_one({"_id": old["_id"]}, update)
            return self.find_one({"_id": old["_id"]}, projection)
        monkeypatch.setattr(mm.Collection, "find_one_and_update", after)
        monkeypatch.setattr(client_acts, "run_in_transaction", no_session)
        monkeypatch.setattr(client_acts, "ensure_collections", no_collections)

    async def sc(c, op):
        from app.routes import invoice_lines
        monkeypatch.setattr(invoice_lines, "db", op)
        c._transport.app.include_router(invoice_lines.router, prefix="/api")
        return await scenario(c, op)
    run(monkeypatch, sc, backend=backend)


async def act_invoice(c):
    act = await accepted_act(c, 40)
    return act, ok(await invoice_of(c, act), 201)


async def stored(op, inv):
    return await op.invoices.find_one({"id": inv["id"]}, {"_id": 0, "edit_seq": 0, "updated_at": 0})


async def put_lines(c, inv, lines, **kw):
    return await c.put(f"/api/finance/invoices/{inv['id']}/lines", headers=hdr("acct-a"),
                       json={"lines": lines, **kw})


async def put(c, inv, **body):
    return await c.put(f"/api/finance/invoices/{inv['id']}", headers=hdr("acct-a"), json=body)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("status", ["Draft", "Sent"])
def test_01_lines_and_sums_of_the_act_invoice_are_locked(monkeypatch, backend, status):
    async def sc(c, op):
        act, inv = await act_invoice(c)
        if status == "Sent":
            ok(await c.post(f"/api/finance/invoices/{inv['id']}/send", headers=hdr("acct-a")))
        before = await stored(op, inv)
        tries = [
            put_lines(c, inv, [{"description": "друго", "unit": "бр", "qty": 1, "unit_price": 1}]),
            put_lines(c, inv, [{**SAME[0], "unit_price": 9.99}, SAME[1]]),
            put_lines(c, inv, SAME[:1]),
            put_lines(c, inv, SAME, discount_percent=10),
            put_lines(c, inv, [{**SAME[0], "discount_amount": 5}, SAME[1]]),
            put(c, inv, vat_percent=9),
        ]
        if status == "Draft":                # an official invoice takes no invoice_lines anyway
            row = {"invoice_id": inv["id"], "line_no": 1, "description": "x", "qty": 1, "unit_price": 1}
            tries += [c.post("/api/invoice-lines", headers=hdr("acct-a"), json=row),
                      c.post("/api/invoice-lines/bulk", headers=hdr("acct-a"), json={"lines": [row]})]
        for t in tries:
            r = await t
            assert r.status_code == 409 and code_of(r) == "INVOICE_FROM_ACT_LOCKED", r.text
            assert str(act["act_number"]) in r.json()["detail"]["message"]
        assert await stored(op, inv) == before
        assert await op.invoice_lines.count_documents({"invoice_id": inv["id"]}) == 0
    go(monkeypatch, sc, backend)


@pytest.mark.parametrize("backend", BACKENDS)
def test_02_the_other_fields_and_an_unchanged_save_pass(monkeypatch, backend):
    async def sc(c, op):
        _act, inv = await act_invoice(c)
        before = await stored(op, inv)
        assert ok(await put_lines(c, inv, SAME))["lines"] == before["lines"]
        got = ok(await put(c, inv, notes="по договор 5", due_date="2027-02-28", invoice_no="ACT-77",
                           counterparty_mol="Измислен", vat_percent=20))
        assert (got["notes"], got["due_date"], got["invoice_no"]) == ("по договор 5", "2027-02-28", "ACT-77")
        for f in ("lines", "subtotal", "vat_amount", "total", "remaining_amount", "vat_percent", "act_id"):
            assert got[f] == before[f], f
    go(monkeypatch, sc, backend)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("how", ["cancelled", "deleted"])
def test_03_a_cancelled_or_deleted_draft_frees_the_act(monkeypatch, backend, how):
    async def sc(c, op):
        act, inv = await act_invoice(c)
        url = f"/api/finance/invoices/{inv['id']}"
        ok(await (c.post(url + "/cancel", headers=hdr("acct-a")) if how == "cancelled"
                  else c.delete(url, headers=hdr("acct-a"))))
        row = await op.client_acts.find_one({"id": act["id"]}, {"_id": 0})
        assert row["status"] == "Accepted" and row["invoice_id"] is None and row["invoiced_at"] is None
        assert [h.get("event") for h in row["invoice_history"]] == [None, how]
        seen = ok(await c.get(f"/api/client-acts/{act['id']}", headers=hdr("acct-a")))
        assert not seen.get("invoiced") and not seen.get("invoice_id")
        assert await events(op, "client_act.invoice_released") == 1
        # the existing path again: a second invoice, the same sums, a new id
        again = ok(await invoice_of(c, act), 201)
        assert again["id"] != inv["id"] and again["total"] == inv["total"]
        # the cancelled invoice cannot release the act of the new one
        if how == "cancelled":
            assert (await c.post(url + "/cancel", headers=hdr("acct-a"))).status_code >= 400
        assert (await op.client_acts.find_one({"id": act["id"]}))["invoice_id"] == again["id"]
        # and after the second one is gone the act can be reversed
        ok(await c.delete(f"/api/finance/invoices/{again['id']}", headers=hdr("acct-a")))
        ok(await c.post(f"/api/client-acts/{act['id']}/reverse", headers=hdr("acct-a"),
                        json={"reason": "грешно количество"}), 201)
    go(monkeypatch, sc, backend)


@pytest.mark.parametrize("backend", BACKENDS)
def test_04_an_invoice_without_an_act_stays_editable(monkeypatch, backend):
    async def sc(c, op):
        inv = ok(await c.post("/api/finance/invoices", headers=hdr("acct-a"), json={
            "direction": "Issued", "invoice_no": "FREE-1", "counterparty_name": "Клиент",
            "issue_date": "2026-12-01", "due_date": "2026-12-31", "vat_percent": 20,
            "lines": [{"description": "a", "qty": 1, "unit_price": 100}]}), 201)
        got = ok(await put_lines(c, inv, [{"description": "b", "qty": 2, "unit_price": 50.5}]))
        assert got["subtotal"] == 101.0
        assert ok(await put(c, inv, vat_percent=9))["total"] == round(101 * 1.09, 2)
        ok(await c.delete(f"/api/finance/invoices/{inv['id']}", headers=hdr("acct-a")))
        assert await op.invoices.count_documents({"org_id": ORG_A, "id": inv["id"]}) == 0
    go(monkeypatch, sc, backend)
