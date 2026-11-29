"""
FIX-SEC-05 — every BGN figure that feeds an EUR offer / budget is converted exactly once.

FIX-SEC-04 made the AI proposal EUR (``ai_proposal.bgn_to_eur``, 1 EUR = 1.95583 BGN).
This file covers what still fed BGN numbers into EUR screens and documents:

1. ``services/pricing_engine.py`` — the price tables (``MATERIAL_PRICES_BGN``,
   ``ONLINE_CATALOG``) and the ACTIVITY_KNOWLEDGE estimate are BGN; every agent now converts
   once, with the SAME rate constant, and marks ``currency EUR / source_currency BGN``.
   A cached ``material_prices`` document from before the fix (BGN) is stale, not served.
2. ``DEFAULT_DAILY_WAGE`` — the 200 BGN fallback is 102.26 EUR, defined once
   (``services/budget_formula.py``); the inline ``or 200`` fallbacks use it.
3. AI calibration — events / approved calibrations from before the fix were learned against
   BGN-scale AI prices. New rows carry ``price_basis``; older rows are kept but never counted,
   suggested or applied. No data migration.

No real AI call: the LLM module is replaced by a stub in-process. The real-Mongo part (whole
application, ST-01 tenants A and B, real logins) runs on a disposable LOCAL replica set:

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27351/?directConnection=true&replicaSet=rs0' \\
        PYTHONPATH=. pytest tests/test_sec_05_bgn_to_eur.py -q --noconftest -rs
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import types
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
DB_PREFIX_OP, DB_PREFIX_SYS = "sec05test_op_", "sec05test_sys_"
SYNTH_PASSWORD = "SEC05-Synthetic-Pass-2026!"   # synthetic users of a scratch database

# The stubbed model answers BGN (as the prompt asks): 19.56 лв = 10.00 €, 39.12 лв = 20.00 €.
STUB_MATERIAL_BGN, STUB_LABOR_BGN = 19.56, 39.12
STUB_MATERIAL_EUR, STUB_LABOR_EUR = 10.00, 20.00
# "грунд" with random fixed (first store, no variance):
#   agent 1 Практикер 3.99 лв -> 2.04 €;  agent 2 Зора Строй 3.59 лв -> 1.84 €;
#   ACTIVITY_KNOWLEDGE estimate 17.00 лв -> 8.69 €.  Median 2.04 € (before the fix: 3.99 "€").
GRUND_A1, GRUND_A2, GRUND_KB = 2.04, 1.84, 8.69
LEGACY_FACTOR, NEW_FACTOR = 0.51, 1.10


def _pm01():
    spec = importlib.util.spec_from_file_location(
        "sec05_pm01_helpers", Path(__file__).resolve().parent / "test_pm_01_permission_matrix.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ═══════════════════════════════════════════════════════════════════ LLM stub (no AI call)
class _StubChat:
    calls: List[Dict[str, Any]] = []

    def __init__(self, api_key=None, session_id=None, system_message=None, **_):
        self.system_message = system_message

    def with_model(self, *_a, **_k):
        return self

    async def send_message(self, message):
        _StubChat.calls.append({"user": getattr(message, "text", "")})
        return json.dumps({
            "activity_type": "Мокри процеси", "activity_subtype": "Мазилка",
            "suggested_unit": "m2",
            "material_price_per_unit": STUB_MATERIAL_BGN, "labor_price_per_unit": STUB_LABOR_BGN,
            "explanation": "stub", "related_smr": [],
            "materials": [{"name": "грунд", "unit": "л", "qty_per_unit": 0.15,
                           "category": "primary", "reason": "stub"}]}, ensure_ascii=False)


class _StubUserMessage:
    def __init__(self, text=None, **_):
        self.text = text


def install_llm_stub() -> None:
    pkg = types.ModuleType("emergentintegrations")
    llm = types.ModuleType("emergentintegrations.llm")
    chat = types.ModuleType("emergentintegrations.llm.chat")
    chat.LlmChat, chat.UserMessage = _StubChat, _StubUserMessage
    pkg.llm, llm.chat = llm, chat
    sys.modules.update({"emergentintegrations": pkg, "emergentintegrations.llm": llm,
                        "emergentintegrations.llm.chat": chat})
    os.environ["EMERGENT_LLM_KEY"] = "stub-not-a-key"


def fix_random() -> None:
    """The simulated agents pick a random store and add a random variance — fixed here."""
    import random
    random.uniform = lambda a, b: 0.0
    random.choice = lambda seq: list(seq)[0]


@pytest.fixture
def fixed_random(monkeypatch):
    import random
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)
    monkeypatch.setattr(random, "choice", lambda seq: list(seq)[0])


# ═══════════════════════════════════════════════════════════════════ pricing engine (DB-free)
def test_retail_agent_returns_eur(fixed_random):
    from app.services import pricing_engine as pe
    r = asyncio.run(pe.fetch_price_agent_1("грунд"))
    assert r["price"] == GRUND_A1                                     # 3.99 лв / 1.95583
    assert (r["currency"], r["source_currency"], r["bgn_per_eur"]) == ("EUR", "BGN", 1.95583)


def test_online_agent_returns_eur(fixed_random):
    from app.services import pricing_engine as pe
    r = asyncio.run(pe.fetch_price_agent_2("грунд"))
    assert r["price"] == GRUND_A2                                     # 3.59 лв / 1.95583
    assert r["currency"] == "EUR" and r["source_currency"] == "BGN"


def test_fallback_estimates_are_eur(fixed_random):
    from app.services import pricing_engine as pe
    assert pe._estimate_from_knowledge("грунд") == GRUND_KB           # 17.00 лв / 1.95583
    # a material not in the store tables -> estimated from ACTIVITY_KNOWLEDGE, in EUR
    r1 = asyncio.run(pe.fetch_price_agent_1("Мрежа за ъгли"))
    est = pe._estimate_from_knowledge("Мрежа за ъгли")
    if est:                                                            # present in the KB
        assert r1["price"] == est and r1["currency"] == "EUR"


def test_tables_stay_bgn_and_the_rate_is_the_fix_sec_04_one():
    """The conversion assumes BGN tables. Turning them into EUR without removing
    ``bgn_to_eur`` would convert twice — this guard fails first. One rate, one place."""
    from app.services import ai_proposal as ap
    from app.services import pricing_engine as pe
    assert pe.MATERIAL_PRICES_BGN["грунд"]["price"] == 3.80
    assert pe.MATERIAL_PRICES_BGN["грунд"]["stores"]["Практикер"] == 3.99
    assert pe.ONLINE_CATALOG["грунд"]["Зора Строй"] == 3.59
    assert pe.bgn_to_eur is ap.bgn_to_eur and pe.BGN_PER_EUR is ap.BGN_PER_EUR
    literal = re.compile(r"^[^#\n]*\b1\.9558", re.M)            # in code, not in comments
    hits = [str(p.relative_to(BACKEND)) for p in (BACKEND / "app").rglob("*.py")
            if literal.search(p.read_text(encoding="utf-8"))]
    assert hits == ["app/services/ai_proposal.py"], hits


def test_cache_document_marker():
    from app.services import pricing_engine as pe
    assert not pe.is_eur_price_doc({"median_price": 3.80})                       # legacy BGN
    assert not pe.is_eur_price_doc({"median_price": 3.80, "currency": "EUR"})    # no basis
    assert pe.is_eur_price_doc({"currency": "EUR", "price_basis": pe.MATERIAL_PRICE_BASIS})


# ═══════════════════════════════════════════════════════════════════ daily wage (DB-free)
def test_default_daily_wage_is_eur_and_defined_once():
    from app.services import budget_formula as bf
    from app.routes import activity_budgets as ab
    from app.services import expected_actual as ea
    assert bf.DEFAULT_DAILY_WAGE == 102.26                             # 200 лв / 1.95583
    assert bf.DEFAULT_DAILY_WAGE_BGN == 200 and bf.DEFAULT_DAILY_WAGE_CURRENCY == "EUR"
    assert ab.DEFAULT_DAILY_WAGE is bf.DEFAULT_DAILY_WAGE
    assert ea.DEFAULT_DAILY_WAGE is bf.DEFAULT_DAILY_WAGE


def test_budget_formula_fallback_uses_the_eur_wage():
    from app.services import budget_formula as bf
    r = bf.calculate_budget_formula_sync(1022.60, 1.0, 0)              # no wage known
    assert r["avg_daily_wage_used"] == 102.26
    assert r["planned_man_days"] == 10.0                               # was 5.11 with 200
    assert r["planned_man_hours"] == 80.0
    r = asyncio.run(bf.calculate_budget_formula(1022.60, 1.0))
    assert r["avg_daily_wage_used"] == 102.26
    # a known wage is used as it is (never converted)
    assert bf.calculate_budget_formula_sync(1000, 1.0, 200)["planned_man_days"] == 5.0


@pytest.mark.parametrize("path", ["app/routes/activity_budgets.py",
                                  "app/services/centralized_reports.py",
                                  "app/services/excel_import_v2.py",
                                  "app/services/budget_formula.py"])
def test_no_inline_200_wage_fallback_left(path):
    text = (BACKEND / path).read_text(encoding="utf-8")
    assert not re.search(r"wage[^\n]*\bor 200\b|else 200\b|WAGE = 200\b", text), path


# ═══════════════════════════════════════════════════════════════════ calibration (DB-free)
def test_calibration_basis_is_one_constant():
    from app.services import ai_proposal as ap
    from app.routes import ai_calibration as ac
    assert ap.CALIBRATION_PRICE_BASIS == "eur-sec05"
    assert ac.CURRENT_BASIS == {"price_basis": ap.CALIBRATION_PRICE_BASIS}


# ═══════════════════════════════════════════════════════════════════ harness (child)
def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX_OP) and sys_name.startswith(DB_PREFIX_SYS)
    install_llm_stub()
    fix_random()
    pm = _pm01()
    import server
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
        tokens: Dict[str, str] = {}
        for tkey in ("A", "B"):
            r = tc.post("/api/auth/login", json={
                "email": fx[tkey]["users"]["owner"]["email"], "password": SYNTH_PASSWORD})
            assert r.status_code == 200, (tkey, r.status_code, r.text[:200])
            tokens[tkey] = r.json()["token"]
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
        A, B = fx["A"]["tenant_id"], fx["B"]["tenant_id"]
        obs["fx"] = {"A": A, "B": B}

        def q(fn):
            return tc.portal.call(fn)

        def call(method, url, tkey="A", **kw):
            headers = {"Authorization": "Bearer " + tokens[tkey],
                       "Idempotency-Key": uuid.uuid4().hex}
            resp = tc.request(method, url, headers=headers, **kw)
            try:
                body = resp.json()
            except Exception:                                   # noqa: BLE001
                body = resp.text[:300]
            return {"status": resp.status_code, "body": body}

        def rows(coll, flt):
            return q(lambda: op_db[coll].find(flt, {"_id": 0}).to_list(500))

        # ── legacy rows written before the fix (BGN basis, no price_basis) ──
        old = "2026-01-15T10:00:00+00:00"
        group = {"normalized_activity_type": "Мокри процеси",
                 "normalized_activity_subtype": "Мазилка", "city": None,
                 "small_qty_flag": False}
        legacy_cal = {"id": "sec05-legacy-cal", "org_id": A, "activity_type": "Мокри процеси",
                      "activity_subtype": "Мазилка", "city": None, "small_qty": False,
                      "factor": LEGACY_FACTOR, "status": "approved", "approved_by": "x",
                      "approved_at": old, "sample_count": 10, "avg_delta": -49.0,
                      "created_at": old}
        legacy_events = [{"id": "sec05-legacy-ev-%d" % i, "org_id": A, "created_at": old,
                          "ai_total_price_per_unit": 58.68, "final_total_price": 30.0,
                          "was_manually_edited": True, "edit_delta_percent": -48.9,
                          **group} for i in range(10)]
        legacy_events.append({"id": "sec05-legacy-ev-grund", "org_id": A, "created_at": old,
                              "was_manually_edited": True, "activity_subtype": "грунд",
                              "final_material_price": 3.80})
        legacy_cache = {"org_id": A, "material_name": "грунд",
                        "material_name_normalized": "грунд", "material_category": "Грундове",
                        "unit": "л", "median_price": 3.80, "recommended_price": 3.80,
                        "prices": [{"agent_id": 1, "price": 3.80, "currency": "BGN"}],
                        "confidence": 0.8, "cached_until": "2099-01-01T00:00:00+00:00",
                        "last_refreshed_at": old, "from_cache": False}
        # the same legacy calibration in tenant B (must stay untouched by A's actions)
        q(lambda: op_db.ai_calibrations.insert_many([dict(legacy_cal),
                                                     {**legacy_cal, "id": "sec05-legacy-cal-b",
                                                      "org_id": B}]))
        q(lambda: op_db.ai_calibration_events.insert_many([dict(e) for e in legacy_events]))
        q(lambda: op_db.material_prices.insert_one(dict(legacy_cache)))
        legacy_snapshot = {
            "cal": rows("ai_calibrations", {"id": {"$in": ["sec05-legacy-cal",
                                                           "sec05-legacy-cal-b"]}}),
            "events": rows("ai_calibration_events", {"id": {"$regex": "^sec05-legacy-ev"}}),
        }

        # ── 1. pricing: the legacy BGN cache is not served; the fresh document is EUR ──
        obs["history_before"] = call("GET", "/api/pricing/history", params={"name": "грунд"})
        obs["catalog_before"] = call("GET", "/api/pricing/catalog")
        obs["material"] = call("GET", "/api/pricing/material", params={"name": "грунд"})
        obs["material_cached"] = call("GET", "/api/pricing/material", params={"name": "грунд"})
        obs["catalog_after"] = call("GET", "/api/pricing/catalog")
        obs["batch"] = call("POST", "/api/pricing/batch", json={"materials": ["шпакловка финишна"]})

        # ── 2. calibration: the legacy factor (0.51) is NOT applied to the EUR AI price ──
        item = call("POST", "/api/missing-smr", json={
            "project_id": fx["A"]["project_id"], "smr_type": "Мазилка", "qty": 10,
            "unit": "m2"})["body"]["id"]
        obs["estimate_legacy_only"] = call("POST", "/api/missing-smr/%s/ai-estimate" % item)
        obs["categories_before"] = call("GET", "/api/ai-calibration/categories")
        obs["record_edit"] = call("POST", "/api/ai-calibration/record-edit", json={
            "ai_total_price_per_unit": 30.0, "final_total_price_per_unit": 33.0,
            "ai_material_price_per_unit": 10.0, "ai_labor_price_per_unit": 20.0,
            "final_material_price_per_unit": 11.0, "final_labor_price_per_unit": 22.0,
            "normalized_activity_type": "Мокри процеси",
            "normalized_activity_subtype": "Мазилка", "city": None, "qty": 10,
            "small_qty_flag": False})
        obs["categories_after"] = call("GET", "/api/ai-calibration/categories")
        obs["approve"] = call("POST", "/api/ai-calibration/approve", json={
            "activity_type": "Мокри процеси", "activity_subtype": "Мазилка", "city": None,
            "small_qty": False, "factor": NEW_FACTOR, "sample_count": 1, "avg_delta": 10.0})
        obs["estimate_new"] = call("POST", "/api/missing-smr/%s/ai-estimate" % item)
        obs["approved_list"] = call("GET", "/api/ai-calibration/approved")
        obs["estimate_tenant_b"] = None
        item_b = call("POST", "/api/missing-smr", tkey="B", json={
            "project_id": fx["B"]["project_id"], "smr_type": "Мазилка", "qty": 10,
            "unit": "m2"})["body"]["id"]
        obs["estimate_tenant_b"] = call("POST", "/api/missing-smr/%s/ai-estimate" % item_b,
                                        tkey="B")
        # agent 3 with one EUR-basis edited event for "грунд" + the legacy one
        q(lambda: op_db.ai_calibration_events.insert_one({
            "id": "sec05-new-ev-grund", "org_id": A, "was_manually_edited": True,
            "activity_subtype": "грунд", "final_material_price": 1.94,
            "price_basis": "eur-sec05", "currency": "EUR"}))
        from app.services import pricing_engine as pe
        obs["agent3"] = q(lambda: pe.fetch_price_agent_3("грунд", A))

        obs["legacy_before"] = legacy_snapshot
        obs["legacy_after"] = {
            "cal": rows("ai_calibrations", {"id": {"$in": ["sec05-legacy-cal",
                                                           "sec05-legacy-cal-b"]}}),
            "events": rows("ai_calibration_events", {"id": {"$regex": "^sec05-legacy-ev"}}),
        }
        obs["cals_a"] = rows("ai_calibrations", {"org_id": A})
        obs["new_events"] = rows("ai_calibration_events",
                                 {"org_id": A, "id": {"$not": {"$regex": "^sec05-"}}})

        # ── 3. budget forecast: no team pay data -> the EUR fallback wage ──
        q(lambda: op_db.activity_budgets.insert_one({
            "id": "sec05-budget", "org_id": A, "project_id": "sec05-no-team-project",
            "type": "Мокри процеси", "subtype": "Мазилка", "labor_budget": 1022.60,
            "materials_budget": 0, "coefficient": 1.0, "planned_people_per_day": 2,
            "planned_target_days": None}))
        obs["forecast"] = call("GET", "/api/activity-budgets/sec05-budget/forecast")
        obs["llm_calls"] = len(_StubChat.calls)
        client.close()

    out_json.write_text(json.dumps(obs, ensure_ascii=False, indent=1, sort_keys=True,
                                   default=str), encoding="utf-8")
    return obs


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 900) -> None:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX_OP + suffix, DB_PREFIX_SYS + suffix
    env = pm.child_env(mongo_url, op_name, sys_name)
    env["JWT_SECRET"] = "sec05-local-" + uuid.uuid4().hex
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
    parser = argparse.ArgumentParser(description="SEC-05 harness")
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
    out = tmp_path_factory.mktemp("sec05") / "results.json"
    run_in_child(os.environ["W0_03_REAL_MONGO_URL"], out)
    return json.loads(out.read_text(encoding="utf-8"))


@real_mongo
def test_legacy_bgn_cache_is_not_shown(obs):
    assert obs["history_before"]["status"] == 200
    assert obs["history_before"]["body"]["history"] == []
    assert obs["catalog_before"]["status"] == 200
    assert obs["catalog_before"]["body"]["items"] == []


@real_mongo
def test_material_price_is_eur_and_not_the_legacy_cache(obs):
    o = obs["material"]
    assert o["status"] == 200, o
    b = o["body"]
    assert b["from_cache"] is False                                    # legacy cache = stale
    assert (b["currency"], b["source_currency"], b["bgn_per_eur"]) == ("EUR", "BGN", 1.95583)
    by_agent = {p["agent_id"]: p for p in b["prices"]}
    assert by_agent[1]["price"] == GRUND_A1 and by_agent[2]["price"] == GRUND_A2
    assert by_agent[3]["price"] == GRUND_KB                            # legacy event ignored
    assert all(p["currency"] == "EUR" for p in b["prices"])
    assert b["median_price"] == GRUND_A1 and b["recommended_price"] == GRUND_A1


@real_mongo
def test_fresh_eur_document_is_cached_and_not_converted_again(obs):
    b = obs["material_cached"]["body"]
    assert b["from_cache"] is True
    assert b["median_price"] == GRUND_A1                               # same, not / 1.95583 again
    items = obs["catalog_after"]["body"]["items"]
    assert [(i["material_name_normalized"], i["median_price"], i["currency"]) for i in items] \
        == [("грунд", GRUND_A1, "EUR")]


@real_mongo
def test_batch_prices_are_eur(obs):
    r = obs["batch"]["body"]["results"][0]
    assert r["currency"] == "EUR"
    # шпакловка финишна: Практикер 1.99 лв -> 1.02 €, Зора Строй 1.59 лв -> 0.81 €
    by_agent = {p["agent_id"]: p["price"] for p in r["prices"]}
    assert by_agent[1] == 1.02 and by_agent[2] == 0.81


@real_mongo
def test_missing_smr_live_material_price_is_eur(obs):
    o = obs["estimate_legacy_only"]
    assert o["status"] == 200, o
    mats = o["body"]["breakdown"]["materials"]
    assert mats and mats[0]["name"] == "грунд"
    assert mats[0]["live_price"] == GRUND_A1


@real_mongo
def test_legacy_calibration_is_not_applied_to_eur_ai_price(obs):
    b = obs["estimate_legacy_only"]["body"]["breakdown"]
    assert (b["material_per_unit"], b["labor_per_unit"]) == (STUB_MATERIAL_EUR, STUB_LABOR_EUR)
    assert obs["estimate_legacy_only"]["body"]["estimated_price"] == 300.00   # not 153.00


@real_mongo
def test_legacy_events_do_not_count_toward_the_suggested_factor(obs):
    before = obs["categories_before"]
    assert before["status"] == 200 and before["body"] == [], before
    after = obs["categories_after"]["body"]
    assert len(after) == 1
    c = after[0]
    assert c["sample_count"] == 1 and c["suggested_factor"] == 1.1
    assert c["calibration_status"] == "observation" and c["approved_factor"] is None


@real_mongo
def test_new_event_and_calibration_carry_the_basis(obs):
    assert obs["record_edit"]["status"] == 200, obs["record_edit"]
    evs = obs["new_events"]
    assert len(evs) == 1 and evs[0]["price_basis"] == "eur-sec05" and evs[0]["currency"] == "EUR"
    assert obs["approve"]["status"] == 200, obs["approve"]
    new = [c for c in obs["cals_a"] if c.get("price_basis") == "eur-sec05"]
    assert len(new) == 1 and new[0]["factor"] == NEW_FACTOR and new[0]["currency"] == "EUR"


@real_mongo
def test_new_calibration_is_applied_once(obs):
    o = obs["estimate_new"]
    assert o["status"] == 200
    b = o["body"]["breakdown"]
    assert (b["material_per_unit"], b["labor_per_unit"]) == (11.00, 22.00)   # 10 × 1.1, 20 × 1.1
    assert o["body"]["estimated_price"] == 330.00


@real_mongo
def test_legacy_rows_are_kept_untouched(obs):
    assert obs["legacy_after"] == obs["legacy_before"]
    assert len(obs["legacy_after"]["cal"]) == 2 and len(obs["legacy_after"]["events"]) == 11
    lst = {c["id"]: c["applied"] for c in obs["approved_list"]["body"]}
    assert lst["sec05-legacy-cal"] is False and list(lst.values()).count(True) == 1


@real_mongo
def test_other_tenant_unaffected(obs):
    o = obs["estimate_tenant_b"]
    assert o["status"] == 200
    b = o["body"]["breakdown"]
    assert (b["material_per_unit"], b["labor_per_unit"]) == (STUB_MATERIAL_EUR, STUB_LABOR_EUR)


@real_mongo
def test_agent_3_uses_only_eur_basis_calibration_events(obs):
    a3 = obs["agent3"]
    assert a3["currency"] == "EUR" and a3["sample_count"] == 2        # 1.94 € + 8.69 € (KB)
    assert a3["price"] == GRUND_KB                                     # legacy 3.80 лв ignored


@real_mongo
def test_budget_forecast_falls_back_to_eur_wage(obs):
    o = obs["forecast"]
    assert o["status"] == 200, o
    assert o["body"]["avg_daily_wage"] == 102.26
    assert o["body"]["man_days"] == 10.0 and o["body"]["min_days"] == 5


if __name__ == "__main__":
    sys.exit(main())
