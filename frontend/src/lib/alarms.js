/**
 * RC90 WP-16 (FLOW-026) — one place for the alarm levels and for where a notification leads.
 * The server decides who sees an alarm and who may act; here is only how it looks.
 */
import { AlertCircle, AlertOctagon, AlertTriangle, CheckCircle2, EyeOff, Info, OctagonX } from "lucide-react";

/** Highest first — the order on the screens. Mirror of backend services/alarm_rules.py LEVELS. */
export const LEVELS = Object.freeze(["blocking", "critical", "problem", "warning", "info"]);

export const LEVEL_LOOK = Object.freeze({
  blocking: { icon: OctagonX, color: "text-fuchsia-600 dark:text-fuchsia-400", box: "border-fuchsia-500/50 bg-fuchsia-500/10", dot: "bg-fuchsia-600 text-white" },
  critical: { icon: AlertOctagon, color: "text-red-600 dark:text-red-400", box: "border-red-500/40 bg-red-500/10", dot: "bg-red-600 text-white" },
  problem: { icon: AlertCircle, color: "text-orange-600 dark:text-orange-400", box: "border-orange-500/40 bg-orange-500/10", dot: "bg-orange-500 text-black" },
  warning: { icon: AlertTriangle, color: "text-amber-600 dark:text-amber-400", box: "border-amber-500/40 bg-amber-500/10", dot: "bg-amber-500 text-black" },
  info: { icon: Info, color: "text-blue-600 dark:text-blue-400", box: "border-blue-500/30 bg-blue-500/10", dot: "bg-blue-600 text-white" },
});
/** An old or unknown code is „Информация“, as on the server. */
export const levelOf = (code) => (LEVELS.includes(code) ? code : "info");

export const STATUS_ICON = Object.freeze({ resolved: CheckCircle2, ignored: EyeOff });
export const OPEN = Object.freeze(["active", "acknowledged"]);

/** App.js AdminRoute — /alarms opens for these; the others have /portal/problem. */
export const OFFICE_SCREEN_ROLES = Object.freeze(["Owner", "Admin", "SiteManager", "Accountant"]);
export const RULE_ROLES = Object.freeze(["Owner", "Admin"]);

export const alarmScreen = (role, id) => {
  const base = OFFICE_SCREEN_ROLES.includes(role) ? "/alarms" : "/portal/problem";
  return id ? `${base}?alarm=${encodeURIComponent(id)}` : base;
};

const inside = (to) => typeof to === "string" && /^\/(?!\/)/.test(to);

/**
 * The address of the record behind a notification, or null when it has none.
 * `data.link` from the server wins, except where the kind has a screen of its own: the delivery
 * notice of WP-05 carries /deliveries/<id>, an address that is not in the app.
 */
export function notificationTarget(n, role) {
  const type = String((n && n.type) || "");
  const data = (n && n.data) || {};
  const office = OFFICE_SCREEN_ROLES.includes(role);
  if (type === "delivery_to_accept") {                                 // WP-06: opens this very delivery
    const q = [["trip", data.trip_id], ["project", data.project_id]].filter(([, v]) => v);
    return `/portal/delivery${data.trip_id ? `?${q.map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&")}` : ""}`;
  }
  if (inside(data.link)) return data.link;
  if (type === "alarm" || type === "alarm_answer") return alarmScreen(role, data.alarm_id);
  if (type.startsWith("material_")) return "/material-matching";       // FIX-WH-02 (Р126)
  if (type === "ai_calibration_ready") return "/ai-calibration";
  if (type === "MissingAttendance") return "/my-day";
  if (type === "MissingWorkReport") {
    const q = data.project_id ? encodeURIComponent(data.project_id) : "";
    if (office) return `/work-reports/new${q ? `?projectId=${q}` : ""}`;
    return `/portal/report${q ? `?project_id=${q}` : ""}`;             // the office screen sends the field roles away
  }
  if (data.project_id && office) return `/projects/${encodeURIComponent(data.project_id)}`;
  return null;
}

/** „21.12.2026, 14:05“; an unreadable date → „—“. */
export function moment(value) {
  const d = new Date(String(value || ""));
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString("bg-BG", { dateStyle: "short", timeStyle: "short" });
}

/** The server's own words for a refused call; no answer at all → `offline`. */
export function refusal(err, { offline, fallback }) {
  if (!err || !err.response) return offline;
  const d = err.response.data && err.response.data.detail;
  if (typeof d === "string" && d) return d;
  return (d && d.message) || fallback;
}
