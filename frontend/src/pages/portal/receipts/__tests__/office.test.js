/**
 * RC90 WP-08 — the screens around the receipt: the technician's check, the office's box with
 * „Одобри всичко“ (В5: never the buyer), the accountable money with „Получих“ and the second
 * person above the limit, „Разходи“ of the worker.
 */
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
let mockUser;
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("@/components/media", () => ({ MediaThumb: () => <i data-testid="thumb" />, MediaUploader: () => null, errorCode: () => null }));

// eslint-disable-next-line import/first
import { AccountableOffice, MyMoney, MyReceipts, ReceiptsInbox, SiteReceiptChecks } from "../index";
// eslint-disable-next-line import/first
import { toast as mockToast } from "sonner";

let data;
const calls = (url) => mockApi.post.mock.calls.filter((c) => c[0] === url);
beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "boss", role: "Accountant" };
  data = { "/projects": [{ id: "p1", name: "Къща", status: "Active" }],
    "/finance/accounts": [{ id: "kasa", name: "Каса", active: true }, { id: "acc-u1", name: "Личната", kind: "accountable", active: true }],
    "/users": [{ id: "u1", first_name: "Иван", last_name: "Тестов" }] };
  mockApi.get.mockImplementation((url, cfg) => {
    const v = data[cfg?.params?.status ? `${url}?${cfg.params.status}` : url] ?? data[url];
    return Promise.resolve({ data: v ?? { items: [] } });
  });
  mockApi.post.mockResolvedValue({ status: 201, data: {} });
});

const line = (id, over = {}) => ({ id, description: `Ред ${id}`, unit: "бр", qty: 2, unit_price: 10, vat_percent: 20, line_kind: "material", allocations: [{ type: "project", ref_id: "p1", qty: 2 }], ...over });
const check = (id, status, over = {}) => ({ invoice_line_id: id, description: `Ред ${id}`, dest_type: "project", dest_ref_id: "p1", qty: 2, status, checker: "technician", ...over });

describe("the technician", () => {
  beforeEach(() => {
    mockUser = { id: "t1", role: "Technician" };
    data["/receipts/site-checks"] = { open: 2, items: [{ id: "r1", supplier_name: "Магазин", media_url: "/x.jpg", lines: [line("a"), line("b")], checks: [check("a", "open"), check("b", "open")] }] };
  });

  test("„Има го“ line by line, no sums and no photo of another person's receipt", async () => {
    const onCount = jest.fn();
    render(<SiteReceiptChecks onCount={onCount} />);
    fireEvent.click(await screen.findByTestId("yes-a:p1"));
    await waitFor(() => expect(calls("/receipts/r1/lines/a/check")).toHaveLength(1));
    expect(calls("/receipts/r1/lines/a/check")[0][1]).toEqual({ project_id: "p1", decision: "confirmed" });
    expect(calls("/receipts/r1/lines/a/check")[0][2].headers["Idempotency-Key"]).toBeTruthy();
    expect(onCount).toHaveBeenCalledWith(2);
    expect(screen.getByTestId("site-receipt-checks")).not.toHaveTextContent("€");
    expect(screen.queryByTestId("thumb")).not.toBeInTheDocument();
  });

  test("„Няма го“ is sent with a note; „Част“ needs a smaller quantity", async () => {
    render(<SiteReceiptChecks />);
    fireEvent.click(await screen.findByTestId("no-a:p1"));
    fireEvent.click(screen.getByTestId("check-save"));
    await waitFor(() => expect(calls("/receipts/r1/lines/a/check")).toHaveLength(1));
    expect(calls("/receipts/r1/lines/a/check")[0][1]).toMatchObject({ decision: "not_for_this_project", note: "Няма го" });
    await waitFor(() => expect(screen.queryByTestId("check-save")).not.toBeInTheDocument());
    fireEvent.click(screen.getByTestId("part-b:p1"));
    fireEvent.change(screen.getByTestId("qty-present"), { target: { value: "2" } });
    expect(screen.getByTestId("check-save")).toBeDisabled();
    fireEvent.change(screen.getByTestId("qty-present"), { target: { value: "1" } });
    fireEvent.click(screen.getByTestId("check-save"));
    await waitFor(() => expect(calls("/receipts/r1/lines/b/check")).toHaveLength(1));
    expect(calls("/receipts/r1/lines/b/check")[0][1]).toEqual({ project_id: "p1", decision: "partial", qty_present: 1 });
  });
});

