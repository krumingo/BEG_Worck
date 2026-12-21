/**
 * RC90 WP-16 — the unsent problem stays on the phone: object, text, the ids of the photos that are
 * already uploaded and the key of the last try. A lost answer and a reload keep the key, so the
 * second send of the same thing is the same problem for the server, not a new one.
 */
import { newIdempotencyKey } from "@/lib/idempotency";

const slot = (userId) => `bw.problem.draft.${userId || "-"}`;

export function readDraft(userId) {
  try {
    const d = JSON.parse(localStorage.getItem(slot(userId)) || "null");
    return d && typeof d === "object" ? d : null;
  } catch { return null; }
}
export function saveDraft(userId, draft) {
  try {
    if (!draft.text && !(draft.files || []).length && !draft.key) localStorage.removeItem(slot(userId));
    else localStorage.setItem(slot(userId), JSON.stringify(draft));
  } catch { /* storage blocked: the screen still holds everything */ }
}
export function clearDraft(userId) {
  try { localStorage.removeItem(slot(userId)); } catch { /* nothing stored either */ }
}

/** The key for this body: the old one while the body is the same, else a new one. */
export function keyFor(last, body) {
  const print = JSON.stringify([body.project_id, body.text, body.file_ids]);
  return last && last.print === print ? last : { print, value: newIdempotencyKey() };
}
