// PWA-02 — the app's offline queue (singleton) and its wiring to the session.
import API from "@/lib/api";
import { idbStore } from "./store";
import { createQueue, isOnlineOnly, ONLINE_ONLY_MESSAGE, STATUS } from "./queue";
import { createSnapshot } from "./snapshot";
import { createStore as createObservable, useStore } from "../pwa/store";
import { clearTenantLocalData, registerCleaner } from "../pwa/clearLocalData";

export { STATUS, isOnlineOnly, ONLINE_ONLY_MESSAGE };

export const BLOCKED_PATH = "/device-blocked";
const FLUSH_EVERY_MS = 60 * 1000;

const store = idbStore();

export const offlineQueue = createQueue({
  store,
  api: API,
  onRevoked: () => {
    // R61-6: the local database is already destroyed; caches and storage go too.
    clearTenantLocalData().finally(() => {
      if (typeof window !== "undefined" && window.location.pathname !== BLOCKED_PATH) {
        window.location.href = BLOCKED_PATH;
      }
    });
  },
});

// fix-03d: the lists a report starts from, as last loaded (see snapshot.js).
export const snapshot = createSnapshot({ store, session: () => offlineQueue.session(), isEnabled: () => offlineQueue.isEnabled() });
const keptAt = createObservable({}); // slot → when the data now on the screen was loaded
registerCleaner(() => { keptAt.set({}); return snapshot.clear(); });

let timer = null;
let wired = false;
let starting = Promise.resolve(false); // the queue knows its person and its flag after this

function wireOnce() {
  if (wired || typeof window === "undefined") return;
  wired = true;
  window.addEventListener("online", () => { offlineQueue.flush({ force: true }).catch(() => {}); });
  // Background Sync (where the browser has it): the service worker asks an open page to flush.
  if (navigator.serviceWorker) {
    navigator.serviceWorker.addEventListener("message", (e) => {
      if (e.data && e.data.type === "BW_SYNC_FLUSH") offlineQueue.flush().catch(() => {});
    });
  }
}

export function startOfflineQueue(session) {
  starting = startSession(session);
  return starting;
}

async function startSession(session) {
  wireOnce();
  const enabled = await offlineQueue.start(session).catch(() => false);
  await snapshot.prune().catch(() => {});
  if (timer) clearInterval(timer);
  timer = null;
  if (enabled) {
    offlineQueue.flush().catch(() => {});
    timer = setInterval(() => { offlineQueue.flush().catch(() => {}); }, FLUSH_EVERY_MS);
  }
  return enabled;
}

export function stopOfflineQueue() {
  if (timer) clearInterval(timer);
  timer = null;
  // R61-5: the records stay encrypted on the phone; only the session ends.
  return offlineQueue.start(null);
}

// Ask the browser for a one-off background sync after something was queued.
export async function requestBackgroundSync() {
  try {
    const reg = await navigator.serviceWorker.ready;
    if (reg && reg.sync) await reg.sync.register("bw-offline-queue");
  } catch { /* not supported: flushed on `online` and on open */ }
}

export function useOfflineQueue() {
  return useStore(offlineQueue.state);
}

// Is this an error that means "no connection" (so the record should be queued)?
export function isConnectivityError(err) {
  return !!err && !err.response && err.code !== "ERR_CANCELED";
}

// Send online; when the offline queue is on and there is no connection, keep the record on
// the phone instead (encrypted) and send it later. Money and approvals never come here.
export async function sendOrQueue({ opType, payload, send, projectId = null, file = null }) {
  const enabled = offlineQueue.isEnabled();
  const queue = async () => {
    const localId = await offlineQueue.enqueue(opType, payload, { projectId, file });
    requestBackgroundSync();
    return { queued: true, localId };
  };
  if (enabled && typeof navigator !== "undefined" && navigator.onLine === false) return queue();
  try {
    return { queued: false, response: await send() };
  } catch (err) {
    if (enabled && isConnectivityError(err)) return queue();
    throw err;
  }
}

const setKept = (slot, at) => keptAt.set((s) => {
  if ((s[slot] || null) === at) return s;
  const { [slot]: _old, ...rest } = s;
  return at ? { ...rest, [slot]: at } : rest;
});

const READ_TIMEOUT_MS = 10 * 1000;
/** For the reads below: with the queue on, a weak signal gives way to the kept list. */
export const readTimeout = () => (offlineQueue.isEnabled() ? { timeout: READ_TIMEOUT_MS } : {});

/**
 * Load a list and keep `slim(list)` on the phone; without a connection give the kept one. A refusal
 * of the server is never covered with old data. With the flag off this is just load().
 */
export async function readOrKept(slot, load, slim) {
  const mark = snapshot.mark();
  let data;
  try {
    data = await load();
  } catch (err) {
    if (!isConnectivityError(err)) {
      if ([403, 404].includes(err?.response?.status)) snapshot.drop((s) => s === slot).catch(() => {});
      throw err;
    }
    await starting.catch(() => {});
    const kept = await snapshot.get(slot).catch(() => null);
    if (!kept) throw err;
    setKept(slot, kept.savedAt);
    return kept.value;
  }
  setKept(slot, null);
  starting.then(() => snapshot.put(slot, slim(data), mark)).catch(() => {});
  return data;
}
/** When the data of this slot was loaded, if it comes from the phone now; else null. */
export const servedFromPhone = (slot) => keptAt.get()[slot] || null;
export const useKeptAt = () => useStore(keptAt);

export const QUEUED_MESSAGE = STATUS.saved;
