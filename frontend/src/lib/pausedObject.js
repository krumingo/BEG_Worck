// RC90 WP-03 (Р203): a temporarily paused object takes presence and a report only with a reason.
// The server decides (422 PROJECT_PAUSED_REASON_REQUIRED); the screen shows its warning
// „Обектът е временно спрян от <дата>“, asks for the reason and sends once more with it.
import { askOver8, sendWithOver8 } from "@/lib/over8";

export const PRESENT = ["Present", "Late", "WeekendWork", "Overtime"];

export function pausedRefusal(err) {
  const d = err?.response?.data?.detail;
  return d && typeof d === "object" && d.error_code === "PROJECT_PAUSED_REASON_REQUIRED" ? d : null;
}

// `paused` ({from, message}) as my-sites / site detail / my-today return it: does it hold today?
export function pausedToday(paused, now = new Date()) {
  const p = (v) => String(v).padStart(2, "0");
  return !!paused?.from && paused.from <= `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())}`;
}

// The warning and the reason; null — no reason given (nothing is sent).
export const askPauseReason = (t, known = "") => (message) =>
  (window.prompt(`${message}\n\n${t("wp03.pausedAsk")}`, known) || "").trim() || null;

// send(extra): extra is {} or {pause_reason}. Returns null when no reason is given.
export async function sendWithPauseReason(send, reason, ask) {
  try {
    return await send(reason ? { pause_reason: reason } : {});
  } catch (err) {
    const d = pausedRefusal(err);
    if (!d || reason) throw err;
    const why = ask(d.message);
    return why ? send({ pause_reason: why }) : null;
  }
}

// Every form that files hours: „над 8 ч.“ (Р182) and the paused object (Р203), in any order.
// send(extra) — extra: {over_8_confirmed, pause_reason?}
export function sendLabor(send, t, { over8 = false, reason = null, ask = askPauseReason(t) } = {}) {
  let confirmedOnce = over8;
  return sendWithPauseReason((pause) => sendWithOver8((confirmed) => {
    confirmedOnce = confirmed;
    return send({ over_8_confirmed: confirmed, ...pause });
  }, confirmedOnce, askOver8(t)), reason, ask);
}
