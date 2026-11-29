"""
SEC-04 — BAZA-09 (who may change a client of an object) and PLATFORMA-01 (AI prices in BGN).

BAZA-09 / R112 (Krum, 28.11.2026: clients and counterparties are kept only by the office —
Admin, Owner, Accountant). ``PUT /companies/{id}`` and ``PUT /persons/{id}`` had no role
check: any logged-in user could change the name / VAT number / address that the invoice
copies. Now: other roles -> 403 before the record is read, nothing changes; the office ->
200 and exactly one canonical AuditEvent (``company.updated`` / ``person.updated``, FLOW-010,
R1) with the before/after of the changed fields; another tenant's record stays 404.

PLATFORMA-01: ``services/ai_proposal.py`` asks the model for prices in BGN ("число_лв") and
its knowledge base is in BGN, but every offer is written in EUR. The numbers are now
converted ONCE, inside each provider, at the fixed official rate 1 EUR = 1.95583 BGN. The
prompt stays in BGN (a test guards it, so no one makes it EUR and keeps the conversion).
No real AI call: the LLM module is replaced by a stub in-process.

Real-Mongo part (whole application, ST-01 tenants A and B, real logins) runs on a
disposable LOCAL replica set:

    W0_03_REAL_MONGO_URL='mongodb://127.0.0.1:27321/?directConnection=true&replicaSet=rs0' \\
        PYTHONPATH=. pytest tests/test_sec_04_eik_ai_bgn.py -q --noconftest -rs
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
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
DB_PREFIX_OP, DB_PREFIX_SYS = "sec04test_op_", "sec04test_sys_"
SYNTH_PASSWORD = "SEC04-Synthetic-Pass-2026!"   # synthetic users of a scratch database
ROLE_KEYS = ("owner", "admin", "accountant", "requester", "technician", "warehousekeeper",
             "driver", "viewer")
OFFICE = ("owner", "admin", "accountant")
FORBIDDEN = ("viewer", "technician", "requester", "driver", "warehousekeeper")

# What the stubbed model answers: BGN-scale numbers (as the prompt asks).
STUB_MATERIAL_BGN, STUB_LABOR_BGN = 19.56, 39.12           # = 10.00 € and 20.00 €
STUB_MATERIAL_EUR, STUB_LABOR_EUR = 10.00, 20.00


def _pm01():
    spec = importlib.util.spec_from_file_location(
        "sec04_pm01_helpers", Path(__file__).resolve().parent / "test_pm_01_permission_matrix.py")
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
        _StubChat.calls.append({"system": self.system_message, "user": getattr(message, "text", "")})
        return json.dumps({
            "activity_type": "Мокри процеси", "activity_subtype": "Мазилка",
            "suggested_unit": "m2",
            "material_price_per_unit": STUB_MATERIAL_BGN, "labor_price_per_unit": STUB_LABOR_BGN,
            "explanation": "stub", "related_smr": [], "materials": []}, ensure_ascii=False)


class _StubUserMessage:
    def __init__(self, text=None, **_):
        self.text = text


def install_llm_stub() -> None:
    """Replace ``emergentintegrations.llm.chat`` in THIS process: no network, no key."""
    pkg = types.ModuleType("emergentintegrations")
    llm = types.ModuleType("emergentintegrations.llm")
    chat = types.ModuleType("emergentintegrations.llm.chat")
    chat.LlmChat, chat.UserMessage = _StubChat, _StubUserMessage
    pkg.llm, llm.chat = llm, chat
    sys.modules.update({"emergentintegrations": pkg, "emergentintegrations.llm": llm,
                        "emergentintegrations.llm.chat": chat})
    os.environ["EMERGENT_LLM_KEY"] = "stub-not-a-key"


# ═══════════════════════════════════════════════════════════════════ PLATFORMA-01 (DB-free)
@pytest.fixture
def stub_llm(monkeypatch):
    saved = {k: sys.modules.get(k) for k in ("emergentintegrations", "emergentintegrations.llm",
                                             "emergentintegrations.llm.chat")}
    old_key = os.environ.get("EMERGENT_LLM_KEY")
    _StubChat.calls = []
    install_llm_stub()
    yield
    for k, v in saved.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v
    if old_key is None:
        os.environ.pop("EMERGENT_LLM_KEY", None)
    else:
        os.environ["EMERGENT_LLM_KEY"] = old_key


def test_ai_bgn_answer_ends_up_in_eur(stub_llm):
    from app.services import ai_proposal as ap
    res = asyncio.run(ap.get_ai_proposal("Мазилка стени", "m2", 10))
    assert res["provider"] == "llm" and len(_StubChat.calls) == 1
    p = res["pricing"]
    assert p["material_price_per_unit"] == STUB_MATERIAL_EUR
    assert p["labor_price_per_unit"] == STUB_LABOR_EUR
    assert p["total_price_per_unit"] == 30.00
    assert p["total_estimated"] == 300.00
    assert p["base_material_price"] == STUB_MATERIAL_EUR and p["base_labor_price"] == STUB_LABOR_EUR
    assert (p["currency"], p["source_currency"], p["bgn_per_eur"]) == ("EUR", "BGN", 1.95583)


def test_ai_city_factor_applies_to_the_eur_price_once(stub_llm):
    from app.services import ai_proposal as ap
    p = asyncio.run(ap.llm_proposal("Мазилка", "m2", 10, city="София"))["pricing"]
    assert p["material_price_per_unit"] == round(STUB_MATERIAL_EUR * 1.15, 2)
    assert p["labor_price_per_unit"] == round(STUB_LABOR_EUR * 1.15, 2)


def test_rule_based_knowledge_in_bgn_is_returned_in_eur():
    from app.services import ai_proposal as ap
    p = ap.rule_based_proposal("Мазилка", "m2", 100)["pricing"]       # 8.50 лв + 12.00 лв
    assert p["material_price_per_unit"] == 4.35                        # 8.50 / 1.95583
    assert p["labor_price_per_unit"] == 6.14                           # 12.00 / 1.95583
    assert p["total_estimated"] == 1049.00                             # not 2 050
    assert p["currency"] == "EUR"


def test_fallback_without_llm_is_also_eur(monkeypatch):
    from app.services import ai_proposal as ap
    monkeypatch.delenv("EMERGENT_LLM_KEY", raising=False)
    res = asyncio.run(ap.get_ai_proposal("Мазилка", "m2", 100))
    assert res["provider"] == "rule-based"
    assert res["pricing"]["material_price_per_unit"] == 4.35


def test_prompt_and_knowledge_stay_bgn_so_there_is_one_conversion():
    """The conversion assumes BGN input. Switching the prompt or the knowledge base to EUR
    without removing ``bgn_to_eur`` would convert twice — this guard fails first."""
    from app.services import ai_proposal as ap
    assert "число_лв" in ap.LLM_SYSTEM_PROMPT and "(BGN)" in ap.LLM_SYSTEM_PROMPT
    assert ap.ACTIVITY_KNOWLEDGE["мазилка"]["material_price"] == 8.50
    assert ap.BGN_PER_EUR == 1.95583
    assert ap.bgn_to_eur(1.95583) == 1.00


# ═══════════════════════════════════════════════════════════════════ harness (child)
def run_harness(mongo_url: str, out_json: Path) -> Dict[str, Any]:
    op_name, sys_name = os.environ["DB_NAME"], os.environ["BEG_SYSTEM_DB"]
    assert op_name.startswith(DB_PREFIX_OP) and sys_name.startswith(DB_PREFIX_SYS)
    install_llm_stub()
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
        tokens: Dict[tuple, str] = {}
        for tkey in ("A", "B"):
            for key in ROLE_KEYS:
                r = tc.post("/api/auth/login", json={
                    "email": fx[tkey]["users"][key]["email"], "password": SYNTH_PASSWORD})
                assert r.status_code == 200, (tkey, key, r.status_code, r.text[:200])
                tokens[(tkey, key)] = r.json()["token"]
        os.environ["PERMISSION_SERVICE_MODE"] = "off"
        A, B = fx["A"], fx["B"]
        obs["fx"] = {k: {"tenant_id": v["tenant_id"], "project_id": v["project_id"],
                         "users": {r: v["users"][r]["id"] for r in ROLE_KEYS}}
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

        def doc(coll, rid):
            d = q(lambda: op_db[coll].find_one({"id": rid}, {"_id": 0}))
            return {k: v for k, v in (d or {}).items() if k != "updated_at"}

        def events(action, entity_id):
            rows = q(lambda: op_db.audit_events.find(
                {"action": action, "entity_id": entity_id}, {"_id": 0}).sort("sequence", 1)
                .to_list(100))
            return [{k: r.get(k) for k in ("tenant_id", "actor_id", "action", "entity_type",
                                           "entity_id", "source_flow", "retention_class",
                                           "result", "structured_diff")} for r in rows]

        def step(name, coll, rid, action, method, url, role, tkey="A", **kw):
            before, ev_before = doc(coll, rid), len(events(action, rid))
            res = call(method, url, role=role, tkey=tkey, **kw)
            evs = events(action, rid)
            obs[name] = {"status": res["status"], "before": before, "after": doc(coll, rid),
                         "new_events": evs[ev_before:], "entity_id": rid}
            return res

        # ── fixtures: one company and one person per tenant (created by the owner) ──
        ca = call("POST", "/api/companies", json={"eik": "123456789", "name": "Строй ООД",
                                                  "vat_number": "BG123456789"})["body"]["id"]
        cb = call("POST", "/api/companies", tkey="B",
                  json={"eik": "123456789", "name": "Друга фирма"})["body"]["id"]
        pa = call("POST", "/api/persons", json={"phone": "0888000001", "first_name": "Иван",
                                                "last_name": "Петров"})["body"]["id"]
        pb = call("POST", "/api/persons", tkey="B", json={
            "phone": "0888000002", "first_name": "Мария", "last_name": "Иванова"})["body"]["id"]
        obs["ids"] = {"ca": ca, "cb": cb, "pa": pa, "pb": pb}

        hack_c = {"name": "Чужда фирма", "vat_number": "BG987654321", "address": "друг адрес",
                  "eik": "987654321"}
        hack_p = {"first_name": "Хакнат", "email": "x@example.invalid"}
        for role in FORBIDDEN:
            step("company_forbidden_" + role, "companies", ca, "company.updated", "PUT",
                 "/api/companies/%s" % ca, role, json=hack_c)
            step("person_forbidden_" + role, "persons", pa, "person.updated", "PUT",
                 "/api/persons/%s" % pa, role, json=hack_p)
        obs["company_forbidden_missing_id"] = call("PUT", "/api/companies/sec04-missing",
                                                   role="viewer", json=hack_c)
        obs["person_forbidden_missing_id"] = call("PUT", "/api/persons/sec04-missing",
                                                  role="viewer", json=hack_p)

        step("company_office_owner", "companies", ca, "company.updated", "PUT",
             "/api/companies/%s" % ca, "owner", json={"name": "Строй ООД (нов)"})
        step("company_office_admin", "companies", ca, "company.updated", "PUT",
             "/api/companies/%s" % ca, "admin", json={"vat_number": "BG123456780"})
        step("company_office_accountant", "companies", ca, "company.updated", "PUT",
             "/api/companies/%s" % ca, "accountant", json={"address": "София, ул. 1"})
        step("company_office_noop", "companies", ca, "company.updated", "PUT",
             "/api/companies/%s" % ca, "accountant", json={"address": "София, ул. 1"})
        step("company_office_eik_in_body", "companies", ca, "company.updated", "PUT",
             "/api/companies/%s" % ca, "owner", json={"eik": "987654321"})
        step("company_other_tenant", "companies", ca, "company.updated", "PUT",
             "/api/companies/%s" % ca, "owner", tkey="B", json=hack_c)
        step("company_other_tenant_reverse", "companies", cb, "company.updated", "PUT",
             "/api/companies/%s" % cb, "owner", json=hack_c)

        for role in OFFICE:
            step("person_office_" + role, "persons", pa, "person.updated", "PUT",
                 "/api/persons/%s" % pa, role, json={"notes": "бележка от " + role})
        step("person_other_tenant", "persons", pa, "person.updated", "PUT",
             "/api/persons/%s" % pa, "owner", tkey="B", json=hack_p)

        # ── PLATFORMA-01 end to end: stubbed AI in BGN -> missing SMR -> offer in EUR ──
        item = call("POST", "/api/missing-smr", role="requester", json={
            "project_id": A["project_id"], "smr_type": "Мазилка", "qty": 10, "unit": "m2"}
        )["body"]["id"]
        call("PUT", "/api/missing-smr/%s/status" % item, role="requester",
             json={"status": "reported"})
        est = call("POST", "/api/missing-smr/%s/ai-estimate" % item, role="owner")
        offer = call("POST", "/api/missing-smr/batch-to-offer", role="owner",
                     json={"ids": [item]})
        oid = (offer["body"] or {}).get("offer_id") or (offer["body"] or {}).get("id") \
            or ((offer["body"] or {}).get("offer") or {}).get("id")
        stored = q(lambda: op_db.offers.find_one(
            {"org_id": A["tenant_id"], "offer_type": "missing_smr_batch"}, {"_id": 0}))
        obs["ai_offer"] = {"estimate_status": est["status"], "estimate": est["body"],
                           "offer_status": offer["status"], "offer_id": oid,
                           "offer": {k: (stored or {}).get(k) for k in
                                     ("currency", "status", "subtotal", "lines")},
                           "llm_calls": len(_StubChat.calls)}

        from app.audit.store import verify_tenant_chain
        obs["chain_ok"] = list(q(lambda: verify_tenant_chain(op_db, A["tenant_id"])))
        client.close()

    out_json.write_text(json.dumps(obs, ensure_ascii=False, indent=1, sort_keys=True,
                                   default=str), encoding="utf-8")
    return obs


def run_in_child(mongo_url: str, out_json: Path, timeout: int = 900) -> None:
    pm = _pm01()
    suffix = uuid.uuid4().hex[:12]
    op_name, sys_name = DB_PREFIX_OP + suffix, DB_PREFIX_SYS + suffix
    env = pm.child_env(mongo_url, op_name, sys_name)
    env["JWT_SECRET"] = "sec04-local-" + uuid.uuid4().hex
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
    parser = argparse.ArgumentParser(description="SEC-04 harness")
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
    out = tmp_path_factory.mktemp("sec04") / "results.json"
    run_in_child(os.environ["W0_03_REAL_MONGO_URL"], out)
    return json.loads(out.read_text(encoding="utf-8"))


@real_mongo
@pytest.mark.parametrize("entity", ["company", "person"])
@pytest.mark.parametrize("role", FORBIDDEN)
def test_non_office_role_cannot_change_a_client(obs, entity, role):
    o = obs["%s_forbidden_%s" % (entity, role)]
    assert o["status"] == 403, o
    assert o["after"] == o["before"]
    assert o["new_events"] == []


@real_mongo
@pytest.mark.parametrize("name", ["company_forbidden_missing_id", "person_forbidden_missing_id"])
def test_refusal_does_not_depend_on_the_id_existing(obs, name):
    assert obs[name]["status"] == 403


@real_mongo
@pytest.mark.parametrize("name,role,field,old,new", [
    ("company_office_owner", "owner", "name", "Строй ООД", "Строй ООД (нов)"),
    ("company_office_admin", "admin", "vat_number", "BG123456789", "BG123456780"),
    ("company_office_accountant", "accountant", "address", None, "София, ул. 1"),
])
def test_office_changes_a_company_with_one_audit_event(obs, name, role, field, old, new):
    o = obs[name]
    assert o["status"] == 200, o
    assert o["before"][field] == old and o["after"][field] == new
    assert len(o["new_events"]) == 1, o["new_events"]
    e = o["new_events"][0]
    A = obs["fx"]["A"]
    assert e["tenant_id"] == A["tenant_id"] and e["actor_id"] == A["users"][role]
    assert (e["entity_type"], e["entity_id"]) == ("company", obs["ids"]["ca"])
    assert (e["source_flow"], e["retention_class"], e["result"]) == ("FLOW-010", "R1", "success")
    assert e["structured_diff"] == {"before": {field: old}, "after": {field: new}}


@real_mongo
@pytest.mark.parametrize("role", OFFICE)
def test_office_changes_a_person_with_one_audit_event(obs, role):
    o = obs["person_office_" + role]
    assert o["status"] == 200, o
    assert o["after"]["notes"] == "бележка от " + role
    assert len(o["new_events"]) == 1
    e = o["new_events"][0]
    assert e["actor_id"] == obs["fx"]["A"]["users"][role]
    assert (e["entity_type"], e["source_flow"], e["retention_class"]) == ("person", "FLOW-010", "R1")
    assert e["structured_diff"]["after"] == {"notes": "бележка от " + role}


@real_mongo
def test_unchanged_values_write_no_event(obs):
    o = obs["company_office_noop"]
    assert o["status"] == 200 and o["new_events"] == [] and o["after"] == o["before"]


@real_mongo
def test_eik_is_not_changeable_through_put(obs):
    o = obs["company_office_eik_in_body"]
    assert o["status"] == 200
    assert o["after"]["eik"] == "123456789" and o["new_events"] == []


@real_mongo
@pytest.mark.parametrize("name", ["company_other_tenant", "company_other_tenant_reverse",
                                  "person_other_tenant"])
def test_other_tenant_is_denied(obs, name):
    o = obs[name]
    assert o["status"] == 404, o
    assert o["after"] == o["before"] and o["new_events"] == []


@real_mongo
def test_ai_price_in_bgn_lands_in_the_offer_in_eur(obs):
    o = obs["ai_offer"]
    assert o["llm_calls"] == 1, o
    assert o["estimate_status"] == 200, o
    b = o["estimate"]["breakdown"]
    assert (b["provider"], b["material_per_unit"], b["labor_per_unit"]) == (
        "llm", STUB_MATERIAL_EUR, STUB_LABOR_EUR)
    assert o["estimate"]["estimated_price"] == 300.00               # 10 m2 × 30.00 €
    assert o["offer_status"] == 200, o
    off = o["offer"]
    assert off["currency"] == "EUR" and off["status"] == "Draft"     # still a draft (CLAUDE §10)
    assert off["subtotal"] == 300.00 and off["lines"][0]["line_total"] == 300.00


@real_mongo
def test_audit_chain_stays_valid(obs):
    assert obs["chain_ok"] == [True, None], obs["chain_ok"]


if __name__ == "__main__":
    sys.exit(main())
