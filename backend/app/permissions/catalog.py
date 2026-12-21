"""
W0-02 — Role & permission catalog (FLOW-002).

Two vocabularies live here:

  CANONICAL_ROLES  — the FLOW-002 role vocabulary (stable role_id codes).
  LEGACY_ROLES     — transitional compatibility roles ONLY. They exist so the
                     migration can reproduce the EXACT current behavior of the
                     legacy 8-role string model. They are NOT part of the
                     canonical FLOW-002 vocabulary and are scheduled for removal
                     once their real permission matrix is mapped onto canonical
                     roles (Krum's decision).

The PERMISSION_MATRIX is seeded to REPRODUCE today's behavior — no more, no
less. Actions not yet needed by a migrated route are simply not listed here;
they are added as routes are migrated (see permission_inventory).

IMPORTANT (guardrail G6): do not widen LEGACY_TECHNICIAN / LEGACY_VIEWER "by
meaning" — only by a FLOW or a decision that names the role. Their action sets mirror
the actual checks in the current code, plus the two field rights below:
  - RC90 fix-01: Technician and Driver may propose a Master Data record (FLOW-032
    "Права": the field user proposes, the office approves) and report a problem from
    the site (Р190). No money, no approval, no read of the queue (Р182).
  - Technician: grouped with Worker/Warehousekeeper for asset intake submit
    (routes/assets_intake_pending.py); project access is membership-based, not
    role-based; NOT an approver; cannot create users.
  - Viewer: default role; no admin; any read it has today is gated by
    project_team membership, never by a company-wide role. So at company scope
    it grants nothing elevated.
"""
from typing import Dict, Set