describe("the office's box", () => {
  const receipt = (id, over = {}) => ({ id, supplier_name: `М-${id}`, buyer_user_id: "u1", buyer: { first_name: "Иван", last_name: "Тестов" }, status: "submitted", doc_kind: "goods", paid_with: "own",
    currency: "EUR", totals: { subtotal: 20, vat_amount: 4, total: 24 }, lines: [line("a")], checks: [check("a", "confirmed")], can_approve: true, approve_blockers: [], media_url: "/x.jpg", ...over });

  test("„Одобри всичко“ sends only what may be approved and shows each result", async () => {
    data["/receipts/inbox"] = { items: [receipt("r1"), receipt("r2"),
      receipt("r3", { can_approve: false, approve_blockers: [{ reason: "waiting_technician" }], checks: [check("a", "open")] }),
      receipt("r4", { buyer_user_id: "boss" }), receipt("r5", { paid_with: "card" })] };
    mockApi.post.mockResolvedValue({ data: { approved: 1, results: [{ receipt_id: "r1", ok: true, status: "approved" }, { receipt_id: "r2", ok: false, status_code: 409, detail: { message: "Вече е решен" } }] } });
    render(<ReceiptsInbox />);
    expect(await screen.findByTestId("approve-all")).toHaveTextContent("2 от 5");
    expect(screen.getByTestId("lock-r3")).toHaveTextContent("Чака техника");
    expect(screen.getByTestId("lock-r4")).toHaveTextContent("одобрява го друг човек");
    expect(screen.getByTestId("lock-r5")).toHaveTextContent("Избери сметка");
    expect(screen.getByTestId("approve-r4")).toBeDisabled();
    fireEvent.click(screen.getByTestId("approve-all"));
    expect(await screen.findByTestId("result-r2")).toHaveTextContent("Вече е решен");
    expect(screen.getByTestId("result-r1")).toHaveTextContent("✓");
    expect(calls("/receipts/approve-batch")[0][1]).toEqual({ receipt_ids: ["r1", "r2"] });
  });

  test("Крум's own receipt is not locked by the four eyes", async () => {
    mockUser = { id: "boss", role: "Owner" };
    data["/receipts/inbox"] = { items: [receipt("r4", { buyer_user_id: "boss" })] };
    render(<ReceiptsInbox />);
    expect(await screen.findByTestId("approve-r4")).toBeEnabled();
  });

  test("a card receipt goes with the chosen account, alone", async () => {
    data["/receipts/inbox"] = { items: [receipt("r5", { paid_with: "card" })] };
    render(<ReceiptsInbox />);
    const sel = await screen.findByTestId("account-r5");
    await waitFor(() => expect(within(sel).getByText("Каса")).toBeInTheDocument());
    expect(within(sel).queryByText("Личната")).not.toBeInTheDocument();
    fireEvent.change(sel, { target: { value: "kasa" } });
    fireEvent.click(screen.getByTestId("approve-all"));
    await waitFor(() => expect(calls("/receipts/r5/approve")).toHaveLength(1));
    expect(calls("/receipts/r5/approve")[0][1]).toEqual({ account_id: "kasa" });
    expect(calls("/receipts/approve-batch")).toHaveLength(0);
  });

  test("over the technician's ✗ the office writes why; return needs a reason", async () => {
    data["/receipts/inbox"] = { items: [receipt("r1", { can_approve: false, approve_blockers: [{ reason: "flagged" }], checks: [check("a", "not_for_this_project", { check: { id: "c1", note: "няма го" } })] })] };
    render(<ReceiptsInbox />);
    fireEvent.click(await screen.findByTestId("office-ok-a"));
    expect(screen.getByTestId("office-note-save")).toBeDisabled();
    fireEvent.change(screen.getByTestId("office-note"), { target: { value: "Видях го в буса" } });
    fireEvent.click(screen.getByTestId("office-note-save"));
    await waitFor(() => expect(calls("/receipts/r1/lines/a/office-check")).toHaveLength(1));
    expect(calls("/receipts/r1/lines/a/office-check")[0][1]).toEqual({ dest_type: "project", dest_ref_id: "p1", note: "Видях го в буса" });
    await waitFor(() => expect(screen.getByTestId("return-r1")).toBeEnabled());
    fireEvent.click(screen.getByTestId("return-r1"));
    expect(screen.getByTestId("reason-save")).toBeDisabled();
    fireEvent.click(screen.getByTestId("reason-wrongSum"));
    fireEvent.click(screen.getByTestId("reason-save"));
    await waitFor(() => expect(calls("/receipts/r1/return")).toHaveLength(1));
    expect(calls("/receipts/r1/return")[0][1]).toEqual({ reason: "Грешна сума" });
  });
});

