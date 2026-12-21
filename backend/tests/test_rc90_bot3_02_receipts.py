"""
BOT-3 «Пари» — FLOW-006 / FLOW-020: бонове от снимка, разход по обект, задължение към човека,
подотчетни пари (WP-07).
Канон: Р59, Р118, Р123, Р132, Р194, Р196, Р197, Р198, Р200 (В5, В8, В11), Р202.
Сценарий, който пада заради грешка в програмата: xfail(strict=True, reason="BOT3-NN").

Обектите prj-x / prj-y нямат техник → проверката на реда е «офис» (не иска транзакция на MongoDB).
Техникът на ред (✓ Има го / ✗ Няма го) е само на реален replica set → виж BOT-3.md.

    PYTHONPATH=. pytest tests/test_rc90_bot3_02_receipts.py -q --noconftest -p no:cacheprovider
"""
import pytest

from tests.rc90_bot3_support import (  # noqa: F401  (fixtures)
    BANK_A, CARD_A, CASH_A, ORG_A, PRJ1, PRJX, PRJY, account_of, approve, backend, draft, get, hdr,
    line, mode, project_cost, proj, run, set_limit, submit,
)


# ═══════════════════════════════════════════ WP-07 «Приемане» 1
def test_01_worker_two_projects_own_money_office_approves_company_owes_then_paid_from_cash(
        monkeypatch, backend, mode):
    """Работник снима бон за 2 обекта «Платих със свои» → офисът одобрява → 2 разхода по
    обектите + задължение към работника → «Изплати» от каса → задължението е 0."""
    async def scenario(c, op):
        d = await draft(c, "worker-a")                       # 10 бр × 12 € + 20 % ДДС = 144 €; 6 + 4 бр
        assert d["status"] == "draft" and d["buyer_user_id"] == "worker-a"
        s = await submit(c, "worker-a", d["id"])
        assert s["status"] == "submitted"
        assert await project_cost(op, PRJX) == 0              # чернова/изпратен ≠ разход (Р99)
        # работникът не одобрява нито своя бон
        assert (await approve(c, d["id"], who="worker-a")).status_code == 403
        r = await approve(c, d["id"], who="acct-a")
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "approved"
        # 2 разхода по обектите (без ДДС), веднъж (Р123)
        assert await project_cost(op, PRJX) == 72.0
        assert await project_cost(op, PRJY) == 48.0
        # второ «одобри» не удвоява нищо
        again = await approve(c, d["id"], who="admin-a")
        assert again.status_code in (200, 201, 409), again.text
        assert await project_cost(op, PRJX) == 72.0
        # задължение към работника
        mine = await get(c, "worker-a", "/api/accountable/my")
        assert mine["report"]["company_owes"] == 144.0
        acc = await account_of(op, "worker-a")
        # «Изплати» от касата (Р123); 144 € < лимита
        r = await c.post("/api/accountable/accounts/%s/reimburse" % acc["id"], headers=hdr("acct-a"),
                         json={"from_account_id": CASH_A})
        assert r.status_code == 201, r.text
        rep = await get(c, "acct-a", "/api/accountable/accounts/%s/report" % acc["id"])
        assert rep["company_owes"] == 0 and rep["balance"] == 0
        outs = await op.finance_payments.find({"account_id": CASH_A, "direction": "Outflow"},
                                              {"_id": 0}).to_list(None)
        assert [p["amount"] for p in outs] == [144.0]
        # разходът не е удвоен от плащането
        assert await project_cost(op, PRJX) == 72.0 and await project_cost(op, PRJY) == 48.0
        # мъртвите пътища не се пипат
        assert await op.pending_expenses.count_documents({}) == 0
        assert await op.advances.count_documents({}) == 0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ WP-07 «Приемане» 2