# ---------------------------------------------------------------------------
# Action registry. Names are "<domain>.<verb>". Only the actions needed by the
# PR-1 migrated routes plus the coarse admin gate are defined now.
# ---------------------------------------------------------------------------
ACTIONS: Set[str] = {
    "admin.access",          # coarse gate behind the legacy require_admin
    "user.create",
    "user.update",
    "user.delete",
    "user.read",
    "budget.read",
    "budget.write",
    "asset_intake.submit",
    "asset_intake.approve",
    # W0-03 Master Data (FLOW-032 "Права"): the field proposes, the office maps
    # and corrects, the administrator merges and archives, the Owner approves
    # what carries financial or historical weight.
    "master_data.pending.propose",
    "master_data.pending.read",
    "master_data.pending.approve",
    "master_data.pending.reject",
    "master_data.entity.read",
    # W0-03D merge/redirect (FLOW-032 "Права": the administrator merges). Not
    # granted to any role below except through Owner/Admin's full set; every
    # other role is denied. Execution additionally needs a trusted Approval,
    # which the W0-07 runtime does not provide yet — so it fails closed.
    "master_data.merge.preview",
    "master_data.merge.execute",
    "master_data.unmerge.execute",
    # W0-03E legacy migration (FLOW-032 "Права"; CLAUDE.md §8 critical migration).
    # Owner/Admin only through their full set; the office may decide pending
    # legacy mappings. Every write additionally needs trusted Approval (W0-07),
    # so it fails closed in this build.
    "master_data.migration.plan",
    "master_data.migration.execute",
    "master_data.migration.rollback",
    "master_data.migration.map",
    # In MASTER_DATA_MODE=enforce a legacy identity hard delete is a Master Data
    # adapter write and needs this action; default deny for every other role.
    "master_data.legacy.delete",
    # SEC-01 (R14, Krum 06.11.2026; PM-01 §5.1): money writes are for the finance
    # roles only — Owner/Admin (full set) and Accountant. Same rule as the sibling
    # writes (routes/clients.py:27-29, routes/finance.py:36-38). One action per
    # endpoint; no other role is granted any of them.
    "finance.cash_transaction.create",       # POST /api/finance/cash-transactions
    "finance.overhead_transaction.create",   # POST /api/finance/overhead-transactions
    "finance.bonus_payment.create",          # POST /api/finance/bonus-payments
    "finance.overhead_snapshot.create",      # POST /api/overhead-snapshots
    "pricing.project_modifier.update",       # PUT  /api/price-modifiers/project/{project_id}
    "labor.entry.create",                    # POST /api/labor-entries
    "material_waste.entry.create",           # POST /api/projects/{project_id}/material-waste
    "project.client_link.update",            # PATCH /api/projects/{project_id}/client-link
                                             # + PUT/POST /api/projects when owner_* changes (C01)
    # SEC-01-C01 (R14 + R16, Krum 06.11.2026): every other write route on the same
    # resources. One action per endpoint.
    "labor.work_report_sync.execute",        # POST /api/labor-entries/sync-from-work-reports
    "labor.package_recompute.execute",       # POST /api/execution-packages/recompute-labor/{project_id}
    "finance.overhead_snapshot_compute.execute",  # POST /api/overhead/snapshots/compute
    "pricing.project_modifier.delete",       # DELETE /api/price-modifiers/project/{project_id} (refused 409)
    "pricing.org_modifier.update",           # PUT  /api/price-modifiers/org (Owner/Admin only)
    # SEC-01-C02 (R14, Krum 06.11.2026; FLOW Guard FG-27, FG-30): the remaining money
    # writes a Viewer could reach. One action per endpoint; finance roles only.
    "finance.subcontractor_payment.create",  # POST /api/subcontractor-payments (FG-27)
    "revenue.client_act_confirm.execute",    # POST /api/client-acts/{act_id}/confirm
    # ACT-01 (#77, R14): a client act carries client prices and a receivable
    "revenue.client_act.create",             # POST /api/client-acts
    "subcontract.act_confirm.execute",       # POST /api/subcontractor-acts/{act_id}/confirm
    "procurement.supplier_invoice.update",   # PUT  /api/supplier-invoices/{inv_id}
    "overhead.worker_calendar.create",       # POST /api/worker-calendar
    "overhead.worker_calendar.update",       # PUT  /api/worker-calendar/{entry_id}
    "overhead.worker_calendar_bulk.execute", # POST /api/worker-calendar/bulk
    "overhead.worker_calendar_sync.execute", # POST /api/worker-calendar/sync-from-sessions
    "finance.overhead_allocation.execute",   # POST /api/overhead-allocation/compute/{project_id}
    "ocr_invoice.intake.approve",            # PUT  /api/ocr-invoice/{intake_id}/approve
    "sales.sale_commit.execute",             # POST /api/sales/commit
    "pricing.material_price_refresh.execute",  # POST /api/pricing/refresh
    # SUB-ADV-01 (R39 + R40, Krum 07.11.2026; FLOW-021 "аванс без прихващане/остатък"):
    # the advance to a subcontractor and its explicit deduction on an act.
    "finance.subcontractor_advance.create",     # POST /api/subcontractor-packages/{pkg_id}/advances
    "subcontract.advance_deduction.execute",    # POST /api/subcontractor-acts/{act_id}/advance-deduction
    # П2 step 2 (Р117–Р119, FIXES_2026-11-16): reversal through the Payment Core and the
    # second person above the firm's limit.
    "finance.subcontractor_payment_reversal.execute",    # POST /api/subcontractor-payments/{payment_id}/reversal
    "finance.subcontractor_advance_reversal.execute",    # POST /api/subcontractor-packages/{pkg_id}/advances/{advance_id}/reversal
    "finance.payment_approval.approve",         # POST /api/payment-approvals/{approval_id}/approve
    "finance.payment_approval_reject.execute",          # POST /api/payment-approvals/{approval_id}/reject
    "finance.payment_approval_limit.update",    # PUT  /api/settings/payment-approval-limit (Owner/Admin)
    # OFF-02 (R67, Krum 09.11.2026; FG-350, OFF89-N1): offers are created and changed
    # ONLY by Owner, Admin and Accountant — the roles that see the prices. One action per
    # endpoint; no other role holds any of them. The client's own answer by magic link is
    # not a staff write and has no action.
    "offers.offer.create",                      # POST /api/offers
    "offers.offer.update",                      # PUT  /api/offers/{offer_id}
    "offers.offer_lines.update",                # PUT  /api/offers/{offer_id}/lines
    "offers.offer_send.execute",                # POST /api/offers/{offer_id}/send
    "offers.offer_accept.execute",              # POST /api/offers/{offer_id}/accept (internal, for the client)
    "offers.offer_reject.execute",              # POST /api/offers/{offer_id}/reject (internal, for the client)
    "offers.offer_version.create",              # POST /api/offers/{offer_id}/new-version
    "offers.offer_cancel.execute",              # POST /api/offers/{offer_id}/cancel
    "offers.offer.delete",                      # DELETE /api/offers/{offer_id}
    "offers.offer_import.create",               # POST /api/offers/import-confirm
    "offers.offer_snapshot.create",             # POST /api/offers/{offer_id}/versions
    "offers.offer_snapshot_restore.execute",    # POST /api/offers/{offer_id}/versions/{version_number}/restore
    "offers.offer_snapshot.delete",             # DELETE /api/offers/{offer_id}/versions/{version_number}
    "offers.offer_from_extra_works.create",     # POST /api/extra-works/create-offer
    "offers.offer_from_smr.create",             # POST /api/projects/{project_id}/smr-to-offer
    "offers.offer_from_missing_smr.create",     # POST /api/missing-smr/{item_id}/to-offer
    "offers.offer_from_missing_smr_batch.create", # POST /api/missing-smr/batch-to-offer
    "offers.offer_from_smr_analysis.create",    # POST /api/smr-analyses/{analysis_id}/to-offer
    "offers.offer_budget.update",                # PUT /api/offer-budgets/{offer_id} (FG-472)
    # ------------------------------------------------------------------
    # LIVE-OPS-01 / TASK 5C — Canonical warehouse/stock core (FLOW-009).
    # Every canonical movement command is denied by default and granted
    # only through an explicit RoleAssignment carrying the exact action
    # + object scope. The outer route gate `warehouse.write_command` is
    # a coarse gate kept wide; the per-action gate below is what
    # Permission Service actually evaluates.
    # ------------------------------------------------------------------
    "warehouse.write_command",                      # coarse route gate (outer)
    "warehouse.receive_from_supplier",
    "warehouse.receive_from_supplier_to_project",
    "warehouse.reserve",
    "warehouse.release_reservation",
    "warehouse.dispatch_to_project",
    "warehouse.accept_delivery",
    "warehouse.transfer_project_to_warehouse",
    "warehouse.transfer_project_to_project",
    "warehouse.transfer_warehouse_to_warehouse",
    "warehouse.consume_smr",
    "warehouse.return_to_supplier",
    "warehouse.write_off",
    # 5C-C26 Addendum B — Р27: the dedicated route gate of
    # POST /warehouse/canonical/project-writeoff (write-off „фира" FROM A
    # PROJECT only). Who holds it and on which projects: PROJECT_WRITEOFF_RULE.
    "warehouse.project_writeoff",
    # 5C-C26j — Р35: read the central warehouse (stock + prices, no
    # movements) and the per-project purchase price history. Who and where:
    # CENTRAL_STOCK_READ_ROLES / PRICE_HISTORY_RULE.
    "warehouse.read_central_stock",
    "warehouse.read_price_history",
    "warehouse.revision_adjustment",
    "warehouse.quarantine_entry",
    "warehouse.quarantine_release",
    "warehouse.read_stock",
    "warehouse.read_history",
    # Migration-readiness is read-only / dry-run only; execute always 405.
    "warehouse.migration.readiness",
    "warehouse.migration.execute",
}

