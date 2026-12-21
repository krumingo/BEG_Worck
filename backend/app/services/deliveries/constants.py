"""WP-05 vocabulary — statuses, stages and the new fields (listed for the PR)."""

# ── request status (material_requests.status) ───────────────────────────
# The office's earlier statuses stay readable: draft (generated from an offer,
# not sent yet), submitted (= wait), partially_fulfilled, fulfilled, cancelled.
DRAFT = "draft"
WAIT = "wait"                 # Р181: "чака одобрение" — never a draft from the phone
REJECTED = "rejected"         # Р186: refused with a reason, visible to the author
APPROVED = "approved"         # approved, lines waiting for a driver / loading
IN_PROGRESS = "in_progress"   # at least one line is on the road / unloaded
PART = "part"                 # everything accepted, a rest or a claim still undecided
DONE = "done"                 # everything accepted or decided
CANCELLED = "cancelled"

LEGACY_WAIT = "submitted"
OPEN_STATUSES = (WAIT, APPROVED, IN_PROGRESS, PART)

# ── line stage (material_requests.lines[].stage) ────────────────────────
PICK = "pick"         # approved, free — a driver takes it (✋) or the owner assigns it
LOAD = "load"         # a driver holds it for loading
ROAD = "road"         # loaded, the trip departed
ARRIVED = "arrived"   # unloaded on the site ("предал на техника"), waits for acceptance
REST = "rest"         # a rest waits for the owner's decision (Р188(1))
RECV = "recv"         # accepted on the site in full
CLOSED = "closed"     # nothing open any more (accepted + dropped)

# ── delivery mode (who brings it, Р186) ─────────────────────────────────
MODE_POOL = "pool"                    # the drivers take the lines themselves
MODE_DRIVER = "driver"                # a named driver
MODE_TECH_SELF = "technician_self"    # the technician brings it himself
DELIVERY_MODES = (MODE_POOL, MODE_DRIVER, MODE_TECH_SELF)

SOURCE_WAREHOUSE = "warehouse"
SOURCE_SUPPLIER = "supplier"
SOURCES = (SOURCE_WAREHOUSE, SOURCE_SUPPLIER)

# ── loading (Р187) ──────────────────────────────────────────────────────
LOAD_OK = "ok"          # Натоварено (all)
LOAD_PART = "part"      # Натоварено, less than requested
LOAD_MISS = "miss"      # Липсва
LOAD_DMG = "dmg"        # Повредено — photo required
LOAD_WRONG = "wrong"    # Грешен артикул
LOAD_STATUSES = (LOAD_OK, LOAD_PART, LOAD_MISS, LOAD_DMG, LOAD_WRONG)

REST_NEXT = "next"      # следващ курс
REST_OTHER = "other"    # друг доставчик
REST_DROP = "drop"      # отпада
REST_DECISIONS = (REST_NEXT, REST_OTHER, REST_DROP)

CLAIM_RETURN = "return"   # рекламация към доставчика
CLAIM_SCRAP = "scrap"     # брак (разход на фирмата)
CLAIM_DECISIONS = (CLAIM_RETURN, CLAIM_SCRAP)

# ── trip status (deliveries.status) ─────────────────────────────────────
TRIP_LOADING = "loading"
TRIP_ON_ROAD = "on_road"
TRIP_DONE = "done"
TRIP_CANCELLED = "cancelled"   # every line was given back before the departure
TRIP_KIND = "trip"

NEEDED_WHEN = ("today", "tomorrow", "this_week")

# ── roles ───────────────────────────────────────────────────────────────
DECIDER_ROLES = ("Owner", "Admin")                     # approve / reject / rests / claims
CREATOR_ROLES = ("Owner", "Admin", "SiteManager", "Technician", "Worker")
ACCEPTOR_ROLES = ("Owner", "Admin", "SiteManager", "Technician")   # never Driver (Р186)
DRIVER_ROLE = "Driver"

# The catalog grants WP-05 is written against (canon answer 20.12: no delegated
# authority — the canonical gate decides for the real person). WP-01 owns the
# catalog and adds them; until then these roles are refused by the gate (403).
# Technician grants are project-bound (only projects of his team, Р28).
WP01_REQUIRED_GRANTS = {
    "Driver": ("warehouse.dispatch_to_project",),            # "Натоварено — тръгвам"
    "Technician": ("warehouse.accept_delivery",               # site acceptance, warehouse
                   "warehouse.receive_from_supplier_to_project",   # site acceptance, supplier
                   "warehouse.dispatch_to_project"),          # brings it himself (Р186)
    "SiteManager": ("warehouse.receive_from_supplier_to_project",),
}

DRIVER_ACTIVITY = "Доставка (курс)"
SOURCE_FLOW = "FLOW-012"

EPS = 1e-9

# New fields (WP-05), for the PR description and the reviewers.
REQUEST_FIELDS = (
    "flow", "source_channel", "needed_when", "approved_by", "approved_at", "rejected_by",
    "rejected_at", "rejected_reason", "source{type,warehouse_id,location_type,supplier_id,"
    "supplier_name}", "delivery_mode", "assigned_driver_id", "status_changed_at",
    "idempotency_ref", "invoice_file_ids (trip invoice photo, Р188(3))")
LINE_FIELDS = (
    "item_id", "unit_requested", "bulky", "stage", "leg", "assigned_driver_id",
    "delivery_id", "source (override after 'other supplier')", "qty_open", "qty_loaded",
    "load_status", "qty_bad", "load_file_ids", "qty_dropped", "rest{qty,reason,decision,"
    "decided_by,decided_at}", "claims[{qty,file_ids,reason,decision,decided_by,decided_at}]",
    "acceptances[{leg,delivery_id,qty,movement_id,accepted_by,accepted_at}]",
    "dispatch_movement_id")
TRIP_FIELDS = (
    "kind", "trip_number", "driver_user_id", "vehicle_unit_id", "status", "project_id",
    "project_ids", "lines[]", "stops[]", "invoice_file_ids", "departed_at",
    "departed_without_invoice", "ended_at", "minutes", "allocation[]", "work_date",
    "day_closed_at", "day_report")
