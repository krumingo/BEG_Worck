"""
W0-03E-A2B — the protected tenant-ownership scope: every collection, classified.

Why it exists. The owner decision of W0-03E-A2B (Issue #38,
docs/architecture/W0-03E-A2B_SINGLE_TENANT_BACKFILL.md) is that every current
ownerless legacy tenant-owned record belongs to the one operating tenant
(BUILDING EXPRESS GROUP / BEG) and must be backfilled to it, and that after the
backfill **no** tenant-owned record may exist or be created without an owner.
Both halves need one answer to "which collections are tenant-owned, and by
which key?". This module is that answer — the single classification the
backfill, the dry-run inventory, the runtime write barrier, the static guard and
the tests all read. There is no second list.

Every collection the application reaches is in exactly ONE class:

* :data:`ORG_KEYED` — legacy operational / authorization collections whose
  documents carry the tenant in ``org_id`` (``app.tenancy.data_access.TENANT_KEY``).
  These are the backfill scope. Grouped by the Issue #38 family for the report.
* :data:`TENANT_ID_KEYED` — the W0-03 Master Data (``md_*``) and W0-04 audit
  stores. Their own writers already require ``tenant_id`` (they refuse a
  document without one), so they are inventoried and an ownerless row there is a
  hard blocker, never backfilled by guess.
* :data:`TENANT_ROOT` — ``organizations``: the tenant itself (its ``id`` IS the
  ``org_id`` of every record above). Inventoried, never stamped.
* :data:`TECHNICAL` — database-level bookkeeping with no tenant meaning.

A collection found in a database that is in none of these classes is
``UNCLASSIFIED`` and makes the dry run fail closed: nothing is ASSUMED SAFE.
``tests/test_w0_03e_a2b_ownership_scope.py`` also proves that every collection
the application code names is classified here, so a new collection cannot slip
past the inventory either.

Pure and stdlib-only: no database, no I/O.
"""
from __future__ import annotations

from typing import Any, Dict, FrozenSet, Iterable, Mapping, Optional, Tuple

#: The tenant key of the legacy operational collections (same value as
#: ``app.tenancy.data_access.TENANT_KEY``; kept literal here so this module has
#: no FastAPI import and the guard can read it without the app).
ORG_KEY = "org_id"
TENANT_ID_KEY = "tenant_id"

# ------------------------------------------------------------------ families
#: Issue #38 minimum families, in report order.
FAMILY_PROJECTS = "projects / project_team / project relations"
FAMILY_PEOPLE = "users / persons / employee_profiles / attendance"
FAMILY_PARTIES = "companies / clients / counterparties / subcontractors"
FAMILY_COMMERCIAL = "offers / contracts / invoices / invoice_lines"
FAMILY_PAYMENTS = "payments / allocations / advances / payroll / overhead"
FAMILY_WAREHOUSE = "warehouses / locations"
FAMILY_MATERIALS = "items / materials / requests"
FAMILY_WORK = "work types / SMR identities"
FAMILY_ASSETS = "asset types / items / units"
FAMILY_TASKS = "tasks / schedules / alarms"
FAMILY_FILES = "file / document metadata"
FAMILY_AUDIT = "audit / business history"
FAMILY_SETTINGS = "tenant settings / counters / subscription"

FAMILIES: Tuple[str, ...] = (
    FAMILY_PROJECTS, FAMILY_PEOPLE, FAMILY_PARTIES, FAMILY_COMMERCIAL, FAMILY_PAYMENTS,
    FAMILY_WAREHOUSE, FAMILY_MATERIALS, FAMILY_WORK, FAMILY_ASSETS, FAMILY_TASKS,
    FAMILY_FILES, FAMILY_AUDIT, FAMILY_SETTINGS,
)


def _family(name: str, *collections: str) -> Dict[str, str]:
    return {c: name for c in collections}


