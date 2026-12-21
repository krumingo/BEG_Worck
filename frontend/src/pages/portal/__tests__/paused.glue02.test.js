/**
 * RC90 glue-02 — a paused object (Р203) in „Отчет“, „Екип“, ⚡ and the presence, also without a
 * connection; risky work without a photo (BOT1-20).
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

let mockSearch = "";
jest.mock("react-router-dom", () => ({ __esModule: true, useNavigate: () => jest.fn(), useParams: () => ({}),
  useLocation: () => ({ pathname: "/portal/report", search: mockSearch, state: null }),
  useSearchParams: () => [new URLSearchParams(mockSearch)] }), { virtual: true });
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });
const mockGet = jest.fn(); const mockPost = jest.fn(); const mockPut = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) } }));
let mockQueue = null;                       // set = no connection, the records land here
jest.mock("@/lib/offline", () => ({ __esModule: true, useOfflineQueue: () => ({ enabled: false, items: [] }), useKeptAt: () => ({}), servedFromPhone: () => null, readTimeout: () => ({}), readOrKept: (_slot, load) => load(), snapshot: { drop: async () => {}, mark: () => 0 },
    sendOrQueue: async (op) => {
  if (!mockQueue) return { queued: false, response: await op.send() };
  mockQueue.push(op); return { queued: true, localId: "l1" }; } }));
let mockUser;
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/media", () => ({ MediaUploader: ({ onUploaded, testId, contextType, contextId }) =>
  <button data-testid={testId} data-context={`${contextType}:${contextId}`} onClick={() => onUploaded([{ file_id: "f1" }])}>снимка</button> }));

import ReportPage from "@/pages/portal/ReportPage";
import TeamPage from "@/pages/portal/TeamPage";
import QuickManagementPage from "@/pages/portal/QuickManagementPage";
import { refuse } from "@/pages/portal/testKit";
import { isRisky } from "@/lib/portal/rules";

const WARN = "Обектът е временно спрян от 01.12.2026.";
const PAUSED = { from: "2020-01-01", known: true, message: WARN };
const REFUSED = () => refuse(422, { error_code: "PROJECT_PAUSED_REASON_REQUIRED", project_id: "A", message: WARN });
let paused; let lines;
const tap = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };
const write = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const work = async (row, name) => {
  await tap(`${row}-activity`);
  fireEvent.click(await screen.findByText(name, { selector: "button" }));
  await waitFor(() => expect(screen.queryByTestId("activity-picker")).toBeNull());
  fireEvent.click(screen.getByTestId(`${row}-hours-plus`));
};
beforeEach(() => {
  jest.clearAllMocks(); mockQueue = null; mockSearch = "?project_id=A"; paused = PAUSED; lines = [];
  mockUser = { id: "w1", role: "Worker", first_name: "Име" };
  mockPost.mockReset();
  mockPost.mockResolvedValue({ data: { lines: [], total_hours: 0.5 } });
  mockGet.mockImplementation((url) => {
    const ok = (data) => Promise.resolve({ data });
    if (url === "/technician/my-sites") return ok({ sites: [{ project_id: "A", name: "Обект А", paused }, { project_id: "B", name: "Обект Б", paused: null }] });
    if (url === "/all-reports") return ok({ items: lines, total: lines.length, total_pages: 1 });
    if (/\/tasks$/.test(url)) return ok({ tasks: [{ smr_type: "Мазилка" }, { smr_type: "Хидроизолация баня" }] });
    if (url.startsWith("/daily-reports/project-day-status/")) return ok({ employees: [{ employee_id: "w2", first_name: "Втори", last_name: "" }] });
    if (url === "/technician/worker-day-hours") return ok({ workers: {} });
    if (url === "/daily-reports/r1") return ok({ reject_reason: "грешка", day_entries: [{ line_id: "r1", hours_worked: 1, work_description: "Мазилка" }] });
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
});

test("report: the warning is there before the send; nothing goes without a reason", async () => {
  render(<ReportPage />);
  await screen.findByTestId("work-A-0");
  expect(screen.getByTestId("paused-warning").textContent).toBe(WARN);
  await work("work-A-0", "Мазилка");
  await tap("report-send");
  expect(mockPost).not.toHaveBeenCalled();
  expect(screen.getByTestId("report-problem").textContent).toContain("Напиши причината");
  write("paused-reason", " авария на водата ");
  await tap("report-send");
  expect(mockPost.mock.calls[0][0]).toBe("/labor/day-report");
  expect(mockPost.mock.calls[0][1].pause_reason).toBe("авария на водата");
});

test("report: paused a minute ago — the server's refusal opens the field, the second send carries the reason", async () => {
  paused = null;
  render(<ReportPage />);
  await screen.findByTestId("work-A-0");
  expect(screen.queryByTestId("paused")).toBeNull();
  await work("work-A-0", "Мазилка");
  mockPost.mockReset(); mockPost.mockRejectedValueOnce(REFUSED()).mockResolvedValue({ data: { lines: [], total_hours: 0.5 } });
  await tap("report-send");
  expect(mockPost.mock.calls[0][1]).not.toHaveProperty("pause_reason");
  expect((await screen.findByTestId("paused-warning")).textContent).toBe(WARN);
  write("paused-reason", "авария");
  await tap("report-send");
  expect(mockPost.mock.calls[1][1].pause_reason).toBe("авария");
});

test("presence: online with the reason; without a connection both are kept on the phone, the presence first", async () => {
  render(<ReportPage />);
  await screen.findByTestId("work-A-0");
  await work("work-A-0", "Мазилка");
  write("paused-reason", "авария");
  const noPresence = () => refuse(400, { error_code: "PRESENCE_REQUIRED_ON_OBJECT", message: "Първо присъствие" });
  mockPost.mockReset(); mockPost.mockRejectedValueOnce(noPresence());
  await tap("report-send");
  mockQueue = [];
  await tap("presence-confirm");
  expect(mockPost).toHaveBeenCalledTimes(1);                 // nothing went online
  expect(mockQueue[0]).toMatchObject({ opType: "attendance.mark", projectId: "A", payload: { project_id: "A", status: "Present", pause_reason: "авария" } });
  expect(mockQueue[1]).toMatchObject({ opType: "labor.day_report", payload: { pause_reason: "авария" } });    // fix-03c
  expect(mockQueue).toHaveLength(2);
  expect(screen.queryByTestId("work-A-0")).toBeNull();       // it is on the phone, the form is empty
  await tap("pick-sites"); await tap("pick-A"); await tap("site-picker-done");
  await work("work-A-0", "Мазилка");
  write("paused-reason", "авария");
  mockQueue = null; mockPost.mockRejectedValueOnce(noPresence());
  await tap("report-send");
  mockPost.mockResolvedValue({ data: { lines: [], total_hours: 0.5 } });
  await tap("presence-confirm");
  expect(mockPost.mock.calls.slice(-2).map((c) => [c[0], c[1].pause_reason])).toEqual([["/attendance/mark", "авария"], ["/labor/day-report", "авария"]]);
});

test("a returned line with more hours: the reason is asked in „Поправи“", async () => {
  mockSearch = ""; lines = [{ id: "r1", project_id: "A", worker_id: "w1", status: "REJECTED", smr_type: "Мазилка", hours: 1 }];
  render(<ReportPage />);
  fireEvent.click(await screen.findByTestId("fix-r1"));
  await screen.findByTestId("fix-send");
  mockPut.mockRejectedValueOnce(REFUSED()).mockResolvedValue({ data: {} });
  await tap("fix-send");
  expect(screen.getByTestId("fix-send").disabled).toBe(true);
  write("fix-paused-reason", "авария");
  await tap("fix-send");
  expect(mockPut.mock.calls[1][1].pause_reason).toBe("авария");
});

test("team and ⚡ send the reason; an object that is not paused asks nothing", async () => {
  mockUser = { id: "t1", role: "Technician", first_name: "Техник" };
  const { unmount } = render(<TeamPage />);
  fireEvent.click(await screen.findByTestId("person-w2"));
  await tap("team-next");
  await work("work-0", "Мазилка");
  await tap("team-send");
  expect(mockPost).not.toHaveBeenCalled();
  write("paused-reason", "авария");
  await tap("team-send");
  expect(mockPost.mock.calls[0][1]).toMatchObject({ project_id: "A", pause_reason: "авария" });
  unmount(); mockPost.mockClear();
  render(<QuickManagementPage />);
  fireEvent.click(await screen.findByTestId("mgmt-B"));
  expect(screen.queryByTestId("paused")).toBeNull();
  fireEvent.click(screen.getByTestId("mgmt-A"));
  expect(screen.getByTestId("mgmt-A-paused").textContent).toBe("временно спрян");
  await tap("management-send");
  expect(mockPost).not.toHaveBeenCalled();
  write("paused-reason", "оглед");
  await tap("management-send");
  expect(mockPost.mock.calls[0][1]).toMatchObject({ pause_reason: "оглед" });
});

test("risky work without a photo is warned about, a photo takes the warning away; a sent line takes a photo too", async () => {
  paused = null; lines = [{ id: "s1", source_type: "new", project_id: "A", worker_id: "w1", status: "SUBMITTED", smr_type: "Мазилка", hours: 1 }];
  render(<ReportPage />);
  await screen.findByTestId("work-A-0");
  await work("work-A-0", "Мазилка");
  expect(screen.queryByTestId("work-A-0-risky")).toBeNull();
  await work("work-A-0", "Хидроизолация баня");
  expect(screen.getByTestId("work-A-0-risky").textContent).toContain("Направи снимка");
  await tap("work-A-0-photo");
  expect(screen.queryByTestId("work-A-0-risky")).toBeNull();
  expect(isRisky("Хидроизолация баня") && isRisky("Скрито СМР") && isRisky("Допълнително СМР")).toBe(true);
  expect(isRisky("Мазилка")).toBe(false);
  expect(screen.getByTestId("line-photo-s1").dataset.context).toBe("dailyReport:s1");
});
