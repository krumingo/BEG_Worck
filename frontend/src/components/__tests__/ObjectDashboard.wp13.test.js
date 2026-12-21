/**
 * RC90 WP-13 — the object dashboard (Р106), „обекти на минус“, the reconciliation (Р105), the
 * attention cards (FLOW-015) and „Статистика“ (Р182): the screen shows the server's numbers,
 * every number opens its records, a missing answer is never shown as 0.
 */
import React from "react";
import fs from "fs";
import path from "path";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";

jest.mock("react-router-dom", () => ({ __esModule: true,
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
const LABELS = JSON.parse(fs.readFileSync(path.join(__dirname, "../../i18n/parts/wp-13.bg.json"), "utf8"));
const mockMissing = [];
const mockT = (key, vars) => {
  const v = key.split(".").reduce((o, k) => (o || {})[k], LABELS);
  if (typeof v !== "string") { mockMissing.push(key); return key; }
  return v.replace(/{{(\w+)}}/g, (_, n) => String((vars || {})[n]));
};
jest.mock("react-i18next", () => ({ __esModule: true, useTranslation: () => ({ t: mockT }) }));
const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) } }));

/* eslint-disable import/first */
import ObjectDashboard, { ObjectDashboardView, laborParts } from "@/components/ObjectDashboard";
import ObjectsCash, { NegativeObjectsView } from "@/components/ObjectsCash";
import { AttentionCardsView } from "@/components/AttentionCards";
import { FinanceBlock, PeopleBlock, ProjectsTable } from "@/pages/StatisticsPage";
/* eslint-enable import/first */

const amounts = {
  contract: 12000, client_paid: 1800, client_paid_advance: 0, client_paid_invoices: 1800, contract_left: 10200,
  labor_paid: 0, labor_unpaid: 140, labor_reported: 0, labor_clock: 0, materials_paid: 144,
  materials_delivered_paid: 144, materials_delivered_unpaid: 0, materials_waiting_paid: 0, materials_waiting_unpaid: 0,
  materials_ordered: 0, materials_from_stock: 0, receipts_without_price: 0, other_paid: 0, other_unpaid: 0,
  available: 1656, to_pay: 140, left_after_all: 1516, invoiced: 4800, invoices_paid: 0, invoices_partial: 4800,
  invoices_waiting: 0, client_awaiting: 3000, client_overdue: 0, to_invoice: 7200, acted: 4000, acts_not_invoiced: 0,
  advance_received: 0, advance_offset: 0, advance_left: 0, advance_unpaid: 0, advance_coverage: 0,
};
const figures = (over = {}) => {
  const out = {};
  for (const [k, v] of Object.entries({ ...amounts, ...over })) out[k] = { amount: v, count: v ? 1 : 0 };
  Object.assign(out.invoices_partial, { paid: 1800, left: 3000 });
  return out;
};
const dash = (over = {}) => ({
  project: { id: "p1", financially_closed: false }, figures: figures(),
  labor: { budget: 3000, budget_source: "activity_budgets", left: 2860, by_activity: [
    { key: "мазилка", activity: "Мазилка", budget: 3000, paid: 0, approved: 140, reported: 0, hours: 14, lines: 2, left: 2860 }] },
  materials: { budget: 2000, left: 1880, budget_source: "activity_budgets" },
  to_completion: { amount: 5000 }, result: { revenue: 1500, expense: 260, gross_profit: 1240 },
  negative: { is_negative: false, reasons: [] },
  pending: [{ figure: "client_overdue", amount: 50, count: 1 }], ...over });
const digits = (el) => el.textContent.replace(/[^\d,−-]/g, "");
const API_RECORDS = { figure: "available", amount: 1656, count: 2,
  formula: [{ figure: "client_paid", sign: 1, amount: 1800 }, { figure: "materials_paid", sign: -1, amount: 144 }],
  records: [
    { type: "payment", id: "pay-1", figure: "client_paid", label: "Плащане по ci-1", amount: 1800, date: "2026-12-12", link: "/finance/payments?invoice_id=ci-1" },
    { type: "invoice_line", id: "l1", figure: "materials_paid", label: "Винтове", amount: -144, date: "2026-12-13", link: "/finance/invoices/i1/lines" }] };

