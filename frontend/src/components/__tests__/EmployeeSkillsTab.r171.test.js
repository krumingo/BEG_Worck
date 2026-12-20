/**
 * Р171 (FLOW-048 §5): the „Умения“ tab of the employee card.
 * Confirmed skills + unconfirmed suggestions („Приеми“), the hint that only the confirmed level
 * counts, the edit dialog (level 0–100, required reason, Idempotency-Key), removal with a
 * reason, „История“, and no edit controls for a reader without the right.
 * Names and texts are invented.
 */
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockGet = jest.fn();
const mockPut = jest.fn();
const mockPost = jest.fn();
const mockPatch = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (...a) => mockGet(...a), put: (...a) => mockPut(...a),
    post: (...a) => mockPost(...a), patch: (...a) => mockPatch(...a),
  },
}));
jest.mock("sonner", () => ({ __esModule: true, toast: { success: jest.fn(), error: jest.fn() } }));

import EmployeeSkillsTab, { buildSkillRows } from "@/components/EmployeeSkillsTab";

beforeAll(() => {
  global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };
});

const TYPES = [
  { id: "t-paint", code: "paint", name: "Боя", keywords: ["боя"], sort: 110, active: true },
  { id: "t-tiles", code: "tiles", name: "Плочки", keywords: ["плочк"], sort: 130, active: true },
  { id: "t-skim", code: "skim", name: "Шпакловка", keywords: ["шпакл"], sort: 100, active: true },
];
const SKILLS = (canEdit) => ({
  worker_id: "w-1", can_edit: canEdit, work_types: TYPES, catalog_seeded: true,
  skills: [{ id: "s-1", work_type_id: "t-paint", work_type_name: "Боя", level: 70, note: "стени", active: true }],
});
const SUGG = {
  items: [
    { work_type_id: "t-paint", name: "Боя", hours: 24, last_date: "2026-11-20", suggested_percent: 6, stale: false },
    { work_type_id: "t-tiles", name: "Плочки", hours: 120, last_date: "2025-10-01", suggested_percent: 20, stale: true },
  ],
  other: { label: "Друго", hours: 5, lines: 1 },
  formula: { full_hours: 400, lookback_months: 24, stale_after_months: 12, stale_factor: "2/3", decision: "Р171" },
};
const HISTORY = { items: [
  { id: "h-2", action: "update", work_type_name: "Боя", old_level: 60, new_level: 70, reason: "Добра работа", by: "u-9", by_name: "Иван Тестов", at: "2026-12-01T10:00:00Z" },
  { id: "h-1", action: "create", work_type_name: "Боя", old_level: null, new_level: 60, reason: "Начало", by: "u-9", by_name: "Иван Тестов", at: "2026-11-01T10:00:00Z" },
] };

function routeGets(canEdit) {
  mockGet.mockImplementation((url) => {
    if (url === "/workers/w-1/skills") return Promise.resolve({ data: SKILLS(canEdit) });
    if (url === "/workers/w-1/skills/suggestions") return Promise.resolve({ data: SUGG });
    if (url === "/workers/w-1/skills/history") return Promise.resolve({ data: HISTORY });
    return Promise.reject(new Error("unexpected " + url));
  });
}

beforeEach(() => {
  [mockGet, mockPut, mockPost, mockPatch].forEach((m) => m.mockReset());
  mockPut.mockResolvedValue({ data: {} });
  mockPost.mockResolvedValue({ data: {} });
});

test("buildSkillRows: confirmed first, then suggestions not yet confirmed", () => {
  const rows = buildSkillRows(SKILLS(true).skills, SUGG.items);
  expect(rows.map((r) => [r.name, r.confirmed, r.level])).toEqual([["Боя", true, 70], ["Плочки", false, null]]);
  expect(rows[0].suggestion.suggested_percent).toBe(6);
});

