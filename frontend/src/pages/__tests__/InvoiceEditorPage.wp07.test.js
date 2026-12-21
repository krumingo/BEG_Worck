/**
 * RC90 fix-07 · BOT4-17 (FLOW-004): the invoice made from an act shows its lines, VAT rate and
 * discount locked, saves only the other fields, and shows the text of a refusal (never
 * "[object Object]"). An invoice without an act is edited as before.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("react-i18next", () => {
  const t = (key) => key;
  return { useTranslation: () => ({ t }) };
});
const mockParams = { invoiceId: "inv-1" };
jest.mock("react-router-dom", () => ({
  __esModule: true,
  useParams: () => mockParams,
  useNavigate: () => jest.fn(),
  useSearchParams: () => [new URLSearchParams("")],
}), { virtual: true });
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { role: "Admin" } }) }));
jest.mock("@/components/common/SmartAutocomplete", () => ({
  __esModule: true, default: ({ value }) => <input data-testid="cp-name" readOnly value={value || ""} />,
}));
jest.mock("@/components/AdvanceOffsetPanel", () => ({ __esModule: true, default: () => null }));
const mockGet = jest.fn();
const mockPut = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a), put: (...a) => mockPut(...a) },
}));

// eslint-disable-next-line import/first
import InvoiceEditorPage from "@/pages/InvoiceEditorPage";

const INV = {
  id: "inv-1", direction: "Issued", kind: "Invoice", invoice_no: "100", status: "Draft",
  issue_date: "2026-12-01", due_date: "2026-12-31", currency: "EUR", vat_percent: 20,
  counterparty_name: "Клиент", lines: [{ id: "l1", description: "Шпакловка", unit: "m2", qty: 40, unit_price: 10 }],
  subtotal: 400, vat_amount: 80, total: 480, paid_amount: 0, remaining_amount: 480,
};
const ACT = { ...INV, act_id: "act-1", act_number: "АКТ-7" };

async function openForEdit(inv) {
  mockGet.mockImplementation((url) => Promise.resolve({
    data: url === "/finance/invoices/inv-1" ? inv : url.startsWith("/clients") ? { items: [] } : [] }));
  render(<InvoiceEditorPage />);
  await screen.findByTestId("lines-table");
  fireEvent.click(screen.getByTestId("edit-btn"));
}

beforeEach(() => { jest.clearAllMocks(); window.alert = jest.fn(); });

test("an invoice from an act: lines, VAT and discount are locked, the rest is saved", async () => {
  await openForEdit(ACT);
  expect(screen.getByTestId("from-act-note")).toHaveTextContent("АКТ-7");
  expect(screen.queryByTestId("add-line-btn")).not.toBeInTheDocument();
  for (const id of ["vat-input", "line-discount-input-0", "invoice-discount-input"]) expect(screen.getByTestId(id)).toBeDisabled();
  expect(screen.getByDisplayValue("Шпакловка")).toBeDisabled();
  expect(screen.getByTestId("notes-textarea")).toBeEnabled();
  mockPut.mockResolvedValue({ data: {} });
  fireEvent.change(screen.getByTestId("notes-textarea"), { target: { value: "нова бележка" } });
  fireEvent.click(screen.getByTestId("save-btn"));
  await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
  const [url, body] = mockPut.mock.calls[0];
  expect(url).toBe("/finance/invoices/inv-1");
  expect(body.notes).toBe("нова бележка");
  expect(body).not.toHaveProperty("vat_percent");
});

test("a refusal shows its text", async () => {
  await openForEdit(ACT);
  mockPut.mockRejectedValue({ response: { data: { detail: { error_code: "INVOICE_FROM_ACT_LOCKED", message: "Фактурата е по акт" } } } });
  fireEvent.click(screen.getByTestId("save-btn"));
  await waitFor(() => expect(window.alert).toHaveBeenCalledWith("Фактурата е по акт"));
});

test("an invoice without an act is edited as before", async () => {
  await openForEdit(INV);
  expect(screen.queryByTestId("from-act-note")).not.toBeInTheDocument();
  expect(screen.getByTestId("add-line-btn")).toBeInTheDocument();
  expect(screen.getByTestId("vat-input")).toBeEnabled();
  mockPut.mockResolvedValue({ data: {} });
  fireEvent.click(screen.getByTestId("save-btn"));
  await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(2));
  expect(mockPut.mock.calls[0][1].vat_percent).toBe(20);
});
