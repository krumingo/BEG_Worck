"""
BOT-3 «Пари» — FLOW-008 (обект → приходи → разходи → печалба), FLOW-024 (режийни),
FLOW-006 (регистърът на плащанията) — проверка отвън, през HTTP.
Канон: Р99 (чернова ≠ разход), Р123 (разходът влиза веднъж), Р117, FLOW-008 §Аванси.

    PYTHONPATH=. pytest tests/test_rc90_bot3_03_project_overhead.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    CASH_A, ORG_A, PRJX, PRJY, account_of, approve, backend, create_run, draft, get, hdr, line,
    mark_paid, mode, project_cost, proj, row, run, submit,
)


def _routers():
    from app.routes import overhead_realtime, project_pnl
    return (project_pnl, overhead_realtime)


async def _pnl(c, project, who="acct-a"):
    r = await c.get("/api/projects/%s/pnl" % project, headers=hdr(who))
    assert r.status_code == 200, r.text
    return r.json()


# ═══════════════════════════════════════════ FLOW-008 — разходът на обекта
def test_01_approved_receipt_cost_lands_in_project_pnl_once_draft_does_not(monkeypatch, backend, mode):
    async def scenario(c, op):
        before = (await _pnl(c, PRJX))["expense"]["total_expense"]
        d = await draft(c, "worker-a")                          # 6 бр на prj-x = 72 € без ДДС, 4 бр на prj-y = 48 €
        await submit(c, "worker-a", d["id"])
        assert (await _pnl(c, PRJX))["expense"]["total_expense"] == before     # Р99: изпратен ≠ разход
        assert (await approve(c, d["id"])).status_code == 201
        px, py = await _pnl(c, PRJX), await _pnl(c, PRJY)
        assert px["expense"]["total_expense"] == before + 72.0, px["expense"]
        assert py["expense"]["total_expense"] == 48.0, py["expense"]
        # «Изплати» от касата не удвоява разхода (Р123: влиза веднъж, при одобрението)
        acc = await account_of(op, "worker-a")
        r = await c.post("/api/accountable/accounts/%s/reimburse" % acc["id"], headers=hdr("acct-a"),
                         json={"from_account_id": CASH_A})
        assert r.status_code == 201, r.text
        assert (await _pnl(c, PRJX))["expense"]["total_expense"] == before + 72.0
        assert (await _pnl(c, PRJY))["expense"]["total_expense"] == 48.0
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


def test_02_tool_is_not_a_project_cost_in_pnl(monkeypatch, backend, mode):
    """Р197(3): инструмент → «Фирма — имущество», не е разход по обекта."""
    async def scenario(c, op):
        d = await draft(c, "worker-a", lines=[line(desc="Къртач", qty=1, price=500,
                                                   allocations=[proj(PRJX, 1)])])
        await submit(c, "worker-a", d["id"])
        r = await c.put("/api/receipts/%s" % d["id"], headers=hdr("acct-a"),
                        json={"lines": [dict(d["lines"][0], line_kind="tool")]})
        assert r.status_code == 200, r.text
        assert (await approve(c, d["id"])).status_code == 201
        assert (await _pnl(c, PRJX))["expense"]["total_expense"] == 0
        assert await project_cost(op, PRJX) == 0
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


def test_03_salary_payment_does_not_add_a_second_cost_to_the_project(monkeypatch, backend, mode):
    """Р117/FLOW-028: изплащането на заплата е движение на пари, не втори разход.
    Трудът на обекта идва от одобрените отчети (500 € × 3), а не от платената ведомост."""
    async def scenario(c, op):
        before = (await _pnl(c, "prj-1"))["expense"]
        r = await create_run(c, [row("w1", paid=500), row("w2", paid=500), row("w3", paid=500)])
        assert r.status_code == 200, r.text
        assert (await mark_paid(c, r.json()["id"], account_id=CASH_A)).status_code == 200
        after = (await _pnl(c, "prj-1"))["expense"]
        assert after["total_expense"] == before["total_expense"], (before, after)
        assert after.get("other_cost", 0) == before.get("other_cost", 0)
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


def test_04_pnl_is_finance_roles_only(monkeypatch, backend, mode):
    async def scenario(c, op):
        for who, ok in (("owner-a", True), ("admin-a", True), ("acct-a", True),
                        ("tech-a", False), ("worker-a", False), ("viewer-a", False), ("site-a", False)):
            r = await c.get("/api/projects/%s/pnl" % PRJX, headers=hdr(who))
            assert (r.status_code == 200) == ok, (who, r.status_code)
        assert (await c.get("/api/projects/%s/pnl" % PRJX, headers=hdr("admin-b"))).status_code in (403, 404, 200)
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


@pytest.mark.xfail(strict=True, reason="BOT3-02")
def test_05_budget_counts_only_accepted_offers(monkeypatch, backend, mode):
    """FLOW-008 §Статус: «в P&L бюджетът брои Draft+Sent+Accepted» — трябва само Accepted.
    Поправката е в WP-13 (още не е качен). Записано, за да се види кога се оправи."""
    async def scenario(c, op):
        for i, st in enumerate(("Draft", "Sent", "Accepted")):
            await op.offers.insert_one({"id": "off-%d" % i, "org_id": ORG_A, "project_id": PRJX,
                                        "status": st, "total": 1000, "subtotal": 1000})
        assert (await _pnl(c, PRJX))["budget"]["total_budget"] == 1000
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


# ═══════════════════════════════════════════ FLOW-024 — режийни
def test_06_fixed_expenses_roles_and_total(monkeypatch, backend, mode):
    async def scenario(c, op):
        cats = [{"name": "Наем", "amount": 800}, {"name": "Софтуер", "amount": 120.5}]
        for who in ("tech-a", "viewer-a", "worker-a", "site-a"):
            r = await c.put("/api/fixed-expenses", json={"month": "2026-12", "categories": cats},
                            headers=hdr(who))
            assert r.status_code == 403, (who, r.status_code)
        r = await c.put("/api/fixed-expenses", json={"month": "2026-12", "categories": cats},
                        headers=hdr("acct-a"))
        assert r.status_code == 200 and r.json()["total"] == 920.5, r.text
        # повторно записване = същият документ, не втори
        r = await c.put("/api/fixed-expenses", json={"month": "2026-12", "categories": cats[:1]},
                        headers=hdr("admin-a"))
        assert r.json()["total"] == 800
        assert await op.fixed_expenses.count_documents({"org_id": ORG_A, "month": "2026-12"}) == 1
        got = await c.get("/api/fixed-expenses", params={"month": "2026-12"}, headers=hdr("acct-a"))
        assert got.status_code == 200 and got.json()["total"] == 800
        for who in ("tech-a", "worker-a", "viewer-a"):
            assert (await c.get("/api/fixed-expenses", headers=hdr(who))).status_code == 403, who
        assert (await c.get("/api/fixed-expenses", params={"month": "2026-12"},
                            headers=hdr("admin-b"))).json()["total"] == 0          # друга фирма не вижда
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


@pytest.mark.xfail(strict=True, reason="BOT3-03")
@pytest.mark.parametrize("bad", ["abc", None])
def test_07_fixed_expenses_text_or_null_amount_is_4xx_never_500(monkeypatch, backend, mode, bad):
    """PUT /fixed-expenses със сума „abc“ или null → TypeError в `sum(...)` (500)."""
    async def scenario(c, op):
        payload = {"month": "2026-12", "categories": [{"name": "Наем", "amount": bad}]}
        try:
            r = await c.put("/api/fixed-expenses", json=payload, headers=hdr("acct-a"))
        except Exception as exc:                     # необработено изключение в приложението = 500
            pytest.fail("500: %r" % (exc,))
        assert 400 <= r.status_code < 500, r.text
        assert await op.fixed_expenses.count_documents({}) == 0
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


@pytest.mark.xfail(strict=True, reason="BOT3-04")
def test_07b_fixed_expenses_negative_amount_refused(monkeypatch, backend, mode):
    async def scenario(c, op):
        payload = {"month": "2026-12", "categories": [{"name": "Наем", "amount": -50}]}
        r = await c.put("/api/fixed-expenses", json=payload, headers=hdr("acct-a"))
        assert 400 <= r.status_code < 500, "отрицателни фиксирани разходи се приемат: %s" % r.text
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


def test_08_overhead_cost_input_and_roles(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await c.post("/api/overhead/categories", json={"name": "Офис", "description": ""},
                         headers=hdr("acct-a"))
        assert r.status_code in (200, 201), r.text
        cat = r.json()["id"]
        body = {"category_id": cat, "name": "Ток", "amount": 200, "date_incurred": "2026-12-05"}
        for who in ("tech-a", "worker-a", "viewer-a"):
            r = await c.post("/api/overhead/costs", json=body, headers=hdr(who))
            assert r.status_code in (403,), (who, r.status_code)
        r = await c.post("/api/overhead/costs", json=body, headers=hdr("acct-a"))
        assert r.status_code == 200, r.text
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())


@pytest.mark.xfail(strict=True, reason="BOT3-05")
def test_08b_overhead_cost_negative_amount_refused(monkeypatch, backend, mode):
    async def scenario(c, op):
        r = await c.post("/api/overhead/categories", json={"name": "Офис", "description": ""},
                         headers=hdr("acct-a"))
        body = {"category_id": r.json()["id"], "name": "Ток", "amount": -200, "date_incurred": "2026-12-05"}
        neg = await c.post("/api/overhead/costs", json=body, headers=hdr("acct-a"))
        assert neg.status_code in (400, 422), "отрицателен режиен разход се приема: %s" % neg.text
    run(monkeypatch, backend, mode, scenario, extra_routers=_routers())
