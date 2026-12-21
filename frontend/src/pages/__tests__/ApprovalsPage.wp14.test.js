/**
 * RC90 WP-14 — „Одобрения“ (FLOW-034): the screen shows what the server gives and calls the
 * record's OWN route. A refusal needs a reason, two clicks are one request, an approved payment
 * is not „paid“ until it is executed, and nothing is offered that the server would refuse.
 * Also: the limit (Р118), the menu badge, „Invalid Date“, the reason of an intake refusal.
 */
import React from "react";
import { act, render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import bg from "@/i18n/parts/wp-14.bg.json";
import en from "@/i18n/parts/wp-14.en.json";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: {
  get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a), delete: (...a) => mockDelete(...a) } }));
let mockQuery = "";
jest.mock("react-router-dom", () => {
  const { useState } = jest.requireActual("react");
  return { Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
    useSearchParams: () => { const [q, set] = useState(new URLSearchParams(mockQuery)); return [q, (next) => set(new URLSearchParams(next))]; } };
}, { virtual: true });
let mockUser = { id: "o", role: "Owner" };
const mockOrg = { name: "Фирма Тест" };
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser, org: mockOrg, refreshOrg: jest.fn() }) }));
jest.mock("react-i18next", () => {
  // the real Bulgarian texts of this package; other keys come back as they are
  const texts = jest.requireActual("@/i18n/parts/wp-14.bg.json");
  const t = (k, o) => {
    const hit = k.split(".").reduce((x, p) => (x && typeof x === "object" ? x[p] : undefined), texts);
    const s = typeof hit === "string" ? hit : (o && o.defaultValue !== undefined ? o.defaultValue : k);
    return s.replace(/\{\{(\w+)\}\}/g, (_, p) => (o && o[p] !== undefined ? o[p] : ""));
  };
  return { useTranslation: () => ({ t, i18n: { language: "bg" } }) };
});
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));

/* eslint-disable import/first */
import { toast } from "sonner";
import ApprovalsPage from "@/pages/ApprovalsPage";
import ApprovalsNavIcon from "@/components/approvals/ApprovalsNavIcon";
import PaymentLimitSettings, { parseLimit } from "@/components/approvals/PaymentLimitSettings";
import CompanySettingsPage, { subscriptionEnd } from "@/pages/CompanySettingsPage";
import AssetsIntakeReviewPage from "@/pages/AssetsIntakeReviewPage";
import { APPROVAL_ROLES, announceChange } from "@/lib/approvals";
/* eslint-enable import/first */

const call = (path, extra = {}) => ({ method: "POST", path, body: {}, ...extra });
const row = (kind, id, extra = {}) => ({
  key: `${kind}:${id}`, kind, source_id: id, title: `Запис ${id}`, requested_by_name: "А Тестов", requested_at: "2026-12-18T10:00:00Z",
  details: {}, can_approve: true, can_reject: true, approve_in_source: false, withdraw: false, blocked: null, link: `/x/${id}`,
  approve: call(`/${kind}/${id}/approve`), reject: call(`/${kind}/${id}/reject`), execute: null, ...extra });
const PAY = row("payment", "p1", { action: "finance.payment.create", amount: 1500, currency: "EUR",
  approve: call("/payment-approvals/p1/approve"), reject: call("/payment-approvals/p1/reject"), link: "/finance/payments" });
const answer = (items, extra = {}) => ({ data: { items, counts: { mine: items.length, all: items.length, approved: 0 },
  kinds: items.reduce((o, i) => ({ ...o, [i.kind]: (o[i.kind] || 0) + 1 }), {}), shows_money: true, truncated: false, ...extra } });
const refusedBy = (message, status = 409) => Promise.reject({ response: { status, data: { detail: { error_code: "X", message } } } });

beforeEach(() => {
  [mockGet, mockPost, mockPut, mockDelete].forEach((m) => m.mockReset());
  Object.values(toast).forEach((f) => f.mockReset());
  mockGet.mockResolvedValue(answer([PAY]));
  mockPost.mockResolvedValue({ data: {} });
  mockPut.mockResolvedValue({ data: {} });
  mockDelete.mockResolvedValue({ data: {} });
  mockUser = { id: "o", role: "Owner" };
  mockQuery = "";
});

