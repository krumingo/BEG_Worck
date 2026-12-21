"""RC90 fix-07 + WP-11 (Р197, Р193): a refused receipt never leaves its tool bought, nor its
kilometres on the car — through POST /receipts/{id}/reject, through the old
PUT /ocr-invoice/{id}/reject and when the buyer takes it back himself."""
import pytest

from tests.test_pay_01_payment_reversal import ORG_A, backend  # noqa: F401  (fixture)
from tests.test_wp07_01_receipts_flow import hdr, submit
from tests.test_wp11_01_custody import call, run
from tests.test_wp11_02_vehicles import V, bought_tool, fuel, new_car

NEW, OLD = ("POST", "/api/receipts/%s/reject"), ("PUT", "/api/ocr-invoice/%s/reject")
WAYS = [(NEW, "acct-a"), (OLD, "acct-a"), (OLD, "tech-a")]
IDS = ["receipts", "ocr-office", "ocr-buyer"]


def with_ocr(monkeypatch, scenario):
    async def wrapped(c, op):
        from app.routes import ocr_invoice
        monkeypatch.setattr(ocr_invoice, "db", op)
        c._transport.app.include_router(ocr_invoice.router, prefix="/api")
        return await scenario(c, op)
    return wrapped


async def refuse(c, way, who, rid):
    return await c.request(way[0], way[1] % rid, headers=hdr(who), json={"reason": "грешен бон"})


@pytest.mark.parametrize("way,who", WAYS, ids=IDS)
def test_01_a_refused_tool_is_not_bought_and_the_car_gets_its_km_back(monkeypatch, backend, way, who):
    async def sc(c, op):
        units = await op.asset_units.count_documents({})
        d = await bought_tool(c, "tool", "Къртач тест", 2, 100)
        r = await refuse(c, way, who, d["id"])
        assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
        inv = await op.invoices.find_one({"source_intake_id": d["id"]})
        assert inv["status"] == "Cancelled"
        # not in the queue of new assets, and the catch-up button does not bring it there
        assert (await call(c, "admin-a", "POST", "/api/assets/intake/sync-receipts"))["created"] == 0
        assert await op.asset_intake_pending.count_documents({}) == 0
        assert await op.asset_units.count_documents({}) == units
        assert await op.finance_payments.count_documents({"receipt_id": d["id"]}) == 0
        # the same call takes the kilometres back (_sync_assets ran)
        car = await new_car(c)
        f = await fuel(c, car["id"], km=125000)
        await submit(c, "tech-a", f["id"])
        assert (await call(c, "admin-a", "GET", V + "/" + car["id"]))["km"] == 125000
        assert (await refuse(c, way, who, f["id"])).status_code == 200
        assert (await call(c, "admin-a", "GET", V + "/" + car["id"]))["km"] == 119000
    run(monkeypatch, backend, with_ocr(monkeypatch, sc))


@pytest.mark.parametrize("way,who", WAYS, ids=IDS)
def test_02_a_half_approved_tool_receipt_is_not_refused(monkeypatch, backend, way, who):
    """The approval stopped after the invoice became official: the tool counts as bought."""
    async def sc(c, op):
        d = await bought_tool(c, "tool", "Къртач тест", 1, 100)
        await op.invoices.update_one({"source_intake_id": d["id"]}, {"$set": {"status": "Sent"}})
        r = await refuse(c, way, who, d["id"])
        assert r.status_code == 409 and r.json()["detail"]["error_code"] == "RECEIPT_APPROVAL_STARTED", r.text
        assert (await op.ocr_invoice_intake.find_one({"id": d["id"]}))["status"] == "submitted"
        assert (await op.invoices.find_one({"source_intake_id": d["id"]}))["status"] == "Sent"
    run(monkeypatch, backend, with_ocr(monkeypatch, sc))
