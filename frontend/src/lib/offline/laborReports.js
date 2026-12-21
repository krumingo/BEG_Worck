/**
 * RC90 fix-03c — the reports of the portal in the offline queue (PWA-02): the operations, where
 * each is corrected, and how a record on the phone goes back into its form. Pure functions; the
 * server side is backend/app/services/labor_offline.py. Not imported from lib/portal, because
 * „Моите неизпратени“ and the console read it too.
 */
export const LABOR = Object.freeze({ day: "labor.day_report", team: "labor.team_report", quick: "labor.quick_management" });
export const LABOR_LABELS = Object.freeze({
  [LABOR.day]: "Дневен отчет",
  [LABOR.team]: "Отчет за екипа",
  [LABOR.quick]: "⚡ Управление",
});
const PAGES = { [LABOR.day]: "/portal/report", [LABOR.team]: "/portal/team", [LABOR.quick]: "/portal/management" };

export const isLaborOp = (op) => Object.prototype.hasOwnProperty.call(PAGES, op || "");
/** The form of a refused record, filled with what was written: /portal/report?fix=<local id>. */
export const fixPath = (row) => `${PAGES[row.op_type]}?fix=${encodeURIComponent(row.local_id)}`;

/** The server answered and refused it (not: no connection, not: the office is still deciding). */
export const isRefused = (row) => !!row && row.status === "needs_review" && row.sub !== "late" && !!(row.result && row.result.error_code);
export const canFix = (row) => isLaborOp(row && row.op_type) && isRefused(row);

/** waiting | late | conflict | refused | stuck | synced */
export function laborState(row) {
  if (row.status === "synced") return "synced";
  if (row.status === "conflict") return "conflict";
  if (row.status === "needs_review") return row.sub === "late" ? "late" : isRefused(row) ? "refused" : "stuck";
  return "waiting";
}

const pad = (n) => String(n).padStart(2, "0");
/** The day the report is for: the one chosen in the form, else the day it was written. */
export function dayOf(record, today) {
  const d = new Date(record.captured_at);
  const day = record.payload?.date || `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  return day < today ? day : today;
}

const item = (e) => ({ activity: e.activity || "", hours: Number(e.hours) || 0, notes: e.notes || "", file_ids: e.file_ids || [] });

/** payload of labor.day_report → the blocks of „Моят отчет“. */
export function blocksOf(payload) {
  const blocks = [];
  for (const e of payload?.entries || []) {
    let b = blocks.find((x) => x.project_id === e.project_id);
    if (!b) blocks.push(b = { project_id: e.project_id, items: [] });
    b.items.push(item(e));
  }
  return blocks;
}

/** payload of labor.team_report → the state of „Екип“ (one work per person). */
export function teamOf(payload) {
  const workers = payload?.workers || [];
  const works = workers.map((w) => item({ activity: payload.activity, hours: payload.hours, notes: payload.notes, ...w }));
  const same = works.every((w) => JSON.stringify(w) === JSON.stringify(works[0]));
  return {
    siteId: payload?.project_id || null,
    people: workers.map((w) => ({ worker_id: w.worker_id, worker_name: w.worker_name || "", has_report: false, hours: 0 })),
    same,
    works: works.length ? [works[0]] : [],
    perPerson: Object.fromEntries(workers.map((w, i) => [w.worker_id, [works[i]]])),
  };
}

/** payload of labor.quick_management → { project_id: hours }. */
export const hoursOf = (payload) => Object.fromEntries((payload?.items || []).map((i) => [i.project_id, Number(i.hours) || 0]));

/** One line for the office („Закъснели — чакат офиса“): who, what, how many hours. */
export function summaryOf(op, payload) {
  const p = payload || {};
  if (op === LABOR.team) return (p.workers || []).map((w) => `${w.worker_name || w.worker_id}: ${w.activity || p.activity || ""} ${w.hours || p.hours || 0} ч`).join("; ");
  if (op === LABOR.quick) return (p.items || []).map((i) => `Управление ${i.hours} ч`).join("; ");
  if (op === LABOR.day) return (p.entries || []).map((e) => `${e.activity} ${e.hours} ч`).join("; ");
  return "";
}