test("approves through the record's own route, once for a double click", async () => {
  let done;
  mockPost.mockReturnValue(new Promise((res) => { done = res; }));
  render(<ApprovalsPage />);
  const card = await screen.findByTestId("approval-payment:p1");
  expect(card).toHaveTextContent("Плащане над лимита · общо плащане");
  expect(screen.getByTestId("amount")).toHaveTextContent(/1[\s .,]?500/);
  const button = screen.getByTestId("approve");
  fireEvent.click(button);
  fireEvent.click(button);
  await act(async () => { done({ data: {} }); });
  expect(mockPost).toHaveBeenCalledTimes(1);
  const [path, body, cfg] = mockPost.mock.calls[0];
  expect([path, body]).toEqual(["/payment-approvals/p1/approve", {}]);
  expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
  // „Одобрено ≠ Изпълнено“: the text does not say it is paid
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(bg.wp14.approvedPayment));
  expect(mockGet.mock.calls.filter(([u]) => u === "/approvals")).toHaveLength(2);
});

test("a refusal is not sent without a reason", async () => {
  render(<ApprovalsPage />);
  fireEvent.click(await screen.findByTestId("reject"));
  expect(screen.getByTestId("reason-send")).toBeDisabled();
  fireEvent.change(screen.getByTestId("reason-text"), { target: { value: "   " } });
  fireEvent.submit(screen.getByTestId("reason-box"));
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("reason-text"), { target: { value: " няма основание " } });
  fireEvent.click(screen.getByTestId("reason-send"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/payment-approvals/p1/reject", { reason: "няма основание" }, expect.anything()));
});

test("a late report asks for a reason also when it is confirmed, and keeps the route's own body", async () => {
  mockGet.mockResolvedValue(answer([row("late_report", "l1", { approve: { ...call("/labor/lines/l1/confirm-late", { body: { request_id: "r" } }), reason_required: true } })]));
  render(<ApprovalsPage />);
  fireEvent.click(await screen.findByTestId("approve"));
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("reason-text"), { target: { value: "проверих" } });
  fireEvent.click(screen.getByTestId("reason-send"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/labor/lines/l1/confirm-late", { request_id: "r", reason: "проверих" }, expect.anything()));
});

test("my own request has no approve button, only a withdrawal, and says why", async () => {
  mockGet.mockResolvedValue(answer([{ ...PAY, can_approve: false, withdraw: true, blocked: { code: "SAME_PERSON", message: "x" } }]));
  render(<ApprovalsPage />);
  expect(await screen.findByTestId("blocked")).toHaveTextContent(bg.wp14.blocked.SAME_PERSON);
  expect(screen.queryByTestId("approve")).toBeNull();
  expect(screen.getByTestId("reject")).toHaveTextContent("Оттегли");
});

test("a request is decided in its own screen; every record has a link", async () => {
  mockGet.mockResolvedValue(answer([row("material_request", "m1", { can_approve: false, approve_in_source: true, approve: null,
    link: "/requests?tab=wait&id=m1", details: { items: [{ name: "Лепило", qty: 10, unit: "торба" }], lines: 3 } })]));
  render(<ApprovalsPage />);
  const open = await screen.findByTestId("open");
  expect(open).toHaveAttribute("href", "/requests?tab=wait&id=m1");
  expect(open).toHaveTextContent(bg.wp14.openToApprove);
  expect(screen.queryByTestId("approve")).toBeNull();
  expect(screen.getByTestId("facts")).toHaveTextContent("Лепило 10 торба … (3)");
});

test("the approved request is executed exactly as saved, with the key of the approval", async () => {
  const execute = call("/advances", { body: { user_id: "w", amount: 2000, approval_id: "a1" }, idempotency_key: "advance-approved-a1" });
  mockGet.mockResolvedValue(answer([{ ...PAY, can_approve: false, can_reject: false, status: "approved", execute }]));
  render(<ApprovalsPage />);
  fireEvent.click(await screen.findByTestId("tab-approved"));
  await waitFor(() => expect(mockGet).toHaveBeenLastCalledWith("/approvals", { params: { tab: "approved" } }));
  const pay = await screen.findByTestId("execute");
  fireEvent.click(pay); fireEvent.click(pay);
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(bg.wp14.executed));
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(mockPost).toHaveBeenCalledWith("/advances", execute.body, { headers: { "Idempotency-Key": "advance-approved-a1" } });
});

test("a reversal is a DELETE with its body; a new 202 is not shown as done", async () => {
  mockDelete.mockResolvedValue({ data: { approval_required: true } });
  mockGet.mockResolvedValue(answer([{ ...PAY, kind: "reversal", can_approve: false, can_reject: false,
    execute: { method: "DELETE", path: "/finance/payments/f1", body: { reason: "r", approval_id: "a" }, idempotency_key: "approved-a" } }]));
  render(<ApprovalsPage />);
  fireEvent.click(await screen.findByTestId("execute"));
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(bg.wp14.waitsAgain));
  expect(mockDelete).toHaveBeenCalledWith("/finance/payments/f1", { headers: { "Idempotency-Key": "approved-a" }, data: { reason: "r", approval_id: "a" } });
  expect(toast.success).not.toHaveBeenCalled();
});

