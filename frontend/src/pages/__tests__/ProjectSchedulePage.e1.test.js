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
