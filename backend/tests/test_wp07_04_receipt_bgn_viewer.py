"""RC90 fix-07 · BOT3-07 (FLOW-006): a receipt in BGN is counted in EUR at 1,95583; what is
written on it (currency, prices, total) is kept.
BOT3-01 (FLOW-002): the Viewer reads and writes nothing in the receipts."""
import random

import pytest

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    BANK_A, ORG_A, PRJX, PRJY, account_of, approve, backend, draft, get, hdr, line, mode,
    project_cost, proj, run, submit,
)

RATE = 1.95583


def test_01_bgn_receipt_cost_payment_and_debt_are_in_eur_the_original_stays(monkeypatch, backend, mode):
    async def scenario(c, op):
        # 10 × 19,5583 лв + 20 % = 234,70 лв = 120,00 €; 6 + 4 бр for two projects
        d = await draft(c, "worker-a", currency="BGN", lines=[
            line(qty=10, price=19.5583, allocations=[proj(PRJX, 6), proj(PRJY, 4)])])
        assert (d["currency"], d["totals"]["total"], d["totals_eur"]["total"]) == ("BGN", 234.7, 120.0)
        # the person sees both sums, without the VAT split (Р198)
        mine = (await get(c, "worker-a", "/api/receipts/" + d["id"]))
        assert mine["totals"] == {"total": 234.7} and mine["totals_eur"] == {"total": 120.0}
        await submit(c, "worker-a", d["id"])
        assert (await approve(c, d["id"])).status_code == 201
        assert (await project_cost(op, PRJX), await project_cost(op, PRJY)) == (60.0, 40.0)
        inv = await op.invoices.find_one({"source_intake_id": d["id"]}, {"_id": 0})
        assert (inv["currency"], inv["subtotal"], inv["total"]) == ("EUR", 100.0, 120.0)
        assert (inv["original_currency"], inv["original_total"], inv["fx_rate"]) == ("BGN", 234.7, RATE)
        [ln] = await op.invoice_lines.find({"invoice_id": inv["id"]}, {"_id": 0}).to_list(None)
        assert ln["original_unit_price"] == 19.5583 and ln["line_total_inc_vat"] == 120.0
        [pay] = await op.finance_payments.find({"receipt_id": d["id"]}, {"_id": 0}).to_list(None)
        assert (pay["amount"], pay["currency"]) == (120.0, "EUR")
        rep = (await get(c, "worker-a", "/api/accountable/my"))["report"]
        assert rep["company_owes"] == 120.0 and rep["documents"][0]["total"] == 120.0
        assert rep["by_project"] == {PRJX: 72.0, PRJY: 48.0}
        doc = await op.ocr_invoice_intake.find_one({"id": d["id"]}, {"_id": 0})
        assert doc["currency"] == "BGN" and doc["lines"][0]["unit_price"] == 19.5583
    run(monkeypatch, backend, mode, scenario)


def test_02_the_currency_corrected_by_the_office_recounts_the_draft_invoice(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "worker-a", currency="BGN",
                        lines=[line(qty=1, price=195.583, vat=0, allocations=[proj(PRJX, 1)])])
        await submit(c, "worker-a", d["id"])
        r = await c.put("/api/receipts/" + d["id"], headers=hdr("acct-a"), json={"currency": "EUR"})
        assert r.status_code == 200, r.text
        assert r.json()["totals_eur"]["total"] == r.json()["totals"]["total"] == 195.58
        inv = await op.invoices.find_one({"source_intake_id": d["id"]}, {"_id": 0})
        assert (inv["total"], inv["original_currency"], inv["original_total"]) == (195.58, None, None)
    run(monkeypatch, backend, mode, scenario)


def test_03_the_firms_cap_is_in_eur(monkeypatch, backend, mode):
    async def scenario(c, op):
        await op.organizations.update_one({"id": ORG_A}, {"$set": {"small_receipt_limit_eur": 100}},
                                          upsert=True)
        for price, status in ((195.58, 200), (196.0, 422)):
            d = await draft(c, "worker-a", currency="BGN", supplier_name=None, lines=[
                line(qty=1, price=price, vat=0, allocations=[proj(PRJX, 1)])])
            r = await c.post("/api/receipts/%s/submit" % d["id"], headers=hdr("worker-a"))
            assert r.status_code == status, r.text
    run(monkeypatch, backend, mode, scenario)