describe("accountable money", () => {
  const report = { name: "Иван Тестов", currency: "EUR", balance: -30, returns_to_company: 0, company_owes: 30, issued: 100, spent_accountable: 100, paid_own: 30, returned: 0, reimbursed: 0,
    by_project: { p1: 130 }, documents: [], settlements: [], pending_handovers: [], can_settle: true };
  beforeEach(() => {
    data["/accountable/accounts"] = { items: [{ account_id: "a1", holder_user_id: "u1", name: "Иван Тестов", company_owes: 30, returns_to_company: 0, pending_handovers: 0, open_receipts: 0 }] };
    data["/accountable/accounts/a1/report"] = report;
    data["/payment-approvals?pending"] = [];
    data["/payment-approvals?approved"] = [];
  });

  test("the person confirms „Получих“", async () => {
    mockUser = { id: "u1", role: "Worker" };
    data["/accountable/my"] = { report: { ...report, pending_handovers: [{ transfer_id: "t1", amount: 200, date: "2026-12-20" }] } };
    render(<MyMoney />);
    expect(await screen.findByTestId("report-balance")).toHaveTextContent("30");
    fireEvent.click(screen.getByTestId("received-t1"));
    await waitFor(() => expect(calls("/accountable/handovers/t1/received")).toHaveLength(1));
    await waitFor(() => expect(screen.getByTestId("received-t1")).toBeEnabled());
  });

  test("„Дай пари“ goes from a company account with a key", async () => {
    render(<AccountableOffice />);
    fireEvent.click(await screen.findByTestId("give-money"));
    await waitFor(() => expect(within(screen.getByTestId("money-person")).getByText("Иван Тестов")).toBeInTheDocument());
    expect(screen.getByTestId("money-save")).toBeDisabled();
    fireEvent.change(screen.getByTestId("money-person"), { target: { value: "u1" } });
    fireEvent.change(screen.getByTestId("money-amount"), { target: { value: "200" } });
    fireEvent.change(screen.getByTestId("money-account"), { target: { value: "kasa" } });
    fireEvent.click(screen.getByTestId("money-save"));
    await waitFor(() => expect(calls("/accountable/issue")).toHaveLength(1));
    expect(calls("/accountable/issue")[0][1]).toEqual({ holder_user_id: "u1", amount: 200, from_account_id: "kasa" });
    expect(calls("/accountable/issue")[0][2].headers["Idempotency-Key"]).toBeTruthy();
    await waitFor(() => expect(screen.queryByTestId("money-issue")).not.toBeInTheDocument());
  });

  test("„Изплати“ above the limit waits for the second person", async () => {
    mockApi.post.mockResolvedValue({ status: 202, data: { approval_required: true, approval: { id: "ap1" } } });
    render(<AccountableOffice />);
    fireEvent.click(await screen.findByTestId("holder-a1"));
    fireEvent.click(await screen.findByTestId("do-reimburse"));
    fireEvent.change(screen.getByTestId("money-amount"), { target: { value: "31" } });
    fireEvent.change(screen.getByTestId("money-account"), { target: { value: "kasa" } });
    expect(screen.getByTestId("money-save")).toBeDisabled();             // more than owed
    fireEvent.change(screen.getByTestId("money-amount"), { target: { value: "30" } });
    fireEvent.click(screen.getByTestId("money-save"));
    await waitFor(() => expect(mockToast.success).toHaveBeenCalledWith("Чака одобрение от втори човек"));
    await screen.findByTestId("do-reimburse");
  });

  test("the approved request is repeated exactly, with its approval; the requester never approves", async () => {
    const ap = (id, status, by) => ({ id, status, requested_by: by, amount: 1500, currency: "EUR", subject: { type: "accountable_reimburse", account_id: "a1", from_account_id: "kasa" } });
    data["/payment-approvals?pending"] = [ap("ap1", "pending", "boss"), ap("ap2", "pending", "other"), { id: "x", status: "pending", subject: { type: "invoice" } }];
    data["/payment-approvals?approved"] = [ap("ap3", "approved", "boss")];
    render(<AccountableOffice />);
    expect(await screen.findByTestId("waits-ap1")).toBeInTheDocument();
    expect(screen.queryByTestId("second-ap1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-x")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("pay-approved-ap3"));
    await waitFor(() => expect(calls("/accountable/accounts/a1/reimburse")).toHaveLength(1));
    expect(calls("/accountable/accounts/a1/reimburse")[0][1]).toEqual({ from_account_id: "kasa", amount: 1500, approval_id: "ap3" });
    await waitFor(() => expect(screen.getByTestId("second-ap2")).toBeEnabled());
    fireEvent.click(screen.getByTestId("second-ap2"));
    await waitFor(() => expect(calls("/payment-approvals/ap2/approve")).toHaveLength(1));
    await waitFor(() => expect(screen.getByTestId("second-ap2")).toBeEnabled());
  });
});

