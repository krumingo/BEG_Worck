#!/usr/bin/env bash
# CI-01 — one entry point for every CI gate, so GitHub Actions and a person
# on a laptop run exactly the same commands.
#
#   ops/ci/run_gate.sh <gate>
#
# Gates mirror the set AUDIT-2 runs before a merge (docs/audit/AUDIT_LOG.md on
# claude/audit-log). Real-MongoDB gates need MONGO_URL pointing at a single-node
# replica set (see ops/ci/start_mongo.sh). No secrets are used by any gate.
#
# Which backend test file runs in which gate is decided in ONE place,
# ops/ci/gates.py; the `coverage` gate fails when a backend/tests/test_*.py is
# in no gate (or in two). The only exception is the legacy integration tests
# that call a live server on REACT_APP_BACKEND_URL, listed by name in
# ops/ci/legacy_live_server_tests.txt: they need a running deployment and were
# never part of the merge gates.
set -euo pipefail

GATE="${1:?usage: run_gate.sh <gate>}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
OUT="${CI_OUT:-$ROOT/ci-results}"
mkdir -p "$OUT"
PY="${PYTHON:-python}"

cd "$BACKEND"
export PYTHONPATH=.

gate_files() {
  mapfile -t FILES < <("$PY" "$ROOT/ops/ci/gates.py" files "$1")
  [ "${#FILES[@]}" -gt 0 ] || { echo "gate $1 has no test files" >&2; exit 1; }
  echo "gate $1: ${#FILES[@]} test files"
}

pytest_gate() {
  # $1 = report name, rest = pytest args
  local name="$1"; shift
  "$PY" -m pytest --noconftest -q -p no:cacheprovider \
    -o junit_family=xunit2 --junitxml="$OUT/$name.xml" "$@"
}

need_mongo() {
  : "${MONGO_URL:?MONGO_URL must point at a replica set for gate $GATE}"
  export W0_03_REAL_MONGO_URL="${W0_03_REAL_MONGO_URL:-$MONGO_URL}"
  export DB_NAME="ci_${GATE//-/_}"
}

case "$GATE" in
  static)
    # Tenant guards: exit 1 on any violation.
    "$PY" scripts/w0_03e_a2c_tenant_boundary_guard.py
    "$PY" scripts/w0_03e_a1_tenant_access_guard.py
    ;;

  coverage)
    # Every backend/tests/test_*.py is in exactly one gate, or in the legacy
    # live-server list. Static check, no database.
    "$PY" "$ROOT/ops/ci/gates.py" coverage
    ;;

  w0)
    # W0 runs DB-free. main carries known failures (legacy_routes etc.); the
    # gate fails only on a failure that is NOT in ops/ci/w0_known_failures.txt,
    # and reports known failures that started passing. Nothing is skipped or
    # deselected: every test runs and every failure is in the report.
    gate_files w0
    set +e
    pytest_gate w0 "${FILES[@]}" -rf > "$OUT/w0.log" 2>&1
    set -e
    tail -5 "$OUT/w0.log"
    "$PY" "$ROOT/ops/ci/compare_failures.py" "$OUT/w0.xml" "$ROOT/ops/ci/w0_known_failures.txt"
    ;;

  r0)
    need_mongo
    gate_files r0
    pytest_gate r0 "${FILES[@]}"
    ;;

  sec)
    need_mongo
    export PERMISSION_SERVICE_MODE=enforce
    gate_files sec
    pytest_gate sec "${FILES[@]}"
    ;;

  pay)
    need_mongo
    gate_files pay
    pytest_gate pay "${FILES[@]}"
    ;;

  warehouse)
    need_mongo
    export PERMISSION_SERVICE_MODE=enforce WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO=1
    # test_warehouse_canonical_*, test_wh_fix_*, test_fix_wh_* and the PR55
    # probes: those on tests/warehouse_canonical_conftest.py skip without
    # WAREHOUSE_CANONICAL_REQUIRE_REAL_MONGO=1 and require enforce (its header);
    # the PAY-01-harness ones parametrise off/shadow/enforce themselves.
    gate_files warehouse
    pytest_gate warehouse "${FILES[@]}"
    ;;

  tasks)
    # Every task suite (test_<area>_<NN>_*, test_prN_*) not in another gate.
    need_mongo
    gate_files tasks
    pytest_gate tasks "${FILES[@]}"
    ;;

  release)
    "$PY" -m pytest -q -p no:cacheprovider -o junit_family=xunit2 \
      --junitxml="$OUT/release.xml" "$ROOT/ops/release/tests"
    ;;

  *)
    echo "unknown gate: $GATE" >&2; exit 2 ;;
esac