def test_04_the_eur_total_is_the_bgn_total_to_the_cent():
    from app.services.receipts import draft_totals, euro_lines
    rnd = random.Random(7)
    exact = 0
    for _ in range(500):
        lines = [{"qty": rnd.choice([1, 2, 3, 7.5, 40, 120]), "unit_price": round(rnd.uniform(0.05, 90), 2),
                  "vat_percent": rnd.choice([0, 9, 20])} for _ in range(rnd.randint(1, 25))]
        got = draft_totals(euro_lines(lines, "BGN"))["total"]
        want = round(draft_totals(lines)["total"] / RATE, 2)
        assert abs(got - want) < 0.011, (got, want)
        exact += abs(got - want) < 0.001
    assert exact >= 490, exact
    same = [{"qty": 1, "unit_price": 5, "vat_percent": 20}]
    assert euro_lines(same, "EUR") is same and euro_lines(same, None) is same


def test_05_the_viewer_makes_changes_and_sends_no_receipt(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "worker-a", lines=[line(allocations=[proj(PRJX, 10)])])
        # a receipt of a person who was made Viewer afterwards: read only
        await op.ocr_invoice_intake.update_one({"id": d["id"]}, {"$set": {"buyer_user_id": "viewer-a"}})
        await op.ocr_invoice_intake.insert_one({"id": "ocr-v", "org_id": ORG_A, "created_by": "viewer-a",
                                                "status": "uploaded", "media_id": "media-1"})
        before = await op.ocr_invoice_intake.find({}, {"_id": 0}).sort("id", 1).to_list(None)
        files = await op.media_files.count_documents({})
        url, h = "/api/receipts", hdr("viewer-a")
        for r in (await c.post(url, headers=h, json={"paid_with": "own"}),
                  await c.post(url + "/photo", headers=hdr("viewer-a"),
                               files={"file": ("a.png", b"\x89PNG\r\n\x1a\n1234", "image/png")}),
                  await c.post(url + "/from-intake/ocr-v", headers=hdr("viewer-a"), json={}),
                  await c.put(url + "/" + d["id"], headers=hdr("viewer-a"), json={"note": "x"}),
                  await c.post(url + "/%s/submit" % d["id"], headers=hdr("viewer-a"))):
            assert r.status_code == 403 and r.json()["detail"]["error_code"] == "RECEIPT_READ_ONLY", r.text
        assert await op.ocr_invoice_intake.find({}, {"_id": 0}).sort("id", 1).to_list(None) == before
        assert await op.media_files.count_documents({}) == files
        assert (await c.get(url + "/" + d["id"], headers=hdr("viewer-a"))).status_code == 200
        # everybody else still buys
        for who in ("worker-a", "tech-a", "acct-a"):
            await draft(c, who, lines=[line(allocations=[proj(PRJX, 10)])])
    run(monkeypatch, backend, mode, scenario)


def test_06_the_old_ocr_doors_are_closed_for_the_viewer_too(monkeypatch, backend, mode):
    async def scenario(c, op):
        from app.routes import ocr_invoice
        monkeypatch.setattr(ocr_invoice, "db", op)
        c._transport.app.include_router(ocr_invoice.router, prefix="/api")
        await op.media_files.insert_one({"id": "m-v", "org_id": ORG_A, "owner_user_id": "viewer-a"})
        await op.ocr_invoice_intake.insert_one({"id": "ocr-v", "org_id": ORG_A, "status": "uploaded"})
        for method, url, body in (("POST", "from-media", {"media_id": "m-v"}),
                                  ("PUT", "ocr-v/review", {"currency": "EUR"}),
                                  ("PUT", "ocr-v/reject", {"reason": "x"})):
            r = await c.request(method, "/api/ocr-invoice/" + url, headers=hdr("viewer-a"), json=body)
            assert r.status_code == 403 and r.json()["detail"]["error_code"] == "RECEIPT_READ_ONLY", r.text
        assert [d["status"] for d in await op.ocr_invoice_intake.find({}).to_list(None)] == ["uploaded"]
    run(monkeypatch, backend, mode, scenario)