beforeEach(() => { mockGet.mockReset(); mockMissing.length = 0; });
afterEach(() => { expect(mockMissing).toEqual([]); });            // every label exists

describe("ObjectDashboard", () => {
  test("three rows of cash flow show the server's numbers", () => {
    render(<ObjectDashboardView data={dash()} onOpen={() => {}} onOpenActivity={() => {}} t={mockT} />);
    const row2 = within(screen.getByTestId("cash-row-2"));
    expect(digits(row2.getByTestId("fig-client_paid"))).toContain("1800,00");
    expect(digits(row2.getByTestId("fig-available"))).toContain("1656,00");
    expect(digits(within(screen.getByTestId("cash-row-3")).getByTestId("fig-left_after_all"))).toContain("1516,00");
    expect(within(screen.getByTestId("cash-row-1")).getByTestId("fig-contract_left")).toBeInTheDocument();
    expect(digits(screen.getByTestId("to-completion"))).toContain("5000,00");
    expect(screen.queryByTestId("negative-reasons")).not.toBeInTheDocument();
    expect(screen.queryByTestId("advance-block")).not.toBeInTheDocument();
  });

  test("a click on a number opens its records, each with its own screen", async () => {
    mockGet.mockImplementation((url) => Promise.resolve({ data: url.includes("/records") ? API_RECORDS : dash() }));
    render(<ObjectDashboard projectId="p1" />);
    fireEvent.click(within(await screen.findByTestId("cash-row-2")).getByTestId("fig-available"));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/projects/p1/object-dashboard/records?figure=available"));
    const rows = await screen.findAllByTestId("record-row");
    expect(rows.map((r) => r.getAttribute("href"))).toEqual(["/finance/payments?invoice_id=ci-1", "/finance/invoices/i1/lines"]);
    expect(screen.getByTestId("records-formula")).toHaveTextContent("Платени материали");
  });

  test("a labor row opens the people's reports of that activity", async () => {
    mockGet.mockImplementation((url) => Promise.resolve({ data: url.includes("/records") ? { ...API_RECORDS, formula: null } : dash() }));
    render(<ObjectDashboard projectId="p1" />);
    fireEvent.click(await screen.findByTestId("labor-row"));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith(
      `/projects/p1/object-dashboard/records?figure=labor_activity&activity=${encodeURIComponent("Мазилка")}`));
  });

  test("a failed load says so — never zeros", async () => {
    mockGet.mockRejectedValue(new Error("500"));
    render(<ObjectDashboard projectId="p1" />);
    expect(await screen.findByTestId("object-dashboard-failed")).toBeInTheDocument();
    expect(screen.queryByTestId("object-dashboard")).not.toBeInTheDocument();
  });

  test("a negative object shows every reason with its sum; closed and advance blocks appear", () => {
    const onOpen = jest.fn();
    const data = dash({ project: { financially_closed: true }, figures: figures({ available: -600, advance_received: 100 }),
      to_completion: { amount: null, missing: "no_budget" }, negative: { is_negative: true, reasons: [
        { code: "no_advance", amount: 0, figure: "advance_received" },
        { code: "client_unpaid", amount: 360, figure: "client_awaiting" },
        { code: "materials_prepaid", amount: 600, figure: "materials_waiting_paid" },
        { code: "labor_high", amount: 50, figure: "labor_unpaid" },
        { code: "subcontractor_advance", amount: 1, figure: "subcontractor_advance_open" },
        { code: "acting_late", amount: 1, figure: "acted" },
        { code: "invoices_unallocated", amount: 1, figure: "invoices_to_allocate" }] } });
    render(<ObjectDashboardView data={data} onOpen={onOpen} onOpenActivity={() => {}} t={mockT} />);
    fireEvent.click(screen.getByText(/Неплатени фактури от клиента/));
    expect(onOpen).toHaveBeenCalledWith("client_awaiting");
    expect(screen.getByTestId("financially-closed")).toBeInTheDocument();
    expect(screen.getByTestId("advance-block")).toBeInTheDocument();
    expect(screen.getByTestId("to-completion")).toHaveTextContent("няма бюджет по дейности");
    expect(screen.getByText("Има труд без акт", { exact: false })).toBeInTheDocument();
  });

  test("without a budget the labor reason never says „над бюджета“; no offer has its own text", () => {
    render(<ObjectDashboardView data={dash({ to_completion: { amount: null, missing: "no_contract" },
      negative: { is_negative: true, reasons: [{ code: "labor_over_client_paid", amount: 80, figure: "labor_unpaid" }] } })}
    onOpen={() => {}} onOpenActivity={() => {}} t={mockT} />);
    expect(screen.getByTestId("negative-reasons")).toHaveTextContent("над платеното от клиента");
    expect(screen.getByTestId("negative-reasons")).not.toHaveTextContent("над бюджета");
    expect(screen.getByTestId("to-completion")).toHaveTextContent("няма приета оферта");
  });

  test("the bar never goes over the whole", () => {
    expect(laborParts({ budget: 100, paid: 50, approved: 100, reported: 50 }).map((p) => p.pct)).toEqual([25, 50, 25]);
    expect(laborParts({ budget: null, paid: 0, approved: 0, reported: 0 })).toEqual([]);
  });
});

