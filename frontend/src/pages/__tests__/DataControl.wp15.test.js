/**
 * RC90 WP-15 screens: „Качество на данните“ (ignore needs a reason), merge of duplicates (review
 * → reason → confirm), the project history in the server's order, „Одит“, client and sales.
 */
import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({ __esModule: true, useNavigate: () => mockNavigate,
  useParams: () => ({ clientId: "cl-1" }), useLocation: () => ({ search: "" }) }), { virtual: true });
jest.mock("react-i18next", () => {
  const bg = require("@/i18n/parts/wp-15.bg.json");
  const t = (k) => k.split(".").reduce((o, p) => (o && typeof o === "object" ? o[p] : undefined), bg) || k;
  return { __esModule: true, useTranslation: () => ({ t }) };
});
const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockDelete = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true,
  default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a), put: (...a) => mockPut(...a),
    delete: (...a) => mockDelete(...a) } }));
jest.mock("sonner", () => ({ __esModule: true, toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/components/sales/SalesHistoryTable", () => ({ __esModule: true, default: () => null }));

/* eslint-disable import/first */
import DataQualityPage, { dialogBody, dialogMissing } from "@/pages/DataQualityPage";
import AuditEventsPage from "@/pages/AuditEventsPage";
import SalesPage from "@/pages/SalesPage";
import ClientDetailPage from "@/pages/ClientDetailPage";
import CounterpartyMergeDialog from "@/components/CounterpartyMergeDialog";
import PartyDeleteDialog from "@/components/PartyDeleteDialog";
import ProjectTimeline from "@/components/ProjectTimeline";
import { actionLabel, diffRows } from "@/lib/dataControl";
import bg from "@/i18n/parts/wp-15.bg.json";
import en from "@/i18n/parts/wp-15.en.json";
/* eslint-enable import/first */

let answers;
beforeEach(() => {
  mockNavigate.mockReset();
  mockPost.mockReset().mockResolvedValue({ data: {} });
  answers = {};
  mockGet.mockReset().mockImplementation((url) => {
    const hit = Object.keys(answers).find((k) => url.startsWith(k));
    return hit ? Promise.resolve({ data: answers[hit] }) : Promise.reject(new Error(url));
  });
});

const issue = (over = {}) => ({ id: "dq-downtime-1", type: "DOWNTIME_UNCLASSIFIED", title: "Престой",
  description: "2026-12-01 · 3 ч.", severity: "problem", status: "new", link: "/labor-quantities",
  assigned_to: null, due_at: "2026-12-04", overdue: true, ...over });
const listing = (issues, over = {}) => ({ issues, can_manage: true,
  counts: { open: issues.length, overdue: 1, unassigned: 1, ignored: 0, by_type: {} },
  rules: { DOWNTIME_UNCLASSIFIED: { title: "Престой" } }, ...over });

test("both languages have the same keys", () => {
  const keys = (o, p = "") => Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? keys(v, `${p}${k}.`) : [p + k]));
  expect(keys(en)).toEqual(keys(bg));
});

describe("„Качество на данните“", () => {
  test("ignore cannot be sent without a reason; with one it goes with an Idempotency-Key", async () => {
    answers["/dq/issues"] = listing([issue()]);
    answers["/dq/assignees"] = { items: [{ id: "u1", name: "Човек Тест" }] };
    render(<DataQualityPage />);
    fireEvent.click(await screen.findByTestId("dq-ignore"));
    const send = screen.getByTestId("dq-send");
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByTestId("dq-reason"), { target: { value: "   " } });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByTestId("dq-reason"), { target: { value: "платен по договорка" } });
    fireEvent.click(send);
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
    const [url, body, opts] = mockPost.mock.calls[0];
    expect(url).toBe("/dq/issues/dq-downtime-1/ignore");
    expect(body).toEqual({ reason: "платен по договорка", until: null });
    expect(opts.headers["Idempotency-Key"]).toBeTruthy();
    await waitFor(() => expect(screen.queryByTestId("dq-dialog-ignore")).not.toBeInTheDocument());
  });

  test("the person who only has it assigned may resolve, not assign or ignore", async () => {
    answers["/dq/issues"] = listing([issue({ status: "in_progress" })], { can_manage: false });
    render(<DataQualityPage />);
    expect(await screen.findByTestId("dq-resolve")).toBeInTheDocument();
    expect(screen.queryByTestId("dq-assign")).not.toBeInTheDocument();
    expect(screen.queryByTestId("dq-ignore")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("dq-open"));
    expect(mockNavigate).toHaveBeenCalledWith("/labor-quantities");
  });

  test("what each action needs and sends", () => {
    expect(dialogMissing("assign", { assigned_to: "" })).toEqual(["assigned_to"]);
    expect(dialogMissing("reopen", { reason: " " })).toEqual(["reason"]);
    expect(dialogMissing("resolve", {})).toEqual([]);
    expect(dialogBody("assign", { assigned_to: "u1", due_at: "", status: "", note: " " }))
      .toEqual({ assigned_to: "u1", due_at: null, status: "in_progress", note: null });
  });
});

