import { useEffect, useState, useCallback } from "react";
import { useAuth } from "@/contexts/AuthContext";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { sendOrQueue, STATUS } from "@/lib/offline";
import { apiErrorText } from "@/lib/laborConflict";
import { askPauseReason, pausedToday, PRESENT, sendWithPauseReason } from "@/lib/pausedObject";
import { formatDate, formatTime } from "@/lib/i18nUtils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  CheckCircle2,
  XCircle,
  Clock,
  ThermometerSun,
  Palmtree,
  AlertTriangle,
  Loader2,
  CalendarDays,
  FileText,
  ArrowRight,
} from "lucide-react";

const STATUS_CONFIG = {
  Present: { icon: CheckCircle2, color: "text-emerald-400", bg: "bg-emerald-500/20 border-emerald-500/40 hover:bg-emerald-500/30", labelKey: "myDay.imAtWork" },
  Absent: { icon: XCircle, color: "text-red-400", bg: "bg-red-500/20 border-red-500/40 hover:bg-red-500/30", labelKey: "attendance.absent" },
  Late: { icon: Clock, color: "text-amber-400", bg: "bg-amber-500/20 border-amber-500/40", labelKey: "attendance.late" },
  SickLeave: { icon: ThermometerSun, color: "text-orange-400", bg: "bg-orange-500/20 border-orange-500/40 hover:bg-orange-500/30", labelKey: "myDay.sickLeave" },
  Vacation: { icon: Palmtree, color: "text-cyan-400", bg: "bg-cyan-500/20 border-cyan-500/40 hover:bg-cyan-500/30", labelKey: "myDay.vacation" },
};

