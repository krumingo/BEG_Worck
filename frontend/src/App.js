import "@/App.css";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import AppToaster from "@/components/AppToaster";
import { AuthProvider, useAuth, PlatformAuthProvider, usePlatformAuth } from "@/contexts/AuthContext";
import { ProjectProvider } from "@/contexts/ProjectContext";
import DashboardLayout from "@/components/DashboardLayout";
import PlatformAdminGuard from "@/components/PlatformAdminGuard";
import { canReadFinance, canReadPeople } from "@/lib/financeAccess";
import PlatformLayout from "@/components/PlatformLayout";
import PwaBanners from "@/components/pwa/PwaBanners";
import { MyUnsentPage, DeviceBlockedPage } from "@/components/offline/OfflineQueueUI";
import SyncConsolePage from "@/pages/SyncConsolePage";
import LoginPage from "@/pages/LoginPage";
import SignupPage from "@/pages/SignupPage";
import ForgotPasswordPage from "@/pages/ForgotPasswordPage";
import ResetPasswordPage from "@/pages/ResetPasswordPage";
import PlanSelectionPage from "@/pages/PlanSelectionPage";
import BillingSettingsPage from "@/pages/BillingSettingsPage";
import BillingSuccessPage from "@/pages/BillingSuccessPage";
import BillingCancelPage from "@/pages/BillingCancelPage";
import DashboardPage from "@/pages/DashboardPage";
import UsersPage from "@/pages/UsersPage";
import CompanySettingsPage from "@/pages/CompanySettingsPage";
import ModuleTogglesPage from "@/pages/ModuleTogglesPage";
import MobileSettingsPage from "@/pages/MobileSettingsPage";
import AuditLogPage from "@/pages/AuditLogPage";
import ProjectsListPage from "@/pages/ProjectsListPage";
import ProjectDetailPage from "@/pages/ProjectDetailPage";
import MyDayPage from "@/pages/MyDayPage";
import AttendanceHistoryPage from "@/pages/AttendanceHistoryPage";
import SiteAttendancePage from "@/pages/SiteAttendancePage";
import WorkReportFormPage from "@/pages/WorkReportFormPage";
import WorkReportReviewPage from "@/pages/WorkReportReviewPage";
import NotificationsPage from "@/pages/NotificationsPage";
import RemindersPage from "@/pages/RemindersPage";
import OffersListPage from "@/pages/OffersListPage";
import OfferEditorPage from "@/pages/OfferEditorPage";
import ActivityCatalogPage from "@/pages/ActivityCatalogPage";
import EmployeesPage from "@/pages/EmployeesPage";
import BrigadesPage from "@/pages/BrigadesPage";
import AdvancesPage from "@/pages/AdvancesPage";
import PayRunsPage from "@/pages/PayRunsPage";
import LaborQuantitiesPage from "@/pages/LaborQuantitiesPage";
import MyPayslipsPage from "@/pages/MyPayslipsPage";
import FinanceOverviewPage from "@/pages/FinanceOverviewPage";
import FinancialAccountsPage from "@/pages/FinancialAccountsPage";
import InvoicesPage from "@/pages/InvoicesPage";
import InvoiceEditorPage from "@/pages/InvoiceEditorPage";
import InvoiceLinesPage from "@/pages/InvoiceLinesPage";
import PaymentsPage from "@/pages/PaymentsPage";
import OverheadPage from "@/pages/OverheadPage";
import OverheadSnapshotDetailPage from "@/pages/OverheadSnapshotDetailPage";
// Data Module Pages
import WarehousesPage from "@/pages/WarehousesPage";
import CounterpartiesPage from "@/pages/CounterpartiesPage";
import ItemsPage from "@/pages/ItemsPage";
import SalesPage from "@/pages/SalesPage";
import AssetsQrBasePage from "@/pages/AssetsQrBasePage";
import AssetsItemsPage from "@/pages/AssetsItemsPage";
import AssetsUnitsPage from "@/pages/AssetsUnitsPage";
import AssetUnitDetailPage from "@/pages/AssetUnitDetailPage";
import AssetsBatchIntakePage from "@/pages/AssetsBatchIntakePage";
import AssetsIntakeReviewPage from "@/pages/AssetsIntakeReviewPage";
import MasterDataReviewPage from "@/pages/MasterDataReviewPage";
import MaterialMatchingPage from "@/pages/MaterialMatchingPage";
import MasterDataRoute from "@/components/MasterDataRoute";
import ScanLandingPage from "@/pages/ScanLandingPage";
import MyToolsPage from "@/pages/MyToolsPage";
import FinanceAnalysisPage from "@/pages/FinanceAnalysisPage";
import PricesPage from "@/pages/PricesPage";
import TurnoverPage from "@/pages/TurnoverPage";
import ClientsPage from "@/pages/ClientsPage";
import FinanceDetailsPage from "@/pages/FinanceDetailsPage";
// Work Logs Module (Дневник + Промени СМР)
import DailyLogsPage from "@/pages/DailyLogsPage";
import ChangeOrdersPage from "@/pages/ChangeOrdersPage";
import AICalibrationPage from "@/pages/AICalibrationPage";
import OfferReviewPage from "@/pages/OfferReviewPage";
import ProcurementPage from "@/pages/ProcurementPage";
import InventoryDashboardPage from "@/pages/InventoryDashboardPage";
// LIVE-OPS-01 / TASK 5C — Canonical warehouse page (FLOW-009).
import CanonicalWarehousePage from "@/pages/CanonicalWarehousePage";
import CanonicalWarehouseRoute from "@/components/CanonicalWarehouseRoute";
import HistoricalOffersPage from "@/pages/HistoricalOffersPage";
import EmployeeDetailPage from "@/pages/EmployeeDetailPage";
import NovoSMRPage from "@/pages/NovoSMRPage";
import ProjectFinancialPage from "@/pages/ProjectFinancialPage";
import ProjectProgressPage from "@/pages/ProjectProgressPage";
import ProjectOperationsPage from "@/pages/ProjectOperationsPage";
import ProjectSchedulePage from "@/pages/ProjectSchedulePage"; // Е1 „График“ (Р170)
import ReportsModulePage from "@/pages/ReportsModulePage";
import MissingSMRPage from "@/pages/MissingSMRPage";
import SMRAnalysisListPage from "@/pages/SMRAnalysisListPage";
import SMRAnalysisPage from "@/pages/SMRAnalysisPage";
import MaterialCatalogPage from "@/pages/MaterialCatalogPage";
import ContractPaymentsPage from "@/pages/ContractPaymentsPage";
import WorkerCalendarPage from "@/pages/WorkerCalendarPage";
import AlarmsDashboardPage from "@/pages/AlarmsDashboardPage";
import TechnicianDashboard from "@/pages/TechnicianDashboard";
import MyMoneyPage from "@/pages/MyMoneyPage";
import ClientDetailPage from "@/pages/ClientDetailPage";
import AllReportsPage from "@/pages/AllReportsPage";
import OCRInvoicePage from "@/pages/OCRInvoicePage";
// Platform Admin Pages
import PlatformLoginPage from "@/pages/PlatformLoginPage";
import PlatformDashboardPage from "@/pages/PlatformDashboardPage";
import PlatformBillingPage from "@/pages/PlatformBillingPage";
import PlatformModulesPage from "@/pages/PlatformModulesPage";
import PlatformAuditLogPage from "@/pages/PlatformAuditLogPage";
import PlatformMobileSettingsPage from "@/pages/PlatformMobileSettingsPage";

