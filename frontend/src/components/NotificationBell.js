/**
 * The bell: the person's own unread notifications (each opens its record) and, for the office,
 * the alarms by level. RC90 WP-16, FLOW-026.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ArrowUpRight, Bell } from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { LEVEL_LOOK, levelOf, LEVELS, notificationTarget, OFFICE_SCREEN_ROLES } from "@/lib/alarms";
import { Button } from "@/components/ui/button";

const EVERY_MS = 60000;

export default function NotificationBell() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { user } = useAuth();
  const office = OFFICE_SCREEN_ROLES.includes(user?.role);
  const [counts, setCounts] = useState({});
  const [unread, setUnread] = useState(0);
  const [notes, setNotes] = useState([]);
  const [open, setOpen] = useState(false);
  const ref = useRef(null);

  const refresh = useCallback(async () => {
    // a call that failed keeps what was shown before
    const [mine, levels] = await Promise.all([
      API.get("/notifications/my?limit=20").catch(() => null),
      office ? API.get("/alarms/count").catch(() => null) : null,
    ]);
    if (mine && mine.data) {
      setNotes((mine.data.notifications || []).filter((n) => !n.is_read).slice(0, 6));
      setUnread(mine.data.unread_count || 0);
    }
    if (levels && levels.data) setCounts(levels.data);
  }, [office]);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, EVERY_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    const away = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    const esc = (e) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, []);

  const go = (to) => { setOpen(false); navigate(to); };
  const openNote = (n) => {
    setNotes((rows) => rows.filter((x) => x.id !== n.id));
    setUnread((x) => Math.max(0, x - 1));
    API.post(`/notifications/${encodeURIComponent(n.id)}/read`).catch(() => {});
    go(notificationTarget(n, user?.role) || "/notifications");
  };

  const serious = LEVELS.filter((l) => l !== "info").reduce((s, l) => s + (counts[l] || 0), 0);
  const top = LEVELS.find((l) => l !== "info" && counts[l] > 0);
  const badge = unread || serious;
  const badgeLook = top ? LEVEL_LOOK[top].dot : "bg-primary text-primary-foreground";

  return (
    <div className="relative" ref={ref}>
      <Button variant="ghost" size="sm" className="relative" aria-expanded={open} aria-label={t("wp16.bell.open", { n: unread })}
        onClick={() => { setOpen(!open); if (!open) refresh(); }} data-testid="notification-bell">
        <Bell className="h-[18px] w-[18px] text-muted-foreground" aria-hidden />
        {badge > 0 && (
          <span className={`absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full px-0.5 text-[10px] font-bold ${badgeLook}`} data-testid="notification-badge">{badge > 9 ? "9+" : badge}</span>
        )}
      </Button>
      {open && (
        <div className="absolute right-0 top-full z-50 mt-2 w-80 max-w-[calc(100vw-1.5rem)] rounded-xl border border-border bg-card shadow-xl" data-testid="alarm-dropdown">
          <p className="border-b border-border px-3 py-2.5 text-sm font-semibold">{t("wp16.bell.title")}</p>
          <div className="max-h-[300px] overflow-y-auto">
            {!notes.length ? <p className="p-4 text-center text-sm text-muted-foreground">{t("wp16.bell.none")}</p> : notes.map((n) => {
              const look = LEVEL_LOOK[levelOf(n.data && n.data.severity)];
              const Icon = n.type === "alarm" ? look.icon : Bell;
              return (
                <button key={n.id} type="button" onClick={() => openNote(n)} data-testid={`bell-note-${n.id}`}
                  className="flex w-full items-start gap-2 border-b border-border/60 px-3 py-2.5 text-left hover:bg-muted/40 focus:outline-none focus-visible:bg-muted">
                  <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${n.type === "alarm" ? look.color : "text-primary"}`} aria-hidden />
                  <span className="min-w-0">
                    <span className="block text-sm font-medium">{n.title}</span>
                    <span className="line-clamp-2 text-xs text-muted-foreground">{n.message}</span>
                  </span>
                </button>
              );
            })}
          </div>
          {office && (
            <button type="button" onClick={() => go("/alarms")} data-testid="bell-alarms" className="flex w-full items-center justify-between gap-2 border-t border-border px-3 py-2.5 text-sm hover:bg-muted/40">
              <span className="font-medium">{t("alarms.title")}</span>
              <span className="flex gap-1.5">
                {LEVELS.filter((l) => counts[l] > 0).map((l) => <span key={l} title={t(`wp16.level.${l}`)} className={`min-w-[20px] rounded-full px-1.5 text-center text-xs font-bold ${LEVEL_LOOK[l].dot}`} data-testid={`bell-count-${l}`}>{counts[l]}</span>)}
                {!counts.total && <span className="text-xs text-muted-foreground">{t("wp16.bell.noAlarms")}</span>}
              </span>
            </button>
          )}
          <button type="button" onClick={() => go("/notifications")} data-testid="bell-all" className="flex w-full items-center justify-center gap-1 border-t border-border p-2.5 text-xs text-primary hover:underline">
            {t("wp16.bell.all")}<ArrowUpRight className="h-3 w-3" aria-hidden />
          </button>
        </div>
      )}
    </div>
  );
}
