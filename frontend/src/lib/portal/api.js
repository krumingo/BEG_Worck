/**
 * RC90 WP-02 — the calls of the portal screens. Reports go ONLY through the WP-03 API
 * (/labor/*, backend/app/routes/labor_reports.py); the old /work-reports and
 * /technician/…/daily-report routes are not used here. Every write carries an Idempotency-Key.
 */
import API from "@/lib/api";
import { createIdempotencyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { laborConflictText, laborConflict } from "@/lib/laborConflict";
import { sendOrQueue } from "@/lib/offline";
import { LABOR } from "@/lib/offline/laborReports";

const get = async (url, params) => (await API.get(url, params ? { params } : undefined)).data;

// ── reads ──────────────────────────────────────────────────────────────────────────────
export const mySites = async () => (await get("/technician/my-sites")).sites || [];
export const siteCard = (id) => get(`/projects/${encodeURIComponent(id)}/site-card`);
export const siteTasks = async (id) => (await get(`/technician/site/${encodeURIComponent(id)}/tasks`)).tasks || [];
export const sitePeople = async (id, date) =>
  (await get(`/daily-reports/project-day-status/${encodeURIComponent(id)}`, date ? { date } : undefined)).employees || [];
export const availablePeople = async (id) =>
  (await get(`/technician/site/${encodeURIComponent(id)}/roster/available`)).available || [];
export const dayHours = async (ids, date) => {
  if (!ids.length) return {};
  return (await get("/technician/worker-day-hours", { worker_ids: ids.join(","), ...(date ? { date } : {}) })).workers || {};
};
export const myHours = (from, to) => get("/my-hours-summary", { date_from: from, date_to: to });
export const pendingCustody = async () => (await get("/assets/custody/my-pending")).items || [];
export const newAlarms = async () => (await get("/alarms/count")).total;
export const personnelToday = () => get("/dashboard/personnel-today");
export const dayReport = (lineId) => get(`/daily-reports/${encodeURIComponent(lineId)}`);

export const PAGE_SIZE = 200;
export const MAX_PAGES = 5;
/** Report lines of a period (no money is read or shown here). → { items, total, partial } */
export async function reportLines(params, maxPages = MAX_PAGES) {
  const items = [];
  let total = 0;
  let pages = 1;
  for (let page = 1; page <= pages && page <= maxPages; page += 1) {
    // eslint-disable-next-line no-await-in-loop
    const d = await get("/all-reports", { ...params, page, page_size: PAGE_SIZE });
    items.push(...(d.items || []));
    total = d.total ?? items.length;
    pages = d.total_pages || 1;
  }
  return { items, total, partial: items.length < total };
}

/** „Закъснял — чака офиса“: the queue has ids only, so the object and person names are added. */
export async function latePending(today) {
  const items = (await get("/labor/late-pending")).items || [];
  if (!items.length) return items;
  const from = items.reduce((m, l) => (l.date && l.date < m ? l.date : m), today);
  const named = await reportLines({ report_status: "LatePending", date_from: from, date_to: today }).catch(() => ({ items: [] }));
  const byId = new Map(named.items.map((l) => [l.id, l]));
  return items.map((l) => ({ ...l, site_name: byId.get(l.id)?.site_name || "", worker_name: l.worker_name || byId.get(l.id)?.worker_name || "" }));
}

// ── writes ─────────────────────────────────────────────────────────────────────────────
const slim = (o) => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== ""));

/**
 * One writer per screen: the same body again (a lost answer) keeps its key, so the server
 * returns what it already wrote; a success takes a new key.
 */
