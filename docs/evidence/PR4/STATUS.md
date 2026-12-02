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

## AUDIT-2 fixes (Р157, one correction package on `da939c72`)
Line numbers are on the head that also holds Р158 (below).
One package for B1, B2, M1, M2, M3, m1, m4, m5, m6. New tests: `backend/tests/test_pr4_audit2_fixes.py`
(tasks gate, `gates.py coverage` rc 0). Each test runs on mongomock locally and on the real
replica set in CI.

| Finding | Change (file:line on the new head) | Tests (`test_pr4_audit2_fixes.py`) |
|---|---|---|
| **B1** hours rounded to 0.1 before the formula | `labor_cost_reader.py:363` `exact_hours` (exact Decimal sum), `:474` `run_earned_at` uses it (was `round(Σ, 1)`); `:488` an Hourly run also records `rate_rule` + `salary_line_amounts` (its earned amount, rounded once, split over its lines) and `:958` the reader costs paid / batched Hourly lines by them, so P&L of paid lines == what the run paid, to the cent. `pay_runs.py:566`, `:770` `approved_hours` is display only, now 2 decimals (7.25, not 7.2). | `test_b1_hours_are_not_rounded_before_the_formula` (20 €/h × 7.25 h = 145 in pay run, reader, P&L, before and after payment; monthly 2 200 → 90.63; 12.37 × 7.33 → 90.67), `test_b1_hourly_paid_lines_cost_exactly_what_the_run_earned` |
| **B2** remainder paid twice when run A is confirmed but not paid | `pay_runs.py:137–172` `_carry_in`: Σ carry-out of PAID rows (as before) **minus** the `carry_in` of the worker's rows in `confirmed` / `paying` / `payment_failed` runs (`CARRY_RESERVED`, rows not reopened, paid_now > 0). | `test_b2_a_paid_then_b_carries_once`, `test_b2_a_confirmed_unpaid_then_b_does_not_take_the_remainder_again` (Σ paid + carry == Σ earned), `test_b2_a_reopened_releases_the_remainder` |
| **M1** akord approval not bound to the line version | `labor_quantity_service.py:369` approval stores `line_fingerprint` (worker, day, project, activity, hours, line approval — as Р151 downtime); `labor_cost_reader.py:695` `akord_approval_holds`, `:659` a stale approval is not chosen → blocked „редът е променен…"; a record without fingerprint (LAB-02 data model) holds only while the line was not approved again after it. `labor_quantity_service.py:445` `void_for_line_change` (status `voided`, kept, AuditEvent `labor_quantity.voided`), called by `daily_reports.py:559` reset. Frontend label `voided` (`laborQuantities.js`). | `test_m1_reset_voids_the_akord_quantity_and_a_new_one_is_needed`, `test_m1_reader_refuses_a_stale_approval_even_if_no_writer_voided_it`, `test_m1_record_without_fingerprint_holds_only_until_the_line_is_approved_again` |
| **M2** downtime and akord quantity on one line | `labor_quantity_service.py:113` `refuse_if_downtime` on enter (`:280`) and approve (`:345`) → 409 `LINE_IS_DOWNTIME`; `labor_downtime_service.py:83`, `:120` classify refused while an approved or pending quantity is on the line → 409 `LINE_HAS_AKORD_QUANTITY`. | `test_m2_no_downtime_on_a_line_with_an_akord_quantity[approved/pending]`, `test_m2_no_akord_quantity_on_a_downtime_line_until_it_is_voided`, `test_m2_approval_of_a_pending_quantity_is_refused_on_a_downtime_line` |
| **M3** silent cap at 5 000 rows | `report_normalizer.py:66` flat lines `to_list(None)`; `:117` old format: worker / date filters moved into the query, `to_list(None)`; `labor_cost_reader.py:641`, `:737`, `clock_sessions`, `manual_entries` no cap; `pay_runs.py:672`, `:680` the pay run preview read at most 200 active workers / profiles — now all. No cap is left, so nothing fails loudly or under-counts. | `test_m3_reader_reads_more_than_5000_flat_lines` (5 001 lines), `test_m3_old_format_worker_filter_is_in_the_query` (5 001 old reports) |
| **m1** retry after a failure / crash created a second run | `pay_runs.py:1208` the run stores `create_idempotency_key` in the same insert; `:990` before writing (fresh or retried key) and on a reservation left `started`, a run already written under the key is replayed and the key completed. The replayed run keeps its `op_lock` (mark-paid refuses it, audit-check flags it): recovery is visible. | `test_m1_create_that_failed_after_writing_the_run_replays_it` |
| **m4** remainder of a worker without lines in the month-end week not rounded | `pay_runs.py:735–749` the month-closing preview also lists a worker with carry > 0 and NO line in the period (paid or not); `:175` `_roundup_sources` = the lines of his latest paid row. | `test_m4_remainder_without_lines_is_rounded_up_and_costed`, `test_m4_not_listed_outside_the_month_end_or_without_a_remainder` |
| **m5** round-up without report lines not in the cost | `pay_runs.py:100–118` `_roundup_fields`: no own lines → split over those source lines, `roundup_line_ids` recorded; `labor_cost_reader.py:1026`, `:1039` `foreign_roundups` adds it to their cost (confirmed / paid runs, rows not reopened); `pay_runs.py:1325` the allocation of such a row is `carried_remainder`, validation match (no false audit-check alarm). | in `test_m4_remainder_without_lines_is_rounded_up_and_costed`: lines' cost 455.00 == Σ salary outflows 454 + 1 == P&L |
| **m6** new routes without module M4 | `labor_quantities.py:27` every route `Depends(require_m4)` (as `/daily-reports`). | `test_m6_labor_quantity_routes_need_module_m4[list/downtime/enter/classify/terms]` (403, nothing written; 200 with M4) |

