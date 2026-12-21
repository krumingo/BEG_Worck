/**
 * RC90 WP-06 — the client of the WP-05 API (requests, trips, acceptance) for the field
 * portal and the office "Заявки" screen. One place for the calls, the Idempotency-Key, the
 * small pure rules the screens share and the texts of the refusals.
 *
 * Canon: FLOW-037 §3.2, FLOW-020, FLOW-012; Р180 (delivered only by acceptance), Р181
 * (number and "wait" at once), Р186 (the driver never accepts for the site), Р187 (one
 * "Товари" button, slider, no keyboard), Р188 (rests, invoice photo, hours), Р189, Р192.
 * The server decides everything (backend/app/services/deliveries); nothing here grants access.
 */
import API from "@/lib/api";
import { createIdempotencyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { warehouseActions, warehouseSubject } from "@/lib/warehouseCanonicalAccess";

export const EPS = 1e-9;
export const r4 = (v) => Math.round((Number(v) || 0) * 10000) / 10000;

// ── roles (a mirror of services/deliveries/constants.py) ────────────────────────────────
export const DECIDER_ROLES = Object.freeze(["Owner", "Admin"]);
export const CREATOR_ROLES = Object.freeze(["Owner", "Admin", "SiteManager", "Technician", "Worker"]);
export const ACCEPTOR_ROLES = Object.freeze(["Owner", "Admin", "SiteManager", "Technician"]); // never Driver
export const OVERVIEW_ROLES = Object.freeze(["Owner", "Admin", "Accountant"]);
export const isDecider = (role) => DECIDER_ROLES.includes(role);
export const canCreateRequest = (role) => CREATOR_ROLES.includes(role);
export const canAcceptRole = (role) => ACCEPTOR_ROLES.includes(role);

// ── vocabulary ─────────────────────────────────────────────────────────────────────────
export const NEEDED_WHEN = Object.freeze(["today", "tomorrow", "this_week"]);
export const UNITS = Object.freeze(["бр", "чувал", "м2", "м", "кг", "кутия", "л"]);
export const LOAD_STATUSES = Object.freeze(["ok", "miss", "dmg", "wrong"]);   // "part" is derived (Р187)

export const WAIT_STATUSES = Object.freeze(["draft", "submitted", "wait"]);
export const IN_PROGRESS_STATUSES = Object.freeze(["approved", "in_progress", "part", "partially_fulfilled"]);
export const DONE_STATUSES = Object.freeze(["done", "fulfilled"]);
export const REFUSED_STATUSES = Object.freeze(["rejected", "cancelled"]);

/** The office tab a request belongs to: wait | progress | done | refused. */
export function bucketOf(req) {
  const s = req && req.status;
  if (WAIT_STATUSES.includes(s)) return "wait";
  if (DONE_STATUSES.includes(s)) return "done";
  if (REFUSED_STATUSES.includes(s)) return "refused";
  return "progress";
}
export const isActiveRequest = (req) => ["wait", "progress"].includes(bucketOf(req));

/** Something waits for the owner: an untaken line, an undecided rest or damaged goods (Р188). */
export function hasProblem(req) {
  const s = (req && req.summary) || {};
  return bucketOf(req) === "progress" && (s.untaken > 0 || s.open_rests > 0 || s.open_claims > 0);
}

export const openRest = (line) => {
  const r = line && line.rest;
  return r && r.decision == null && Number(r.qty) > EPS ? r : null;
};
export const openClaims = (line) => ((line && line.claims) || []).filter((c) => c.decision == null);
export const sourceOf = (line, req) => (line && line.source) || (req && req.source) || {};

const STAGE_STEP = { pick: 1, load: 1, road: 2, arrived: 3, rest: 4, recv: 4, closed: 4 };
/** The 5-step bar: Заявка / Одобрена / Натоварена / Разтоварена / Приета — the step reached (0–4)
 * by the slowest line, so nothing looks further along than it is. */
export function requestStep(req) {
  const b = bucketOf(req);
  if (b === "wait" || b === "refused") return 0;
  if (b === "done") return 4;
  const steps = ((req && req.lines) || []).map((ln) => STAGE_STEP[ln.stage] ?? 1);
  return steps.length ? Math.min(...steps) : 1;
}

/** Requests grouped per object, with how many lines arrived in full / all lines. Lines are
 * counted, not quantities: 3 bags and 200 m² do not add up. */
export function groupByProject(requests) {
  const map = new Map();
  for (const r of requests || []) {
    if (!map.has(r.project_id)) {
      map.set(r.project_id, { project_id: r.project_id, name: r.project_name || "", code: r.project_code || "",
        requests: [], lines: 0, arrived: 0, wait: 0, progress: 0, done: 0, refused: 0 });
    }
    const g = map.get(r.project_id);
    g.requests.push(r);
    g[bucketOf(r)] += 1;
    if (bucketOf(r) !== "refused") {
      for (const ln of r.lines || []) {
        g.lines += 1;
        if (Number(ln.qty_requested) > 0 && Number(ln.qty_fulfilled) + EPS >= Number(ln.qty_requested)) g.arrived += 1;
      }
    }
  }
  return [...map.values()].sort((a, b) => (a.code || a.name).localeCompare(b.code || b.name, "bg"));
}

/** Counters of the office screen from the list itself (roles without /overview). */
export function countRequests(requests) {
  const c = { wait: 0, in_progress: 0, done: 0, rejected: 0, untaken_lines: 0, open_rests: 0, open_claims: 0 };
  for (const r of requests || []) {
    const b = bucketOf(r);
    if (b === "wait") c.wait += 1;
    else if (b === "progress") c.in_progress += 1;
    else if (b === "done") c.done += 1;
    else c.rejected += 1;
    const s = r.summary || {};
    c.untaken_lines += s.untaken || 0;
    c.open_rests += s.open_rests || 0;
    c.open_claims += s.open_claims || 0;
  }
  return c;
}

/** A typed quantity: "2,5" and "2.5" → 2.5; empty / text / ≤ 0 → null. */
export function parseQty(text) {
  const s = String(text ?? "").trim().replace(/\s+/g, "").replace(",", ".");
  if (!/^\d+(\.\d+)?$/.test(s)) return null;
  const n = r4(Number(s));
  return n > 0 ? n : null;
}

/** Validate the new-request form → { body } or { problem: key, line? }. */
export function buildRequest({ projectId, neededWhen, lines }) {
  if (!projectId) return { problem: "project" };
  const out = [];
  for (let i = 0; i < (lines || []).length; i += 1) {
    const ln = lines[i];
    const name = String(ln.name || "").trim();
    const blank = !name && !String(ln.qty ?? "").trim();
    if (blank && lines.length > 1) continue;            // an unused extra row is not a line
    if (!name) return { problem: "name", line: i };
    const qty = parseQty(ln.qty);
    if (qty == null) return { problem: "qty", line: i };
    out.push({ material_name: name.slice(0, 80), qty, unit: ln.unit || UNITS[0] });
  }
  if (!out.length) return { problem: "name", line: 0 };
  return { body: { project_id: projectId, needed_when: NEEDED_WHEN.includes(neededWhen) ? neededWhen : "today",
    source_channel: "portal", lines: out } };
}

// ── loading (Р187, FLOW-037 §3.2) ──────────────────────────────────────────────────────
/** The slider step: whole pieces when the planned quantity is whole, else 0.1. */
export const stepFor = (max) => (Number.isInteger(r4(max)) ? 1 : 0.1);

export function clampQty(value, max, min = 0) {
  const v = r4(value);
  return Math.min(Math.max(v, min), r4(max));
}

/**
 * The /load body of one line. `form` = { status, qty, qtyBad, fileIds }:
 *   ok    qty = how much was loaded (less than planned → the server marks it "partial")
 *   miss  nothing loaded
 *   dmg / wrong   qtyBad stays behind, qty = the good ones that were loaded; dmg needs a photo.
 */
export function buildLoad(tripLine, form) {
  const planned = r4(tripLine.qty_planned);
  const base = { request_id: tripLine.request_id, line_id: tripLine.line_id, status: form.status };
  const files = form.fileIds || [];
  if (form.status === "miss") return { body: { ...base, file_ids: files } };
  if (form.status === "ok") {
    const qty = clampQty(form.qty, planned);
    if (qty <= EPS) return { problem: "loaded_zero" };
    return { body: { ...base, qty, file_ids: files } };
  }
  if (form.status === "dmg" || form.status === "wrong") {
    const bad = clampQty(form.qtyBad, planned);
    if (bad <= EPS) return { problem: "bad_zero" };
    if (form.status === "dmg" && !files.length) return { problem: "photo" };
    return { body: { ...base, qty_bad: bad, qty_loaded: clampQty(form.qty, r4(planned - bad)), file_ids: files } };
  }
  return { problem: "status" };
}

/** Trip lines still to be marked before departure. */
export const unmarkedLines = (trip) => ((trip && trip.lines) || []).filter((ln) => ln.load_status == null);

/** A supplier line is loaded and the trip carries no invoice photo (Р188(3)). */
export function invoiceMissing(trip) {
  if (!trip || (trip.invoice_file_ids || []).length) return false;
  return (trip.lines || []).some((ln) => (ln.source || {}).type === "supplier" && Number(ln.qty_loaded) > EPS);
}

/** Trip lines grouped by where they are loaded from: [{ key, source, lines }]. */
export function groupBySource(lines) {
  const map = new Map();
  for (const ln of lines || []) {
    const s = ln.source || {};
    const key = s.type === "supplier" ? `s:${s.supplier_id || s.supplier_name || ""}` : `w:${s.warehouse_id || ""}`;
    if (!map.has(key)) map.set(key, { key, source: s, lines: [] });
    map.get(key).lines.push(ln);
  }
  return [...map.values()];
}

/** A quantity for the screen: "2,5". */
export const fmtQty = (v) => (Number(v) || 0).toLocaleString("bg-BG", { maximumFractionDigits: 4, useGrouping: false });

/** Minutes → { h, m } for "2 ч 05 мин". */
export const hoursMinutes = (min) => ({ h: Math.floor((Number(min) || 0) / 60), m: Math.round((Number(min) || 0) % 60) });

/** The day the server writes in `work_date` (UTC, services/deliveries/trips.py::_today). */
export const serverToday = (now = new Date()) => now.toISOString().slice(0, 10);

/** Today's finished trips: minutes per object and the state of the day (Р188(5), Р189). */
export function driverDay(trips, today = serverToday()) {
  const mine = (trips || []).filter((t) => t.work_date === today);
  const done = mine.filter((t) => t.status === "done");
  const per = new Map();
  let minutes = 0;
  for (const t of done) {
    minutes += Number(t.minutes) || 0;
    for (const a of t.allocation || []) per.set(a.project_id, (per.get(a.project_id) || 0) + (Number(a.minutes) || 0));
  }
  return { trips: done, minutes, perProject: [...per.entries()].map(([project_id, m]) => ({ project_id, minutes: m })),
    closed: done.length > 0 && done.every((t) => t.day_closed_at),
    report: (done.find((t) => t.day_report) || {}).day_report || null };
}

// ── acceptance (Р180, Р186) ────────────────────────────────────────────────────────────
/** marks = { "<request>:<line>": { has: true|false, qty } } → the body, or { problem }. */
export function buildAcceptance(card, marks, { note, fileIds } = {}) {
  const lines = [];
  for (const ln of card.lines || []) {
    const id = ln.line_id || ln.id;
    const reqId = ln.request_id || card.request_id;
    const mark = marks[`${reqId}:${id}`];
    if (!mark || mark.has == null) return { problem: "undecided" };
    const loaded = r4(ln.qty_loaded);
    const qty = mark.has ? clampQty(mark.qty ?? loaded, loaded) : 0;
    if (mark.has && qty <= EPS) return { problem: "zero" };
    lines.push(card.trip_id ? { request_id: reqId, line_id: id, qty } : { line_id: id, qty });
  }
  if (!lines.length) return { problem: "undecided" };
  const body = { lines };
  if (String(note || "").trim()) body.note = String(note).trim();
  if ((fileIds || []).length) body.file_ids = fileIds;
  return { body };
}

// ── field warehouse rights (/auth/me field_warehouse_rights, RC90_FIELD_WAREHOUSE_RIGHTS) ──
// Departure with warehouse goods and the acceptance write canonical movements; the server
// refuses them with 403 to Driver / Technician while the flag is off. The mirror
// (lib/warehouseCanonicalAccess.json) says it beforehand, so the button is not a trap.
const DISPATCH = "warehouse.dispatch_to_project";
const ACCEPT = "warehouse.accept_delivery";
const RECEIVE = "warehouse.receive_from_supplier_to_project";

const holds = (user, action) => warehouseActions(warehouseSubject(user)).has(action);

/** "Натоварено — тръгвам": goods from a warehouse need the dispatch right; supplier goods do not. */
export function canDepart(user, trip) {
  const fromWarehouse = ((trip && trip.lines) || []).some((ln) =>
    (ln.source || {}).type === "warehouse" && Number(ln.qty_loaded) > EPS);
  return !fromWarehouse || holds(user, DISPATCH);
}

/** May this person's acceptance of these lines be written? A line counted as 0 writes no movement. */
export function canAccept(user, lines, req) {
  if (!canAcceptRole(user && user.role)) return false;
  return (lines || []).every((ln) => {
    if (ln.counted != null && Number(ln.counted) <= EPS) return true;
    if (sourceOf(ln, req).type === "supplier") return holds(user, RECEIVE);
    if (!ln.dispatch_movement_id && !holds(user, DISPATCH)) return false;   // he took it himself
    return holds(user, ACCEPT);
  });
}

// ── refusals ───────────────────────────────────────────────────────────────────────────
export function refusalCode(err) {
  const d = err && err.response && err.response.data && err.response.data.detail;
  return d && typeof d === "object" && !Array.isArray(d) ? d.error_code || null : null;
}

const KNOWN = ["PRESENCE_REQUIRED_ON_OBJECT", "LABOR_LINE_EXISTS", "TRIP_UNFINISHED", "LINE_TAKEN", "TRIP_ON_ROAD",
  "REQUEST_CHANGED", "TRIP_CHANGED", "NEGATIVE_STOCK", "DRIVER_CANNOT_ACCEPT", "PHOTO_REQUIRED",
  "IDEMPOTENCY_IN_PROGRESS", "ITEM_ID_REQUIRED"];
const NO_RIGHT = ["PERMISSION_DENIED"];

/** The text a person sees for a refused or failed call (`t` = i18n). */
export function refusalText(err, t) {
  if (!err || !err.response) return t("wp06.err.offline");
  const code = refusalCode(err);
  if (NO_RIGHT.includes(code)) return t("wp06.err.PERMISSION_DENIED");
  if (KNOWN.includes(code)) return t(`wp06.err.${code}`);
  const d = err.response.data && err.response.data.detail;
  if (typeof d === "string" && d && !/^[\x00-\x7F]*$/.test(d)) return d;
  if (d && typeof d === "object" && d.message && !/^[\x00-\x7F]*$/.test(d.message)) return d.message;
  if (err.response.status === 403) return t("wp06.err.forbidden");
  return t("wp06.err.generic");
}

// ── calls ──────────────────────────────────────────────────────────────────────────────
const get = (url, params) => API.get(url, params ? { params } : undefined).then((r) => r.data);

/**
 * One writer per screen: `send(url, body)` posts with an Idempotency-Key that stays the same
 * for the same url + body until the server answers it, so a tap repeated after a lost
 * connection is the same request. A refusal (4xx) or a success ends it.
 */
export function createWriter() {
  const keys = createIdempotencyHolder();
  return async function send(url, body = {}) {
    const key = keys.keyFor(url, body);
    try {
      const r = await API.post(url, body, idempotencyHeaders(key));
      keys.done();
      return r.data;
    } catch (err) {
      const status = err && err.response && err.response.status;
      if (status && status < 500 && refusalCode(err) !== "IDEMPOTENCY_IN_PROGRESS") keys.done();
      throw err;
    }
  };
}

const e = encodeURIComponent;
/** The search of articles at approval, for „Заявки“ and for ProcurementPage (GET /items is the old register). */
export const ITEMS_URL = "/material-requests/items";
export const requestsApi = Object.freeze({
  mine: () => get("/material-requests", { mine: true }),
  list: () => get("/material-requests"),
  one: (id) => get(`/material-requests/${e(id)}`),
  history: (id) => get(`/material-requests/${e(id)}/history`).then((d) => d.history || []),
  overview: () => get("/material-requests/overview"),
  createUrl: "/material-requests",
  /** The nomenclature (Owner / Admin): { items: [{ id, name, unit, exact }], more } (BOT2-01). */
  searchItems: (q) => get(ITEMS_URL, { q }),
  url: (id, what) => `/material-requests/${e(id)}/${what}`,
  lineUrl: (id, lineId, what) => `/material-requests/${e(id)}/lines/${e(lineId)}/${what}`,
});

export const tripsApi = Object.freeze({
  pool: () => get("/deliveries/pool"),
  my: () => get("/deliveries/my"),
  toAccept: () => get("/deliveries/to-accept"),
  takeUrl: "/deliveries/take",
  dayCloseUrl: "/deliveries/day-close",
  url: (tripId, what) => `/deliveries/${e(tripId)}/${what}`,
  stopUrl: (tripId, projectId, what) => `/deliveries/${e(tripId)}/stops/${e(projectId)}/${what}`,
});

/** My objects (the server returns only the ones I am on). */
export const myProjects = () => get("/projects").then((rows) => (Array.isArray(rows) ? rows : rows.items || []));

// ── names of the objects on the driver's trips ─────────────────────────────────────────
// WP-05 returns only project_id on a trip; the name comes with the pool (GET /deliveries/pool)
// while the lines are free or for loading. The phone remembers the names it has seen, so the
// driver still reads where he goes after "Тръгвам". The key is removed on logout and on a
// company switch (lib/pwa/clearLocalData.js). When the API sends project_name, that wins.
const NAMES_KEY = "wp06.project_names";

export function knownProjects() {
  try {
    const v = JSON.parse(localStorage.getItem(NAMES_KEY) || "{}");
    return v && typeof v === "object" && !Array.isArray(v) ? v : {};
  } catch { return {}; }
}

export function rememberProjects(rows) {
  const all = knownProjects();
  let changed = false;
  for (const r of rows || []) {
    const id = r.project_id || r.id;
    const name = r.project_name || (r.id && !r.project_id ? r.name : "");
    if (!id || !name) continue;
    const next = { name, code: r.project_code || r.code || "", address: r.address_text || (all[id] || {}).address || "" };
    if (JSON.stringify(all[id]) !== JSON.stringify(next)) { all[id] = next; changed = true; }
  }
  if (changed) {
    try { localStorage.setItem(NAMES_KEY, JSON.stringify(all)); } catch { /* storage blocked */ }
  }
  return all;
}

/** The name of an object for the screen; `row` may already carry project_name. */
export function projectLabel(projectId, names, t, row) {
  if (row && row.project_name) return row.project_name;
  const p = names && names[projectId];
  if (p && p.name) return p.name;
  return t("wp06.unknown_project", { id: String(projectId || "").slice(0, 8) });
}

export const mapsUrl = (address) =>
  (address ? `https://www.google.com/maps/dir/?api=1&destination=${e(address)}` : null);

export const fileIdOf = (r) => (r && (r.file_id || r.id)) || null;

// ── the kilometres of a trip (WP-11: POST /assets/vehicles/{id}/km) ───────────────────
const MAX_KM = 3000000;                            // services/assets/vehicles.py::MAX_KM
/** "120 300" → 120300; anything that is not a whole number of kilometres → null. */
export function parseKm(text) {
  const s = String(text || "").replace(/[\s\u00a0]/g, "");
  return /^\d{1,7}$/.test(s) && Number(s) <= MAX_KM ? Number(s) : null;
}
/** The last reading of the car, or null when it is unknown or is this same trip's own reading. */
export const lastKm = (car, trip) =>
  (car.km == null || car.km === trip.km_start || car.km === trip.km_end ? null : car.km);
/** "order" — the end is before the start, the server does not take it; "low" — less than the
 * last reading of the car: it is kept, and the driver is told. */
export function kmProblem(trip, moment, km, last) {
  if (km == null) return null;
  if (moment === "end" && trip.km_start != null && km < trip.km_start) return "order";
  if (moment === "start" && trip.km_end != null && km > trip.km_end) return "order";
  return last != null && km < last ? "low" : null;
}
const vehicles = (what) => get(`/assets/vehicles${what}`).then((d) => d.items || []);
export const carsApi = Object.freeze({
  kmUrl: (id) => `/assets/vehicles/${e(id)}/km`,
  /** All company cars, the ones I answer for first and marked `mine`. */
  list: async () => {
    const [mine, all] = await Promise.all([vehicles("/my").catch(() => []), vehicles("").catch(() => [])]);
    const ids = mine.map((c) => c.id);
    return [...mine.map((c) => ({ ...c, mine: true })), ...all.filter((c) => !ids.includes(c.id))];
  },
});

// ── the delivery a link points at ──────────────────────────────────────────────────────
/** /portal/delivery?trip=<id>&project=<id> (a notice) or ?request=<id> (from the request). */
export const deliveryLink = ({ trip, project, request }) =>
  `/portal/delivery?${new URLSearchParams(Object.entries({ trip, project, request }).filter(([, v]) => v)).toString()}`;
/** The cards that wait for a count and match the link. */
export const wantedCards = (cards, { trip, project, request }) => (cards || []).filter((c) =>
  (!trip || c.trip_id === trip) && (!project || c.project_id === project)
  && (!request || c.request_id === request || (c.lines || []).some((ln) => ln.request_id === request)));

/** Line ids a refusal names (ITEM_ID_REQUIRED). */
export function refusalLines(err) {
  const d = err && err.response && err.response.data && err.response.data.detail;
  return d && typeof d === "object" && Array.isArray(d.line_ids) ? d.line_ids : [];
}