test("admin: table, hint, Приеми, add and catalog buttons", async () => {
  routeGets(true);
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => expect(screen.getByTestId("skills-tab")).toBeInTheDocument());
  for (const h of ["Тип работа", "Ниво %", "Предложение %", "Опит (ч)", "Последно"]) {
    expect(screen.getByText(h)).toBeInTheDocument();
  }
  expect(screen.getByTestId("skills-hint")).toHaveTextContent("Важи само потвърденото ниво");
  expect(screen.getByTestId("skills-hint")).toHaveTextContent("400 ч = 100 %");
  expect(screen.getByTestId("skill-row-t-paint")).toHaveTextContent("70%");
  expect(screen.getByTestId("skill-row-t-paint")).toHaveTextContent("6%");
  expect(screen.getByTestId("skill-row-t-tiles")).toHaveTextContent("не е потвърдено");
  expect(screen.getByTestId("skill-row-t-tiles")).toHaveTextContent("(стар)");
  expect(screen.getByTestId("skill-accept-t-tiles")).toHaveTextContent("Приеми");
  expect(screen.queryByTestId("skill-accept-t-paint")).toBeNull();
  expect(screen.getByTestId("skill-add-btn")).toBeInTheDocument();
  expect(screen.getByTestId("skill-catalog-btn")).toBeInTheDocument();
  expect(screen.getByTestId("skills-other")).toHaveTextContent("Друго");
});

test("Приеми: the suggested % prefilled, saved with a reason and an Idempotency-Key", async () => {
  routeGets(true);
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => screen.getByTestId("skill-accept-t-tiles"));
  fireEvent.click(screen.getByTestId("skill-accept-t-tiles"));
  const level = await screen.findByTestId("skill-level-input");
  expect(level).toHaveValue(20);
  fireEvent.change(level, { target: { value: "35" } });
  fireEvent.change(screen.getByTestId("skill-reason-input"), { target: { value: "Видян на обект" } });
  fireEvent.click(screen.getByTestId("skill-save-btn"));
  await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
  const [url, body, cfg] = mockPut.mock.calls[0];
  expect(url).toBe("/workers/w-1/skills/t-tiles");
  expect(body).toEqual({ level: 35, note: "", reason: "Видян на обект" });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
});

test("the reason is required and the level must be 0–100", async () => {
  routeGets(true);
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => screen.getByTestId("skill-edit-t-paint"));
  fireEvent.click(screen.getByTestId("skill-edit-t-paint"));
  const save = await screen.findByTestId("skill-save-btn");
  expect(screen.getByTestId("skill-level-input")).toHaveValue(70);
  expect(save).toBeDisabled();                                 // no reason yet
  fireEvent.change(screen.getByTestId("skill-reason-input"), { target: { value: "Проверка" } });
  expect(save).not.toBeDisabled();
  fireEvent.change(screen.getByTestId("skill-level-input"), { target: { value: "101" } });
  expect(save).toBeDisabled();
  expect(screen.getByText("Цяло число от 0 до 100")).toBeInTheDocument();
  fireEvent.click(save);
  expect(mockPut).not.toHaveBeenCalled();
});

test("remove asks for a reason and keeps the skill in history", async () => {
  routeGets(true);
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => screen.getByTestId("skill-remove-t-paint"));
  fireEvent.click(screen.getByTestId("skill-remove-t-paint"));
  const confirm = await screen.findByTestId("skill-remove-confirm");
  expect(confirm).toBeDisabled();
  expect(screen.getByText("Умението не се изтрива — остава в историята.")).toBeInTheDocument();
  fireEvent.change(screen.getByTestId("skill-remove-reason"), { target: { value: "Не работи вече" } });
  fireEvent.click(confirm);
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/workers/w-1/skills/t-paint/remove");
  expect(body).toEqual({ reason: "Не работи вече" });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
});

test("История: who · when · old → new · why", async () => {
  routeGets(true);
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => screen.getByTestId("skill-history-btn"));
  fireEvent.click(screen.getByTestId("skill-history-btn"));
  const rows = await screen.findAllByTestId("skill-history-row");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("Иван Тестов");
  expect(rows[0]).toHaveTextContent("60 → 70");
  expect(rows[0]).toHaveTextContent("Причина: Добра работа");
  expect(rows[1]).toHaveTextContent("— → 60");
});

test("a reader without the right sees the table but no edit controls", async () => {
  routeGets(false);
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => screen.getByTestId("skill-row-t-paint"));
  expect(screen.queryByTestId("skill-add-btn")).toBeNull();
  expect(screen.queryByTestId("skill-catalog-btn")).toBeNull();
  expect(screen.queryByTestId("skill-edit-t-paint")).toBeNull();
  expect(screen.queryByTestId("skill-accept-t-tiles")).toBeNull();
  expect(screen.getByTestId("skill-history-btn")).toBeInTheDocument();
});

