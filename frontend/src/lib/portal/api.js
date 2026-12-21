/**
 * RC90 WP-02 — the calls of the portal screens. Reports go ONLY through the WP-03 API
 * (/labor/*, backend/app/routes/labor_reports.py); the old /work-reports and
 * /technician/…/daily-report routes are not used here. Every write carries an Idempotency-Key.
 */
import API from "@/lib/api";
import { createIdempotencyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { laborConflictText, laborConflict } from "@/lib/laborConflict";
import { isConnectivityError, offlineQueue, readOrKept, readTimeout, sendOrQueue, servedFromPhone, snapshot } from "@/lib/offline";
import { LABOR } from "@/lib/offline/laborReports";
import { slimPeople, slimSites, slimTasks, SLOT, slotObject } from "./offlineData";
import { MANAGER_ROLES, TEAM_REPORT_ROLES } from "./registry";

const get = async (url, params) => (await API.get(url, params ? { params } : undefined)).data;
// the lists a report starts from: with the offline queue on they are also kept on the phone (fix-03d)
const getKept = async (url, params) => {
  const cfg = { ...(params ? { params } : {}), ...readTimeout() };
  return (await API.get(url, Object.keys(cfg).length ? cfg : undefined)).data;
};

// ── reads ──────────────────────────────────────────────────────────────────────────────
export const mySites = async () => {
  const sites = await readOrKept(SLOT.sites, async () => (await getKept("/technician/my-sites")).sites || [], slimSites);
  // an object that is no longer mine leaves nothing behind
  if (!servedFromPhone(SLOT.sites)) {
    const ids = new Set(sites.map((s) => s.project_id));
    snapshot.drop((slot) => slotObject(slot) !== null && !ids.has(slotObject(slot))).catch(() => {});
  }
  return sites;
};
export const siteCard = (id) => get(`/projects/${encodeURIComponent(id)}/site-card`);
export const siteTasks = (id) => readOrKept(SLOT.tasks(id),
  async () => (await getKept(`/technician/site/${encodeURIComponent(id)}/tasks`)).tasks || [], slimTasks);
export const sitePeople = (id, date) => readOrKept(SLOT.people(id),
  async () => (await getKept(`/daily-reports/project-day-status/${encodeURIComponent(id)}`, date ? { date } : undefined)).employees || [], slimPeople);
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

/**
 * My report lines of one day. Without a connection, when the objects come from the phone, the day
 * cannot be read → { items: [], unknown: true }: a new report can still be written.
 */
export async function myDayLines(userId, date) {
  const [sites, sent] = await Promise.all([
    mySites(),
    reportLines({ worker_id: userId, date_from: date, date_to: date }, 1).catch((error) => ({ error })),
  ]);
  if (!sent.error) return { sites, items: sent.items, unknown: false };
  if (isConnectivityError(sent.error) && servedFromPhone(SLOT.sites)) return { sites, items: [], unknown: true };
  throw sent.error;
}

const FULL_EVERY_MS = 2 * 3600 * 1000;
const FULL_SITES = 20;
let filling = false;
/**
 * fix-03d — on the home screen, with a connection: keep my objects with their people and activities,
 * so the report can be started where there is no signal. One request at a time, at most every 2
 * hours; Admin / Owner keep only the objects (⚡), their lists are saved when they open them.
 */
export async function keepForOffline(role) {
  if (filling || !offlineQueue.isEnabled()) return false;
  filling = true;
  const mark = snapshot.mark();
  try {
    const full = await snapshot.get(SLOT.full);
    if (full && Date.now() - full.savedAt < FULL_EVERY_MS) return false;
    const sites = await mySites();
    if (servedFromPhone(SLOT.sites)) return false;
    const office = MANAGER_ROLES.includes(role) && role !== "SiteManager";
    for (const s of office ? [] : sites.slice(0, FULL_SITES)) {
      if (snapshot.mark() !== mark) return false;              // logged out meanwhile
      try {
        // eslint-disable-next-line no-await-in-loop
        await siteTasks(s.project_id);
        // eslint-disable-next-line no-await-in-loop
        if (TEAM_REPORT_ROLES.includes(role) && snapshot.mark() === mark) await sitePeople(s.project_id);
      } catch (err) { if (isConnectivityError(err)) return false; }   // refused for one object: the next
      if (servedFromPhone(SLOT.tasks(s.project_id)) || servedFromPhone(SLOT.people(s.project_id))) return false;  // the connection went
    }
    return await snapshot.put(SLOT.full, 1, mark);
  } catch { return false; } finally { filling = false; }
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
