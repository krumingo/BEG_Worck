/**
 * Е1 „График“ (Р170, FLOW-027) — the Gantt screen of a project.
 * The manager (can_edit) sees the actions and drags bars; every other role only reads.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import API from "@/lib/api";
import ProjectSchedulePage from "@/pages/ProjectSchedulePage";

// jest 27 cannot load react-router-dom 7 (see MasterDataRoute.test.js)
jest.mock("react-router-dom", () => ({ __esModule: true,
  useParams: () => ({ projectId: "p1" }), useNavigate: () => jest.fn() }), { virtual: true });
jest.mock("@/lib/api", () => ({ __esModule: true,
  default: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), request: jest.fn() } }));
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { role: "Admin" } }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

const TYPES = [{ id: "wt-m", name: "Зидария", sequence_rank: 30, is_active: true },
  { id: "wt-p", name: "Боя", sequence_rank: 90, is_active: true }];

function task(id, name, start, finish, extra = {}) {
  return { id, active: true, work_type_id: "wt-m", crew_size: 2, planned_hours: 16, duration_days: 2,
    current_start: start, current_finish: finish, critical: false, total_float_days: 0,
    predecessors: [], norm_source: "offer", deps_source: "auto",
    line: { activity_name: name, qty: 10, unit: "m2", offer_no: "OFF-1" }, ...extra };
}

function schedulePayload(canEdit) {
  return {
    can_edit: canEdit, accepted_offers: 1, catalog_seeded: true, work_types: TYPES, forecast: null,
    calendar: { holidays: [{ date: "2026-12-24", name: "Бъдни вечер" }] }, baselines: [],
    schedule: { id: "s1", revision: 3, project_start: "2026-12-14", latest_baseline: null,
      current_plan: { start: "2026-12-14", finish: "2026-12-18", duration_workdays: 5, task_count: 2,
        critical_count: 2, total_planned_hours: 32, norm_missing_count: 0 } },
    tasks: [task("t1", "Зидария", "2026-12-14", "2026-12-15", { critical: true }),
      task("t2", "Боядисване", "2026-12-16", "2026-12-18", { critical: true, work_type_id: "wt-p",
        predecessors: [{ predecessor_id: "t1", type: "FS", lag_days: 0, overlap_percent: null }] })],
  };
}

function mockGet(payload) {
  API.get.mockImplementation((url) => Promise.resolve({
    data: url.endsWith("/schedule") ? payload : { id: "p1", code: "01477", name: "Q-Vent" } }));
}

beforeEach(() => jest.clearAllMocks());

test("bars, the critical path and the link arrow are drawn", async () => {
  mockGet(schedulePayload(true));
  render(<ProjectSchedulePage />);
  await screen.findByTestId("gantt-svg");
  expect(screen.getByTestId("gantt-bar-t1").getAttribute("data-critical")).toBe("1");
  expect(screen.getAllByTestId("gantt-link")).toHaveLength(1);
  expect(screen.getByText(/Q-Vent/)).toBeInTheDocument();
  expect(screen.getByTestId("save-baseline")).toBeInTheDocument();
});

test("a read-only user sees no actions and no stretch handles", async () => {
  mockGet(schedulePayload(false));
  render(<ProjectSchedulePage />);
  await screen.findByTestId("gantt-svg");
  expect(screen.queryByTestId("save-baseline")).not.toBeInTheDocument();
  expect(screen.queryByTestId("gantt-stretch-t1")).not.toBeInTheDocument();
  expect(screen.getByText("Само за четене")).toBeInTheDocument();
});

test("no accepted offer: the screen says so and offers no generation", async () => {
  mockGet({ ...schedulePayload(true), schedule: null, tasks: [], accepted_offers: 0 });
  render(<ProjectSchedulePage />);
  await screen.findByTestId("no-accepted-offer");
  expect(screen.queryByTestId("generate-schedule")).not.toBeInTheDocument();
});

test("dragging a bar sends the new start with the revision and an Idempotency-Key", async () => {
  mockGet(schedulePayload(true));
  API.request.mockResolvedValue({ data: {} });
  render(<ProjectSchedulePage />);
  await screen.findByTestId("gantt-svg");
  const bar = screen.getByTestId("gantt-bar-t2").querySelector("rect");
  // jsdom has no PointerEvent: a MouseEvent carries clientX the same way
  if (!window.PointerEvent) window.PointerEvent = window.MouseEvent;
  await act(async () => { fireEvent.pointerDown(bar, { clientX: 100 }); });
  await act(async () => {
    window.dispatchEvent(new MouseEvent("pointermove", { clientX: 156 })); // + 2 days × 28 px
  });
  await act(async () => { window.dispatchEvent(new MouseEvent("pointerup", { clientX: 156 })); });
  await waitFor(() => expect(API.request).toHaveBeenCalled());
  const call = API.request.mock.calls[0][0];
  expect(call.method).toBe("patch");
  expect(call.url).toBe("/projects/p1/schedule/tasks/t2");
  expect(call.data).toEqual({ pinned_start: "2026-12-18", expected_revision: 3 });
  expect(call.headers["Idempotency-Key"]).toBeTruthy();
});

test("a baseline needs a reason", async () => {
  mockGet(schedulePayload(true));
  API.request.mockResolvedValue({ data: { id: "b1" } });
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("save-baseline"));
  expect(screen.getByTestId("baseline-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("baseline-reason"), { target: { value: "договорен график" } });
  await act(async () => { fireEvent.click(screen.getByTestId("baseline-confirm")); });
  const call = API.request.mock.calls[0][0];
  expect([call.method, call.url, call.data.reason]).toEqual(
    ["post", "/projects/p1/schedule/baselines", "договорен график"]);
});

// ═══════════════════════════════════════════════ review fixes (оркестратор, 08.12.2026)
test("Р176: the catalog has no rate column any more", async () => {
  mockGet({ ...schedulePayload(true), money_hidden: false,
    work_types: TYPES.map((t) => ({ ...t, avg_hourly_rate: 15 })) });
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("toggle-work-types"));
  expect(screen.getByTestId("work-types-panel")).toBeInTheDocument();
  expect(screen.queryByTestId("work-type-rate")).not.toBeInTheDocument();
  expect(screen.queryByText("Ставка €/ч")).not.toBeInTheDocument();
});

test("a task with an invalid quantity is hatched and counted", async () => {
  const p = schedulePayload(true);
  p.tasks[1] = { ...p.tasks[1], qty_status: "invalid", planned_hours: null };
  p.schedule.current_plan.qty_invalid_count = 1;
  mockGet(p);
  render(<ProjectSchedulePage />);
  await screen.findByTestId("gantt-svg");
  expect(screen.getByTestId("gantt-bar-t2").querySelector('rect[fill="url(#gantt-missing)"]')).toBeTruthy();
  expect(screen.getByTestId("gantt-bar-t1").querySelector('rect[fill="url(#gantt-missing)"]')).toBeNull();
  expect(screen.getByTestId("qty-invalid")).toHaveTextContent("1 с липсващо/невалидно количество");
});

test("tasks without a norm: a clear banner that says where the rate comes from", async () => {
  const p = schedulePayload(true);
  p.tasks = p.tasks.map((t) => ({ ...t, norm_source: "missing", planned_hours: null }));
  p.schedule.current_plan.norm_missing_count = 2;
  mockGet(p);
  render(<ProjectSchedulePage />);
  const banner = await screen.findByTestId("norm-missing-banner");
  expect(banner).toHaveTextContent("2 от 2 задачи нямат норма");
  expect(banner).toHaveTextContent("назначените хора");
  expect(banner).toHaveTextContent("средната за фирмата");
  expect(screen.getAllByText("без норма").length).toBe(2);
});

const PEOPLE = [{ id: "u1", name: "Иван Петров", role: "Technician" },
  { id: "u2", name: "Георги Колев", role: "Technician" }];

test("Р176: „Хора“ — choosing people sends assignee_ids, never crew_size", async () => {
  const p = { ...schedulePayload(true), people: PEOPLE, money_hidden: false };
  mockGet(p);
  API.request.mockResolvedValue({ data: {} });
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("task-row-t1"));
  expect(screen.getByTestId("people-picker")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("person-u1"));
  fireEvent.click(screen.getByTestId("person-u2"));
  expect(screen.getByTestId("editor-crew")).toBeDisabled();
  expect(screen.getByTestId("editor-crew")).toHaveValue(2);
  await act(async () => { fireEvent.click(screen.getByTestId("editor-save")); });
  const call = API.request.mock.calls[0][0];
  expect([call.method, call.url]).toEqual(["patch", "/projects/p1/schedule/tasks/t1"]);
  expect(call.data).toEqual({ assignee_ids: ["u1", "u2"], expected_revision: 3 });
  expect(call.headers["Idempotency-Key"]).toBeTruthy();
});

test("Р176: names and the rate source show; the €/h only when the server sends it", async () => {
  const p = { ...schedulePayload(true), people: PEOPLE };
  p.tasks[0] = { ...p.tasks[0], assignee_ids: ["u1"], assignees: [{ id: "u1", name: "Иван Петров", active: true }],
    norm_source: "worker_rate", norm_basis: "assigned", rate_eur_h: 18 };
  mockGet(p);
  const { unmount } = render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("task-row-t1"));
  expect(screen.getByTestId("editor-assignees")).toHaveTextContent("Иван Петров");
  expect(screen.getByTestId("editor-rate")).toHaveTextContent("ставка на назначените · 18 €/ч");
  expect(screen.getByTestId("gantt-bar-t1").querySelector("title").textContent).toContain("Хора: Иван Петров");
  unmount();
  // no finance right: the server leaves the amount out — the screen shows only the source
  const q = schedulePayload(false);
  q.money_hidden = true;
  q.tasks[0] = { ...q.tasks[0], assignee_ids: ["u1"], assignees: [{ id: "u1", name: "Иван Петров", active: true }],
    norm_source: "worker_rate", norm_basis: "assigned" };
  mockGet(q);
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("task-row-t1"));
  expect(screen.getByTestId("editor-rate")).toHaveTextContent("ставка на назначените");
  expect(screen.getByTestId("editor-rate").textContent).not.toMatch(/€/);
  expect(screen.queryByTestId("people-picker")).not.toBeInTheDocument();   // not the manager
});

// ═══════════════════════════════════════════════ Р177: the table, edited in place
const patchCall = () => API.request.mock.calls.find((c) => c[0].method === "patch")?.[0];

function withNumbers(p) {
  p.tasks = p.tasks.map((t, i) => ({ ...t, row_no: i + 1, person_days: t.duration_days * t.crew_size,
    effort_input: null, source: { kind: "offer_line" } }));
  return p;
}

test("Р177: the columns, № by the offer's order and the whole name", async () => {
  const p = withNumbers(schedulePayload(true));
  p.tasks[0].line.activity_name = "Зидария с тухли 25 см, вкл. доставка и пренасяне на материала до третия етаж";
  mockGet(p);
  render(<ProjectSchedulePage />);
  const table = await screen.findByTestId("schedule-table");
  for (const h of ["№", "Задача", "Хора", "Дни", "Чов.дни", "Начало", "Край", "Предх."]) {
    expect(table).toHaveTextContent(h);
  }
  expect(screen.getByTestId("row-no-t1")).toHaveTextContent("1");
  expect(screen.getByTestId("row-no-t2")).toHaveTextContent("2");
  // the whole name, wrapped — never cut
  const name = screen.getByTestId("cell-name-t1");
  expect(name).toHaveTextContent("до третия етаж");
  expect(name.closest(".truncate")).toBeNull();
  expect(screen.getByTestId("cell-pdays-t1")).toHaveTextContent("4");                 // 2 дни × 2 хора
  expect(screen.getByTestId("cell-preds-t2")).toHaveTextContent("1");                 // FS after №1
});

test("Р177: the bars follow the measured rows", async () => {
  const { rowLayout } = jest.requireActual("@/pages/ProjectSchedulePage");
  const { rows, height } = rowLayout([60, 0, 20], 3);
  expect(rows).toEqual([{ top: 46, h: 60 }, { top: 106, h: 34 }, { top: 140, h: 34 }]);
  expect(height).toBe(174);
  mockGet(withNumbers(schedulePayload(true)));
  render(<ProjectSchedulePage />);
  await screen.findByTestId("gantt-svg");
  // jsdom measures 0 → each row at least ROW high, the bar in the middle of its row
  expect(screen.getByTestId("gantt-bar-t2").getAttribute("data-y")).toBe("80");
});

test("Р177: „Начало“ opens the calendar and sends pinned_start", async () => {
  const picker = jest.fn();
  window.HTMLInputElement.prototype.showPicker = picker;
  mockGet(withNumbers(schedulePayload(true)));
  API.request.mockResolvedValue({ data: {} });
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("cell-start-t2"));
  const input = screen.getByTestId("cell-start-t2-input");
  expect(input.getAttribute("type")).toBe("date");
  expect(picker).toHaveBeenCalled();
  await act(async () => { fireEvent.change(input, { target: { value: "2026-12-21" } }); });
  const call = patchCall();
  expect(call.url).toBe("/projects/p1/schedule/tasks/t2");
  expect(call.data).toEqual({ pinned_start: "2026-12-21", expected_revision: 3 });
  expect(call.headers["Idempotency-Key"]).toBeTruthy();
  delete window.HTMLInputElement.prototype.showPicker;
});

test("Р177: „Край“ sends finish_date; a date before the start is refused on the screen", async () => {
  mockGet(withNumbers(schedulePayload(true)));
  API.request.mockResolvedValue({ data: {} });
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("cell-finish-t2"));
  await act(async () => { fireEvent.change(screen.getByTestId("cell-finish-t2-input"), { target: { value: "2026-12-10" } }); });
  expect(screen.getByTestId("cell-finish-t2-error")).toHaveTextContent("преди началото");
  expect(API.request).not.toHaveBeenCalled();
  await act(async () => { fireEvent.change(screen.getByTestId("cell-finish-t2-input"), { target: { value: "2026-12-22" } }); });
  expect(patchCall().data).toEqual({ finish_date: "2026-12-22", expected_revision: 3 });
});

test("Р177: „Дни“ and „Чов.дни“ — Enter saves; the typed one is blue", async () => {
  const p = withNumbers(schedulePayload(true));
  p.tasks[1] = { ...p.tasks[1], effort_input: "person_days" };
  mockGet(p);
  API.request.mockResolvedValue({ data: {} });
  render(<ProjectSchedulePage />);
  expect((await screen.findByTestId("cell-pdays-t2")).getAttribute("data-entered")).toBe("1");
  expect(screen.getByTestId("cell-days-t2").getAttribute("data-entered")).toBe("0");
  fireEvent.click(screen.getByTestId("cell-days-t1"));
  const days = screen.getByTestId("cell-days-t1-input");
  fireEvent.change(days, { target: { value: "0" } });
  await act(async () => { fireEvent.keyDown(days, { key: "Enter" }); });
  expect(screen.getByTestId("cell-days-t1-error")).toHaveTextContent("цяло число");
  fireEvent.change(days, { target: { value: "4" } });
  await act(async () => { fireEvent.keyDown(days, { key: "Enter" }); });
  expect(patchCall().data).toEqual({ duration_days: 4, expected_revision: 3 });
  API.request.mockClear();
  fireEvent.click(screen.getByTestId("cell-pdays-t2"));
  const pd = screen.getByTestId("cell-pdays-t2-input");
  fireEvent.change(pd, { target: { value: "12,5" } });
  await act(async () => { fireEvent.keyDown(pd, { key: "Enter" }); });
  expect(patchCall().data).toEqual({ person_days: 12.5, expected_revision: 3 });
});

test("Р177: „Предх.“ — „1НН+2“ is sent; invalid text shows an error and sends nothing", async () => {
  mockGet(withNumbers(schedulePayload(true)));
  API.request.mockResolvedValue({ data: {} });
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("cell-preds-t2"));
  const input = screen.getByTestId("cell-preds-t2-input");
  fireEvent.change(input, { target: { value: "1x" } });
  await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
  expect(screen.getByTestId("cell-preds-t2-error")).toHaveTextContent("не е връзка");
  fireEvent.change(input, { target: { value: "2" } });
  await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
  expect(screen.getByTestId("cell-preds-t2-error")).toHaveTextContent("от себе си");
  expect(API.request).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "1НН+2" } });
  await act(async () => { fireEvent.keyDown(input, { key: "Enter" }); });
  expect(patchCall().data).toEqual({ predecessors: [{ predecessor_id: "t1", type: "SS", lag_days: 2, overlap_percent: null }],
    expected_revision: 3 });
});

test("Р177: the deadline — a red dashed line in the Gantt and a warning when the plan is late", async () => {
  const p = withNumbers(schedulePayload(true));
  p.deadline = "2026-12-16";
  p.schedule.current_plan.deadline_overrun_workdays = 2;
  mockGet(p);
  const { unmount } = render(<ProjectSchedulePage />);
  const line = await screen.findByTestId("deadline-line");
  expect(line).toHaveTextContent("Краен срок 16.12");
  expect(line.getAttribute("data-x")).toBe("84");          // the end of 16.12: Monday 14.12 + 3 days × 28 px
  expect(line.querySelector("line").getAttribute("stroke")).toBe("#ef4444");
  expect(line.querySelector("line").getAttribute("stroke-dasharray")).toBeTruthy();
  expect(screen.getByTestId("deadline-overrun")).toHaveTextContent("Планът свършва 18.12 — 2 р.д. след срока");
  expect(screen.getByTestId("deadline-input")).toHaveValue("2026-12-16");
  // the manager changes it through the project's own edit
  API.request.mockResolvedValue({ data: {} });
  fireEvent.change(screen.getByTestId("deadline-input"), { target: { value: "2026-12-23" } });
  await act(async () => { fireEvent.click(screen.getByTestId("deadline-save")); });
  const put = API.request.mock.calls[0][0];
  expect([put.method, put.url, put.data]).toEqual(["put", "/projects/p1", { end_date: "2026-12-23" }]);
  unmount();
  // read-only: the date only; on time: no warning
  const q = withNumbers(schedulePayload(false));
  q.deadline = "2026-12-31";
  q.schedule.current_plan.deadline_overrun_workdays = 0;
  mockGet(q);
  render(<ProjectSchedulePage />);
  expect(await screen.findByTestId("deadline-text")).toHaveTextContent("31.12.2026");
  expect(screen.queryByTestId("deadline-input")).not.toBeInTheDocument();
  expect(screen.queryByTestId("deadline-overrun")).not.toBeInTheDocument();
});

test("Р177: ✕ asks why and never deletes; „Върни“ brings it back", async () => {
  const p = withNumbers(schedulePayload(true));
  p.tasks.push({ ...task("t3", "Демонтаж", "2026-12-14", "2026-12-14"), active: false,
    inactive_reason: "manual_removed", removed_reason: "клиентът", row_no: 3 });
  mockGet(p);
  API.request.mockResolvedValue({ data: {} });
  const prompt = jest.spyOn(window, "prompt");
  render(<ProjectSchedulePage />);
  prompt.mockReturnValueOnce("   ");
  fireEvent.click(await screen.findByTestId("remove-t1"));
  expect(API.request).not.toHaveBeenCalled();
  prompt.mockReturnValueOnce("клиентът го прави сам");
  await act(async () => { fireEvent.click(screen.getByTestId("remove-t1")); });
  const call = API.request.mock.calls[0][0];
  expect([call.method, call.url, call.data]).toEqual(["post", "/projects/p1/schedule/tasks/t1/deactivate",
    { reason: "клиентът го прави сам", expected_revision: 3 }]);
  expect(screen.getByTestId("removed-tasks")).toHaveTextContent("Махнати задачи (1)");
  await act(async () => { fireEvent.click(screen.getByTestId("restore-t3")); });
  const back = API.request.mock.calls[1][0];
  expect([back.method, back.url]).toEqual(["post", "/projects/p1/schedule/tasks/t3/restore"]);
  prompt.mockRestore();
});

test("Р177: „+ Нова задача“ sends the name, the person-days, the people and the links", async () => {
  mockGet(withNumbers(schedulePayload(true)));
  API.request.mockResolvedValue({ data: { task: { id: "n1" } } });
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("new-task"));
  await act(async () => { fireEvent.click(screen.getByTestId("new-task-save")); });
  expect(screen.getByTestId("new-task-error")).toHaveTextContent("Името е задължително");
  fireEvent.change(screen.getByTestId("new-task-name"), { target: { value: "Скеле" } });
  fireEvent.change(screen.getByTestId("new-task-effort"), { target: { value: "person_days" } });
  fireEvent.change(screen.getByTestId("new-task-amount"), { target: { value: "6" } });
  fireEvent.change(screen.getByTestId("new-task-crew"), { target: { value: "2" } });
  fireEvent.change(screen.getByTestId("new-task-preds"), { target: { value: "1" } });
  await act(async () => { fireEvent.click(screen.getByTestId("new-task-save")); });
  const call = API.request.mock.calls[0][0];
  expect([call.method, call.url]).toEqual(["post", "/projects/p1/schedule/tasks"]);
  expect(call.data).toEqual({ name: "Скеле", person_days: 6, crew_size: 2,
    predecessors: [{ predecessor_id: "t1", type: "FS", lag_days: 0, overlap_percent: null }], expected_revision: 3 });
});

test("Р177: a read-only user edits nothing in the table", async () => {
  mockGet(withNumbers(schedulePayload(false)));
  render(<ProjectSchedulePage />);
  fireEvent.click(await screen.findByTestId("cell-days-t1"));
  expect(screen.queryByTestId("cell-days-t1-input")).not.toBeInTheDocument();
  expect(screen.queryByTestId("remove-t1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("new-task")).not.toBeInTheDocument();
});
