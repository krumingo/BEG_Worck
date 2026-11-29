/**
 * FIX-WH-02 (Р126/Р128) — the office inbox item („чака цена от документ“ / „това ли е?“) and the
 * technician's check: each decision is sent with an Idempotency-Key, a retry of the
 * same decision reuses it, and the technician sees no money.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockGet = jest.fn();
const mockPost = jest.fn();
let mockRole = "Accountant";
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) },
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { role: mockRole } }) }));

// eslint-disable-next-line import/first
import MaterialMatchingPage from "@/pages/MaterialMatchingPage";
// eslint-disable-next-line import/first
import { toast as mockToast } from "sonner";

const INBOX = {
  receipts: [{
    movement_id: "mv-1", project_id: "p1", material_name: "Лепило", qty: 40, unit: "bag",
    status_label: "това ли е?",
    candidate_line_ids: ["il-1"],
    candidates: [{ id: "il-1", description: "Лепило", qty: 40, unit: "bag", line_total_ex_vat: 511.2 }],
  }],
  wrong_project_flags: [{ invoice_line_id: "il-9", project_id: "p1", description: "Плочки",
                          allocated_qty: 20, unit: "m2", invoice_id: "inv-9",
                          check: { note: "За обект Б" } }],
};
const CHECKS = { tasks: [{ invoice_line_id: "il-5", project_id: "p1", description: "Плочки",
                           allocated_qty: 20, unit: "m2", project: { code: "P1" } }], done: [] };

beforeEach(() => {
  jest.clearAllMocks();
  mockGet.mockImplementation((url) => Promise.resolve(
    { data: url.endsWith("office-inbox") ? INBOX : CHECKS }));
});

test("office: the receipt shows „това ли е?“ and links the candidate line with a key", async () => {
  mockRole = "Accountant";
  mockPost.mockRejectedValueOnce({ response: { data: { detail: { message: "мрежа" } } } })
    .mockResolvedValueOnce({ data: { ok: true } });
  render(<MaterialMatchingPage />);
  expect(await screen.findByTestId("status-label")).toHaveTextContent("това ли е?");
  expect(screen.getByTestId("candidate-question")).toHaveTextContent("Лепило");
  // Р128: the site receipt shows no price and no cost
  expect(screen.getByTestId("receipt-mv-1")).not.toHaveTextContent("511");
  expect(screen.getByTestId("no-cost-note")).toHaveTextContent("Не е разход");
  expect(screen.getByTestId("flag-il-9")).toHaveTextContent("За обект Б");
  fireEvent.click(screen.getByTestId("open-resolve"));
  fireEvent.click(screen.getByTestId("resolve-submit"));
  await waitFor(() => expect(mockToast.error).toHaveBeenCalledWith("мрежа"));
  fireEvent.click(screen.getByTestId("resolve-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(2));
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/material-matching/receipts/mv-1/resolve");
  expect(body).toEqual({ kind: "invoice_line", invoice_line_id: "il-1" });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  // the retry of the same decision reuses the key
  expect(mockPost.mock.calls[1][2].headers["Idempotency-Key"]).toBe(cfg.headers["Idempotency-Key"]);
});

test("office: another explanation sends the free text", async () => {
  mockRole = "Owner";
  mockPost.mockResolvedValue({ data: { ok: true } });
  render(<MaterialMatchingPage />);
  fireEvent.click(await screen.findByTestId("open-resolve"));
  fireEvent.click(screen.getByTestId("kind-other"));
  fireEvent.change(screen.getByTestId("explanation-input"), { target: { value: "Дарение" } });
  fireEvent.click(screen.getByTestId("resolve-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0][1]).toEqual({ kind: "other", explanation: "Дарение" });
});

test("technician: confirms a line, rejection needs a note; no money shown", async () => {
  mockRole = "Technician";
  mockPost.mockResolvedValue({ data: { ok: true } });
  render(<MaterialMatchingPage />);
  expect(await screen.findByTestId("task-il-5")).toHaveTextContent("Плочки — 20 m2");
  expect(screen.queryByTestId("office-inbox")).not.toBeInTheDocument();
  expect(screen.getByTestId("technician-checks")).not.toHaveTextContent("€");
  fireEvent.click(screen.getByTestId("check-reject"));
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockToast.error).toHaveBeenCalledWith("Напишете защо не са за този обект");
  fireEvent.click(screen.getByTestId("check-confirm"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/material-matching/invoice-lines/il-5/check");
  expect(body).toEqual({ project_id: "p1", decision: "confirmed", note: undefined });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
});
