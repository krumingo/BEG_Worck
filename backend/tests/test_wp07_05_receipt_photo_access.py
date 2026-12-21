"""RC90 fix-07 · Р200 В8, R20 (found by WP-10): the photo of a receipt shows its sum.
A receipt is made only from a photo the person may open, and the address of the photo goes to
the buyer and the office only. HTTP over mongomock, no network."""
import pytest

from tests import rc90_bot3_support as b3
from tests import rc90_bot6_common as b6
from tests.rc90_bot6_common import ORG, P, headers, photo, upload


def world(monkeypatch, tmp_path, scenario):
    async def sc(c, op, fake):
        from app.routes import receipts
        from app.services import ocr_invoice as svc
        monkeypatch.setattr(receipts, "db", op)
        c._transport.app.include_router(receipts.router, prefix="/api")
        read = []
        real = svc.extract_invoice_text

        async def spy(*a, **kw):
            read.append(1)
            return await real(*a, **kw)
        monkeypatch.setattr(svc, "extract_invoice_text", spy)
        mid = (await upload(c, "tech", photo("mine"), category="receipt")).json()["id"]
        await scenario(c, op, mid, read)
    b6.run(monkeypatch, tmp_path, sc)


def test_01_no_receipt_from_a_photo_of_somebody_else(monkeypatch, tmp_path):
    async def sc(c, op, mid, read):
        for url in ("/api/ocr-invoice/from-media", "/api/receipts"):
            for who, status in (("tech2", 403), ("sm", 403), ("b-owner", 404)):
                r = await c.post(url, headers=headers(who, b6.key()), json={"media_id": mid, "project_id": None})
                assert r.status_code == status, (url, who, r.text)
                if status == 403:
                    assert r.json()["detail"]["error_code"] == "MEDIA_ACCESS_DENIED"
        # nor by changing the photo of his own receipt
        own = await c.post("/api/receipts", headers=headers("tech2", b6.key()), json={"paid_with": "own"})
        assert own.status_code == 201, own.text
        r = await c.put("/api/receipts/" + own.json()["id"], headers=headers("tech2", b6.key()),
                        json={"media_id": mid})
        assert r.status_code == 403, r.text
        assert read == []
        rows = await op.ocr_invoice_intake.find({"org_id": ORG}).to_list(None)
        assert [r.get("media_id") for r in rows] == [None]
    world(monkeypatch, tmp_path, sc)


def test_02_his_own_photo_and_the_owner_still_make_one(monkeypatch, tmp_path):
    async def sc(c, op, mid, read):
        for who in ("tech", "owner"):
            r = await c.post("/api/ocr-invoice/from-media", headers=headers(who), json={"media_id": mid})
            assert r.status_code == 201, (who, r.text)
        assert len(read) == 2
        r = await c.post("/api/receipts", headers=headers("tech", b6.key()), json={"media_id": mid})
        assert r.status_code == 201, r.text
    world(monkeypatch, tmp_path, sc)


def test_03_an_archived_photo_makes_no_receipt(monkeypatch, tmp_path):
    async def sc(c, op, mid, read):
        await op.media_files.update_one({"id": mid}, {"$set": {"status": "archived"}})
        for who, status in (("tech", 403), ("owner", 409)):
            r = await c.post("/api/ocr-invoice/from-media", headers=headers(who), json={"media_id": mid})
            assert r.status_code == status, (who, r.text)
        assert read == [] and await op.ocr_invoice_intake.count_documents({}) == 0
    world(monkeypatch, tmp_path, sc)


