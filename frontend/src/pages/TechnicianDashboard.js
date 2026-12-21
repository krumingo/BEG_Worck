/**
 * TechnicianDashboard — Mobile-first wizard portal.
 * Flow: My Day → Object → Roster → Report (per-worker multi-line OR group) → Review → Submit
 */
import { useState, useEffect, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import API from "@/lib/api";
import { sendOrQueue, STATUS } from "@/lib/offline";
import SitePhotoButton from "@/components/offline/SitePhotoButton";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Building2, Clock, Users, Plus, Loader2, Check, Camera, Package,
  FileText, ArrowLeft, Send, Save, AlertTriangle, Trash2, Copy, UserPlus,
  MapPin, Phone, Pencil, Eye, Mail, ChevronDown, CornerDownRight,
  QrCode, Truck, Bell, Calendar,
} from "lucide-react";
import { toast } from "sonner";
import { toastLaborConflict, apiErrorText } from "@/lib/laborConflict";
import { fieldHome, PORTAL, quickLink } from "@/lib/portal/registry";
import { refusalText } from "@/lib/portal/api";
import { ReasonSheet } from "@/pages/portal/ui";
import { over8People } from "@/lib/over8";
import { askPauseReason, pausedToday, sendLabor, sendWithPauseReason } from "@/lib/pausedObject";

// FG-665: the reason for removing a presence someone else marked (the server voids it)
export function askRemovalReason(prompt = (typeof window !== "undefined" ? window.prompt : null)) {
  if (!prompt) return null;
  const r = prompt("Причина за премахването от списъка (присъствието се анулира):", "");
  return r && r.trim().length >= 3 ? r.trim() : null;
}

// FG-661: why a worker could not be removed from the day's list (the server keeps the presence)
export function refusedReasonText(r) {
  const why = (r && r.relies_on) || "";
  if (r && r.error_code === "CORRECTION_OR_REVERSAL_REQUIRED") return "денят е затворен (заплати/одобрен отчет)";
  if (why === "daily_report") return "има отчет";
  if (why === "offline_sync") return "офлайн запис";
  if (why === "late_confirmation") return "потвърден закъснял запис";
  return "присъствието се ползва";
}

// RC90 WP-02 (FLOW-037): the phone of a field role opens on the portal home; this panel (roster,
// offline report, site details) stays reachable from the tile „Още“ → /tech?panel=1.
export default function TechnicianDashboard() {
  const { user } = useAuth();
  const { search } = useLocation();
  // glue-02: the driver has his own home (/portal/driver) and no use for the panel
  const home = fieldHome(user?.role);
  if (home !== "/tech" && !new URLSearchParams(search).has("panel")) return <Navigate to={home} replace />;
  return <TechnicianPanel />;
}

