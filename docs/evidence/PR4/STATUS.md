# PR 4 (Р152): labor and pay. Status

Branch `claude/pr4-labor-pay`, built on main `6bef0c8b`. No PR, merge or deploy. No real data.

## Merged (each with `git merge --no-ff`, branch history kept)
1. lab-r96-tests `8ed8104e`: no conflict
2. lab-r96-step2-labor-service `fcc3a94d`: conflict in `docs/evidence/PM-01/run_meta.json` (timing only). Kept main's side, then regenerated.
3. lab-r96-step3-one-read `aa2e2909`: no textual conflict. The readers changed by main (project_pnl, project_financial_results, full_cost, revenue_expense, activity_budgets, pay_runs) merged in separate regions.
4. lab-r96-step3b-readers `e8462ff7` (side branch): conflict in `docs/evidence/SEC-02/results.json` (timing and synthetic ids). Kept main's side, then regenerated.
5. fix-pay-03 `a6dc3ca6`, lab-akord-01 `2c62eb53`, fix-pay-04 `62b7efad`, fix-pay-05 `06dc07fa`, fix-pay-06 `59fe3601`, fix-pay-07 `88079fe9`: no textual conflict.

## Merge fixes (main + chain only fail together)
- `report_normalizer` reads `app.db.db` at call time. This fixes 18 failures in test_fix_pay_01/02.
- The C22 warehouse harness patches `app.db`. This fixes 52 failures in the warehouse gate.
- The step 3b test expects the Р110 monthly figure: 112.50 (it was 100).
- Added the route templates for `/labor-quantities` to analytics.js (main's guard test).

## Р152 additions (done)
- Idempotency-Key on POST /pay-runs (from #73): 428, replay, 409. Test file: `test_pr4_payrun_idempotency.py` (16 tests).
- `test_lab_r96_*` added to the tasks gate. `gates.py coverage` gives rc 0.
- AppToaster and the Bulgarian names of the pay types (from #75). Jest: 4 tests.
- Р151 downtime: classify, void, list. AuditEvent FLOW-019. Reader `cost_type` and the downtime component. Downtime part of the pay run row. "Престой" tab. Tests: `test_pr4_downtime_r151.py` (36) and Jest (3).
- Regenerated with the scripts: A2B inventory, PM-01 matrix, SEC-02 results.

## Р133 / PR 1–2 check
- No material, subcontract, revenue or ledger line was changed against main. The only change is a trailing comma next to `material_cost_basis`.
- mark-paid and the salary outflows are unchanged.
- test_pr3_* (with the warehouse environment): 45+33 passed on main and 45+33 on the branch.

## Gates main 6bef0c8b → branch (local replica set, ops/ci/run_gate.sh)
- coverage: main ok → branch rc 0 (5 test_lab_r96_* files now in tasks)
- pay: 1151 passed / 20 xfailed → 1244 passed / 20 xfailed
- tasks: 1362 passed / 42 skipped → 1607 passed / 43 skipped
- r0: 1165 → 1165 passed
- sec: 153 → 153 passed
- static: 0 violations → 0 violations
- w0: 16 failed (15 known + test_w0_03e_real_mongo::test_r1_offer… "new") on main AND on branch — identical;
  that test passes alone on both (environment/order debt, not PR 4)
- warehouse: 1511 passed → re-run on 437ec2b3: 1500 passed / 11 failed (c20, c21 harness);
  fixed in 31b95a6d (c20 11 passed, c21 16 passed alone). A full warehouse gate re-run on the
  tip 31b95a6d was NOT done.
- PR 3 suites (warehouse env): test_pr3_merge_consistency 45, test_pr3_r133 33 passed on main and branch
- frontend jest: 362 → 369 passed

## Not done
- Full warehouse gate on the final tip (only the two fixed files re-run alone).

## Open questions for Krum
1. Downtime of a worker on akord: the line stays under the akord rule (it is paid only with an approved quantity). Should the hours of downtime be paid, and how?
2. DOWNTIME_UNCLASSIFIED and its DQ task (FLOW-019 point 4) are not built.