def test_02_krum_gives_300_received_two_receipts_report_shows_remainder_not_advances(
        monkeypatch, backend, mode):
    """Крум дава 300 € подотчетни → «Получих» → 2 бона → отчетът показва остатъка;
    подотчетните НЕ минават през `advances` (Р121)."""
    async def scenario(c, op):
        r = await c.post("/api/accountable/issue", headers=hdr("owner-a"), json={
            "holder_user_id": "worker-a", "amount": 300, "from_account_id": CASH_A})
        assert r.status_code == 201, r.text
        tid = r.json()["transfer_id"]
        # докато не натисне «Получих» → чака
        mine = await get(c, "worker-a", "/api/accountable/my")
        assert mine["report"]["pending_handovers"][0]["status"] == "pending"
        assert (await c.post("/api/accountable/handovers/%s/received" % tid, headers=hdr("w1"))).status_code == 403
        r = await c.post("/api/accountable/handovers/%s/received" % tid, headers=hdr("worker-a"))
        assert r.status_code == 200 and r.json()["handover"]["status"] == "received"
        # втори път «Получих» не удвоява
        r2 = await c.post("/api/accountable/handovers/%s/received" % tid, headers=hdr("worker-a"))
        assert r2.status_code in (200, 409)
        ids = []
        for price in (25.0, 15.0):                            # 60 € и 36 € с ДДС
            d = await draft(c, "worker-a", paid_with="accountable",
                            lines=[line(qty=2, price=price, allocations=[proj(PRJX, 2)])])
            await submit(c, "worker-a", d["id"])
            ids.append(d["id"])
        r = await c.post("/api/receipts/approve-batch", headers=hdr("acct-a"), json={"receipt_ids": ids})
        assert r.status_code == 200 and r.json()["approved"] == 2, r.text
        rep = (await get(c, "worker-a", "/api/accountable/my"))["report"]
        assert rep["spent_accountable"] == 96.0
        assert rep["returns_to_company"] == 204.0               # 300 − 96
        assert rep["company_owes"] == 0
        assert await op.advances.count_documents({}) == 0       # Р121 — не са аванс за заплата
        assert await op.pending_expenses.count_documents({}) == 0
        # работникът не вижда ДДС разбивка (Р198/В8)
        r = await get(c, "worker-a", "/api/receipts/%s" % ids[0])
        assert "vat_percent" not in r["lines"][0]
        # Крум приключва отчета
        acc = await account_of(op, "worker-a")
        r = await c.post("/api/accountable/accounts/%s/settle" % acc["id"], headers=hdr("owner-a"), json={})
        assert r.status_code == 200, r.text
        r = await c.post("/api/accountable/accounts/%s/return" % acc["id"], headers=hdr("owner-a"),
                         json={"to_account_id": CASH_A})
        assert r.status_code == 201 and r.json()["amount"] == 204.0
    run(monkeypatch, backend, mode, scenario)


def test_03_over_balance_receipt_makes_company_owe_the_difference(monkeypatch, backend, mode):
    """Подотчетни 100 €, бон за 144 € «служебни» → похарчено 144, фирмата дължи 44 €."""
    async def scenario(c, op):
        r = await c.post("/api/accountable/issue", headers=hdr("owner-a"), json={
            "holder_user_id": "worker-a", "amount": 100, "from_account_id": CASH_A})
        await c.post("/api/accountable/handovers/%s/received" % r.json()["transfer_id"],
                     headers=hdr("worker-a"))
        d = await draft(c, "worker-a", paid_with="accountable",
                        lines=[line(allocations=[proj(PRJX, 10)])])
        await submit(c, "worker-a", d["id"])
        assert (await approve(c, d["id"])).status_code == 201
        rep = (await get(c, "worker-a", "/api/accountable/my"))["report"]
        assert rep["spent_accountable"] == 144.0 and rep["company_owes"] == 44.0, rep
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р202 / Р59 — касов бон
@pytest.mark.parametrize("who", ["worker-a", "tech-a", "acct-a"])
def test_04_cash_receipt_without_counterparty_any_amount_accepted(monkeypatch, backend, mode, who):
    """Р202 «Без граница»: касов бон без контрагент при голяма сума се приема; със снимка."""
    async def scenario(c, op):
        d = await draft(c, who, paid_with="own", supplier_name=None,
                        lines=[line(qty=1, price=4800.0, allocations=[proj(PRJX, 1)])])
        s = await submit(c, who, d["id"])
        assert s["status"] == "submitted"
        approver = "admin-a" if who == "acct-a" else "acct-a"
        r = await approve(c, d["id"], who=approver)
        assert r.status_code == 201, r.text
        assert await project_cost(op, PRJX) == 4800.0
    run(monkeypatch, backend, mode, scenario)