function TechnicianPanel() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const isAdmin = ["Admin", "Owner", "SiteManager"].includes(user?.role);

  // Navigation state
  const [screen, setScreen] = useState("myDay"); // myDay | object | people | roster | report | review
  // FG-661: workers the last list save could not remove (their presence is in use / day closed)
  const [rosterRefused, setRosterRefused] = useState([]);
  const [sites, setSites] = useState([]);
  const [myTools, setMyTools] = useState([]);
  const [todayInfo, setTodayInfo] = useState(null);  // { entry, reportsCount }
  const [openParents, setOpenParents] = useState({});
  const [loading, setLoading] = useState(true);
  const [selectedSite, setSelectedSite] = useState(null);
  const [portalTab, setPortalTab] = useState("personal"); // personal | sites
  const [siteMachines, setSiteMachines] = useState({}); // { project_id: [units] }
  const [pendingCustody, setPendingCustody] = useState([]); // вещи, дадени на мен, чакащи приемане
  const [canIntake, setCanIntake] = useState(false);

  // Roster
  const [roster, setRoster] = useState([]);
  const [suggestions, setSuggestions] = useState({ recent: [], all: [] });
  const [showAll, setShowAll] = useState(false);
  const [rosterSaving, setRosterSaving] = useState(false);

  // People screen
  const [enrichedRoster, setEnrichedRoster] = useState([]);
  const [savedRosterState, setSavedRosterState] = useState([]); // snapshot of last saved state
  const [availablePeople, setAvailablePeople] = useState([]);
  const [showAddPeople, setShowAddPeople] = useState(false);
  const [selectedToAdd, setSelectedToAdd] = useState([]);
  const [pickerSearch, setPickerSearch] = useState("");
  const [pickerFilter, setPickerFilter] = useState("all");

  // Report
  const [reportMode, setReportMode] = useState("person"); // person | group
  const [entries, setEntries] = useState([]); // [{id, worker_id, worker_name, lines: [{smr, hours, notes}]}]
  const [availableTasks, setAvailableTasks] = useState([]);
  const [generalNotes, setGeneralNotes] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Group mode
  const [groupSmr, setGroupSmr] = useState("");
  const [groupHours, setGroupHours] = useState("8");
  const [groupWorkers, setGroupWorkers] = useState([]);

  // Draft editing
  const [existingDrafts, setExistingDrafts] = useState([]);
  const [workerDayHours, setWorkerDayHours] = useState({});
  const [crossReportSnapshots, setCrossReportSnapshots] = useState({});
  const [editDraft, setEditDraft] = useState(null); // {id, smr_type, hours, notes}
  const [editSaving, setEditSaving] = useState(false);
  const [editingWorkerIds, setEditingWorkerIds] = useState(new Set());

  // Object detail
  const [siteDetail, setSiteDetail] = useState(null);
  const [pauseReasons, setPauseReasons] = useState({});   // Р203: {project_id: reason}

  // Quick actions
  const [quickScreen, setQuickScreen] = useState(null); // quickSmr

  const openPortal = (to) => navigate(to, { state: { from: "/tech?panel=1" } });

  const loadSites = useCallback(async () => {
    try {
      const res = await API.get("/technician/my-sites");
      setSites(res.data.sites || []);
    } catch { /* */ }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { loadSites(); }, [loadSites]);

  useEffect(() => {
    if (!user?.id) return;
    API.get(`/assets/units?location_type=employee&location_id=${user.id}&page_size=5`).then((r) => setMyTools(r.data?.items || [])).catch(() => {});
    Promise.all([
      API.get("/attendance/my-today").catch(() => ({ data: null })),
      API.get("/work-reports/my-today").catch(() => ({ data: [] })),
    ]).then(([att, rep]) => {
      setTodayInfo({ entry: att.data?.entry || null, reportsCount: (rep.data || []).length });
    }).catch(() => {});
  }, [user]);

  // Лично/Обекти Phase 1: машини по обект от съществуващия assets endpoint (page_size <= 500 cap)
  useEffect(() => {
    if (!sites.length) return;
    let cancelled = false;
    Promise.all(sites.map((st) =>
      API.get(`/assets/units?location_type=project&location_id=${st.project_id}&page_size=50`)
        .then((r) => [st.project_id, r.data?.items || []])
        .catch(() => [st.project_id, []])
    )).then((pairs) => { if (!cancelled) setSiteMachines(Object.fromEntries(pairs)); });
    return () => { cancelled = true; };
  }, [sites]);

  // B1: вещи, дадени на мен и чакащи "Приемам"
  const loadPendingCustody = useCallback(() => {
    API.get("/assets/custody/my-pending").then((r) => setPendingCustody(r.data?.items || [])).catch(() => {});
  }, []);
  useEffect(() => { loadPendingCustody(); }, [loadPendingCustody]);
  useEffect(() => { API.get("/assets/intake/can-submit").then((r) => setCanIntake(!!r.data?.allowed)).catch(() => {}); }, []);

  // A refusal carries its reason (WP-11: {reason, kind}); „Приемам“ needs no body.
  const [declining, setDeclining] = useState(null);   // the custody record being refused
  const [declineReason, setDeclineReason] = useState("");
  const [custodyBusy, setCustodyBusy] = useState(false);
  const closeDecline = () => { setDeclining(null); setDeclineReason(""); };
  const actCustody = async (custodyId, action, body) => {
    setCustodyBusy(true);
    try {
      await API.post(`/assets/custody/${custodyId}/${action}`, body);
      closeDecline();
      toast.success(action === "accept" ? "Прието" : "Отказано");
      loadPendingCustody();
    } catch (err) {
      toast.error(refusalText(err, t));
    } finally {
      setCustodyBusy(false);
    }
  };

  // M19.1 — Cross-report hours check when entering review
  // M19.8 B2 fix: exclude current project_id — its in-progress hours live in
  // `entries` state, not yet in DB. Without exclude, the day would appear to
  // contain BOTH the freshly-typed hours AND any matching DB rows for the
  // same project (e.g. drafts saved earlier in this session), double-counting.
  useEffect(() => {
    if (screen !== "review" || !entries.length) {
      if (Object.keys(crossReportSnapshots).length) setCrossReportSnapshots({});
      return;
    }
    const today = new Date().toISOString().split("T")[0];
    const currentPid = selectedSite?.project_id || "";
    const uniqueWorkerIds = [...new Set(entries.map(e => e.worker_id).filter(Boolean))];
    let cancelled = false;
    (async () => {
      const next = {};
      await Promise.all(uniqueWorkerIds.map(async (wid) => {
        try {
          const params = new URLSearchParams({ employee_id: wid, date: today });
          if (currentPid) params.append("exclude_project_id", currentPid);
          const res = await API.get(`/daily-reports/hours-check?${params.toString()}`);
          next[wid] = res.data;
        } catch { /* silent */ }
      }));
      if (!cancelled) setCrossReportSnapshots(next);
    })();
    return () => { cancelled = true; };
  }, [screen, entries.length]); // eslint-disable-line

  // ── Open Object ─────────────────────────────────────────────
  const openObject = async (site) => {
    setSelectedSite(site);
    setScreen("object");
    setSiteDetail(null);
    try {
      const [tasksRes, detailRes, draftsRes, rosterRes] = await Promise.all([
        API.get(`/technician/site/${site.project_id}/tasks`),
        API.get(`/technician/site/${site.project_id}/detail`),
        API.get(`/technician/site/${site.project_id}/my-drafts`),
        API.get(`/technician/site/${site.project_id}/roster/enriched`),
      ]);
      setAvailableTasks(tasksRes.data.tasks || []);
      setSiteDetail(detailRes.data);
      setExistingDrafts(draftsRes.data.items || []);
      setEnrichedRoster(rosterRes.data.workers || []);
    } catch { setAvailableTasks([]); setSiteDetail(null); setExistingDrafts([]); setEnrichedRoster([]); }
  };

  // ── Open Roster ─────────────────────────────────────────────
  const openRoster = async () => {
    setScreen("roster");
    const today = new Date().toISOString().slice(0, 10);
    try {
      const [rosterRes, suggestRes, draftsRes] = await Promise.all([
        API.get(`/technician/site/${selectedSite.project_id}/roster?date=${today}`),
        API.get(`/technician/site/${selectedSite.project_id}/roster/suggestions`),
        API.get(`/technician/site/${selectedSite.project_id}/my-drafts`),
      ]);
      setRoster(rosterRes.data.workers || []);
      setSuggestions(suggestRes.data || { recent: [], all: [] });
      setExistingDrafts(draftsRes.data.items || []);
    } catch {
      setRoster([]); setSuggestions({ recent: [], all: [] }); setExistingDrafts([]);
    }
  };

  const toggleWorker = (w) => setRoster(prev => prev.find(r => r.worker_id === w.worker_id) ? prev.filter(r => r.worker_id !== w.worker_id) : [...prev, { worker_id: w.worker_id, worker_name: w.worker_name }]);
  const isInRoster = (wid) => roster.some(r => r.worker_id === wid);

  const saveRosterAndContinue = async () => {
    if (!roster.length) { toast.error(t("technician.addWorkersFirst")); return; }
    setRosterSaving(true);
    try {
      await API.post(`/technician/site/${selectedSite.project_id}/roster`, { workers: roster });
      setEntries(roster.map(w => ({ id: Date.now() + Math.random(), worker_id: w.worker_id, worker_name: w.worker_name, lines: [{ smr: "", hours: "8", notes: "" }] })));
      setGroupWorkers([]);
      setEditingWorkerIds(new Set());
      // Fetch day hours for all workers
      try {
        const ids = roster.map(w => w.worker_id).join(",");
        const hRes = await API.get(`/technician/worker-day-hours?worker_ids=${ids}`);
        setWorkerDayHours(hRes.data.workers || {});
      } catch { setWorkerDayHours({}); }
      setScreen("report");
    } catch (err) { toast.error(err.response?.data?.detail || "Error"); }
    finally { setRosterSaving(false); }
  };

  const copyYesterday = async () => {
    try {
      const res = await API.post(`/technician/site/${selectedSite.project_id}/roster/copy-yesterday`);
      setRoster(res.data.workers || []);
      toast.success(t("technician.copiedYesterday"));
    } catch { toast.error(t("technician.noPreviousRoster")); }
  };

  // ── People Management ───────────────────────────────────────
  const [siteWorkers, setSiteWorkers] = useState([]);

  const openPeople = async () => {
    setScreen("people");
    setShowAddPeople(false);
    try {
      const [enrichedRes, shortlistRes, availRes] = await Promise.all([
        API.get(`/technician/site/${selectedSite.project_id}/roster/enriched`),
        API.get(`/projects/${selectedSite.project_id}/site-workers`),
        API.get(`/technician/site/${selectedSite.project_id}/roster/available`),
      ]);
      const workers = enrichedRes.data.workers || [];
      setEnrichedRoster(workers);
      setSavedRosterState(workers.map(w => ({ worker_id: w.worker_id, status: w.status || "Present" })));
      setSiteWorkers(shortlistRes.data.workers || []);
      setAvailablePeople(availRes.data.available || []);
    } catch { setEnrichedRoster([]); setSavedRosterState([]); setSiteWorkers([]); setAvailablePeople([]); }
  };

  // ── Report helpers ──────────────────────────────────────────
  const addLine = (entryId) => setEntries(prev => prev.map(e => e.id === entryId ? { ...e, lines: [...e.lines, { smr: "", hours: "", notes: "" }] } : e));
  const removeLine = (entryId, lineIdx) => setEntries(prev => prev.map(e => e.id === entryId ? { ...e, lines: e.lines.filter((_, i) => i !== lineIdx) } : e));
  const setLine = (entryId, lineIdx, field, val) => setEntries(prev => prev.map(e => e.id === entryId ? { ...e, lines: e.lines.map((l, i) => i === lineIdx ? { ...l, [field]: val } : l) } : e));

  // ── Submit ──────────────────────────────────────────────────
  const buildPayload = () => {
    const allEntries = [];
    if (reportMode === "person") {
      for (const e of entries) {
        for (const ln of e.lines) {
          if (ln.smr && ln.hours) {
            allEntries.push({ worker_id: e.worker_id, worker_name: e.worker_name, smr_type: ln.smr, hours: parseFloat(ln.hours) || 0, notes: ln.notes || undefined });
          }
        }
      }
    } else {
      // Group mode
      for (const wid of groupWorkers) {
        const w = roster.find(r => r.worker_id === wid);
        if (w && groupSmr && groupHours) {
          allEntries.push({ worker_id: wid, worker_name: w.worker_name, smr_type: groupSmr, hours: parseFloat(groupHours) || 0 });
        }
      }
    }
    return allEntries;
  };

  const confirmOver8 = (message) => window.confirm(`${message}\n\n${t("wp03.over8Ask")}`);

  // Р203: the reason on a paused object is asked once per object and offered again after that
  const sitePause = [siteDetail, selectedSite].find(s => s && s.project_id === selectedSite?.project_id && "paused" in s)?.paused;
  const siteReason = pauseReasons[selectedSite?.project_id] || null;
  const askSiteReason = (message) => {
    const why = askPauseReason(t, siteReason || "")(message);
    if (why) setPauseReasons(all => ({ ...all, [selectedSite.project_id]: why }));
    return why;
  };

  const handleSubmit = async () => {
    const payload = buildPayload();
    if (!payload.length) { toast.error(t("technician.fillEntries")); return; }
    setSubmitting(true);
    try {
      const toDelete = reportMode === "person" && editingWorkerIds.size > 0
        ? existingDrafts.filter(d => editingWorkerIds.has(d.worker_id)) : [];
      // RC90 WP-03 (Р182): „над 8 ч“ is asked before anything is deleted or queued
      const ids = [...new Set(payload.map(e => e.worker_id))].join(",");
      const dayHours = await API.get(`/technician/worker-day-hours?worker_ids=${ids}`)
        .then(r => r.data.workers || {}).catch(() => workerDayHours);
      const over = over8People(payload, dayHours, toDelete);
      if (over.length && !confirmOver8(over.map(p => t("wp03.over8Line", { name: p.name, hours: p.total })).join("\n"))) return;
      // Р203: a paused object — the reason too, so an offline report already carries it
      const reason = pausedToday(sitePause) ? askSiteReason(sitePause.message) : null;
      if (pausedToday(sitePause) && !reason) return;
      // M19.7: Delete old drafts when editing existing reports
      await Promise.all(toDelete.map(d => API.delete(`/technician/draft/${d.id}`).catch(() => null)));
      // PWA-02: without a connection (and the offline queue on) the report stays on the phone.
      const body = { project_id: selectedSite.project_id, entries: payload, general_notes: generalNotes || undefined };
      const sent = await sendLabor((extra) => {
        const data = { ...body, ...extra };
        return sendOrQueue({ opType: "technician.daily_report", projectId: selectedSite.project_id,
          payload: data, send: () => API.post("/technician/daily-report", data) });
      }, t, { over8: over.length > 0, reason, ask: askSiteReason });
      if (!sent) return;
      if (sent.queued) {
        // same exit as online, so the report is not sent twice from the review screen
        toast.success(STATUS.saved);
        setScreen("myDay");
        setSelectedSite(null);
        return;
      }
      const res = sent.response;

      // Check for hours warnings per worker
      const warnings = res.data?.hours_warnings || [];
      if (warnings.length > 0) {
        for (const w of warnings) {
          if (w.level === "critical") {
            toast.error(`${w.worker_name}: ${w.total_hours}ч за деня! Проверете.`, { duration: 8000 });
          } else if (w.level === "warning") {
            toast.warning(`${w.worker_name}: ${w.total_hours}ч за деня. Извънреден труд?`, { duration: 6000 });
          }
        }
      }

      toast.success(`${t("technician.reportSubmitted")}: ${res.data.total_hours}ч`);
      setScreen("myDay");
      setSelectedSite(null);
      loadSites();
    } catch (err) {
      if (!toastLaborConflict(err, navigate, ["Admin", "Owner", "SiteManager", "Accountant"].includes(user?.role)))
        toast.error(apiErrorText(err, "Error"));
    }
    finally { setSubmitting(false); }
  };

  // ── Quick SMR ───────────────────────────────────────────────
  const [qSmr, setQSmr] = useState(""); const [qQty, setQQty] = useState("1"); const [qDesc, setQDesc] = useState("");
  const submitQuickSmr = async () => {
    if (!qSmr.trim()) return;
    try { await API.post("/technician/quick-smr", { project_id: selectedSite.project_id, smr_type: qSmr, description: qDesc, qty: parseFloat(qQty) || 1 }); toast.success(t("technician.smrCreated")); setQuickScreen(null); } catch (err) { toast.error("Error"); }
  };

  if (loading) return <div className="flex items-center justify-center h-screen"><Loader2 className="w-8 h-8 animate-spin text-primary" /></div>;

  const allSugg = showAll ? [...suggestions.recent, ...suggestions.all.filter(a => !suggestions.recent.find(r => r.worker_id === a.worker_id))] : suggestions.recent;
  const payload = screen === "review" ? buildPayload() : [];

  // ════════════════════════════════════════════════════════════
  // QUICK SCREENS (overlay)
  // ════════════════════════════════════════════════════════════
  if (quickScreen === "quickSmr") return (
    <div className="p-4 max-w-lg mx-auto space-y-4">
      <div className="flex items-center gap-3"><Button variant="ghost" size="sm" onClick={() => setQuickScreen(null)}><ArrowLeft className="w-4 h-4" /></Button><h1 className="text-lg font-bold">{t("technician.newSMR")}</h1></div>
      <Input value={qSmr} onChange={e => setQSmr(e.target.value)} placeholder={t("technician.smrType")} className="h-12 text-base" />
      {availableTasks.length > 0 && (
        <div className="space-y-1.5">
          <p className="text-xs text-muted-foreground">{t("technician.existingSmr")}</p>
          <div className="flex flex-wrap gap-2">
            {availableTasks.map((tk, ti) => (
              <button
                key={ti}
                type="button"
                onClick={() => setQSmr(tk.smr_type)}
                className={`px-3 py-1.5 rounded-full text-sm border transition-colors ${qSmr === tk.smr_type ? "bg-primary/20 border-primary/40 text-primary" : "bg-muted/20 border-border text-foreground hover:bg-muted/40"}`}
              >
                {tk.source === "offer_approved" ? "✓ " : tk.source === "extra_draft" ? "⊕ " : ""}{tk.smr_type}
              </button>
            ))}
          </div>
        </div>
      )}
      <Input type="number" value={qQty} onChange={e => setQQty(e.target.value)} placeholder={t("technician.qty")} className="h-12" />
      <Textarea value={qDesc} onChange={e => setQDesc(e.target.value)} placeholder={t("technician.description")} />
      <Button onClick={submitQuickSmr} className="w-full h-14 text-lg rounded-xl">{t("common.save")}</Button>
    </div>
  );

  // ════════════════════════════════════════════════════════════
  // MY DAY
  // ════════════════════════════════════════════════════════════
  if (screen === "myDay") return (
    <div className="p-4 max-w-lg mx-auto space-y-4" data-testid="tech-my-day">
      <div className="flex items-center gap-3">
        <div className="w-10 h-10 rounded-full bg-primary/20 flex items-center justify-center text-sm font-bold text-primary">{user?.first_name?.[0]}{user?.last_name?.[0]}</div>
        <div className="flex-1 min-w-0">
          <h1 className="text-lg font-bold leading-tight">Портал Техник</h1>
          <p className="text-[11px] text-muted-foreground truncate">{user?.first_name} {user?.last_name}{isAdmin ? " · " + t("technician.adminMode") : ""}</p>
        </div>
        <Bell className="w-5 h-5 text-muted-foreground" />
      </div>
      <div className="flex bg-muted rounded-xl p-1" data-testid="portal-tabs">
        <button onClick={() => setPortalTab("personal")} className={`flex-1 py-2 rounded-lg text-sm font-semibold transition-all ${portalTab === "personal" ? "bg-card border border-border" : "text-muted-foreground"}`}>Лично</button>
        <button onClick={() => setPortalTab("sites")} className={`flex-1 py-2 rounded-lg text-sm font-semibold transition-all ${portalTab === "sites" ? "bg-card border border-border" : "text-muted-foreground"}`}>Обекти</button>
      </div>
      {portalTab === "personal" && (<>
      <ReasonSheet open={!!declining} title={t("wp02.custody.decline")} label={t("wp02.check.reason")} action={t("wp02.custody.confirm")} tone="danger"
        value={declineReason} onChange={setDeclineReason} busy={custodyBusy} onClose={closeDecline}
        onConfirm={() => actCustody(declining.id, "decline", { reason: declineReason.trim(), kind: "refused" })} />
      {pendingCustody.map((pc) => (
        <div key={pc.id} className="rounded-2xl border border-amber-500/60 bg-amber-500/10 p-4" data-testid={`custody-${pc.id}`}>
          <p className="font-semibold text-sm flex items-center gap-2"><Package className="w-4 h-4 text-amber-400" />{pc.unit_name}</p>
          <p className="text-[11px] text-muted-foreground mt-0.5">{pc.given_by_name} ти я дава{pc.note ? ` · ${pc.note}` : ""}</p>
          <div className="flex gap-2 mt-3">
            <Button onClick={() => actCustody(pc.id, "accept")} className="flex-1 h-9 rounded-xl text-sm font-semibold bg-emerald-600 hover:bg-emerald-700"><Check className="w-4 h-4 mr-1" />Приемам</Button>
            <Button variant="outline" data-testid={`decline-${pc.id}`} onClick={() => setDeclining(pc)} className="flex-1 h-9 rounded-xl text-sm">Отказвам</Button>
          </div>
        </div>
      ))}
      <Button onClick={() => navigate("/tech/tools")} className="w-full h-12 rounded-2xl flex items-center justify-center gap-2 text-sm font-semibold"><QrCode className="w-5 h-5" />Сканирай QR</Button>
      <div className="rounded-2xl border border-border bg-card p-4">
        <div className="flex items-center gap-3">
          <div className="w-11 h-11 rounded-xl bg-primary/15 flex items-center justify-center text-primary shrink-0"><Calendar className="w-5 h-5" /></div>
          <div className="flex-1 min-w-0">
            <p className="font-semibold capitalize leading-tight">{new Date().toLocaleDateString("bg-BG", { day: "numeric", month: "long", year: "numeric" })}</p>
            <p className="text-xs text-muted-foreground capitalize">{new Date().toLocaleDateString("bg-BG", { weekday: "long" })}</p>
          </div>
          {todayInfo?.entry ? (
            <Badge className="bg-emerald-500/20 text-emerald-400 text-[10px] shrink-0">{todayInfo.entry.status === "Late" ? "Закъснял" : "На работа"}{todayInfo.entry.marked_at ? ` · ${todayInfo.entry.marked_at.slice(11, 16)}` : ""}</Badge>
          ) : (
            <Badge className="bg-amber-500/20 text-amber-400 text-[10px] shrink-0">Без присъствие</Badge>
          )}
        </div>
        <Button variant="outline" onClick={() => navigate("/my-day")} className="w-full h-10 mt-3 rounded-xl text-sm font-semibold">
          {todayInfo && todayInfo.reportsCount > 0 ? `Отчети днес: ${todayInfo.reportsCount} · продължи` : "Попълни отчет"}
        </Button>
      </div>
      <div>
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">Бързи действия</h2>
        <div className="grid grid-cols-3 gap-2">
          <button data-testid="qa-team" onClick={() => openPortal(PORTAL.team)} className="rounded-2xl border border-border bg-card p-3 flex flex-col items-center gap-1.5 active:scale-95 transition-all"><Users className="w-5 h-5 text-violet-400" /><span className="text-[10px] text-center leading-tight">Отчети персонал</span></button>
          <button data-testid="qa-invoice" onClick={() => openPortal(quickLink("invoice", sites.length === 1 ? sites[0].project_id : null))} className="rounded-2xl border border-border bg-card p-3 flex flex-col items-center gap-1.5 active:scale-95 transition-all"><FileText className="w-5 h-5 text-blue-400" /><span className="text-[10px] text-center leading-tight">Сканирай фактура</span></button>
          <button onClick={() => navigate("/tech/tools")} className="rounded-2xl border border-border bg-card p-3 flex flex-col items-center gap-1.5 active:scale-95 transition-all"><Package className="w-5 h-5 text-emerald-400" /><span className="text-[10px] text-center leading-tight">Вземи/Дай инструмент</span></button>
          {canIntake && (<button onClick={() => navigate("/assets/batch-intake")} className="rounded-2xl border border-border bg-card p-3 flex flex-col items-center gap-1.5 active:scale-95 transition-all" data-testid="qa-batch-intake"><Camera className="w-5 h-5 text-amber-400" /><span className="text-[10px] text-center leading-tight">Заскладяване</span></button>)}
          <button data-testid="qa-trip" onClick={() => openPortal(quickLink("trip", sites.length === 1 ? sites[0].project_id : null))} className="rounded-2xl border border-border bg-card p-3 flex flex-col items-center gap-1.5 active:scale-95 transition-all"><Truck className="w-5 h-5 text-amber-400" /><span className="text-[10px] text-center leading-tight">Заявка за курс</span></button>
          <button data-testid="qa-waste" onClick={() => openPortal(quickLink("waste", sites.length === 1 ? sites[0].project_id : null))} className="rounded-2xl border border-border bg-card p-3 flex flex-col items-center gap-1.5 active:scale-95 transition-all"><Trash2 className="w-5 h-5 text-red-400" /><span className="text-[10px] text-center leading-tight">Извозване отпадък</span></button>
          <button data-testid="qa-problem" onClick={() => openPortal(quickLink("problem", sites.length === 1 ? sites[0].project_id : null))} className="rounded-2xl border border-border bg-card p-3 flex flex-col items-center gap-1.5 active:scale-95 transition-all"><AlertTriangle className="w-5 h-5 text-red-400" /><span className="text-[10px] text-center leading-tight">Докладвай проблем</span></button>
        </div>
      </div>
      {myTools.length > 0 && (
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">Моите инструменти</h2>
          {myTools.map((tl) => (
            <div key={tl.id} className="rounded-2xl border border-border bg-card p-3 mb-2 flex items-center gap-3">
              <div className="w-9 h-9 rounded-lg bg-muted flex items-center justify-center text-muted-foreground shrink-0"><Package className="w-4 h-4" /></div>
              <span className="flex-1 text-sm truncate">{tl.item_name || tl.qr_id}</span>
              <Badge className="bg-emerald-500/20 text-emerald-400 text-[10px]">зачислен</Badge>
            </div>
          ))}
        </div>
      )}
      <button onClick={() => navigate("/attendance-history")} className="w-full rounded-2xl border border-border bg-card p-4 flex items-center justify-between active:scale-[0.98] transition-all" data-testid="history-link">
        <div className="flex items-center gap-3"><Calendar className="w-5 h-5 text-muted-foreground" /><span className="text-sm font-semibold">История · работен календар</span></div>
        <ChevronDown className="w-5 h-5 -rotate-90 text-muted-foreground" />
      </button>
      </>)}
      {portalTab === "sites" && (<>
      <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider">{t("technician.mySites")}</h2>
      {sites.length === 0 ? <p className="text-center py-8 text-muted-foreground">{t("technician.noSites")}</p> : (() => {
        const byId = {};
        sites.forEach(x => { byId[x.project_id] = x; });
        const childrenOf = {};
        sites.forEach(x => {
          if (x.is_subproject && x.parent_project_id && byId[x.parent_project_id]) {
            (childrenOf[x.parent_project_id] = childrenOf[x.parent_project_id] || []).push(x);
          }
        });
        const topLevel = sites.filter(x => !(x.is_subproject && x.parent_project_id && byId[x.parent_project_id]));
        const statusBadge = (s) => (s.reported_workers > 0 ? (
          s.roster_count > 0 ? <Badge className={`text-[10px] ${s.reported_workers >= s.roster_count ? "bg-emerald-500/20 text-emerald-400" : "bg-amber-500/20 text-amber-400"}`}><Check className="w-3 h-3 mr-1" />{s.reported_workers}/{s.roster_count} отчета</Badge>
          : <Badge className="bg-emerald-500/20 text-emerald-400 text-[10px]"><Check className="w-3 h-3 mr-1" />{s.reported_workers} отчета</Badge>
        ) : <Badge className="bg-amber-500/20 text-amber-400 text-[10px]"><AlertTriangle className="w-3 h-3 mr-1" />{t("technician.noReport")}</Badge>);
        return topLevel.map(s => {
          const kids = childrenOf[s.project_id] || [];
          if (kids.length === 0) return (
            <button key={s.project_id} onClick={() => openObject(s)} className="w-full rounded-2xl border border-border bg-card p-5 text-left hover:border-primary/40 active:scale-[0.98] transition-all" data-testid={`site-${s.project_id}`}>
              <div className="flex items-start justify-between mb-2">
                <h3 className="font-bold text-base">{s.name}</h3>
                {statusBadge(s)}
              </div>
              {s.is_subproject ? <p className="text-[11px] text-violet-400/90 mb-0.5">{t("technician.subObjectOf")} {s.parent_name || "—"}</p> : null}
              <p className="text-xs text-muted-foreground">{s.address_text || s.code}</p>
              <div className="flex gap-4 mt-2 text-xs text-muted-foreground">
                <span className="flex items-center gap-1"><Users className="w-3 h-3" />{s.today_workers}</span>
                <span className="flex items-center gap-1"><Clock className="w-3 h-3" />{s.today_hours}ч</span>
              </div>
              {(siteMachines[s.project_id] || []).length > 0 && (
                <div className="mt-2 pt-2 border-t border-border/50">
                  <p className="text-[10px] text-muted-foreground uppercase tracking-wider mb-1">Машини на обекта · {(siteMachines[s.project_id] || []).length}</p>
                  {(siteMachines[s.project_id] || []).slice(0, 4).map((m) => (
                    <p key={m.id} className="text-xs text-muted-foreground truncate flex items-center gap-1"><Package className="w-3 h-3 shrink-0" />{m.item_name || m.qr_id}</p>
                  ))}
                </div>
              )}
            </button>
          );
          const open = !!openParents[s.project_id];
          return (
            <div key={s.project_id} className="w-full rounded-2xl border border-border bg-card overflow-hidden">
              <button onClick={() => setOpenParents(p => ({ ...p, [s.project_id]: !p[s.project_id] }))} className="w-full p-5 text-left hover:border-primary/40 active:scale-[0.99] transition-all flex items-center justify-between" data-testid={`parent-${s.project_id}`}>
                <div>
                  <h3 className="font-bold text-base">{s.name}</h3>
                  <p className="text-[11px] text-violet-400/90 mt-0.5">{kids.length} {t("technician.subObjects")}</p>
                  <p className="text-xs text-muted-foreground mt-0.5">{s.address_text || s.code}</p>
                </div>
                <ChevronDown className={`w-5 h-5 text-muted-foreground transition-transform shrink-0 ${open ? "" : "-rotate-90"}`} />
              </button>
              {open && (
                <div className="border-t border-border">
                  {kids.map(c => (
                    <button key={c.project_id} onClick={() => openObject(c)} className="w-full px-5 py-3 pl-8 text-left border-b border-border/50 last:border-b-0 hover:bg-primary/5 active:scale-[0.99] transition-all flex items-center justify-between" data-testid={`site-${c.project_id}`}>
                      <div className="flex items-center gap-2 min-w-0">
                        <CornerDownRight className="w-4 h-4 text-violet-400/90 shrink-0" />
                        <div className="min-w-0">
                          <p className="font-semibold text-sm truncate">{c.name}</p>
                          <p className="text-[11px] text-muted-foreground font-mono">{c.code}</p>
                        </div>
                      </div>
                      {statusBadge(c)}
                    </button>
                  ))}
                </div>
              )}
            </div>
          );
        });
      })()}
      </>)}
    </div>
  );

  // ════════════════════════════════════════════════════════════
  // OBJECT SCREEN — Централен дневен operational екран
  // ════════════════════════════════════════════════════════════
  if (screen === "object" && selectedSite) {
    const d = siteDetail;
    const ct = d?.counters || {};
    const fullAddr = d?.address_text || "";

    // Enriched roster data for "Хора днес" inline display
    const rosterWorkers = enrichedRoster.length > 0 ? enrichedRoster : [];
    const hasRoster = rosterWorkers.length > 0 || (ct.roster_count || 0) > 0;

    // Start report flow: skip Step 1 if roster exists
    const startReport = () => {
      if (!hasRoster) {
        toast.error("Първо запишете кои хора са на обекта днес.");
        openPeople();
        return;
      }
      // Skip Step 1 — go directly to Step 2
      const rosterForReport = rosterWorkers.length > 0
        ? rosterWorkers.filter(w => w.status === "Present" || w.status === "Late")
        : roster;
      if (rosterForReport.length === 0) {
        toast.error("Няма потвърдени присъстващи. Маркирайте хора в секция Хора.");
        openPeople();
        return;
      }
      // Set roster + entries from enriched data, then go to report
      setRoster(rosterForReport.map(w => ({ worker_id: w.worker_id, worker_name: w.worker_name })));
      setEntries(rosterForReport.map(w => ({ id: Date.now() + Math.random(), worker_id: w.worker_id, worker_name: w.worker_name, lines: [{ smr: "", hours: "8", notes: "" }] })));
      setEditingWorkerIds(new Set());
      setGroupWorkers([]);
      // Fetch day hours
      const ids = rosterForReport.map(w => w.worker_id).join(",");
      API.get(`/technician/worker-day-hours?worker_ids=${ids}`).then(r => setWorkerDayHours(r.data.workers || {})).catch(() => setWorkerDayHours({}));
      // Fetch tasks
      API.get(`/technician/site/${selectedSite.project_id}/tasks`).then(r => setAvailableTasks(r.data.tasks || [])).catch(() => setAvailableTasks([]));
      setScreen("report");
    };

    return (
      <div className="p-4 max-w-lg mx-auto space-y-3" data-testid="tech-object">
        {/* Header — compact */}
        <div className="flex items-center gap-3">
          <Button variant="ghost" size="sm" onClick={() => { setScreen("myDay"); setSelectedSite(null); }}><ArrowLeft className="w-4 h-4" /></Button>
          <div className="flex-1 min-w-0">
            <h2 className="text-base font-bold truncate">{selectedSite.name}</h2>
            {fullAddr && <p className="text-[10px] text-muted-foreground truncate">{fullAddr}</p>}
          </div>
        </div>

        {sitePause && <p className="rounded-xl border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-400" data-testid="paused-notice">{sitePause.message}</p>}

        {/* Owner contacts */}
        {(d?.contact_owner?.name || d?.contact_owner?.phone) && (
          <div className="rounded-xl border border-border bg-card/50 px-3 py-2 flex items-center gap-3 text-xs">
            <span className="text-muted-foreground">Собственик:</span>
            <span className="font-medium">{d.contact_owner.name}</span>
            {d.contact_owner.phone && <a href={`tel:${d.contact_owner.phone}`} className="text-primary hover:underline flex items-center gap-1"><Phone className="w-3 h-3" />{d.contact_owner.phone}</a>}
            {d.contact_owner.email && <a href={`mailto:${d.contact_owner.email}`} className="text-primary hover:underline flex items-center gap-1"><Mail className="w-3 h-3" />{d.contact_owner.email}</a>}
          </div>
        )}

        {/* KPI Counters */}
        <div className="grid grid-cols-3 gap-2">
          <div className="rounded-xl border border-border bg-card p-2.5 text-center">
            <p className="text-xl font-bold text-cyan-400">{ct.roster_count || 0}</p>
            <p className="text-[9px] text-muted-foreground">На обекта</p>
          </div>
          <div className="rounded-xl border border-border bg-card p-2.5 text-center">
            <p className="text-xl font-bold text-emerald-400">{ct.reported_workers || 0}</p>
            <p className="text-[9px] text-muted-foreground">Отчетено</p>
          </div>
          <div className="rounded-xl border border-border bg-card p-2.5 text-center">
            <p className="text-xl font-bold text-primary">{ct.reported_hours || 0}<span className="text-sm">ч</span></p>
            <p className="text-[9px] text-muted-foreground">Часове днес</p>
          </div>
        </div>

        {/* ══ ХОРА ДНЕС — постоянен контролен блок ══ */}
        <div className="rounded-2xl border border-border bg-card overflow-hidden">
          <div className="px-4 py-2.5 bg-muted/20 border-b border-border flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Users className="w-4 h-4 text-cyan-400" />
              <span className="text-sm font-semibold">Хора днес</span>
              {rosterWorkers.length > 0 && <Badge variant="outline" className="text-[9px]">{rosterWorkers.length}</Badge>}
            </div>
            <div className="flex items-center gap-1">
              <Button size="sm" variant="ghost" className="h-7 text-xs gap-1" onClick={openPeople}><Plus className="w-3 h-3" />Добави още</Button>
            </div>
          </div>
          <div className="p-3 space-y-1.5">
            {rosterWorkers.length === 0 ? (
              <div className="text-center py-4">
                <p className="text-sm text-muted-foreground mb-2">Няма записани хора за днес</p>
                <Button size="sm" onClick={openPeople}><Plus className="w-4 h-4 mr-1" />Добави хора</Button>
              </div>
            ) : rosterWorkers.map(w => {
              const isPresent = w.status === "Present" || w.status === "Late";
              const isAdmin = w.status === "SickLeave" || w.status === "Leave" || w.status === "Vacation";
              const dayH = w.total_hours || 0;
              const hCls = dayH > 12 ? "text-red-400" : dayH > 8 ? "text-amber-400" : dayH > 0 ? "text-emerald-400" : "text-muted-foreground";
              const hasReport = dayH > 0;
              return (
                <div key={w.worker_id} className="flex items-center gap-2 py-1.5 px-2 rounded-lg hover:bg-muted/10">
                  <div className={`w-2 h-2 rounded-full flex-shrink-0 ${isPresent ? "bg-emerald-500" : isAdmin ? "bg-red-500" : "bg-gray-500"}`} />
                  <span className="text-sm flex-1 truncate">{w.worker_name}</span>
                  {isAdmin && <Badge className="text-[8px] bg-red-500/15 text-red-400">{{ SickLeave: "Болен", Leave: "Отпуск", Vacation: "Отпуск" }[w.status]}</Badge>}
                  {hasReport && <span className={`text-[10px] font-mono ${hCls}`}>{dayH}ч</span>}
                  {!hasReport && isPresent && <span className="text-[9px] text-muted-foreground">—</span>}
                  {hasReport ? <Check className="w-3.5 h-3.5 text-emerald-400 flex-shrink-0" /> : isPresent ? <Clock className="w-3.5 h-3.5 text-muted-foreground flex-shrink-0" /> : null}
                </div>
              );
            })}
          </div>
        </div>

        {/* Action Buttons — 3 columns (Отчет, СМР, Фактура) */}
        <div className="grid grid-cols-3 gap-3">
          <Button onClick={startReport} className="h-16 rounded-2xl flex-col text-xs font-semibold"><FileText className="w-5 h-5 mb-1" />Отчет за деня</Button>
          <Button variant="outline" onClick={() => { setQSmr(""); setQuickScreen("quickSmr"); }} className="h-16 rounded-2xl flex-col text-xs"><AlertTriangle className="w-5 h-5 mb-1 text-orange-400" />Ново СМР</Button>
          <Button variant="outline" data-testid="site-invoice" onClick={() => openPortal(quickLink("invoice", selectedSite?.project_id))} className="h-16 rounded-2xl flex-col text-xs"><Camera className="w-5 h-5 mb-1 text-blue-400" />Снимай фактура</Button>
          <SitePhotoButton projectId={selectedSite?.project_id} allowed={selectedSite?.can_upload_photo !== false} />
        </div>

        {/* Чернови за днес — with edit + delete */}
        {existingDrafts.length > 0 && (
          <div className="rounded-2xl border border-amber-500/30 bg-amber-500/5 p-3">
            <p className="text-xs font-semibold text-amber-400 mb-2">Чернови за днес ({existingDrafts.length})</p>
            {existingDrafts.slice(0, 10).map(dd => (
              <div key={dd.id} className="flex items-center gap-2 py-1.5">
                <div className="flex-1 min-w-0">
                  <p className="text-xs text-foreground truncate">{dd.smr_type || "—"}</p>
                  <p className="text-[10px] text-muted-foreground">{dd.worker_name} · {dd.hours}ч{dd.notes ? ` · ${dd.notes}` : ""}</p>
                </div>
                <Button variant="ghost" size="sm" className="h-6 w-6 p-0" onClick={() => setEditDraft({ id: dd.id, smr_type: dd.smr_type || "", hours: dd.hours || 0, notes: dd.notes || "" })}><Pencil className="w-3 h-3" /></Button>
                <Button variant="ghost" size="sm" className="h-6 w-6 p-0" onClick={async () => {
                  if (!window.confirm(`Изтрий чернова: ${dd.worker_name} — ${dd.smr_type} — ${dd.hours}ч?`)) return;
                  try {
                    await API.delete(`/technician/draft/${dd.id}`);
                    toast.success("Черновата е изтрита");
                    const [draftsRes, detailRes] = await Promise.all([
                      API.get(`/technician/site/${selectedSite.project_id}/my-drafts`),
                      API.get(`/technician/site/${selectedSite.project_id}/detail`),
                    ]);
                    setExistingDrafts(draftsRes.data.items || []);
                    setSiteDetail(detailRes.data);
                  } catch (err) { toast.error(err.response?.data?.detail || "Грешка"); }
                }}><Trash2 className="w-3 h-3 text-red-400" /></Button>
              </div>
            ))}
          </div>
        )}

        {/* Edit Draft Modal */}
        {editDraft && (
          <div className="fixed inset-0 z-50 bg-background/80 backdrop-blur-sm flex items-end justify-center" onClick={() => !editSaving && setEditDraft(null)}>
            <div className="w-full max-w-lg bg-card border-t border-border rounded-t-2xl p-4 space-y-4" onClick={e => e.stopPropagation()}>
              <h3 className="font-bold text-base">Редакция на чернова</h3>
              <div className="space-y-3">
                <div>
                  <label className="text-xs text-muted-foreground mb-1 block">Дейност</label>
                  <Input value={editDraft.smr_type} onChange={e => setEditDraft(prev => ({ ...prev, smr_type: e.target.value }))} className="h-11" />
                </div>
                <div>
                  <label className="text-xs text-muted-foreground mb-1 block">Часове</label>
                  <Input type="number" value={editDraft.hours} onChange={e => setEditDraft(prev => ({ ...prev, hours: e.target.value }))} className="h-11" min="0" max="24" step="0.5" />
                </div>
                <div>
                  <label className="text-xs text-muted-foreground mb-1 block">Бележка</label>
                  <Input value={editDraft.notes} onChange={e => setEditDraft(prev => ({ ...prev, notes: e.target.value }))} className="h-11" />
                </div>
              </div>
              <div className="flex gap-3">
                <Button variant="outline" onClick={() => setEditDraft(null)} disabled={editSaving} className="flex-1 h-12 rounded-xl">Отказ</Button>
                <Button onClick={async () => {
                  setEditSaving(true);
                  try {
                    const saved = await sendLabor((extra) => API.put(`/technician/draft/${editDraft.id}`, {
                      smr_type: editDraft.smr_type,
                      hours: parseFloat(editDraft.hours) || 0,
                      notes: editDraft.notes,
                      ...extra,
                    }), t, { ask: askSiteReason });
                    if (!saved) return;
                    toast.success("Черновата е обновена");
                    setEditDraft(null);
                    const [draftsRes, detailRes] = await Promise.all([
                      API.get(`/technician/site/${selectedSite.project_id}/my-drafts`),
                      API.get(`/technician/site/${selectedSite.project_id}/detail`),
                    ]);
                    setExistingDrafts(draftsRes.data.items || []);
                    setSiteDetail(detailRes.data);
                  } catch (err) { toast.error(apiErrorText(err, "Грешка")); }
                  finally { setEditSaving(false); }
                }} disabled={editSaving} className="flex-1 h-12 rounded-xl bg-emerald-600 hover:bg-emerald-700">
                  {editSaving ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : null}Запази
                </Button>
              </div>
            </div>
          </div>
        )}
      </div>
    );
  }

  // ════════════════════════════════════════════════════════════
  // PEOPLE — ЕДИНСТВЕН ДНЕВЕН СПИСЪК
  // Save е единствената точка на commit. Всичко преди Save е local staging.
  // ════════════════════════════════════════════════════════════
  if (screen === "people") {
    // === Auto-save helper ===
    const saveRoster = async (workers) => {
      const payload = workers.map(w => ({ worker_id: w.worker_id, worker_name: w.worker_name, status: "Present" }));
      const url = `/technician/site/${selectedSite.project_id}/attendance`;
      let saved;
      // Р203: a new person on a paused object needs a reason
      const post = (more) => sendWithPauseReason((extra) => API.post(url, { workers: payload, ...more, ...extra }), siteReason, askSiteReason);
      try {
        saved = await post({});
      } catch (err) {
        // FG-665: removing someone else's entry needs a reason — ask for it and send it
        const d = err && err.response && err.response.data && err.response.data.detail;
        if (!(err.response && err.response.status === 422 && d && d.error_code === "REASON_REQUIRED")) throw err;
        const reason = askRemovalReason();
        if (!reason) return false;
        saved = await post({ removal_reason: reason });
      }
      if (!saved) return false;
      setRosterRefused((saved && saved.data && saved.data.refused) || []);
      try {
        const [detailRes, draftsRes] = await Promise.all([
          API.get(`/technician/site/${selectedSite.project_id}/detail`),
          API.get(`/technician/site/${selectedSite.project_id}/my-drafts`),
        ]);
        setSiteDetail(detailRes.data);
        setExistingDrafts(draftsRes.data.items || []);
      } catch {}
      return true;
    };
    // the list on the screen stays as it was when nothing was saved (no reason, or an error)
    const addAndSave = async (newList) => {
      const before = enrichedRoster;
      setEnrichedRoster(newList);
      let saved = false;
      try { saved = await saveRoster(newList); } catch (err) { toast.error(apiErrorText(err)); }
      if (!saved) setEnrichedRoster(before);
      return saved;
    };

    // === Actions (each auto-saves) ===
    const removeWorker = async (workerId) => {
      try {
        const check = await API.post(`/technician/site/${selectedSite.project_id}/check-remove-worker`, { worker_id: workerId });
        const d = check.data;
        if (d.submitted_count > 0 || d.approved_count > 0) {
          toast.error("Не може — работникът има подаден/одобрен отчет");
          return;
        }
        if (d.draft_count > 0) {
          if (!window.confirm(`Работникът има ${d.draft_count} чернови. Изтрий ги и продължи?`)) return;
          await API.post(`/technician/site/${selectedSite.project_id}/remove-worker-with-drafts`, { worker_id: workerId });
        }
      } catch {}
      const newList = enrichedRoster.filter(r => r.worker_id !== workerId);
      setEnrichedRoster(newList);
      await saveRoster(newList);
      toast.success("Махнат от списъка");
    };

    const addFromShortlist = async (w) => {
      if (enrichedRoster.some(r => r.worker_id === w.worker_id)) return;
      const newList = [...enrichedRoster, { worker_id: w.worker_id, worker_name: w.worker_name, avatar_url: w.avatar_url || null, position: w.position || "", status: "Present" }];
      if (await addAndSave(newList)) toast.success("Добавен в списъка");
    };

    const addFromPicker = async () => {
      if (!selectedToAdd.length) return;
      const existing = new Set(enrichedRoster.map(r => r.worker_id));
      const toAdd = selectedToAdd.filter(wid => !existing.has(wid)).map(wid => {
        const p = availablePeople.find(a => a.worker_id === wid);
        return { worker_id: wid, worker_name: p?.worker_name || "", avatar_url: p?.avatar_url || null, position: p?.position || "", status: "Present" };
      });
      const newList = [...enrichedRoster, ...toAdd];
      setSelectedToAdd([]);
      setShowAddPeople(false);
      if (await addAndSave(newList)) toast.success(`${toAdd.length} добавени`);
    };

    const todayStr = new Date().toLocaleDateString("bg-BG", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    const dailyIds = new Set(enrichedRoster.map(w => w.worker_id));
    const refusedWorkerName = (wid) => ((enrichedRoster.find(w => w.worker_id === wid) || {}).worker_name) || wid;
    const shortlistFiltered = siteWorkers.filter(w => w.is_active && !dailyIds.has(w.worker_id));
    const allShownIds = new Set([...dailyIds, ...shortlistFiltered.map(w => w.worker_id)]);

    return (
      <div className="p-4 max-w-lg mx-auto space-y-4" data-testid="tech-people">
        {rosterRefused.length > 0 && (
          <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-300" role="alert" data-testid="roster-refused">
            {rosterRefused.map((r) => (
              <p key={r.worker_id} data-testid="roster-refused-item">
                {refusedWorkerName(r.worker_id)} не е премахнат: {refusedReasonText(r)}
              </p>
            ))}
          </div>
        )}
        {/* Header */}
        <div className="flex items-center gap-3">
          <Button variant="ghost" size="sm" onClick={() => setScreen("object")}><ArrowLeft className="w-4 h-4" /></Button>
          <div className="flex-1">
            <h2 className="font-bold">Хора на обекта днес</h2>
            <p className="text-xs text-muted-foreground">{selectedSite?.name}</p>
          </div>
          <Button size="sm" onClick={() => { setSelectedToAdd([]); setPickerSearch(""); setPickerFilter("all"); setShowAddPeople(true); }}><Plus className="w-4 h-4 mr-1" />{t("technician.add")}</Button>
        </div>

        {/* Stats bar */}
        <div className="rounded-xl border border-border bg-card/50 p-3">
          <p className="text-xs font-semibold text-white mb-1">{todayStr}</p>
          <div className="flex items-center gap-4">
            <div className="text-center"><p className="text-lg font-bold text-emerald-400">{enrichedRoster.length}</p><p className="text-[9px] text-muted-foreground">На работа</p></div>
          </div>
        </div>

        {/* Worker list */}
        {enrichedRoster.length === 0 ? (
          <p className="text-center py-8 text-muted-foreground text-sm">Няма хора в списъка. Добавете от „+ Добави" или отдолу.</p>
        ) : (
          <div className="space-y-2">
            {enrichedRoster.map(w => {
              const isAdmin = w.status === "SickLeave" || w.status === "Leave" || w.status === "Vacation";
              return (
                <div key={w.worker_id} className={`flex items-center gap-3 p-3 rounded-2xl border-2 bg-card ${isAdmin ? "border-red-500/30 bg-red-500/5" : "border-emerald-500/40"}`}>
                  {w.avatar_url ? <img src={`${process.env.REACT_APP_BACKEND_URL}${w.avatar_url}`} className="w-10 h-10 rounded-full object-cover" alt="" onError={e => e.target.style.display = "none"} /> : (
                    <div className="w-10 h-10 rounded-full bg-primary/20 flex items-center justify-center text-xs font-bold text-primary">{(w.worker_name || "?").split(" ").map(n => n[0]).join("").slice(0, 2)}</div>
                  )}
                  <div className="flex-1 min-w-0">
                    <p className="font-medium text-sm truncate">{w.worker_name}</p>
                    <p className="text-[10px] text-muted-foreground">{w.position || "Работник"}</p>
                  </div>
                  {isAdmin ? (
                    <Badge className="text-[10px] bg-red-500/20 text-red-400 border-red-500/30">{{ SickLeave: "Болен", Leave: "Отпуск", Vacation: "Отпуск" }[w.status]}</Badge>
                  ) : (
                    <Button variant="ghost" size="sm" onClick={() => removeWorker(w.worker_id)}><Trash2 className="w-4 h-4 text-red-400" /></Button>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {/* Shortlist */}
        {shortlistFiltered.length > 0 && (
          <div className="mt-6 pt-4 border-t border-border/50 space-y-2">
            <p className="text-xs text-muted-foreground font-semibold">Работили преди на обекта ({shortlistFiltered.length})</p>
            {shortlistFiltered.slice(0, 8).map(w => (
              <div key={w.worker_id} className="flex items-center gap-3 p-2.5 rounded-xl border border-dashed border-border bg-card/30">
                {w.avatar_url ? <img src={`${process.env.REACT_APP_BACKEND_URL}${w.avatar_url}`} className="w-8 h-8 rounded-full object-cover" alt="" onError={e => e.target.style.display = "none"} /> : (
                  <div className="w-8 h-8 rounded-full bg-muted flex items-center justify-center text-[10px] font-bold">{(w.worker_name || "?").split(" ").map(n => n[0]).join("").slice(0, 2)}</div>
                )}
                <div className="flex-1 min-w-0">
                  <p className="text-sm truncate">{w.worker_name}</p>
                  <p className="text-[9px] text-muted-foreground">{w.position || "—"} · {w.days_count}д</p>
                </div>
                <Button size="sm" variant="outline" className="h-7 text-[10px]" onClick={() => addFromShortlist(w)}>+ Днес</Button>
              </div>
            ))}
          </div>
        )}

        {/* === + ДОБАВИ МОДАЛ (само останалите) === */}
        {showAddPeople && (() => {
          const pickerList = availablePeople.filter(p => !allShownIds.has(p.worker_id));
          const filtered = pickerList.filter(p => {
            if (pickerSearch) {
              const q = pickerSearch.toLowerCase();
              if (!((p.worker_name || "").toLowerCase().includes(q) || (p.position || "").toLowerCase().includes(q))) return false;
            }
            if (pickerFilter && pickerFilter !== "all") {
              if ((p.position || "").toLowerCase() !== pickerFilter.toLowerCase()) return false;
            }
            return true;
          });
          const positions = [...new Set(pickerList.map(p => p.position).filter(Boolean))].sort();

          return (
            <div className="fixed inset-0 z-50 bg-background/80 backdrop-blur-sm flex items-end justify-center">
              <div className="w-full max-w-lg bg-card border-t border-border rounded-t-2xl p-4 max-h-[85vh] flex flex-col">
                <div className="flex items-center justify-between mb-3">
                  <h3 className="font-bold">Добави от Персонал</h3>
                  <Button variant="ghost" size="sm" onClick={() => setShowAddPeople(false)}>✕</Button>
                </div>
                <Input value={pickerSearch} onChange={e => setPickerSearch(e.target.value)} placeholder="Търси..." className="h-11 mb-2" />
                {positions.length > 0 && (
                  <div className="flex gap-1.5 overflow-x-auto pb-2 mb-2">
                    <button onClick={() => setPickerFilter("all")} className={`px-3 py-1.5 rounded-full text-xs whitespace-nowrap border ${!pickerFilter || pickerFilter === "all" ? "bg-primary text-primary-foreground border-primary" : "border-border text-muted-foreground"}`}>Всички</button>
                    {positions.map(pos => (
                      <button key={pos} onClick={() => setPickerFilter(pos)} className={`px-3 py-1.5 rounded-full text-xs whitespace-nowrap border ${pickerFilter === pos ? "bg-primary text-primary-foreground border-primary" : "border-border text-muted-foreground"}`}>{pos}</button>
                    ))}
                  </div>
                )}
                <div className="flex-1 overflow-y-auto space-y-2">
                  {filtered.length === 0 ? <p className="text-center py-8 text-muted-foreground text-sm">Няма повече служители за добавяне</p> : (
                    filtered.map(p => (
                      <label key={p.worker_id} className={`flex items-center gap-3 p-3 rounded-xl border cursor-pointer ${selectedToAdd.includes(p.worker_id) ? "border-primary bg-primary/5" : "border-border"}`}>
                        <Checkbox checked={selectedToAdd.includes(p.worker_id)} onCheckedChange={c => setSelectedToAdd(prev => c ? [...prev, p.worker_id] : prev.filter(id => id !== p.worker_id))} />
                        {p.avatar_url ? <img src={`${process.env.REACT_APP_BACKEND_URL}${p.avatar_url}`} className="w-10 h-10 rounded-full object-cover" alt="" /> : (
                          <div className="w-10 h-10 rounded-full bg-muted flex items-center justify-center text-xs font-bold">{(p.worker_name || "?").split(" ").map(n => n[0]).join("").slice(0, 2)}</div>
                        )}
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium truncate">{p.worker_name}</p>
                          <p className="text-[10px] text-muted-foreground">{p.position || "—"}</p>
                        </div>
                      </label>
                    ))
                  )}
                </div>
                {selectedToAdd.length > 0 && (
                  <Button onClick={addFromPicker} className="w-full h-14 text-lg rounded-2xl mt-3"><Plus className="w-5 h-5 mr-2" />Добави ({selectedToAdd.length})</Button>
                )}
              </div>
            </div>
          );
        })()}
      </div>
    );
  } // end screen === "people"

  // ════════════════════════════════════════════════════════════
  // ROSTER
  // ════════════════════════════════════════════════════════════
  if (screen === "roster") return (
    <div className="p-4 max-w-lg mx-auto space-y-3" data-testid="tech-roster">
      <div className="flex items-center gap-3">
        <Button variant="ghost" size="sm" onClick={() => setScreen("object")}><ArrowLeft className="w-4 h-4" /></Button>
        <div className="flex-1">
          <h2 className="font-bold text-base">Стъпка 1: Кой е на обекта?</h2>
          <p className="text-xs text-muted-foreground">{selectedSite?.name} — {new Date().toLocaleDateString("bg-BG", { day: "numeric", month: "long" })}</p>
        </div>
        <Button size="sm" variant="ghost" className="text-xs" onClick={copyYesterday}><Copy className="w-3.5 h-3.5 mr-1" />{t("technician.copyYesterday")}</Button>
      </div>

      {/* Selected workers — compact */}
      {roster.length > 0 && (
        <div className="space-y-1">
          {roster.map(w => (
            <div key={w.worker_id} className="flex items-center justify-between p-2.5 rounded-xl border border-emerald-500/30 bg-emerald-500/5">
              <span className="text-sm font-medium">{w.worker_name}</span>
              <Button variant="ghost" size="sm" className="h-7 w-7 p-0" onClick={() => toggleWorker(w)}><Trash2 className="w-3.5 h-3.5 text-red-400" /></Button>
            </div>
          ))}
        </div>
      )}

      {/* Available workers — compact toggle list */}
      <p className="text-[10px] text-muted-foreground uppercase tracking-wider">{showAll ? t("technician.allEmployees") : t("technician.recentWorkers")} <button onClick={() => setShowAll(!showAll)} className="text-primary ml-1">{showAll ? "↩ Скорошни" : "Виж всички →"}</button></p>
      <div className="space-y-1">
        {allSugg.filter(w => !isInRoster(w.worker_id)).slice(0, 15).map(w => (
          <button key={w.worker_id} onClick={() => toggleWorker(w)} className="w-full flex items-center justify-between p-2.5 rounded-xl border border-border text-left hover:bg-muted/20 text-sm">
            <span>{w.worker_name}</span>
            <Plus className="w-4 h-4 text-muted-foreground" />
          </button>
        ))}
        {allSugg.filter(w => !isInRoster(w.worker_id)).length === 0 && <p className="text-xs text-muted-foreground py-2">{t("technician.noSuggestions")}</p>}
      </div>

      {/* CTA — dominant */}
      <Button onClick={saveRosterAndContinue} disabled={rosterSaving || !roster.length} className="w-full h-14 text-lg rounded-2xl bg-emerald-600 hover:bg-emerald-700" data-testid="save-roster-btn">
        {rosterSaving ? <Loader2 className="w-5 h-5 mr-2 animate-spin" /> : <Check className="w-5 h-5 mr-2" />}
        Запази и продължи ({roster.length})
      </Button>
    </div>
  );

  // ════════════════════════════════════════════════════════════
  // REPORT
  // ════════════════════════════════════════════════════════════
  if (screen === "report") return (
    <div className="p-4 max-w-lg mx-auto space-y-4" data-testid="tech-report">
      <div className="flex items-center gap-3">
        <Button variant="ghost" size="sm" onClick={() => setScreen("object")}><ArrowLeft className="w-4 h-4" /></Button>
        <div className="flex-1">
          <h2 className="font-bold text-base">Дневен отчет</h2>
          <p className="text-xs text-muted-foreground">{selectedSite?.name} — {new Date().toLocaleDateString("bg-BG", { day: "numeric", month: "long" })}</p>
        </div>
      </div>

      {/* Mode toggle */}
      <div className="flex gap-2">
        <Button variant={reportMode === "person" ? "default" : "outline"} size="sm" onClick={() => setReportMode("person")} className="flex-1 rounded-xl">{t("technician.byPerson")}</Button>
        <Button variant={reportMode === "group" ? "default" : "outline"} size="sm" onClick={() => setReportMode("group")} className="flex-1 rounded-xl">{t("technician.byGroup")}</Button>
      </div>

      {/* MODE A: Per person — styled cards */}
      {reportMode === "person" && (() => {
        // Split into reported vs to-report
        const draftsByWorker = {};
        for (const dd of existingDrafts) {
          if (!draftsByWorker[dd.worker_id]) draftsByWorker[dd.worker_id] = [];
          draftsByWorker[dd.worker_id].push(dd);
        }
        const reportedWorkers = [];
        const toReportEntries = [];
        for (const e of entries) {
          const hasDraft = (draftsByWorker[e.worker_id] || []).length > 0;
          if (hasDraft && !editingWorkerIds.has(e.worker_id)) {
            reportedWorkers.push({ entry: e, drafts: draftsByWorker[e.worker_id] });
          } else {
            toReportEntries.push({ entry: e, isEditing: editingWorkerIds.has(e.worker_id) });
          }
        }

        const renderCard = (e, isEditing) => {
          const dayH = workerDayHours[e.worker_id];
          const savedTotal = dayH ? dayH.total_hours : 0;
          const isCritical = savedTotal > 12;
          const isWarning = savedTotal > 8;
          const accentCls = isEditing ? "border-l-orange-500" : isCritical ? "border-l-red-500" : isWarning ? "border-l-amber-500" : "border-l-slate-600";
          const headerBg = isEditing ? "bg-orange-500/10" : isCritical ? "bg-red-500/8" : isWarning ? "bg-amber-500/8" : "bg-slate-800/60";

          return (
            <div key={e.id} className={`rounded-2xl border border-border bg-card overflow-hidden border-l-4 ${accentCls}`} style={{ marginTop: "12px" }}>
              <div className={`px-4 py-3 ${headerBg} border-b border-border/50 flex items-center gap-3`}>
                <div className="w-9 h-9 rounded-full bg-primary/20 flex items-center justify-center text-[11px] font-bold text-primary flex-shrink-0">
                  {(e.worker_name || "?").split(" ").map(n => n[0]).join("").slice(0, 2)}
                </div>
                <div className="flex-1 min-w-0">
                  <p className="font-semibold text-sm truncate">{e.worker_name}</p>
                  {isEditing && <p className="text-[9px] text-orange-400">{t("technician.editingExisting")}</p>}
                </div>
                {isEditing && (
                  <Button size="sm" variant="ghost" className="h-7 text-xs text-muted-foreground" onClick={() => setEditingWorkerIds(prev => { const n = new Set(prev); n.delete(e.worker_id); return n; })}>{t("common.cancel")}</Button>
                )}
                {savedTotal > 0 && (
                  <span className={`text-[10px] font-mono ${isCritical ? "text-red-400" : isWarning ? "text-amber-400" : "text-emerald-400"}`}>
                    {t("technician.elsewhereLabel")}: {savedTotal}ч
                  </span>
                )}
                {savedTotal === 0 && <span className="text-[10px] text-muted-foreground">Няма отчет</span>}
              </div>
              <div className="p-4 space-y-4">
                {e.lines.map((ln, li) => (
                  <div key={li} className="space-y-2">
                    {availableTasks.length > 0 ? (
                      <Select value={ln.smr || "none"} onValueChange={v => setLine(e.id, li, "smr", v === "none" ? "" : v)}>
                        <SelectTrigger className="h-11 border-blue-500/20 focus:border-blue-500/40"><SelectValue placeholder={t("technician.selectSmr")} /></SelectTrigger>
                        <SelectContent><SelectItem value="none" disabled>{t("technician.selectSmr")}</SelectItem>{availableTasks.map((tk, ti) => <SelectItem key={ti} value={tk.smr_type}>{tk.source === "offer_approved" ? "✓ " : tk.source === "extra_draft" ? "⊕ " : ""}{tk.smr_type}{tk.source_label ? ` (${tk.source_label})` : ""}</SelectItem>)}<SelectItem value="__other">{t("technician.otherSmr")}</SelectItem></SelectContent>
                      </Select>
                    ) : <Input value={ln.smr} onChange={ev => setLine(e.id, li, "smr", ev.target.value)} placeholder={t("technician.smrType")} className="h-11 border-blue-500/20 focus:border-blue-500/40" />}
                    {ln.smr === "__other" && <Input value="" onChange={ev => setLine(e.id, li, "smr", ev.target.value)} placeholder={t("technician.smrType")} className="h-11" autoFocus />}
                    <div className="flex gap-2">
                      <div className="flex-1 relative">
                        <Input type="number" value={ln.hours} onChange={ev => setLine(e.id, li, "hours", ev.target.value)} placeholder="Часове" className="h-11 border-amber-500/20 focus:border-amber-500/40 pl-8" min="0" max="24" step="0.5" />
                        <Clock className="w-3.5 h-3.5 absolute left-2.5 top-3.5 text-amber-500/40" />
                      </div>
                      <Input value={ln.notes} onChange={ev => setLine(e.id, li, "notes", ev.target.value)} placeholder="Бележки" className="h-11 flex-1 border-slate-600/30" />
                      {e.lines.length > 1 && <Button variant="ghost" size="sm" onClick={() => removeLine(e.id, li)} className="h-11 hover:bg-red-500/10"><Trash2 className="w-4 h-4 text-red-400" /></Button>}
                    </div>
                  </div>
                ))}
                <Button variant="outline" size="sm" onClick={() => addLine(e.id)} className="w-full rounded-xl border-dashed border-border/50 text-muted-foreground hover:text-foreground hover:border-primary/30"><Plus className="w-4 h-4 mr-1" />{t("technician.addActivity")}</Button>
              </div>
            </div>
          );
        };

        return (
          <>
            {/* Section 1: To report */}
            {toReportEntries.length > 0 && (
              <div>
                <div className="flex items-center gap-2 mb-1 mt-2">
                  <Pencil className="w-3.5 h-3.5 text-amber-400" />
                  <span className="text-xs font-semibold text-amber-400">{t("technician.toReportSection")} ({toReportEntries.length})</span>
                </div>
                {toReportEntries.map(({ entry, isEditing }) => renderCard(entry, isEditing))}
              </div>
            )}

            {/* Section 2: Already reported */}
            {reportedWorkers.length > 0 && (
              <div className="mt-4">
                <div className="flex items-center gap-2 mb-2">
                  <Check className="w-3.5 h-3.5 text-emerald-400" />
                  <span className="text-xs font-semibold text-emerald-400">{t("technician.alreadyReportedSection")} ({reportedWorkers.length})</span>
                </div>
                <div className="rounded-2xl border border-emerald-500/20 bg-emerald-500/5 divide-y divide-border/30 overflow-hidden">
                  {reportedWorkers.map(({ entry: e, drafts }) => {
                    const totalH = drafts.reduce((s, d) => s + (d.hours || 0), 0);
                    return (
                      <div key={e.worker_id} className="flex items-center gap-3 px-4 py-3">
                        <Check className="w-4 h-4 text-emerald-400 flex-shrink-0" />
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium truncate">{e.worker_name}</p>
                          <p className="text-[10px] text-muted-foreground">{drafts.length === 1 ? (drafts[0].smr_type || "—") : t("technician.activityCount", { n: drafts.length })}</p>
                        </div>
                        <span className="text-sm font-mono font-bold text-emerald-400">{totalH}ч</span>
                        <Button size="sm" variant="ghost" className="h-7 text-xs gap-1" onClick={() => {
                          setEditingWorkerIds(prev => new Set(prev).add(e.worker_id));
                          setEntries(prev => prev.map(en => en.worker_id !== e.worker_id ? en : {
                            ...en,
                            lines: drafts.map(d => ({ smr: d.smr_type || "", hours: String(d.hours || ""), notes: d.notes || "", draft_id: d.id })),
                          }));
                        }}><Pencil className="w-3 h-3" />{t("technician.editReport")}</Button>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        );
      })()}

      {/* MODE B: Group — accumulating day builder */}
      {reportMode === "group" && (() => {
        return (
          <div className="space-y-4">
            {/* Group form */}
            <div className="rounded-2xl border border-border bg-card p-4 space-y-3">
              <p className="text-xs font-semibold text-muted-foreground">Нов групов ред</p>
              {availableTasks.length > 0 ? (
                <Select value={groupSmr || "none"} onValueChange={v => setGroupSmr(v === "none" ? "" : v)}>
                  <SelectTrigger className="h-11 border-blue-500/20"><SelectValue placeholder={t("technician.selectSmr")} /></SelectTrigger>
                  <SelectContent><SelectItem value="none" disabled>{t("technician.selectSmr")}</SelectItem>{availableTasks.map((tk, ti) => <SelectItem key={ti} value={tk.smr_type}>{tk.source === "offer_approved" ? "✓ " : tk.source === "extra_draft" ? "⊕ " : ""}{tk.smr_type}</SelectItem>)}</SelectContent>
                </Select>
              ) : <Input value={groupSmr} onChange={e => setGroupSmr(e.target.value)} placeholder={t("technician.smrType")} className="h-11 border-blue-500/20" />}
              <div className="relative">
                <Input type="number" value={groupHours} onChange={e => setGroupHours(e.target.value)} placeholder="Часове" className="h-11 border-amber-500/20 pl-8" min="0" max="24" step="0.5" />
                <Clock className="w-3.5 h-3.5 absolute left-2.5 top-3.5 text-amber-500/40" />
              </div>
              <Input value={generalNotes} onChange={e => setGeneralNotes(e.target.value)} placeholder="Бележка (по желание)" className="h-11 border-slate-600/30" />
              <p className="text-[10px] text-muted-foreground">{t("technician.selectWorkers")}:</p>
              <div className="space-y-1.5">
                {roster.map(w => {
                  const isSelected = groupWorkers.includes(w.worker_id);
                  const dayH = workerDayHours[w.worker_id];
                  const currentH = dayH ? dayH.total_hours : 0;
                  const newH = parseFloat(groupHours) || 0;
                  const afterH = currentH + (isSelected ? newH : 0);
                  const warnCls = isSelected && afterH > 12 ? "border-red-500/40 bg-red-500/5" : isSelected && afterH > 8 ? "border-amber-500/40 bg-amber-500/5" : isSelected ? "border-emerald-500/30 bg-emerald-500/5" : "border-border";
                  return (
                    <label key={w.worker_id} className={`flex items-center gap-3 p-2.5 rounded-xl border cursor-pointer hover:bg-muted/10 ${warnCls}`}>
                      <Checkbox checked={isSelected} onCheckedChange={(checked) => setGroupWorkers(prev => checked ? [...prev, w.worker_id] : prev.filter(id => id !== w.worker_id))} />
                      <span className="text-sm flex-1">{w.worker_name}</span>
                      {currentH > 0 && <span className="text-[10px] font-mono text-muted-foreground">{currentH}ч</span>}
                      {isSelected && afterH > 8 && <Badge variant="outline" className="text-[8px] text-amber-400 border-amber-500/30">{afterH}ч!</Badge>}
                    </label>
                  );
                })}
              </div>
              <Button
                onClick={() => setScreen("review")}
                disabled={!groupSmr || !groupHours || !groupWorkers.length}
                className="w-full h-12 rounded-xl bg-primary hover:bg-primary/90 text-primary-foreground font-bold disabled:opacity-50 disabled:cursor-not-allowed"
              ><Eye className="w-4 h-4 mr-2" />{t("technician.reviewReport")}</Button>
              {(!groupSmr || !groupWorkers.length) && (
                <p className="text-[11px] text-amber-400/80 text-center -mt-1">{!groupSmr ? "Изберете дейност, за да продължите" : "Изберете поне 1 работник"}</p>
              )}
            </div>
          </div>
        );
      })()}

      {/* Notes + CTA only for individual mode */}
      {reportMode === "person" && (
        <>
          <Textarea value={generalNotes} onChange={e => setGeneralNotes(e.target.value)} placeholder={t("technician.generalNotes")} className="min-h-[60px] border-slate-600/30" />
          <Button onClick={() => setScreen("review")} className="w-full h-14 text-lg rounded-2xl bg-primary hover:bg-primary/90 text-primary-foreground font-bold shadow-lg"><Eye className="w-5 h-5 mr-2" />{t("technician.reviewReport")}</Button>
        </>
      )}
    </div>
  );

  // ════════════════════════════════════════════════════════════
  // REVIEW (with overtime breakdown)
  // ════════════════════════════════════════════════════════════
  if (screen === "review") {
    const NORMAL_DAY = 8;
    // Group payload by worker
    const workerMap = {};
    for (const p of payload) {
      if (!workerMap[p.worker_id]) workerMap[p.worker_id] = { worker_id: p.worker_id, name: p.worker_name, lines: [], total: 0 };
      workerMap[p.worker_id].lines.push(p);
      workerMap[p.worker_id].total += p.hours;
    }
    const workers = Object.values(workerMap);
    const totalHours = workers.reduce((s, w) => s + w.total, 0);
    const totalNormal = workers.reduce((s, w) => s + Math.min(w.total, NORMAL_DAY), 0);
    const totalOvertime = workers.reduce((s, w) => s + Math.max(0, w.total - NORMAL_DAY), 0);
    const overtimeCount = workers.filter(w => w.total > NORMAL_DAY).length;

    return (
      <div className="p-4 max-w-lg mx-auto space-y-4" data-testid="tech-review">
        <div className="flex items-center gap-3">
          <Button variant="ghost" size="sm" onClick={() => setScreen("report")} data-testid="review-back-btn"><ArrowLeft className="w-4 h-4" /></Button>
          <h2 className="font-bold">{t("technician.step3Review")}</h2>
        </div>

        {/* Overtime Warning */}
        {overtimeCount > 0 && (
          <div className="rounded-2xl border border-amber-500/40 bg-amber-500/10 p-4 flex items-start gap-3" data-testid="overtime-warning">
            <AlertTriangle className="w-5 h-5 text-amber-400 flex-shrink-0 mt-0.5" />
            <div>
              <p className="font-semibold text-sm text-amber-300">{t("technician.overtimeWarning", { count: overtimeCount })}</p>
              <p className="text-xs text-amber-400/70 mt-0.5">{t("technician.overtimeNote")}</p>
            </div>
          </div>
        )}

        {/* Day Summary */}
        <div className="rounded-2xl border border-border bg-card p-4" data-testid="day-summary">
          <p className="text-xs text-muted-foreground font-semibold uppercase tracking-wider mb-3">{t("technician.daySummary")}</p>
          <div className="grid grid-cols-2 gap-3">
            <div className="rounded-xl bg-muted/30 p-3 text-center">
              <p className="text-2xl font-bold">{workers.length}</p>
              <p className="text-[10px] text-muted-foreground">{t("technician.totalPeople")}</p>
            </div>
            <div className="rounded-xl bg-muted/30 p-3 text-center">
              <p className="text-2xl font-bold font-mono">{totalHours}<span className="text-sm text-muted-foreground">ч</span></p>
              <p className="text-[10px] text-muted-foreground">{t("technician.totalHours")}</p>
            </div>
            <div className="rounded-xl bg-emerald-500/10 border border-emerald-500/20 p-3 text-center">
              <p className="text-2xl font-bold font-mono text-emerald-400">{totalNormal}<span className="text-sm text-emerald-400/60">ч</span></p>
              <p className="text-[10px] text-emerald-400/70">{t("technician.normalHours")}</p>
            </div>
            <div className={`rounded-xl p-3 text-center ${totalOvertime > 0 ? "bg-amber-500/10 border border-amber-500/20" : "bg-muted/30"}`}>
              <p className={`text-2xl font-bold font-mono ${totalOvertime > 0 ? "text-amber-400" : "text-muted-foreground"}`}>{totalOvertime}<span className={`text-sm ${totalOvertime > 0 ? "text-amber-400/60" : "text-muted-foreground/60"}`}>ч</span></p>
              <p className={`text-[10px] ${totalOvertime > 0 ? "text-amber-400/70" : "text-muted-foreground"}`}>{t("technician.overtimeHours")}</p>
            </div>
          </div>
          {overtimeCount > 0 && (
            <p className="text-[10px] text-amber-400/60 text-center mt-2">{overtimeCount} {t("technician.withOvertime")}</p>
          )}
        </div>

        {/* Per-worker cards */}
        {workers.map((w, wi) => {
          const normal = Math.min(w.total, NORMAL_DAY);
          const overtime = Math.max(0, w.total - NORMAL_DAY);
          return (
            <div key={wi} className="rounded-2xl border border-border bg-card overflow-hidden" data-testid={`review-worker-${wi}`}>
              <div className="p-4 flex items-center justify-between">
                <div className="flex items-center gap-2 min-w-0">
                  <div className="w-8 h-8 rounded-full bg-primary/20 flex items-center justify-center text-xs font-bold text-primary flex-shrink-0">
                    {w.name.split(" ").map(n => n[0]).join("").slice(0, 2)}
                  </div>
                  <div className="min-w-0">
                    <p className="font-semibold text-sm truncate">{w.name}</p>
                    <p className="text-[10px] text-muted-foreground">{w.lines.length} {t("technician.workerActivities")}</p>
                  </div>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <span className="font-mono font-bold text-sm">{w.total}ч</span>
                  {overtime > 0 && <Badge className="bg-amber-500/20 text-amber-400 border-amber-500/30 text-[10px]">{t("technician.overtime")}</Badge>}
                </div>
              </div>

              {/* M19.1 — Cross-report warning */}
              {(() => {
                const snap = crossReportSnapshots[w.worker_id];
                const otherH = snap?.total_hours || 0;
                const wouldBe = otherH + w.total;
                if (otherH <= 0 || wouldBe <= NORMAL_DAY) return null;
                const isCrit = wouldBe > 12;
                const bd = snap?.projects_breakdown || [];
                return (
                  <div className={`mx-4 mb-2 rounded-lg border p-2 text-[11px] ${isCrit ? "bg-red-500/10 border-red-500/30 text-red-300" : "bg-amber-500/10 border-amber-500/30 text-amber-300"}`} data-testid={`review-cross-warn-${wi}`}>
                    <div className="flex items-center gap-1.5 font-semibold">
                      <AlertTriangle className="w-3 h-3 flex-shrink-0" />
                      <span>Общо {wouldBe.toFixed(1)}ч за деня (с други отчети)</span>
                    </div>
                    {bd.length > 0 && <p className="mt-0.5 opacity-90">Други ({otherH.toFixed(1)}ч): {bd.map(p => `${p.hours}ч ${p.project_name || p.project_code || "—"}`).join(" · ")}</p>}
                  </div>
                );
              })()}

              {/* Hours bar */}
              <div className="px-4 pb-2 flex gap-3 text-[10px]">
                <span className="text-emerald-400">{t("technician.normalHours")}: {normal}ч</span>
                {overtime > 0 && <span className="text-amber-400">{t("technician.overtimeHours")}: +{overtime}ч</span>}
              </div>
              {/* Activity lines */}
              <div className="border-t border-border/50">
                {w.lines.map((ln, li) => (
                  <div key={li} className="px-4 py-2 flex items-center justify-between text-sm border-b border-border/30 last:border-0">
                    <div className="min-w-0 flex-1">
                      <span className="text-foreground">{ln.smr_type}</span>
                      {ln.notes && <p className="text-[10px] text-muted-foreground truncate">{ln.notes}</p>}
                    </div>
                    <span className={`font-mono text-xs flex-shrink-0 ml-2 ${ln.hours > NORMAL_DAY ? "text-amber-400" : ""}`}>{ln.hours}ч</span>
                  </div>
                ))}
              </div>
            </div>
          );
        })}

        {/* General notes */}
        {generalNotes && (
          <div className="rounded-2xl border border-border bg-card p-4">
            <p className="text-xs text-muted-foreground mb-1">{t("technician.generalNotes")}</p>
            <p className="text-sm">{generalNotes}</p>
          </div>
        )}

        <div className="flex gap-3">
          <Button variant="outline" onClick={() => setScreen("report")} className="flex-1 h-14 rounded-2xl" data-testid="review-edit-btn"><Pencil className="w-4 h-4 mr-2" />{t("technician.back")}</Button>
          <Button onClick={handleSubmit} disabled={submitting} className="flex-1 h-14 rounded-2xl text-lg" data-testid="review-submit-btn">
            {submitting ? <Loader2 className="w-5 h-5 mr-2 animate-spin" /> : <Save className="w-5 h-5 mr-2" />}{t("technician.saveReport")}
          </Button>
        </div>
      </div>
    );
  }

  return null;
}
