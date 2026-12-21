/**
 * RC90 fix-03d — the portal opened with no connection at all: a report is started from the lists on
 * the phone and goes to the queue. What is kept, for whom and for how long — lib/offline/__tests__/snapshot.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

let mockSearch = "";
jest.mock("react-router-dom", () => ({ __esModule: true, useNavigate: () => jest.fn(), useLocation: () => ({ pathname: "/portal/report", search: mockSearch, state: null }),
  useParams: () => ({}), useSearchParams: () => [new URLSearchParams(mockSearch)] }), { virtual: true });
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });
const mockGet = jest.fn(); const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: jest.fn() } }));
let mockUser;
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/media", () => ({ MediaUploader: ({ testId }) => <button data-testid={testId}>снимка</button> }));
jest.mock("@/components/media/mediaApi", () => ({ uploadFile: jest.fn() }));
let mockKept; let mockItems; const mockEnqueue = jest.fn(); const mockDiscard = jest.fn(); const mockPut = jest.fn(async () => true);
jest.mock("@/lib/offline", () => {
  const { createStore, useStore } = require("@/lib/pwa/store");
  const at = createStore({});
  const down = (e) => !!e && !e.response;
  return { isConnectivityError: down, useOfflineQueue: () => ({ enabled: true, items: mockItems }), useKeptAt: () => useStore(at),
    servedFromPhone: (slot) => at.get()[slot] || null, readTimeout: () => ({ timeout: 10000 }),
    snapshot: { drop: async () => {}, mark: () => 0, get: async () => null, put: (...a) => mockPut(...a) },
    readOrKept: async (slot, load) => {
      try { const d = await load(); at.set(({ [slot]: _x, ...rest }) => rest); return d; } catch (e) {
        if (!down(e) || !mockKept[slot]) throw e;
        at.set((s) => ({ ...s, [slot]: mockKept.at }));
        return mockKept[slot];
      }
    },
    offlineQueue: { isEnabled: () => true, read: jest.fn(), discard: (...a) => mockDiscard(...a) },
    sendOrQueue: async ({ opType, payload, send }) => {
      try { return { queued: false, response: await send() }; } catch (e) { if (!down(e)) throw e; mockEnqueue(opType, payload); return { queued: true }; }
    } };
});

import { toast } from "sonner";
import QuickManagementPage from "@/pages/portal/QuickManagementPage";
import ReportPage from "@/pages/portal/ReportPage";
import TeamPage from "@/pages/portal/TeamPage";
import TodayPage from "@/pages/portal/TodayPage";
import { markNetworkFailure, markNetworkOk } from "@/lib/pwa/connectivity";

const SITES = [{ project_id: "A", name: "Обект А", can_upload_photo: true, paused: null }, { project_id: "B", name: "Обект Б", can_upload_photo: true, paused: null }];
const AT = new Date(2026, 11, 21, 7, 45).getTime();
const tap = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };
const work = async (row, name) => {
  await tap(`${row}-activity`);
  fireEvent.click(await screen.findByText(name, { selector: "button" }));
  await waitFor(() => expect(screen.queryByTestId("activity-picker")).toBeNull());
  fireEvent.click(screen.getByTestId(`${row}-hours-plus`));
};
const noNet = async () => { markNetworkFailure(); throw new Error("Network Error"); };

beforeEach(() => {
  jest.clearAllMocks(); mockSearch = ""; mockItems = [];
  mockUser = { id: "t1", role: "Technician", first_name: "Име" };
  mockKept = { at: AT, sites: SITES, "tasks:A": [{ smr_type: "Мазилка" }], "people:A": [{ employee_id: "p1", first_name: "Първи", last_name: "Човек" }, { employee_id: "p2", first_name: "Втори", last_name: "Човек" }] };
  mockGet.mockImplementation(noNet); mockPost.mockImplementation(noNet);
});
afterEach(() => act(() => markNetworkOk()));

test("my report: the objects and activities are there, the screen says from when, the report goes to the phone", async () => {
  render(<ReportPage />);
  expect((await screen.findByTestId("kept-data")).textContent).toMatch(/Без връзка, данни от 21.*7:45/);
  expect(screen.getByTestId("sent-unknown")).toBeTruthy();
  await tap("pick-sites"); await tap("pick-A"); await tap("site-picker-done");
  await work("work-A-0", "Мазилка");
  await tap("report-send");
  expect(mockEnqueue).toHaveBeenCalledWith("labor.day_report", expect.objectContaining({ entries: [expect.objectContaining({ project_id: "A", activity: "Мазилка" })] }));
  expect(toast.success).toHaveBeenCalledWith("Записан на телефона, ще се изпрати при връзка");
});

test("the team: names without „няма отчет“, which nobody can know now", async () => {
  mockSearch = "?project_id=A";
  render(<TeamPage />);
  await screen.findByTestId("person-p1");
  expect(screen.getByTestId("team-unknown")).toBeTruthy();
  expect(screen.getByTestId("person-p1").textContent).toBe("Първи Човек");
  expect(screen.getByTestId("team-all-missing").textContent).toBe("Всички от екипа (2)");
  await tap("team-add");
  expect(await screen.findByTestId("add-person-offline")).toBeTruthy();
});

test("⚡ from the kept objects", async () => {
  render(<QuickManagementPage />);
  await screen.findByTestId("mgmt-B"); expect(screen.getByTestId("kept-data")).toBeTruthy();
  await tap("mgmt-B"); await tap("management-send");
  expect(mockEnqueue).toHaveBeenCalledWith("labor.quick_management", expect.objectContaining({ items: [{ project_id: "B", hours: 1 }] }));
});

test("the connection is back: the screen loads again by itself and the notice goes", async () => {
  render(<QuickManagementPage />);
  await screen.findByTestId("kept-data");
  mockGet.mockImplementation(async () => ({ data: { sites: SITES } }));
  await act(async () => { markNetworkOk(); });
  await waitFor(() => expect(screen.queryByTestId("kept-data")).toBeNull());
});

test("nothing kept (or too old): the same error as before", async () => {
  mockKept = {};
  render(<ReportPage />);
  expect((await screen.findByTestId("load-error")).textContent).toMatch(/Няма връзка/);
  expect(screen.queryByTestId("kept-data")).toBeNull();
});

test("the home screen fills the phone while there is a connection", async () => {
  mockGet.mockImplementation(async (url) => {
    if (url === "/technician/my-sites") return { data: { sites: SITES } };
    if (url.endsWith("/tasks")) return { data: { tasks: [] } };
    if (url.includes("project-day-status/B")) throw Object.assign(new Error("no"), { response: { status: 403 } });
    return { data: { employees: [], items: [], days: [] } };
  });
  render(<TodayPage />);
  await waitFor(() => expect(mockPut).toHaveBeenCalledWith("full", 1, 0));   // one refused object stops nothing
  expect(mockGet.mock.calls.filter(([u]) => u.endsWith("/tasks"))).toHaveLength(2);
});

test("a refused report can be removed from here too, asked first", async () => {
  mockItems = [{ local_id: "r1", op_type: "labor.day_report", status: "needs_review", captured_at: "2026-12-21T08:00:00Z", on_server: true,
    result: { error_code: "HTTP_400", message: "Обектът \"А\" е Приключен." } }];
  render(<QuickManagementPage />);
  await tap("offline-discard-r1");
  expect(mockDiscard).not.toHaveBeenCalled();
  await tap("offline-discard-confirm");
  expect(mockDiscard).toHaveBeenCalledWith("r1");
});