def test_05_cash_receipt_still_needs_the_file_and_an_invoice_needs_a_supplier(monkeypatch, backend, mode):
    """Р59 + К8: касов бон — със снимка; фактура без контрагент не става официална."""
    async def scenario(c, op):
        nofile = await draft(c, "worker-a", media_id=None)
        r = await c.post("/api/receipts/%s/submit" % nofile["id"], headers=hdr("worker-a"))
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "RECEIPT_FILE_REQUIRED"
        inv = await draft(c, "worker-a", document_type="invoice", supplier_name=None)
        r = await c.post("/api/receipts/%s/submit" % inv["id"], headers=hdr("worker-a"))
        assert r.status_code == 422 and r.json()["detail"]["error_code"] == "SUPPLIER_REQUIRED"
        # снимка на чужда фирма не се приема
        r = await c.post("/api/receipts", headers=hdr("worker-a"), json={
            "document_type": "cash_receipt", "paid_with": "own", "media_id": "media-b",
            "lines": [line(allocations=[proj(PRJX, 10)])]})
        assert r.status_code in (400, 404, 422), r.text
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р118 / В5 — фирмена карта
def test_06_card_receipt_no_second_person_request_office_other_than_buyer_approves(
        monkeypatch, backend, mode):
    """Бон с фирмената карта → без заявка за втори човек, а офисът (≠ купувача) одобрява."""
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        d = await draft(c, "tech-a", paid_with="card", document_type="invoice",
                        supplier_name="Склад ЕООД", receipt_no="F-1",
                        lines=[line(qty=1, price=2000, allocations=[proj(PRJX, 1)])])      # 2 400 € с ДДС
        await submit(c, "tech-a", d["id"])
        assert (await approve(c, d["id"], who="tech-a")).status_code == 403           # техникът не одобрява
        r = await approve(c, d["id"])
        assert r.status_code == 422                              # сметката на картата е задължителна
        r = await approve(c, d["id"], body={"account_id": CARD_A})
        assert r.status_code == 201, r.text                      # над 1 000 €, но без 202
        assert await op.payment_approvals.count_documents({}) == 0
        [p] = await op.finance_payments.find({"receipt_id": d["id"]}, {"_id": 0}).to_list(None)
        assert p["account_id"] == CARD_A and p["amount"] == 2400.0 and p["direction"] == "Outflow"
        # офисен купувач с карта не одобрява своя бон
        own = await draft(c, "acct-a", paid_with="card", document_type="invoice",
                          supplier_name="Склад ЕООД", receipt_no="F-2",
                          lines=[line(qty=1, price=50, allocations=[proj(PRJX, 1)])])
        await submit(c, "acct-a", own["id"])
        r = await approve(c, own["id"], who="acct-a", body={"account_id": CARD_A})
        assert r.status_code == 403 and r.json()["detail"]["error_code"] == "FOUR_EYES"
        assert (await approve(c, own["id"], who="admin-a", body={"account_id": CARD_A})).status_code == 201
    run(monkeypatch, backend, mode, scenario)


