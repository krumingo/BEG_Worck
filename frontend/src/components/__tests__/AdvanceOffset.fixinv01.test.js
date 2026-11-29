/**
 * FIX-INV-01 — „прихвани аванс“ on the final invoice and the three advance numbers on the
 * project card (FLOW-008 §Аванси: получен / прихванат / неприхванат аванс).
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
// eslint-disable-next-line import/first
import ProjectFinanceCard from "@/components/ProjectFinanceCard";

const listing = (over = {}) => ({
  invoice: { id: "f1", invoice_no: "INV-2", status: "Sent", total: 12000, paid_amount: 0,
             advance_offset_amount: 0, remaining_amount: 12000, amount_due: 12000 },
  is_final_invoice: true, is_proforma: false, offsets: [],
  candidates: [{ proforma_id: "pf1", invoice_no: "PF-1", received: 6000, offset: 0, available: 6000 }],
  ...over,
});

beforeEach(() => { mockGet.mockReset(); mockPost.mockReset(); });

test("the picker offers the paid proforma and posts the offset with an Idempotency-Key", async () => {
  mockGet.mockResolvedValueOnce({ data: listing() });
  mockGet.mockResolvedValueOnce({ data: listing({
    invoice: { id: "f1", status: "PartiallyPaid", total: 12000, advance_offset_amount: 6000, amount_due: 6000 },
    candidates: [],
    offsets: [{ id: "o1", status: "active", amount: 6000, proforma_no: "PF-1", proforma_id: "pf1",
                created_at: "2026-02-03T10:00:00Z" }] }) });
  mockPost.mockResolvedValueOnce({ data: { ok: true } });
  const changed = jest.fn();
  render(<AdvanceOffsetPanel invoiceId="f1" canManage onChanged={changed} />);
  await waitFor(() => expect(screen.getByTestId("advance-offset-picker")).toBeInTheDocument());
  expect(mockGet).toHaveBeenCalledWith("/finance/invoices/f1/advance-offsets");
  expect(screen.getByTestId("advance-offset-proforma-select")).toHaveValue("pf1");
  expect(screen.getByTestId("advance-offset-amount")).toHaveValue(6000);   // min(available, due)
  fireEvent.click(screen.getByTestId("advance-offset-submit"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/finance/invoices/f1/advance-offsets");
  expect(body).toEqual({ proforma_id: "pf1", amount: 6000 });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  await waitFor(() => expect(screen.getAllByTestId("advance-offset-row")).toHaveLength(1));
  expect(changed).toHaveBeenCalled();
  expect(screen.queryByTestId("advance-offset-picker")).not.toBeInTheDocument();
});

test("more than the available advance is refused before any request", async () => {
  mockGet.mockResolvedValueOnce({ data: listing() });
  render(<AdvanceOffsetPanel invoiceId="f1" canManage />);
  await waitFor(() => expect(screen.getByTestId("advance-offset-amount")).toBeInTheDocument());
  fireEvent.change(screen.getByTestId("advance-offset-amount"), { target: { value: "6000.5" } });
  fireEvent.click(screen.getByTestId("advance-offset-submit"));
  expect(await screen.findByTestId("advance-offset-error")).toHaveTextContent("неприхванат аванс");
  expect(mockPost).not.toHaveBeenCalled();
});

test("no picker without manage rights, nothing for a proforma", async () => {
  mockGet.mockResolvedValueOnce({ data: listing() });
  const { container, unmount } = render(<AdvanceOffsetPanel invoiceId="f1" canManage={false} />);
  await waitFor(() => expect(mockGet).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
  unmount();
  mockGet.mockResolvedValueOnce({ data: listing({ is_final_invoice: false, is_proforma: true }) });
  const r2 = render(<AdvanceOffsetPanel invoiceId="pf1" canManage />);
  await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
  expect(r2.container).toBeEmptyDOMElement();
});

test("an active offset is reversed with a reason (сторно), never deleted", async () => {
  const off = { id: "o1", status: "active", amount: 6000, proforma_no: "PF-1", created_at: "2026-02-03" };
  mockGet.mockResolvedValue({ data: listing({ candidates: [], offsets: [off],
    invoice: { id: "f1", status: "PartiallyPaid", total: 12000, amount_due: 6000 } }) });
  mockPost.mockResolvedValueOnce({ data: { ok: true } });
  const prompt = jest.spyOn(window, "prompt").mockReturnValue("грешка");
  render(<AdvanceOffsetPanel invoiceId="f1" canManage />);
  fireEvent.click(await screen.findByTestId("advance-offset-reverse-o1"));
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  const [url, body, cfg] = mockPost.mock.calls[0];
  expect(url).toBe("/finance/invoices/f1/advance-offsets/o1/reverse");
  expect(body).toEqual({ reason: "грешка" });
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  prompt.mockRestore();
});

test("the project card shows получен / прихванат / неприхванат аванс and per-invoice awaiting", async () => {
  mockGet.mockResolvedValueOnce({ data: {
    total_revenue: 5000, total_invoiced: 12000, total_received: 6000, total_expense: 0,
    gross_profit: 5000, margin_pct: 100, awaiting_payment_gross: 6000,
    advance_received: 6000, advance_offset: 6000, advance_unoffset: 0 } });
  render(<ProjectFinanceCard projectId="p1" />);
  await waitFor(() => expect(screen.getByTestId("finance-card-advances")).toBeInTheDocument());
  expect(mockGet).toHaveBeenCalledWith("/projects/p1/pnl/summary");
  const n = (id) => screen.getByTestId(id).textContent.replace(/\s/g, "");
  expect(n("finance-card-advance-received")).toBe("6000€");
  expect(n("finance-card-advance-offset")).toBe("6000€");
  expect(n("finance-card-advance-unoffset")).toBe("0€");
  expect(screen.getByText("Фактурирано, чака плащане")).toBeInTheDocument();
});
