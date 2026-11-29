"""
FIX-SEC-06 — EUR labels on EUR amounts; the OCR never invents a currency.

Resolved by the written rules (docs/ops/FIXES_2026-11-16.md, "Въпросите от FIX-SEC-05"):

1. Offers and reports are in EUR. The fixed "лв." / "BGN" LABELS on EUR amounts become
   "€" / "EUR": the company-finance export (XLSX + PDF), the cash-flow headline, the offer
   PDF / XLSX and invoice PDF fallbacks for a document without a currency, the offer Excel
   import default, the project dashboard invoice fallback and the technician photo invoice.
   No amount is converted — only the label of an amount that is already EUR changes.
2. OCR invoice: when the text shows neither "лв"/BGN nor "€"/EUR (or shows both), the
   currency stays empty (None) and the approval (the step that creates the expense) is
   refused until a human picks it at review. A text that shows one currency is detected.

The real-Mongo part (whole application, ST-01 tenants A and B, real logins) runs on a
disposable LOCAL replica set:

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27391/?directConnection=true&replicaSet=rs0' \\
        PYTHONPATH=. pytest tests/test_sec_06_eur_labels_ocr.py -q --noconftest -rs
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
DB_PREFIX_OP, DB_PREFIX_SYS = "sec06test_op_", "sec06test_sys_"
SYNTH_PASSWORD = "SEC06-Synthetic-Pass-2026!"   # synthetic users of a scratch database


def _pm01():
    spec = importlib.util.spec_from_file_location(
        "sec06_pm01_helpers", Path(__file__).resolve().parent / "test_pm_01_permission_matrix.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _Capture:
    """Records every string handed to reportlab Table / Paragraph (the PDF is compressed)."""

    def __init__(self):
        self.texts: List[str] = []

    def install(self, monkeypatch_setattr):
        import reportlab.platypus as rp
        orig_table, orig_par = rp.Table, rp.Paragraph
        cap = self

        def table(data, *a, **k):
            for row in data:
                for cell in row:
                    cap.texts.append(cell if isinstance(cell, str)
                                     else getattr(cell, "text", str(cell)))
            return orig_table(data, *a, **k)

        def paragraph(text, *a, **k):
            cap.texts.append(str(text))
            return orig_par(text, *a, **k)

        monkeypatch_setattr(rp, "Table", table)
        monkeypatch_setattr(rp, "Paragraph", paragraph)
        return self


def _xlsx_texts(content: bytes) -> List[str]:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content))
    return [str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row
            if c.value is not None]


# ═══════════════════════════════════════════════════════════════════ DB-free
EXPORT_ARGS = dict(org_name="Org", year=2026, month=11, month_name="Ноември",
                   weekly_list=[{"label": "С1", "date_range": "x", "income": 100.0,
                                 "expenses": 40.0}],
                   total_income=100.0, total_expenses=40.0, net_balance=60.0,
                   expense_breakdown={"invoices": 40.0, "cash": 0, "overhead": 0,
                                      "payroll": 0, "bonus": 0},
                   generated_at="2026-11-29 10:00:00 UTC")


def test_finance_export_xlsx_labels_are_eur():
    from app.routes import reports
    resp = asyncio.run(reports.generate_xlsx_export(**EXPORT_ARGS))
    texts = _xlsx_texts(resp.body)
    assert "100.00 €" in texts and "40.00 €" in texts and "60.00 €" in texts
    assert "Сума (€)" in texts
    assert not [t for t in texts if "лв" in t]


def test_finance_export_pdf_labels_are_eur(monkeypatch):
    from app.routes import reports
    cap = _Capture().install(monkeypatch.setattr)
    asyncio.run(reports.generate_pdf_export(**EXPORT_ARGS))
    assert "100.00 €" in cap.texts and "60.00 €" in cap.texts and "Сума (€)" in cap.texts
    assert not [t for t in cap.texts if "лв" in t]


def test_cashflow_headline_is_eur():
    from app.services.cashflow_forecast import _build_headline
    risk = _build_headline("risk", 0, 0, 1200.4, None, 3, 30)
    crit = _build_headline("critical", 0, 0, 1200.4, None, 3, 30)
    assert "1200 €" in risk and "1200 €" in crit
    assert "лв" not in risk + crit


@pytest.mark.parametrize("text,expected", [
    ("Фирма ЕООД\nФактура № 12345\nОбщо: 1500.00\nДДС: 250.00", None),
    ("Firma Test EOOD\nFaktura No 12345\nObshto: 1500.00 lv", None),   # latin "lv": not read
    ("Фирма ЕООД\nОбщо: 1500.00 лв.\nДДС: 250.00", "BGN"),
    ("Фирма ЕООД\nОбщо: 1500.00 лева", "BGN"),
    ("Firma\nTotal: 1500.00 BGN", "BGN"),
    ("Фирма ЕООД\nОбщо: 766.94 €", "EUR"),
    ("Firma\nTotal: 766.94 EUR", "EUR"),
    ("Общо: 1500.00 лв. / 766.94 €", None),                              # both: ambiguous
    ("Пловдив, ул. Славянска 3\nОбщо: 10.00", None),                      # "лв" inside a word
])
def test_ocr_currency_only_from_the_text(text, expected):
    from app.services.ocr_invoice import parse_invoice_fields
    assert parse_invoice_fields(text)["currency"] == expected


def test_ocr_empty_text_has_no_currency():
    from app.services.ocr_invoice import parse_invoice_fields
    assert parse_invoice_fields("")["currency"] is None


SOURCE_CHECKS = [
    ("app/routes/offers.py", r'offer\.get\("currency",\s*"BGN"\)'),
    ("app/routes/offers.py", r'data\.get\("currency",\s*"BGN"\)'),
    ("app/routes/finance.py", r"invoice\.get\(['\"]currency['\"],\s*['\"]BGN['\"]\)"),
    ("app/routes/projects.py", r'inv\.get\("currency",\s*"BGN"\)'),
    ("app/routes/technician.py", r'"currency":\s*"BGN"'),
    ("app/routes/ocr_invoice.py", r'"BGN"'),
    ("app/routes/reports.py", r"лв"),
    ("app/services/cashflow_forecast.py", r"лв"),
]


@pytest.mark.parametrize("path,pattern", SOURCE_CHECKS)
def test_no_bgn_label_left(path, pattern):
    assert not re.search(pattern, (BACKEND / path).read_text(encoding="utf-8")), path


# ═══════════════════════════════════════════════════════════════════ harness (child)
def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX_OP) and sys_name.startswith(DB_PREFIX_SYS)
    pm = _pm01()
    import server
    from fastapi.testclient import TestClient

    app = server.app
    app.router.on_startup.clear()
    app.router.on_shutdown.clear()
    seed_mod = pm._load_seed()
    obs: Dict[str, Any] = {}
    cap = _Capture().install(setattr)

    with TestClient(app, raise_server_exceptions=False) as tc:
        client = tc.portal.call(lambda: pm._make_client(mongo_url))
        op_db = client[op_name]
        report = tc.portal.call(lambda: seed_mod.seed(client[op_name], client[sys_name],
                                                      SYNTH_PASSWORD))
        fx: Dict[str, Any] = {}
        for t in report["tenants"]:
            fx[t["key"]] = {"tenant_id": t["tenant_id"], "project_id": t["project_id"],
                            "users": {u["key"]: u for u in t["users"]}}
        tokens: Dict[str, str] = {}
        for tkey in ("A", "B"):
            r = tc.post("/api/auth/login", json={
                "email": fx[tkey]["users"]["owner"]["email"], "password": SYNTH_PASSWORD})
            assert r.status_code == 200, (tkey, r.status_code, r.text[:200])
            tokens[tkey] = r.json()["token"]
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
        A, B = fx["A"]["tenant_id"], fx["B"]["tenant_id"]
        PA = fx["A"]["project_id"]

        def q(fn):
            return tc.portal.call(fn)

        def raw(method, url, tkey="A", **kw):
            headers = {"Authorization": "Bearer " + tokens[tkey],
                       "Idempotency-Key": uuid.uuid4().hex}
            return tc.request(method, url, headers=headers, **kw)

        def call(method, url, tkey="A", **kw):
            resp = raw(method, url, tkey, **kw)
            try:
                body = resp.json()
            except Exception:                                   # noqa: BLE001
                body = resp.text[:300]
            return {"status": resp.status_code, "body": body}

        def rows(coll, flt):
            return q(lambda: op_db[coll].find(flt, {"_id": 0}).to_list(500))

        now = "2026-11-20T10:00:00+00:00"
        # ── 1. offer / invoice without a currency field (legacy rows): exports say EUR ──
        q(lambda: op_db.offers.insert_one({
            "id": "sec06-offer", "org_id": A, "project_id": PA, "offer_no": "OF-SEC06",
            "title": "t", "offer_type": "main", "status": "Draft", "version": 1,
            "vat_percent": 20, "subtotal": 100.0, "vat_amount": 20.0, "total": 120.0,
            "lines": [{"id": "l1", "activity_name": "Мазилка", "unit": "m2", "qty": 1,
                       "material_unit_cost": 40.0, "labor_unit_cost": 60.0,
                       "line_material_cost": 40.0, "line_labor_cost": 60.0,
                       "line_total": 100.0, "sort_order": 0}],
            "created_at": now, "updated_at": now}))
        q(lambda: op_db.invoices.insert_one({
            "id": "sec06-inv", "org_id": A, "project_id": PA, "direction": "Issued",
            "invoice_no": "INV-SEC06", "status": "Sent", "issue_date": "2026-11-10",
            "due_date": "2026-11-20", "vat_percent": 20, "subtotal": 100.0,
            "vat_amount": 20.0, "total": 120.0, "paid_amount": 0, "remaining_amount": 120.0,
            "lines": [{"description": "Мазилка", "unit": "m2", "qty": 1, "unit_price": 100.0,
                       "line_total": 100.0}],
            "created_at": now, "updated_at": now}))
        r = raw("GET", "/api/offers/sec06-offer/xlsx")
        obs["offer_xlsx"] = {"status": r.status_code,
                             "texts": _xlsx_texts(r.content) if r.status_code == 200 else []}
        cap.texts.clear()
        obs["offer_pdf_status"] = raw("GET", "/api/offers/sec06-offer/pdf").status_code
        obs["offer_pdf_texts"] = list(cap.texts)
        cap.texts.clear()
        obs["invoice_pdf_status"] = raw("GET", "/api/finance/invoices/sec06-inv/pdf").status_code
        obs["invoice_pdf_texts"] = list(cap.texts)
        dash = call("GET", "/api/projects/%s/dashboard" % PA)
        obs["dashboard_status"] = dash["status"]
        card = (dash["body"].get("invoices") or {}) if isinstance(dash["body"], dict) else {}
        obs["dashboard_invoice"] = [i for i in card.get("invoices", [])
                                    if i.get("id") == "sec06-inv"]

        # ── 2. company finance export (XLSX + PDF) ──
        r = raw("GET", "/api/reports/company-finance-export",
                params={"year": 2026, "month": 11, "format": "xlsx"})
        obs["fin_xlsx"] = {"status": r.status_code,
                           "texts": _xlsx_texts(r.content) if r.status_code == 200 else []}
        cap.texts.clear()
        obs["fin_pdf_status"] = raw("GET", "/api/reports/company-finance-export",
                                    params={"year": 2026, "month": 11,
                                            "format": "pdf"}).status_code
        obs["fin_pdf_texts"] = list(cap.texts)

        # ── 3. offer Excel import without a currency -> EUR ──
        imp = call("POST", "/api/offers/import-confirm", json={
            "project_id": PA, "title": "Импорт SEC-06", "file_name": "x.xlsx",
            "lines": [{"description": "Боя", "unit": "m2", "qty": 2,
                       "material_price": 5, "labor_price": 7}]})
        obs["import"] = {"status": imp["status"]}
        if imp["status"] == 201:
            obs["import"]["stored"] = rows("offers", {"id": imp["body"]["id"]})[0]["currency"]

        # ── 4. technician photo invoice -> pending expense in EUR ──
        ph = call("POST", "/api/technician/photo-invoice",
                  files={"file": ("sec06.jpg", b"\xff\xd8sec06", "image/jpeg")},
                  data={"project_id": PA, "description": "SEC-06", "amount": "12.5"})
        obs["photo"] = {"status": ph["status"]}
        if ph["status"] == 201:
            obs["photo"]["currency"] = rows("pending_expenses",
                                            {"id": ph["body"]["expense_id"]})[0]["currency"]
            media = rows("media_files", {"id": ph["body"]["media_id"]})
            for m in media:                                        # the scratch upload
                p = Path("/app/backend/uploads") / m["stored_filename"]
                if p.exists():
                    p.unlink()

        # ── 5. OCR intake: no currency in the text -> empty; approval refused until picked ──
        from app.services.ocr_invoice import parse_invoice_fields
        detected = parse_invoice_fields("Фирма ЕООД\nФактура № 12345\nОбщо: 1500.00\n")
        obs["ocr_detected_currency"] = detected.get("currency", "absent")

        def intake(iid, org, det):
            q(lambda: op_db.ocr_invoice_intake.insert_one({
                "id": iid, "org_id": org, "project_id": None, "media_id": None,
                "status": "processed", "file_name": "f.txt", "detected_data": det,
                "reviewed_data": None, "confidence_score": 0.6, "warnings": [],
                "created_by": "x", "created_at": now, "updated_at": now}))

        intake("sec06-ocr-none", A, dict(detected))
        base_review = {"supplier_name": "Фирма ЕООД", "invoice_number": "12345",
                       "total_amount": 1500.0}
        obs["rev_no_cur"] = call("PUT", "/api/ocr-invoice/sec06-ocr-none/review",
                                 json=dict(base_review))
        obs["rev_empty_cur"] = call("PUT", "/api/ocr-invoice/sec06-ocr-none/review",
                                    json={**base_review, "currency": ""})
        obs["appr_no_cur"] = call("PUT", "/api/ocr-invoice/sec06-ocr-none/approve")
        obs["expenses_after_refusal"] = len(rows("pending_expenses", {"media_id": None,
                                                                      "org_id": A}))
        obs["rev_bad_cur"] = call("PUT", "/api/ocr-invoice/sec06-ocr-none/review",
                                  json={**base_review, "currency": "usd"})
        obs["rev_eur"] = call("PUT", "/api/ocr-invoice/sec06-ocr-none/review",
                              json={**base_review, "currency": "eur"})
        obs["appr_b"] = call("PUT", "/api/ocr-invoice/sec06-ocr-none/approve", tkey="B")
        obs["appr_eur"] = call("PUT", "/api/ocr-invoice/sec06-ocr-none/approve")
        obs["exp_eur"] = rows("pending_expenses", {"org_id": A, "description": {
            "$regex": "^OCR: "}})
        # a detected BGN invoice keeps BGN once the reviewer keeps it
        intake("sec06-ocr-bgn", A, parse_invoice_fields("Фирма ЕООД\nОбщо: 1500.00 лв.\n"))
        obs["bgn_detected"] = rows("ocr_invoice_intake",
                                   {"id": "sec06-ocr-bgn"})[0]["detected_data"]["currency"]
        call("PUT", "/api/ocr-invoice/sec06-ocr-bgn/review",
             json={**base_review, "invoice_number": "B1", "currency": "BGN"})
        obs["appr_bgn"] = call("PUT", "/api/ocr-invoice/sec06-ocr-bgn/approve")
        obs["exp_bgn"] = rows("pending_expenses", {"org_id": A,
                                                   "description": {"$regex": "#B1$"}})
        obs["b_expenses"] = rows("pending_expenses", {"org_id": B})
        client.close()

    out_json.write_text(json.dumps(obs, ensure_ascii=False, indent=1, sort_keys=True,
                                   default=str), encoding="utf-8")
    return obs


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 900) -> None:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX_OP + suffix, DB_PREFIX_SYS + suffix
    env = pm.child_env(mongo_url, op_name, sys_name)
    env["JWT_SECRET"] = "sec06-local-" + uuid.uuid4().hex
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child",
           "--mongo-url", mongo_url, "--out-json", str(out_json)]
    try:
        subprocess.run(cmd, cwd=str(BACKEND), timeout=timeout, check=True, env=env)
    finally:
        import pymongo
        c = pymongo.MongoClient(mongo_url, serverSelectionTimeoutMS=5000)
        for name in (op_name, sys_name):
            assert name.startswith((DB_PREFIX_OP, DB_PREFIX_SYS))
            c.drop_database(name)
        c.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="SEC-06 harness")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--mongo-url", default=os.environ.get("W0_03_REAL_MONGO_URL", ""))
    parser.add_argument("--out-json", required=True)
    args = parser.parse_args(argv)
    if not args.mongo_url:
        print("no --mongo-url and no W0_03_REAL_MONGO_URL", file=sys.stderr)
        return 2
    _pm01()._check_local(args.mongo_url)
    if args.child:
        run_harness(args.mongo_url, Path(args.out_json))
    else:
        run_in_child(args.mongo_url, Path(args.out_json))
    return 0


# ═══════════════════════════════════════════════════════════════════ real-Mongo tests
def _real_refusal() -> str:
    try:
        return _pm01()._real_refusal()
    except Exception as exc:                                   # noqa: BLE001
        return "refused: %s" % exc


real_mongo = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")


@pytest.fixture(scope="module")
def obs(tmp_path_factory):
    out = tmp_path_factory.mktemp("sec06") / "results.json"
    run_in_child(os.environ["W0_03_REAL_MONGO_URL"], out)
    return json.loads(out.read_text(encoding="utf-8"))


def _no_bgn(texts):
    return not [t for t in texts if "BGN" in t or "лв" in t]


@real_mongo
def test_offer_xlsx_without_currency_says_eur(obs):
    texts = obs["offer_xlsx"]["texts"]
    assert obs["offer_xlsx"]["status"] == 200
    i = texts.index("Валута:")
    assert texts[i + 1] == "EUR" and _no_bgn(texts)


@real_mongo
def test_offer_pdf_without_currency_says_eur(obs):
    assert obs["offer_pdf_status"] == 200
    assert "120.00 EUR" in obs["offer_pdf_texts"] and _no_bgn(obs["offer_pdf_texts"])


@real_mongo
def test_invoice_pdf_without_currency_says_eur(obs):
    texts = obs["invoice_pdf_texts"]
    assert obs["invoice_pdf_status"] == 200
    assert "120.00 EUR" in texts and any("Валута: EUR" in t for t in texts) and _no_bgn(texts)


@real_mongo
def test_project_dashboard_invoice_fallback_is_eur(obs):
    assert obs["dashboard_status"] == 200
    assert [i["currency"] for i in obs["dashboard_invoice"]] == ["EUR"]


@real_mongo
def test_company_finance_export_is_eur(obs):
    xl, pdf = obs["fin_xlsx"]["texts"], obs["fin_pdf_texts"]
    assert obs["fin_xlsx"]["status"] == 200 and obs["fin_pdf_status"] == 200
    assert "100.00 €" in xl and "Сума (€)" in xl and _no_bgn(xl)    # issued subtotal 100
    assert "100.00 €" in pdf and _no_bgn(pdf)


@real_mongo
def test_offer_import_default_is_eur(obs):
    assert obs["import"] == {"status": 201, "stored": "EUR"}


@real_mongo
def test_technician_photo_invoice_is_eur(obs):
    assert obs["photo"] == {"status": 201, "currency": "EUR"}


@real_mongo
def test_ocr_without_currency_is_empty_and_approval_refused(obs):
    assert obs["ocr_detected_currency"] is None
    assert obs["rev_no_cur"]["status"] == 200
    assert "currency" not in obs["rev_no_cur"]["body"]["reviewed_data"]
    assert obs["rev_empty_cur"]["status"] == 200
    assert "currency" not in obs["rev_empty_cur"]["body"]["reviewed_data"]
    assert obs["appr_no_cur"]["status"] == 422
    assert obs["appr_no_cur"]["body"]["detail"]["error_code"] == "OCR_CURRENCY_REQUIRED"
    assert obs["expenses_after_refusal"] == 0
    assert obs["rev_bad_cur"]["status"] == 422


@real_mongo
def test_ocr_picked_currency_is_used(obs):
    assert obs["rev_eur"]["status"] == 200
    assert obs["rev_eur"]["body"]["reviewed_data"]["currency"] == "EUR"
    assert obs["appr_b"]["status"] == 404                     # tenant B: not its intake
    assert obs["appr_eur"]["status"] == 200
    assert [(e["currency"], e["amount"]) for e in obs["exp_eur"]
            if e["description"].endswith("#12345")] == [("EUR", 1500.0)]


@real_mongo
def test_ocr_detected_bgn_is_kept(obs):
    assert obs["bgn_detected"] == "BGN"
    assert obs["appr_bgn"]["status"] == 200
    assert [e["currency"] for e in obs["exp_bgn"]] == ["BGN"]
    assert obs["b_expenses"] == []


if __name__ == "__main__":
    sys.exit(main())
