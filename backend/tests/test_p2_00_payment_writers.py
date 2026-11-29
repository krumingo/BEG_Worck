"""
П2 step 0 (decision Р117) — who writes the Payment ledger, and the Payment Core rules.

Plan: ``docs/architecture/P2_PAYMENT_CORE_MAP_2026-11-28.md`` §4.1, §4.3, §5 (step 0).
Canon: CLAUDE.md §2.5, §7; FLOW-006; FLOW-043 D-03 (one Payment ledger), D-08.

(a) The writer scanner. A deterministic AST scan (no import of the scanned code) of every
    Python module under ``backend/app``, ``backend/scripts`` and ``backend/server.py`` for
    a WRITE to ``finance_payments`` or ``payment_allocations``: insert / update / replace /
    delete / find_one_and_* / bulk_write / drop, on

      * an attribute ``<x>.finance_payments`` / ``<x>.payment_allocations``;
      * a subscript ``<x>["finance_payments"]``;
      * ``<x>.collection("…")`` / ``<x>.get_collection("…")`` / ``getattr(<x>, "…")``;
      * the TenantData entity alias ``<x>.entity("payment" | "allocation")``;
      * a local name bound to any of those (``coll = db.finance_payments``).

    ``payroll_payment_allocations`` is another collection and is not matched. Generic
    tenancy tools that walk every collection by a computed name (backfill/export) cannot
    be proven by a static scan and are out of its scope; they never create money rows.

    * ``test_current_writer_set`` pins TODAY's set exactly: a new writer anywhere fails.
    * ``test_target_only_payment_core_writes`` is the target (plan §4.1): only
      ``app/services/payment_core.py`` — ``xfail(strict)`` until steps 2–6 move hr,
      pay_runs and subcontractors (it starts failing the build the day it becomes true,
      so the marker is removed in that same step).

(b) The plan's rules (§4.3) as tests on the Payment Core API. A rule step 1 already
    meets is a plain test; a rule that is NOT yet true is ``xfail(strict=True)`` with the
    step / owner question that will make it true. No rule is implemented here.

    PYTHONPATH=. pytest tests/test_p2_00_payment_writers.py -q -p no:cacheprovider
"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

BACKEND = Path(__file__).resolve().parent.parent
LEDGER = frozenset({"finance_payments", "payment_allocations"})
ENTITY_ALIASES = {"payment": "finance_payments", "allocation": "payment_allocations"}
WRITE_METHODS = frozenset({
    "insert_one", "insert_many", "update_one", "update_many", "replace_one",
    "delete_one", "delete_many", "find_one_and_update", "find_one_and_replace",
    "find_one_and_delete", "bulk_write", "drop", "rename",
})
SCAN_ROOTS = ("app", "scripts")
SCAN_FILES = ("server.py",)

#: Today's writers (П2 step 1 done: finance.py's writes now live in the Payment Core;
#: step 2 done: subcontractors.py №18, №19 write through it too).
CURRENT_WRITERS = {
    "app/services/payment_core.py",   # FLOW-006, writers №1–9 (step 1), №18–19 (step 2)
    "app/routes/hr.py",               # №11, №13 + FIX-PAY-01 tranche row — step 4
    "app/routes/pay_runs.py",         # №16 — step 5
}
TARGET_WRITERS = {"app/services/payment_core.py"}


# ═══════════════════════════════════════════════════════════════════ scanner
def _const_str(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _ledger_of(node, aliases: Dict[str, str]) -> str | None:
    """The ledger collection an expression denotes, or None."""
    if isinstance(node, ast.Attribute) and node.attr in LEDGER:
        return node.attr
    if isinstance(node, ast.Subscript):
        name = _const_str(node.slice)
        if name in LEDGER:
            return name
    if isinstance(node, ast.Name) and node.id in aliases:
        return aliases[node.id]
    if isinstance(node, ast.Call) and node.args:
        arg = _const_str(node.args[-1] if isinstance(node.func, ast.Name) else node.args[0])
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("collection", "get_collection") and arg in LEDGER:
            return arg
        if isinstance(func, ast.Attribute) and func.attr == "entity" and arg in ENTITY_ALIASES:
            return ENTITY_ALIASES[arg]
        if isinstance(func, ast.Name) and func.id == "getattr" and len(node.args) == 2 and arg in LEDGER:
            return arg
    return None


def scan_source(source: str) -> List[Tuple[int, str, str]]:
    """[(line, collection, method)] of every ledger write in one module."""
    tree = ast.parse(source)
    aliases: Dict[str, str] = {}
    for node in ast.walk(tree):                      # names bound to a ledger collection
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            coll = _ledger_of(node.value, {})
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if coll and isinstance(t, ast.Name):
                    aliases[t.id] = coll
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in WRITE_METHODS:
            coll = _ledger_of(node.func.value, aliases)
            if coll:
                found.append((node.lineno, coll, node.func.attr))
    return sorted(found)


def ledger_writers(backend: Path = BACKEND) -> Dict[str, List[Tuple[int, str, str]]]:
    files = [p for root in SCAN_ROOTS for p in (backend / root).rglob("*.py")]
    files += [backend / f for f in SCAN_FILES if (backend / f).exists()]
    out = {}
    for path in sorted(files):
        hits = scan_source(path.read_text(encoding="utf-8"))
        if hits:
            out[path.relative_to(backend).as_posix()] = hits
    return out


# ── the scanner finds what it must, and nothing else ─────────────────────────────────
SCANNER_CASES = [
    ("await tenant.finance_payments.insert_one(p)", [(1, "finance_payments", "insert_one")]),
    ("await db['payment_allocations'].update_many({}, {})", [(1, "payment_allocations", "update_many")]),
    ("c = db.finance_payments\nawait c.delete_one({})", [(2, "finance_payments", "delete_one")]),
    ("await t.collection('finance_payments').bulk_write([])", [(1, "finance_payments", "bulk_write")]),
    ("await t.entity('allocation').replace_one({}, {})", [(1, "payment_allocations", "replace_one")]),
    ("await getattr(db, 'finance_payments').find_one_and_update({}, {})",
     [(1, "finance_payments", "find_one_and_update")]),
    ("f = lambda q, c: tenant.finance_payments.update_one(q, c)", [(1, "finance_payments", "update_one")]),
    ("await tenant.finance_payments.find({}).to_list(9)", []),                   # a read
    ("await tenant.finance_payments.count({})", []),                             # a read
    ("await db.payroll_payment_allocations.insert_many([])", []),                # another collection
    ("await db.audit_events.insert_one({'x': 'finance_payments'})", []),
]


@pytest.mark.parametrize("source,expected", SCANNER_CASES)
def test_scanner_detects_ledger_writes(source, expected):
    assert scan_source(source) == expected


def test_current_writer_set():
    """Every module that writes the ledger today. A new writer → this fails (П2 §4.1)."""
    found = ledger_writers()
    assert set(found) == CURRENT_WRITERS, {k: v for k, v in found.items()}


def test_finance_routes_write_through_the_payment_core():
    """П2 step 1: ``routes/finance.py`` no longer writes the ledger itself."""
    assert "app/routes/finance.py" not in ledger_writers()


@pytest.mark.xfail(strict=True, reason="П2 steps 4–5: hr, pay_runs still write the ledger")
def test_target_only_payment_core_writes():
    assert set(ledger_writers()) == TARGET_WRITERS


# ═══════════════════════════════════════════════════════════════════ rules (plan §4.3)
ORG_A, ORG_B = "ORG-P2R-A", "ORG-P2R-B"
USER_A = {"id": "acct-p2r", "org_id": ORG_A, "role": "Accountant", "email": "acct@p2r.example"}


def _run(scenario):
    from mongomock_motor import AsyncMongoMockClient

    async def go():
        from app.services import payment_core
        from app.tenancy.data_access import TenantData
        db = AsyncMongoMockClient()["p2_rules"]
        for acc_id, org, active in (("acc-a", ORG_A, True), ("acc-a-off", ORG_A, False), ("acc-b", ORG_B, True)):
            await db.financial_accounts.insert_one({"id": acc_id, "org_id": org, "type": "Bank",
                                                    "currency": "EUR", "active": active})
        ctx = payment_core.PaymentContext(user=USER_A, db=db, tenant=TenantData.for_user(db, USER_A))
        return await scenario(payment_core, ctx, db)
    return asyncio.run(go())


def _payment(**over):
    args = dict(direction="Outflow", amount=10.0, currency="EUR", date="2026-11-28", method="BankTransfer",
                account_id="acc-a", counterparty_name="X", reference="", note="", idempotency_key="k-1",
                source="manual")
    args.update(over)
    return args


async def _refused(core, ctx, db, **over) -> bool:
    """True when record_payment refuses (raises) AND writes no row and no event."""
    try:
        await core.record_payment(ctx, **_payment(**over))
    except Exception:                                                   # noqa: BLE001
        return (await db.finance_payments.count_documents({}) == 0
                and await db.audit_events.count_documents({}) == 0)
    return False


def test_rule_1_tenant_rows_and_event_carry_the_callers_tenant():
    """§4.3 p.1 (Tenant Guard): the row and its event belong to the context's tenant."""
    async def scenario(core, ctx, db):
        p = await core.record_payment(ctx, **_payment())
        row = await db.finance_payments.find_one({"id": p["id"]})
        ev = await db.audit_events.find_one({"entity_id": p["id"]})
        assert row["org_id"] == ORG_A and ev["tenant_id"] == ORG_A
    _run(scenario)


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.2: the amount is checked in the routes "
                                       "(positive_amount), not yet in the service")