def test_07_card_account_must_be_of_this_firm(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "tech-a", paid_with="card", document_type="invoice", supplier_name="X ЕООД",
                        receipt_no="F-3", lines=[line(allocations=[proj(PRJX, 10)])])
        await submit(c, "tech-a", d["id"])
        r = await approve(c, d["id"], body={"account_id": "acc-bank-b"})
        assert r.status_code in (404, 422), r.text
        assert await op.finance_payments.count_documents({"receipt_id": d["id"]}) == 0
        inv = await op.invoices.find_one({"source_intake_id": d["id"]})
        assert inv["status"] == "Draft"
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р198 — бонове на Крум
def test_08_krum_own_receipts_are_cost_at_once(monkeypatch, backend, mode):
    async def scenario(c, op):
        for paid_with in ("own", "accountable"):
            d = await draft(c, "owner-a", paid_with=paid_with,
                            lines=[line(qty=1, price=100, allocations=[proj(PRJX, 1)])])
            s = await submit(c, "owner-a", d["id"])
            assert s["status"] == "approved", (paid_with, s["status"])
            assert s["approval_rule"] == "R198_owner_receipt_cost_at_once"
        assert await project_cost(op, PRJX) == 200.0
        # втори собственик не е нужен; но друг потребител НЕ получава същото право
        d = await draft(c, "admin-a", lines=[line(qty=1, price=100, allocations=[proj(PRJX, 1)])])
        s = await submit(c, "admin-a", d["id"])
        assert s["status"] == "submitted"
        assert await project_cost(op, PRJX) == 200.0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ Р118 — «Изплати» над лимита
def test_09_reimburse_over_1000_waits_second_person_same_person_refused(monkeypatch, backend, mode):
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        d = await draft(c, "tech-a", paid_with="own", document_type="invoice", supplier_name="Склад ЕООД",
                        receipt_no="F-9", lines=[line(qty=1, price=1500, allocations=[proj(PRJX, 1)])])
        await submit(c, "tech-a", d["id"])
        assert (await approve(c, d["id"])).status_code == 201
        acc = await account_of(op, "tech-a")
        url = "/api/accountable/accounts/%s/reimburse" % acc["id"]
        r = await c.post(url, headers=hdr("acct-a"), json={"from_account_id": CASH_A})
        assert r.status_code == 202 and r.json()["approval_required"] is True, r.text
        appr = r.json()["approval"]
        assert await op.payment_approvals.count_documents({}) == 1
        r = await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={}, headers=hdr("acct-a"))
        assert r.status_code == 409, r.text                      # същият човек
        assert (await c.post(url, headers=hdr("acct-a"), json={"from_account_id": CASH_A,
                                                              "approval_id": appr["id"]})).status_code in (202, 409, 403, 422)
        r = await c.post("/api/payment-approvals/%s/approve" % appr["id"], json={}, headers=hdr("admin-a"))
        assert r.status_code == 200, r.text
        r = await c.post(url, headers=hdr("acct-a"), json={"from_account_id": CASH_A,
                                                          "approval_id": appr["id"]})
        assert r.status_code == 201, r.text
        rep = await get(c, "acct-a", "/api/accountable/accounts/%s/report" % acc["id"])
        assert rep["company_owes"] == 0
        outs = await op.finance_payments.find({"account_id": CASH_A, "direction": "Outflow"},
                                              {"_id": 0}).to_list(None)
        assert [p["amount"] for p in outs] == [1800.0]
    run(monkeypatch, backend, mode, scenario)


def test_10_accountable_issue_is_own_money_move_no_second_person_r132(monkeypatch, backend, mode):
    """Р132: прехвърляне между собствени сметки не чака втори човек. Наблюдение: «Крум дава
    подотчетни» над лимита също не чака (служебният аванс е сметка на фирмата)."""
    async def scenario(c, op):
        await set_limit(op, 1000.0)
        r = await c.post("/api/accountable/issue", headers=hdr("acct-a"), json={
            "holder_user_id": "worker-a", "amount": 5000, "from_account_id": BANK_A})
        assert r.status_code == 201, r.text
        assert await op.payment_approvals.count_documents({}) == 0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ нечетлива снимка, връщане, отказ
def test_11_unreadable_photo_sent_as_is_office_enters_amount_then_approves(monkeypatch, backend, mode):
    """Р194(2): «Изпрати така — Крум ще я провери»."""
    async def scenario(c, op):
        r = await c.post("/api/receipts", headers=hdr("worker-a"), json={
            "document_type": "cash_receipt", "paid_with": "own", "media_id": "media-2",
            "unreadable": True, "project_id": PRJX})
        assert r.status_code == 201, r.text
        d = r.json()
        s = await submit(c, "worker-a", d["id"])
        assert s["status"] == "submitted"
        box = await get(c, "acct-a", "/api/receipts/inbox")
        row = next(i for i in box["items"] if i["id"] == d["id"])
        assert row["can_approve"] is False                        # нужна е сума и ред
        r = await approve(c, d["id"])
        assert r.status_code == 409
        assert await project_cost(op, PRJX) == 0
    run(monkeypatch, backend, mode, scenario)


