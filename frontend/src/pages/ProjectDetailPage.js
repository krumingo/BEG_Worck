import { useEffect, useState, useCallback } from "react";
import { useParams, useNavigate, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useActiveProject } from "@/contexts/ProjectContext";
import { useAuth } from "@/contexts/AuthContext";
import { canReadFinance, canReadBudgetView } from "@/lib/financeAccess";
import { canCreateProjects, canWriteClients } from "@/lib/screenAccess";
import API from "@/lib/api";
import AssetQrBlock from "@/components/AssetQrBlock";
import ProjectReopenButton from "@/components/ProjectReopenButton";
import { formatDate, formatCurrency } from "@/lib/i18nUtils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer } from "recharts";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  ArrowLeft, Users, CalendarDays, Building2, User, Phone, Mail, Hash, AlertTriangle, Sparkles, Pencil,
  FileText, Package, Wallet, Plus, Loader2, Eye, Shield, Clock,
  TrendingUp, Receipt, Boxes, Scale, UserPlus, BarChart3, Hammer, MapPin,
  ChevronDown, ChevronRight, CreditCard, ClipboardList, Upload,
} from "lucide-react";
import ClientSelector from "@/components/ClientSelector";
import ClientPickerModal from "@/components/ClientPickerModal";
import ExtraWorkModal from "@/components/ExtraWorkModal";
import ExtraWorksDraftPanel from "@/components/ExtraWorksDraftPanel";
import ProjectMaterialLedger from "@/components/ProjectMaterialLedger";
import ProjectSMRTab from "@/components/ProjectSMRTab";
import LocationTreePanel from "@/components/LocationTreePanel";
import SMRLocationMap from "@/components/SMRLocationMap";
import ProjectInfoPanel from "@/components/ProjectInfoPanel";
import SMRGroupsPanel from "@/components/SMRGroupsPanel";
import ProjectPnLDashboard from "@/components/ProjectPnLDashboard";
import ExpectedActualPanel from "@/components/ExpectedActualPanel";
import MaterialWastePanel from "@/components/MaterialWastePanel";
import SubcontractorPerformancePanel from "@/components/SubcontractorPerformancePanel";
import ProjectActivitiesTable from "@/components/ProjectActivitiesTable";
import CentralizedActivitiesTable from "@/components/CentralizedActivitiesTable";
import { toast } from "sonner";
import CentralizedProjectView from "@/components/CentralizedProjectView";
import FinancialResultsCard from "@/components/FinancialResultsCard";
import ProjectPersonnelPanel from "@/components/ProjectPersonnelPanel";
import SiteWorkersPanel from "@/components/SiteWorkersPanel";
import ExcelImportV2Modal from "@/components/ExcelImportV2Modal";
import ProjectFinanceCard from "@/components/ProjectFinanceCard";
import useBulkSelection from "@/hooks/useBulkSelection";
import OvertimeOverrideModal from "@/components/OvertimeOverrideModal";
import { ProjectPersonnelCard } from "@/components/DailyReportDialog";
import ObjectDailyReportTab from "@/components/ObjectDailyReportTab";
import ProjectAssetsTab from "@/components/ProjectAssetsTab";
// RC90 WP-12 (FLOW-001 P-04A/P-10, Р184, FLOW-007): site card, statuses, project changes
import ProjectSiteCard from "@/components/ProjectSiteCard";
import ProjectLifecycleBar, { statusLabel } from "@/components/ProjectLifecycleBar";
import ProjectChangesPanel from "@/components/ProjectChangesPanel";
// RC90 anchors of the project page (docs/ops/RC90_ANCHORS.md): WP-13 (project dashboard and
// reports) and WP-15 (data quality, audit, history) write only inside their own blocks.
// === RC90 WP-13 IMPORTS BEGIN ===
import ObjectDashboard from "@/components/ObjectDashboard";
// === RC90 WP-13 IMPORTS END ===

// === RC90 WP-15 IMPORTS BEGIN ===
import ProjectTimeline, { TIMELINE_ROLES } from "@/components/ProjectTimeline";
// === RC90 WP-15 IMPORTS END ===

const STATUS_COLORS = {
  Draft: "bg-gray-500/20 text-gray-400 border-gray-500/30",
  Active: "bg-emerald-500/20 text-emerald-400 border-emerald-500/30",
  Paused: "bg-amber-500/20 text-amber-400 border-amber-500/30",
  Stopped: "bg-amber-500/20 text-amber-400 border-amber-500/30",
  FinanciallyClosed: "bg-indigo-500/20 text-indigo-300 border-indigo-500/30",
  Completed: "bg-blue-500/20 text-blue-400 border-blue-500/30",
  Cancelled: "bg-red-500/20 text-red-400 border-red-500/30",
  Finished: "bg-blue-500/20 text-blue-400 border-blue-500/30",
  Archived: "bg-gray-500/20 text-gray-400 border-gray-500/30",
};

const WARRANTY_OPTIONS = [
  { value: 3, label: "3 месеца" }, { value: 6, label: "6 месеца" },
  { value: 12, label: "12 месеца" }, { value: 24, label: "24 месеца" },
];

// R169 №1: the project's Operations / Finance / Progress pages had no link from anywhere.
// Operations and Finance are FinanceRoute screens (SEC-02) — shown to the finance roles
// only; Progress is open to everyone who sees this page. The menu is not touched.
export function ProjectQuickLinks({ projectId, seesFinance, navigate }) {
  return (
    <div className="flex items-center gap-2 flex-wrap" data-testid="project-quick-links">
      {seesFinance && (
        <Button variant="outline" size="sm" onClick={() => navigate(`/projects/${projectId}/operations`)} className="text-xs gap-1" data-testid="link-operations">
          <Hammer className="w-4 h-4" /> Операции
        </Button>
      )}
      {seesFinance && (
        <Button variant="outline" size="sm" onClick={() => navigate(`/projects/${projectId}/financial`)} className="text-xs gap-1" data-testid="link-financial">
          <TrendingUp className="w-4 h-4" /> Финанси
        </Button>
      )}
      <Button variant="outline" size="sm" onClick={() => navigate(`/projects/${projectId}/progress`)} className="text-xs gap-1" data-testid="link-progress">
        <BarChart3 className="w-4 h-4" /> Прогрес
      </Button>
    </div>
  );
}

