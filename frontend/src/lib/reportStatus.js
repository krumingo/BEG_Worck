// RC90 WP-03: the status of a report row for display only. An old-format day carries
// „DRAFT / SUBMITTED“, a flat labor line „Draft / Submitted / LatePending“ — one label for both.
const LABELS = { DRAFT: "Чернова", SUBMITTED: "Изпратен", APPROVED: "Одобрен", REJECTED: "Отхвърлен", LATEPENDING: "Закъснял — чака офиса" };
const COLORS = {
  DRAFT: "bg-gray-500/15 text-gray-400", SUBMITTED: "bg-blue-500/15 text-blue-400",
  APPROVED: "bg-green-700/30 text-green-300 border-green-600/40", REJECTED: "bg-red-500/15 text-red-400",
  LATEPENDING: "bg-amber-500/15 text-amber-400 border-amber-500/30",
};

export const reportStatusKey = (status) => String(status || "").toUpperCase();

// Never empty: an unknown code is shown as it is.
export function reportStatus(status) {
  const key = reportStatusKey(status);
  return { key, label: LABELS[key] || status || "—", cls: COLORS[key] || "bg-muted text-muted-foreground" };
}