def test_12_return_and_reject_leave_no_cost_and_no_debt(monkeypatch, backend, mode):
    async def scenario(c, op):
        a = await draft(c, "worker-a")
        await submit(c, "worker-a", a["id"])
        r = await c.post("/api/receipts/%s/return" % a["id"], headers=hdr("acct-a"), json={})
        assert r.status_code in (400, 422)                        # причина е задължителна
        r = await c.post("/api/receipts/%s/return" % a["id"], headers=hdr("acct-a"),
                         json={"reason": "цената е неясна"})
        assert r.status_code == 200
        mine = await get(c, "worker-a", "/api/receipts/my")
        assert any(i.get("return_reason") == "цената е неясна" for i in mine["items"])
        b = await draft(c, "worker-a")
        await submit(c, "worker-a", b["id"])
        r = await c.post("/api/receipts/%s/reject" % b["id"], headers=hdr("acct-a"),
                         json={"reason": "не е за фирмата"})
        assert r.status_code == 200
        assert await project_cost(op, PRJX) == 0
        rep = (await get(c, "worker-a", "/api/accountable/my"))["report"]
        assert not rep or rep["company_owes"] == 0
        assert (await approve(c, b["id"])).status_code in (409, 422)    # отказан не се одобрява
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ роли и tenant
def test_13_roles_and_tenant_isolation(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "worker-a")
        await submit(c, "worker-a", d["id"])
        for who in ("worker-a", "tech-a", "viewer-a", "w1"):
            assert (await c.get("/api/receipts/inbox", headers=hdr(who))).status_code == 403, who
        # чужд работник/друга фирма
        assert (await c.get("/api/receipts/" + d["id"], headers=hdr("w1"))).status_code in (403, 404)
        assert (await c.get("/api/receipts/" + d["id"], headers=hdr("admin-b"))).status_code == 404
        assert (await approve(c, d["id"], who="admin-b")).status_code in (403, 404)
        assert (await c.post("/api/accountable/issue", headers=hdr("worker-a"), json={
            "holder_user_id": "worker-a", "amount": 10, "from_account_id": CASH_A})).status_code == 403
        assert (await c.get("/api/accountable/accounts", headers=hdr("worker-a"))).status_code == 403
        # бон за обект на друга фирма
        r = await c.post("/api/receipts", headers=hdr("worker-a"), json={
            "document_type": "cash_receipt", "paid_with": "own", "media_id": "media-1",
            "currency": "EUR", "lines": [line(allocations=[proj("prj-b", 10)])]})
        if r.status_code == 201:                     # чернова е позволена; изпращането — не
            s = await c.post("/api/receipts/%s/submit" % r.json()["id"], headers=hdr("worker-a"))
            assert s.status_code in (400, 404, 422), s.text
        else:
            assert r.status_code in (400, 404, 422), r.text
        assert await project_cost(op, PRJX) == 0
    run(monkeypatch, backend, mode, scenario)


def test_14_bad_numbers_are_4xx_never_500(monkeypatch, backend, mode):
    async def scenario(c, op):
        for bad in (dict(qty=0), dict(qty=-3), dict(price=-1), dict(qty=1e308, price=1e308),
                    dict(qty="abc"), dict(price="x")):
            kw = dict(qty=1, price=10, allocations=[proj(PRJX, 1)])
            kw.update({k: v for k, v in bad.items()})
            r = await c.post("/api/receipts", headers=hdr("worker-a"), json={
                "document_type": "cash_receipt", "paid_with": "own", "media_id": "media-1",
                "lines": [line(**kw)]})
            if r.status_code == 201:                                   # прието → не може да се одобри глупост
                s = await c.post("/api/receipts/%s/submit" % r.json()["id"], headers=hdr("worker-a"))
                assert s.status_code < 500, (bad, s.text)
            else:
                assert 400 <= r.status_code < 500, (bad, r.status_code, r.text)
        assert await op.invoices.count_documents({"source_intake_id": {"$exists": True},
                                                  "status": {"$in": ["Sent", "Paid"]}}) == 0
    run(monkeypatch, backend, mode, scenario)