# ---------------------------------------------------------------------------
# SEC-02 (R20, Krum 06.11.2026; FLOW-002, FLOW-010; PM-01 §5.2, FG-1/12/14/15):
# reading money. The registry of every guarded GET is app/permissions/finance_read.py
# (endpoint -> action -> rule -> canon source); the actions are listed here so the
# catalog stays the one place that says who holds what.
#
#   FINANCE_READ_ACTIONS     company finance AND project money that only the finance
#                            roles read (R20 rules 1 + 2): Owner/Admin (full set) and
#                            Accountant, company scope. No other role, member or not.
#   PROJECT_BUDGET_READ_ACTIONS
#                            R20: the Technical Manager (canonical role_id
#                            ``site_manager``, FG-14) reads budget + spent + remaining of
#                            the projects they are a MEMBER of — granted only on the
#                            project-scope assignment mirroring that membership
#                            (project_membership_actions below), never company-wide.
#                            Finance roles read it everywhere.
#   MONEY_VALUES_READ        "may this caller see money values" on a shared screen whose
#                            rule is "hide the values" (R20 rule 5; FG-1/FG-15 labor
#                            rates, all-reports). Finance roles only, company scope.
# FG-12: a project-scope assignment never carries a FINANCE_READ action or
# MONEY_VALUES_READ, so combining a company role with project memberships can never
# widen money reads beyond what the company role already gives.
# ---------------------------------------------------------------------------
from app.permissions.finance_read import (                       # noqa: E402
    FINANCE_READ_ACTIONS, PROJECT_BUDGET_READ_ACTIONS, MONEY_VALUES_READ,
    EMPLOYEE_FILE_ACTION, SUBSCRIPTION_PRICE_READ,
)
# SUBSCRIPTION_PRICE_READ (SEC-02-B): Owner/Admin only — through their full set.
ACTIONS |= (FINANCE_READ_ACTIONS | PROJECT_BUDGET_READ_ACTIONS | {MONEY_VALUES_READ}
            | {EMPLOYEE_FILE_ACTION, SUBSCRIPTION_PRICE_READ})
SEC02_ACCOUNTANT_READ_ACTIONS: Set[str] = (
    FINANCE_READ_ACTIONS | PROJECT_BUDGET_READ_ACTIONS | {MONEY_VALUES_READ}
    | {EMPLOYEE_FILE_ACTION})
# SEC-02-A (D9): the Technical Manager opens the employee file at company scope; the
# handler gives him the no-money version of his own projects only.
SEC02_SITE_MANAGER_COMPANY_ACTIONS: Set[str] = {EMPLOYEE_FILE_ACTION}