test("merge: review of both records, then a reason and a confirmation; the server's block stops it", async () => {
  answers["/counterparties/duplicates"] = { same_name: [], same_eik: [{ key: "999888776", members: [
    { id: "a", name: "Фирма А", eik: "999888776" }, { id: "b", name: "Фирма Б", eik: "999888776" }] }] };
  const preview = { source: { name: "Фирма Б", eik: "999888776" }, target: { name: "Фирма А", eik: "999888776" },
    same_eik: true, conflicts: [{ field: "name", source: "Фирма Б", target: "Фирма А" }], only_in_source: [],
    references: { source: { "invoices.supplier_counterparty_id": 2 }, target: {} }, blocking: [], executable: true,
    preview_token: "tok" };
  answers["/counterparties/merge-preview?source_id=b&target_id=a"] = preview;
  answers["/counterparties/merge-preview?source_id=a&target_id=b"] = { ...preview, executable: false,
    blocking: [{ code: "MERGE_OWNER_ONLY", message: "само Собственикът" }] };
  const onChanged = jest.fn();
  render(<CounterpartyMergeDialog onClose={() => {}} onChanged={onChanged} />);
  fireEvent.click(await screen.findByTestId("dup-review-b"));
  expect(await screen.findByTestId("merge-target")).toHaveTextContent("Фирма А");
  const send = screen.getByTestId("merge-send");
  fireEvent.click(screen.getByTestId("merge-confirm"));
  expect(send).toBeDisabled();                                       // no reason yet
  fireEvent.change(screen.getByTestId("merge-reason"), { target: { value: "дубликат" } });
  fireEvent.click(send);
  await waitFor(() => expect(onChanged).toHaveBeenCalled());
  expect(mockPost.mock.calls[0].slice(0, 2)).toEqual(["/counterparties/merge",
    { source_id: "b", target_id: "a", preview_token: "tok", confirm: true, reason: "дубликат" }]);

  fireEvent.click(await screen.findByTestId("dup-review-b"));
  fireEvent.click(await screen.findByTestId("merge-swap"));
  expect(await screen.findByTestId("merge-blocking")).toHaveTextContent("само Собственикът");
  expect(screen.getByTestId("merge-send")).toBeDisabled();
});

test("merge history shows both records and separates only with a reason", async () => {
  answers["/counterparties/a/merge-history"] = { items: [{ id: "e1", kind: "merge", source_id: "b", target_id: "a",
    occurred_at: "2026-12-20T10:00:00+00:00", reason: "дубликат", source_before: { name: "Фирма Б" }, target_before: { name: "Фирма А" } }] };
  render(<CounterpartyMergeDialog history={{ id: "a", name: "Фирма А" }} onClose={() => {}} onChanged={() => {}} />);
  const undo = await screen.findByTestId("unmerge-b");
  expect(screen.getByTestId("merge-history")).toHaveTextContent(/Фирма Б.*→.*Фирма А/);
  expect(undo).toBeDisabled();
  fireEvent.change(screen.getByTestId("unmerge-reason"), { target: { value: "различни" } });
  fireEvent.click(undo);
  await waitFor(() => expect(mockPost).toHaveBeenCalled());
  expect(mockPost.mock.calls[0].slice(0, 2)).toEqual(["/counterparties/b/unmerge", { reason: "различни" }]);
});

