/**
 * RC90 fix-03c — a report without a connection: kept in the offline queue (PWA-02) with the key of
 * the online attempt, shown as waiting, and — when the server refuses it — corrected in its form.
 * The queue itself (encryption, sending, receipts) is tested in lib/offline/__tests__.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockNavigate = jest.fn();
let mockLocation = { pathname: "/portal/report", search: "", state: null };
jest.mock("react-router-dom", () => ({ __esModule: true,
  useNavigate: () => mockNavigate, useLocation: () => mockLocation, useParams: () => ({}),
  useSearchParams: () => [new URLSearchParams(mockLocation.search)] }), { virtual: true });
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });
const mockGet = jest.fn(); const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: jest.fn() } }));
let mockUser = { id: "w1", role: "Worker", first_name: "Работник" };
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/media", () => ({ MediaUploader: ({ upload, testId }) =>
  <button data-testid={testId} onClick={() => upload({ name: "a.jpg" }, {}).catch(() => {})}>снимка</button> }));
jest.mock("@/components/media/mediaApi", () => ({ uploadFile: async () => { throw new Error("Network Error"); } }));
let mockQueue; const mockEnqueue = jest.fn(); const mockRead = jest.fn(); const mockDiscard = jest.fn();
jest.mock("@/lib/offline", () => {
  const isConnectivityError = (e) => !!e && !e.response;
  return { isConnectivityError, useOfflineQueue: () => mockQueue,
    offlineQueue: { isEnabled: () => true, read: (...a) => mockRead(...a), discard: (...a) => mockDiscard(...a) },
    useKeptAt: () => ({}), servedFromPhone: () => null, readTimeout: () => ({}), readOrKept: (_slot, load) => load(), snapshot: { drop: async () => {}, mark: () => 0 },
    sendOrQueue: async ({ opType, payload, send, projectId }) => {
      try { return { queued: false, response: await send() }; } catch (e) {
        if (!isConnectivityError(e)) throw e;
        mockEnqueue(opType, payload, projectId);
        return { queued: true, localId: "loc" };
      }
    } };
});

import { toast } from "sonner";
import ReportPage from "@/pages/portal/ReportPage";
import TeamPage from "@/pages/portal/TeamPage";
import QuickManagementPage from "@/pages/portal/QuickManagementPage";
import { refuse } from "@/pages/portal/testKit";
import { addDays, todayStr } from "@/lib/portal/rules";

const TODAY = todayStr(); const YESTERDAY = addDays(TODAY, -1);
const SITES = [{ project_id: "A", name: "Обект А", can_upload_photo: true }, { project_id: "B", name: "Обект Б", can_upload_photo: true }];
const row = (patch) => ({ local_id: "r1", op_type: "labor.day_report", status: "pending", captured_at: `${TODAY}T08:00:00.000Z`, ...patch });
const tap = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };
const gets = (url) => mockGet.mock.calls.filter(([u]) => u === url).length;
const offline = () => mockPost.mockRejectedValue(new Error("Network Error"));

beforeEach(() => {
  jest.clearAllMocks();
  mockLocation = { pathname: "/portal/report", search: "", state: null };
  mockUser = { id: "w1", role: "Worker", first_name: "Работник" };
  mockQueue = { enabled: true, items: [] };
  mockDiscard.mockResolvedValue(true);
  mockGet.mockImplementation(async (url) => {
    if (url === "/technician/my-sites") return { data: { sites: SITES } };
    if (url === "/all-reports") return { data: { items: [], total: 0, total_pages: 1 } };
    if (url.startsWith("/daily-reports/project-day-status/")) return { data: { employees: [{ employee_id: "p1", first_name: "Първи", last_name: "Човек" }] } };
    if (url === "/technician/worker-day-hours") return { data: { workers: {} } };
    if (url.endsWith("/tasks")) return { data: { tasks: [] } };
    throw new Error(`unexpected GET ${url}`);
  });
});

const REFUSED = { local_id: "r1", op_type: "labor.day_report", captured_at: `${YESTERDAY}T10:00:00.000Z`,
  payload: { entries: [{ project_id: "A", activity: "Мазилка", hours: 6, notes: null, file_ids: [] }, { project_id: "B", activity: "Кофраж", hours: 1, notes: "мокро", file_ids: ["f1"] }] } };
const openFix = async (Page, record) => {
  mockRead.mockResolvedValue(record);
  mockLocation = { ...mockLocation, search: "?fix=r1" };
  render(<Page />);
  await screen.findByTestId("offline-fixing");
};

test("no connection: the report is on the phone with the key of the attempt, the form is empty", async () => {
  mockRead.mockResolvedValue({ ...REFUSED, captured_at: `${TODAY}T00:00:00.000Z`, payload: { ...REFUSED.payload, date: TODAY } });
  mockLocation.search = "?fix=r1";
  render(<ReportPage />);
  await screen.findByTestId("offline-fixing");
  offline();
  await tap("report-send");
  expect(mockEnqueue).toHaveBeenCalledTimes(1);
  const [op, payload] = mockEnqueue.mock.calls[0];
  const [url, body, config] = mockPost.mock.calls[0];
  expect([op, url]).toEqual(["labor.day_report", "/labor/day-report"]);
  expect(payload).toEqual({ ...body, request_key: config.headers["Idempotency-Key"] });
  expect(payload.date).toBeUndefined();                      // today: the day it was written
  expect(payload.entries.map((e) => [e.project_id, e.hours, e.file_ids])).toEqual([["A", 6, []], ["B", 1, ["f1"]]]);
  expect(toast.success).toHaveBeenCalledWith("Записан на телефона, ще се изпрати при връзка");
  expect(screen.queryByTestId("report-send")).toBeNull();
  expect(mockDiscard).toHaveBeenCalledWith("r1");
});

test("what waits is counted, a refused one keeps the reason, a sent one refreshes the day", async () => {
  mockQueue = { enabled: true, items: [row(), row({ local_id: "r2", op_type: "labor.team_report", status: "saved" }), row({ local_id: "x", op_type: "attendance.mark" }),
    row({ local_id: "r3", status: "needs_review", result: { error_code: "DAY_HOURS_LIMIT", message: "26 ч. — едно денонощие има 24 часа." } }),
    row({ local_id: "r4", status: "needs_review", sub: "late", result: { late_id: "l" } }), row({ local_id: "r5", status: "conflict", result: { kind: "already_recorded" } })] };
  const { rerender } = render(<ReportPage />);
  await screen.findByTestId("pick-sites");
  expect(screen.getByTestId("offline-waiting")).toHaveTextContent("Записан на телефона, ще се изпрати при връзка");
  expect(screen.getByTestId("offline-waiting-count")).toHaveTextContent("Чакащи отчети: 2");
  expect(screen.getByTestId("offline-waiting")).toHaveTextContent("Снимки не се пазят на телефона");
  expect(screen.getByTestId("offline-refused-reason")).toHaveTextContent("едно денонощие има 24 часа");
  expect(screen.getByTestId("offline-late")).toHaveTextContent("докато офисът не го потвърди");
  expect(screen.getByTestId("offline-conflict")).toHaveTextContent("Решава офисът");
  await tap("offline-fix-r3");
  expect(mockNavigate).toHaveBeenCalledWith("/portal/report?fix=r3", expect.anything());
  const n = gets("/all-reports");
  mockQueue = { enabled: true, items: [row({ status: "synced" })] };
  await act(async () => { rerender(<ReportPage />); });
  expect(gets("/all-reports")).toBe(n + 1);
  expect(screen.queryByTestId("offline-reports")).toBeNull();
});

test("a refused report of yesterday is corrected for yesterday, through „Закъснял — чака офиса“", async () => {
  await openFix(ReportPage, REFUSED);
  expect(screen.queryByTestId("report-day-today")).toBeNull();
  expect(screen.getByTestId("work-B-0-note")).toHaveValue("мокро");
  await tap("report-send");
  expect(mockPost).not.toHaveBeenCalled();
  expect(screen.getByTestId("reason-input").value).toMatch(/Писан на телефона на .* поправен след отказ/);
  mockPost.mockRejectedValueOnce(refuse(400, { error_code: "X", message: "Пак не" }));
  await tap("reason-confirm");
  expect(await screen.findByTestId("report-problem")).toHaveTextContent("Пак не");
  expect(mockDiscard).not.toHaveBeenCalled();                // refused again → the old one stays
  mockPost.mockResolvedValueOnce({ data: { late_request: true, total_hours: 7, lines: [] } });
  await tap("report-send");
  await tap("reason-confirm");
  const body = mockPost.mock.calls[1][1];
  expect(body).toMatchObject({ date: YESTERDAY, late_request: true });
  expect(body.reason).toMatch(/поправен след отказ/);
  await waitFor(() => expect(mockDiscard).toHaveBeenCalledWith("r1"));
  expect(mockNavigate).toHaveBeenCalledWith("/portal/report", expect.objectContaining({ replace: true }));
});

test("a record of another kind, or one that is gone, does not touch the form", async () => {
  mockRead.mockResolvedValue({ ...REFUSED, op_type: "labor.team_report" });
  mockLocation.search = "?fix=r1";
  render(<ReportPage />);
  await screen.findByTestId("pick-sites");
  expect(screen.queryByTestId("offline-fixing")).toBeNull();
  expect(screen.queryByTestId("report-send")).toBeNull();
});

test("the team: a refused record opens with its people, hours and works; offline it is kept again", async () => {
  mockUser = { id: "t1", role: "Technician", first_name: "Техник" };
  mockLocation = { pathname: "/portal/team", search: "", state: null };
  await openFix(TeamPage, { local_id: "r1", op_type: "labor.team_report", captured_at: `${TODAY}T00:00:00.000Z`, payload: { date: TODAY, project_id: "A",
    workers: [{ worker_id: "p1", worker_name: "Първи Човек", hours: 8, activity: "Мазилка" }, { worker_id: "p2", worker_name: "Втори Човек", hours: 5, activity: "Кофраж" }] } });
  expect(screen.getByTestId("own-p2")).toHaveTextContent("Втори Човек");
  offline();
  await tap("team-send");
  await waitFor(() => expect(mockEnqueue).toHaveBeenCalledTimes(1));
  const [op, payload, project] = mockEnqueue.mock.calls[0];
  expect([op, project]).toEqual(["labor.team_report", "A"]);
  expect(payload.workers.map((w) => [w.worker_id, w.hours, w.activity])).toEqual([["p1", 8, "Мазилка"], ["p2", 5, "Кофраж"]]);
  expect(mockDiscard).toHaveBeenCalledWith("r1");
});

test("⚡ over 8 h is asked before the record goes to the phone", async () => {
  mockUser = { id: "o1", role: "Owner", first_name: "Собственик" };
  mockLocation = { pathname: "/portal/management", search: "", state: null };
  await openFix(QuickManagementPage, { local_id: "r1", op_type: "labor.quick_management", captured_at: `${TODAY}T00:00:00.000Z`,
    payload: { date: TODAY, items: [{ project_id: "A", hours: 5 }, { project_id: "B", hours: 4 }] } });
  offline();
  await tap("management-send");
  expect(mockPost).not.toHaveBeenCalled();
  await tap("over8-confirm");
  expect(mockEnqueue).toHaveBeenCalledWith("labor.quick_management", expect.objectContaining({ over_8_confirmed: true,
    items: [{ project_id: "A", hours: 5 }, { project_id: "B", hours: 4 }] }), null);
  expect(screen.queryByTestId("management-done")).toBeNull();     // not „saved as checked“ yet
});

test("a photo without a connection: the screen says it is NOT kept", async () => {
  await openFix(ReportPage, REFUSED);
  await tap("work-A-0-photo");
  expect(await screen.findByTestId("work-A-0-photo-lost")).toHaveTextContent("Снимката НЕ е запазена");
});