# SEC-01: the money-write actions above, granted to Accountant (Owner/Admin get them
# through their full set).
MONEY_WRITE_ACTIONS: Set[str] = {
    "finance.cash_transaction.create",
    "finance.overhead_transaction.create",
    "finance.bonus_payment.create",
    "finance.overhead_snapshot.create",
    "pricing.project_modifier.update",
    "labor.entry.create",
    "material_waste.entry.create",
    "project.client_link.update",
    # SEC-01-C01
    "labor.work_report_sync.execute",
    "labor.package_recompute.execute",
    "finance.overhead_snapshot_compute.execute",
    "pricing.project_modifier.delete",
    # ACT-01 (#77): POST /api/client-acts — finance roles only (R14), the C01 rule
    "revenue.client_act.create",
}
# SEC-01-C02 (R14; FG-27, FG-30): same rule, same holders (Owner/Admin/Accountant).
MONEY_WRITE_ACTIONS_C02: Set[str] = {
    "finance.subcontractor_payment.create",
    "revenue.client_act_confirm.execute",
    "subcontract.act_confirm.execute",
    "procurement.supplier_invoice.update",
    "overhead.worker_calendar.create",
    "overhead.worker_calendar.update",
    "overhead.worker_calendar_bulk.execute",
    "overhead.worker_calendar_sync.execute",
    "finance.overhead_allocation.execute",
    "ocr_invoice.intake.approve",
    "sales.sale_commit.execute",
    "pricing.material_price_refresh.execute",
}
MONEY_WRITE_ACTIONS |= MONEY_WRITE_ACTIONS_C02

# OFF-02 (R67): the offer writes, granted to Accountant (Owner/Admin get them through
# their full set). Kept apart from MONEY_WRITE_ACTIONS (SEC-01's exact set).
OFFER_WRITE_ACTIONS: Set[str] = {
    "offers.offer.create",
    "offers.offer.update",
    "offers.offer_lines.update",
    "offers.offer_send.execute",
    "offers.offer_accept.execute",
    "offers.offer_reject.execute",
    "offers.offer_version.create",
    "offers.offer_cancel.execute",
    "offers.offer.delete",
    "offers.offer_import.create",
    "offers.offer_snapshot.create",
    "offers.offer_snapshot_restore.execute",
    "offers.offer_snapshot.delete",
    "offers.offer_from_extra_works.create",
    "offers.offer_from_smr.create",
    "offers.offer_from_missing_smr.create",
    "offers.offer_from_missing_smr_batch.create",
    "offers.offer_from_smr_analysis.create",
    "offers.offer_budget.update",
}

# SUB-ADV-01 (R39, Krum 07.11.2026): "Дава го само Owner или Accountant" — the advance is
# granted to Owner and Accountant ONLY; Admin is taken out of its full set below (the one
# action Admin does not hold). Kept apart from MONEY_WRITE_ACTIONS (Owner/Admin/Accountant).
SUBCONTRACTOR_ADVANCE_ACTIONS: Set[str] = {"finance.subcontractor_advance.create"}
# The deduction of an advance on an act settles part of what is owed for that act — the
# same holders as the subcontractor payment it accompanies (Owner/Admin/Accountant, R14).
SUBCONTRACTOR_ADVANCE_DEDUCTION_ACTIONS: Set[str] = {"subcontract.advance_deduction.execute"}

# П2 step 2 (Р117–Р119). The reversal of an ordinary subcontractor payment: the payment's
# holders (Owner/Admin/Accountant). The reversal of an advance: the advance's holders (R39,
# Owner/Accountant — Admin is taken out of its full set below, as for the advance).
# The second person's answer: Owner/Admin/Accountant (Р118). The limit itself: Owner/Admin
# only, through their full set (FIXES_2026-11-16 Q2) — never granted to the Accountant.
SUBCONTRACTOR_PAYMENT_REVERSE_ACTIONS: Set[str] = {"finance.subcontractor_payment_reversal.execute"}
SUBCONTRACTOR_ADVANCE_REVERSE_ACTIONS: Set[str] = {"finance.subcontractor_advance_reversal.execute"}
PAYMENT_APPROVAL_ACTIONS: Set[str] = {"finance.payment_approval.approve",
                                      "finance.payment_approval_reject.execute"}
PAYMENT_APPROVAL_LIMIT_ACTIONS: Set[str] = {"finance.payment_approval_limit.update"}

# FIX-WH-02 (Р126, Krum 29.11.2026): the office resolves a site receipt that has no
# invoice line (link to an invoice line / warehouse issue / other explanation) and
# reads its inbox — the finance roles: Owner/Admin (full set) and Accountant. The
# technician's check of an invoice line (Р126 (б)) is decided by project membership
# in the handler (services/site_receipt_match.technician_project_ids), not here.
R126_OFFICE_ACTIONS: Set[str] = {
    "material.site_receipt_resolve.execute",
    "material.site_receipt_inbox.read",
}
ACTIONS |= R126_OFFICE_ACTIONS

# RC90 fix-01 — rights the packages asked for and the canon names a role for. The routes
# (WP-15, WP-16) still decide with their own role checks; what was asked for and NOT added,
# and why, is in docs/ops/RC90_FIX01_NOTES.md.
#   field_problem.create — „Проблем“ from the phone: Р190 (3) names the board of the
#       worker, of the technician and of the driver; FLOW-037 §3.1/§8 the site manager,
#       §3.4 the worker.
#   audit.event.read — the audit screen: FLOW-040 §11 (role → view). HOW MUCH a role sees
#       (level, projects, masked amounts, no pay for the administrator) is not a catalog
#       answer; app/services/audit_view.py filters. A worker / driver sees only his own
#       events (L0, "няма достъп до общия audit") and gets no right here.
FIELD_PROBLEM_CREATE = "field_problem.create"
AUDIT_EVENT_READ = "audit.event.read"
ACTIONS |= {FIELD_PROBLEM_CREATE, AUDIT_EVENT_READ}

