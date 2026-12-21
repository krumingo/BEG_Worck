#!/usr/bin/env python3
"""CI-01 — which backend test file runs in which gate (single source of truth).

    gates.py files <gate>   print the backend/tests files of a pytest gate
    gates.py coverage       exit 1 unless every backend/tests/test_*.py is in
                            exactly one gate or in the legacy list

ops/ci/run_gate.sh reads the file lists from here, so the gate a file runs in
and the coverage check can never disagree.

Gates and their environment (set in run_gate.sh):
  w0         DB-free W0 suites
  r0         build identity, R0 blockers, auth, staging           real MongoDB
  sec        money-write/read permissions, EIK/EUR, permission matrix,
             PERMISSION_SERVICE_MODE=enforce                     real MongoDB
  pay        payment core, reversal, tranches                    real MongoDB
  warehouse  canonical warehouse and every other warehouse suite,
             enforce + WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO=1  real MongoDB
  tasks      every other task suite (test_<area>_<NN>_*, test_prN_*, test_lab_r96_*)
                                                                  real MongoDB

Legacy integration tests call a live server (REACT_APP_BACKEND_URL, the
conftest `base_url` fixture, or API_URL=http://localhost:8001). They are not in
CI and are listed by name in ops/ci/legacy_live_server_tests.txt; the coverage
check refuses a name there that does not call a live server.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "backend" / "tests"
LEGACY_LIST = ROOT / "ops" / "ci" / "legacy_live_server_tests.txt"

# Specific gates: a file must match the patterns of at most one of them.
SPECIFIC = {
    "w0": [r"^test_w0_"],
    "r0": [r"^test_rc_", r"^test_r0_", r"^test_auth_", r"^test_st_"],
    "sec": [r"^test_sec_", r"^test_pm_"],
    "pay": [r"^test_pay_", r"^test_p2_", r"^test_fix_pay_"],
    # Every warehouse suite; the non-canonical ones that use
    # tests/warehouse_canonical_conftest.py skip without
    # WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO=1, so they must run here.
    "warehouse": [r"^test_warehouse_canonical_", r"^test_wh_fix_", r"^test_fix_wh_",
                  r"^test_codex_c23_independent\.py$"],
}
# tasks: any task-id suite not claimed by a specific gate.
TASKS = [
    r"^test_[a-z][a-z0-9]*(_[a-z][a-z0-9]*)?_[0-9]{2}_",  # test_<area>_<NN>_*, test_fix_adv_01_*
    r"^test_pr[0-9]+_",                                     # test_pr2_*, test_pr3_*
    r"^test_audit[0-9]*_pr[0-9]+_",                         # test_audit2_pr1_*
    r"^test_lab_r96_",                                      # LAB-R96 (Р100): no _NN_ id
    # RC90 anchors (WP-00): a package writes ONLY between its own BEGIN/END lines (docs/ops/RC90_ANCHORS.md)
    # === RC90 WP-01 BEGIN ===
    # === RC90 WP-01 END ===

    # === RC90 WP-03 BEGIN ===
    r"^test_rc90_(fix|glue)[0-9]+[a-z]?_",                         # RC90 fix-NN suites (fix-03/03b: no _NN_ id)
    # === RC90 WP-03 END ===

    # === RC90 WP-04 BEGIN ===
    r"^test_rc90_bot[0-9]+_",                               # RC90 bots (BOT-5: no _NN_ id)
    # === RC90 WP-04 END ===

    # === RC90 WP-05 BEGIN ===
    # === RC90 WP-05 END ===

    # === RC90 WP-07 BEGIN ===
    # === RC90 WP-07 END ===

    # === RC90 WP-09 BEGIN ===
    r"^test_rc90_bot6_",                                    # BOT-6 (no _NN_ id)
    # === RC90 WP-09 END ===

    # === RC90 WP-10 BEGIN ===
    # === RC90 WP-10 END ===

    # === RC90 WP-11 BEGIN ===
    # === RC90 WP-11 END ===

    # === RC90 WP-12 BEGIN ===
    # === RC90 WP-12 END ===

    # === RC90 WP-13 BEGIN ===
    # === RC90 WP-13 END ===

    # === RC90 WP-14 BEGIN ===
    # === RC90 WP-14 END ===

    # === RC90 WP-15 BEGIN ===
    r"^test_rc90_bot5_",                                    # BOT-5 (no _NN_ id)
    # === RC90 WP-15 END ===

    # === RC90 WP-16 BEGIN ===
    # === RC90 WP-16 END ===
]
GATES = list(SPECIFIC) + ["tasks"]

LIVE_SERVER_MARKERS = (
    re.compile(r"REACT_APP_BACKEND_URL"),
    re.compile(r"def \w+\([^)]*\bbase_url\b"),   # conftest fixture -> REACT_APP_BACKEND_URL
    re.compile(r"localhost:8001"),
)


def _match(name: str, patterns) -> bool:
    return any(re.search(p, name) for p in patterns)


def all_test_files() -> list[str]:
    return sorted(p.name for p in TESTS.glob("test_*.py"))


def has_tests(name: str) -> bool:
    """True when pytest can collect something: a test_* function or Test* class."""
    tree = ast.parse((TESTS / name).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            return True
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            return True
    return False


def legacy() -> list[str]:
    with open(LEGACY_LIST, encoding="utf-8") as fh:
        return [ln.split("#")[0].strip() for ln in fh if ln.split("#")[0].strip()]


def gates_of(name: str) -> list[str]:
    hits = [g for g, pats in SPECIFIC.items() if _match(name, pats)]
    if not hits and _match(name, TASKS):
        hits = ["tasks"]
    return hits


def files(gate: str) -> list[str]:
    if gate not in GATES:
        raise SystemExit(f"unknown pytest gate: {gate}")
    legacy_set = set(legacy())
    return [f"tests/{n}" for n in all_test_files()
            if n not in legacy_set and gate in gates_of(n)]


def coverage() -> int:
    names = all_test_files()
    legacy_names = legacy()
    errors, counts, no_tests = [], {g: 0 for g in GATES}, []
    for n in sorted(set(legacy_names)):
        path = TESTS / n
        if not path.exists():
            errors.append(f"legacy list names a missing file: {n}")
            continue
        text = path.read_text(encoding="utf-8")
        if not any(m.search(text) for m in LIVE_SERVER_MARKERS):
            errors.append(f"legacy list names a file that calls no live server: {n}")
        if gates_of(n):
            errors.append(f"legacy file also matches gate {gates_of(n)}: {n}")
    if len(legacy_names) != len(set(legacy_names)):
        errors.append("legacy list has duplicate names")
    legacy_set = set(legacy_names)
    for n in names:
        if n in legacy_set:
            continue
        g = gates_of(n)
        if not has_tests(n):
            if g:
                errors.append(f"in gate {g} but has no pytest tests: {n}")
            else:
                no_tests.append(n)
            continue
        if len(g) == 0:
            errors.append(f"in no gate and not in the legacy list: {n}")
        elif len(g) > 1:
            errors.append(f"in more than one gate {g}: {n}")
        else:
            counts[g[0]] += 1
    total = len(names)
    print(f"backend/tests/test_*.py: {total} files; legacy (live server): {len(legacy_set)}; "
          f"no pytest tests: {len(no_tests)}")
    for g in GATES:
        print(f"  {g:<10} {counts[g]} files")
    for n in no_tests:
        print(f"  NOT A PYTEST FILE (helper or standalone script, not run): {n}")
    for e in errors:
        print(f"COVERAGE ERROR: {e}")
    return 1 if errors else 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["files"] and len(argv) == 2:
        print("\n".join(files(argv[1])))
        return 0
    if argv == ["coverage"]:
        return coverage()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