// RC90 anchors (WP-00): a package writes ONLY between its own BEGIN/END lines (docs/ops/RC90_ANCHORS.md)
// === RC90 WP-01 IMPORTS BEGIN ===
// === RC90 WP-01 IMPORTS END ===

// === RC90 WP-02 IMPORTS BEGIN ===
import { fieldHome } from "@/lib/portal/registry";
import PortalTodayPage from "@/pages/portal/TodayPage";
import PortalReportPage from "@/pages/portal/ReportPage";
import PortalHoursPage from "@/pages/portal/HoursPage";
import PortalTeamPage from "@/pages/portal/TeamPage";
import PortalQuickManagementPage from "@/pages/portal/QuickManagementPage";
import PortalSelectSitePage from "@/pages/portal/SelectSitePage";
import PortalSiteMapPage from "@/pages/portal/SiteMapPage";
import PortalCheckPage from "@/pages/portal/CheckPage";
import PortalStatsPage from "@/pages/portal/StatsPage";
import PortalPeoplePage from "@/pages/portal/PeoplePage";
import PortalNotReadyPage from "@/pages/portal/NotReadyPage";
// === RC90 WP-02 IMPORTS END ===

// === RC90 WP-03 IMPORTS BEGIN ===
// === RC90 WP-03 IMPORTS END ===

// === RC90 WP-04 IMPORTS BEGIN ===
// === RC90 WP-04 IMPORTS END ===

// === RC90 WP-05 IMPORTS BEGIN ===
// === RC90 WP-05 IMPORTS END ===