# SEC-01-C01 (R16, Krum 06.11.2026): labor entries and material waste. Owner/Admin/
# Accountant everywhere (company scope, above); SiteManager and Technician ONLY on the
# projects they are members of — granted on the project-scope assignment that mirrors
# the project_team membership (app/permissions/sync.py, scripts/w0_02_bootstrap_*),
# never at company scope. Viewer/Driver/every other role: never, member or not.
FIELD_COST_WRITE_ACTIONS: Set[str] = {
    "labor.entry.create",
    "labor.work_report_sync.execute",
    "labor.package_recompute.execute",
    "material_waste.entry.create",
}
# role_id (canonical or legacy) of the company roles R16 lets write on member projects.
FIELD_COST_MEMBER_ROLE_IDS: Set[str] = {"site_manager", "LEGACY_TECHNICIAN"}
# SEC-02 (R20, FG-14): the company role that reads the budget view of member projects.
PROJECT_BUDGET_MEMBER_ROLE_IDS: Set[str] = {"site_manager"}

# SEC-01-C01: Owner/Admin only (the existing rule of PUT /price-modifiers/org,
# routes/price_modifiers.py) — through their full set; granted to no other role.
ORG_PRICING_ACTIONS: Set[str] = {"pricing.org_modifier.update"}

# Verbs whose DENIAL is security/business significant and must be audited
# (guardrail: do not flood the chain with ordinary read/list denials).
SIGNIFICANT_VERBS: Set[str] = {
    "create", "update", "delete", "approve", "execute",
    "pay", "payment", "export", "download", "rollback",
}

# Reason codes that are always audited on denial, regardless of the verb.
ALWAYS_AUDIT_REASONS: Set[str] = {"CROSS_TENANT", "SCOPE_MISMATCH"}


def is_significant_action(action: str) -> bool:
    """A denial of this action is worth an audit event."""
    if action.startswith("permission.") or action.startswith("ai."):
        return True
    verb = action.rsplit(".", 1)[-1]
    return verb in SIGNIFICANT_VERBS


# ---------------------------------------------------------------------------
# Canonical FLOW-002 roles. label_bg is the canonical Bulgarian label.
# ---------------------------------------------------------------------------
_ALL = set(ACTIONS)

