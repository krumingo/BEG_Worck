"""BOT-4 · FLOW-003 / FLOW-004: оферта → акт → остатък → фактура → сторно."""
import uuid

import pytest

from tests.rc90_bot4_support import (  # noqa: F401
    L1, L2, OFFER, ORG_A, PRJ, ROLES, accepted_act, act_from_offer, close_check, code_of, confirm,
    events, hdr, invoice_of, ok, real, refused, remaining, run,
)

FINANCE = ("Owner", "Admin", "Accountant")
NOT_FINANCE = [r for r in ROLES if r not in FINANCE]
LAYERS = {"retention_percent": 10, "retention_due_date": "2027-12-31",
          "advance_offset_amount": 100, "other_deductions": 40,
          "other_deductions_note": "ток и вода"}


async def cancel_invoice(c, inv):
    return await c.post(f"/api/finance/invoices/{inv['id']}/cancel", headers=hdr("acct-a"))


async def reverse(c, act, who="acct-a", key=None, reason="грешно количество"):
    return await c.post(f"/api/client-acts/{act['id']}/reverse", headers=hdr(who, key),
                        json={"reason": reason} if reason is not None else {})


async def accepted(op):
    return await op.client_acts.find({"status": "Accepted"}, {"_id": 0}).to_list(None)


# ───────────────────────────────────────────────────── веригата
@real
def test_01_offer_act_remainder_invoice_reversal_chain(monkeypatch):
    async def sc(c, op):
        offer_before = await op.offers.find_one({"id": OFFER}, {"_id": 0, "lines": 1, "total": 1})
        act = ok(await act_from_offer(c, 40, **LAYERS), 201)
        L = act["layers"]
        assert (L["gross"], L["advance_offset"], L["retention"], L["other_deductions"], L["net"]) \
            == (500.0, 100.0, 50.0, 40.0, 310.0)
        assert (act["subtotal"], act["vat_amount"], act["total"]) == (500.0, 100.0, 600.0)
        assert await remaining(c) == {L1: 60.0, L2: 30.0}
        r = await act_from_offer(c, 61)
        assert r.status_code == 409 and code_of(r) == "ACT_EXCEEDS_REMAINING"
        acc = ok(await confirm(c, act))
        inv = ok(await invoice_of(c, acc, due_date="2027-01-31"), 201)
        assert inv["status"] == "Draft" and inv["direction"] == "Issued"
        assert (inv["subtotal"], inv["vat_amount"], inv["total"]) == (500.0, 100.0, 600.0)
        assert inv["act_id"] == act["id"]
        assert (await op.client_acts.find_one({"id": act["id"]}))["invoice_id"] == inv["id"]
        assert round(sum(x["line_total"] for x in inv["lines"]), 2) == 500.0
        r = await invoice_of(c, acc)
        assert r.status_code == 409 and code_of(r) == "ACT_ALREADY_INVOICED"
        r = await reverse(c, acc)
        assert r.status_code == 409 and code_of(r) == "ACT_INVOICED"
        ok(await cancel_invoice(c, inv))
        before = await op.client_acts.find_one({"id": act["id"]}, {"_id": 0})
        rev = ok(await reverse(c, acc), 201)
        assert rev["kind"] == "reversal" and rev["reversal_of_act_id"] == act["id"]
        assert (rev["subtotal"], rev["vat_amount"], rev["total"]) == (-500.0, -100.0, -600.0)
        assert [ln["executed_qty"] for ln in rev["lines"]] == [-40.0, -20.0]
        after = await op.client_acts.find_one({"id": act["id"]}, {"_id": 0})
        for f in ("lines", "subtotal", "vat_amount", "total", "status", "retention_amount",
                  "advance_offset_amount", "other_deductions", "act_number"):
            assert after[f] == before[f], f
        assert after["reversed_by_act_id"] == rev["id"]
        assert await remaining(c) == {L1: 100.0, L2: 50.0}
        for f in ("subtotal", "vat_amount", "total"):
            assert round(sum(a[f] for a in await accepted(op)), 2) == 0, f
        assert await op.offers.find_one({"id": OFFER},
                                        {"_id": 0, "lines": 1, "total": 1}) == offer_before
        for action in ("client_act.created", "client_act.confirmed", "client_act.invoiced",
                       "client_act.reversed"):
            assert await events(op, action) == 1, action
        ok(await act_from_offer(c, 100), 201)                       # остатъкът пак е свободен
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-15")
def test_02_reversal_cancels_the_layers_too(monkeypatch):
    """Оригинал + сторно: бруто, аванс, задържане, удръжки и нето дават нула."""
    async def sc(c, op):
        act = await accepted_act(c, 40, **LAYERS)
        rev = ok(await reverse(c, act), 201)
        orig = ok(await c.get(f"/api/client-acts/{act['id']}", headers=hdr("acct-a")))
        for k in ("gross", "advance_offset", "retention", "other_deductions", "net"):
            assert round(orig["layers"][k] + rev["layers"][k], 2) == 0, (k, orig["layers"][k],
                                                                         rev["layers"][k])
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-16")
def test_03_invoice_from_act_keeps_the_other_deductions(monkeypatch):
    async def sc(c, op):
        act = await accepted_act(c, 40, other_deductions=40, other_deductions_note="ток и вода")
        inv = ok(await invoice_of(c, act), 201)
        assert "40.00" in (inv.get("notes") or "") or inv["remaining_amount"] == 560.0, \
            (inv.get("notes"), inv["total"])
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-17")
def test_04_invoice_from_act_cannot_be_edited_away_from_the_act(monkeypatch):
    async def sc(c, op):
        act = await accepted_act(c, 40)
        inv = ok(await invoice_of(c, act), 201)
        r = await c.put(f"/api/finance/invoices/{inv['id']}/lines", headers=hdr("acct-a"), json={
            "lines": [{"description": "друго", "unit": "бр", "qty": 1, "unit_price": 1}]})
        refused(r, 400, 409, 422)
    run(monkeypatch, sc, backend="real")