// === RC90 WP-06 IMPORTS BEGIN ===
import RequestsPage from "@/pages/RequestsPage";
import MyRequestsScreen from "@/pages/portal/requests/MyRequestsScreen";
import NewRequestScreen from "@/pages/portal/requests/NewRequestScreen";
import RequestScreen from "@/pages/portal/requests/RequestScreen";
import DeliveriesScreen from "@/pages/portal/delivery/DeliveriesScreen";
import DriverTodayScreen from "@/pages/portal/driver/DriverTodayScreen";
import DriverPoolScreen from "@/pages/portal/driver/DriverPoolScreen";
import DriverTripScreen from "@/pages/portal/driver/DriverTripScreen";
import { DriverHistoryScreen, DriverHoursScreen, DriverInvoicesScreen } from "@/pages/portal/driver/DriverListScreens";
// === RC90 WP-06 IMPORTS END ===

// === RC90 WP-08 IMPORTS BEGIN ===
import ReceiptsInboxPage from "@/pages/ReceiptsInboxPage";
import { AccountableMoneyPage, MyReceiptsPage, NewReceiptPage } from "@/pages/portal/receipts/pages";
import { SiteReceiptChecks } from "@/pages/portal/receipts";
// === RC90 WP-08 IMPORTS END ===

// === RC90 WP-10 IMPORTS BEGIN ===
import MediaGalleryPage from "@/components/media/MediaGalleryPage";
// === RC90 WP-10 IMPORTS END ===

// === RC90 WP-11 IMPORTS BEGIN ===
import PortalCarPage from "@/pages/portal/CarPage";
import AssetsVehiclesPage from "@/pages/AssetsVehiclesPage";
// === RC90 WP-11 IMPORTS END ===

// === RC90 WP-12 IMPORTS BEGIN ===
// === RC90 WP-12 IMPORTS END ===

// === RC90 WP-13 IMPORTS BEGIN ===
import StatisticsPage from "@/pages/StatisticsPage";
// === RC90 WP-13 IMPORTS END ===

// === RC90 WP-14 IMPORTS BEGIN ===
import ApprovalsPage from "@/pages/ApprovalsPage";
// === RC90 WP-14 IMPORTS END ===

// === RC90 WP-15 IMPORTS BEGIN ===
import DataQualityPage from "@/pages/DataQualityPage";
import AuditEventsPage from "@/pages/AuditEventsPage";
// === RC90 WP-15 IMPORTS END ===

// === RC90 WP-16 IMPORTS BEGIN ===
import AlarmRulesPage from "@/pages/AlarmRulesPage";
import ProblemPage from "@/pages/portal/problem/ProblemPage";
// === RC90 WP-16 IMPORTS END ===

// ═══════════════════════════════════════════════════════════════════════════
// COMPANY Routes - Protected by bw_token
// ═══════════════════════════════════════════════════════════════════════════

function CompanyProtectedRoute({ children }) {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <div className="w-8 h-8 border-2 border-primary border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;
  return <DashboardLayout>{children}</DashboardLayout>;
}

// Admin-only route guard: redirects non-admin roles to /tech
const ADMIN_ROLES = ["Admin", "Owner", "SiteManager", "Accountant"];

function RoleLanding({ children }) {
  const { user } = useAuth();
  if (user && !ADMIN_ROLES.includes(user.role)) return <Navigate to={fieldHome(user.role)} replace />;
  return children;
}
// PWA-02: the offline-sync console is Owner/Admin only (R61-2/3/6).
function OwnerAdminRoute({ children }) {
  const { user, loading } = useAuth();
  if (loading) return null;
  if (!user) return <Navigate to="/login" replace />;
  if (!["Owner", "Admin"].includes(user.role)) return <Navigate to="/" replace />;
  return <DashboardLayout>{children}</DashboardLayout>;
}
function AdminRoute({ children }) {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <div className="w-8 h-8 border-2 border-primary border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;
  if (!ADMIN_ROLES.includes(user.role)) return <Navigate to="/tech" replace />;
  return <DashboardLayout>{children}</DashboardLayout>;
}

// SEC-02 (R20): company finance and project money screens — Owner/Admin/Accountant.
// The backend refuses every other role (backend/app/permissions/finance_read.py);
// this guard only avoids an empty screen with zeros. Others land on the dashboard.
function FinanceRoute({ children }) {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <div className="w-8 h-8 border-2 border-primary border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;
  if (!ADMIN_ROLES.includes(user.role)) return <Navigate to="/tech" replace />;
  if (!canReadFinance(user.role)) return <Navigate to="/" replace />;
  return <DashboardLayout>{children}</DashboardLayout>;
}