#: collection -> Issue #38 family. Every legacy collection whose writers stamp
#: (or must stamp) ``org_id``. ``project_team`` is here: it is an authorization
#: relation, tenant-bound like every other operational record (W0-03E-A2).
ORG_KEYED: Dict[str, str] = {
    **_family(FAMILY_PROJECTS,
              "projects", "project_team", "project_phases", "project_photos",
              "project_payments", "project_material_ops", "project_overhead_allocations",
              "project_overhead_alloc", "progress_updates", "budget_freezes",
              "activity_budgets", "sites", "site_pulses", "site_daily_rosters"),
    **_family(FAMILY_PEOPLE,
              "users", "persons", "employee_profiles", "brigades", "attendance_entries",
              "work_sessions", "employee_daily_reports", "daily_work_logs", "work_reports",
              "labor_entries", "labor_quantity_approvals",   # LAB-AKORD-01 (FLOW-028), org_id
              "labor_line_classifications",                 # PR 4 / Р151 (FLOW-019), org_id
              "reminder_logs", "notifications", "password_reset_tokens"),
    **_family(FAMILY_PARTIES,
              "companies", "clients", "counterparties", "subcontractors",
              "subcontractor_packages", "subcontractor_package_lines", "subcontractor_acts",
              "subcontractor_payments", "subcontractor_performance",
              # PRJ-01 (R54-2): the append-only versions of a subcontractor rating
              "subcontractor_performance_versions"),
    **_family(FAMILY_COMMERCIAL,
              "offers", "offer_versions", "offer_events", "offer_line_budgets",
              "change_orders", "client_acts", "client_act_line_totals", "contract_payments",
              "invoices",
              "invoice_lines", "invoice_versions", "invoice_settings", "supplier_invoices",
              "invoice_line_allocation_versions",
              "ocr_invoice_intake", "historical_offer_rows", "historical_import_batches",
              "sales",
              # FIX-INV-01 (FLOW-008): a final invoice's offset of a paid proforma
              # advance (not a payment; reversal record, append-only)
              "advance_offsets"),
    **_family(FAMILY_PAYMENTS,
              "finance_payments", "payment_allocations", "financial_accounts",
              "cash_transactions", "advances", "payroll_runs", "payslips", "payroll_payments",
              "payroll_payment_allocations", "payroll_entries", "pay_runs",
              "pay_run_allocations", "payment_slips", "bonus_payments", "pending_expenses",
              "fixed_expenses", "overhead_categories", "overhead_costs", "overhead_assets",
              "overhead_snapshots", "overhead_transactions", "revenue_snapshots",
              "overhead_period_locks",
              # П2 step 2 (Р118/Р119): the second-person approvals of payments
              "payment_approvals"),
    **_family(FAMILY_WAREHOUSE,
              "warehouses", "location_nodes", "warehouse_transactions", "warehouse_batches",
              "stock_thresholds", "deliveries",
              # LIVE-OPS-01 / TASK 5C
              #   • warehouse_in_transit — Rule B transit-lot projection written
              #     by the canonical movement projector.
              #   • warehouse_ledger_counters — tenant-scoped atomic counter for
              #     canonical ledger sequence allocation (C12.3, under
              #     `_next_ledger_sequence`); never read by business code.
              "warehouse_in_transit", "warehouse_ledger_counters"),
    **_family(FAMILY_MATERIALS,
              "items", "material_requests", "material_entries", "material_prices",
              "material_waste_entries", "material_consumption_log", "planned_materials",
              "equipment_requests", "equipment_assignments", "machines",
              # FIX-WH-02 (Р126): the office's resolution of a site receipt without
              # an invoice line, the technician's check of an invoice line
              # (append-only; a correction is a new record).
              "site_receipt_resolutions", "invoice_line_site_checks"),
    **_family(FAMILY_WORK,
              "work_types", "smr_groups", "smr_group_reports", "smr_analyses", "missing_smr",
              "extra_work_drafts", "execution_packages", "labor_terms_history", "activity_catalog",
              "price_modifiers_config", "resource_model_config"),
    **_family(FAMILY_ASSETS,
              "asset_items", "asset_units", "asset_item_types", "asset_custody",
              "asset_movements", "asset_repairs", "asset_qr_codes", "asset_intake_pending",
              "asset_counters"),
    **_family(FAMILY_TASKS,
              "worker_calendar", "alarm_rules", "alarm_events",
              # WH-FIX-01 A2/A3: the deduplicated DQ issues (per tenant, org_id).
              "dq_issues"),
    # Е1 „График“ (Р170, FLOW-027): work-type catalog, schedule, tasks, baselines (org_id)
    **_family(FAMILY_TASKS,
              "schedule_work_types", "project_schedules", "schedule_tasks", "schedule_baselines"),
    **_family(FAMILY_FILES,
              "media_files", "scan_docs", "excel_import_templates"),
    **_family(FAMILY_AUDIT,
              "audit_logs",
              # PWA-02 (R61): the offline sync ledger — one receipt per idempotency key,
              # field-vs-office conflicts, late records waiting for the office, and items
              # that arrived from a blocked device.
              "sync_receipts", "sync_conflicts", "sync_late", "sync_quarantine"),
    # Р171 (FLOW-048 §5): the skills catalog, the confirmed worker skills and their
    # append-only history (org_id)
    **_family(FAMILY_PEOPLE,
              "skill_work_types", "worker_skills", "worker_skill_history"),
    **_family(FAMILY_SETTINGS,
              "settings", "org_counters", "org_mobile_settings", "mobile_view_configs",
              "feature_flags", "subscriptions", "ai_calibrations", "ai_calibration_events",
              # PWA-02 (R61-6): the per-tenant device register (revoked_at/by/reason).
              "sync_devices",
              "ai_cache",
              # R0-01: the checkout record a Stripe webhook resolves its tenant
              # from, and the processed-event ledger (unique stripe_event_id).
              "billing_checkout_sessions", "billing_webhook_events"),
    # RC90 anchors (WP-00): a package writes ONLY between its own BEGIN/END lines (docs/ops/RC90_ANCHORS.md)
    # === RC90 WP-01 BEGIN ===
    # === RC90 WP-01 END ===

    # === RC90 WP-03 BEGIN ===
    # === RC90 WP-03 END ===

    # === RC90 WP-04 BEGIN ===
    # === RC90 WP-04 END ===

    # === RC90 WP-05 BEGIN ===
    # === RC90 WP-05 END ===

    # === RC90 WP-07 BEGIN ===
    # === RC90 WP-07 END ===

    # === RC90 WP-09 BEGIN ===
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
    # === RC90 WP-15 END ===

    # === RC90 WP-16 BEGIN ===
    # === RC90 WP-16 END ===
}

