/**
 * RC90 WP-08 — „📷 Снимай фактура“: one photo → the AI proposes (WP-09) → the person confirms
 * → WP-07; without AI by hand; „Снимката не се чете“ → „Изпрати така“; the worker has only
 * 💵 / 👛 and one number without the VAT split (Р194, Р196, Р198).
 */
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";

jest.mock("react-i18next", () => {
  const dict = require("@/i18n/parts/wp-08.bg.json");
  const t = (key, vars) => {
    const v = key.split(".").reduce((o, k) => (o ? o[k] : undefined), dict);
    return typeof v === "string" ? v.replace(/{{(\w+)}}/g, (_, k) => vars?.[k]) : key;
  };
  return { useTranslation: () => ({ t }) };
});
const mockApi = { get: jest.fn(), post: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a), put: (...a) => mockApi.put(...a) } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));
let mockUser = { id: "u1", role: "Technician" };
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
let mockUpload = { id: "m1", url: "/media/m1.jpg", duplicate: false };
jest.mock("@/components/media", () => ({
  MediaThumb: () => null,
  errorCode: (e) => e?.response?.data?.detail?.error_code,
  MediaUploader: ({ label, testId, onUploaded }) => <button type="button" data-testid={testId} onClick={() => onUploaded([mockUpload])}>{label}</button>,
}));

// eslint-disable-next-line import/first
import ReceiptCapture from "../ReceiptCapture";

const READING = { status: "read", document_type: "cash_receipt", suggested_kind: "goods", supplier_name: "Магазин Тест", currency: "EUR", total_amount: 24,
  lines: [{ description: "Лепило", quantity: 2, unit: "бр", unit_price: 12, total: 24, vat_rate: 20 }] };
let ai;
let reading;
let extra;
const posts = (url) => mockApi.post.mock.calls.filter((c) => c[0] === url);

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u1", role: "Technician" };
  mockUpload = { id: "m1", url: "/media/m1.jpg", duplicate: false };
  ai = true; reading = READING; extra = {};
  mockApi.get.mockImplementation((url) => {
    if (extra[url]) return Promise.resolve({ data: extra[url] });
    if (url === "/projects") return Promise.resolve({ data: [{ id: "p1", name: "Къща", code: "P1", status: "Active" }, { id: "p2", name: "Блок", code: "P2", status: "Active" }, { id: "p3", name: "Стар", status: "Finished" }] });
    if (url === "/ai/status") return Promise.resolve({ data: { available: ai } });
    return Promise.resolve({ data: { items: [] } });
  });
  mockApi.post.mockImplementation((url, body) => {
    if (url === "/receipts") return Promise.resolve({ data: { id: "r1", status: "draft", ...body } });
    if (url === "/ai/receipts/r1/read") return Promise.resolve({ data: { id: "r1", ai_reading: reading } });
    if (url === "/receipts/r1/submit") return Promise.resolve({ data: { id: "r1", status: "submitted", currency: "EUR", totals: { total: 24 } } });
    return Promise.resolve({ data: {} });
  });
  mockApi.put.mockImplementation((url, body) => Promise.resolve({ data: { id: "r1", status: "draft", ...body } }));
});

test("photo → AI proposes goods → „Да“ → project → sent, one draft, with keys", async () => {
  render(<ReceiptCapture />);
  fireEvent.click(await screen.findByTestId("snap"));
  expect(await screen.findByTestId("kind-question")).toHaveTextContent("Стока ли е?");
  fireEvent.click(screen.getByTestId("kind-yes"));
  expect(screen.getByTestId("send")).toBeDisabled();
  expect(screen.getByTestId("problem")).toHaveTextContent("Избери обект");
  fireEvent.click(screen.getByTestId("receipt-project"));
  expect(screen.queryByTestId("project-p3")).not.toBeInTheDocument();      // finished
  fireEvent.click(screen.getByTestId("project-p1"));
  fireEvent.click(screen.getByTestId("pay-own"));
  expect(screen.getByTestId("total-inc")).toHaveTextContent("24");
  fireEvent.click(screen.getByTestId("send"));
  expect(await screen.findByTestId("receipt-sent")).toHaveTextContent("Изпратено");
  expect(posts("/receipts")).toHaveLength(1);
  expect(posts("/receipts")[0][2].headers["Idempotency-Key"]).toBeTruthy();
  expect(posts("/receipts/r1/submit")[0][2].headers["Idempotency-Key"]).toBeTruthy();
  const body = mockApi.put.mock.calls[0][1];
  expect(body).toMatchObject({ doc_kind: "goods", paid_with: "own", currency: "EUR", supplier_name: "Магазин Тест", media_id: "m1", unreadable: false });
  expect(body.lines[0]).toMatchObject({ qty: 2, unit_price: 10, vat_percent: 20, allocations: [{ type: "project", ref_id: "p1", qty: 2 }] });
  expect(body.lines[0]).not.toHaveProperty("line_kind");
});

