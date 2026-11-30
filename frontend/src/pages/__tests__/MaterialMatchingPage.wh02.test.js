/**
 * FIX-WH-02 (Р126/Р128/Р130) — the office inbox item („чака цена от документ“ / „това ли е?“) and the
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

test("office: no „друго обяснение“ (Р130); „материал на възложителя“ is sent with its note", async () => {
  mockRole = "Owner";
  mockPost.mockResolvedValue({ data: { ok: true } });
  render(<MaterialMatchingPage />);
  fireEvent.click(await screen.findByTestId("open-resolve"));
  expect(screen.queryByTestId("kind-other")).not.toBeInTheDocument();
  expect(screen.queryByTestId("explanation-input")).not.toBeInTheDocument();
  expect(screen.getByTestId("resolve-form-mv-1")).not.toHaveTextContent("Друго обяснение");
  fireEvent.click(screen.getByTestId("kind-client_supplied"));
  expect(screen.getByTestId("client-supplied-note")).toHaveTextContent("0 €");
  fireEvent.change(screen.getByTestId("note-input"), { target: { value: "Доставено от клиента" } });
  fireEvent.click(screen.getByTestId("resolve-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0][1]).toEqual({ kind: "client_supplied", note: "Доставено от клиента" });
});

test("office: a legacy „друго обяснение“ is open again and re-resolved by a correction", async () => {
  mockRole = "Accountant";
  const legacy = { ...INBOX.receipts[0], candidates: [], candidate_line_ids: [],
    status_label: "нужно е ново решение (друго обяснение отпада, Р130)", needs_re_resolution: true,
    resolution: { id: "srr_mv-1_1", kind: "other", explanation: "Платено в брой" } };
  mockGet.mockImplementation(() => Promise.resolve({ data: { receipts: [legacy], wrong_project_flags: [] } }));
  mockPost.mockResolvedValue({ data: { ok: true } });
  render(<MaterialMatchingPage />);
  expect(await screen.findByTestId("status-label")).toHaveTextContent("нужно е ново решение");
  fireEvent.click(screen.getByTestId("open-resolve"));
  expect(screen.getByTestId("re-resolve")).toHaveTextContent("Платено в брой");
  fireEvent.click(screen.getByTestId("kind-client_supplied"));
  fireEvent.click(screen.getByTestId("resolve-submit"));
  expect(mockPost).not.toHaveBeenCalled();
  expect(mockToast.error).toHaveBeenCalledWith("Корекцията изисква причина");
  fireEvent.change(screen.getByTestId("reason-input"), { target: { value: "Р130" } });
  fireEvent.click(screen.getByTestId("resolve-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0][1]).toEqual({ kind: "client_supplied",
    corrects_resolution_id: "srr_mv-1_1", reason: "Р130" });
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
