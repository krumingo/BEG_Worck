/**
 * Е1 „График“ (Р170, FLOW-027) — the time axis of the Gantt screen.
 *
 * Plain functions on ISO dates ("YYYY-MM-DD"), computed in UTC so a time zone never moves a
 * day. The server decides every date (calendar, CPM); these helpers only place them on the
 * screen and turn a drag back into a date or a number of working days.
 */

const DAY_MS = 24 * 60 * 60 * 1000;

export function toUTC(iso) {
  const [y, m, d] = String(iso).slice(0, 10).split("-").map(Number);
  return Date.UTC(y, m - 1, d);
}

export function fromUTC(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

export function addDays(iso, n) {
  return fromUTC(toUTC(iso) + n * DAY_MS);
}

/** Whole calendar days from ``a`` to ``b`` (b − a). */
export function daysBetween(a, b) {
  return Math.round((toUTC(b) - toUTC(a)) / DAY_MS);
}

export function weekday(iso) {
  return new Date(toUTC(iso)).getUTCDay(); // 0 = Sunday … 6 = Saturday
}

export function isWorkday(iso, holidaySet) {
  const w = weekday(iso);
  return w !== 0 && w !== 6 && !(holidaySet && holidaySet.has(iso));
}

/** Working days in [start, end], both included (0 when end < start). */
export function workdaysBetween(start, end, holidaySet) {
  if (toUTC(end) < toUTC(start)) return 0;
  let n = 0;
  for (let d = start; toUTC(d) <= toUTC(end); d = addDays(d, 1)) {
    if (isWorkday(d, holidaySet)) n += 1;
  }
  return n;
}

/**
 * The visible range: from the Monday on/before the earliest start to the Sunday on/after the
 * latest finish, plus ``padDays`` on the right. Returns ``{origin, days: [...]}`` where each
 * day is ``{iso, weekend, holiday, monthStart, weekStart, label}``.
 */
export function buildTimeline(tasks, holidays, padDays = 7, fallbackStart) {
  const starts = tasks.map((t) => t.current_start).filter(Boolean);
  const ends = tasks.map((t) => t.current_finish).filter(Boolean);
  const first = starts.length ? starts.reduce((a, b) => (a < b ? a : b)) : fallbackStart;
  const last = ends.length ? ends.reduce((a, b) => (a > b ? a : b)) : first;
  if (!first) return { origin: null, days: [] };
  const origin = addDays(first, -((weekday(first) + 6) % 7)); // Monday
  const lastSunday = addDays(last, (7 - weekday(last)) % 7);
  const end = addDays(lastSunday, padDays);
  const holidayMap = new Map((holidays || []).map((h) => [h.date, h.name]));
  const days = [];
  for (let d = origin; toUTC(d) <= toUTC(end); d = addDays(d, 1)) {
    const w = weekday(d);
    days.push({
      iso: d,
      weekend: w === 0 || w === 6,
      holiday: holidayMap.get(d) || null,
      monthStart: d.slice(8, 10) === "01",
      weekStart: w === 1,
      label: String(Number(d.slice(8, 10))),
    });
  }
  return { origin, days };
}

export function xOf(iso, origin, dayWidth) {
  return daysBetween(origin, iso) * dayWidth;
}

/** The date under a pixel offset, snapped to whole days. */
export function dateAtX(x, origin, dayWidth) {
  return addDays(origin, Math.floor(x / dayWidth + 1e-9));
}

/** Left and width of a task bar (finish day included). */
export function barGeometry(task, origin, dayWidth) {
  const x = xOf(task.current_start, origin, dayWidth);
  const w = (daysBetween(task.current_start, task.current_finish) + 1) * dayWidth;
  return { x, w: Math.max(w, dayWidth) };
}

/**
 * An elbow arrow from a predecessor bar to a successor bar. FS starts at the predecessor's
 * end, SS (and an overlap in %) at its start; it always ends at the successor's start.
 */
export function arrowPath(pred, succ, dep, rowHeight) {
  const ss = dep.type === "SS" || (dep.overlap_percent && dep.overlap_percent > 0);
  const x1 = ss ? pred.x : pred.x + pred.w;
  const y1 = pred.y + rowHeight / 2;
  const x2 = succ.x;
  const y2 = succ.y + rowHeight / 2;
  const out = x1 + 6;
  if (x2 - 6 >= out) {
    return `M${x1},${y1} H${x2 - 6} V${y2} H${x2}`;
  }
  // the successor starts before the link point (an overlap): step down, back, and in
  const mid = y1 + (y2 > y1 ? rowHeight / 2 : -rowHeight / 2);
  return `M${x1},${y1} H${out} V${mid} H${x2 - 6} V${y2} H${x2}`;
}

export function holidaySetOf(holidays) {
  return new Set((holidays || []).map((h) => h.date));
}

export const MONTHS_BG = ["яну", "фев", "мар", "апр", "май", "юни", "юли", "авг", "сеп", "окт", "ное", "дек"];

export function formatBG(iso) {
  if (!iso) return "—";
  return `${iso.slice(8, 10)}.${iso.slice(5, 7)}.${iso.slice(0, 4)}`;
}

/** A human message from an API error (the server answers {error_code, message}). */
export function apiMessage(err, fallback = "Грешка") {
  const d = err?.response?.data?.detail;
  if (d && typeof d === "object" && d.message) return d.message;
  if (typeof d === "string") return d;
  return fallback;
}
