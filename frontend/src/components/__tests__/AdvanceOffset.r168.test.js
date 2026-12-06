/**
 * Р168 — the advance panel on a supplier's (Received) final invoice: „приспаднат аванс“
 * from the supplier's paid advance invoice, posted with an Idempotency-Key (same API as
 * FIX-INV-01).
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

// eslint-disable-next-line import/first
import AdvanceOffsetPanel from "@/components/AdvanceOffsetPanel";

const listing = (over = {}) => ({
  invoice: { id: "f1", invoice_no: "PR-01406", status: "Sent", total: 37969.67, paid_amount: 0,
             advance_offset_amount: 0, remaining_amount: 37969.67, amount_due: 37969.67 },
  is_final_invoice: true, is_proforma: false, direction: "Received", offsets: [],
  candidates: [{ proforma_id: "a1", invoice_no: "AV-1", received: 10000, offset: 0, available: 10000 },
               { proforma_id: "a2", invoice_no: "AV-2", received: 12500, offset: 0, available: 12500 }],
  ...over,
});

beforeEach(() => { mockGet.mockReset(); mockPost.mockReset(); });

test("supplier final invoice: the picker offers the paid advance invoices and deducts one", async () => {
  mockGet.mockResolvedValueOnce({ data: listing() });
  mockGet.mockResolvedValueOnce({ data: listing({
    invoice: { id: "f1", status: "PartiallyPaid", total: 37969.67, amount_due: 27969.67 },
    candidates: [listing().candidates[1]],
    offsets: [{ id: "o1", status: "active", amount: 10000, proforma_no: "AV-1", proforma_id: "a1",
                created_at: "2026-12-06T10:00:00Z" }] }) });
  mockPost.mockResolvedValueOnce({ data: { ok: true } });
  render(<AdvanceOffsetPanel invoiceId="f1" canManage />);
  await waitFor(() => expect(screen.getByTestId("advance-offset-picker")).toBeInTheDocument());
  expect(screen.getByText("Приспаднат аванс")).toBeInTheDocument();
  expect(screen.getByText(/същия доставчик и обект/)).toBeInTheDocument();
  expect(screen.getByTestId("advance-offset-amount")).toHaveValue(10000);
  fireEvent.click(screen.getByTestId("advance-offset-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/finance/invoices/f1/advance-offsets");
  expect(body).toEqual({ proforma_id: "a1", amount: 10000 });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  await waitFor(() => expect(screen.getAllByTestId("advance-offset-row")).toHaveLength(1));
  expect(screen.getByTestId("advance-offset-row")).toHaveTextContent("от авансова фактура AV-1");
});

test("issued final invoice keeps the FIX-INV-01 wording", async () => {
  mockGet.mockResolvedValueOnce({ data: listing({ direction: "Issued" }) });
  render(<AdvanceOffsetPanel invoiceId="f1" canManage />);
  await waitFor(() => expect(screen.getByTestId("advance-offset-picker")).toBeInTheDocument());
  expect(screen.getByText("Прихванат аванс")).toBeInTheDocument();
  expect(screen.getByTestId("advance-offset-submit")).toHaveTextContent("Прихвани аванс");
});