@real
def test_05_replays_and_missing_key(monkeypatch):
    async def sc(c, op):
        k = "c-" + uuid.uuid4().hex
        a = ok(await act_from_offer(c, 40, key=k), 201)
        assert ok(await act_from_offer(c, 40, key=k), 201)["id"] == a["id"]
        assert await op.client_acts.count_documents({}) == 1
        k = "f-" + uuid.uuid4().hex
        acc = ok(await confirm(c, a, key=k))
        assert ok(await confirm(c, a, key=k)) == acc
        k = "i-" + uuid.uuid4().hex
        inv = ok(await invoice_of(c, acc, key=k), 201)
        assert ok(await invoice_of(c, acc, key=k), 201) == inv
        ok(await cancel_invoice(c, inv))
        k = "r-" + uuid.uuid4().hex
        rev = ok(await reverse(c, acc, key=k), 201)
        assert ok(await reverse(c, acc, key=k), 201) == rev
        assert await op.client_acts.count_documents({}) == 2
        assert await op.invoices.count_documents({"act_id": a["id"]}) == 1
        r = await act_from_offer(c, 10, key=False)
        assert r.status_code == 428
        for path in ("invoice", "reverse", "confirm"):
            r = await c.post(f"/api/client-acts/{a['id']}/{path}", headers=hdr("acct-a", False),
                             json={"reason": "x"})
            assert r.status_code == 428, (path, r.status_code)
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.parametrize("role", NOT_FINANCE)
def test_06_only_finance_creates_confirms_invoices_reverses_and_reads(monkeypatch, role):
    async def sc(c, op):
        who = ROLES[role]
        draft = ok(await act_from_offer(c, 10), 201)
        acc = await accepted_act(c, 10)
        assert (await act_from_offer(c, 10, who=who)).status_code == 403
        assert (await confirm(c, draft, who=who)).status_code == 403
        assert (await invoice_of(c, acc, who=who)).status_code == 403
        assert (await reverse(c, acc, who=who)).status_code == 403
        for path in ("/api/client-acts", f"/api/client-acts/{acc['id']}",
                     f"/api/client-acts/remaining/{PRJ}"):
            r = await c.get(path, headers=hdr(who))
            assert r.status_code == 403, (path, r.status_code)
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.parametrize("role", FINANCE)
def test_07_every_finance_role_can_make_an_act(monkeypatch, role):
    async def sc(c, op):
        act = ok(await act_from_offer(c, 10, who=ROLES[role]), 201)
        ok(await confirm(c, act, who=ROLES[role]))     # Р: четири очи за клиентски акт са ИЗКЛ.
    run(monkeypatch, sc, backend="real")


