// RC90 WP-03 (Р182 / Р183): a day over 8 h is confirmed by its author („Потвърждавам“) and goes
// to the review. The server decides (400 OVER_8_CONFIRM_REQUIRED); asking on the phone first
// means an offline record is already confirmed when it is sent.
export const OVER_8 = 8;

const num = (v) => Number.parseFloat(v) || 0;
const r2 = (v) => Math.round(v * 100) / 100;

// Who goes over 8 h: `entries` being sent, `dayHours` {worker_id: {total_hours}} already
// reported that day (all objects), `replaced` lines this send replaces.
export function over8People(entries, dayHours = {}, replaced = []) {
  const people = new Map();
  for (const e of entries) {
    const p = people.get(e.worker_id) || { worker_id: e.worker_id, name: e.worker_name || "", total: num(dayHours?.[e.worker_id]?.total_hours) };
    p.total += num(e.hours);
    people.set(e.worker_id, p);
  }
  for (const d of replaced) {
    const p = people.get(d.worker_id);
    if (p && dayHours?.[d.worker_id]) p.total -= num(d.hours);
  }
  return [...people.values()].map((p) => ({ ...p, total: r2(p.total) })).filter((p) => p.total > OVER_8);
}

export function over8Refusal(err) {
  const d = err?.response?.data?.detail;
  return d && typeof d === "object" && d.error_code === "OVER_8_CONFIRM_REQUIRED" ? d : null;
}

// The one question („Потвърждавам“) of every form that files hours; `t` — the screen's i18n.
export const askOver8 = (t) => (message) => window.confirm(`${message}\n\n${t("wp03.over8Ask")}`);

// Send; when the server asks about the day over 8 h → „Потвърждавам“ → send once more, confirmed.
// Returns null when the person does not confirm (nothing was written).
export async function sendWithOver8(send, confirmed, ask) {
  try {
    return await send(confirmed);
  } catch (err) {
    const d = over8Refusal(err);
    if (!d || confirmed) throw err;
    if (!ask(d.message)) return null;
    return send(true);
  }
}