# SCOPE RULE (matches legacy `can_access_project`): only Owner/Admin get
# project DATA actions (budget.read/write) company-wide. For every other role
# access to a project's data comes ONLY from a PROJECT-scope assignment created
# from project_team membership (see the migration backfill). So company-scope
# non-admin roles do NOT list budget.* — otherwise a company role would read
# every project, which is broader than today's membership-based access.
# Exception (SEC-02-C, R20, Krum 06.11.2026): Accountant holds budget.read (READ only)
# company-wide — R20 gives the finance roles every project's money.
CANONICAL_ROLES: Dict[str, dict] = {
    "owner":           {"label_bg": "Owner / Крум",          "actions": set(_ALL)},
    "admin":           {"label_bg": "Администратор",          "actions": set(_ALL) - SUBCONTRACTOR_ADVANCE_ACTIONS
                                                                      - SUBCONTRACTOR_ADVANCE_REVERSE_ACTIONS},
    "site_manager":    {"label_bg": "Технически ръководител", "actions": {"user.read", "asset_intake.submit",
                                                                      "master_data.pending.propose",
                                                                      "master_data.pending.read",
                                                                      "master_data.entity.read",
                                                                      # TASK 5C: site technical lead accepts deliveries
                                                                      # and consumes stock on SMR; project scope is required.
                                                                      "warehouse.write_command",
                                                                      "warehouse.accept_delivery",
                                                                      "warehouse.consume_smr",
                                                                      "warehouse.transfer_project_to_warehouse",
                                                                      "warehouse.transfer_project_to_project",
                                                                      "warehouse.quarantine_entry",
                                                                      # Р27: project write-off, member projects only.
                                                                      "warehouse.project_writeoff",
                                                                      # Р35: central warehouse read + price history.
                                                                      "warehouse.read_central_stock",
                                                                      "warehouse.read_price_history",
                                                                      "warehouse.read_stock",
                                                                      "warehouse.read_history",
                                                                      # SEC-02 (R20, D9): the employee file, no money
                                                                      *SEC02_SITE_MANAGER_COMPANY_ACTIONS,
                                                                      # RC90 fix-01: FLOW-037 §8; FLOW-040 §11 (L1)
                                                                      FIELD_PROBLEM_CREATE, AUDIT_EVENT_READ}},
    "project_manager": {"label_bg": "Проектен мениджър",      "actions": {"user.read", "asset_intake.submit",
                                                                      "master_data.pending.propose",
                                                                      "master_data.pending.read",
                                                                      "master_data.entity.read",
                                                                      # TASK 5C: PM reads everything in scope; may authorize
                                                                      # revisions and write-offs within their project scope.
                                                                      "warehouse.write_command",
                                                                      "warehouse.consume_smr",
                                                                      "warehouse.transfer_project_to_warehouse",
                                                                      "warehouse.transfer_project_to_project",
                                                                      "warehouse.quarantine_entry",
                                                                      "warehouse.quarantine_release",
                                                                      "warehouse.write_off",
                                                                      # Р27: project write-off, own projects only.
                                                                      "warehouse.project_writeoff",
                                                                      "warehouse.revision_adjustment",
                                                                      "warehouse.read_stock",
                                                                      "warehouse.read_history",
                                                                      "warehouse.migration.readiness",
                                                                      AUDIT_EVENT_READ}},   # RC90 fix-01: FLOW-040 §11 (L1)
    "accountant":      {"label_bg": "Счетоводство",           "actions": {"user.read",
                                                                      "master_data.pending.read",
                                                                      "master_data.entity.read",
                                                                      # TASK 5C: accounting reads only, no stock writes —
                                                                      # except Р27: project write-off („фира") everywhere.
                                                                      "warehouse.project_writeoff",
                                                                      # Р35: central warehouse + price history.
                                                                      "warehouse.read_central_stock",
                                                                      "warehouse.read_price_history",
                                                                      "warehouse.read_stock",
                                                                      "warehouse.read_history",
                                                                      # SEC-01 (R14): the money writes.
                                                                      *MONEY_WRITE_ACTIONS,
                                                                      # SEC-02 (R20): the finance reads
                                                                      *SEC02_ACCOUNTANT_READ_ACTIONS,
                                                                      # SEC-02-C (R20, B-D1): the
                                                                      # finance role reads every
                                                                      # project's budget — company
                                                                      # scope, read only.
                                                                      "budget.read",
                                                                      # OFF-02 (R67): the offer writes
                                                                      *OFFER_WRITE_ACTIONS,
                                                                      # SUB-ADV-01 (R39): the advance and its deduction
                                                                      *SUBCONTRACTOR_ADVANCE_ACTIONS,
                                                                      *SUBCONTRACTOR_ADVANCE_DEDUCTION_ACTIONS,
                                                                      # П2 step 2: reversals + the
                                                                      # second person (not the limit)
                                                                      *SUBCONTRACTOR_PAYMENT_REVERSE_ACTIONS,
                                                                      *SUBCONTRACTOR_ADVANCE_REVERSE_ACTIONS,
                                                                      *PAYMENT_APPROVAL_ACTIONS,
                                                                      # FIX-WH-02 (Р126): the office inbox
                                                                      *R126_OFFICE_ACTIONS,
                                                                      AUDIT_EVENT_READ}},   # RC90 fix-01: FLOW-040 §11 (L2)
    "warehouse":       {"label_bg": "Склад",                  "actions": {"asset_intake.submit",
                                                                      "master_data.pending.propose",
                                                                      "master_data.entity.read",
                                                                      # TASK 5C: warehouse operator — stock-floor commands only.
                                                                      # Not permitted: receive-to-project (procurement decision),
                                                                      # return-to-supplier (procurement decision),
                                                                      # revision (owner/admin), migration (admin).
                                                                      "warehouse.write_command",
                                                                      "warehouse.receive_from_supplier",
                                                                      "warehouse.reserve",
                                                                      "warehouse.release_reservation",
                                                                      "warehouse.dispatch_to_project",
                                                                      "warehouse.accept_delivery",
                                                                      "warehouse.transfer_project_to_warehouse",
                                                                      "warehouse.transfer_warehouse_to_warehouse",
                                                                      "warehouse.quarantine_entry",
                                                                      "warehouse.quarantine_release",
                                                                      "warehouse.read_stock",
                                                                      "warehouse.read_central_stock",
                                                                      "warehouse.read_history",
                                                                      AUDIT_EVENT_READ}},   # RC90 fix-01: FLOW-040 §11 (L1)
    "procurement":     {"label_bg": "Снабдител",              "actions": {"asset_intake.submit",
                                                                      "master_data.pending.propose",
                                                                      "master_data.entity.read",
                                                                      # TASK 5C: procurement handles supplier side.
                                                                      "warehouse.write_command",
                                                                      "warehouse.receive_from_supplier",
                                                                      "warehouse.receive_from_supplier_to_project",
                                                                      "warehouse.return_to_supplier",
                                                                      "warehouse.read_stock",
                                                                      "warehouse.read_central_stock",
                                                                      "warehouse.read_history"}},
    "office":          {"label_bg": "Офис",                   "actions": {"user.read",
                                                                      "master_data.pending.propose",
                                                                      "master_data.pending.read",
                                                                      "master_data.pending.approve",
                                                                      "master_data.pending.reject",
                                                                      "master_data.entity.read",
                                                                      "master_data.migration.map"}},
    "worker":          {"label_bg": "Работник",               "actions": {"asset_intake.submit",
                                                                      "master_data.pending.propose",
                                                                      FIELD_PROBLEM_CREATE}},   # RC90 fix-01: Р190
    # RC90 fix-01: FLOW-032 "Права" (the field proposes) and Р190. Nothing else: no money.
    "driver":          {"label_bg": "Шофьор",                 "actions": {"master_data.pending.propose",
                                                                      FIELD_PROBLEM_CREATE}},
    # AI gets no blanket actions; it acts <= the delegating human (FLOW-002).
    "ai_service":      {"label_bg": "AI service role",        "actions": set()},
}

