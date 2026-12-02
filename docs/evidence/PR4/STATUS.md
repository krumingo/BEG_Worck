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

## Gates (main → branch)
- pay: 1151 passed → 1244 passed
- tasks: 1362 → 1607 passed
- r0: 1165 → 1165
- sec: branch 153 passed (main is still running)
- warehouse: 1511 → 1459 + 52 failed. Run before the harness fix. The 7 files pass one by one after the fix. The gate needs to be run again.
- w0: 15 known failures. One extra failure (`test_w0_03e_real_mongo::test_r1_offer…`) passes alone on both main and branch. It is probably flaky from parallel use of Mongo. Compare with main's w0 log and run again.
- Frontend Jest: 362 → 369 passed.

## Still to do
- Run the warehouse and w0 gates again on the tip and compare with main's w0.

## Open questions for Krum
1. Downtime of a worker on akord: the line stays under the akord rule (it is paid only with an approved quantity). Should the hours of downtime be paid, and how?
2. DOWNTIME_UNCLASSIFIED and its DQ task (FLOW-019 point 4) are not built.