#: The authorization relations inside :data:`ORG_KEYED` (zero ownerless rows
#: here is a separate PASS condition of Issue #38 Phase 6).
AUTHORIZATION_COLLECTIONS: FrozenSet[str] = frozenset({"project_team", "users"})

#: Canonical W0-03 / W0-04 stores, keyed by ``tenant_id``. ``md_*`` is matched
#: by prefix because every Master Data entity type has its own collection.
TENANT_ID_KEYED_PREFIXES: Tuple[str, ...] = ("md_",)
TENANT_ID_KEYED: FrozenSet[str] = frozenset({
    "audit_events", "audit_idempotency", "audit_counters",
    # LIVE-OPS-01 / TASK 5C — CODEX C13.1, reclassified in 5C-C18:
    # "audit_chain_head" is the per-tenant pivot of the canonical audit
    # chain (one document per tenant, keyed and uniquely indexed by
    # ``tenant_id``, written only in the same transaction as the
    # ``audit_events`` row it chains). It belongs to the W0-03 audit store
    # like ``audit_counters``, not to the org_id-keyed warehouse family.
    "audit_chain_head",
})

#: The tenant root: one document per organization; its ``id`` is the tenant key.
TENANT_ROOT = "organizations"

#: Database-level bookkeeping with no tenant meaning (W0-03C index ledger).
#:
#: ``billing_webhook_rejections`` (R0-01-C01 F-04) is the platform's record of
#: Stripe events it REFUSED. A refusal is exactly the case where no tenant could
#: be established (unknown session/subscription) or the event's tenant claim
#: contradicts BEG_Work's own records, so the row cannot be owned by a tenant
#: without trusting the event: it is keyed by the Stripe event id alone, holds
#: ids/class/reason only (no payload, e-mail or amount) and is never read back
#: into any tenant's view. It must not be backfilled to a tenant either.
#:
#: ``auth_rate_limits`` / ``auth_security_events`` (AUTH-01 C01): pre-session
#: rate-limit counters and security events — an unknown email or a throttled IP
#: belongs to no tenant, and neither collection holds a business record, a raw
#: email, a token or a password.
#:
#: ``ops_alarms`` (PWA-02 FG-636/642): installation-level operational alarms in the SYSTEM
#: database (a unique index skipped at startup) — database + index names only, no business
#: record, never read into a tenant's view.
TECHNICAL: FrozenSet[str] = frozenset({
    "md_uniqueness_runs", "billing_webhook_rejections",
    "auth_rate_limits", "auth_security_events", "ops_alarms"})

#: Collections a PLATFORM principal (not a tenant) legitimately writes rows to:
#: the platform administrator's own user record and its security log
#: (``app/routes/platform.py``). Anywhere else a platform owner is a conflict.
PLATFORM_ROWS_ALLOWED: FrozenSet[str] = frozenset({"users", "audit_logs"})