# 5C-C26 Addendum B — Р27 (Крум 06.11.2026, FG-21; follows Р16): who may
# write off „фира" FROM A PROJECT, and where. Decided by
# app/services/warehouse_movements/write_off_policy.py from the caller's
# active RoleAssignments and project_team rows:
#   everywhere  — on every project of the tenant;
#   own_project — a project-scope assignment of the role on that project, or
#                 an active, in-date project_team row;
#   member      — only an active, in-date project_team row on that project.
# The legacy Technician is entitled ONLY through membership (like
# PROJECT_MEMBER_ACTIONS): its company-wide action set never holds it (W0-02 invariant). Every role not listed → 403.
PROJECT_WRITEOFF_ACTION = "warehouse.project_writeoff"
PROJECT_WRITEOFF_RULE: Dict[str, str] = {
    "owner": "everywhere",
    "admin": "everywhere",
    "accountant": "everywhere",
    "project_manager": "own_project",
    "site_manager": "member",
    "LEGACY_TECHNICIAN": "member",
}

# 5C-C26j — Р35 (Крум 07.11.2026): SiteManager and Technician read the central
# warehouse (stock AND prices; movements there stay refused, Р28) and the
# purchase price history of their projects. The legacy Technician is entitled
# through these tables only — its catalog action set stays exact (W0-02).
CENTRAL_STOCK_READ_ACTION = "warehouse.read_central_stock"
CENTRAL_STOCK_READ_ROLES = frozenset({
    "owner", "admin", "accountant", "warehouse", "procurement",
    "site_manager", "LEGACY_TECHNICIAN",
})
PRICE_HISTORY_ACTION = "warehouse.read_price_history"
PRICE_HISTORY_RULE: Dict[str, str] = {
    "owner": "everywhere",
    "admin": "everywhere",
    "accountant": "everywhere",
    "site_manager": "member",
    "LEGACY_TECHNICIAN": "member",
}

# Project data actions granted per project_team membership (explicit permissions
# on a project-scope assignment). Reproduces can_access_project / can_manage_project.
PROJECT_MEMBER_ACTIONS = ["budget.read"]
PROJECT_MANAGER_ACTIONS = ["budget.read", "budget.write"]


def project_membership_actions(role_id: str, role_in_project: str) -> list:
    """Explicit permissions of the project-scope assignment mirroring one membership.

    budget.* as before (SiteManager in the project: +write). SEC-01-C01 (R16): a member
    whose COMPANY role is SiteManager or Technician also gets the field cost writes of
    THIS project. Any other role (Viewer, Driver, ...) gets nothing more, member or not.
    """
    base = list(PROJECT_MANAGER_ACTIONS if role_in_project == "SiteManager"
                else PROJECT_MEMBER_ACTIONS)
    if role_id in FIELD_COST_MEMBER_ROLE_IDS:
        base += sorted(FIELD_COST_WRITE_ACTIONS)
    # SEC-02 (R20, FG-14): budget + spent + remaining of THIS project, for the
    # Technical Manager only (canonical role_id, not role_in_project).
    if role_id in PROJECT_BUDGET_MEMBER_ROLE_IDS:
        base += sorted(PROJECT_BUDGET_READ_ACTIONS)
    return base

# ---------------------------------------------------------------------------
# LEGACY compatibility roles — transitional only, NOT FLOW-002 canon.
# Reproduce the exact current behavior; scheduled for removal.
# ---------------------------------------------------------------------------
LEGACY_ROLES: Dict[str, dict] = {
    "LEGACY_TECHNICIAN": {
        "label_bg": "(legacy) Technician",
        "canonical": False,
        "scheduled_for_removal": True,
        # Current code: may submit asset intake (grouped with Worker/Warehousekeeper).
        # NOT an approver, cannot create users. Project access stays membership-based.
        # RC90 fix-01: + propose a Master Data record (FLOW-032 "Права"), + report a
        # problem from the site (Р190).
        "actions": {"asset_intake.submit", "master_data.pending.propose", FIELD_PROBLEM_CREATE},
    },
    "LEGACY_VIEWER": {
        "label_bg": "(legacy) Viewer",
        "canonical": False,
        "scheduled_for_removal": True,
        # Current code: default role, read-only, and any read is gated by
        # project_team membership, not by a company-wide role. So at company
        # scope it grants nothing elevated.
        "actions": set(),
    },
}

