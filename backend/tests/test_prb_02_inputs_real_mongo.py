"""
Р169 / Етап А, PR-B — the input fixes through the WHOLE application on real MongoDB.

№7 (FLOW-020, FLOW-038 §8, D-12) — OCR intake:
  * a PDF with a text layer -> processed, its fields read, confidence > 0;
  * a photo -> 201, empty fields, confidence 0, the manual-entry warning;
  * forbidden: another tenant's media id -> 404, nothing written there.

№11 (FLOW-015) — /pulse/today:
  * a project created later the same day gets its pulse on the next visit;
  * a pulse older than 30 minutes is regenerated in place (still one row a site/day);
  * a fresh pulse is not regenerated;
  * forbidden: another tenant never sees these pulses; a non-finance role gets no money.

Disposable LOCAL replica set, the ST-01 synthetic tenants A and B, real logins/JWTs; the
child process writes one JSON of observations and each test checks one rule.

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27021/?directConnection=true&replicaSet=rs0' \\
        PYTHONPATH=. pytest tests/test_prb_02_inputs_real_mongo.py -q --noconftest -rs
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

BACKEND = Path(__file__).resolve().parent.parent
DB_PREFIX_OP, DB_PREFIX_SYS = "prbtest_op_", "prbtest_sys_"
SYNTH_PASSWORD = "PRB02-Synthetic-Pass-2026!"     # synthetic users of a scratch database
ROLE_KEYS = ("owner", "accountant", "viewer")


def _pm01():
    spec = importlib.util.spec_from_file_location(
        "prb02_pm01_helpers", Path(__file__).resolve().parent / "test_pm_01_permission_matrix.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _pdf_with_text(lines):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for line in lines:
        c.drawString(72, y, line)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


def _png():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), (200, 200, 200)).save(buf, format="PNG")
    return buf.getvalue()


# ═══════════════════════════════════════════════════════════════════ harness (child)
def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX_OP) and sys_name.startswith(DB_PREFIX_SYS)
    pm = _pm01()
    import server
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient

    app = server.app
    app.router.on_startup.clear()
    app.router.on_shutdown.clear()
    seed_mod = pm._load_seed()
    obs: Dict[str, Any] = {}

    with TestClient(app, raise_server_exceptions=False) as tc:
        client = tc.portal.call(lambda: pm._make_client(mongo_url))
        op_db = client[op_name]
        report = tc.portal.call(lambda: seed_mod.seed(client[op_name], client[sys_name],
                                                      SYNTH_PASSWORD))
        fx: Dict[str, Any] = {}
        for t in report["tenants"]:
            fx[t["key"]] = {"tenant_id": t["tenant_id"], "project_id": t["project_id"],
                            "users": {u["key"]: u for u in t["users"]}}
        tokens: Dict[tuple, str] = {}
        for tkey in ("A", "B"):
            for key in ROLE_KEYS:
                r = tc.post("/api/auth/login", json={
                    "email": fx[tkey]["users"][key]["email"], "password": SYNTH_PASSWORD})
                assert r.status_code == 200, (tkey, key, r.status_code, r.text[:200])
                tokens[(tkey, key)] = r.json()["token"]
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
        A, B = fx["A"], fx["B"]
        obs["fx"] = {k: {"tenant_id": v["tenant_id"], "project_id": v["project_id"]}
                     for k, v in fx.items()}

        def q(fn):
            return tc.portal.call(fn)

        def call(method, url, role="owner", tkey="A", **kw):
            headers = {"Authorization": "Bearer " + tokens[(tkey, role)],
                       "Idempotency-Key": uuid.uuid4().hex}
            resp = tc.request(method, url, headers=headers, **kw)
            try:
                body = resp.json()
            except Exception:                                   # noqa: BLE001
                body = resp.text[:300]
            return {"status": resp.status_code, "body": body}

        def count(coll, flt):
            return q(lambda: op_db[coll].count_documents(flt))

        # ── №7 OCR ───────────────────────────────────────────────────
        pdf = call("POST", "/api/ocr-invoice/upload", files={"file": (
            "invoice.pdf", _pdf_with_text(["Invoice No 0000123456", "Date 05.12.2026",
                                           "Total: 1500.00 EUR"]), "application/pdf")})
        obs["ocr_pdf"] = pdf
        png = call("POST", "/api/ocr-invoice/upload",
                   files={"file": ("photo.png", _png(), "image/png")})
        obs["ocr_png"] = png
        media_a = (png["body"] or {}).get("media_id") if isinstance(png["body"], dict) else None
        before_b = count("ocr_invoice_intake", {"org_id": B["tenant_id"]})
        obs["ocr_cross_tenant"] = call("POST", "/api/ocr-invoice/from-media", tkey="B",
                                       json={"media_id": media_a})
        obs["ocr_cross_tenant"]["b_intakes_delta"] = \
            count("ocr_invoice_intake", {"org_id": B["tenant_id"]}) - before_b
        obs["ocr_own_media"] = call("POST", "/api/ocr-invoice/from-media",
                                    json={"media_id": media_a})

        # ── №11 pulse ────────────────────────────────────────────────
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        PA = A["project_id"]

        def pulse_rows(site):
            return q(lambda: op_db.site_pulses.find(
                {"org_id": A["tenant_id"], "site_id": site, "date": today},
                {"_id": 0, "generated_at": 1, "id": 1}).to_list(10))

        def sites(res):
            body = res["body"] if isinstance(res["body"], dict) else {}
            return sorted(p.get("site_id") for p in body.get("items") or [])

        first = call("GET", "/api/pulse/today")
        obs["pulse_first"] = {"status": first["status"], "sites": sites(first),
                              "rows": len(pulse_rows(PA))}

        new_pid = "prb-new-" + uuid.uuid4().hex[:8]
        q(lambda: op_db.projects.insert_one({
            "id": new_pid, "org_id": A["tenant_id"], "code": "PRB-NEW", "name": "PRB нов обект",
            "status": "Active", "type": "Construction",
            "created_at": datetime.now(timezone.utc).isoformat()}))
        second = call("GET", "/api/pulse/today")
        obs["pulse_new_project"] = {"status": second["status"], "sites": sites(second),
                                    "new_pid": new_pid, "new_rows": len(pulse_rows(new_pid))}

        fresh_before = pulse_rows(PA)[0]["generated_at"]
        third = call("GET", "/api/pulse/today")
        obs["pulse_fresh"] = {"status": third["status"], "before": fresh_before,
                              "after": pulse_rows(PA)[0]["generated_at"]}

        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        q(lambda: op_db.site_pulses.update_one(
            {"org_id": A["tenant_id"], "site_id": PA, "date": today},
            {"$set": {"generated_at": old}}))
        id_before = pulse_rows(PA)[0]["id"]
        fourth = call("GET", "/api/pulse/today")
        rows = pulse_rows(PA)
        obs["pulse_stale"] = {"status": fourth["status"], "old": old, "rows": len(rows),
                              "after": rows[0]["generated_at"], "id_before": id_before,
                              "id_after": rows[0]["id"]}

        other = call("GET", "/api/pulse/today", tkey="B")
        obs["pulse_other_tenant"] = {"status": other["status"], "sites": sites(other),
                                     "a_sites": [PA, new_pid]}
        viewer = call("GET", "/api/pulse/today", role="viewer")
        items = (viewer["body"] or {}).get("items") if isinstance(viewer["body"], dict) else []
        obs["pulse_viewer"] = {"status": viewer["status"], "count": len(items or []),
                               "money": [p.get("total_labor_cost") for p in items or []]}
        client.close()

    out_json.write_text(json.dumps(obs, ensure_ascii=False, indent=1, sort_keys=True,
                                   default=str), encoding="utf-8")
    return obs


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 900) -> None:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX_OP + suffix, DB_PREFIX_SYS + suffix
    env = pm.child_env(mongo_url, op_name, sys_name)
    env["JWT_SECRET"] = "prb02-local-" + uuid.uuid4().hex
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
    parser = argparse.ArgumentParser(description="PR-B (Р169) input fixes harness")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--mongo-url", default=os.environ.get("W0_03_REAL_MONGO_URL", ""))
    parser.add_argument("--out-json", required=True)
    args = parser.parse_args(argv)
    if not args.mongo_url:
        print("no --mongo-url and no W0_03_REAL_MONGO_URL", file=sys.stderr)
        return 2
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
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


pytestmark = pytest.mark.skipif(bool(_real_refusal()), reason=_real_refusal() or "ok")


@pytest.fixture(scope="module")
def obs(tmp_path_factory):
    out = tmp_path_factory.mktemp("prb02") / "results.json"
    run_in_child(os.environ["W0_03_REAL_MONGO_URL"], out)
    return json.loads(out.read_text(encoding="utf-8"))


MANUAL = "Ръчно въвеждане"


# ── №7 OCR ──────────────────────────────────────────────────────────────────
def test_ocr_text_pdf_is_read(obs):
    o = obs["ocr_pdf"]
    assert o["status"] == 201, o
    b = o["body"]
    assert b["status"] == "processed" and b["confidence_score"] > 0
    assert b["detected_data"]["invoice_number"] == "0000123456"
    assert b["detected_data"]["total_amount"] == 1500.0
    assert b["detected_data"]["extraction_method"] == "pdf_text"


def test_ocr_photo_is_manual_entry_with_zero_confidence(obs):
    o = obs["ocr_png"]
    assert o["status"] == 201, o
    b = o["body"]
    assert b["status"] == "uploaded" and b["confidence_score"] == 0
    assert any(w.startswith(MANUAL) for w in b["warnings"])
    d = b["detected_data"]
    assert d["raw_text"] == "" and d["invoice_number"] is None and d["total_amount"] is None


def test_ocr_own_media_again_is_manual_entry(obs):
    o = obs["ocr_own_media"]
    assert o["status"] == 201, o
    assert o["body"]["confidence_score"] == 0


def test_forbidden_ocr_from_another_tenants_media_writes_nothing(obs):
    o = obs["ocr_cross_tenant"]
    assert o["status"] == 404, o
    assert o["b_intakes_delta"] == 0


# ── №11 pulse ───────────────────────────────────────────────────────────────
def test_pulse_today_covers_the_project(obs):
    o = obs["pulse_first"]
    assert o["status"] == 200 and obs["fx"]["A"]["project_id"] in o["sites"]
    assert o["rows"] == 1


def test_a_project_created_later_today_gets_its_pulse(obs):
    o = obs["pulse_new_project"]
    assert o["status"] == 200
    assert o["new_pid"] in o["sites"] and o["new_rows"] == 1


def test_a_fresh_pulse_is_not_regenerated(obs):
    o = obs["pulse_fresh"]
    assert o["status"] == 200 and o["after"] == o["before"]


def test_a_stale_pulse_is_regenerated_in_place(obs):
    o = obs["pulse_stale"]
    assert o["status"] == 200
    assert o["after"] > o["old"]
    assert o["rows"] == 1 and o["id_after"] == o["id_before"]


def test_forbidden_another_tenant_never_sees_these_pulses(obs):
    o = obs["pulse_other_tenant"]
    assert o["status"] == 200
    assert not set(o["a_sites"]) & set(o["sites"])


def test_forbidden_a_non_finance_role_gets_no_money(obs):
    o = obs["pulse_viewer"]
    assert o["status"] == 200 and o["count"] >= 2
    assert all(v is None for v in o["money"]), o


if __name__ == "__main__":
    sys.exit(main())