export default function ProjectDetailPage() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const { t } = useTranslation();
  // SEC-02 (R20): project money for Owner/Admin/Accountant; the Technical Manager sees
  // only the budget view (budget + spent + remaining per SMR) of his own projects.
  const { user } = useAuth();
  const seesFinance = canReadFinance(user?.role);
  const seesBudget = canReadBudgetView(user?.role);
  // FIX-PERM-04 (screen = server): sub-object / group creation is Admin/Owner (R111,
  // projects.wrap_in_group / add_subproject_to_group); creating a client and linking it is
  // the office (R112 clients.create_company_client / create_person_client, R22 client-link).
  const mayCreateObjects = canCreateProjects(user?.role);
  const mayPickClient = canWriteClients(user?.role);

  const { setActiveProject } = useActiveProject();
  const [loading, setLoading] = useState(true);
  const [dashboard, setDashboard] = useState(null);
  const [showClientModal, setShowClientModal] = useState(false);
  const [showClientPicker, setShowClientPicker] = useState(false);
  const [savingWarranty, setSavingWarranty] = useState(false);
  const [showExtraWork, setShowExtraWork] = useState(false);
  const [extraWorkRefresh, setExtraWorkRefresh] = useState(0);
  const [pendingReports, setPendingReports] = useState([]);
  const [aggregate, setAggregate] = useState(null);
  const [showAddSMR, setShowAddSMR] = useState(false);
  const [showImportSMR, setShowImportSMR] = useState(false);
  const [showExcelImport, setShowExcelImport] = useState(false);
  const bulk = useBulkSelection();
  const [bulkLoading, setBulkLoading] = useState(false);
  const [overrideOpen, setOverrideOpen] = useState(false);
  const [overrideBlocked, setOverrideBlocked] = useState([]);
  const [showSubProjectDialog, setShowSubProjectDialog] = useState(false);
  const [newSubName, setNewSubName] = useState("");
  const [creatingSub, setCreatingSub] = useState(false);
  const [aggView, setAggView] = useState("summary"); // "summary" | "individual"
  // Wrap-in-group dialog (нов подход — БЕЗ миграция)
  const [showWrapDialog, setShowWrapDialog] = useState(false);
  const [wrapGroupName, setWrapGroupName] = useState("");
  const [wrapSubName, setWrapSubName] = useState("");
  const [wrapping, setWrapping] = useState(false);

  // Add sub-project to existing group (когато сме в шапка)
  const [showAddSubDialog, setShowAddSubDialog] = useState(false);
  const [addSubName, setAddSubName] = useState("");
  const [addingSub, setAddingSub] = useState(false);

  // Tab from URL hash
  const hashTab = location.hash?.replace("#", "") || "overview";
  const [activeTab, setActiveTab] = useState(hashTab);

  const handleTabChange = (val) => {
    setActiveTab(val);
    window.history.replaceState(null, "", `#${val}`);
  };

  const fetchDashboard = useCallback(async () => {
    try {
      const res = await API.get(`/projects/${projectId}/dashboard`);
      setDashboard(res.data);
      // Set active project context
      const p = res.data.project;
      if (p) setActiveProject({ id: p.id || projectId, name: p.name, code: p.code, address_text: p.address_text });
    } catch (err) { console.error(err); }
    finally { setLoading(false); }
  }, [projectId, setActiveProject]);

  useEffect(() => { fetchDashboard(); }, [fetchDashboard]);

  useEffect(() => {
    if (projectId) {
      API.get(`/projects/${projectId}/pending-reports`).then(r => setPendingReports(r.data?.items || [])).catch(() => {});
      API.get(`/projects/${projectId}/aggregate`).then(r => setAggregate(r.data?.has_children ? r.data : null)).catch(() => {});
    }
  }, [projectId]);

  const handleApproveReport = async (reportId) => {
    try {
      await API.post(`/daily-reports/${reportId}/approve`);
      setPendingReports(prev => prev.filter(r => r.id !== reportId));
      fetchDashboard();
    } catch (err) { toast.error(err.response?.data?.detail || "Грешка при одобрение"); }
  };

  const handleRejectReport = async (reportId) => {
    try {
      await API.post(`/daily-reports/${reportId}/reject`, { reason: "Отхвърлен" });
      setPendingReports(prev => prev.filter(r => r.id !== reportId));
    } catch (err) { toast.error(err.response?.data?.detail || "Грешка при отхвърляне"); }
  };

  const handleWarrantyChange = async (value) => {
    setSavingWarranty(true);
    try {
      await API.put(`/projects/${projectId}`, { warranty_months: parseInt(value) });
      setDashboard(prev => ({ ...prev, project: { ...prev.project, warranty_months: parseInt(value) } }));
    } catch { /* */ }
    finally { setSavingWarranty(false); }
  };

  const handleCreateSubProject = async () => {
    if (!newSubName.trim()) return;
    setCreatingSub(true);
    try {
      const res = await API.post(`/projects/${projectId}/create-sub-project`, { name: newSubName.trim() });
      const created = res.data?.children_created || [];
      if (created.length === 2) {
        toast.success(`Създадени под-обекти ${created[0].code} и ${created[1].code}`);
      } else if (created.length === 1) {
        toast.success(`Създаден под-обект ${created[0].code}`);
      }
      setShowSubProjectDialog(false);
      setNewSubName("");
      fetchDashboard();
      // Refresh aggregate
      API.get(`/projects/${projectId}/aggregate`).then(r => setAggregate(r.data?.has_children ? r.data : null)).catch(() => {});
    } catch (err) {
      toast.error(err.response?.data?.detail || "Грешка при създаване");
    } finally { setCreatingSub(false); }
  };

  // ── Нов подход: Wrap съществуващ обект в шапка БЕЗ миграция ──
  const handleWrapInGroup = async () => {
    if (!wrapSubName.trim()) {
      toast.error("Името на новия под-обект е задължително");
      return;
    }
    setWrapping(true);
    try {
      const res = await API.post(`/projects/${projectId}/wrap-in-group`, {
        group_name: wrapGroupName.trim() || undefined,
        new_subproject_name: wrapSubName.trim(),
      });
      toast.success(`Шапката "${res.data.group_name}" е създадена. Този обект и "${res.data.new_subproject_name}" са под нея.`);
      setShowWrapDialog(false);
      setWrapGroupName("");
      setWrapSubName("");
      if (res.data.group_id) {
        navigate(`/projects/${res.data.group_id}`);
      } else {
        fetchDashboard();
      }
    } catch (err) {
      toast.error(err.response?.data?.detail || "Грешка при преобразуване");
    } finally { setWrapping(false); }
  };

  // ── Добавяне на още един под-обект към съществуваща шапка ──
  const handleAddSubproject = async () => {
    if (!addSubName.trim()) {
      toast.error("Името е задължително");
      return;
    }
    setAddingSub(true);
    try {
      const res = await API.post(`/projects/${projectId}/add-subproject`, {
        name: addSubName.trim(),
      });
      toast.success(`Под-обект "${res.data.new_subproject_name}" е добавен`);
      setShowAddSubDialog(false);
      setAddSubName("");
      fetchDashboard();
      API.get(`/projects/${projectId}/aggregate`).then(r => setAggregate(r.data?.has_children ? r.data : null)).catch(() => {});
    } catch (err) {
      toast.error(err.response?.data?.detail || "Грешка при добавяне");
    } finally { setAddingSub(false); }
  };

  if (loading) return <div className="flex items-center justify-center h-96"><Loader2 className="w-8 h-8 animate-spin text-yellow-500" /></div>;
  if (!dashboard) return <div className="p-6 text-center text-gray-400">Проектът не е намерен</div>;

  const { project, client, progress, team, invoices, offers, materials, balance, sub_projects, parent_project } = dashboard;

  return (
    <div className="p-4 md:p-6 space-y-4" data-testid="project-detail-page">
      {/* Header */}
      <div className="flex items-center gap-4 flex-wrap">
        <Button variant="ghost" size="sm" onClick={() => navigate(parent_project ? `/projects/${parent_project.id}` : "/projects")} className="text-gray-400 hover:text-white">
          <ArrowLeft className="w-4 h-4 mr-2" /> {parent_project ? parent_project.name : "Проекти"}
        </Button>
        <div className="flex-1 min-w-0">
          <h1 className="text-2xl font-bold text-white truncate">{project.name}</h1>
          <div className="flex items-center gap-2">
            <p className="text-gray-400 text-sm">{project.code}</p>
            {parent_project && <Badge variant="outline" className="text-[9px] text-cyan-400 border-cyan-500/30">Обект</Badge>}
            {project.is_group && <Badge variant="outline" className="text-[9px] text-violet-400 border-violet-500/30">Шапка</Badge>}
          </div>
        </div>

        {/* Sub-project actions */}
        {mayCreateObjects && !parent_project && !project.is_group && (sub_projects?.length || 0) === 0 && (
          <Button
            variant="outline"
            size="sm"
            onClick={() => { setWrapGroupName(project.name || ""); setWrapSubName(""); setShowWrapDialog(true); }}
            className="text-violet-400 border-violet-500/30 hover:bg-violet-500/10"
            data-testid="btn-wrap-in-group"
          >
            <Plus className="w-4 h-4 mr-1" /> Под-обект
          </Button>
        )}

        {mayCreateObjects && (project.is_group || (sub_projects?.length || 0) > 0) && !parent_project && (
          <Button
            variant="outline"
            size="sm"
            onClick={() => { setAddSubName(""); setShowAddSubDialog(true); }}
            className="text-violet-400 border-violet-500/30 hover:bg-violet-500/10"
            data-testid="btn-add-subproject"
          >
            <Plus className="w-4 h-4 mr-1" /> Нов под-обект
          </Button>
        )}

        <ProjectQuickLinks projectId={projectId} seesFinance={seesFinance} navigate={navigate} />
        <AssetQrBlock entityType="project" entityId={projectId} name={project.name} code={project.code} />
        <ProjectReopenButton project={project} role={user?.role} onDone={() => fetchDashboard()} />
        <ProjectLifecycleBar project={project} role={user?.role} onDone={() => fetchDashboard()} />
        <Badge className={STATUS_COLORS[project.status] || ""} data-testid="project-status-badge"
          title={project.pause?.resume_condition || undefined}>{statusLabel(t, project.status)}</Badge>
      </div>

      {/* Tabs */}
      <Tabs value={activeTab} onValueChange={handleTabChange} className="w-full">
        <TabsList className="w-full justify-start overflow-x-auto flex-nowrap bg-gray-800/50 border border-gray-700 h-auto p-1" data-testid="project-tabs">
          <TabsTrigger value="overview" data-testid="tab-overview">{t("projectDetail.tabs.overview")}</TabsTrigger>
          <TabsTrigger value="smr" data-testid="tab-smr">{t("projectDetail.tabs.smr")}</TabsTrigger>
          <TabsTrigger value="offers" data-testid="tab-offers">Оферти</TabsTrigger>
          <TabsTrigger value="locations" data-testid="tab-locations">{t("projectDetail.tabs.locations")}</TabsTrigger>
          <TabsTrigger value="finance" data-testid="tab-finance">{t("projectDetail.tabs.finance")}</TabsTrigger>
          <TabsTrigger value="info" data-testid="tab-info">{t("projectDetail.tabs.info")}</TabsTrigger>
          <TabsTrigger value="team" data-testid="tab-team">{t("projectDetail.tabs.team")}</TabsTrigger>
          <TabsTrigger value="assets" data-testid="tab-assets">Активи</TabsTrigger>

          {/* === RC90 WP-13 TABS BEGIN === */}
          {/* === RC90 WP-13 TABS END === */}

          {/* === RC90 WP-15 TABS BEGIN === */}
          {TIMELINE_ROLES.includes(user?.role) && (
            <TabsTrigger value="history" data-testid="tab-history">{t("wp15.timeline.tab")}</TabsTrigger>
          )}
          {/* === RC90 WP-15 TABS END === */}
        </TabsList>

        {/* ════ TAB: OVERVIEW ════ */}
        <TabsContent value="overview" className="space-y-4 mt-4">
          {/* RC90 WP-12 (Р184): address, access, „📍 Навигация“, contact by role */}
          <ProjectSiteCard projectId={projectId} refreshKey={project.updated_at} />

          {/* === RC90 WP-13 OVERVIEW BEGIN === */}
          {seesFinance && <ObjectDashboard projectId={projectId} refreshKey={project.updated_at} />}
          {/* === RC90 WP-13 OVERVIEW END === */}

          {/* Pending Approval - compact with link to Team tab */}
          {pendingReports.length > 0 && (
            <button onClick={() => handleTabChange("team")} className="w-full flex items-center gap-3 px-4 py-2.5 rounded-lg bg-amber-500/5 border border-amber-500/30 hover:bg-amber-500/10 transition-colors text-left" data-testid="pending-approval">
              <AlertTriangle className="w-4 h-4 text-amber-400 flex-shrink-0" />
              <span className="text-sm text-amber-400 font-medium">{pendingReports.length} отчета за одобрение</span>
              <ChevronRight className="w-4 h-4 text-amber-400 ml-auto" />
            </button>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {/* Card: Обект */}
            <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-project">
              <div className="flex items-center gap-2 mb-3"><Building2 className="w-5 h-5 text-yellow-500" /><h3 className="font-semibold text-white">Обект</h3></div>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between"><span className="text-gray-400">Код:</span><span className="text-white font-mono">{project.code}</span></div>
                <div className="flex justify-between"><span className="text-gray-400">Име:</span><span className="text-white">{project.name}</span></div>
                <div className="flex justify-between items-center">
                  <span className="text-gray-400">Гаранция:</span>
                  <Select value={project.warranty_months?.toString() || ""} onValueChange={handleWarrantyChange} disabled={savingWarranty}>
                    <SelectTrigger className="w-32 h-8 bg-gray-700 border-gray-600 text-sm"><SelectValue placeholder="Избери" /></SelectTrigger>
                    <SelectContent className="bg-gray-800 border-gray-700">{WARRANTY_OPTIONS.map(o => <SelectItem key={o.value} value={o.value.toString()}>{o.label}</SelectItem>)}</SelectContent>
                  </Select>
                </div>
                {project.address_text && <div className="pt-2 border-t border-gray-700"><span className="text-gray-400 text-xs">Адрес:</span><p className="text-white text-sm mt-1">{project.address_text}</p></div>}
              </div>
            </div>

            {/* Card: Клиент */}
            <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-client">
              <div className="flex items-center justify-between mb-3">
                <div className="flex items-center gap-2">
                  {client.owner_type === "company" ? <Building2 className="w-5 h-5 text-blue-500" /> : <User className="w-5 h-5 text-green-500" />}
                  <h3 className="font-semibold text-white">Клиент</h3>
                </div>
                <div className="flex items-center gap-1">
                  {client.owner_data && <Button variant="ghost" size="sm" onClick={() => setShowClientModal(true)} className="text-gray-400 hover:text-white"><Eye className="w-4 h-4" /></Button>}
                  {mayPickClient && <Button variant="ghost" size="sm" onClick={() => setShowClientPicker(true)} className="text-yellow-400 hover:text-yellow-300" data-testid="btn-pick-client"><UserPlus className="w-4 h-4" /></Button>}
                </div>
              </div>
              {client.owner_data ? (
                <div className="space-y-1 text-sm">
                  <Badge variant="outline" className="text-xs">{client.owner_type === "company" ? "Фирма" : "Частно лице"}</Badge>
                  <p className="text-white font-medium">{client.owner_data.name || `${client.owner_data.first_name || ""} ${client.owner_data.last_name || ""}`}</p>
                  {client.owner_data.phone && <p className="text-gray-400 text-xs flex items-center gap-1"><Phone className="w-3 h-3" />{client.owner_data.phone}</p>}
                </div>
              ) : <p className="text-gray-500 text-sm">Няма избран клиент{mayPickClient && <Button variant="ghost" size="sm" onClick={() => setShowClientPicker(true)} className="text-yellow-400 ml-2">Избери клиент</Button>}</p>}
            </div>

            {/* Card: Прогрес */}
            <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-progress">
              <div className="flex items-center gap-2 mb-3"><Clock className="w-5 h-5 text-cyan-500" /><h3 className="font-semibold text-white">Прогрес</h3></div>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between"><span className="text-gray-400">Начало:</span><span className="text-white">{progress.start_date ? formatDate(progress.start_date) : "?"}</span></div>
                <div className="flex justify-between"><span className="text-gray-400">Край (план):</span><span className="text-white">{progress.end_date ? formatDate(progress.end_date) : "?"}</span></div>
                <div className="flex justify-between"><span className="text-gray-400">Прогнозни дни:</span><span className="text-white">{progress.planned_days || "—"}</span></div>
                <div className="flex justify-between"><span className="text-gray-400 text-xs">Изминало: {progress.elapsed_days} дни</span><span className="text-gray-400 text-xs">Оставащи: {progress.remaining_days} дни</span></div>
                <Progress value={progress.progress_percent || 0} className="h-2 mt-1" />
                <p className="text-center text-xs text-gray-400">{progress.progress_percent || 0}% време изминало</p>
              </div>
            </div>

            {/* Card: Баланс */}
            {seesFinance && ( /* SEC-02-A: cash balance — finance roles only */
            <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-balance">
              <div className="flex items-center gap-2 mb-3"><Scale className="w-5 h-5 text-green-500" /><h3 className="font-semibold text-white">Баланс (касов)</h3><span className="text-[8px] px-1 py-px rounded-full bg-amber-500/15 text-amber-300 ml-1">с ДДС</span></div>
              <div className="space-y-2 text-sm">
                <div className="flex justify-between"><span className="text-gray-400">Платено от клиент:</span><span className="text-green-400 font-mono">{formatCurrency(balance.income, "EUR")}</span></div>
                <div className="flex justify-between"><span className="text-gray-400">Разходи:</span><span className="text-red-400 font-mono">{formatCurrency(balance.expenses, "EUR")}</span></div>
                <div className="flex justify-between pt-2 border-t border-gray-700">
                  <span className="text-gray-400">Баланс:</span>
                  <span className={`font-bold ${balance.balance >= 0 ? "text-green-400" : "text-red-400"}`}>{formatCurrency(balance.balance, "EUR")}</span>
                </div>
              </div>
            </div>
            )}

            {/* Card: Финансов статус */}
            {seesFinance && <ProjectFinanceCard projectId={projectId} onNavigateFinance={() => handleTabChange("finance")} />}

            {/* Card: Екип (compact) */}
            <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-team-compact">
              <div className="flex items-center gap-2 mb-3"><Users className="w-5 h-5 text-cyan-500" /><h3 className="font-semibold text-white">Екип</h3></div>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mb-2">
                <div><p className="text-xl font-bold text-white">{team.on_site_today || team.count || 0}</p><p className="text-[9px] text-gray-400">На обекта днес</p></div>
                <div><p className="text-xl font-bold text-emerald-400">{team.reported_today || 0}</p><p className="text-[9px] text-gray-400">Отчетили днес</p></div>
                <div><p className="text-xl font-bold text-cyan-400">{team.approved_today || 0}</p><p className="text-[9px] text-gray-400">Одобрени днес</p></div>
                <div><p className="text-xl font-bold text-amber-400">{team.reported_hours || 0}<span className="text-sm">ч</span></p><p className="text-[9px] text-gray-400">Часове днес</p></div>
              </div>
              {team.count > 0 && <p className="text-[10px] text-gray-500">{team.count} в екипа общо</p>}
              {team.pending_approval > 0 && <p className="text-xs text-amber-400">{team.pending_approval} за одобрение</p>}
              <Button variant="ghost" size="sm" className="mt-2 text-xs" onClick={() => handleTabChange("team")}>Виж детайли →</Button>
            </div>

            {/* Card: Оферти (compact) */}
            <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-offers-compact">
              <div className="flex items-center gap-2 mb-3"><FileText className="w-5 h-5 text-amber-500" /><h3 className="font-semibold text-white">Оферти</h3></div>
              <div className="space-y-1 text-sm">
                <div className="flex justify-between"><span className="text-gray-400">Общо:</span><span className="text-white">{offers.approved_count}</span></div>
                {offers.accepted_count > 0 && (
                  <div className="flex justify-between"><span className="text-emerald-400">Одобрени:</span><span className="text-emerald-400 font-bold">{offers.accepted_count} ({offers.accepted_lines} позиции)</span></div>
                )}
                <div className="flex justify-between"><span className="text-gray-400">С ДДС:</span><span className="text-yellow-500 font-mono">{offers.total_inc_vat === undefined ? "—" : formatCurrency(offers.total_inc_vat, "EUR")}</span></div>
              </div>
              <Button variant="ghost" size="sm" className="mt-2 text-xs" onClick={() => handleTabChange("offers")}>Виж оферти →</Button>
            </div>
          </div>

          {/* Sub-projects section */}
          {/* Centralized View */}
          {seesFinance && (
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-centralized">
            <CentralizedProjectView projectId={projectId} />
          </div>
          )}
        </TabsContent>

        {/* ════ TAB: SMR ════ */}
        <TabsContent value="smr" className="space-y-4 mt-4">
          {/* SMR Entry Points — 3 clear options */}
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h3 className="text-sm font-semibold text-white">СМР — {project.name}</h3>
            <div className="flex gap-2 flex-wrap">
              <Button size="sm" variant="outline" className="text-xs gap-1" onClick={() => setShowAddSMR(!showAddSMR)} data-testid="add-smr-toggle" title="Ръчно добавяне на единична СМР">
                <Plus className="w-3 h-3" />{showAddSMR ? "Скрий" : "+ Нова СМР"}
              </Button>
              <Button size="sm" variant="outline" className="text-xs gap-1" onClick={() => setShowExcelImport(true)} data-testid="excel-import-btn" title="Качи Excel/CSV файл с много СМР наведнъж">
                <Upload className="w-3.5 h-3.5" />Импорт от Excel
              </Button>
              <Button size="sm" onClick={() => navigate(`/projects/${projectId}/novo-smr`)} className="bg-amber-500 hover:bg-amber-600 text-black text-xs gap-1" data-testid="new-extra-work-btn" title="AI анализ от свободен текст или документ">
                <Sparkles className="w-3 h-3" />AI разбивка
              </Button>
              {/* Е1 „График“ (Р170, FLOW-027): the Gantt of this project */}
              <Button size="sm" variant="outline" className="text-xs gap-1" onClick={() => navigate(`/projects/${projectId}/schedule`)} data-testid="link-schedule" title="Линеен график (Гант) от приетата оферта">
                <CalendarDays className="w-3.5 h-3.5" />График
              </Button>
            </div>
          </div>

          {/* Inline Add SMR Form */}
          {showAddSMR && (
            <InlineAddSMR projectId={projectId} onDone={() => { setShowAddSMR(false); fetchDashboard(); }} />
          )}

          {/* Import SMR */}
          {showImportSMR && (
            <InlineImportSMR projectId={projectId} onDone={() => { setShowImportSMR(false); fetchDashboard(); }} />
          )}

          <ExcelImportV2Modal
            open={showExcelImport}
            onOpenChange={setShowExcelImport}
            projectId={projectId}
            onImported={() => { setShowExcelImport(false); fetchDashboard(); toast.success("КСС импортиран успешно"); }}
          />

          {seesBudget && <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><CentralizedActivitiesTable projectId={projectId} /></div>}
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><SMRGroupsPanel projectId={projectId} /></div>
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><SMRLocationMap projectId={projectId} /></div>
          {/* Aggregated SMR with to-offer flow */}
          <AggregatedSMRPanel projectId={projectId} />

          <ExtraWorksDraftPanel projectId={projectId} refreshKey={extraWorkRefresh} />
          {/* RC90 WP-12 (FLOW-007): „Промени по обекта“ with „Кой плаща“ */}
          <ProjectChangesPanel projectId={projectId} role={user?.role} refreshKey={extraWorkRefresh} />
          {/* RC90 WP-12 (Etap A): the SMR view per line (mode, labour, progress) — R20-2 finance read */}
          {seesFinance && <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="project-smr-view"><ProjectSMRTab projectId={projectId} /></div>}
        </TabsContent>

        {/* ════ TAB: LOCATIONS ════ */}
        {/* TAB: Оферти */}
        <TabsContent value="offers" className="space-y-4 mt-4">
          <ProjectOffersTab projectId={projectId} projectName={project.name} />
        </TabsContent>

        <TabsContent value="locations" className="space-y-4 mt-4">
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><LocationTreePanel projectId={projectId} /></div>
        </TabsContent>

        {/* ════ TAB: FINANCE ════ */}
        <TabsContent value="finance" className="space-y-4 mt-4">
          {/* Financial Results: Cash / Operating / Fully Loaded */}
          {seesFinance && (
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4">
            <FinancialResultsCard projectId={projectId} />
          </div>
          )}

          {seesFinance && <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><ProjectPnLDashboard projectId={projectId} /></div>}

          {/* Expected vs Actual — the R20 budget view (SiteManager too, own projects) */}
          {seesBudget && <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><ExpectedActualPanel projectId={projectId} /></div>}

          {/* Material Waste */}
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><MaterialWastePanel projectId={projectId} /></div>

          {/* Subcontractor Performance */}
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4"><SubcontractorPerformancePanel projectId={projectId} /></div>

          {/* Invoices with expandable payment history */}
          {seesFinance && ( /* SEC-02-A: invoices — finance roles only */
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="card-invoices">
            <div className="flex items-center justify-between mb-4">
              <div className="flex items-center gap-2"><Receipt className="w-5 h-5 text-pink-500" /><h3 className="font-semibold text-white">Фактури ({invoices.count})</h3></div>
              <Button size="sm" onClick={() => navigate(`/finance/invoices/new?project_id=${projectId}`)} className="bg-yellow-500 hover:bg-yellow-600 text-black"><Plus className="w-4 h-4 mr-1" />Нова фактура</Button>
            </div>
            {invoices.invoices.length > 0 ? (
              <>
                <InvoiceListWithPayments invoices={invoices.invoices} navigate={navigate} />
                {/* Summary totals */}
                <div className="mt-4 pt-4 border-t border-gray-700 space-y-2" data-testid="invoices-summary">
                  <div className="grid grid-cols-5 gap-3 text-sm">
                    <div className="text-center"><p className="text-gray-400 text-xs">Без ДДС</p><p className="text-white font-bold font-mono">{formatCurrency(invoices.totals.subtotal, "EUR")}</p></div>
                    <div className="text-center"><p className="text-gray-400 text-xs">ДДС</p><p className="text-white font-bold font-mono">{formatCurrency(invoices.totals.vat, "EUR")}</p></div>
                    <div className="text-center"><p className="text-gray-400 text-xs">С ДДС</p><p className="text-white font-bold font-mono">{formatCurrency(invoices.totals.total, "EUR")}</p></div>
                    <div className="text-center"><p className="text-gray-400 text-xs">Платено</p><p className="text-green-400 font-bold font-mono">{formatCurrency(invoices.totals.paid, "EUR")}</p></div>
                    <div className="text-center"><p className="text-gray-400 text-xs">Чакащо</p><p className="text-amber-400 font-bold font-mono">{formatCurrency(invoices.totals.unpaid, "EUR")}</p></div>
                  </div>
                </div>
              </>
            ) : <p className="text-gray-500 text-sm">Няма издадени фактури</p>}
          </div>
          )}

          <ProjectMaterialLedger projectId={projectId} />

          {/* Extra Offers */}
          {offers.extra_offers?.length > 0 && (
            <div className="bg-gray-800/50 border border-amber-500/20 rounded-lg p-4">
              <div className="flex items-center gap-2 mb-4"><FileText className="w-5 h-5 text-amber-500" /><h3 className="font-semibold text-white">Допълнителни оферти</h3><Badge variant="outline" className="text-[10px] bg-amber-500/15 text-amber-400">{offers.extra_offers.length}</Badge></div>
              <div className="space-y-2">
                {offers.extra_offers.map(eo => (
                  <div key={eo.id} className="flex items-center justify-between p-3 rounded-lg bg-muted/15 hover:bg-muted/25 cursor-pointer border border-gray-700/50 hover:border-amber-500/30 transition-colors" onClick={() => navigate(`/offers/${eo.id}`)}>
                    <div className="min-w-0 flex-1"><span className="font-mono text-sm text-amber-400">{eo.offer_no}</span><p className="text-sm text-gray-300 truncate">{eo.title}</p></div>
                    <div className="text-right ml-4"><p className="font-mono text-sm font-bold text-white">{eo.total === undefined ? "—" : formatCurrency(eo.total, eo.currency || "EUR")}</p></div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </TabsContent>

        {/* ════ TAB: INFO ════ */}
        <TabsContent value="info" className="space-y-4 mt-4">
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4">
            <ProjectInfoPanel projectId={projectId} project={project} onUpdated={(p) => setDashboard(prev => ({ ...prev, project: p }))} />
          </div>
        </TabsContent>

        {/* ════ TAB: TEAM ════ */}
        <TabsContent value="team" className="space-y-4 mt-4">
          {/* Quick links: Присъствие + Отчети + Одобрение */}
          <div className="flex items-center gap-2 flex-wrap">
            <Button size="sm" variant="outline" className="text-xs gap-1" onClick={() => navigate(`/site-attendance?project=${projectId}&returnTo=/projects/${projectId}&returnTab=team&projectName=${encodeURIComponent(project.name)}`)} data-testid="team-attendance-btn">
              <ClipboardList className="w-3 h-3" />Присъствие
            </Button>
            <Button size="sm" variant="outline" className="text-xs gap-1" onClick={() => navigate(`/daily-logs?project=${projectId}&returnTo=/projects/${projectId}&returnTab=team&projectName=${encodeURIComponent(project.name)}`)} data-testid="team-reports-btn">
              <FileText className="w-3 h-3" />Отчети
            </Button>
            <Button size="sm" variant="outline" className="text-xs gap-1 text-amber-400 border-amber-500/30" onClick={() => navigate(`/reports?project=${projectId}&returnTo=/projects/${projectId}&returnTab=team&projectName=${encodeURIComponent(project.name)}`)} data-testid="team-approval-btn">
              <Shield className="w-3 h-3" />Одобрение
              {pendingReports.length > 0 && <Badge variant="outline" className="text-[9px] bg-amber-500/20 text-amber-400 ml-1">{pendingReports.length}</Badge>}
            </Button>
          </div>

          {/* Pending Approval (moved here from overview for team context) */}
          {pendingReports.length > 0 && (
            <div className="bg-amber-500/5 border border-amber-500/30 rounded-lg p-4" data-testid="team-pending-approval">
              <div className="flex items-center gap-2 mb-3">
                <AlertTriangle className="w-4 h-4 text-amber-400" />
                <h3 className="text-sm font-semibold text-amber-400">{pendingReports.length} отчета за одобрение</h3>
                {bulk.count > 0 && (
                  <div className="ml-auto flex items-center gap-2">
                    <span className="text-xs text-muted-foreground">Маркирани: {bulk.count}</span>
                    <Button size="sm" className="h-7 text-[10px] bg-emerald-600 hover:bg-emerald-700" disabled={bulkLoading} onClick={async () => {
                      setBulkLoading(true);
                      try {
                        const res = await API.post("/daily-reports/bulk-approve", { report_ids: [...bulk.selectedIds] });
                        const d = res.data;
                        if (d.succeeded?.length) toast.success(`${d.succeeded.length} одобрени`);
                        if (d.blocked_for_override?.length) {
                          setOverrideBlocked(d.blocked_for_override);
                          setOverrideOpen(true);
                        }
                        if (d.failed?.length) toast.error(`${d.failed.length} неуспешни`);
                        if (!d.blocked_for_override?.length) bulk.clear();
                        fetchDashboard();
                      } catch (err) { toast.error(err.response?.data?.detail || "Грешка"); }
                      finally { setBulkLoading(false); }
                    }}>Одобри ({bulk.count})</Button>
                    <Button size="sm" variant="outline" className="h-7 text-[10px] text-red-400 border-red-500/30" disabled={bulkLoading} onClick={async () => {
                      const reason = window.prompt("Причина за отхвърляне:");
                      if (!reason) return;
                      setBulkLoading(true);
                      try {
                        const res = await API.post("/daily-reports/bulk-reject", { report_ids: [...bulk.selectedIds], reason });
                        toast.success(`${res.data.succeeded?.length || 0} отхвърлени`);
                        bulk.clear();
                        fetchDashboard();
                      } catch (err) { toast.error(err.response?.data?.detail || "Грешка"); }
                      finally { setBulkLoading(false); }
                    }}>Отхвърли ({bulk.count})</Button>
                    <Button size="sm" variant="ghost" className="h-7 text-[10px]" onClick={bulk.clear}>Изчисти</Button>
                  </div>
                )}
              </div>
              <div className="space-y-2">
                {/* Header checkbox */}
                <label className="flex items-center gap-2 text-[10px] text-muted-foreground cursor-pointer px-3">
                  <input type="checkbox" checked={bulk.count === pendingReports.length && pendingReports.length > 0} onChange={() => bulk.toggleAll(pendingReports.map(r => r.id))} className="rounded" />
                  Избери всички
                </label>
                {pendingReports.slice(0, 20).map(r => (
                  <div key={r.id} className={`flex items-center justify-between bg-card/50 rounded-lg px-3 py-2 border ${bulk.isSelected(r.id) ? "border-primary/50 bg-primary/5" : "border-border/50"}`}>
                    <div className="flex items-center gap-3 min-w-0">
                      <input type="checkbox" checked={bulk.isSelected(r.id)} onChange={() => bulk.toggleId(r.id)} className="rounded" />
                      <div className="w-7 h-7 rounded-full bg-primary/20 flex items-center justify-center text-[9px] font-bold text-primary">{(r.worker_name||"?").split(" ").map(n=>n[0]).join("").slice(0,2)}</div>
                      <div className="min-w-0">
                        <p className="text-xs font-medium">{r.worker_name}</p>
                        <p className="text-[9px] text-muted-foreground">{r.date} | {r.smr_type || "—"} | {r.hours}ч</p>
                      </div>
                    </div>
                    <div className="flex gap-1">
                      <Button variant="outline" size="sm" className="h-7 px-2 text-[10px] text-emerald-400 border-emerald-500/30 hover:bg-emerald-500/10" onClick={() => handleApproveReport(r.id)}>✓</Button>
                      <Button variant="outline" size="sm" className="h-7 px-2 text-[10px] text-red-400 border-red-500/30 hover:bg-red-500/10" onClick={() => handleRejectReport(r.id)}>✗</Button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {seesFinance && (
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4">
            <ProjectPersonnelPanel projectId={projectId} />
          </div>
          )}
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4">
            <SiteWorkersPanel projectId={projectId} />
          </div>
          <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4">
            <PersonnelUnified projectId={projectId} team={team} />
          </div>

          <OvertimeOverrideModal
            open={overrideOpen}
            onOpenChange={setOverrideOpen}
            blocked={overrideBlocked}
            onSubmit={async (overrides) => {
              const ids = Object.keys(overrides);
              const res = await API.post("/daily-reports/bulk-approve", { report_ids: ids, overrides });
              const d = res.data;
              if (d.succeeded?.length) toast.success(`${d.succeeded.length} одобрени с override`);
              if (d.failed?.length) toast.error(`${d.failed.length} неуспешни`);
              setOverrideOpen(false); setOverrideBlocked([]); bulk.clear(); fetchDashboard();
            }}
          />
        </TabsContent>

        {/* ════ TAB: ASSETS (активи на обекта) ════ */}
        <TabsContent value="assets" className="space-y-4 mt-4">
          <ProjectAssetsTab projectId={projectId} />
        </TabsContent>

        {/* === RC90 WP-13 PANELS BEGIN === */}
        {/* === RC90 WP-13 PANELS END === */}

        {/* === RC90 WP-15 PANELS BEGIN === */}
        {TIMELINE_ROLES.includes(user?.role) && (
          <TabsContent value="history" className="mt-4 space-y-4">
            <ProjectTimeline projectId={projectId} />
          </TabsContent>
        )}
        {/* === RC90 WP-15 PANELS END === */}
      </Tabs>

      {/* Modals (always rendered) */}
      <Dialog open={showClientModal} onOpenChange={setShowClientModal}>
        <DialogContent className="bg-gray-900 border-gray-700 text-white max-w-md">
          <DialogHeader><DialogTitle>Данни за клиента</DialogTitle></DialogHeader>
          {client.owner_data && (
            <div className="space-y-3 text-sm">
              <div className="flex items-center gap-2 pb-2 border-b border-gray-700">
                {client.owner_data.type === "company" ? <Building2 className="w-5 h-5 text-blue-500" /> : <User className="w-5 h-5 text-green-500" />}
                <Badge>{client.owner_data.type === "company" ? "Фирма" : "Частно лице"}</Badge>
              </div>
              {client.owner_data.type === "company" ? (
                <>
                  <div><span className="text-gray-400">Име:</span> <span className="text-white">{client.owner_data.name}</span></div>
                  <div><span className="text-gray-400">ЕИК:</span> <span className="text-white font-mono">{client.owner_data.eik}</span></div>
                  {client.owner_data.vat_number && <div><span className="text-gray-400">ДДС:</span> <span className="text-white font-mono">{client.owner_data.vat_number}</span></div>}
                  {client.owner_data.mol && <div><span className="text-gray-400">МОЛ:</span> <span className="text-white">{client.owner_data.mol}</span></div>}
                  {client.owner_data.address && <div><span className="text-gray-400">Адрес:</span> <span className="text-white">{client.owner_data.address}</span></div>}
                </>
              ) : (
                <div><span className="text-gray-400">Име:</span> <span className="text-white">{client.owner_data.first_name} {client.owner_data.last_name}</span></div>
              )}
              {client.owner_data.phone && <div><span className="text-gray-400">Телефон:</span> <span className="text-white">{client.owner_data.phone}</span></div>}
              {client.owner_data.email && <div><span className="text-gray-400">Имейл:</span> <span className="text-white">{client.owner_data.email}</span></div>}
            </div>
          )}
        </DialogContent>
      </Dialog>
      <ClientPickerModal projectId={projectId} open={showClientPicker} onOpenChange={setShowClientPicker} onClientSelected={fetchDashboard} />
      <ExtraWorkModal projectId={projectId} open={showExtraWork} onOpenChange={setShowExtraWork} onCreated={() => setExtraWorkRefresh(prev => prev + 1)} />

      {/* ── Dialog: Wrap in Group (преобразуване в шапка БЕЗ миграция) ── */}
      <Dialog open={showWrapDialog} onOpenChange={setShowWrapDialog}>
        <DialogContent className="bg-gray-900 border-gray-700 text-white max-w-md">
          <DialogHeader><DialogTitle>Преобразуване в шапка с под-обекти</DialogTitle></DialogHeader>
          <div className="space-y-3 text-sm">
            <div className="rounded-lg bg-gray-800/50 border border-gray-700/50 p-3 text-xs text-gray-400">
              Този обект ще получи <strong className="text-violet-300">шапка</strong>, която обединява статистиките му с други под-обекти.
              <br/><br/>
              <strong className="text-emerald-400">Никакви данни не се местят</strong> — обектът остава точно както е, но получава родителска шапка.
            </div>

            <div>
              <label className="text-xs text-gray-400">Име на шапката</label>
              <Input
                value={wrapGroupName}
                onChange={e => setWrapGroupName(e.target.value)}
                placeholder={project.name}
                className="bg-gray-800 border-gray-700 text-white"
                data-testid="wrap-group-name"
              />
              <p className="text-[10px] text-gray-500 mt-1">По подразбиране = името на обекта</p>
            </div>

            <div>
              <label className="text-xs text-gray-400">Име на новия под-обект <span className="text-red-400">*</span></label>
              <Input
                value={wrapSubName}
                onChange={e => setWrapSubName(e.target.value)}
                placeholder="Напр. Топлоизолация"
                className="bg-gray-800 border-gray-700 text-white"
                data-testid="wrap-sub-name"
              />
            </div>

            <div className="rounded-lg bg-violet-500/5 border border-violet-500/20 p-3 text-xs space-y-1">
              <p className="font-semibold text-violet-300 mb-1">След преобразуване:</p>
              <p className="text-gray-300">📁 <strong>{wrapGroupName.trim() || project.name}</strong> (шапка — нова, празна обвивка)</p>
              <p className="text-gray-400 pl-4">└─ {project.name} (същия обект, всички данни остават тук)</p>
              <p className="text-gray-400 pl-4">└─ {wrapSubName.trim() || "[ново име]"} (нов празен под-обект)</p>
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" size="sm" onClick={() => setShowWrapDialog(false)} disabled={wrapping}>Откажи</Button>
              <Button
                size="sm"
                onClick={handleWrapInGroup}
                disabled={wrapping || !wrapSubName.trim()}
                className="bg-violet-600 hover:bg-violet-700"
                data-testid="wrap-confirm-btn"
              >
                {wrapping ? <><Loader2 className="w-3 h-3 mr-1 animate-spin" /> Създаване...</> : "Преобразувай"}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* ── Dialog: Add Sub-Project (към съществуваща шапка) ── */}
      <Dialog open={showAddSubDialog} onOpenChange={setShowAddSubDialog}>
        <DialogContent className="bg-gray-900 border-gray-700 text-white max-w-sm">
          <DialogHeader><DialogTitle>Нов под-обект</DialogTitle></DialogHeader>
          <div className="space-y-3 text-sm">
            <div className="text-xs text-gray-400">
              Под шапка: <strong className="text-violet-300">{project.name}</strong>
            </div>
            <div>
              <label className="text-xs text-gray-400">Име на под-обекта <span className="text-red-400">*</span></label>
              <Input
                value={addSubName}
                onChange={e => setAddSubName(e.target.value)}
                placeholder="Напр. ВиК"
                className="bg-gray-800 border-gray-700 text-white"
                data-testid="add-sub-name"
              />
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="outline" size="sm" onClick={() => setShowAddSubDialog(false)} disabled={addingSub}>Откажи</Button>
              <Button
                size="sm"
                onClick={handleAddSubproject}
                disabled={addingSub || !addSubName.trim()}
                className="bg-violet-600 hover:bg-violet-700"
                data-testid="add-sub-confirm-btn"
              >
                {addingSub ? <><Loader2 className="w-3 h-3 mr-1 animate-spin" /> Добавяне...</> : "Добави"}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}


// ── Payment method translation ──
const PAYMENT_METHODS = {
  BankTransfer: "Банков превод",
  Cash: "В брой",
  Card: "Карта",
  Check: "Чек",
  Other: "Друго",
};

// ── Invoice status labels ──
const INV_STATUS = {
  Draft: { label: "Чернова", cls: "bg-gray-500/20 text-gray-400 border-gray-500/30" },
  Sent: { label: "Изпратена", cls: "bg-blue-500/20 text-blue-400 border-blue-500/30" },
  Paid: { label: "Платена", cls: "bg-emerald-500/20 text-emerald-400 border-emerald-500/30" },
  PartiallyPaid: { label: "Частично платена", cls: "bg-amber-500/20 text-amber-400 border-amber-500/30" },
  Overdue: { label: "Просрочена", cls: "bg-red-500/20 text-red-400 border-red-500/30" },
  Cancelled: { label: "Анулирана", cls: "bg-red-500/20 text-red-400 border-red-500/30" },
};

function InvoiceListWithPayments({ invoices, navigate }) {
  const [expanded, setExpanded] = useState({});
  const toggle = (id) => setExpanded(prev => ({ ...prev, [id]: !prev[id] }));

  return (
    <div className="space-y-2" data-testid="invoice-list-payments">
      {invoices.map(inv => {
        const isOpen = expanded[inv.id];
        const st = INV_STATUS[inv.status] || { label: inv.status, cls: "" };
        const hasPayments = inv.payments && inv.payments.length > 0;
        return (
          <div key={inv.id} className="rounded-lg border border-gray-700 overflow-hidden" data-testid={`invoice-row-${inv.id}`}>
            {/* Invoice header row */}
            <div className="flex items-center gap-2 px-4 py-3 bg-gray-800/60 hover:bg-gray-700/50 transition-colors">
              <button onClick={() => toggle(inv.id)} className="flex-shrink-0 text-gray-400 hover:text-white p-0.5" data-testid={`invoice-toggle-${inv.id}`}>
                {isOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
              </button>
              <div className="flex-1 min-w-0 cursor-pointer" onClick={() => navigate(`/finance/invoices/${inv.id}`)}>
                <div className="flex items-center gap-3 flex-wrap">
                  <span className="font-mono text-sm font-bold text-yellow-400">{inv.invoice_no || "—"}</span>
                  <span className="text-sm text-white truncate">{inv.client_name || "—"}</span>
                  <Badge variant="outline" className={`text-[10px] ${st.cls}`}>{st.label}</Badge>
                </div>
                <div className="flex items-center gap-4 mt-1 text-[11px] text-gray-400">
                  <span>Без ДДС: <span className="font-mono text-gray-300">{formatCurrency(inv.subtotal, inv.currency)}</span></span>
                  <span>ДДС: <span className="font-mono text-gray-300">{formatCurrency(inv.vat_amount, inv.currency)}</span></span>
                  <span>С ДДС: <span className="font-mono text-white font-medium">{formatCurrency(inv.total, inv.currency)}</span></span>
                </div>
              </div>
              <div className="text-right flex-shrink-0">
                <div className="flex items-center gap-3 text-xs">
                  <span className="text-green-400 font-mono">Платено: {formatCurrency(inv.paid_amount, inv.currency)}</span>
                  {inv.remaining_amount > 0 && <span className="text-amber-400 font-mono">Чака: {formatCurrency(inv.remaining_amount, inv.currency)}</span>}
                </div>
                <div className="text-[10px] text-gray-500 mt-0.5">
                  {inv.issue_date && <span>{formatDate(inv.issue_date)}</span>}
                  {inv.due_date && <span className="ml-2">Падеж: {formatDate(inv.due_date)}</span>}
                </div>
              </div>
            </div>

            {/* Expanded payment history */}
            {isOpen && (
              <div className="border-t border-gray-700/50 bg-gray-900/40 px-4 py-3" data-testid={`invoice-payments-${inv.id}`}>
                {hasPayments ? (
                  <div className="space-y-1.5">
                    <p className="text-[10px] text-gray-500 uppercase tracking-wider font-semibold mb-2">История на плащанията</p>
                    {inv.payments.map((p, i) => (
                      <div key={p.id || i} className="flex items-center justify-between py-1.5 px-3 rounded-md bg-gray-800/50 text-xs" data-testid={`payment-row-${p.id || i}`}>
                        <div className="flex items-center gap-3">
                          <CreditCard className="w-3.5 h-3.5 text-emerald-400 flex-shrink-0" />
                          <span className="text-gray-300">{p.date ? formatDate(p.date) : "—"}</span>
                          <span className="font-mono font-bold text-emerald-400">{formatCurrency(p.amount, inv.currency)}</span>
                        </div>
                        <div className="flex items-center gap-3 text-gray-400">
                          <span>{PAYMENT_METHODS[p.method] || p.method || "—"}</span>
                          {p.reference && <span className="font-mono text-[10px] text-gray-500">{p.reference}</span>}
                          {p.note && <span className="text-[10px] text-gray-500 truncate max-w-[150px]">{p.note}</span>}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-gray-500 italic">Няма регистрирани плащания</p>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

// ── PersonnelUnified Component ──────────────────────────────────
function PersonnelUnified({ projectId, team }) {
  const [tab, setTab] = useState("today");
  const [allPersonnel, setAllPersonnel] = useState([]);
  const navigate = useNavigate();

  useEffect(() => {
    const fetchAll = async () => {
      try {
        const res = await API.get(`/daily-reports/project-day-status/${projectId}`);
        const fromReports = res.data.employees || [];
        const reportIds = new Set(fromReports.map(e => e.employee_id));
        const combined = [...fromReports];
        for (const m of (team.members || [])) {
          if (m.user_id && !reportIds.has(m.user_id)) {
            combined.push({ employee_id: m.user_id, first_name: m.name?.split(" ")[0] || "", last_name: m.name?.split(" ").slice(1).join(" ") || "", avatar_url: null, has_report: false, role: m.role_in_project });
          }
        }
        setAllPersonnel(combined);
      } catch { setAllPersonnel(team.members?.map(m => ({ employee_id: m.user_id, first_name: m.name || "", last_name: "", has_report: false, role: m.role_in_project })) || []); }
    };
    fetchAll();
  }, [projectId, team]);

  const count = allPersonnel.length || team.count || 0;

  return (
    <div>
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2"><Users className="w-5 h-5 text-cyan-500" /><h3 className="font-semibold text-white">Персонал</h3></div>
        <div className="flex rounded-lg border border-gray-600 overflow-hidden">
          <button onClick={() => setTab("all")} className={`px-3 py-1 text-xs ${tab === "all" ? "bg-primary text-primary-foreground" : "bg-gray-800 text-gray-400"}`}>Всички ({count})</button>
          <button onClick={() => setTab("today")} className={`px-3 py-1 text-xs border-l border-gray-600 ${tab === "today" ? "bg-primary text-primary-foreground" : "bg-gray-800 text-gray-400"}`}>Днес</button>
          <button onClick={() => setTab("report")} className={`px-3 py-1 text-xs border-l border-gray-600 ${tab === "report" ? "bg-amber-500 text-black" : "bg-gray-800 text-gray-400"}`}>Дневен отчет</button>
        </div>
      </div>
      {tab === "all" && (
        <div className="space-y-1">
          {allPersonnel.length > 0 ? allPersonnel.map((p, i) => {
            const name = `${p.first_name || ""} ${p.last_name || ""}`.trim();
            const initials = `${(p.first_name || "?")[0]}${(p.last_name || "")[0] || ""}`;
            return (
              <div key={i} className="flex items-center justify-between p-2 rounded bg-muted/10 text-sm cursor-pointer hover:bg-muted/20" onClick={() => navigate(`/employees/${p.employee_id}`)}>
                <div className="flex items-center gap-2">
                  {p.avatar_url ? <img src={`${process.env.REACT_APP_BACKEND_URL}${p.avatar_url}`} className="w-7 h-7 rounded-full object-cover" alt="" onError={e => e.target.style.display = "none"} /> : <div className="w-7 h-7 rounded-full bg-primary/20 flex items-center justify-center text-[10px] font-bold text-primary">{initials}</div>}
                  <span className="text-white">{name || "—"}</span>
                </div>
                <div className="flex items-center gap-2">
                  {p.has_report && <Badge variant="outline" className="text-[9px] bg-emerald-500/15 text-emerald-400">Отчет</Badge>}
                  {p.role && <Badge variant="outline" className="text-[10px]">{p.role}</Badge>}
                </div>
              </div>
            );
          }) : <p className="text-gray-500 text-sm">Няма персонал по обекта</p>}
        </div>
      )}
      {tab === "today" && <ProjectPersonnelCard projectId={projectId} />}
      {tab === "report" && <ObjectDailyReportTab projectId={projectId} />}
    </div>
  );
}


function AggRow({ label, own, children, total, suffix = "", color = "" }) {
  return (
    <tr className="border-b border-gray-800/50">
      <td className="py-1.5 pr-4 text-gray-400">{label}</td>
      <td className="text-right py-1.5 px-2 font-mono text-gray-300">{own || 0}{suffix}</td>
      <td className="text-right py-1.5 px-2 font-mono text-gray-400">{children || 0}{suffix}</td>
      <td className={`text-right py-1.5 px-2 font-mono font-bold ${color || "text-white"}`}>{total || 0}{suffix}</td>
    </tr>
  );
}


function SubProjectsSummaryView({ sub_projects, aggregate, navigate }) {
  const agg = aggregate;
  const childrenData = agg?.children || [];
  const fmt = (n) => n == null ? "—" : typeof n === "number" ? n.toLocaleString("bg-BG", { maximumFractionDigits: 0 }) : n;

  return (
    <div className="space-y-3" data-testid="sub-projects-summary">
      {/* Per-child summary cards */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2">
        {sub_projects.map(sp => {
          const letter = sp.code?.split("-").pop() || "";
          const cd = childrenData.find(c => c.id === sp.id);
          return (
            <button key={sp.id} onClick={() => navigate(`/projects/${sp.id}`)} className="text-left p-3 rounded-lg bg-gray-900/60 border border-gray-700/50 hover:border-violet-500/30 transition-colors" data-testid={`sub-summary-${sp.id}`}>
              <div className="flex items-center gap-2 mb-2">
                <div className="w-7 h-7 rounded-md bg-violet-500/20 flex items-center justify-center text-violet-300 font-bold text-xs">{letter}</div>
                <div className="flex-1 min-w-0">
                  <p className="text-xs font-medium text-white truncate">{sp.name}</p>
                  <p className="text-[9px] text-gray-500 font-mono">{sp.code}</p>
                </div>
                <Badge className={`text-[8px] ${STATUS_COLORS[sp.status] || ""}`}>{sp.status}</Badge>
              </div>
              {cd && (
                <div className="grid grid-cols-3 gap-1 text-[10px]">
                  <div><span className="text-gray-500">Часове: </span><span className="text-white font-mono">{cd.work?.hours || cd.team?.count || 0}</span></div>
                  <div><span className="text-gray-500">Приход (получено): </span><span className="text-emerald-400 font-mono">{fmt(cd.invoices?.received_net || 0)}</span></div>
                  <div><span className="text-gray-500">Труд: </span><span className="text-red-400 font-mono">{fmt(cd.paid_labor?.gross_labor || 0)}</span></div>
                </div>
              )}
            </button>
          );
        })}
      </div>

      {/* Aggregate table */}
      {agg && (
        <div className="overflow-x-auto rounded-lg border border-gray-700/50 p-3" data-testid="parent-aggregate">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-gray-400 border-b border-gray-700">
                <th className="text-left py-1.5 pr-4"></th>
                {childrenData.map(c => {
                  const letter = c.code?.split("-").pop() || "";
                  return <th key={c.id} className="text-right py-1.5 px-2 text-violet-300 font-mono text-[10px]">{letter}</th>;
                })}
                <th className="text-right py-1.5 px-2 text-primary font-bold">Общо</th>
              </tr>
            </thead>
            <tbody>
              <AggRowMulti label="Хора" childrenData={childrenData} field={c => c?.team?.count} total={agg.team?.total?.count} />
              <AggRowMulti label="Часове днес" childrenData={childrenData} field={c => c?.team?.hours} total={agg.team?.total?.hours} suffix="ч" />
              <AggRowMulti label="Фактури" childrenData={childrenData} field={c => c?.invoices?.count} total={agg.invoices?.total?.count} />
              <AggRowMulti label="Фактурирано" childrenData={childrenData} field={c => c?.invoices?.invoiced} total={agg.invoices?.total?.invoiced} suffix=" €" color="text-primary" />
              <AggRowMulti label="Получено (с ДДС)" childrenData={childrenData} field={c => c?.invoices?.paid} total={agg.invoices?.total?.paid} suffix=" €" color="text-emerald-400" />
              <AggRowMulti label="Фактурирано, чака плащане" childrenData={childrenData} field={c => c?.invoices?.unpaid} total={agg.invoices?.total?.unpaid} suffix=" €" color="text-amber-400" />
              {/* FIX-PNL-02 (Р86 / Р89): приход = only the payments received, без ДДС */}
              <AggRowMulti label="Приход (получено, без ДДС)" childrenData={childrenData} field={c => c?.invoices?.received_net} total={agg.pnl?.revenue} suffix=" €" color="text-emerald-400" />
              {(agg.invoices?.total?.overdue || 0) > 0 && (
                <AggRowMulti label="Просрочено" childrenData={childrenData} field={c => c?.invoices?.overdue} total={agg.invoices?.total?.overdue} suffix=" €" color="text-red-400" />
              )}
              <AggRowMulti label="Оферти" childrenData={childrenData} field={c => c?.offers?.count} total={agg.offers?.total?.count} />
              <AggRowMulti label="Отчети" childrenData={childrenData} field={c => c?.reports?.count} total={agg.reports?.total?.count} />
              <AggRowMulti label="Общо часове" childrenData={childrenData} field={c => c?.reports?.hours} total={agg.reports?.total?.hours} suffix="ч" />
              <AggRowMulti label="Труд (одобрен)" childrenData={childrenData} field={c => c?.work?.labor_cost} total={agg.work?.total?.labor_cost} suffix=" €" color="text-blue-400" />
              <AggRowMulti label="Материали" childrenData={childrenData} field={c => c?.materials?.ex_vat} total={agg.materials?.total?.ex_vat} suffix=" €" color="text-cyan-400" />
              <AggRowMulti label="Платен труд" childrenData={childrenData} field={c => c?.paid_labor?.gross_labor} total={agg.paid_labor?.total?.gross_labor} suffix=" €" color="text-orange-400" />
            </tbody>
          </table>
        </div>
      )}

      {/* Revenue vs Expenses comparison chart */}
      {childrenData.length > 1 && (
        <div className="rounded-lg border border-gray-700/50 p-3" data-testid="sub-chart">
          <p className="text-[10px] text-gray-400 mb-2 font-semibold">Приходи / Разходи по под-обекти</p>
          <div className="h-48">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={childrenData.map(c => ({
                name: c.code?.split("-").pop() || c.name,
                "Приход (получено)": c.invoices?.received_net || 0,   // FIX-PNL-02 (Р89)
                Разходи: (c.paid_labor?.gross_labor || 0) + (c.materials?.ex_vat || 0),
              }))} barGap={2}>
                <XAxis dataKey="name" tick={{ fontSize: 11, fill: "#888" }} axisLine={false} tickLine={false} />
                <YAxis tick={{ fontSize: 10, fill: "#666" }} axisLine={false} tickLine={false} />
                <Tooltip contentStyle={{ background: "#1a1a2e", border: "1px solid #333", borderRadius: 8, fontSize: 11 }} />
                <Bar dataKey="Приход (получено)" fill="#10b981" radius={[4, 4, 0, 0]} />
                <Bar dataKey="Разходи" fill="#ef4444" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}
    </div>
  );
}

function AggRowMulti({ label, childrenData, field, total, suffix = "", color = "" }) {
  const fmt = (n) => n == null || n === 0 ? "0" : typeof n === "number" ? n.toLocaleString("bg-BG", { maximumFractionDigits: 1 }) : n;

  return (
    <tr className="border-b border-gray-800/50">
      <td className="py-1.5 pr-4 text-gray-400">{label}</td>
      {childrenData.map(c => (
        <td key={c.id} className="text-right py-1.5 px-2 font-mono text-gray-300">{fmt(field(c))}{suffix}</td>
      ))}
      <td className={`text-right py-1.5 px-2 font-mono font-bold ${color || "text-white"}`}>{fmt(total)}{suffix}</td>
    </tr>
  );
}



function InlineAddSMR({ projectId, onDone }) {
  const [title, setTitle] = useState("");
  const [qty, setQty] = useState("1");
  const [unit, setUnit] = useState("m2");
  const [location, setLocation] = useState("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [rows, setRows] = useState([]);

  const UNITS = [
    { v: "m2", l: "м²" }, { v: "m", l: "м" }, { v: "pcs", l: "бр" },
    { v: "hours", l: "часа" }, { v: "lot", l: "к-т" }, { v: "kg", l: "кг" },
  ];

  const addRow = () => {
    if (!title.trim()) return;
    setRows(prev => [...prev, { title: title.trim(), qty: parseFloat(qty) || 1, unit, location, note, isExtra }]);
    setTitle(""); setQty("1"); setNote("");
  };

  const handleSave = async () => {
    const toSave = rows.length > 0 ? rows : (title.trim() ? [{ title: title.trim(), qty: parseFloat(qty) || 1, unit, location, note, isExtra }] : []);
    if (toSave.length === 0) return;
    setSaving(true);
    try {
      for (const r of toSave) {
        await API.post("/extra-works", {
          project_id: projectId,
          title: r.title,
          qty: r.qty,
          unit: r.unit,
          location_room: r.location,
          notes: r.note,
        });
      }
      toast.success(`${toSave.length} СМР добавени`);
      onDone();
    } catch (err) { toast.error(err.response?.data?.detail || "Грешка"); }
    finally { setSaving(false); }
  };

  return (
    <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4 space-y-3" data-testid="inline-add-smr">
      <p className="text-xs font-semibold text-gray-400">Бързо добавяне на СМР</p>
      <div className="grid grid-cols-12 gap-2">
        <div className="col-span-4"><Input value={title} onChange={e => setTitle(e.target.value)} placeholder="Наименование *" className="bg-background h-9 text-xs" onKeyDown={e => e.key === "Enter" && addRow()} /></div>
        <div className="col-span-1"><Input type="number" value={qty} onChange={e => setQty(e.target.value)} className="bg-background h-9 text-xs text-center" /></div>
        <div className="col-span-1">
          <select value={unit} onChange={e => setUnit(e.target.value)} className="w-full h-9 rounded-md border border-input bg-background px-2 text-xs">
            {UNITS.map(u => <option key={u.v} value={u.v}>{u.l}</option>)}
          </select>
        </div>
        <div className="col-span-2"><Input value={location} onChange={e => setLocation(e.target.value)} placeholder="Локация" className="bg-background h-9 text-xs" /></div>
        <div className="col-span-2"><Input value={note} onChange={e => setNote(e.target.value)} placeholder="Бележка" className="bg-background h-9 text-xs" /></div>
        <div className="col-span-2 flex gap-1">
          <Button size="sm" variant="outline" onClick={addRow} disabled={!title.trim()} className="h-9 text-xs">+Ред</Button>
          <Button size="sm" onClick={handleSave} disabled={saving || (!title.trim() && rows.length === 0)} className="h-9 text-xs">
            {saving ? <Loader2 className="w-3 h-3 animate-spin" /> : "Запази"}
          </Button>
        </div>
      </div>
      {rows.length > 0 && (
        <div className="space-y-1">
          {rows.map((r, i) => (
            <div key={i} className="flex items-center justify-between text-xs bg-gray-900/50 rounded px-3 py-1">
              <span>{r.title} — {r.qty} {UNITS.find(u => u.v === r.unit)?.l} {r.location && `@ ${r.location}`}</span>
              <button onClick={() => setRows(prev => prev.filter((_, j) => j !== i))} className="text-red-400 text-xs">×</button>
            </div>
          ))}
          <p className="text-[9px] text-gray-500">{rows.length} реда за запис</p>
        </div>
      )}
    </div>
  );
}

function InlineImportSMR({ projectId, onDone }) {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [loading, setLoading] = useState(false);
  const [importing, setImporting] = useState(false);

  const handlePreview = async () => {
    if (!file) return;
    setLoading(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("project_id", projectId);
      const res = await API.post("/excel-import/preview", fd, { headers: { "Content-Type": "multipart/form-data" } });
      setPreview(res.data);
    } catch (err) { toast.error(err.response?.data?.detail || "Грешка при преглед"); }
    finally { setLoading(false); }
  };

  const handleImport = async () => {
    if (!preview?.rows) return;
    setImporting(true);
    try {
      let count = 0;
      for (const row of preview.rows) {
        await API.post("/extra-works", {
          project_id: projectId,
          title: row.title || row.description || row.name || `Ред ${count + 1}`,
          qty: parseFloat(row.qty || row.quantity || 1),
          unit: row.unit || "m2",
          location_room: row.location || row.room || "",
          notes: row.notes || row.note || "",
        });
        count++;
      }
      toast.success(`${count} СМР импортирани`);
      onDone();
    } catch (err) { toast.error(err.response?.data?.detail || "Грешка при импорт"); }
    finally { setImporting(false); }
  };

  return (
    <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4 space-y-3" data-testid="inline-import-smr">
      <p className="text-xs font-semibold text-gray-400">Импорт на СМР от Excel</p>
      <div className="flex items-center gap-3">
        <input type="file" accept=".xlsx,.xls,.csv" onChange={e => setFile(e.target.files?.[0])} className="text-xs" />
        <Button size="sm" onClick={handlePreview} disabled={!file || loading} className="text-xs">
          {loading ? <Loader2 className="w-3 h-3 animate-spin" /> : "Преглед"}
        </Button>
      </div>
      {preview?.rows && (
        <div>
          <p className="text-xs text-gray-400 mb-1">{preview.rows.length} реда за импорт:</p>
          <div className="max-h-[200px] overflow-y-auto space-y-1">
            {preview.rows.slice(0, 20).map((r, i) => (
              <div key={i} className="text-[10px] bg-gray-900/50 rounded px-2 py-1">
                {r.title || r.description || r.name} — {r.qty || r.quantity || 1} {r.unit || "m2"} {r.location && `@ ${r.location}`}
              </div>
            ))}
            {preview.rows.length > 20 && <p className="text-[9px] text-gray-500">... и още {preview.rows.length - 20}</p>}
          </div>
          <Button size="sm" onClick={handleImport} disabled={importing} className="mt-2 text-xs bg-emerald-600 hover:bg-emerald-700">
            {importing ? <Loader2 className="w-3 h-3 animate-spin mr-1" /> : null}
            Импортирай {preview.rows.length} реда
          </Button>
        </div>
      )}
    </div>
  );
}

function AggregatedSMRPanel({ projectId }) {
  const [data, setData] = useState(null);
  const [selected, setSelected] = useState(new Set());
  const [creating, setCreating] = useState(false);
  const [result, setResult] = useState(null);
  const navigate = useNavigate();

  useEffect(() => {
    API.get(`/projects/${projectId}/smr-aggregated`).then(r => setData(r.data)).catch(() => {});
  }, [projectId]);

  if (!data || data.total === 0) return null;

  const toggleItem = (ids) => {
    setSelected(prev => {
      const next = new Set(prev);
      for (const id of ids) { if (next.has(id)) next.delete(id); else next.add(id); }
      return next;
    });
  };

  const selectAll = () => {
    const ids = new Set();
    data.items.filter(i => i.status === "open").forEach(i => i.source_ids.forEach(id => ids.add(id)));
    setSelected(ids);
  };

  const handleCreateOffer = async () => {
    setCreating(true);
    try {
      const res = await API.post(`/projects/${projectId}/smr-to-offer`, { source_ids: Array.from(selected) });
      setResult(res.data);
      toast.success(`Оферта ${res.data.offer_no} създадена`);
      setSelected(new Set());
      API.get(`/projects/${projectId}/smr-aggregated`).then(r => setData(r.data)).catch(() => {});
    } catch (err) { toast.error(err.response?.data?.detail || "Грешка"); }
    finally { setCreating(false); }
  };

  return (
    <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-4" data-testid="smr-aggregated">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <h3 className="text-sm font-semibold text-white">СМР за оферта</h3>
          <Badge variant="outline" className="text-[10px]">{data.total} групи / {data.source_rows} реда</Badge>
        </div>
        <div className="flex gap-2">
          {data.items.some(i => i.status === "open") && <Button size="sm" variant="ghost" className="text-xs" onClick={selectAll}>Избери всички</Button>}
          {selected.size > 0 && (
            <Button size="sm" onClick={handleCreateOffer} disabled={creating} className="text-xs bg-amber-500 hover:bg-amber-600 text-black gap-1">
              {creating ? <Loader2 className="w-3 h-3 animate-spin" /> : <Sparkles className="w-3 h-3" />}
              Създай оферта ({selected.size} реда)
            </Button>
          )}
        </div>
      </div>
      {result && (
        <div className="rounded-lg bg-emerald-500/10 border border-emerald-500/30 p-3 mb-3 flex items-center justify-between">
          <span className="text-xs text-emerald-400">Оферта {result.offer_no} ({result.lines_count} реда, {result.subtotal} €)</span>
          <Button size="sm" variant="outline" className="text-xs" onClick={() => navigate(`/offers/${result.offer_id}`)}>Отвори →</Button>
        </div>
      )}
      <div className="space-y-1 max-h-[300px] overflow-y-auto">
        {data.items.map((item, i) => {
          const isSelected = item.source_ids.some(id => selected.has(id));
          const isOpen = item.status === "open";
          return (
            <div key={i} className={`flex items-center gap-3 px-3 py-2 rounded-lg text-xs ${isOpen ? (isSelected ? "bg-amber-500/10 border border-amber-500/30" : "hover:bg-gray-700/30 border border-transparent") : "opacity-50 border border-transparent"}`}>
              {isOpen && <input type="checkbox" checked={isSelected} onChange={() => toggleItem(item.source_ids)} className="rounded" />}
              {!isOpen && <span className="w-4 text-center text-emerald-400 text-[10px]">✓</span>}
              <div className="flex-1 min-w-0">
                <span className="font-medium text-white">{item.title}</span>
                {item.location && <span className="text-gray-400 ml-2">@ {item.location}</span>}
              </div>
              <span className="font-mono text-gray-300">{item.total_qty} {item.unit}</span>
              {item.source_count > 1 && <Badge variant="outline" className="text-[8px] text-gray-400">{item.source_count} реда</Badge>}
              {item.has_offer && <Badge variant="outline" className="text-[8px] text-emerald-400 border-emerald-500/30">В оферта</Badge>}
            </div>
          );
        })}
      </div>
    </div>
  );
}


const OFFER_STATUS = {
  Draft: { label: "Чернова", cls: "bg-gray-500/20 text-gray-400 border-gray-500/30" },
  Sent: { label: "Изпратена", cls: "bg-blue-500/20 text-blue-400 border-blue-500/30" },
  Accepted: { label: "Одобрена", cls: "bg-emerald-500/20 text-emerald-400 border-emerald-500/30" },
  Rejected: { label: "Отхвърлена", cls: "bg-red-500/20 text-red-400 border-red-500/30" },
  NeedsRevision: { label: "За преработка", cls: "bg-amber-500/20 text-amber-400 border-amber-500/30" },
  Superseded: { label: "Заменена", cls: "bg-gray-500/20 text-gray-400 border-gray-500/30" },
  Cancelled: { label: "Анулирана", cls: "bg-gray-500/20 text-gray-500 border-gray-500/30" },
};

function ProjectOffersTab({ projectId, projectName }) {
  const [offers, setOffers] = useState([]);
  const [analyses, setAnalyses] = useState([]);
  const [loading, setLoading] = useState(true);
  const navigate = useNavigate();

  const loadOffers = useCallback(async () => {
    setLoading(true);
    try {
      const [offersRes, analysesRes] = await Promise.all([
        API.get(`/offers?project_id=${projectId}`),
        API.get(`/smr-analyses?project_id=${projectId}`).catch(() => ({ data: [] })),
      ]);
      setOffers(offersRes.data?.items || offersRes.data || []);
      setAnalyses(analysesRes.data?.items || analysesRes.data || []);
    } catch { setOffers([]); setAnalyses([]); }
    finally { setLoading(false); }
  }, [projectId]);

  useEffect(() => { loadOffers(); }, [loadOffers]);

  const handleAction = async (offerId, action) => {
    try {
      await API.post(`/offers/${offerId}/${action}`);
      toast.success(action === "send" ? "Изпратена" : action === "accept" ? "Одобрена" : "Отхвърлена");
      loadOffers();
    } catch (err) { toast.error(err.response?.data?.detail || "Грешка"); }
  };

  if (loading) return <div className="flex justify-center py-12"><Loader2 className="w-6 h-6 animate-spin" /></div>;

  const byStatus = {};
  offers.forEach(o => { byStatus[o.status] = (byStatus[o.status] || 0) + 1; });
  const totalValue = offers.reduce((s, o) => s + (o.total || 0), 0);

  return (
    <div className="space-y-4">
      {/* Summary */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <h3 className="text-sm font-semibold text-white">Оферти — {projectName}</h3>
          <Badge variant="outline" className="text-[10px]">{offers.length}</Badge>
          {Object.entries(byStatus).map(([s, c]) => {
            const cfg = OFFER_STATUS[s] || {};
            return <Badge key={s} variant="outline" className={`text-[9px] ${cfg.cls || ""}`}>{cfg.label || s}: {c}</Badge>;
          })}
        </div>
        <span className="text-xs font-mono text-primary">{totalValue.toFixed(0)} €</span>
      </div>

      {offers.length === 0 ? (
        <div className="bg-gray-800/50 border border-gray-700 rounded-lg p-8 text-center text-gray-500">
          Няма оферти. Създайте от таб СМР → "Създай оферта от избраните".
        </div>
      ) : (
        <div className="space-y-2">
          {offers.map(o => {
            const st = OFFER_STATUS[o.status] || { label: o.status, cls: "" };
            const linesCount = o.lines?.length || 0;
            const zeroLines = (o.lines || []).filter(ln => !ln.unit_price || ln.unit_price === 0).length;
            const isZero = (o.total || 0) === 0 && linesCount > 0;
            return (
              <div key={o.id} className={`bg-gray-800/50 border rounded-lg p-4 ${isZero && o.status === "Draft" ? "border-amber-500/50" : "border-gray-700"}`} data-testid={`offer-${o.id}`}>
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-3 min-w-0">
                    <span className="font-mono text-sm font-bold text-primary">{o.offer_no}</span>
                    <span className="text-sm text-white truncate">{o.title || `${linesCount} позиции`}</span>
                    <Badge variant="outline" className={`text-[10px] ${st.cls}`}>{st.label}</Badge>
                  </div>
                  <span className={`text-sm font-mono font-bold ${isZero ? "text-gray-500" : "text-amber-400"}`}>{(o.total || 0).toFixed(0)} €</span>
                </div>

                {/* Zero-price warning */}
                {zeroLines > 0 && o.status === "Draft" && (
                  <div className="flex items-center gap-2 mb-2 px-2 py-1.5 rounded-lg bg-amber-500/10 border border-amber-500/20">
                    <AlertTriangle className="w-3.5 h-3.5 text-amber-400 flex-shrink-0" />
                    <span className="text-[10px] text-amber-400">{zeroLines === linesCount ? "Всички редове са без цена" : `${zeroLines} от ${linesCount} реда без цена`} — попълнете цените преди изпращане</span>
                  </div>
                )}

                {/* Lines preview */}
                {linesCount > 0 && (
                  <div className="mb-2 space-y-0.5">
                    {o.lines.slice(0, 4).map((ln, i) => (
                      <div key={i} className="flex items-center justify-between text-[10px] text-gray-400 px-2">
                        <span className="truncate max-w-[300px]">{ln.description}</span>
                        <span className="font-mono">{ln.qty} {ln.unit} × {ln.unit_price} = {(ln.total || 0).toFixed(0)}</span>
                      </div>
                    ))}
                    {linesCount > 4 && <p className="text-[9px] text-gray-500 px-2">... и още {linesCount - 4}</p>}
                  </div>
                )}

                {/* Actions */}
                <div className="flex items-center gap-2 pt-2 border-t border-gray-700/50">
                  {o.status === "Draft" && (
                    <Button size="sm" variant="outline" className="text-xs gap-1 h-7" onClick={() => navigate(`/offers/${o.id}?returnTo=/projects/${projectId}&returnTab=offers`)}>
                      <Pencil className="w-3 h-3" />Редактирай
                    </Button>
                  )}
                  <Button size="sm" variant="ghost" className="text-xs gap-1 h-7" onClick={() => navigate(`/offers/${o.id}`)}>
                    <FileText className="w-3 h-3" />Преглед
                  </Button>

                  {o.status === "Draft" && (
                    isZero ? (
                      <Button size="sm" variant="outline" className="text-xs gap-1 h-7 text-gray-500 border-gray-600 cursor-not-allowed" disabled title="Попълнете цените преди изпращане">
                        Изпрати (0 €)
                      </Button>
                    ) : (
                      <Button size="sm" variant="outline" className="text-xs gap-1 h-7 text-blue-400 border-blue-500/30" onClick={() => handleAction(o.id, "send")}>
                        Изпрати
                      </Button>
                    )
                  )}

                  {o.status === "Sent" && (
                    <>
                      <Button size="sm" className="text-xs gap-1 h-7 bg-emerald-600 hover:bg-emerald-700" onClick={() => handleAction(o.id, "accept")}>
                        ✓ Одобри
                      </Button>
                      <Button size="sm" variant="outline" className="text-xs gap-1 h-7 text-red-400 border-red-500/30" onClick={() => handleAction(o.id, "reject")}>
                        ✗ Отхвърли
                      </Button>
                    </>
                  )}

                  <Button size="sm" variant="ghost" className="text-xs gap-1 h-7 ml-auto" onClick={() => window.open(`${process.env.REACT_APP_BACKEND_URL}/api/offers/${o.id}/pdf`, "_blank")}>
                    PDF
                  </Button>

                  {o.notes && <span className="text-[9px] text-gray-500 ml-2">{o.notes.slice(0, 40)}</span>}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* SMR Analyses linked to this project */}
      {analyses.length > 0 && (
        <div className="mt-4 pt-4 border-t border-gray-700/50 space-y-2">
          <p className="text-xs font-semibold text-muted-foreground">Анализи на СМР ({analyses.length})</p>
          {analyses.map(a => (
            <div key={a.id} className="bg-gray-800/50 border border-gray-700 rounded-lg p-3 flex items-center gap-3">
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium truncate">{a.title || a.name || `Анализ от ${(a.created_at || "").slice(0, 10)}`}</p>
                <p className="text-[10px] text-muted-foreground">{a.lines_count || 0} позиции · {(a.created_at || "").slice(0, 10)}</p>
              </div>
              <Badge variant="outline" className="text-[9px]">{a.status || "draft"}</Badge>
              <Button size="sm" variant="ghost" className="text-xs h-7" onClick={() => navigate(`/smr-analyses/${a.id}`)}>Преглед</Button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