**B2 choice and why.** The two options were (a) a second pay run of the worker is refused while
the first is unpaid, or (b) the remainder already written into an unpaid run is not written again.
I chose (b): it changes nothing Krum does — a second (also overlapping) run stays possible, which
the pt.123.bg import showed is how slips are paid — and nothing he sees except the wrong number
(B gets 0 instead of the same remainder again). It keeps FIX-PAY-05's rule "only a paid run
carries" (`test_only_a_paid_run_carries` unchanged). Σ paid + carry stays Σ earned: when A is
paid its own remainder carries; when A is reopened, its reservation is released.

**Changed test expectations: none.** Fixture-only change: in `test_lab_akord_01_quantity_approval.py`
and `test_pr4_downtime_r151.py` the second tenant gets an enterprise subscription, so its calls still
reach the tenant check (404) and not the new module check (403) — the asserted 404 is unchanged.

**Evidence files:** PM-01 / SEC-02 were not regenerated (no local replica set). The new M4 check does
not change any PM-01 status: the ST-01 seed tenants have an active enterprise subscription
(`ops/staging/seed_synthetic.py`), so M4 passes and the route answers as before; the CI sec gate's
real-Mongo PM-01 comparison checks this.

**Note (not changed):** an approved, not yet paid Hourly / monthly line is costed per day (a
forecast of the next run); a run over several days rounds once, so before payment the two can differ
by a cent. Paid / batched lines cost exactly what their run paid.

**Recorded debt, not fixed (Р157):**
- m2: `POST /work-sessions/{id}/split` counts an approved session twice (API only, old).
- m3: the old clock is in P&L and the financial result but not in full cost and „Приходи/разходи" — until ОП-2 / Р101.

## Р158 — the rate of the work day (Krum 03.12.2026, added to this package)
„Ставката към деня на работа": an approved line keeps the worker's rate at its approval, also
while unpaid; a later change of the profile rate does not change it. Akord stays approved
quantity × unit price (FIX-PAY-03 B).

| What | Where | Tests (`test_pr4_r158_rate_at_work_day.py`) |
|---|---|---|
| The approval stores `rate_snapshot` on the line: pay type, hourly / daily rate, monthly salary, working days, hours per day, `rule` R158, `at` (both stored formats; an old-format report has one per report). Re-approval (after a reset) overwrites it — the rate of the new approval. | `labor_report_service.py:589`, `:678`; `report_normalizer.py:100`, `:174` pass it through; `labor_cost_reader.py:821` `_view` | `test_r158_approved_line_keeps_the_rate_of_its_approval[hourly/daily/monthly]` (approve at 10, profile → 12: preview, reader, P&L, paid run all 10), `test_r158_reapproval_takes_the_rate_of_the_new_approval` |
| Reader: an approved, not yet paid worker-day is costed with today's profile overlaid by the rates of the day's earliest approved line (`day_snapshot`, one rate per work day so a day rate stays once). | `labor_cost_reader.py:371–410` `rate_snapshot` / `with_rates` / `day_snapshot`, `:892` `_batch_profile` | same, plus `test_r158_a_line_approved_after_the_change_takes_the_new_rate[...]` (10 and 12 side by side) |
| Pay run: `run_earned` splits a worker's lines into rate parts (per work day), each computed by the one formula (`run_earned_at`), summed; the row records `rate_basis` R158 and `rate_parts` (rates + line ids). The reader costs a batched / paid line of such a row with the rates its part recorded — a later profile change never moves paid cost. Rows written before keep `frozen_profile`. | `labor_cost_reader.py:437` `run_earned`, `_merge_parts`; `pay_runs.py:365`, `:381` (row fields) | `test_r158_a_line_approved_after_the_change_takes_the_new_rate[...]` (two parts; after payment the profile changes again, cost unchanged) |
| Fallbacks | a line without a snapshot (approved before Р158) → today's profile; a snapshot of another pay type (the worker's pay type itself changed) → today's profile | `test_r158_line_approved_before_the_snapshot_falls_back_to_todays_profile`, `test_r158_a_changed_pay_type_falls_back_to_todays_profile` |

**Old-data debt (ОП-2), no migration:** lines approved before Р158 carry no `rate_snapshot`; while unpaid they
are costed with today's profile (as before). A backfill (e.g. from `work_sessions.hourly_rate_at_date`) needs
its own decision under ОП-2.

**Changed test expectations: none.** `test_fix_pay_04_monthly_hourly::test_monthly_row_paid_before_r110_keeps_what_it_paid`
simulates an old row by removing `salary_rule` from a new one; the reader therefore reads the salary rules of an
R158 row exactly as `frozen_profile` does, and the test passes unchanged.

**Notes:** the rates are on the line document like `labor_cost` already was (same visibility). When a work day has
lines approved at two different rates, the day takes the earliest approval's rate (a day rate is earned once).