@pytest.mark.parametrize("amount", [0, -5, float("nan"), float("inf"), 10.001, "10"])
def test_rule_2_amount_finite_positive_two_places(amount):
    assert _run(lambda core, ctx, db: _refused(core, ctx, db, amount=amount))


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.3, step 4/8: account required / active / own "
                                       "tenant — today the routes resolve the account")
@pytest.mark.parametrize("account_id", [None, "", "acc-missing", "acc-a-off", "acc-b"])
def test_rule_3_no_payment_without_an_active_own_account(account_id):
    assert _run(lambda core, ctx, db: _refused(core, ctx, db, account_id=account_id))


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.4 (Р48/Р50, §7 Q7): verified IBAN — not built")
def test_rule_4a_bank_outflow_needs_a_verified_iban():
    assert _run(lambda core, ctx, db: _refused(
        core, ctx, db, counterparty_name="Нов доставчик", extra={"counterparty_iban": "BG00UNVERIFIED"}))


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.4 (Р50, Р59): cash outflow needs a cash document "
                                       "file_id — not built")
def test_rule_4b_cash_outflow_needs_a_cash_document():
    assert _run(lambda core, ctx, db: _refused(core, ctx, db, method="Cash"))


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.5: source → approved unpaid obligation — "
                                       "no source parameter yet (steps 2–6)")
