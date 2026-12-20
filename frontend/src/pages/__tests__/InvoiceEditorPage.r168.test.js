/**
 * Р168 (Р167(2)) — the invoice form (issued and received): a discount column per line, a
 * discount on the whole invoice, totals before / after; the save sends the discounts; a
 * supplier's invoice can be marked as an advance invoice; old invoices show as before.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("react-i18next", () => {
  const dict = require("@/i18n/bg.json");
  const t = (key) => key.split(".").reduce((o, k) => (o ? o[k] : undefined), dict) ?? key;
  return { useTranslation: () => ({ t }) };
});
const mockParams = { invoiceId: "inv-1" };
const mockNavigate = jest.fn();
// jest 27 cannot load react-router-dom 7 (see MasterDataRoute.test.js): virtual stand-in
jest.mock("react-router-dom", () => ({
  __esModule: true,
  useParams: () => mockParams,
  useNavigate: () => mockNavigate,
  useSearchParams: () => [new URLSearchParams("")],
}), { virtual: true });
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { role: "Admin" } }) }));
jest.mock("@/components/common/SmartAutocomplete", () => ({
  __esModule: true,
  default: ({ value }) => <input data-testid="cp-name" readOnly value={value || ""} />,
}));
jest.mock("@/components/AdvanceOffsetPanel", () => ({
  __esModule: true, default: () => <div data-testid="advance-panel" />,
}));
const mockGet = jest.fn();
const mockPut = jest.fn();
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), put: (...a) => mockPut(...a), post: (...a) => mockPost(...a) },
}));

// eslint-disable-next-line import/first
import InvoiceEditorPage from "@/pages/InvoiceEditorPage";

const INV = {
  id: "inv-1", direction: "Received", kind: "Invoice", invoice_no: "0000025355", status: "Draft",
  issue_date: "2026-12-01", due_date: "2026-12-31", currency: "EUR", vat_percent: 20,
  counterparty_name: "Доставчик", lines: [
    { id: "l1", description: "Плочки", unit: "pcs", qty: 1, unit_price: 1000 },
    { id: "l2", description: "Лепило", unit: "pcs", qty: 1, unit_price: 455.76 },
    { id: "l3", description: "Фуга", unit: "pcs", qty: 1, unit_price: 200 }],
  subtotal: 1655.76, vat_amount: 331.15, total: 1986.91, paid_amount: 0, remaining_amount: 1986.91,
};

function serve(inv) {
  mockGet.mockImplementation((url) => {
    if (url === "/finance/invoices/inv-1") return Promise.resolve({ data: inv });
    if (url === "/clients?page_size=100") return Promise.resolve({ data: { items: [] } });
    return Promise.resolve({ data: [] });
  });
}

async function openForEdit(inv) {
  serve(inv);
  render(<InvoiceEditorPage />);
  await screen.findByTestId("lines-table");
  const edit = screen.queryByTestId("edit-btn");
  if (edit) fireEvent.click(edit);
}

beforeEach(() => { jest.clearAllMocks(); });

test("an old invoice shows as before: no discount rows, subtotal 1 655,76", async () => {
  await openForEdit(INV);
  expect(screen.getAllByTestId(/^line-discount-input-/)).toHaveLength(3);
  expect(screen.getByTestId("invoice-discount-field")).toBeInTheDocument();
  expect(screen.queryByTestId("totals-before-discount")).not.toBeInTheDocument();
  expect(screen.getByTestId("totals-subtotal").textContent.replace(/\s/g, "")).toMatch(/1655[.,]76/);
});

test("25 % on the invoice → 1 241,82; before / after are shown and the save sends the discount", async () => {
  await openForEdit(INV);
  fireEvent.change(screen.getByTestId("invoice-discount-input"), { target: { value: "25" } });
  await waitFor(() => expect(screen.getByTestId("totals-before-discount")).toBeInTheDocument());
  expect(screen.getByTestId("totals-before-discount").textContent.replace(/\s/g, "")).toMatch(/1655[.,]76/);
  expect(screen.getByTestId("totals-invoice-discount").textContent.replace(/\s/g, "")).toMatch(/413[.,]94/);
  expect(screen.getByTestId("totals-subtotal").textContent.replace(/\s/g, "")).toMatch(/1241[.,]82/);
  // a line discount in amount
  fireEvent.change(screen.getByTestId("line-discount-type-2"), { target: { value: "amount" } });
  fireEvent.change(screen.getByTestId("line-discount-input-2"), { target: { value: "20" } });
  await waitFor(() => expect(screen.getByTestId("totals-lines-discount")).toBeInTheDocument());
  expect(screen.getByTestId("line-total-2").textContent.replace(/\s/g, "")).toMatch(/180[.,]00/);
  // the advance-invoice mark is offered on a supplier's Invoice
  expect(screen.getByTestId("is-advance-checkbox")).toBeInTheDocument();

  mockPut.mockResolvedValue({ data: {} });
  fireEvent.click(screen.getByTestId("save-btn"));
  await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(2));
  const [url, body] = mockPut.mock.calls[1];
  expect(url).toBe("/finance/invoices/inv-1/lines");
  expect(body.discount_percent).toBe(25);
  expect(body.discount_amount).toBe(null);
  expect(body.lines[2]).toMatchObject({ unit_price: 200, discount_amount: 20, discount_percent: null });
  expect(body.lines[0]).toMatchObject({ discount_amount: null, discount_percent: null });
});

test("a stored discounted invoice opens with its discounts", async () => {
  await openForEdit({ ...INV, discount_percent: 25,
    lines: [{ ...INV.lines[0], discount_amount: 100 }, INV.lines[1], INV.lines[2]] });
  expect(screen.getByTestId("invoice-discount-input")).toHaveValue(25);
  expect(screen.getByTestId("line-discount-input-0")).toHaveValue(100);
  expect(screen.getByTestId("line-discount-type-0")).toHaveValue("amount");
  expect(screen.getByTestId("totals-lines-discount")).toBeInTheDocument();
});

test("an issued invoice has no advance-invoice mark", async () => {
  await openForEdit({ ...INV, direction: "Issued" });
  expect(screen.queryByTestId("is-advance-checkbox")).not.toBeInTheDocument();
  expect(screen.getAllByTestId(/^line-discount-input-/)).toHaveLength(3);
});