@pytest.mark.parametrize("mode", ["off", "enforce"])
def test_04_the_address_of_the_photo_only_for_the_buyer_and_the_office(monkeypatch, mode):
    async def sc(c, op):
        d = await b3.draft(c, "worker-a", lines=[b3.line(allocations=[b3.proj(b3.PRJ1, 10)])])
        await b3.submit(c, "worker-a", d["id"])
        url = "/api/receipts/" + d["id"]
        for who in ("worker-a", "acct-a", "admin-a", "owner-a"):
            assert (await b3.get(c, who, url))["media_url"] == "/api/media/file/media-1", who
        seen = await b3.get(c, "tech-a", url)
        assert seen["media_url"] is None and seen["lines"][0]["qty"] == 10
        [item] = (await b3.get(c, "tech-a", "/api/receipts/site-checks"))["items"]
        assert item["id"] == d["id"] and item["media_url"] is None and item["own"] is False
        # the technician's own receipt on his own project: he is the buyer
        own = await b3.draft(c, "tech-a", lines=[b3.line(qty=1, allocations=[b3.proj(b3.PRJ1, 1)])])
        await b3.submit(c, "tech-a", own["id"])
        assert (await b3.get(c, "tech-a", "/api/receipts/" + own["id"]))["media_url"]
        items = (await b3.get(c, "tech-a", "/api/receipts/site-checks"))["items"]
        assert {i["id"]: bool(i["media_url"]) for i in items}.get(d["id"]) is False
        assert all(i["media_url"] for i in items if i["own"])
    b3.run(monkeypatch, "mongomock", mode, sc)


def test_05_only_the_office_decides_through_the_old_ocr_doors(monkeypatch):
    """Р200 В5: /ocr-invoice/{id}/review and /reject. The buyer takes back only his own receipt,
    while it is not approved; the Draft invoice of the receipt goes with it."""
    async def sc(c, op):
        from app.routes import ocr_invoice
        monkeypatch.setattr(ocr_invoice, "db", op)
        c._transport.app.include_router(ocr_invoice.router, prefix="/api")

        async def put(who, rid, what, **body):
            r = await c.put("/api/ocr-invoice/%s/%s" % (rid, what), headers=b3.hdr(who), json=body)
            return r.status_code, (r.json().get("detail") or {}) if r.status_code != 200 else r.json()

        async def sent(who):
            d = await b3.draft(c, who, lines=[b3.line(allocations=[b3.proj(b3.PRJX, 10)])])
            await b3.submit(c, who, d["id"])
            return d["id"]

        async def state(rid):
            d = await op.ocr_invoice_intake.find_one({"id": rid})
            inv = await op.invoices.find_one({"source_intake_id": rid})
            return d["status"], (inv or {}).get("status")

        await op.ocr_invoice_intake.insert_one({"id": "old", "org_id": b3.ORG_A, "status": "uploaded",
                                                "created_by": "worker-a"})
        mine, second, third = await sent("worker-a"), await sent("worker-a"), await sent("worker-a")
        # somebody else's document: nobody but the office
        for who in ("tech2-a", "tech-a"):
            for rid in (mine, "old"):
                for what, body in (("reject", {"reason": "без причина"}), ("review", {"currency": "EUR"})):
                    code, detail = await put(who, rid, what, **body)
                    assert (code, detail.get("error_code")) == (403, "OFFICE_ONLY"), (who, rid, what)
        assert await state(mine) == ("submitted", "Draft") and (await state("old"))[0] == "uploaded"
        # his own: no review, a withdrawal with a reason
        assert (await put("worker-a", "old", "review", currency="EUR"))[0] == 403
        assert (await put("worker-a", mine, "reject"))[0] in (400, 422)
        assert (await put("worker-a", mine, "reject", reason="грешен бон"))[0] == 200
        assert await state(mine) == ("rejected", "Cancelled")
        assert (await put("worker-a", "old", "reject", reason="грешен бон"))[0] == 200
        # approved: not any more
        assert (await b3.approve(c, second)).status_code == 201
        assert (await put("worker-a", second, "reject", reason="грешен бон"))[0] == 409
        assert (await state(second))[0] == "approved"
        # the office: refuses as in „Бонове“, and does not change a sent receipt by a review
        assert (await put("acct-a", third, "review", currency="EUR"))[1]["error_code"] == "RECEIPT_IN_FLOW"
        assert (await put("acct-a", third, "reject", reason="грешен бон"))[0] == 200
        assert await state(third) == ("rejected", "Cancelled")
    b3.run(monkeypatch, "mongomock", "off", sc)
