/**
 * Р174 (07.12.2026, Крум: „И двата, с друг цвят“) — a reported but not yet approved day.
 *
 * Both calendars (the employee's „Календар“ tab and „Работен календар“) show it in its own
 * colour with „Чака одобрение“. It is shown only: the day, its hours and the overhead are
 * still counted from approved lines alone (Р100).
 */
export const PENDING_STATUSES = ["DRAFT", "SUBMITTED"];
export const PENDING_LABEL = "Чака одобрение";
export const PENDING_COLOR = "bg-yellow-400/30 border border-dashed border-yellow-400";

const up = (s) => String(s || "").toUpperCase();
export const isPendingStatus = (s) => PENDING_STATUSES.includes(up(s));

/** Hover text for a pending day of „Работен календар“: "Чака одобрение: 01406_26.1 · 8ч". */
export function pendingTitle(p) {
  const codes = (p?.project_codes || []).filter(Boolean).join(", ");
  return `${PENDING_LABEL}${codes ? `: ${codes}` : ""} · ${p?.hours ?? 0}ч`;
}

/** A day of GET /employees/{id}/calendar → "pending" | "approved" | null. */
export function dayApproval(day) {
  const reports = day?.reports || [];
  if (reports.some((r) => isPendingStatus(r.status))) return "pending";
  if (reports.some((r) => up(r.status) === "APPROVED")) return "approved";
  return null;
}

/** Month totals of the employee calendar: approved hours and hours still waiting. */
export function hoursByApproval(days) {
  let approved = 0;
  let pending = 0;
  for (const d of days || []) {
    for (const r of d?.reports || []) {
      const h = Number(r.hours) || 0;
      if (up(r.status) === "APPROVED") approved += h;
      else if (isPendingStatus(r.status)) pending += h;
    }
  }
  const r1 = (x) => Math.round(x * 10) / 10;
  return { approved: r1(approved), pending: r1(pending) };
}