# Legacy 8-role string -> role_id used at migration time.
LEGACY_ROLE_MAP: Dict[str, str] = {
    "Owner": "owner",
    "Admin": "admin",
    "SiteManager": "site_manager",
    "Accountant": "accountant",
    "Warehousekeeper": "warehouse",
    "Driver": "driver",
    # RC90 WP-01 (Р169, К6): the legacy "Worker" string maps onto the canonical FLOW-002
    # role ``worker`` (exact equivalent — no transitional LEGACY_* role is needed).
    "Worker": "worker",
    # No exact FLOW-002 equivalent -> transitional (Krum decision).
    "Technician": "LEGACY_TECHNICIAN",
    "Viewer": "LEGACY_VIEWER",
}


# RC90 WP-01 — deliveries in the field (canon reader 20.12 for WP-05 (2); orchestrator
# decision 20.12 on Р186 / Р128; CLAUDE §14/§16: the field roles act with THEIR OWN rights,
# never with the approver's). The list WP-05 waits for is
# services/deliveries/constants.py::WP01_REQUIRED_GRANTS (rc90/wp-05):
#   Шофьор  (driver)            dispatches warehouse → project ("Натоварено — тръгвам");
#                               may NOT accept a delivery (Р186);
#   Техник  (LEGACY_TECHNICIAN) accepts on the site — from the warehouse
#                               (accept_delivery) and from a supplier, which IS the site
#                               acceptance (receive_from_supplier_to_project, Р128) — and
#                               brings the material himself (dispatch_to_project, Р186);
#   Техн. ръководител (site_manager) — the supplier delivery on the site (Р128).
# "Only on their own projects" (Р28) is not decided here: LEGACY_TECHNICIAN and
# site_manager are project-bound roles, so the canonical warehouse gate
# (services/warehouse_movements/legacy_gate.py, ensure_project_relation) requires an
# active, in-date project_team row on every project the command touches — the
# destination of a receive/accept, the project_id of a dispatch (PROJECT_BY_INTENT) —
# in off / shadow / enforce. The driver is not project-bound: that he is the driver of
# the trip is WP-05's business check.
# "warehouse.write_command" is the coarse route gate of POST /warehouse/canonical/movements; the
# per-action gate inside the service still refuses every other command.
# Behind RC90_FIELD_WAREHOUSE_RIGHTS (off by default): off, the catalog is byte-for-byte
# what it was (the W0-02 invariant "LEGACY_TECHNICIAN holds no warehouse action" and the
# Р28 matrix hold); on (the RC90 test stack), role_actions() adds the grants below.
# PERMISSION_MATRIX stays the static, flag-off matrix. The frontend copy is the
# "field_warehouse_grants" block of frontend/src/lib/warehouseCanonicalAccess.json, and
# GET /auth/me says whether the flag is on (field_warehouse_rights).
FIELD_WAREHOUSE_FLAG = "RC90_FIELD_WAREHOUSE_RIGHTS"
FIELD_WAREHOUSE_GRANTS: Dict[str, frozenset] = {
    "driver": frozenset({"warehouse.write_command", "warehouse.dispatch_to_project"}),
    "LEGACY_TECHNICIAN": frozenset({"warehouse.write_command", "warehouse.accept_delivery",
                                    "warehouse.receive_from_supplier_to_project",
                                    "warehouse.dispatch_to_project"}),
    "site_manager": frozenset({"warehouse.receive_from_supplier_to_project"}),
}


def field_warehouse_rights_on() -> bool:
    import os
    return (os.environ.get(FIELD_WAREHOUSE_FLAG) or "").strip().lower() in {"1", "true", "on", "yes"}


def role_actions(role_id: str) -> Set[str]:
    """Actions granted by a role_id (canonical or legacy). Unknown -> empty."""
    if role_id in CANONICAL_ROLES:
        actions = CANONICAL_ROLES[role_id]["actions"]
    elif role_id in LEGACY_ROLES:
        actions = LEGACY_ROLES[role_id]["actions"]
    else:
        return set()
    if role_id in FIELD_WAREHOUSE_GRANTS and field_warehouse_rights_on():
        return set(actions) | FIELD_WAREHOUSE_GRANTS[role_id]
    return actions


def is_canonical_role(role_id: str) -> bool:
    return role_id in CANONICAL_ROLES


# Convenience: full matrix (role_id -> frozenset(actions)).
PERMISSION_MATRIX: Dict[str, frozenset] = {
    **{rid: frozenset(v["actions"]) for rid, v in CANONICAL_ROLES.items()},
    **{rid: frozenset(v["actions"]) for rid, v in LEGACY_ROLES.items()},
}