export default function MyDayPage() {
  const { t, i18n } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [marking, setMarking] = useState(false);
  const [queuedMessage, setQueuedMessage] = useState(null);
  const [note, setNote] = useState("");
  const [selectedProject, setSelectedProject] = useState("");

  const fetchToday = useCallback(async () => {
    try {
      const attRes = await API.get("/attendance/my-today");
      setData(attRes.data);
      if (attRes.data.active_projects?.length === 1) {
        setSelectedProject(attRes.data.active_projects[0].id);
      }
    } catch (err) {
      console.error(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { fetchToday(); }, [fetchToday]);

  const handleMark = async (status) => {
    // Р203: a paused object — the warning and the reason before the mark is sent (or queued)
    const paused = PRESENT.includes(status) ? data?.active_projects?.find((p) => p.id === selectedProject)?.paused : null;
    const ask = askPauseReason(t);
    const reason = pausedToday(paused) ? ask(paused.message) : null;
    if (pausedToday(paused) && !reason) return;
    setMarking(true);
    try {
      // PWA-02: without a connection (and the offline queue on) the mark stays on the phone.
      const r = await sendWithPauseReason((extra) => sendOrQueue({
        opType: "attendance.mark",
        projectId: selectedProject || null,
        payload: { project_id: selectedProject || null, status, note, ...extra },
        send: () => API.post("/attendance/mark", { project_id: selectedProject || null, status, note, source: "Web", ...extra }),
      }), reason, ask);
      if (!r) return;
      if (r.queued) {
        setQueuedMessage(STATUS.saved);
      } else {
        await fetchToday();
      }
      setNote("");
    } catch (err) {
      alert(apiErrorText(err, t("toast.errorOccurred")));
    } finally {
      setMarking(false);
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center h-full">
        <div className="w-8 h-8 border-2 border-primary border-t-transparent rounded-full animate-spin" />
      </div>
    );
  }

  const alreadyMarked = data?.entry != null;
  const pastDeadline = data?.past_deadline;
  const activeProjects = data?.active_projects || [];

  return (
    <div className="p-6 max-w-[480px] mx-auto" data-testid="my-day-page">
      {/* Date header */}
      <div className="text-center mb-8">
        <div className="flex items-center justify-center gap-2 mb-2">
          <CalendarDays className="w-5 h-5 text-primary" />
          <h1 className="text-xl font-bold text-foreground">{t("attendance.myDay")}</h1>
        </div>
        <p className="text-lg text-muted-foreground">{formatDate(new Date(), i18n.language, { weekday: "long", year: "numeric", month: "long", day: "numeric" })}</p>
        <p className="text-xs text-muted-foreground mt-1">
          {user?.first_name} {user?.last_name} &middot; {user?.role ? t(`users.roles.${user.role.toLowerCase()}`, user.role) : ""}
        </p>
      </div>

      {/* Late Warning */}
      {pastDeadline && !alreadyMarked && (
        <div className="flex items-center gap-3 p-4 rounded-xl bg-amber-500/10 border border-amber-500/30 mb-6" data-testid="late-warning">
          <AlertTriangle className="w-5 h-5 text-amber-400 flex-shrink-0" />
          <div>
            <p className="text-sm font-medium text-amber-400">{t("myDay.pastDeadline")} ({data?.deadline})</p>
            <p className="text-xs text-muted-foreground">{t("myDay.markedAsLate")}</p>
          </div>
        </div>
      )}

      {/* Already Marked */}
      {alreadyMarked ? (
        <div className="rounded-xl border border-border bg-card p-6 text-center mb-6" data-testid="attendance-already-marked">
          {(() => {
            const cfg = STATUS_CONFIG[data.entry.status] || STATUS_CONFIG.Present;
            const Icon = cfg.icon;
            return (
              <>
                <div className={`w-16 h-16 rounded-full ${cfg.bg} border flex items-center justify-center mx-auto mb-4`}>
                  <Icon className={`w-8 h-8 ${cfg.color}`} />
                </div>
                <h2 className="text-lg font-bold text-foreground mb-1">{t("myDay.attendanceRecorded")}</h2>
                <Badge variant="outline" className={`text-sm mb-2 ${cfg.bg} ${cfg.color}`}>{t(`attendance.statusLabels.${data.entry.status.toLowerCase()}`, data.entry.status)}</Badge>
                <p className="text-xs text-muted-foreground">
                  {t("myDay.markedAt")} {formatTime(data.entry.marked_at, i18n.language)}
                </p>
                {data.entry.note && (
                  <p className="text-sm text-muted-foreground mt-3 italic">"{data.entry.note}"</p>
                )}
                {/* FG-647: one entry per object (FLOW-013 — a person may be on two objects) */}
                {(data.entries || []).length > 1 && (
                  <ul className="mt-4 space-y-1 text-sm text-left" data-testid="attendance-entries">
                    {data.entries.map((e) => (
                      <li key={e.id} className="flex justify-between gap-3 rounded-lg border border-border px-3 py-2">
                        <span className="text-foreground">{e.project_name || e.project_code || e.project_id || "—"}</span>
                        <span className="text-muted-foreground">{t(`attendance.statusLabels.${(e.status || "").toLowerCase()}`, e.status)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            );
          })()}
        </div>
      ) : (
        <>
          {/* Project Selection */}
          {activeProjects.length > 0 && (
            <div className="mb-6">
              <label className="text-xs text-muted-foreground uppercase tracking-wider mb-2 block">{t("myDay.activeProject")}</label>
              <Select value={selectedProject} onValueChange={setSelectedProject}>
                <SelectTrigger className="bg-card border-border h-12 text-base" data-testid="project-select">
                  <SelectValue placeholder={t("workReports.selectProject")} />
                </SelectTrigger>
                <SelectContent>
                  {activeProjects.map((p) => (
                    <SelectItem key={p.id} value={p.id}>{p.code} - {p.name}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {activeProjects.find((p) => p.id === selectedProject)?.paused && (
                <p className="mt-2 rounded-xl border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-400" data-testid="paused-notice">
                  {activeProjects.find((p) => p.id === selectedProject).paused.message}
                </p>
              )}
            </div>
          )}

          {/* Main Action — Present */}
          <Button
            className="w-full h-20 text-xl font-bold rounded-2xl bg-emerald-600 hover:bg-emerald-700 text-white mb-4 transition-all duration-200 active:scale-[0.98]"
            onClick={() => handleMark("Present")}
            disabled={marking}
            data-testid="mark-present-button"
          >
            {marking ? <Loader2 className="w-6 h-6 animate-spin mr-3" /> : <CheckCircle2 className="w-7 h-7 mr-3" />}
            {pastDeadline ? t("myDay.imAtWorkLate") : t("myDay.imAtWork")}
          </Button>

          {queuedMessage && (
            <p className="mb-4 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm font-medium text-amber-400" data-testid="attendance-queued">
              {queuedMessage} — ще се изпрати, когато има връзка
            </p>
          )}

          {/* Secondary Actions */}
          <div className="grid grid-cols-3 gap-3 mb-6">
            {["Absent", "SickLeave", "Vacation"].map((s) => {
              const cfg = STATUS_CONFIG[s];
              const Icon = cfg.icon;
              return (
                <button
                  key={s}
                  className={`flex flex-col items-center gap-2 p-4 rounded-xl border ${cfg.bg} transition-all duration-200 active:scale-95 disabled:opacity-50`}
                  onClick={() => handleMark(s)}
                  disabled={marking}
                  data-testid={`mark-${s.toLowerCase()}-button`}
                >
                  <Icon className={`w-6 h-6 ${cfg.color}`} />
                  <span className="text-xs font-medium text-foreground">{t(cfg.labelKey)}</span>
                </button>
              );
            })}
          </div>

          {/* Note */}
          <div className="mb-4">
            <Textarea
              placeholder={t("myDay.addNote")}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              className="bg-card border-border min-h-[60px] text-sm"
              data-testid="attendance-note"
            />
          </div>
        </>
      )}

      {/* Р101 / Р189: no clock and no timer — the hours come only from the daily report, which is
          filed on the portal screen (RC90 WP-02). No amounts on this page (Р182, BOT5-02). */}
      <div className="space-y-2" data-testid="work-report-section">
        <Button
          onClick={() => navigate("/portal/report")}
          className="w-full h-14 text-base rounded-xl bg-primary hover:bg-primary/90"
          data-testid="fill-report-button"
        >
          <FileText className="w-5 h-5 mr-2" /> {t("wp02.myDay.report", "Отчет за деня")}
          <ArrowRight className="w-4 h-4 ml-2" />
        </Button>
        <p className="text-center text-xs text-muted-foreground" data-testid="clock-removed-note">Трудът се въвежда в дневния отчет</p>
      </div>
    </div>
  );
}