#: The organization slug the platform bootstrap uses for its own system org
#: (``app/routes/platform.py``; ``scripts/w0_01_bootstrap_tenant_registry.py``
#: already treats it as "never the primary installation").
PLATFORM_ORG_SLUG = "platform-system"
#: The literal owner ``app/routes/platform.py`` writes on bootstrap audit rows.
PLATFORM_SYSTEM_OWNER = "SYSTEM"

CLASS_ORG = "ORG_KEYED"
CLASS_TENANT_ID = "TENANT_ID_KEYED"
CLASS_ROOT = "TENANT_ROOT"
CLASS_TECHNICAL = "TECHNICAL"
CLASS_UNCLASSIFIED = "UNCLASSIFIED"


def classify_collection(name: str) -> str:
    """The ONE class of a collection. Unknown is ``UNCLASSIFIED``, never safe."""
    if name in ORG_KEYED:
        return CLASS_ORG
    if name in TECHNICAL:
        return CLASS_TECHNICAL
    if name in TENANT_ID_KEYED or name.startswith(TENANT_ID_KEYED_PREFIXES):
        return CLASS_TENANT_ID
    if name == TENANT_ROOT:
        return CLASS_ROOT
    return CLASS_UNCLASSIFIED


def tenant_key_of(name: str) -> Optional[str]:
    """The field that carries the owner in this collection, or ``None``."""
    cls = classify_collection(name)
    if cls == CLASS_ORG:
        return ORG_KEY
    if cls == CLASS_TENANT_ID:
        return TENANT_ID_KEY
    return None


def family_of(name: str) -> str:
    cls = classify_collection(name)
    if cls == CLASS_ORG:
        return ORG_KEYED[name]
    if cls == CLASS_TENANT_ID:
        return "W0-03 Master Data / W0-04 audit (tenant_id)"
    if cls == CLASS_ROOT:
        return "tenant root"
    if cls == CLASS_TECHNICAL:
        return "technical bookkeeping"
    return "UNCLASSIFIED"


# --------------------------------------------------------- one document's owner
OWNER_BOUND = "BOUND"            # carries this tenant
OWNER_OWNERLESS = "OWNERLESS"    # carries no tenant at all
OWNER_CONFLICT = "CONFLICT"      # carries another / a malformed / a contradictory owner
OWNER_PLATFORM = "PLATFORM"      # a platform principal's own row, where that is allowed

#: A ``$or`` predicate matching exactly the documents :func:`owner_state` calls
#: OWNERLESS on ``key``: missing, ``null`` or the empty string. A value that is
#: present but not a string is NOT ownerless — it is a malformed owner and a
#: conflict, so a backfill can never paper over it.
def ownerless_predicate(key: str = ORG_KEY) -> Dict[str, Any]:
    return {"$or": [{key: {"$exists": False}}, {key: None}, {key: ""}]}


def is_missing_owner(value: Any) -> bool:
    return value is None or value == ""


def owner_state(doc: Mapping[str, Any], collection: str, *,
                tenant_ids: Iterable[str], platform_owners: Iterable[str] = ()) -> str:
    """Classify ONE document of a tenant-owned collection. Pure.

    ``tenant_ids`` are the values that mean "the resolved tenant" (its registry
    id and its legacy ``org_id``, which are the same value for the bootstrapped
    primary installation). ``platform_owners`` are the platform organization ids
    (plus the literal ``SYSTEM``), honoured only in
    :data:`PLATFORM_ROWS_ALLOWED`.

    A document whose ``org_id`` is ownerless but whose ``tenant_id`` names
    ANOTHER tenant is a conflict, not ownerless: the two fields contradict and
    a contradiction is never resolved by preferring one side.
    """
    key = tenant_key_of(collection)
    if key is None:
        raise ValueError("%r is not a tenant-owned collection" % collection)
    mine = {t for t in tenant_ids if isinstance(t, str) and t}
    if not mine:
        raise ValueError("no resolved tenant")
    platform = {p for p in platform_owners if isinstance(p, str) and p}
    owner = doc.get(key)
    other_key = TENANT_ID_KEY if key == ORG_KEY else ORG_KEY
    other = doc.get(other_key)
    other_conflicts = (not is_missing_owner(other)) and (
        not isinstance(other, str) or (other not in mine and other not in platform))
    if is_missing_owner(owner):
        return OWNER_CONFLICT if other_conflicts else OWNER_OWNERLESS
    if not isinstance(owner, str) or not owner.strip():
        return OWNER_CONFLICT
    if owner in mine:
        return OWNER_CONFLICT if other_conflicts else OWNER_BOUND
    if owner in platform and collection in PLATFORM_ROWS_ALLOWED:
        return OWNER_PLATFORM
    return OWNER_CONFLICT
