// RC90 fix-03d — what the field portal needs to START a report without a connection: my objects,
// their people and activities, as last loaded. Kept in the database of the offline queue (store.js,
// `meta`), sealed with the owner's key (crypto.js) — no second store and no Cache Storage (the
// service worker never stores /api).
//
// * One owner = tenant + user. Everything of every owner goes at logout, at an ended session and at
//   a tenant switch (clear), and what another person left goes when the next one starts (prune).
// * KEEP_MS: older data is not shown any more and is deleted. The server checks everything again.
// * Nothing is kept while the `offline_queue` flag is off.
import { ownerOf, ownerKey, seal, open } from "./crypto";

const PREFIX = "snapshot:";
export const KEEP_MS = 72 * 3600 * 1000;          // Friday afternoon → Monday morning
const CLOCK_SLACK_MS = 10 * 60 * 1000;

export function createSnapshot({ store, session, isEnabled, now = () => Date.now(),
  subtle = globalThis.crypto && globalThis.crypto.subtle } = {}) {
  let epoch = 0;                                   // +1 at every clear: an answer on its way is not kept
  const owner = () => {
    const s = session();
    return s && isEnabled() ? ownerOf(s.tenantId, s.userId) : null;
  };
  const rowKey = (o, slot) => `${PREFIX}${o}:${slot}`;
  const alive = (row) => !!row && row.saved_at <= now() + CLOCK_SLACK_MS && now() - row.saved_at < KEEP_MS;
  const mine = async () => (await store.all("meta")).filter(([k]) => String(k).startsWith(PREFIX));

  async function put(slot, value, mark = epoch) {
    const o = owner();
    if (!o || mark !== epoch) return false;
    const sealed = await seal(await ownerKey(store, o, subtle), o, value, subtle);
    if (mark !== epoch || owner() !== o) return false;
    await store.put("meta", rowKey(o, slot), { saved_at: now(), sealed });
    if (mark !== epoch) { await store.del("meta", rowKey(o, slot)); return false; }
    return true;
  }

  /** → { value, savedAt } or null (nothing kept, too old, another person's). */
  async function get(slot) {
    const o = owner();
    if (!o) return null;
    const row = await store.get("meta", rowKey(o, slot));
    if (!row) return null;
    if (alive(row)) {
      try {
        const value = await open(await ownerKey(store, o, subtle), o, row.sealed, subtle);
        return { value, savedAt: row.saved_at };
      } catch { /* the key is gone: useless */ }
    }
    await store.del("meta", rowKey(o, slot));
    return null;
  }

  async function drop(test) {
    const o = owner();
    if (!o) return;
    const head = rowKey(o, "");
    for (const [k] of await mine()) if (k.startsWith(head) && test(k.slice(head.length))) await store.del("meta", k);
  }

  function clear() {
    epoch += 1;                                    // at once, before the first await
    return mine().then((rows) => Promise.all(rows.map(([k]) => store.del("meta", k))));
  }

  /** At start: another person's rows and the old ones go; with the flag off — everything. */
  async function prune() {
    const o = owner();
    for (const [k, row] of await mine()) {
      if (!o || !k.startsWith(rowKey(o, "")) || !alive(row)) await store.del("meta", k);
    }
  }

  return { put, get, drop, clear, prune, mark: () => epoch };
}
