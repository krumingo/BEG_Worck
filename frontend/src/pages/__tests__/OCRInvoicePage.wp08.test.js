/**
 * RC90 WP-08 (BOT6-04) — the office's invoice upload goes through the File Registry
 * (/media/upload → /ocr-invoice/from-media), and the reviewed document becomes a receipt of
 * WP-07 with the REVIEWED values; the old upload and the old „pending expense“ are not called.
 */
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("react-i18next", () => {
  const dict = { ...require("@/i18n/bg.json"), ...require("@/i18n/parts/wp-08.bg.json") };
  const t = (key) => key.split(".").reduce((o, k) => (o ? o[k] : undefined), dict) ?? key;
  return { useTranslation: () => ({ t }) };
});
const mockApi = { get: jest.fn(), post: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a), put: (...a) => mockApi.put(...a) } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "Accountant" } }) }));
jest.mock("@/components/common/SmartAutocomplete", () => ({ __esModule: true, default: () => null }));

// eslint-disable-next-line import/first
import OCRInvoicePage, { isoDate } from "@/pages/OCRInvoicePage";

const DOC = { id: "i1", file_name: "f.pdf", status: "reviewed", confidence_score: 0.6, warnings: [], created_at: "2026-11-20T10:00:00Z",
  detected_data: { supplier_name: "Грешно ЕООД" }, reviewed_data: { supplier_name: "Фирма ЕООД", invoice_number: "0001", invoice_date: "20.11.2026", currency: "EUR", notes: "" } };
const posts = (url) => mockApi.post.mock.calls.filter((c) => c[0] === url);

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.get.mockImplementation((url) => {
    if (url.startsWith("/ocr-invoice")) return Promise.resolve({ data: { items: [DOC, { ...DOC, id: "i2", file_name: "taken.pdf", flow: "receipt" }] } });
    if (url === "/ai/status") return Promise.resolve({ data: { available: true } });
    if (url === "/receipts/i1") return Promise.resolve({ data: { id: "i1", status: "draft", buyer_user_id: "o1", document_type: "invoice", supplier_name: "Фирма ЕООД", currency: "EUR", media_id: "m1", lines: [],
      ai_reading: { status: "read", document_type: "invoice", supplier_name: "Друго", currency: "EUR", lines: [{ description: "Цимент", quantity: 10, unit: "бр", unit_price: 5, vat_rate: 20 }] } } });
    return Promise.resolve({ data: { items: [] } });
  });
  mockApi.post.mockImplementation((url) => Promise.resolve({ data: url === "/media/upload" ? { id: "m1", url: "/m1" } : { ...DOC, status: "processed" } }));
});

test("the upload goes to the registry, then an intake is made from the media", async () => {
  render(<OCRInvoicePage />);
  fireEvent.change(await screen.findByTestId("ocr-upload-input"), { target: { files: [new File(["x"], "f.pdf", { type: "application/pdf" })] } });
  await waitFor(() => expect(posts("/ocr-invoice/from-media")).toHaveLength(1));
  expect(posts("/ocr-invoice/from-media")[0][1]).toEqual({ media_id: "m1", project_id: null });
  expect(posts("/media/upload")).toHaveLength(1);
  expect(posts("/ocr-invoice/upload")).toHaveLength(0);
  await screen.findByTestId("ocr-currency");
});

test("the reviewed document → a receipt with the reviewed values, the AI lines wait for a person", async () => {
  render(<OCRInvoicePage />);
  fireEvent.click(await screen.findByText("f.pdf"));
  expect(screen.queryByText("taken.pdf")).not.toBeInTheDocument();
  fireEvent.click(await screen.findByTestId("ocr-approve"));
  expect(await screen.findByTestId("receipt-edit")).toBeInTheDocument();
  expect(posts("/receipts/from-intake/i1")[0][1]).toEqual({ document_type: "invoice", supplier_name: "Фирма ЕООД", receipt_no: "0001", receipt_date: "2026-11-20", currency: "EUR", note: null });
  expect(mockApi.put.mock.calls.map((c) => c[0])).not.toContain("/ocr-invoice/i1/approve");
  await screen.findByTestId("line-ai-0");
  expect(screen.getByTestId("line-ai-0")).toHaveTextContent("Цимент");
  expect(screen.getByTestId("supplier")).toHaveValue("Фирма ЕООД");       // what the person reviewed stays
  expect(posts("/receipts/i1/submit")).toHaveLength(0);
});

test("isoDate", () => {
  expect(["2026-12-01", "1.2.2026", "вчера", null].map(isoDate)).toEqual(["2026-12-01", "2026-02-01", null, null]);
});
