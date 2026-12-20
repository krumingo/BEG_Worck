"""
Models package - all Pydantic schemas.
"""
# Core
from app.models.core import (
    LoginRequest, UserCreate, UserUpdate, OrgUpdate, ModuleToggle
)

# Projects
from app.models.projects import (
    PROJECT_STATUSES, PROJECT_TYPES, PROJECT_TEAM_ROLES,
    ProjectCreate, ProjectUpdate, TeamMemberAdd, PhaseCreate, PhaseUpdate
)

# Attendance & Work Reports
from app.models.attendance import (
    ATTENDANCE_STATUSES, REPORT_STATUSES, REMINDER_TYPES, REMINDER_STATUSES,
    AttendanceMarkSelf, AttendanceMarkForUser,
    WorkReportLineInput, WorkReportDraftCreate, WorkReportUpdate, WorkReportReject,
    SendReminderRequest, ExcuseRequest
)

# Offers / BOQ
from app.models.offers import (
    OFFER_STATUSES, OFFER_UNITS,
    OfferLineInput, OfferCreate, OfferUpdate, OfferLinesUpdate, OfferReject,
    ActivityCatalogCreate, ActivityCatalogUpdate
)

# HR / Payroll
from app.models.hr import (
    PAY_TYPES, PAY_SCHEDULES, ADVANCE_TYPES, ADVANCE_STATUSES,
    PAYROLL_STATUSES, PAYSLIP_STATUSES, PAYMENT_METHODS,
    EmployeeProfileCreate, EmployeeProfileUpdate, AdvanceLoanCreate,
    PayrollRunCreate, SetDeductionsRequest, MarkPaidRequest
)

# Finance
from app.models.finance import (
    ACCOUNT_TYPES, INVOICE_DIRECTIONS, INVOICE_STATUSES,
    PAYMENT_DIRECTIONS, COST_CATEGORIES,
    FinancialAccountCreate, FinancialAccountUpdate,
    InvoiceLineInput, InvoiceCreate, InvoiceUpdate, InvoiceLinesUpdate,
    PaymentCreate, AllocationInput, AllocatePaymentRequest
)

# Overhead
from app.models.overhead import (
    OVERHEAD_FREQUENCIES, OVERHEAD_ALLOCATION_TYPES, OVERHEAD_METHODS,
    OverheadCategoryCreate, OverheadCategoryUpdate,
    OverheadCostCreate, OverheadCostUpdate,
    OverheadAssetCreate, OverheadAssetUpdate,
    OverheadSnapshotCompute, OverheadAllocateRequest
)

# Billing
from app.models.billing import (
    OrgSignupRequest, CreateCheckoutRequest, SubscriptionUpdate
)

# Mobile
from app.models.mobile import (
    MOBILE_MODULES, MOBILE_ACTIONS, MOBILE_FIELDS, DEFAULT_MOBILE_CONFIGS,
    MobileSettingsUpdate, MobileViewConfigUpdate, MediaUploadContext, MediaLinkRequest
)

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