# ═══════════════════════════════════════════ В5 — техникът и своите покупки
def test_15_technician_own_purchase_self_confirmed_office_still_approves(monkeypatch, backend, mode):
    async def scenario(c, op):
        d = await draft(c, "tech-a", paid_with="accountable",
                        lines=[line(qty=2, price=50, allocations=[proj(PRJ1, 2)])])
        s = await submit(c, "tech-a", d["id"])
        assert {x["status"] for x in s["checks"]} == {"self_confirmed"}
        assert s["status"] == "submitted"                         # не е одобрено само
        assert (await approve(c, d["id"], who="tech-a")).status_code == 403
        assert (await approve(c, d["id"])).status_code == 201
        assert await project_cost(op, PRJ1) == 100.0
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.xfail(strict=True, reason="BOT3-01")
def test_16_viewer_cannot_create_a_receipt(monkeypatch, backend, mode):
    """Viewer (само четене) не пише. API-документът казва «всеки» — но Viewer не е купувач."""
    async def scenario(c, op):
        r = await c.post("/api/receipts", headers=hdr("viewer-a"), json={"paid_with": "own"})
        assert r.status_code == 403, r.status_code
    run(monkeypatch, backend, mode, scenario)


@pytest.mark.xfail(strict=True, reason="BOT3-07")
def test_17_bgn_receipt_is_converted_or_refused_not_counted_as_euro(monkeypatch, backend, mode):
    """API-документът допуска валута EUR/BGN. 195,58 BGN = 100 € (курс 1,95583). Днес разходът по
    обекта и плащането броят 195,58 «€» — валутата се пази, но нищо не се преобразува."""
    async def scenario(c, op):
        r = await c.post("/api/receipts", headers=hdr("worker-a"), json={
            "document_type": "cash_receipt", "paid_with": "own", "media_id": "media-1",
            "currency": "BGN", "lines": [line(qty=1, price=195.583, vat=0, allocations=[proj(PRJX, 1)])]})
        if r.status_code != 201:
            return                                         # отказано отначало — приемливо
        s = await c.post("/api/receipts/%s/submit" % r.json()["id"], headers=hdr("worker-a"))
        if s.status_code >= 400:
            return                                         # отказано при изпращане — приемливо
        assert (await approve(c, r.json()["id"])).status_code == 201
        assert abs(await project_cost(op, PRJX) - 100.0) < 0.05
    run(monkeypatch, backend, mode, scenario)


def test_18_bank_payment_stays_an_open_supplier_invoice_no_payment_written(monkeypatch, backend, mode):
    """Р196(2): 🏦 по банка → разходът влиза по обекта, фактурата към доставчика остава неплатена
    (задължение към доставчика, не към човека); никакво плащане не се записва."""
    async def scenario(c, op):
        d = await draft(c, "acct-a", paid_with="bank", document_type="invoice", supplier_name="Склад ЕООД",
                        receipt_no="F-18", lines=[line(qty=1, price=200, allocations=[proj(PRJX, 1)])])
        await submit(c, "acct-a", d["id"])
        assert (await approve(c, d["id"], who="admin-a")).status_code == 201
        inv = await op.invoices.find_one({"source_intake_id": d["id"]}, {"_id": 0})
        assert inv["status"] not in ("Paid", "Draft"), inv["status"]
        assert inv.get("paid_amount", 0) == 0 and inv["total"] == 240.0
        assert await op.finance_payments.count_documents({"receipt_id": d["id"]}) == 0
        assert await project_cost(op, PRJX) == 200.0
        # нищо не се дължи на човека
        acc = await account_of(op, "acct-a")
        assert acc is None or (await get(c, "acct-a", "/api/accountable/my"))["report"]["company_owes"] == 0
    run(monkeypatch, backend, mode, scenario)