test("project history: act, delivery and payment in date order; without money no finance filter", async () => {
  const ev = (id, kind, category, date, extra = {}) => ({ id, kind, category, date, at: date, params: {}, ...extra });
  answers["/projects/p1/timeline"] = { finance: true, categories: ["general", "client", "materials", "finance", "pause"], events: [
    ev("1", "act.accepted", "client", "2026-12-08", { params: { no: "ACT-0001" }, amount: { value: 480, currency: "EUR" } }),
    ev("2", "delivery.accepted", "materials", "2026-12-10", { params: { items: [{ name: "Гипс", qty: 5, unit: "бр" }] } }),
    ev("3", "payment.in", "finance", "2026-12-12", { params: { no: "1" }, link: "/finance/invoices/1" })] };
  answers["/audit/events?project_id=p1"] = { items: [], next_before: null };
  const { unmount } = render(<ProjectTimeline projectId="p1" />);
  const kinds = () => screen.getAllByTestId("timeline-event").map((n) => n.dataset.kind);
  await screen.findAllByTestId("timeline-event");
  expect(kinds()).toEqual(["act.accepted", "delivery.accepted", "payment.in"]);
  expect(screen.getByTestId("project-timeline")).toHaveTextContent("Приет акт");
  expect(screen.getByTestId("project-timeline")).toHaveTextContent("Гипс 5 бр");
  fireEvent.click(screen.getByTestId("timeline-order"));
  expect(kinds()[0]).toBe("payment.in");
  fireEvent.change(screen.getByTestId("timeline-category"), { target: { value: "materials" } });
  expect(kinds()).toEqual(["delivery.accepted"]);
  fireEvent.click(screen.getByTestId("timeline-view-changes"));
  await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/audit/events?project_id=p1"));
  unmount();

  answers["/projects/p1/timeline"] = { finance: false, categories: ["client", "finance"], events: [] };
  render(<ProjectTimeline projectId="p1" />);
  await screen.findByText("Още няма събития");
  expect(within(screen.getByTestId("timeline-category")).queryByText("Финанси")).not.toBeInTheDocument();
});

test("audit: readable action, before → after, next page by the server's cursor", async () => {
  answers["/audit/events?before=7"] = { items: [{ sequence: 6, action: "x", actor_type: "system" }], next_before: null };
  answers["/audit/events?"] = { next_before: 7, items: [{ sequence: 7, event_id: "e7", occurred_at: "2026-12-20T10:00:00+00:00",
    action: "counterparty.merged", result: "success", actor_name: "Човек Тест", reason: "дубликат",
    diff: { active: { before: true, after: false } } }] };
  render(<AuditEventsPage />);
  const row = await screen.findByTestId("audit-event-7");
  expect(row).toHaveTextContent("Контрагенти · сливане");
  expect(row).toHaveTextContent("active: true → false");
  fireEvent.click(screen.getByTestId("audit-more"));
  expect(await screen.findByTestId("audit-event-6")).toBeInTheDocument();
  expect(screen.getByTestId("audit-event-7")).toBeInTheDocument();
});

test("diff and action helpers", () => {
  const t = (k) => k;
  expect(actionLabel(t, "a.b.c")).toBe("a · b · c");
  expect(diffRows(null)).toEqual([]);
  expect(diffRows({ before: { a: 1, b: 2 }, after: { a: 1, b: 3 } })).toEqual([{ field: "b", before: "2", after: "3" }]);
  expect(diffRows({ before: null, after: "x" })).toEqual([{ field: "", before: "—", after: "x" }]);
  expect(diffRows({ qty: 3 })).toEqual([{ field: "qty", value: "3" }]);
});