@real
def test_08_bad_input_on_acts(monkeypatch):
    async def sc(c, op):
        for percent in (0, -5, "40", True, None):
            r = await act_from_offer(c, percent)
            assert r.status_code == 422, (percent, r.status_code, r.text[:200])
        r = await act_from_offer(c, 101)
        assert r.status_code == 409 and code_of(r) == "ACT_EXCEEDS_REMAINING"
        for extra in ({"retention_percent": 101}, {"retention_percent": -1},
                      {"advance_offset_amount": -1}, {"other_deductions": -1},
                      {"other_deductions": 0.001}, {"retention_due_date": "31.12.2027"}):
            r = await act_from_offer(c, 10, **extra)
            assert r.status_code == 422, (extra, r.status_code, r.text[:200])
        for line in ({"offer_line_id": L1, "executed_qty": -1},
                     {"offer_line_id": L1, "executed_qty": 0},
                     {"offer_line_id": L1, "executed_qty": 1, "unit_price": 99},
                     {"offer_line_id": "nope", "executed_qty": 1},
                     {"executed_qty": 1}):
            r = await c.post("/api/client-acts", headers=hdr("acct-a"),
                             json={"project_id": PRJ, "lines": [line]})
            assert r.status_code == 422, (line, r.status_code, r.text[:200])
        act = ok(await act_from_offer(c, 10, other_deductions=1000), 201)
        r = await confirm(c, act)
        assert r.status_code == 409 and code_of(r) == "ACT_DEDUCTIONS_EXCEED_VALUE"
        assert await op.client_acts.count_documents({}) == 1
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-18")
def test_09_act_with_no_lines_is_refused(monkeypatch):
    async def sc(c, op):
        refused(await c.post("/api/client-acts", headers=hdr("acct-a"),
                             json={"project_id": PRJ, "lines": []}), 400, 422)
    run(monkeypatch, sc, backend="real")


@real
def test_10_other_company_cannot_touch_the_act(monkeypatch):
    async def sc(c, op):
        act = await accepted_act(c, 10)
        for who in ("admin-b", "owner-b"):
            r = await act_from_offer(c, 10, who=who)
            assert r.status_code == 404, r.status_code
            r = await c.get(f"/api/client-acts/{act['id']}", headers=hdr(who))
            assert r.status_code == 404, r.status_code
            assert (await invoice_of(c, act, who=who)).status_code == 404
            assert (await reverse(c, act, who=who)).status_code in (404, 409)
        assert await op.client_acts.count_documents({}) == 1
        assert await op.invoices.count_documents({"act_id": act["id"]}) == 0
    run(monkeypatch, sc, backend="real")


# ───────────────────────────────────────────────────── оферта (FLOW-003)
def _line(**kw):
    return {"activity_name": "Мазилка", "unit": "m2", "qty": 10, "material_unit_cost": 4,
            "labor_unit_cost": 6, **kw}


async def new_offer(c, who="acct-a", vat=20, **line):
    return await c.post("/api/offers", headers=hdr(who), json={
        "project_id": PRJ, "title": "Проба", "vat_percent": vat, "lines": [_line(**line)]})


def test_11_accepted_offer_is_not_edited_versioned_or_deleted(monkeypatch):
    async def sc(c, op):
        refused(await c.put(f"/api/offers/{OFFER}", headers=hdr("owner-a"), json={"title": "x"}),
                400, 403, 409)
        refused(await c.put(f"/api/offers/{OFFER}/lines", headers=hdr("owner-a"),
                            json={"lines": [_line()]}), 400, 403, 409)
        r = await c.post(f"/api/offers/{OFFER}/new-version", headers=hdr("owner-a"))
        assert r.status_code == 409 and code_of(r) == "OFFER_ACCEPTED_USE_ANNEX", r.text[:200]
        refused(await c.delete(f"/api/offers/{OFFER}", headers=hdr("owner-a")), 409)
        assert (await op.offers.find_one({"id": OFFER}))["total"] == 1500.0
    run(monkeypatch, sc)