test("a refused read shows the server message", async () => {
  mockGet.mockImplementation((url) => (url === "/workers/w-1/skills"
    ? Promise.reject({ response: { data: { detail: { error_code: "FORBIDDEN", message: "Нямате достъп до картата на този служител" } } } })
    : Promise.resolve({ data: SUGG })));
  render(<EmployeeSkillsTab userId="w-1" />);
  expect(await screen.findByTestId("skills-error")).toHaveTextContent("Нямате достъп");
});

// ── PR #106 review fixes
test("a failed suggestion read is shown, the confirmed levels stay", async () => {
  mockGet.mockImplementation((url) => {
    if (url === "/workers/w-1/skills") return Promise.resolve({ data: SKILLS(true) });
    if (url === "/workers/w-1/skills/suggestions") {
      return Promise.reject({ response: { data: { detail: { error_code: "ERROR", message: "Грешка в отчетите" } } } });
    }
    return Promise.reject(new Error("unexpected " + url));
  });
  render(<EmployeeSkillsTab userId="w-1" />);
  expect(await screen.findByTestId("skills-sugg-error")).toHaveTextContent("Грешка в отчетите");
  expect(screen.getByTestId("skill-row-t-paint")).toHaveTextContent("70%");
  expect(screen.queryByTestId("skill-row-t-tiles")).toBeNull();
});

test("save and remove never share an Idempotency-Key (a failed save keeps its own)", async () => {
  routeGets(true);
  mockPut.mockRejectedValue(new Error("Network Error"));             // no response → key kept
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => screen.getByTestId("skill-edit-t-paint"));
  fireEvent.click(screen.getByTestId("skill-edit-t-paint"));
  fireEvent.change(await screen.findByTestId("skill-reason-input"), { target: { value: "Проверка" } });
  fireEvent.change(screen.getByTestId("skill-level-input"), { target: { value: "80" } });
  fireEvent.click(screen.getByTestId("skill-save-btn"));
  await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
  const putKey = mockPut.mock.calls[0][2].headers["Idempotency-Key"];
  fireEvent.click(screen.getByText("Отказ"));
  fireEvent.click(screen.getByTestId("skill-remove-t-paint"));
  fireEvent.change(await screen.findByTestId("skill-remove-reason"), { target: { value: "Не работи вече" } });
  fireEvent.click(screen.getByTestId("skill-remove-confirm"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  const removeKey = mockPost.mock.calls[0][2].headers["Idempotency-Key"];
  expect(removeKey).toBeTruthy();
  expect(removeKey).not.toBe(putKey);
});

test("Типове работа: every change needs a reason, sent with it; one key per type", async () => {
  routeGets(true);
  mockPatch.mockResolvedValue({ data: {} });
  render(<EmployeeSkillsTab userId="w-1" />);
  await waitFor(() => screen.getByTestId("skill-catalog-btn"));
  fireEvent.click(screen.getByTestId("skill-catalog-btn"));
  const toggle = await screen.findByTestId("catalog-toggle-t-paint");
  expect(toggle).toBeDisabled();                                     // no reason yet
  expect(screen.getByTestId("catalog-add-btn")).toBeDisabled();
  expect(screen.getByTestId("catalog-reason-hint")).toBeInTheDocument();
  fireEvent.change(screen.getByTestId("catalog-reason"), { target: { value: "Не се ползва" } });
  expect(toggle).not.toBeDisabled();
  fireEvent.click(toggle);
  await waitFor(() => expect(mockPatch).toHaveBeenCalledTimes(1));
  const [url, body, cfg] = mockPatch.mock.calls[0];
  expect(url).toBe("/skills/work-types/t-paint");
  expect(body).toEqual({ active: false, reason: "Не се ползва" });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  fireEvent.click(screen.getByTestId("catalog-generic-t-tiles"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledTimes(2));
  expect(mockPatch.mock.calls[1][1]).toEqual({ generic: true, reason: "Не се ползва" });
  expect(mockPatch.mock.calls[1][2].headers["Idempotency-Key"]).not.toBe(cfg.headers["Idempotency-Key"]);
});
