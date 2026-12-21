/**
 * /notifications — everything sent to the person, newest first. Each row opens its record
 * (lib/alarms.js notificationTarget) and becomes read. RC90 WP-16, FLOW-026.
 */
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ArrowRight, Bell, CalendarCheck, CheckCircle2, FileText, Loader2, Sparkles, Truck } from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { formatDateTime } from "@/lib/i18nUtils";
import { LEVEL_LOOK, levelOf, notificationTarget, refusal } from "@/lib/alarms";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

const LOOK = {
  ai_calibration_ready: { icon: Sparkles, color: "text-violet-500", box: "border-violet-500/20 bg-violet-500/10" },
  MissingAttendance: { icon: CalendarCheck, color: "text-amber-500", box: "border-amber-500/20 bg-amber-500/10" },
  delivery_to_accept: { icon: Truck, color: "text-primary", box: "border-primary/30 bg-primary/5" },
};
const PLAIN = { icon: FileText, color: "text-blue-500", box: "border-blue-500/20 bg-blue-500/10" };
const look = (n) => (n.type === "alarm" ? LEVEL_LOOK[levelOf(n.data && n.data.severity)] : LOOK[n.type] || PLAIN);
const ACTION = { MissingAttendance: "attendance.markAttendance", MissingWorkReport: "workReports.fillReport" };

export default function NotificationsPage() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { user } = useAuth();
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await API.get("/notifications/my?limit=50");
      setRows(res.data.notifications || []);
    } catch (err) {
      setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
    } finally { setLoading(false); }
  }, [t]);
  useEffect(() => { load(); }, [load]);

  const readAll = async () => {
    setError("");
    try {
      await API.post("/notifications/mark-read");
      setRows((prev) => prev.map((n) => ({ ...n, is_read: true })));
    } catch (err) { setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") })); }
  };
  const read = (n) => {
    if (n.is_read) return;
    setRows((prev) => prev.map((x) => (x.id === n.id ? { ...x, is_read: true } : x)));
    API.post(`/notifications/${encodeURIComponent(n.id)}/read`).catch(() => {});
  };
  const unread = rows.filter((n) => !n.is_read).length;

  if (loading && !rows.length) return <div className="flex h-full items-center justify-center py-16"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-hidden /></div>;
  return (
    <div className="mx-auto max-w-[580px] p-4 md:p-6" data-testid="notifications-page">
      <div className="mb-5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2"><Bell className="h-5 w-5 text-primary" aria-hidden /><h1 className="text-xl font-bold text-foreground">{t("notifications.title")}</h1></div>
        {unread > 0 && <Button variant="ghost" size="sm" onClick={readAll} data-testid="mark-all-read"><CheckCircle2 className="mr-1 h-4 w-4" aria-hidden /> {t("notifications.markAllRead")}</Button>}
      </div>
      {error && (
        <div className="mb-4 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm" role="alert" data-testid="notifications-error">
          {error} <button type="button" className="ml-1 font-medium underline" onClick={load}>{t("wp16.retry")}</button>
        </div>
      )}
      {!rows.length ? (!error && (
        <div className="py-16 text-center">
          <Bell className="mx-auto mb-3 h-12 w-12 text-muted-foreground/20" aria-hidden />
          <p className="text-muted-foreground">{t("notifications.noNotificationsYet")}</p>
        </div>
      )) : (
        <div className="space-y-2" data-testid="notifications-list">
          {rows.map((n) => {
            const { icon: Icon, color, box } = look(n);
            const to = notificationTarget(n, user?.role);
            return (
              <div key={n.id} className={`flex items-start gap-3 rounded-xl border p-4 ${n.is_read ? "border-border bg-card" : box}`} data-testid={`notification-${n.id}`}>
                <Icon className={`mt-0.5 h-5 w-5 shrink-0 ${color}`} aria-hidden />
                <div className="min-w-0 flex-1">
                  <div className="mb-1 flex items-center gap-2">
                    <p className="text-sm font-semibold text-foreground">{n.title}</p>
                    {!n.is_read && <Badge className="px-1.5 py-0 text-[10px]">{t("notifications.new")}</Badge>}
                  </div>
                  <p className="mb-2 break-words text-sm text-muted-foreground">{n.message}</p>
                  <div className="flex flex-wrap items-center gap-2">
                    {to && <Button size="sm" variant="outline" onClick={() => { read(n); navigate(to); }} data-testid={`open-${n.id}`}>{t(ACTION[n.type] || "wp16.open")} <ArrowRight className="ml-1 h-3.5 w-3.5" aria-hidden /></Button>}
                    {!to && !n.is_read && <Button size="sm" variant="ghost" onClick={() => read(n)} data-testid={`read-${n.id}`}>{t("notifications.markRead")}</Button>}
                    <span className="text-xs text-muted-foreground">{formatDateTime(n.created_at, i18n.language)}</span>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