@pytest.mark.parametrize("role", NOT_FINANCE)
def test_12_only_finance_writes_offers_and_field_roles_see_no_prices(monkeypatch, role):
    async def sc(c, op):
        assert (await new_offer(c, ROLES[role])).status_code == 403
        r = await c.get(f"/api/offers/{OFFER}", headers=hdr(ROLES[role]))
        if r.status_code == 200:
            for key in ("material_unit_cost", "labor_unit_cost", "line_total", "subtotal",
                        "total", "vat_amount"):
                assert '"%s"' % key not in r.text, (role, key)
        else:
            assert r.status_code == 403, r.status_code
    run(monkeypatch, sc)


@pytest.mark.xfail(strict=True, reason="BOT4-19")
@pytest.mark.parametrize("vat,line", [
    (20, {"qty": -5}), (20, {"material_unit_cost": -4}), (20, {"labor_unit_cost": -6}),
    (150, {}), (-20, {})], ids=["qty<0", "material<0", "labor<0", "vat>100", "vat<0"])
def test_13_offer_refuses_negative_and_over_100(monkeypatch, vat, line):
    async def sc(c, op):
        refused(await new_offer(c, vat=vat, **line), 400, 422)
    run(monkeypatch, sc)


@real
def test_14_client_view_hides_cost_split(monkeypatch):
    async def sc(c, op):
        offer = ok(await new_offer(c), 201)
        sent = ok(await c.post(f"/api/offers/{offer['id']}/send", headers=hdr("owner-a")))
        token = sent["review_url"].rsplit("/", 1)[1]
        r = await c.get(f"/api/offers/review/{token}")
        view = ok(r)
        assert view["lines"][0]["unit_price"] == 10.0 and view["total"] == 120.0
        for key in ("material_unit_cost", "labor_unit_cost", "line_material_cost",
                    "line_labor_cost", "labor_hours_per_unit"):
            assert key not in r.text, key
    run(monkeypatch, sc, backend="real")


@real
@pytest.mark.xfail(strict=True, reason="BOT4-20")
def test_15_offer_is_not_accepted_without_a_written_carrier(monkeypatch):
    """FLOW-003 „Interim Approval Receipt“: без подписан PDF / имейл / страница — не."""
    async def sc(c, op):
        offer = ok(await new_offer(c), 201)
        ok(await c.post(f"/api/offers/{offer['id']}/send", headers=hdr("owner-a")))
        refused(await c.post(f"/api/offers/{offer['id']}/accept", headers=hdr("owner-a")),
                400, 409, 422)
    run(monkeypatch, sc, backend="real")


@real
def test_16_draft_or_sent_offer_cannot_be_acted(monkeypatch):
    async def sc(c, op):
        offer = ok(await new_offer(c), 201)
        r = await c.post(f"/api/client-acts/from-offer/{offer['id']}", headers=hdr("acct-a"),
                         json={"percent": 10})
        assert r.status_code == 422 and code_of(r) == "OFFER_NOT_ACCEPTED"
    run(monkeypatch, sc, backend="real")


@pytest.mark.xfail(strict=True, reason="BOT4-21")
def test_17_forecast_and_contracted_vs_acted_vs_invoiced_vs_paid(monkeypatch):
    """FLOW-004 „Какво трябва да вижда Крум“: договорено / изпълнено / актувано /
    фактурирано / платено по ред и прогноза (режим измерено количество)."""
    async def sc(c, op):
        rem = ok(await c.get(f"/api/client-acts/remaining/{PRJ}", headers=hdr("acct-a")))
        row = rem["lines"][0]
        assert "invoiced_qty" in row or "invoiced_value" in row, sorted(row)
        assert "forecast_value" in row or "forecast" in rem, sorted(rem)
    run(monkeypatch, sc)