// FIX-PERM-01 (Р98): the people screens — finance roles with money, SiteManager without
// (backend/app/permissions/people_read.py; the pages hide the money for him).
function PeopleRoute({ children }) {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <div className="w-8 h-8 border-2 border-primary border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;
  if (!canReadPeople(user.role)) return <Navigate to="/tech" replace />;
  return <DashboardLayout>{children}</DashboardLayout>;
}

// Field/phone route: authenticated but WITHOUT the desktop shell (clean full-screen)
function FieldProtectedRoute({ children }) {
  const { user, loading } = useAuth();
  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <div className="w-8 h-8 border-2 border-primary border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;
  return children;
}

function CompanyPublicRoute({ children }) {
  const { user, loading } = useAuth();
  if (loading) return null;
  // If logged in as company user, redirect to company dashboard
  if (user) return <Navigate to="/" replace />;
  return children;
}

// ═══════════════════════════════════════════════════════════════════════════
// PLATFORM Routes - Protected by bw_platform_token (SEPARATE)
// ═══════════════════════════════════════════════════════════════════════════

function PlatformProtectedRoute({ children }) {
  const { platformUser, loading } = usePlatformAuth();
  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-950">
        <div className="w-8 h-8 border-2 border-violet-500 border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }
  if (!platformUser) return <Navigate to="/platform/login" replace />;
  return children;
}

function PlatformPublicRoute({ children }) {
  const { platformUser, loading } = usePlatformAuth();
  if (loading) return null;
  // If logged in as platform user, redirect to platform dashboard
  if (platformUser) return <Navigate to="/platform" replace />;
  return children;
}

// ═══════════════════════════════════════════════════════════════════════════
// Main App with DUAL Auth Providers
// ═══════════════════════════════════════════════════════════════════════════