test("„Разходи“ of the worker: one sum, no VAT, unread ones are counted apart", async () => {
  mockUser = { id: "u1", role: "Worker" };
  const now = new Date();
  const day = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-01`;
  data["/receipts/my"] = { items: [
    { id: "r1", status: "submitted", doc_kind: "goods", receipt_date: day, currency: "EUR", paid_with: "own", totals: { total: 24 }, lines: [{}] },
    { id: "r2", status: "approved", doc_kind: "goods", receipt_date: day, currency: "EUR", paid_with: "own", totals: { total: 6.5 }, lines: [{}] },
    { id: "r3", status: "rejected", doc_kind: "goods", receipt_date: day, currency: "EUR", totals: { total: 100 }, lines: [{}] },
    { id: "r4", status: "submitted", unreadable: true, doc_kind: "goods", receipt_date: day, totals: {}, lines: [] },
    { id: "r5", status: "approved", doc_kind: "goods", receipt_date: "2020-01-01", currency: "EUR", totals: { total: 1000 }, lines: [{}] }] };
  render(<MyReceipts />);
  expect(await screen.findByTestId("expenses-total")).toHaveTextContent(/30[.,]50/);
  expect(screen.getByTestId("unread-note")).toHaveTextContent("Още 1");
  expect(screen.getByTestId("my-receipts")).not.toHaveTextContent("ДДС");
  fireEvent.click(screen.getByTestId("period-all"));
  expect(screen.getByTestId("receipt-r5")).toBeInTheDocument();
});

test("the notice of a refused receipt opens that receipt with the reason (RC90 fix-14)", async () => {
  mockUser = { id: "u1", role: "Worker" };
  const r = { id: "r9", status: "rejected", doc_kind: "goods", receipt_date: "2020-01-01", currency: "EUR", rejection_reason: "личен разход", totals: { total: 10 }, lines: [] };
  data["/receipts/my"] = { items: [r] };
  data["/receipts/r9"] = r;
  render(<MyReceipts openId="r9" />);
  expect(await screen.findByText(/личен разход/)).toBeInTheDocument();
});