test("sales by client open the client; projects without a client are shown and not a link", async () => {
  const row = (client_id, client_name) => ({ client_id, client_name, offers_sent_net: 0, offers_accepted_net: 1000,
    acts_net: 400, invoiced_gross: 480, received_gross: 200, due_gross: 280 });
  answers["/sales/overview"] = { clients: [row("cl-1", "Клиент Тестов"), row(null, null)], totals: row(null, null) };
  render(<SalesPage />);
  fireEvent.click(await screen.findByTestId("sales-row-none"));
  expect(mockNavigate).not.toHaveBeenCalled();
  expect(screen.getByTestId("sales-row-none")).toHaveTextContent("Обекти без клиент");
  fireEvent.click(screen.getByTestId("sales-row-cl-1"));
  expect(mockNavigate).toHaveBeenCalledWith("/clients/cl-1");
});

test("client profile opens for a role that gets no sums (no totals, no amounts)", async () => {
  answers["/clients/cl-1/summary"] = { client: { id: "cl-1", first_name: "Клиент", last_name: "Тестов" },
    projects: [{ id: "p1", name: "Обект", status: "Active" }], invoices: [], offers: [{ id: "o1", offer_no: "OFF-1", status: "Accepted" }],
    acts: [], counterparties: [] };
  render(<ClientDetailPage />);
  expect(await screen.findByTestId("client-name")).toHaveTextContent("Клиент Тестов");
  expect(screen.getByTestId("client-tab-offers")).toHaveTextContent("Оферти (1)");
  expect(screen.getByTestId("client-tab-history")).toBeInTheDocument();
  expect(screen.queryByText("clientDetail.totalRevenue")).not.toBeInTheDocument();
});

describe("delete of a counterparty / a client (fix-15b)", () => {
  const dialog = (props) => render(<PartyDeleteDialog open onOpenChange={props.close} onDone={props.done}
    url="/counterparties/cp-1" title="Изтриване" description="Сигурни ли сте?" deletedText="Изтрит" />);
  const refusal = (over = {}) => ({ response: { status: 409, data: { detail: {
    error_code: "PARTY_HAS_HISTORY", message: "има история: фактури – 2", can_archive: true,
    archive_field: "active", ...over } } } });
  let close; let done;
  beforeEach(() => {
    close = jest.fn(); done = jest.fn();
    mockDelete.mockReset().mockResolvedValue({ data: { ok: true } });
    mockPut.mockReset().mockResolvedValue({ data: {} });
  });

  test("without history it is deleted", async () => {
    dialog({ close, done });
    fireEvent.click(screen.getByTestId("party-delete"));
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(mockDelete).toHaveBeenCalledWith("/counterparties/cp-1");
    expect(close).toHaveBeenCalledWith(false);
    expect(mockPut).not.toHaveBeenCalled();
  });

  test("with history the reason is shown and the archive is offered", async () => {
    mockDelete.mockRejectedValue(refusal());
    dialog({ close, done });
    fireEvent.click(screen.getByTestId("party-delete"));
    fireEvent.click(await screen.findByTestId("party-archive"));
    expect(screen.getByTestId("party-delete-text")).toHaveTextContent("фактури – 2");
    expect(screen.queryByTestId("party-delete")).toBeNull();
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(mockPut).toHaveBeenCalledWith("/counterparties/cp-1", { active: false });
  });

  test("an archived record offers nothing more", async () => {
    mockDelete.mockRejectedValue(refusal({ can_archive: false }));
    dialog({ close, done });
    fireEvent.click(screen.getByTestId("party-delete"));
    await waitFor(() => expect(screen.getByTestId("party-delete-text")).toHaveTextContent("фактури – 2"));
    expect(screen.queryByTestId("party-archive")).toBeNull();
    expect(done).not.toHaveBeenCalled();
  });
});