test("the server's refusal is shown and the list is read again", async () => {
  mockPost.mockImplementation(() => refusedBy("Одобрява друг човек"));
  render(<ApprovalsPage />);
  fireEvent.click(await screen.findByTestId("approve"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Одобрява друг човек"));
  expect(toast.success).not.toHaveBeenCalled();
  expect(mockGet.mock.calls.length).toBe(2);
});

test("filter by kind, a clear empty state, and no money tab or amount without the right", async () => {
  mockGet.mockResolvedValue(answer([row("report", "r1"), row("quantity", "q1")], { shows_money: false }));
  render(<ApprovalsPage />);
  await screen.findByTestId("approval-report:r1");
  expect(screen.queryByTestId("tab-approved")).toBeNull();
  expect(screen.queryByTestId("amount")).toBeNull();
  mockGet.mockResolvedValue(answer([], { counts: { mine: 0, all: 4, approved: 0 } }));
  fireEvent.change(screen.getByTestId("kind-filter"), { target: { value: "report" } });
  expect(await screen.findByTestId("approvals-empty")).toHaveTextContent("Нищо не чака вас");
  expect(screen.getByTestId("approvals-empty")).toHaveTextContent("За други хора чакат 4");
  expect(mockGet).toHaveBeenLastCalledWith("/approvals", { params: { tab: "mine", kind: "report" } });
});

test("a list that cannot be read is an error, not an empty inbox", async () => {
  mockGet.mockImplementation(() => refusedBy("Нямате достъп", 403));
  render(<ApprovalsPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Нямате достъп");
  expect(screen.queryByTestId("approvals-empty")).toBeNull();
});

test("the menu badge: how many wait for me, then how many are approved; silent when unread", async () => {
  mockGet.mockResolvedValueOnce({ data: { count: 3, approved: 1 } });
  render(<ApprovalsNavIcon />);
  expect(await screen.findByTestId("approvals-badge")).toHaveTextContent("3");
  mockGet.mockResolvedValueOnce({ data: { count: 0, approved: 2 } });
  await act(async () => { announceChange(); });
  expect(screen.getByTestId("approvals-badge")).toHaveAttribute("title", "Одобрени, чакат изпълнение: 2");
  mockGet.mockImplementationOnce(() => refusedBy("не", 403));
  await act(async () => { announceChange(); });
  expect(screen.queryByTestId("approvals-badge")).toBeNull();
  expect(APPROVAL_ROLES).toEqual(["Owner", "Admin", "Accountant", "SiteManager"]);
});

const limitApi = (limit) => mockGet.mockImplementation((url) => Promise.resolve({ data: url === "/audit/events"
  ? { items: [{ event_id: "e1", occurred_at: "2026-12-20T10:00:00Z", actor_name: "Б Тестов", reason: "таван", diff: { before: { limit: null }, after: { limit: 1000 } } }] }
  : { limit, enabled: limit !== null } }));

test("the limit: changed only with a reason, switched off with a warning, with its history", async () => {
  limitApi(1000);
  render(<PaymentLimitSettings canEdit />);
  expect(await screen.findByTestId("limit-history")).toHaveTextContent("„таван“");
  expect(screen.getByTestId("limit-save")).toBeDisabled();
  fireEvent.change(screen.getByTestId("limit-amount"), { target: { value: "1 500,50" } });
  expect(screen.getByTestId("limit-save")).toBeDisabled();
  fireEvent.change(screen.getByTestId("limit-reason"), { target: { value: "нов таван" } });
  fireEvent.click(screen.getByTestId("limit-save"));
  await waitFor(() => expect(mockPut).toHaveBeenCalledWith("/settings/payment-approval-limit", { limit: 1500.5, reason: "нов таван" },
    { headers: { "Idempotency-Key": expect.any(String) } }));
  fireEvent.click(await screen.findByTestId("limit-toggle"));
  expect(screen.getByTestId("limit-off-warning")).toBeInTheDocument();
  expect([parseLimit("0"), parseLimit("-5"), parseLimit("abc"), parseLimit(""), parseLimit("1000")]).toEqual([null, null, null, null, 1000]);
});

test("the Accountant reads the limit but cannot change it; a SiteManager does not ask for it", async () => {
  limitApi(1000);
  mockUser = { id: "a", role: "Accountant" };
  const { unmount } = render(<CompanySettingsPage />);
  expect(await screen.findByTestId("limit-readonly")).toBeInTheDocument();
  expect(screen.queryByTestId("limit-save")).toBeNull();
  unmount();
  mockGet.mockClear();
  mockUser = { id: "s", role: "SiteManager" };
  render(<CompanySettingsPage />);
  await screen.findByTestId("company-settings-page");
  expect(mockGet.mock.calls.map(([u]) => u)).not.toContain("/settings/payment-approval-limit");
  expect(screen.queryByTestId("payment-limit-section")).toBeNull();
});

test("the subscription never shows Invalid Date", async () => {
  expect(subscriptionEnd({ status: "active" })).toBeNull();
  expect(subscriptionEnd({ status: "active", current_period_end: "не е дата" })).toBeNull();
  expect(subscriptionEnd({ status: "active", current_period_end: "2027-01-31T00:00:00Z", trial_ends_at: null })).toMatch(/2027/);
  expect(subscriptionEnd({ status: "trialing", trial_ends_at: "2026-12-30T00:00:00Z", current_period_end: "2027-05-01T00:00:00Z" })).toMatch(/2026/);
  mockGet.mockImplementation((url) => Promise.resolve({ data: url === "/subscription" ? { status: "active", plan_id: "pro", plan_name: "Professional" } : {} }));
  render(<CompanySettingsPage />);
  const box = await screen.findByTestId("subscription-info");
  expect(box).toHaveTextContent("няма срок");
  expect(box).toHaveTextContent("Professional");
  expect(document.body).not.toHaveTextContent("Invalid Date");
});

test("an asset intake is refused only with a reason", async () => {
  mockGet.mockResolvedValue({ data: { items: [{ id: "i1", suggestion: { name: "Къртач" }, submitted_by_name: "Т" }] } });
  render(<AssetsIntakeReviewPage />);
  fireEvent.click(await screen.findByTestId("intake-reject-i1"));
  expect(screen.getByTestId("intake-reason-send")).toBeDisabled();
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("intake-reason"), { target: { value: "вече е в склада" } });
  fireEvent.click(screen.getByTestId("intake-reason-send"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/assets/intake/i1/reject", { reason: "вече е в склада" }));
});

const past = (id, extra = {}) => row("material_request", id, { can_approve: false, can_reject: false, approve: null, reject: null,
  outcome: "rejected", decided_by_name: "Б Решаващ", decided_at: "2026-12-19T09:30:00Z", decision_reason: "има в склада", ...extra });
const history = (items, extra = {}) => answer(items, { counts: { mine: 0, all: 0, approved: 0 }, waiting: [], page: 1, has_more: false,
  all_kinds: ["payment", "material_request"], ...extra });

test("„Моите заявки“: what still waits, then the answer — who, when and why", async () => {
  render(<ApprovalsPage />);
  await screen.findByTestId("approval-payment:p1");
  mockGet.mockResolvedValue(history([past("m1"), past("m2", { decision_reason: null }), { ...PAY, key: "payment:p2", can_approve: false, can_reject: false,
    outcome: "approved", execution: "waiting", decided_by_name: "Б Решаващ", decided_at: "2026-12-19T09:30:00Z" }],
  { waiting: [{ ...PAY, can_approve: false, withdraw: true }] }));
  fireEvent.click(screen.getByTestId("tab-requests"));
  const refused = await screen.findByTestId("approval-material_request:m1");
  expect(refused).toHaveTextContent("Отказано");
  expect(refused).toHaveTextContent(/Б Решаващ, .*2026/);
  expect(refused).toHaveTextContent("Причина: има в склада");
  expect(screen.getByTestId("approval-material_request:m2")).toHaveTextContent(bg.wp14.noReason);
  // „Одобрено ≠ Изпълнено“ stays visible here too
  expect(screen.getByTestId("approval-payment:p2")).toHaveTextContent("Одобрено" + "още не е изпълнено");
  expect(screen.getByTestId("waiting-list")).toHaveTextContent("Още чакат (1)");
  expect(screen.getAllByTestId("reject")).toHaveLength(1);
  expect(screen.getByTestId("reject")).toHaveTextContent("Оттегли");
  const [, { params }] = mockGet.mock.calls.at(-1);
  expect(params).toEqual({ tab: "requests", date_from: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/) });
});

test("„Решени“: by kind, period and page; a new filter starts from the first page", async () => {
  mockQuery = "tab=decided";
  mockGet.mockResolvedValue(history([past("m1")], { has_more: true }));
  render(<ApprovalsPage />);
  await screen.findByTestId("approval-material_request:m1");
  const last = () => mockGet.mock.calls.at(-1)[1].params;
  expect(screen.getByTestId("page-prev")).toBeDisabled();
  fireEvent.click(screen.getByTestId("page-next"));
  await waitFor(() => expect(last()).toMatchObject({ tab: "decided", page: 2 }));
  await screen.findByTestId("approval-material_request:m1");
  fireEvent.change(screen.getByTestId("history-kind"), { target: { value: "payment" } });
  await waitFor(() => expect(last()).toMatchObject({ kind: "payment" }));
  expect(last().page).toBeUndefined();
  fireEvent.change(screen.getByTestId("history-from"), { target: { value: "2026-11-01" } });
  fireEvent.change(screen.getByTestId("history-to"), { target: { value: "2026-11-30" } });
  await waitFor(() => expect(last()).toEqual({ tab: "decided", kind: "payment", date_from: "2026-11-01", date_to: "2026-11-30" }));
  mockGet.mockResolvedValue(history([]));
  fireEvent.change(screen.getByTestId("history-from"), { target: { value: "" } });
  expect(await screen.findByText(bg.wp14.empty.decided)).toBeInTheDocument();
  expect(screen.queryByTestId("pager")).toBeNull();
});

test("the address of a notice opens that one record, without the period", async () => {
  mockQuery = "tab=requests&record=material_request:m1";
  mockGet.mockResolvedValue(history([past("m1")]));
  render(<ApprovalsPage />);
  expect(await screen.findByTestId("decision-reason")).toHaveTextContent("има в склада");
  expect(mockGet).toHaveBeenLastCalledWith("/approvals", { params: { tab: "requests", record: "material_request:m1" } });
  expect(screen.queryByTestId("history-filters")).toBeNull();
  fireEvent.click(screen.getByTestId("show-all"));
  await waitFor(() => expect(mockGet.mock.calls.at(-1)[1].params.record).toBeUndefined());
  expect(await screen.findByTestId("history-filters")).toBeInTheDocument();
});

test("a record that is not mine is not an empty period; an unknown tab is „Чака мен“", async () => {
  mockQuery = "tab=requests&record=report:x";
  mockGet.mockResolvedValue(history([]));
  const { unmount } = render(<ApprovalsPage />);
  expect(await screen.findByTestId("approvals-empty")).toHaveTextContent(bg.wp14.empty.record);
  unmount();
  mockQuery = "tab=nope&record=report:x";
  render(<ApprovalsPage />);
  await waitFor(() => expect(mockGet).toHaveBeenLastCalledWith("/approvals", { params: { tab: "mine" } }));
});

test("the two languages have the same keys", () => {
  const keys = (o, p = "") => Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? keys(v, `${p}${k}.`) : [`${p}${k}`])).sort();
  expect(keys(bg)).toEqual(keys(en));
});
