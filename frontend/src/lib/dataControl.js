/**
 * RC90 WP-15 — shared helpers of „Качество на данните“, „Одит“, merge and the project history.
 * One Idempotency-Key per confirmed action (R29): `sendOnce` keeps the key while the server
 * has not answered, so a retry is recognised as the same request.
 */
import API from "@/lib/api";
import { createIdempotencyHolder, idempotencyHeaders } from "@/lib/idempotency";

const holder = createIdempotencyHolder();

export async function sendOnce(url, body) {
  const key = holder.keyFor(url, body);
  try {
    const res = await API.post(url, body, idempotencyHeaders(key));
    holder.done();
    return res.data;
  } catch (err) {
    if (err.response) holder.done();
    throw err;
  }
}

/** A translation when there is one, else `fallback` (a new server value stays readable). */
export function label(t, key, fallback) {
  const out = t(key);
  return out && out !== key ? out : fallback;
}

export const MERGE_ROLES = ["Owner", "Admin"];

/** "finance.payment.create" → „Финанси · payment · създаване“ */
export function actionLabel(t, action) {
  const parts = String(action || "").split(".");
  if (parts.length === 1) return label(t, `wp15.audit.verb.${parts[0]}`, parts[0]);
  const area = label(t, `wp15.audit.area.${parts[0]}`, parts[0]);
  const verb = label(t, `wp15.audit.verb.${parts[parts.length - 1]}`, parts[parts.length - 1]);
  return [area, ...parts.slice(1, -1), verb].join(" · ");
}

const isPair = (v) => v && typeof v === "object" && !Array.isArray(v) && ("before" in v || "after" in v);
const plain = (v) => {
  if (v === null || v === undefined || v === "") return "—";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
};

/** The rows of an event's diff: [{ field, before, after }] or [{ field, value }]. */
export function diffRows(diff) {
  if (!diff || typeof diff !== "object") return [];
  if (isPair(diff) && Object.keys(diff).every((k) => k === "before" || k === "after")) {
    const { before, after } = diff;
    if ([before, after].every((x) => !x || (typeof x === "object" && !Array.isArray(x)))) {
      const fields = [...new Set([...Object.keys(before || {}), ...Object.keys(after || {})])];
      return fields.map((f) => ({ field: f, before: plain(before?.[f]), after: plain(after?.[f]) }))
        .filter((r) => r.before !== r.after);
    }
    return [{ field: "", before: plain(before), after: plain(after) }];
  }
  return Object.entries(diff).map(([field, v]) => (isPair(v)
    ? { field, before: plain(v.before), after: plain(v.after) }
    : { field, value: plain(v) }));
}

export function moment(value) {
  const s = String(value || "");
  if (!s) return "—";
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? s : d.toLocaleString("bg-BG", { dateStyle: "short", timeStyle: "short" });
}

export function day(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value || ""));
  return m ? `${m[3]}.${m[2]}.${m[1]}` : "—";
}

export const money = (value) => (Number(value) || 0).toLocaleString("bg-BG",
  { minimumFractionDigits: 2, maximumFractionDigits: 2 });
