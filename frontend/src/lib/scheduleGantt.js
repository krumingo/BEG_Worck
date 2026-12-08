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
export function buildTimeline(tasks, holidays, padDays = 7, fallbackStart, alsoShow = []) {
  const starts = tasks.map((t) => t.current_start).filter(Boolean);
  // ``alsoShow``: dates that must be on the axis too (the deadline, Р177)
  const ends = [...tasks.map((t) => t.current_finish), ...alsoShow].filter(Boolean);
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

/** The x of the deadline line: the END of the deadline day (work on that day is on time). */
export function deadlineX(deadline, origin, dayWidth) {
  return xOf(deadline, origin, dayWidth) + dayWidth;
}

// ═══════════════════════════════════════════════ „Предх.“ as text (Р177)
// „1“ = КН (край → начало, FS) after №1; „2НН+3“ = НН (начало → начало, SS) after №2 with
// +3 working days; „1КН-2“ = КН with −2 (an overlap); „3(20%)“ = after №3 with a 20 %
// overlap (the % itself is set in the task dialog). Several links: separated by „;“.
const DEP_RE = /^(\d{1,4})\s*(КН|НН|FS|SS)?\s*(?:([+-])\s*(\d{1,3}))?\s*(?:\(\s*(\d{1,3}(?:[.,]\d+)?)\s*%\s*\))?$/;
const MAX_LAG = 365;

/** Text of the links of a task, by the row numbers of the predecessors (unknown ones are left out). */
export function formatPredecessors(deps, noOf) {
  return (deps || []).map((d) => {
    const no = noOf[d.predecessor_id];
    if (!no) return null;
    const lag = Number(d.lag_days || 0);
    const pct = d.overlap_percent ? `(${d.overlap_percent}%)` : "";
    const lagText = lag ? `${lag > 0 ? "+" : "-"}${Math.abs(lag)}` : "";
    if (d.type === "SS") return `${no}НН${lagText}${pct}`;
    return lag ? `${no}КН${lagText}${pct}` : `${no}${pct}`;
  }).filter(Boolean).join("; ");
}

/**
 * Parse „Предх.“: ``{deps}`` ready for the server, or ``{error}`` (Bulgarian) — then nothing
 * is sent. ``idOf``: row number → task id of the ACTIVE tasks; ``selfId``: the task itself.
 */
export function parsePredecessors(text, idOf, selfId) {
  const deps = [];
  const seen = new Set();
  const parts = String(text || "").split(";").map((x) => x.trim()).filter(Boolean);
  for (const part of parts) {
    const m = DEP_RE.exec(part.toUpperCase().replace(/\s+/g, ""));
    if (!m) return { error: `„${part}“ не е връзка — пример: 1; 2НН+3; 1КН-2` };
    const no = Number(m[1]);
    const id = idOf[no];
    if (!id) return { error: `Няма задача №${no} в графика` };
    if (id === selfId) return { error: "Задача не може да зависи от себе си" };
    if (seen.has(id)) return { error: `№${no} е посочена два пъти` };
    seen.add(id);
    const lag = m[4] ? Number(m[4]) * (m[3] === "-" ? -1 : 1) : 0;
    if (Math.abs(lag) > MAX_LAG) return { error: `Отместването е до ±${MAX_LAG} работни дни` };
    const pct = m[5] ? Number(m[5].replace(",", ".")) : null;
    if (pct !== null && pct > 100) return { error: "Застъпването е до 100 %" };
    deps.push({ predecessor_id: id, type: m[2] === "НН" || m[2] === "SS" ? "SS" : "FS",
      lag_days: lag, overlap_percent: pct || null });
  }
  return { deps };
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
