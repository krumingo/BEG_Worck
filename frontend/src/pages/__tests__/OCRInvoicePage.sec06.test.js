/**
 * FIX-SEC-06 (CLAUDE §10) — the OCR never invents a currency. An intake whose text showed
 * none arrives with currency null: the review screen shows it empty (not a silent "EUR"),
 * asks the human to pick BGN or EUR, and "Одобри" stays disabled until the picked currency
 * is saved with the review. A detected currency is shown as detected.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import bg from "@/i18n/bg.json";

jest.mock("react-i18next", () => {
  const dict = require("@/i18n/bg.json");
  const t = (key) => key.split(".").reduce((o, k) => (o ? o[k] : undefined), dict) ?? key;
  return { useTranslation: () => ({ t }) };
});

const mockGet = jest.fn();
const mockPut = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), put: (...a) => mockPut(...a), post: jest.fn() },
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/common/SmartAutocomplete", () => ({
  __esModule: true,
  default: ({ value }) => <input data-testid="supplier" readOnly value={value || ""} />,
}));

// eslint-disable-next-line import/first
import OCRInvoicePage, { savedCurrencyOk } from "@/pages/OCRInvoicePage";

const BASE = { id: "i1", file_name: "f.txt", confidence_score: 0.6, warnings: [],
               created_at: "2026-11-20T10:00:00Z" };
const NO_CUR = { ...BASE, status: "processed", reviewed_data: null,
                 detected_data: { supplier_name: "Фирма ЕООД", total_amount: 1500, currency: null } };

function serve(items) {
  mockGet.mockImplementation((url) => Promise.resolve(
    { data: url.startsWith("/ocr-invoice") ? { items } : { items: [] } }));
}

async function openFirst() {
  render(<OCRInvoicePage />);
  fireEvent.click(await screen.findByText("f.txt"));
  return screen.findByTestId("ocr-currency");
}

beforeEach(() => { jest.clearAllMocks(); });

test("no currency in the text -> empty select, the human is asked to pick", async () => {
  serve([NO_CUR]);
  const sel = await openFirst();
  expect(sel.value).toBe("");
  expect(screen.getByTestId("ocr-currency-missing")).toHaveTextContent(bg.ocrInvoice.currencyMissing);
  expect([...sel.querySelectorAll("option")].map(o => o.value)).toEqual(["", "BGN", "EUR"]);
});

test("reviewed without a currency -> Одобри is disabled", async () => {
  serve([{ ...NO_CUR, status: "reviewed", reviewed_data: { supplier_name: "Фирма ЕООД" } }]);
  await openFirst();
  expect(screen.getByTestId("ocr-approve")).toBeDisabled();
});

test("picked and saved -> Одобри is enabled; the review sends the picked currency", async () => {
  serve([NO_CUR]);
  const sel = await openFirst();
  fireEvent.change(sel, { target: { value: "BGN" } });
  expect(screen.queryByTestId("ocr-currency-missing")).not.toBeInTheDocument();
  mockPut.mockResolvedValue({ data: { ...NO_CUR, status: "reviewed",
                                      reviewed_data: { currency: "BGN", total_amount: 1500 } } });
  fireEvent.click(screen.getByText(bg.ocrInvoice.saveReview));
  await waitFor(() => expect(mockPut).toHaveBeenCalled());
  expect(mockPut.mock.calls[0][0]).toBe("/ocr-invoice/i1/review");
  expect(mockPut.mock.calls[0][1].currency).toBe("BGN");
  await waitFor(() => expect(screen.getByTestId("ocr-approve")).toBeEnabled());
});

test("picked but not saved -> Одобри stays disabled", async () => {
  serve([{ ...NO_CUR, status: "reviewed", reviewed_data: { currency: "EUR" } }]);
  const sel = await openFirst();
  expect(sel.value).toBe("EUR");
  expect(screen.getByTestId("ocr-approve")).toBeEnabled();
  fireEvent.change(sel, { target: { value: "BGN" } });
  expect(screen.getByTestId("ocr-approve")).toBeDisabled();
});

test("a detected currency is shown as detected", async () => {
  serve([{ ...NO_CUR, detected_data: { ...NO_CUR.detected_data, currency: "BGN" } }]);
  const sel = await openFirst();
  expect(sel.value).toBe("BGN");
  expect(screen.queryByTestId("ocr-currency-missing")).not.toBeInTheDocument();
});

test("savedCurrencyOk accepts only a saved BGN / EUR", () => {
  expect(savedCurrencyOk({ reviewed_data: { currency: "EUR" } })).toBe(true);
  expect(savedCurrencyOk({ reviewed_data: { currency: "BGN" } })).toBe(true);
  expect(savedCurrencyOk({ reviewed_data: {} })).toBe(false);
  expect(savedCurrencyOk({ reviewed_data: null, detected_data: { currency: "EUR" } })).toBe(false);
});