export function createLaborWriter() {
  const holders = new Map();
  // Without a connection the report goes to the offline queue (fix-03c) → { queued: true }. The
  // queued record carries the key of this attempt: if only the ANSWER was lost, the server
  // recognises the report and does not write it again.
  const send = async (op, url, body, slot = url) => {
    if (!holders.has(slot)) holders.set(slot, createIdempotencyHolder());
    const holder = holders.get(slot);
    const key = holder.keyFor(url, body);
    const res = await sendOrQueue({ opType: op, payload: { ...body, request_key: key },
      projectId: body.project_id || null, send: () => API.post(url, body, idempotencyHeaders(key)) });
    holder.done();
    return res.queued ? { queued: true } : res.response.data;
  };
  return {
    // `date` is left out for today: the server decides which day it is.
    // `pauseReason` (Р203) — why there is work on a temporarily paused object.
    dayReport: ({ date, entries, over8 = false, late = false, reason, pauseReason }) =>
      send(LABOR.day, "/labor/day-report", { ...slim({ date, reason, pause_reason: pauseReason }), entries, over_8_confirmed: over8, late_request: late }),
    teamReport: ({ date, project_id, workers, over8 = false, late = false, reason, pauseReason }, slot = 0) =>
      send(LABOR.team, "/labor/team-report", { ...slim({ date, reason, pause_reason: pauseReason }), project_id, workers, over_8_confirmed: over8, late_request: late },
        `team-${slot}`),
    quickManagement: ({ date, items, over8 = false, late = false, reason, pauseReason }) =>
      send(LABOR.quick, "/labor/quick-management", { ...slim({ date, reason, pause_reason: pauseReason }), items, over_8_confirmed: over8,
        ...(late ? { late_request: true } : {}) }),
  };
}

/**
 * Correct a returned line (FLOW-014 „Коригиран“): the day is sent as it is with the one row
 * changed, then submitted again. Approved rows go back unchanged (the server locks them).
 */
export async function correctLine(lineId, { activity, hours, notes }, reason, pauseReason) {
  const day = await dayReport(lineId);
  const rows = (day.day_entries || []).map((e) => {
    const id = e.line_id || e.id;
    if (id !== lineId) return { ...e, line_id: id };
    return { ...e, line_id: id, smr_id: null, extra_work_id: null, work_description: activity, hours_worked: hours, note: notes || "" };
  });
  await API.put(`/daily-reports/${encodeURIComponent(lineId)}`, { day_status: "WORKING", day_entries: rows, notes: day.notes || reason || null,
    ...slim({ pause_reason: pauseReason }) });
  return (await API.post(`/daily-reports/${encodeURIComponent(lineId)}/submit`)).data;
}

export const approveLine = (id) => API.post(`/daily-reports/${encodeURIComponent(id)}/approve`, {});
export const rejectLine = (id, reason) => API.post(`/daily-reports/${encodeURIComponent(id)}/reject`, { reason });
export const confirmLate = (id, reason) => API.post(`/labor/lines/${encodeURIComponent(id)}/confirm-late`, { reason });
export const rejectLate = (id, reason) => API.post(`/labor/lines/${encodeURIComponent(id)}/reject-late`, { reason });
/**
 * My presence on an object. Without a connection (and the offline queue on) it waits on the
 * phone, with the reason of a paused object inside (Р203). → { queued, response? }
 */
export const markPresent = (projectId, pauseReason) => {
  const body = { project_id: projectId, status: "Present", note: "", ...slim({ pause_reason: pauseReason }) };
  return sendOrQueue({ opType: "attendance.mark", projectId, payload: body,
    send: () => API.post("/attendance/mark", { ...body, source: "Web" }) });
};

// ── refusals ───────────────────────────────────────────────────────────────────────────
export function refusal(err) {
  const d = err?.response?.data?.detail;
  return d && typeof d === "object" && !Array.isArray(d) ? d : {};
}
export const refusalCode = (err) => refusal(err).error_code || null;
export function refusalText(err, t) {
  if (!err?.response) return t("wp02.err.network");
  const c = laborConflict(err);
  if (c) return laborConflictText(c);
  const d = err.response.data?.detail;
  if (typeof d === "string" && d) return d;
  if (d && d.message) return d.message;
  return t("wp02.err.generic");
}