describe("Р204: future contract tranches", () => {
  test("their own row, opened by a click; the sums stay the server's; none — no row", () => {
    const onOpen = jest.fn();
    const { rerender } = render(<ObjectDashboardView data={dash({ figures: figures({ tranches_future: 305 }) })}
      onOpen={onOpen} onOpenActivity={() => {}} t={mockT} />);
    const row = screen.getByTestId("tranches-future");
    expect(row).toHaveTextContent("Бъдещи вноски по договор");
    expect(digits(row)).toContain("305,00");
    expect(within(screen.getByTestId("cash-row-3")).queryByTestId("tranches-future")).not.toBeInTheDocument();
    expect(digits(within(screen.getByTestId("cash-row-3")).getByTestId("fig-left_after_all"))).toContain("1516,00");
    fireEvent.click(row);
    expect(onOpen).toHaveBeenCalledWith("tranches_future");
    rerender(<ObjectDashboardView data={dash()} onOpen={onOpen} onOpenActivity={() => {}} t={mockT} />);
    expect(screen.queryByTestId("tranches-future")).not.toBeInTheDocument();
  });
});

describe("ObjectsCash", () => {
  const data = { projects: [{ id: "p1", code: "О-1", name: "Къща", link: "/projects/p1", available: 1656, to_pay: 140, left_after_all: 1516, reasons: [], financially_closed: true }],
    totals: { available: 1656, to_pay: 140, left_after_all: 1516 }, negative: [],
    cash: { balance: 8156, difference: 6500, outside: ["opening", "unallocated", "client", "supplier", "salary", "advance_loan", "transfer", "subcontractor", "contract", "other"].map((kind) => ({ kind, amount: 1, count: 1 })) } };
  test("the difference opens to the movements outside the objects", async () => {
    mockGet.mockImplementation((url) => Promise.resolve({ data: url.includes("/records") ? { amount: 500, records: [] } : data }));
    render(<ObjectsCash />);
    expect(digits(await screen.findByTestId("recon-difference"))).toContain("6500,00");
    expect(digits(screen.getByTestId("recon-cash"))).toContain("8156,00");
    fireEvent.click(screen.getByTestId("outside-unallocated"));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/org/objects-cash/records?kind=unallocated"));
  });
  test("the future tranches are named beside „Предстои“, not added to it", async () => {
    const row = { ...data.projects[0], tranches_future: 305 };
    mockGet.mockResolvedValue({ data: { ...data, projects: [row], totals: { ...data.totals, tranches_future: 305 } } });
    render(<ObjectsCash />);
    const cells = within(await screen.findByTestId("recon-row")).getAllByRole("cell");
    expect(cells[2]).toHaveTextContent("бъдещи вноски");
    expect(digits(cells[2])).toContain("140,00");
    expect(digits(cells[2])).toContain("305,00");
    expect(screen.getAllByTestId("recon-future")).toHaveLength(2);
  });
  test("no negative objects — no card; with one — the reason is there", () => {
    const { rerender } = render(<NegativeObjectsView data={data} t={mockT} />);
    expect(screen.queryByTestId("negative-objects")).not.toBeInTheDocument();
    rerender(<NegativeObjectsView t={mockT} data={{ negative: [{ id: "p2", code: "О-2", name: "Склад", link: "/projects/p2",
      left_after_all: -800, reasons: [{ code: "no_advance", amount: 0 }] }] }} />);
    expect(screen.getByTestId("negative-objects")).toHaveTextContent("Няма получен аванс");
  });
});

