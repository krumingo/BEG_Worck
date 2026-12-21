/**
 * RC90 (BOT2-01, Р186 / FLOW-032) — the office approves a field request without typing an id:
 * the article is searched by words (GET /material-requests/items) and picked from the list.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockGet = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
}));
jest.mock("react-router-dom", () => ({
  useNavigate: () => jest.fn(), useSearchParams: () => [new URLSearchParams(), jest.fn()],
}), { virtual: true });
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { role: "Owner" } }) }));

// eslint-disable-next-line import/first
import ProcurementPage from "@/pages/ProcurementPage";

const REQ = { id: "r1", request_number: "MR-0001", status: "wait", project_code: "А", project_name: "Обект",
  created_at: "2026-12-21T08:00:00+00:00",
  lines: [{ id: "l1", material_name: "лепило", qty_requested: 10, unit: "чувал" },
    { id: "l2", material_name: "Профил UD", qty_requested: 5, unit: "бр" }] };
const ITEMS = {
  "лепило": { items: [{ id: "it-a", name: "Лепило C2TE", unit: "чувал", exact: false },
    { id: "it-b", name: "Лепило за плочки", unit: "чувал", exact: false }], more: false },
  "Профил UD": { items: [{ id: "it-p", name: "Профил UD", unit: "бр", exact: true }], more: false },
  "гипс": { items: [], more: false },
};

beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockImplementation((url, cfg) => Promise.resolve({ data:
    url === "/material-requests" ? [REQ]
      : url === "/material-requests/items" ? ITEMS[cfg.params.q] || { items: [], more: false } : [] }));
  mockPost.mockResolvedValue({ data: {} });
});

const openDialog = async () => {
  render(<ProcurementPage />);
  fireEvent.click(await screen.findByTestId("req-decide-r1"));
};

test("the article is picked from the list and its id goes with the approval", async () => {
  await openDialog();
  // the same name, only one article → filled in, and visible
  expect(await screen.findByTestId("item-chosen-l2")).toHaveTextContent("Профил UD");
  expect(screen.getByTestId("req-approve-btn")).toBeDisabled();
  fireEvent.click(await screen.findByTestId("item-option-l1-it-b"));
  expect(screen.getByTestId("item-chosen-l1")).toHaveTextContent("Лепило за плочки");
  expect(screen.getByTestId("req-approve-btn")).toBeEnabled();
  fireEvent.click(screen.getByTestId("req-approve-btn"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][0]).toBe("/material-requests/r1/approve");
  expect(mockPost.mock.calls[0][1].items).toEqual({ l1: "it-b", l2: "it-p" });
});

test("„Смени“ drops the old article until another is picked; no match says so", async () => {
  await openDialog();
  fireEvent.click(await screen.findByTestId("item-option-l1-it-a"));
  await screen.findByTestId("item-chosen-l2");
  fireEvent.click(screen.getByTestId("item-change-l2"));
  expect(screen.getByTestId("req-approve-btn")).toBeDisabled();
  fireEvent.change(screen.getByTestId("item-search-l2"), { target: { value: "гипс" } });
  expect(await screen.findByTestId("item-none-l2")).toBeInTheDocument();
  expect(screen.getByTestId("req-approve-btn")).toBeDisabled();
});
