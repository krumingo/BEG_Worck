/**
 * RC90 WP-02 — the small pure rules of the portal screens (no network, no React).
 * Canon: Р182 (several objects and activities; over 8 h → the person confirms), Р183 (the
 * technician reports his people, one or several, same work or each his own), Р189 (presence is
 * the report), Р190 (⚡). The server re-checks everything (labor_report_service.py).
 */
export const OVER_8 = 8;
export const MAX_LINE_HOURS = 24;
const EPS = 1e-9;

export const r2 = (v) => Math.round((Number(v) || 0) * 100) / 100;
export const fmtHours = (v) => String(r2(v)).replace(".", ",");

/** The server's working day is the UTC date (labor_report_service.local_today). */
export function todayStr(now = new Date()) {
  return now.toISOString().slice(0, 10);
}
export function addDays(day, n) {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
/** Monday … Sunday of the week of `day`. */
export function weekOf(day) {
  const dow = (new Date(`${day}T00:00:00Z`).getUTCDay() + 6) % 7;
  const from = addDays(day, -dow);
  return { from, to: addDays(from, 6) };
}
export function monthOf(day) {
  const [y, m] = day.split("-").map(Number);
  return { from: `${day.slice(0, 7)}-01`, to: new Date(Date.UTC(y, m, 0)).toISOString().slice(0, 10) };
}
export function shiftPeriod(kind, from, step) {
  if (kind === "week") return weekOf(addDays(from, 7 * step));
  const [y, m] = from.split("-").map(Number);
  return monthOf(new Date(Date.UTC(y, m - 1 + step, 1)).toISOString().slice(0, 10));
}
export function dayLabel(day, lang = "bg") {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString(lang === "en" ? "en-GB" : "bg-BG",
    { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
}

export const STEP = 0.5;
export function stepHours(value, delta, max = MAX_LINE_HOURS) {
  const v = r2((Number(value) || 0) + delta);
  return Math.min(Math.max(v, 0), max);
}

export const normActivity = (s) => String(s || "").trim().replace(/\s+/g, " ").toLowerCase();

/**
 * Risky works (FLOW-014 §Снимки и документи): hidden work, waterproofing, a defect, a delivery,
 * additional work — without a photo the person is warned (never stopped). The same words are in
 * backend/app/services/report_photos.py, which marks the line for „Проверка“ (`photo_missing`).
 */
export const RISKY_WORDS = Object.freeze(["скрит", "хидроизол", "дефект", "доставк", "допълнител"]);
export const isRisky = (activity) => RISKY_WORDS.some((w) => normActivity(activity).includes(w));
export const needsPhoto = (item) => isRisky(item?.activity) && !(item?.file_ids || []).length;

// ── status of a line: submitted | approved | rejected | draft | late ────────────────────
export function lineStatus(line) {
  const s = String((line && line.status) || "").toUpperCase();
  if (s === "APPROVED") return "approved";
  if (s === "REJECTED") return "rejected";
  if (s === "LATEPENDING") return "late";
  if (s === "DRAFT") return "draft";
  return "submitted";
}
/**
 * Reported by somebody else (Р183) → { technician, name }: the technician's lines are stamped
 * „отчетен от техник <име>“, an office entry „въведен от <име>“. Own lines → null.
 */
export function filedByOther(line) {
  if (!line || !line.filed_by || line.filed_by === line.worker_id) return null;
  return { technician: String(line.source || "").startsWith("technician") || line.filed_by_role === "Technician",
    name: line.filed_by_name || "" };
}

/** Hours that count for the day: a returned line does not (the person corrects it). */
export const countsForDay = (line) => lineStatus(line) !== "rejected";
export const sumHours = (lines) => r2((lines || []).reduce((s, l) => s + (Number(l.hours) || 0), 0));

// ── my report: blocks = [{ project_id, items: [{ activity, hours, notes, file_ids }] }] ──
export const emptyItem = () => ({ activity: "", hours: 0, notes: "", file_ids: [] });

export function buildDayEntries(blocks) {
  const entries = [];
  const seen = new Set();
  for (const b of blocks || []) {
    for (const it of b.items || []) {
      const activity = String(it.activity || "").trim();
      const hours = r2(it.hours);
      if (!activity && !(hours > 0)) continue;            // an untouched row is not a line
      if (!activity) return { problem: "activity", project_id: b.project_id };
      if (!(hours > 0)) return { problem: "hours", project_id: b.project_id, activity };
      const key = `${b.project_id}\u001f${normActivity(activity)}`;
      if (seen.has(key)) return { problem: "duplicate", project_id: b.project_id, activity };
      seen.add(key);
      entries.push({ project_id: b.project_id, activity, hours,
        notes: String(it.notes || "").trim() || null, file_ids: it.file_ids || [] });
    }
  }
  if (!entries.length) return { problem: "empty" };
  const total = sumHours(entries);
  if (total > MAX_LINE_HOURS) return { problem: "max", total };
  return { entries, total };
}

export const isOver8 = (already, added) => r2(already) + r2(added) > OVER_8 + EPS;

// ── my people ──────────────────────────────────────────────────────────────────────────
export const personName = (p) => (p.worker_name || `${p.first_name || ""} ${p.last_name || ""}`).trim();

/**
 * The calls of a team report. The API takes one object and ONE activity per person per call,
 * so several activities become several calls (each with its own Idempotency-Key).
 *   same: true  → works = [{ activity, hours, notes }] for every person;
 *   same: false → perPerson = { [id]: [{ activity, hours, notes }] }.
 * → { calls: [body], totals: { [worker_id]: hours } } or { problem, worker? }.
 */
export function buildTeamCalls({ projectId, people, same, works, perPerson }) {
  if (!projectId) return { problem: "project" };
  if (!people || !people.length) return { problem: "people" };
  const clean = (rows) => (rows || []).filter((w) => String(w.activity || "").trim() || r2(w.hours) > 0);
  const totals = {};
  const rowsOf = {};
  for (const p of people) {
    const rows = clean(same ? works : (perPerson || {})[p.worker_id]);
    const who = same ? undefined : personName(p);
    if (!rows.length) return { problem: "empty", worker: who };
    const seen = new Set();
    for (const w of rows) {
      if (!String(w.activity || "").trim()) return { problem: "activity", worker: who };
      if (!(r2(w.hours) > 0)) return { problem: "hours", worker: who };
      const k = normActivity(w.activity);
      if (seen.has(k)) return { problem: "duplicate", worker: who };
      seen.add(k);
    }
    rowsOf[p.worker_id] = rows;
    totals[p.worker_id] = sumHours(rows);
    if (totals[p.worker_id] > MAX_LINE_HOURS) return { problem: "max", worker: personName(p) };
  }
  const calls = [];
  const depth = Math.max(...Object.values(rowsOf).map((r) => r.length));
  for (let i = 0; i < depth; i += 1) {
    const workers = people.filter((p) => rowsOf[p.worker_id][i]).map((p) => {
      const w = rowsOf[p.worker_id][i];
      return { worker_id: p.worker_id, worker_name: personName(p), activity: String(w.activity).trim(),
        hours: r2(w.hours), notes: String(w.notes || "").trim() || null, file_ids: w.file_ids || [] };
    });
    calls.push({ project_id: projectId, workers });
  }
  return { calls, totals };
}

/** People whose day would pass 8 h: [{ worker_id, name, total }]. `dayHours` = /worker-day-hours. */
export function over8People(people, totals, dayHours) {
  return (people || []).map((p) => ({ worker_id: p.worker_id, name: personName(p),
    total: r2(((dayHours || {})[p.worker_id]?.total_hours || 0) + (totals[p.worker_id] || 0)) }))
    .filter((x) => x.total > OVER_8 + EPS);
}

// ── Проверка: the waiting lines per person and day, over 8 h first ──────────────────────
export function groupForCheck(items) {
  const map = new Map();
  for (const ln of items || []) {
    const key = `${ln.worker_id}|${ln.date}`;
    if (!map.has(key)) map.set(key, { key, worker_id: ln.worker_id, name: ln.worker_name || "", date: ln.date, lines: [], hours: 0 });
    const g = map.get(key);
    g.lines.push(ln);
    g.hours = r2(g.hours + (Number(ln.hours) || 0));
  }
  const rows = [...map.values()].map((g) => ({ ...g, over8: g.hours > OVER_8 + EPS || g.lines.some((l) => l.over_8_confirmed) }));
  return rows.sort((a, b) => (Number(b.over8) - Number(a.over8)) || String(b.date).localeCompare(String(a.date))
    || a.name.localeCompare(b.name, "bg"));
}

/** Hours and people per object, biggest first (Статистика — no money). */
export function hoursByProject(items) {
  const map = new Map();
  for (const ln of items || []) {
    if (!countsForDay(ln)) continue;
    const id = ln.project_id || "";
    if (!map.has(id)) map.set(id, { project_id: id, name: ln.site_name || "", hours: 0, people: new Set() });
    const g = map.get(id);
    g.hours = r2(g.hours + (Number(ln.hours) || 0));
    g.people.add(ln.worker_id);
  }
  return [...map.values()].map((g) => ({ ...g, people: g.people.size })).sort((a, b) => b.hours - a.hours);
}

/** „Хора“ from the reports (Р189): reported (by object) / no report / leave / sick / absent. */
export function groupPeople(personnel) {
  const out = { sites: [], noReport: [], leave: [], sick: [], absent: [] };
  const sites = new Map();
  for (const p of personnel || []) {
    if (p.has_report) {
      const id = p.site_id || "";
      if (!sites.has(id)) sites.set(id, { id, name: p.site_name || "", people: [] });
      sites.get(id).people.push(p);
    } else if (p.day_status === "leave") out.leave.push(p);
    else if (p.day_status === "sick") out.sick.push(p);
    else if (p.day_status === "absent") out.absent.push(p);
    else out.noReport.push(p);
  }
  out.sites = [...sites.values()].sort((a, b) => b.people.length - a.people.length);
  return out;
}

/** The activities to choose from: the object's SMR list, names once, without the system ones. */
export function activityNames(tasks) {
  const seen = new Set();
  const out = [];
  for (const t of tasks || []) {
    const name = String(t.smr_type || t.name || "").trim();
    const k = normActivity(name);
    if (!name || seen.has(k)) continue;
    seen.add(k);
    out.push(name);
  }
  return out;
}