describe("AttentionCards", () => {
  test("counts with links; a card that is not this role's work is not drawn", () => {
    const cards = { unreported_days: { count: 1, days: 7, link: "/all-reports", items: [
      { user_id: "u1", name: "Иван Тестов", date: "2026-12-18", state: "none", rest_day: true, link: "/all-reports?worker_id=u1" }] },
    reports_to_approve: { count: 2, link: "/all-reports?report_status=SUBMITTED" }, late_reports: null,
    requests_waiting: { count: 0, link: "/procurement" }, deliveries_to_accept: { count: 3, link: "/procurement" },
    receipts_waiting: null, tools_without_place: null };
    render(<AttentionCardsView data={{ cards }} t={mockT} />);
    expect(screen.getByTestId("attention-deliveries_to_accept")).toHaveTextContent("3");
    expect(screen.getByTestId("attention-reports_to_approve").getAttribute("href")).toBe("/all-reports?report_status=SUBMITTED");
    expect(screen.queryByTestId("attention-receipts_waiting")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("unreported-toggle"));
    expect(screen.getByTestId("unreported-list")).toHaveTextContent("Иван Тестов");
    expect(screen.getByTestId("unreported-list")).toHaveTextContent("присъствие в почивен ден");
  });
});

describe("Статистика", () => {
  test("people, money and projects", () => {
    const g = (count, people = []) => ({ count, people });
    render(<PeopleBlock t={mockT} people={{ people: 3, workday: false, reported: g(2, [{ id: "u1", name: "Иван Тестов", hours: 8 }]),
      not_reported: g(1), vacation: g(0), sick: g(0), absence: g(0), rest: g(0) }} />);
    expect(screen.getByTestId("not-workday")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("people-reported"));
    expect(screen.getByTestId("people-list")).toHaveTextContent("Иван Тестов");

    const turn = { invoiced: 4800, received: 1800 };
    render(<FinanceBlock t={mockT} profit={{ totals: { profit: 1240 }, closed_count: 1 }} fin={{
      turnover: { day: turn, week: turn, month: turn }, cash: { balance: 7656, accounts: [{ name: "Каса", balance: 7656 }] },
      invoices: { link: "/finance/invoices?direction=Issued", paid: { count: 1, amount: 1 }, unpaid: { count: 3, amount: 3200 }, overdue: { count: 1, amount: 100 } },
      salaries: { paid_month: 90, unpaid: 140 } }} />);
    expect(screen.getByTestId("stats-finance")).toHaveTextContent("без 1 приключени обекта");

    render(<ProjectsTable t={mockT} rows={[{ id: "p1", code: "О-1", name: "Къща", link: "/projects/p1", available: 10,
      person_days: { reported: 1.75, left: null }, deadline: "2026-12-31", workdays_left: 5, overdue: false, people_needed: null,
      requests: { waiting: 1, open: 2 }, orders_open_lines: 1, machines: 1, salaries: { paid: 0, unpaid: 140 },
      materials: { paid: 144, delivered_unpaid: 0 } }]} />);
    expect(screen.getByTestId("stats-project")).toHaveTextContent("няма график");
  });
});