test("without AI: nothing is written before „Изпрати“; a line typed by hand", async () => {
  ai = false;
  render(<ReceiptCapture projectId="p1" />);
  fireEvent.click(await screen.findByTestId("snap"));
  fireEvent.click(await screen.findByTestId("add-line"));
  expect(posts("/receipts")).toHaveLength(0);
  fireEvent.change(screen.getByTestId("line-name"), { target: { value: "Винт" } });
  fireEvent.change(screen.getByTestId("line-price"), { target: { value: "1,20" } });
  fireEvent.click(screen.getByTestId("line-save"));
  fireEvent.click(screen.getByTestId("send"));
  await screen.findByTestId("receipt-sent");
  const body = posts("/receipts")[0][1];
  expect(body.lines[0]).toMatchObject({ description: "Винт", qty: 1, unit_price: 1, allocations: [{ type: "project", ref_id: "p1", qty: 1 }] });
  expect(mockApi.put).not.toHaveBeenCalled();
});

test("„Снимката не се чете“ → „Изпрати така“: the photo, the paying way, no lines", async () => {
  reading = { status: "unreadable" };
  render(<ReceiptCapture projectId="p1" />);
  fireEvent.click(await screen.findByTestId("snap"));
  expect(await screen.findByTestId("unreadable")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("send-unreadable"));
  await screen.findByTestId("receipt-sent");
  expect(mockApi.put.mock.calls[0][1]).toMatchObject({ unreadable: true, lines: [], media_id: "m1", project_id: "p1", paid_with: "own" });
});

test("the worker: two paying ways, one number, no VAT, no kind question", async () => {
  mockUser = { id: "u1", role: "Worker" };
  extra["/accountable/my"] = { report: { balance: 50 } };
  render(<ReceiptCapture />);
  fireEvent.click(await screen.findByTestId("snap"));
  await screen.findByTestId("receipt-form");
  expect(screen.queryByTestId("kind-question")).not.toBeInTheDocument();
  expect(screen.getByTestId("pay-accountable")).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByTestId("pay-card")).not.toBeInTheDocument();
  expect(screen.queryByTestId("pay-bank")).not.toBeInTheDocument();
  for (const id of ["total-net", "total-vat", "price-mode"]) expect(screen.queryByTestId(id)).not.toBeInTheDocument();
  expect(screen.getByTestId("receipt-form")).not.toHaveTextContent("ДДС");
  expect(mockApi.get.mock.calls.map((c) => c[0])).not.toEqual(expect.arrayContaining([expect.stringContaining("/assets/")]));
});

