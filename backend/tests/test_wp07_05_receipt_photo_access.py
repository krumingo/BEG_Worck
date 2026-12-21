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
