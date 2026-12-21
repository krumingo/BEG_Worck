/**
 * RC90 WP-02 — the acceptance scenario of MASTER_PLAN_90 B2, on the screens:
 *   the worker reports 6 h on object A + 3 h on object B → „над 8 ч“ → „Потвърждавам“ → sent;
 *   the technician reports three people at once; the manager's ⚡ is saved as checked.
 * Requests are checked against backend/app/routes/labor_reports.py.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const mockNavigate = jest.fn();
let mockLocation = { pathname: "/portal/report", search: "", state: null };
jest.mock("react-router-dom", () => ({ __esModule: true,
  useNavigate: () => mockNavigate, useLocation: () => mockLocation, useParams: () => ({}),
  useSearchParams: () => [new URLSearchParams(mockLocation.search)] }), { virtual: true });
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });
const mockGet = jest.fn(); const mockPost = jest.fn(); const mockPut = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a) } }));
let mockUser = { id: "w1", role: "Worker", first_name: "Работник" };
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/media", () => ({ MediaUploader: ({ onUploaded, testId, contextId }) =>
  <button data-testid={testId} data-context={contextId} onClick={() => onUploaded([{ file_id: "f1" }])}>снимка</button> }));

import ReportPage from "@/pages/portal/ReportPage";
import TeamPage from "@/pages/portal/TeamPage";
import QuickManagementPage from "@/pages/portal/QuickManagementPage";
import { refuse } from "@/pages/portal/testKit";

const SITES = [{ project_id: "A", name: "Обект А", code: "A1", can_upload_photo: true }, { project_id: "B", name: "Обект Б", code: "B1", can_upload_photo: false }];
const TASKS = { A: [{ smr_type: "Мазилка" }], B: [{ smr_type: "Боядисване" }, { smr_type: "Кофраж" }] };
let lines; let people; let dayHours; let details;
function serve() {
  mockGet.mockImplementation((url) => {
    const ok = (data) => Promise.resolve({ data });
    if (url === "/technician/my-sites") return ok({ sites: SITES });
    if (url === "/all-reports") return ok({ items: lines, total: lines.length, total_pages: 1 });
    const task = /^\/technician\/site\/(\w+)\/tasks$/.exec(url);
    if (task) return ok({ tasks: TASKS[task[1]] });
    if (url.startsWith("/daily-reports/project-day-status/")) return ok({ employees: people });
    if (url === "/technician/worker-day-hours") return ok({ workers: dayHours });
    if (url.startsWith("/daily-reports/")) return ok(details);
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
}
const tap = async (id) => { await act(async () => { fireEvent.click(screen.getByTestId(id)); }); };
const plus = async (id, halves) => { for (let i = 0; i < halves; i += 1) fireEvent.click(screen.getByTestId(`${id}-plus`)); };
const pickActivity = async (button, name) => {
  await tap(button);
  fireEvent.click(await screen.findByText(name, { selector: "button" }));
  await waitFor(() => expect(screen.queryByTestId("activity-picker")).toBeNull());
};
const chooseSites = async (...ids) => { await tap("pick-sites"); for (const id of ids) fireEvent.click(screen.getByTestId(`pick-${id}`)); await tap("site-picker-done"); };

beforeEach(() => {
  jest.clearAllMocks();
  mockLocation = { pathname: "/portal/report", search: "", state: null };
  mockUser = { id: "w1", role: "Worker", first_name: "Работник" };
  lines = []; people = []; dayHours = {}; details = {};
  serve();
});

describe("„Отчет“ of the worker", () => {
  test("6 h on A + 3 h on B → „над 8 ч“ → „Потвърждавам“ → one day report with both lines", async () => {
    render(<ReportPage />);
    await screen.findByTestId("pick-sites");
    await chooseSites("A", "B");
    await pickActivity("work-A-0-activity", "Мазилка");
    await plus("work-A-0-hours", 12);
    await tap("work-A-0-photo");
    await pickActivity("work-B-0-activity", "Боядисване");
    await plus("work-B-0-hours", 6);
    expect(screen.getByTestId("day-total").textContent).toBe("9 ч");
    expect(screen.queryByTestId("work-B-0-photo")).toBeNull();          // no photo right on object B
    await tap("report-send");
    expect(mockPost).not.toHaveBeenCalled();                              // nothing goes before the confirmation
    const sheet = await screen.findByTestId("over8-sheet");
    expect(sheet.textContent).toContain("9 ч");
    mockPost.mockResolvedValueOnce({ data: { lines: [], total_hours: 9, date: "d" } });
    fireEvent.click(within(sheet).getByText("Потвърждавам"));
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
    const [url, body, cfg] = mockPost.mock.calls[0];
    expect(url).toBe("/labor/day-report");
    expect(body).toEqual({ over_8_confirmed: true, late_request: false, entries: [
      { project_id: "A", activity: "Мазилка", hours: 6, notes: null, file_ids: ["f1"] },
      { project_id: "B", activity: "Боядисване", hours: 3, notes: null, file_ids: [] }] });
    expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
    await waitFor(() => expect(screen.queryByTestId("block-A")).toBeNull());   // the form is empty again
  });

  test("hours already reported today count for the 8 h", async () => {
    lines = [{ id: "l1", worker_id: "w1", site_name: "Обект А", smr_type: "Мазилка", hours: 7, status: "SUBMITTED" }];
    render(<ReportPage />);
    await screen.findByTestId("pick-sites");
    await chooseSites("B");
    await pickActivity("work-B-0-activity", "Боядисване");
    await plus("work-B-0-hours", 4);
    expect(screen.getByTestId("day-total").textContent).toBe("9 ч");
    await tap("report-send");
    expect((await screen.findByTestId("over8-sheet")).textContent).toContain("9 ч");
  });

  test("a missing activity is named and nothing is sent", async () => {
    render(<ReportPage />);
    await screen.findByTestId("pick-sites");
    await chooseSites("A");
    await plus("work-A-0-hours", 2);
    await tap("report-send");
    expect(screen.getByTestId("report-problem").textContent).toContain("Липсва дейност");
    expect(mockPost).not.toHaveBeenCalled();
  });

  test("no network: the lines stay on the screen and the retry carries the same key", async () => {
    render(<ReportPage />);
    await screen.findByTestId("pick-sites");
    await chooseSites("A");
    await pickActivity("work-A-0-activity", "Мазилка");
    await plus("work-A-0-hours", 2);
    mockPost.mockRejectedValueOnce(new Error("Network Error"));
    await tap("report-send");
    expect((await screen.findByTestId("report-problem")).textContent).toContain("Няма връзка");
    mockPost.mockResolvedValueOnce({ data: { lines: [], total_hours: 1 } });
    await tap("report-send");
    const keys = mockPost.mock.calls.map((c) => c[2].headers["Idempotency-Key"]);
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
  });

  test("the company wants the presence first → one button marks it and sends again", async () => {
    render(<ReportPage />);
    await screen.findByTestId("pick-sites");
    await chooseSites("A");
    await pickActivity("work-A-0-activity", "Мазилка");
    await plus("work-A-0-hours", 2);
    mockPost.mockRejectedValueOnce(refuse(400, { error_code: "PRESENCE_REQUIRED_ON_OBJECT", message: "Първо потвърдете присъствието" }));
    await tap("report-send");
    expect((await screen.findByTestId("report-problem")).textContent).toContain("Първо потвърдете присъствието");
    mockPost.mockResolvedValue({ data: { lines: [], total_hours: 1 } });
    await tap("presence-confirm");
    expect(mockPost.mock.calls.slice(1).map((c) => [c[0], c[1].project_id || c[1].entries[0].project_id]))
      .toEqual([["/attendance/mark", "A"], ["/labor/day-report", "A"]]);
  });

  test("yesterday: a reason is asked and the report goes to the office as late (Р61(3))", async () => {
    render(<ReportPage />);
    await screen.findByTestId("pick-sites");
    await tap("report-day-yesterday");
    await screen.findByTestId("pick-sites");
    await chooseSites("A");
    await pickActivity("work-A-0-activity", "Мазилка");
    await plus("work-A-0-hours", 2);
    await tap("report-send");
    fireEvent.change(await screen.findByTestId("reason-input"), { target: { value: "нямаше обхват" } });
    mockPost.mockResolvedValueOnce({ data: { lines: [], total_hours: 1, late_request: true } });
    await tap("reason-confirm");
    expect(mockPost.mock.calls[0][1]).toMatchObject({ late_request: true, reason: "нямаше обхват", date: expect.stringMatching(/^\d{4}-\d\d-\d\d$/) });
  });

  test("a returned line shows the reason; „Поправи“ keeps the rest of the day and submits again", async () => {
    lines = [{ id: "l1", worker_id: "w1", site_name: "Обект А", smr_type: "Мазилка", hours: 9, status: "REJECTED" },
      { id: "l2", worker_id: "w1", site_name: "Обект Б", smr_type: "Кофраж", hours: 1, status: "APPROVED" }];
    details = { reject_reason: "часовете са много", labor_cost: 123.45, day_entries: [
      { id: "l1", line_id: "l1", project_id: "A", work_description: "Мазилка", hours_worked: 9, note: "" },
      { id: "l2", line_id: "l2", project_id: "B", work_description: "Кофраж", hours_worked: 1, note: "" }] };
    const { container } = render(<ReportPage />);
    expect((await screen.findByTestId("reject-reason")).textContent).toContain("часовете са много");
    expect(container.textContent).not.toMatch(/123|€/);
    await tap("fix-l1");
    for (let i = 0; i < 4; i += 1) fireEvent.click(screen.getByTestId("fix-hours-minus"));
    mockPut.mockResolvedValueOnce({ data: {} }); mockPost.mockResolvedValueOnce({ data: {} });
    await tap("fix-send");
    const [url, body] = mockPut.mock.calls[0];
    expect(url).toBe("/daily-reports/l1");
    expect(body.day_entries.map((e) => [e.line_id, e.hours_worked])).toEqual([["l1", 7], ["l2", 1]]);
    expect(mockPost.mock.calls[0][0]).toBe("/daily-reports/l1/submit");
  });

  test("a line filed by the technician carries his stamp", async () => {
    lines = [{ id: "l1", worker_id: "w1", site_name: "Обект А", smr_type: "Мазилка", hours: 8, status: "SUBMITTED", filed_by: "t1", filed_by_name: "Техник Т", source: "technician_bulk" }];
    render(<ReportPage />);
    expect((await screen.findByTestId("filed-stamp")).textContent).toBe("отчетен от техник Техник Т");
  });

  test("the worker has no ⚡ and no „Екип“; the technician has both big buttons", async () => {
    const { unmount } = render(<ReportPage />);
    await screen.findByTestId("pick-sites");
    expect(screen.queryByTestId("report-management")).toBeNull();
    expect(screen.queryByTestId("report-team")).toBeNull();
    unmount();
    mockUser = { id: "t1", role: "Technician" };
    render(<ReportPage />);
    await tap("report-team");
    expect(mockNavigate).toHaveBeenCalledWith("/portal/team", { state: { from: "/portal/report" } });
    expect(screen.getByTestId("report-mine")).toBeTruthy();
  });
});

describe("„Екип“ of the technician", () => {
  const emp = (id, name, has = false, h = 0) => ({ employee_id: id, first_name: name, last_name: "", has_report: has, total_hours: h, hours_on_project: h });
  beforeEach(() => {
    mockUser = { id: "t1", role: "Technician" };
    mockLocation = { pathname: "/portal/team", search: "?project_id=A", state: null };
    people = [emp("t1", "Техник"), emp("w1", "Първи"), emp("w2", "Втори"), emp("w3", "Трети"), emp("w4", "Четвърти", true, 8)];
  });

  test("three people without a report at once → one team report with three lines", async () => {
    render(<TeamPage />);
    fireEvent.click(await screen.findByTestId("team-all-missing"));
    await pickActivity("work-0-activity", "Мазилка");
    await plus("work-0-hours", 16);
    mockPost.mockResolvedValueOnce({ data: { lines: [] } });
    await tap("team-send");
    expect(mockPost).toHaveBeenCalledTimes(1);
    const [url, body, cfg] = mockPost.mock.calls[0];
    expect(url).toBe("/labor/team-report");
    expect(body).toMatchObject({ project_id: "A", over_8_confirmed: false });
    expect(body.workers.map((w) => [w.worker_id, w.activity, w.hours])).toEqual([["w1", "Мазилка", 8], ["w2", "Мазилка", 8], ["w3", "Мазилка", 8]]);
    expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  });

  test("a person already reported elsewhere passes 8 h → his name is shown and confirmed", async () => {
    dayHours = { w1: { total_hours: 5 } };
    render(<TeamPage />);
    fireEvent.click(await screen.findByTestId("person-w1"));
    await tap("team-next");
    await pickActivity("work-0-activity", "Мазилка");
    await plus("work-0-hours", 8);
    await tap("team-send");
    const sheet = await screen.findByTestId("over8-sheet");
    expect(sheet.textContent).toContain("Първи"); expect(sheet.textContent).toContain("9 ч");
    expect(mockPost).not.toHaveBeenCalled();
    mockPost.mockResolvedValueOnce({ data: { lines: [] } });
    await tap("over8-confirm");
    expect(mockPost.mock.calls[0][1].over_8_confirmed).toBe(true);
  });

  test("two activities: the second is refused → it says one is saved; the retry sends only the rest", async () => {
    render(<TeamPage />);
    fireEvent.click(await screen.findByTestId("person-w1"));
    await tap("team-next");
    await pickActivity("work-0-activity", "Мазилка");
    await plus("work-0-hours", 4);
    await tap("work-add");
    fireEvent.change(await screen.findByTestId("activity-text"), { target: { value: "Почистване" } });
    await tap("activity-custom");
    await plus("work-1-hours", 2);
    mockPost.mockResolvedValueOnce({ data: { lines: [] } }).mockRejectedValueOnce(refuse(400, "Обектът е спрян"));
    await tap("team-send");
    expect((await screen.findByTestId("team-problem")).textContent).toBe("Записани са 1 от 2 дейности. „Изпрати“ праща само останалите. Обектът е спрян");
    mockPost.mockResolvedValueOnce({ data: { lines: [] } });
    await tap("team-send");
    expect(mockPost.mock.calls.map((c) => c[1].workers[0].activity)).toEqual(["Мазилка", "Почистване", "Почистване"]);
  });

  test("the technician himself is not in his team list", async () => {
    render(<TeamPage />);
    await screen.findByTestId("person-w1");
    expect(screen.queryByTestId("person-t1")).toBeNull();
    expect(screen.getByTestId("person-w4").textContent).toContain("8 ч");
  });

  test("a worker who opens the address is told it is not for him", () => {
    mockUser = { id: "w1", role: "Worker" };
    render(<TeamPage />);
    expect(screen.getByTestId("portal-forbidden")).toBeTruthy();
  });
});

describe("⚡ „Управление“", () => {
  test("the owner: two objects, one send, „записано и проверено“", async () => {
    mockUser = { id: "o1", role: "Owner", first_name: "Собственик" };
    render(<QuickManagementPage />);
    fireEvent.click(await screen.findByTestId("mgmt-A"));
    fireEvent.click(screen.getByTestId("mgmt-B"));
    await plus("mgmt-hours-B", 2);
    mockPost.mockResolvedValueOnce({ data: { lines: [], total_hours: 3, r190_self_approved: true } });
    await tap("management-send");
    expect(mockPost.mock.calls[0].slice(0, 2)).toEqual(["/labor/quick-management", { items: [{ project_id: "A", hours: 1 }, { project_id: "B", hours: 2 }], over_8_confirmed: false }]);
    expect((await screen.findByTestId("management-done")).textContent).toBe("Записано и проверено — 3 ч");
  });

  test("the technician: over 8 h the server asks, he confirms, it waits for review", async () => {
    mockUser = { id: "t1", role: "Technician", first_name: "Техник" };
    render(<QuickManagementPage />);
    fireEvent.click(await screen.findByTestId("mgmt-A"));
    mockPost.mockRejectedValueOnce(refuse(400, { error_code: "OVER_8_CONFIRM_REQUIRED", total_hours: 9, message: "над 8" }));
    await tap("management-send");
    mockPost.mockResolvedValueOnce({ data: { lines: [], total_hours: 1 } });
    await tap("over8-confirm");
    expect(mockPost.mock.calls[1][1].over_8_confirmed).toBe(true);
    expect((await screen.findByTestId("management-done")).textContent).toBe("Изпратено за проверка — 1 ч");
  });
});
