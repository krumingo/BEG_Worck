/**
 * @jest-environment node
 */
// RC90 fix-03d — the lists a report starts from, kept on the phone: per person and company, sealed,
// with an age limit, gone at logout and when another person starts; nothing with the flag off.
if (!globalThis.crypto || !globalThis.crypto.subtle) {
  Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true });
}
let mockStore; const mockGet = jest.fn();
jest.mock("@/lib/offline/store", () => {
  const actual = jest.requireActual("@/lib/offline/store");
  return { ...actual, idbStore: () => { mockStore = actual.memoryStore(); return mockStore; } };
});
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: async () => ({ data: {} }) } }));

const { KEEP_MS, createSnapshot } = require("@/lib/offline/snapshot");
const { memoryStore } = require("@/lib/offline/store");
const { offlineQueue, servedFromPhone, startOfflineQueue, stopOfflineQueue } = require("@/lib/offline");
const { clearTenantLocalData, noteActiveTenant } = require("@/lib/pwa/clearLocalData");
const { keepForOffline, mySites, myDayLines, sitePeople, siteTasks } = require("@/lib/portal/api");

const A = { tenantId: "org-a", userId: "u-1" }; const B = { tenantId: "org-a", userId: "u-2" }; const A2 = { tenantId: "org-b", userId: "u-1" };
const rows = (store = mockStore) => [...store._data.meta.keys()].filter((k) => k.startsWith("snapshot:"));
const down = () => mockGet.mockImplementation(async () => { throw Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" }); });
const settle = () => new Promise((r) => { setTimeout(r, 30); });

const SITE = { project_id: "P1", name: "Къща Изток", code: "01", address_text: "ул. Тайна 1", parent_name: "", is_subproject: false, can_upload_photo: true,
  today_hours: 7, today_sessions: [{ worker_name: "Х" }], paused: { from: "2026-12-20", known: true, message: "Обектът е временно спрян", reason: "дългове" } };
let sites; let flag;
const up = () => mockGet.mockImplementation(async (url) => {
  if (url.startsWith("/sync/status")) return { data: { enabled: flag, revoked: false, server_time: new Date().toISOString() } };
  if (url === "/technician/my-sites") return { data: { sites } };
  if (url.endsWith("/tasks")) return { data: { tasks: [{ smr_type: "Зидария", qty_total: 12, unit: "m2" }, { smr_type: "" }] } };
  if (url.startsWith("/daily-reports/project-day-status/")) {
    return { data: { employees: [{ employee_id: "w1", first_name: "Първи", last_name: "Човек", avatar_url: "/a.jpg", phone: "0888", rate: 90, total_hours: 5, has_report: true }] } };
  }
  if (url === "/all-reports") return { data: { items: [{ id: "l1" }], total: 1, total_pages: 1 } };
  throw new Error(`unexpected ${url}`);
});

beforeEach(async () => {
  sites = [SITE]; flag = true;
  up();
  await clearTenantLocalData();
  await startOfflineQueue(A);
  mockGet.mockClear();
});
afterAll(() => stopOfflineQueue());

test("with a connection the lists are kept sealed, only the named fields; without one they come back", async () => {
  expect(await keepForOffline("Technician")).toBe(true);
  await settle();
  expect(rows()).toHaveLength(4);                                       // sites, tasks, people, the mark
  const plain = JSON.stringify([...mockStore._data.meta.entries()].filter(([k]) => k.startsWith("snapshot:")));
  for (const word of ["Къща", "Първи", "Зидария", "Тайна"]) expect(plain).not.toContain(word);
  down();
  expect(await mySites()).toEqual([{ project_id: "P1", name: "Къща Изток", code: "01", parent_name: "", is_subproject: false, can_upload_photo: true,
    paused: { from: "2026-12-20", known: true, message: "Обектът е временно спрян" } }]);
  expect(await siteTasks("P1")).toEqual([{ smr_type: "Зидария" }]);
  expect(await sitePeople("P1")).toEqual([{ employee_id: "w1", first_name: "Първи", last_name: "Човек" }]);
  expect(Math.abs(Date.now() - servedFromPhone("sites"))).toBeLessThan(5000);
  expect(await myDayLines("u-1", "2026-12-21")).toMatchObject({ items: [], unknown: true });
  up();
  expect(await myDayLines("u-1", "2026-12-21")).toMatchObject({ items: [{ id: "l1" }], unknown: false });
  expect(servedFromPhone("sites")).toBeNull();
});

test("the home screen does not load everything again within two hours; the owner keeps only the objects", async () => {
  await keepForOffline("Worker");
  expect(mockGet.mock.calls.some(([u]) => u.includes("project-day-status"))).toBe(false);   // a worker has no team
  mockGet.mockClear();
  expect(await keepForOffline("Worker")).toBe(false);
  expect(mockGet).not.toHaveBeenCalled();
  await clearTenantLocalData();
  await keepForOffline("Owner");
  expect(mockGet.mock.calls.map(([u]) => u)).toEqual(["/technician/my-sites"]);
});

test("logout leaves nothing, not even an answer that was on its way", async () => {
  await keepForOffline("Technician"); await settle();
  let release;
  mockGet.mockImplementation(() => new Promise((r) => { release = () => r({ data: { sites } }); }));
  const late = mySites();
  await clearTenantLocalData();
  expect(rows()).toEqual([]);
  release();
  await late; await settle();
  expect(rows()).toEqual([]);
  down();
  await expect(mySites()).rejects.toThrow("Network Error");
});

test("another person or company on the same phone neither sees nor keeps the lists of the first", async () => {
  for (const other of [B, A2]) {
    await startOfflineQueue(A); await keepForOffline("Technician"); await settle();
    expect(rows().length).toBeGreaterThan(0);
    await startOfflineQueue(other);
    expect(rows()).toEqual([]);
    down();
    await expect(mySites()).rejects.toThrow("Network Error");
    up();
  }
  const local = { data: { bw_pwa_tenant: "org-a" }, getItem: (k) => local.data[k] || null, setItem: (k, v) => { local.data[k] = v; }, removeItem: (k) => { delete local.data[k]; }, length: 0 };
  await startOfflineQueue(A); await mySites(); await settle();
  await noteActiveTenant("org-b", { local });
  expect(rows()).toEqual([]);
});

test("opening the app does not lose the lists: the start without a person clears nothing", async () => {
  await mySites(); await settle();
  await stopOfflineQueue();
  down();                                                               // opened with no connection at all
  expect(await startOfflineQueue(A)).toBe(true);
  expect(await mySites()).toHaveLength(1);
});

test("with the flag off nothing is kept and the error is the same as before", async () => {
  await mySites(); await settle();
  expect(rows()).toHaveLength(1);
  flag = false;
  await startOfflineQueue(A);
  expect(rows()).toEqual([]);
  await mySites(); await settle();
  expect(rows()).toEqual([]);
  expect(mockGet).toHaveBeenLastCalledWith("/technician/my-sites", undefined);
  expect(await keepForOffline("Technician")).toBe(false);
  down();
  await expect(mySites()).rejects.toThrow("Network Error");
});

test("a refusal is not covered with old data; an object that is no longer mine leaves nothing", async () => {
  await keepForOffline("Technician"); await settle();
  mockGet.mockImplementation(async () => { throw Object.assign(new Error("no"), { response: { status: 403 } }); });
  await expect(sitePeople("P1")).rejects.toThrow("no");
  await settle();
  expect(rows().some((k) => k.includes(":people:P1"))).toBe(false);
  up(); sites = [{ ...SITE, project_id: "P2" }];
  await mySites(); await settle();
  expect(rows().some((k) => k.endsWith("P1"))).toBe(false);
});

test("72 hours: older data is not shown and is deleted; a clock turned back does not prolong it", async () => {
  const store = memoryStore(); let t = Date.parse("2026-12-18T16:00:00Z");
  const s = createSnapshot({ store, session: () => A, isEnabled: () => true, now: () => t });
  await s.put("sites", [1]);
  t += KEEP_MS - 1;
  expect(await s.get("sites")).toEqual({ value: [1], savedAt: Date.parse("2026-12-18T16:00:00Z") });
  t += 1;
  expect(await s.get("sites")).toBeNull();
  expect(rows(store)).toEqual([]);
  await s.put("sites", [2]);
  t -= 24 * 3600 * 1000;
  await s.prune();
  expect(rows(store)).toEqual([]);
});