function AppRoutes() {
  return (
    <Routes>
      {/* ══════════════════════════════════════════════════════════════════ */}
      {/* COMPANY Routes - use bw_token */}
      {/* ══════════════════════════════════════════════════════════════════ */}
      
      {/* Public company routes */}
      <Route path="/login" element={<CompanyPublicRoute><LoginPage /></CompanyPublicRoute>} />
      <Route path="/signup" element={<CompanyPublicRoute><SignupPage /></CompanyPublicRoute>} />
      {/* AUTH-01: password recovery. The reset link works with or without a session. */}
      <Route path="/forgot-password" element={<CompanyPublicRoute><ForgotPasswordPage /></CompanyPublicRoute>} />
      <Route path="/reset-password" element={<ResetPasswordPage />} />
      <Route path="/billing/cancel" element={<BillingCancelPage />} />
      {/* Public offer review - no auth needed */}
      <Route path="/offers/review/:reviewToken" element={<OfferReviewPage />} />
      
      {/* Routes accessible to ALL authenticated users (including Technician/Worker) */}
      <Route path="/" element={<CompanyProtectedRoute><RoleLanding><DashboardPage /></RoleLanding></CompanyProtectedRoute>} />
      <Route path="/projects" element={<AdminRoute><ProjectsListPage /></AdminRoute>} />
      <Route path="/projects/:projectId" element={<AdminRoute><ProjectDetailPage /></AdminRoute>} />
      <Route path="/sites" element={<Navigate to="/projects" replace />} />
      <Route path="/sites/:siteId" element={<Navigate to="/projects" replace />} />
      <Route path="/my-day" element={<CompanyProtectedRoute><MyDayPage /></CompanyProtectedRoute>} />
      <Route path="/attendance-history" element={<CompanyProtectedRoute><AttendanceHistoryPage /></CompanyProtectedRoute>} />
      <Route path="/my-payslips" element={<CompanyProtectedRoute><MyPayslipsPage /></CompanyProtectedRoute>} />
      <Route path="/tech" element={<CompanyProtectedRoute><TechnicianDashboard /></CompanyProtectedRoute>} />
      <Route path="/s/:qrId" element={<FieldProtectedRoute><ScanLandingPage /></FieldProtectedRoute>} />
      <Route path="/tech/tools" element={<FieldProtectedRoute><MyToolsPage /></FieldProtectedRoute>} />
      <Route path="/tech/my-money" element={<FieldProtectedRoute><MyMoneyPage /></FieldProtectedRoute>} />
      <Route path="/tech/labor-quantities" element={<FieldProtectedRoute><LaborQuantitiesPage /></FieldProtectedRoute>} />
      <Route path="/notifications" element={<CompanyProtectedRoute><NotificationsPage /></CompanyProtectedRoute>} />
      {/* FIX-WH-02 (Р126): site receipt ↔ invoice — office inbox + technician check */}
      <Route path="/material-matching" element={<CompanyProtectedRoute><MaterialMatchingPage /></CompanyProtectedRoute>} />
      {/* PWA-02: the field user's unsent records; the page a blocked device lands on */}
      <Route path="/my-unsent" element={<CompanyProtectedRoute><MyUnsentPage /></CompanyProtectedRoute>} />
      <Route path="/device-blocked" element={<DeviceBlockedPage />} />
      <Route path="/sync-console" element={<OwnerAdminRoute><SyncConsolePage /></OwnerAdminRoute>} />

      {/* Admin-only routes — Technician/Worker/Driver redirected to /tech */}
      <Route path="/site-attendance" element={<AdminRoute><SiteAttendancePage /></AdminRoute>} />
      <Route path="/work-reports/new" element={<AdminRoute><WorkReportFormPage /></AdminRoute>} />
      <Route path="/work-reports/:reportId" element={<AdminRoute><WorkReportFormPage /></AdminRoute>} />
      <Route path="/review-reports" element={<AdminRoute><WorkReportReviewPage /></AdminRoute>} />
      <Route path="/reports" element={<AdminRoute><ReportsModulePage /></AdminRoute>} />
      <Route path="/reminders" element={<AdminRoute><RemindersPage /></AdminRoute>} />
      <Route path="/offers" element={<AdminRoute><OffersListPage /></AdminRoute>} />
      <Route path="/offers/new" element={<AdminRoute><OfferEditorPage /></AdminRoute>} />
      <Route path="/offers/:offerId" element={<AdminRoute><OfferEditorPage /></AdminRoute>} />
      <Route path="/activity-catalog" element={<AdminRoute><ActivityCatalogPage /></AdminRoute>} />
      <Route path="/ai-calibration" element={<OwnerAdminRoute><AICalibrationPage /></OwnerAdminRoute>} />{/* FIX-PERM-02: server ai_calibration = Admin/Owner */}
      <Route path="/procurement" element={<AdminRoute><ProcurementPage /></AdminRoute>} />
      <Route path="/inventory" element={<AdminRoute><InventoryDashboardPage /></AdminRoute>} />
      {/* LIVE-OPS-01 / TASK 5C — Canonical warehouse surface */}
      <Route path="/warehouse/canonical" element={<CanonicalWarehouseRoute><CanonicalWarehousePage /></CanonicalWarehouseRoute>} />
      <Route path="/historical-offers" element={<OwnerAdminRoute><HistoricalOffersPage /></OwnerAdminRoute>} />{/* FIX-PERM-02: server historical_offers = Admin/Owner */}
      <Route path="/employees" element={<PeopleRoute><EmployeesPage /></PeopleRoute>} />
      <Route path="/employees/:userId" element={<PeopleRoute><EmployeeDetailPage /></PeopleRoute>} />
      <Route path="/brigades" element={<AdminRoute><BrigadesPage /></AdminRoute>} />
      <Route path="/projects/:projectId/novo-smr" element={<AdminRoute><NovoSMRPage /></AdminRoute>} />
      <Route path="/projects/:projectId/financial" element={<FinanceRoute><ProjectFinancialPage /></FinanceRoute>} />
      <Route path="/projects/:projectId/progress" element={<AdminRoute><ProjectProgressPage /></AdminRoute>} />
      <Route path="/projects/:projectId/operations" element={<FinanceRoute><ProjectOperationsPage /></FinanceRoute>} />
      <Route path="/projects/:projectId/schedule" element={<AdminRoute><ProjectSchedulePage /></AdminRoute>} />
      <Route path="/advances" element={<FinanceRoute><AdvancesPage /></FinanceRoute>} />
      <Route path="/pay-runs" element={<FinanceRoute><PayRunsPage /></FinanceRoute>} />
      {/* LAB-AKORD-01: akord quantity enter / approve; Technician via the field route */}
      <Route path="/labor-quantities" element={<AdminRoute><LaborQuantitiesPage /></AdminRoute>} />
      <Route path="/finance" element={<FinanceRoute><FinanceOverviewPage /></FinanceRoute>} />
      <Route path="/finance/accounts" element={<FinanceRoute><FinancialAccountsPage /></FinanceRoute>} />
      <Route path="/finance/invoices" element={<FinanceRoute><InvoicesPage /></FinanceRoute>} />
      <Route path="/finance/invoices/new" element={<FinanceRoute><InvoiceEditorPage /></FinanceRoute>} />
      <Route path="/finance/invoices/:invoiceId" element={<FinanceRoute><InvoiceEditorPage /></FinanceRoute>} />
      <Route path="/finance/invoices/:invoiceId/lines" element={<FinanceRoute><InvoiceLinesPage /></FinanceRoute>} />
      <Route path="/finance/payments" element={<FinanceRoute><PaymentsPage /></FinanceRoute>} />
      <Route path="/finance/payments/new" element={<FinanceRoute><PaymentsPage /></FinanceRoute>} />
      <Route path="/overhead" element={<FinanceRoute><OverheadPage /></FinanceRoute>} />
      <Route path="/overhead/snapshots/:snapshotId" element={<FinanceRoute><OverheadSnapshotDetailPage /></FinanceRoute>} />
      {/* Data Module Routes */}
      <Route path="/data/warehouses" element={<AdminRoute><WarehousesPage /></AdminRoute>} />
      <Route path="/assets/qr" element={<AdminRoute><AssetsQrBasePage /></AdminRoute>} />
      <Route path="/assets/items" element={<AdminRoute><AssetsItemsPage /></AdminRoute>} />
      <Route path="/assets/units" element={<AdminRoute><AssetsUnitsPage /></AdminRoute>} />
      <Route path="/assets/units/:unitId" element={<AdminRoute><AssetUnitDetailPage /></AdminRoute>} />
      <Route path="/assets/batch-intake" element={<FieldProtectedRoute><AssetsBatchIntakePage /></FieldProtectedRoute>} />
      <Route path="/assets/intake-review" element={<OwnerAdminRoute><AssetsIntakeReviewPage /></OwnerAdminRoute>} />{/* FIX-PERM-02: server require_admin */}
      <Route path="/data/master-data" element={<MasterDataRoute><MasterDataReviewPage /></MasterDataRoute>} />
      <Route path="/data/counterparties" element={<AdminRoute><CounterpartiesPage /></AdminRoute>} />
      <Route path="/data/items" element={<AdminRoute><ItemsPage /></AdminRoute>} />
      <Route path="/sales" element={<FinanceRoute><SalesPage /></FinanceRoute>} />{/* FIX-PERM-02: sales history/margins are finance reads */}
      <Route path="/finance/analysis" element={<FinanceRoute><FinanceAnalysisPage /></FinanceRoute>} />
      <Route path="/data/prices" element={<FinanceRoute><PricesPage /></FinanceRoute>} />
      <Route path="/data/turnover" element={<FinanceRoute><TurnoverPage /></FinanceRoute>} />
      <Route path="/data/clients" element={<AdminRoute><ClientsPage /></AdminRoute>} />
      <Route path="/reports/finance-details" element={<FinanceRoute><FinanceDetailsPage /></FinanceRoute>} />
      {/* Work Logs Module */}
      <Route path="/daily-logs" element={<AdminRoute><DailyLogsPage /></AdminRoute>} />
      <Route path="/change-orders" element={<AdminRoute><ChangeOrdersPage /></AdminRoute>} />
      <Route path="/missing-smr" element={<AdminRoute><MissingSMRPage /></AdminRoute>} />
      <Route path="/smr-analyses" element={<AdminRoute><SMRAnalysisListPage /></AdminRoute>} />
      <Route path="/projects/:projectId/smr-analysis/:analysisId" element={<AdminRoute><SMRAnalysisPage /></AdminRoute>} />
      <Route path="/pricing" element={<FinanceRoute><MaterialCatalogPage /></FinanceRoute>} />
      <Route path="/contract-payments" element={<FinanceRoute><ContractPaymentsPage /></FinanceRoute>} />
      <Route path="/worker-calendar" element={<PeopleRoute><WorkerCalendarPage /></PeopleRoute>} />
      <Route path="/alarms" element={<AdminRoute><AlarmsDashboardPage /></AdminRoute>} />
      <Route path="/all-reports" element={<AdminRoute><AllReportsPage /></AdminRoute>} />
      <Route path="/clients/:clientId" element={<AdminRoute><ClientDetailPage /></AdminRoute>} />
      <Route path="/ocr-invoices" element={<FinanceRoute><OCRInvoicePage /></FinanceRoute>} />
      <Route path="/users" element={<AdminRoute><UsersPage /></AdminRoute>} />
      <Route path="/settings" element={<AdminRoute><CompanySettingsPage /></AdminRoute>} />

      {/* RC90 anchors (WP-00): a package writes ONLY between its own BEGIN/END lines (docs/ops/RC90_ANCHORS.md) */}
      {/* === RC90 WP-01 ROUTES BEGIN === */}
      {/* === RC90 WP-01 ROUTES END === */}

      {/* === RC90 WP-02 ROUTES BEGIN === */}
      <Route path="/portal" element={<CompanyProtectedRoute><PortalTodayPage /></CompanyProtectedRoute>} />
      <Route path="/portal/report" element={<CompanyProtectedRoute><PortalReportPage /></CompanyProtectedRoute>} />
      <Route path="/portal/hours" element={<CompanyProtectedRoute><PortalHoursPage /></CompanyProtectedRoute>} />
      <Route path="/portal/team" element={<CompanyProtectedRoute><PortalTeamPage /></CompanyProtectedRoute>} />
      <Route path="/portal/management" element={<CompanyProtectedRoute><PortalQuickManagementPage /></CompanyProtectedRoute>} />
      <Route path="/portal/projects" element={<CompanyProtectedRoute><PortalSelectSitePage /></CompanyProtectedRoute>} />
      <Route path="/portal/projects/:projectId" element={<CompanyProtectedRoute><PortalSiteMapPage /></CompanyProtectedRoute>} />
      <Route path="/portal/check" element={<CompanyProtectedRoute><PortalCheckPage /></CompanyProtectedRoute>} />
      <Route path="/portal/stats" element={<CompanyProtectedRoute><PortalStatsPage /></CompanyProtectedRoute>} />
      <Route path="/portal/people" element={<CompanyProtectedRoute><PortalPeoplePage /></CompanyProtectedRoute>} />
      {/* lowest rank: a package's own /portal/... route wins (lib/portal/registry.js) */}
      <Route path="/portal/*" element={<CompanyProtectedRoute><PortalNotReadyPage /></CompanyProtectedRoute>} />
      {/* === RC90 WP-02 ROUTES END === */}

      {/* === RC90 WP-03 ROUTES BEGIN === */}
      {/* === RC90 WP-03 ROUTES END === */}

      {/* === RC90 WP-04 ROUTES BEGIN === */}
      {/* === RC90 WP-04 ROUTES END === */}

      {/* === RC90 WP-05 ROUTES BEGIN === */}
      {/* === RC90 WP-05 ROUTES END === */}

      {/* === RC90 WP-06 ROUTES BEGIN === */}
      <Route path="/requests" element={<AdminRoute><RequestsPage /></AdminRoute>} />
      <Route path="/portal/requests" element={<CompanyProtectedRoute><MyRequestsScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/requests/new" element={<CompanyProtectedRoute><NewRequestScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/requests/:requestId" element={<CompanyProtectedRoute><RequestScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/delivery" element={<CompanyProtectedRoute><DeliveriesScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/trip" element={<CompanyProtectedRoute><DriverTripScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/driver" element={<CompanyProtectedRoute><DriverTodayScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/driver/pool" element={<CompanyProtectedRoute><DriverPoolScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/driver/invoices" element={<CompanyProtectedRoute><DriverInvoicesScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/driver/hours" element={<CompanyProtectedRoute><DriverHoursScreen /></CompanyProtectedRoute>} />
      <Route path="/portal/driver/history" element={<CompanyProtectedRoute><DriverHistoryScreen /></CompanyProtectedRoute>} />
      {/* === RC90 WP-06 ROUTES END === */}

      {/* === RC90 WP-08 ROUTES BEGIN === */}
      <Route path="/portal/receipts" element={<CompanyProtectedRoute><MyReceiptsPage /></CompanyProtectedRoute>} />
      <Route path="/portal/receipts/new" element={<CompanyProtectedRoute><NewReceiptPage /></CompanyProtectedRoute>} />
      <Route path="/portal/receipts/checks" element={<CompanyProtectedRoute><SiteReceiptChecks /></CompanyProtectedRoute>} />
      <Route path="/portal/money" element={<CompanyProtectedRoute><AccountableMoneyPage /></CompanyProtectedRoute>} />
      <Route path="/finance/receipts" element={<FinanceRoute><ReceiptsInboxPage /></FinanceRoute>} />
      {/* === RC90 WP-08 ROUTES END === */}

      {/* === RC90 WP-10 ROUTES BEGIN === */}
      <Route path="/photos" element={<CompanyProtectedRoute><MediaGalleryPage /></CompanyProtectedRoute>} />
      {/* === RC90 WP-10 ROUTES END === */}

      {/* === RC90 WP-11 ROUTES BEGIN === */}
      <Route path="/portal/car" element={<CompanyProtectedRoute><PortalCarPage /></CompanyProtectedRoute>} />
      <Route path="/assets/vehicles" element={<AdminRoute><AssetsVehiclesPage /></AdminRoute>} />
      {/* === RC90 WP-11 ROUTES END === */}

      {/* === RC90 WP-12 ROUTES BEGIN === */}
      {/* === RC90 WP-12 ROUTES END === */}

      {/* === RC90 WP-13 ROUTES BEGIN === */}
      <Route path="/statistics" element={<FinanceRoute><StatisticsPage /></FinanceRoute>} />
      {/* === RC90 WP-13 ROUTES END === */}

      {/* === RC90 WP-14 ROUTES BEGIN === */}
      <Route path="/approvals" element={<AdminRoute><ApprovalsPage /></AdminRoute>} />
      {/* === RC90 WP-14 ROUTES END === */}

      {/* === RC90 WP-15 ROUTES BEGIN === */}
      <Route path="/data-quality" element={<CompanyProtectedRoute><DataQualityPage /></CompanyProtectedRoute>} />
      <Route path="/audit" element={<CompanyProtectedRoute><AuditEventsPage /></CompanyProtectedRoute>} />
      {/* === RC90 WP-15 ROUTES END === */}

      {/* === RC90 WP-16 ROUTES BEGIN === */}
      <Route path="/alarms/rules" element={<OwnerAdminRoute><AlarmRulesPage /></OwnerAdminRoute>} />
      <Route path="/portal/problem" element={<CompanyProtectedRoute><ProblemPage /></CompanyProtectedRoute>} />
      {/* === RC90 WP-16 ROUTES END === */}
      
      {/* Company routes that also require platform admin (hybrid) */}
      <Route path="/plans" element={<CompanyProtectedRoute><PlatformAdminGuard><PlanSelectionPage /></PlatformAdminGuard></CompanyProtectedRoute>} />
      <Route path="/billing" element={<CompanyProtectedRoute><PlatformAdminGuard><BillingSettingsPage /></PlatformAdminGuard></CompanyProtectedRoute>} />
      <Route path="/billing/success" element={<CompanyProtectedRoute><PlatformAdminGuard><BillingSuccessPage /></PlatformAdminGuard></CompanyProtectedRoute>} />
      <Route path="/mobile-settings" element={<CompanyProtectedRoute><PlatformAdminGuard><MobileSettingsPage /></PlatformAdminGuard></CompanyProtectedRoute>} />
      <Route path="/modules" element={<CompanyProtectedRoute><PlatformAdminGuard><ModuleTogglesPage /></PlatformAdminGuard></CompanyProtectedRoute>} />
      <Route path="/audit-log" element={<CompanyProtectedRoute><PlatformAdminGuard><AuditLogPage /></PlatformAdminGuard></CompanyProtectedRoute>} />
      
      {/* ══════════════════════════════════════════════════════════════════ */}
      {/* PLATFORM Routes - use bw_platform_token (SEPARATE) */}
      {/* ══════════════════════════════════════════════════════════════════ */}
      
      {/* Platform login - public */}
      <Route path="/platform/login" element={<PlatformPublicRoute><PlatformLoginPage /></PlatformPublicRoute>} />
      
      {/* Platform dashboard - protected by platform token */}
      <Route path="/platform" element={<PlatformProtectedRoute><PlatformLayout /></PlatformProtectedRoute>}>
        <Route index element={<PlatformDashboardPage />} />
        <Route path="billing" element={<PlatformBillingPage />} />
        <Route path="modules" element={<PlatformModulesPage />} />
        <Route path="audit-log" element={<PlatformAuditLogPage />} />
        <Route path="mobile-settings" element={<PlatformMobileSettingsPage />} />
      </Route>
      
      {/* Platform logout */}
      <Route path="/platform/logout" element={<PlatformLogoutRoute />} />
      
      {/* Catch-all */}
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

function PlatformLogoutRoute() {
  const { platformLogout } = usePlatformAuth();
  platformLogout();
  return <Navigate to="/platform/login" replace />;
}

function App() {
  return (
    <AuthProvider>
      <PlatformAuthProvider>
        <ProjectProvider>
          <BrowserRouter>
            <AppRoutes />
            <PwaBanners />
          </BrowserRouter>
          <AppToaster />
        </ProjectProvider>
      </PlatformAuthProvider>
    </AuthProvider>
  );
}

export default App;