def test_rule_5_source_must_be_an_approved_unpaid_obligation():
    assert _run(lambda core, ctx, db: _refused(core, ctx, db, source="pay_run",
                                               extra={"pay_run_id": "run-not-approved"}))


def test_rule_6_approval_policy_exists():
    """§4.3 p.6 (Р118/Р119, П2 step 2): a second person only ABOVE the firm's limit; off →
    never."""
    from app.services import payment_core as core
    assert core.approval_policy(10_000, None) == core.POLICY_NONE
    assert core.approval_policy(500, 500) == core.POLICY_NONE
    assert core.approval_policy(500.01, 500) == core.POLICY_SECOND_PERSON


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.7 (R29): the key is required in the routes, "
                                       "not yet in the service")
@pytest.mark.parametrize("key", [None, "", "  "])
def test_rule_7_idempotency_key_required(key):
    assert _run(lambda core, ctx, db: _refused(core, ctx, db, idempotency_key=key))


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.8: one active row per source — needs the "
                                       "source parameter (steps 2–6) and the index (after step 9)")
def test_rule_8_one_active_row_per_source_even_with_two_keys():
    async def scenario(core, ctx, db):
        extra = {"pay_run_id": "run-1", "user_id": "emp-1"}
        await core.record_payment(ctx, **_payment(idempotency_key="k-a", extra=extra))
        try:
            await core.record_payment(ctx, **_payment(idempotency_key="k-b", extra=extra))
        except Exception:                                               # noqa: BLE001
            pass
        return await db.finance_payments.count_documents({"pay_run_id": "run-1"}) == 1
    assert _run(scenario)


def test_rule_9_10_row_then_exactly_one_canonical_event():
    """§4.3 p.9–10 (D-08): the row is written, then ONE canonical R1 event, FLOW-006."""
    async def scenario(core, ctx, db):
        p = await core.record_payment(ctx, **_payment())
        evs = await db.audit_events.find({}, {"_id": 0}).to_list(None)
        assert len(evs) == 1
        ev = evs[0]
        assert (ev["action"], ev["entity_id"], ev["source_flow"], ev["retention_class"],
                ev["idempotency_key"], ev["actor_id"]) == (
            core.EVENT_PAYMENT_RECORDED, p["id"], "FLOW-006", "R1", "k-1", USER_A["id"])
    _run(scenario)


@pytest.mark.xfail(strict=True, reason="П2 §4.3 p.11 / §4.4: on_paid / on_reversed callbacks "
                                       "replace the FG-45 refusal (steps 2–6)")
def test_rule_11_module_payment_is_reversed_through_the_core_with_a_callback():
    async def scenario(core, ctx, db):
        await db.finance_payments.insert_one({"id": "fp-sub", "org_id": ORG_A, "direction": "Outflow",
                                              "amount": 5.0, "account_id": "acc-a",
                                              "subcontractor_payment_id": "sp-1"})
        return await core.reverse_payment(ctx, "fp-sub", "грешка", "k-r") is not None
    assert _run(scenario)


def test_rule_reversal_never_deletes_or_edits_the_original():
    """§4.4 (Р23): the original stays (status reversed, amount unchanged) + one reversal row."""
    async def scenario(core, ctx, db):
        p = await core.record_payment(ctx, **_payment())
        res = await core.reverse_payment(ctx, p["id"], "грешка", "k-r")
        rows = {r["id"]: r for r in await db.finance_payments.find({}, {"_id": 0}).to_list(None)}
        assert set(rows) == {p["id"], res["reversal_payment_id"]}
        assert rows[p["id"]]["status"] == "reversed" and rows[p["id"]]["amount"] == 10.0
        assert rows[res["reversal_payment_id"]]["direction"] == "Inflow"
        assert await core.reverse_payment(ctx, p["id"], "пак", "k-r2") is None     # once only
    _run(scenario)