describe("the car (Р193, WP-11)", () => {
  const fuel = async () => {
    ai = false;
    render(<ReceiptCapture />);
    fireEvent.click(await screen.findByTestId("snap"));
    fireEvent.click(await screen.findByTestId("pick-fuel"));
    fireEvent.change(screen.getByTestId("fuel-litres"), { target: { value: "40" } });
    fireEvent.change(screen.getByTestId("fuel-amount"), { target: { value: "60" } });
  };

  test("my car is chosen, the kilometres are a whole number and go with the receipt", async () => {
    extra["/assets/vehicles"] = { items: [{ id: "c2", name: "Пикап", plate: "Т2", km: null, holder_user_id: "x" }, { id: "c1", name: "Бус", plate: "Т1", km: 120000, holder_user_id: "u1" }] };
    await fuel();
    expect(screen.getByTestId("vehicle-c1")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("odometer-hint")).toHaveTextContent("Последно: 120000 км");
    expect(screen.getByTestId("send")).toBeEnabled();                       // not obligatory
    fireEvent.change(screen.getByTestId("odometer"), { target: { value: "120.5" } });
    expect(screen.getByTestId("problem")).toHaveTextContent("цяло число");
    fireEvent.change(screen.getByTestId("odometer"), { target: { value: "120 450" } });
    fireEvent.click(screen.getByTestId("send"));
    await screen.findByTestId("receipt-sent");
    expect(posts("/receipts")[0][1]).toMatchObject({ doc_kind: "fuel", vehicle_id: "c1", odometer_km: 120450, lines: [{ unit: "л", qty: 40, unit_price: 1.25, allocations: [{ type: "vehicle", ref_id: "c1", qty: 40 }] }] });
  });

  test("no car chosen → no kilometres are sent", async () => {
    extra["/assets/vehicles"] = { items: [{ id: "c1", name: "Бус", km: 1, holder_user_id: "u1" }] };
    await fuel();
    fireEvent.change(screen.getByTestId("odometer"), { target: { value: "5" } });
    fireEvent.click(screen.getByTestId("vehicle-c1"));                      // taken off
    expect(screen.queryByTestId("odometer")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("receipt-project"));
    fireEvent.click(screen.getByTestId("project-p1"));
    fireEvent.click(screen.getByTestId("send"));
    await screen.findByTestId("receipt-sent");
    expect(posts("/receipts")[0][1]).toMatchObject({ vehicle_id: null, odometer_km: null });
  });

  test("a server without the cars of WP-11: the old list and no field that would be lost", async () => {
    const get = mockApi.get.getMockImplementation();
    mockApi.get.mockImplementation((url, ...r) => (url === "/assets/vehicles" ? Promise.reject({ response: { status: 404 } }) : get(url, ...r)));
    extra["/assets/units"] = { items: [{ id: "c1", item_type: "vehicle", item_name: "Бус", location_type: "employee", location_id: "u1" }, { id: "t1", item_type: "tool", item_name: "Флекс" }] };
    await fuel();
    expect(screen.getByTestId("vehicle-c1")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByTestId("vehicle-t1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("odometer")).not.toBeInTheDocument();
  });
});

test("the AI found no currency → the person must choose it", async () => {
  reading = { ...READING, currency: null };
  render(<ReceiptCapture projectId="p1" />);
  fireEvent.click(await screen.findByTestId("snap"));
  await screen.findByTestId("receipt-form");
  expect(screen.getByTestId("send")).toBeDisabled();
  fireEvent.click(screen.getByTestId("currency-BGN"));
  expect(screen.getByTestId("send")).toBeEnabled();
});

test("the same photo again → a warning with the earlier receipt", async () => {
  mockUpload = { id: "m1", url: "x", duplicate: true };
  extra["/receipts/my"] = { items: [{ id: "old", media_id: "m1", status: "submitted", currency: "EUR", totals: { total: 24 } }] };
  render(<ReceiptCapture projectId="p1" />);
  fireEvent.click(await screen.findByTestId("snap"));
  expect(await screen.findByTestId("twin")).toHaveTextContent("вече е изпратена");
});

test("a lost answer of „Изпрати“ → the retry finds it already sent, no second receipt", async () => {
  render(<ReceiptCapture projectId="p1" />);
  fireEvent.click(await screen.findByTestId("snap"));
  await screen.findByTestId("receipt-form");
  const answer = mockApi.post.getMockImplementation();
  mockApi.post.mockImplementation((url, ...rest) => (url.endsWith("/submit") ? Promise.reject(new Error("Network Error")) : answer(url, ...rest)));
  fireEvent.click(screen.getByTestId("send"));
  await waitFor(() => expect(posts("/receipts/r1/submit")).toHaveLength(1));
  await waitFor(() => expect(screen.getByTestId("send")).toBeEnabled());
  mockApi.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: { error_code: "RECEIPT_NOT_EDITABLE", message: "x" } } } });
  extra["/receipts/r1"] = { id: "r1", status: "submitted", currency: "EUR", totals: { total: 24 } };
  fireEvent.click(screen.getByTestId("send"));
  expect(await screen.findByTestId("receipt-sent")).toHaveTextContent("24");
  expect(posts("/receipts")).toHaveLength(1);
});
