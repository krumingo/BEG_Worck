/**
 * BOARD-01c (Р114) — „Остава по договор" and „Прогнозни приходи: фактури за издаване"
 * are two numbers side by side, с ДДС and без ДДС. The component only lays them out.
 */
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a) },
}));

// eslint-disable-next-line import/first
import ObjectCashBoard from "@/components/ObjectCashBoard";

const fig = (amount, extra = {}) => ({ amount, sources: [], ...extra });
const two = (w, wo, extra = {}) => fig(w, { with_vat: w, without_vat: wo, vat_unknown: [], ...extra });

const payload = (remaining, toIssue) => ({
  project: { id: "p4", code: "OB-4", name: "Договор ДДС" },
  money_basis: { available: "with_vat", due: "with_vat", cost_views: "ex_vat" },
  flows: {
    contract: fig(20000, { amount_with_vat: 24000 }),
    received: fig(15000, { advance: fig(0), without_document: fig(0), amount_without_vat: 12500 }),
    contract_remaining: remaining, paid_labor: fig(0), paid_materials: fig(0),
    paid_other: fig(0), available: fig(15000), due_labor: fig(0), due_materials: fig(0),
    due_other: fig(0), due_total: fig(0), after_all: fig(15000),
    upcoming_materials_ordered: fig(null), upcoming_labor_reported: fig(0),
    forecast_to_completion: fig(null),
  },
  client_invoices: {
    issued_total: 15000, issued_total_without_vat: 12500, paid_full: fig(15000),
    partially_paid: fig(0, { invoiced: 0 }), waiting: fig(0), credit_notes: fig(0),
    to_issue: toIssue, not_counted: [],
  },
  labor: {
    budget: fig(null), paid: fig(0), approved_unpaid: fig(0, { in_pay_run: 0 }),
    reported: fig(0), remaining: fig(null), clock_legacy: { sessions: 0 }, by_smr: [],
  },
  materials: {
    budget: fig(null), ordered_not_delivered: fig(null), delivered_total: fig(0),
    delivered_paid: fig(0), delivered_unpaid: fig(0), delivered_untraced: fig(0),
    paid_with_vat: fig(0), unpaid_with_vat: fig(0), remaining: fig(null), lines: [],
    cost_basis: "ex_vat",
  },
  read_only: true,
});

const num = (s) => s.replace(/\s| | /g, "");

test("Остава по договор and фактури за издаване show с ДДС and без ДДС side by side", async () => {
  mockGet.mockResolvedValue({ data: payload(two(9000, 7500), two(6000, 5000)) });
  render(<ObjectCashBoard projectId="p4" />);
  await waitFor(() => expect(screen.getByTestId("object-cash-board")).toBeInTheDocument());
  const rem = screen.getByTestId("board-contract-remaining");
  expect(within(rem).getByText("с ДДС")).toBeInTheDocument();
  expect(within(rem).getByText("без ДДС")).toBeInTheDocument();
  expect(num(rem.textContent)).toContain("9000€сДДС");
  expect(num(rem.textContent)).toContain("7500€безДДС");
  const ti = screen.getByTestId("board-to-issue");
  expect(num(ti.textContent)).toContain("6000€сДДС");
  expect(num(ti.textContent)).toContain("5000€безДДС");
  expect(within(ti).queryByText(/няма данни за ДДС/)).not.toBeInTheDocument();
});

test("a contract without VAT information says so instead of a number", async () => {
  const unknown = { vat_unknown: ["off-ob4"] };
  mockGet.mockResolvedValue({ data: payload(two(null, 7500, unknown), two(null, 7500, unknown)) });
  render(<ObjectCashBoard projectId="p4" />);
  await waitFor(() => expect(screen.getByTestId("object-cash-board")).toBeInTheDocument());
  const rem = screen.getByTestId("board-contract-remaining");
  expect(within(rem).getByText("няма данни")).toBeInTheDocument();
  expect(within(rem).getByText(/няма данни за ДДС/)).toBeInTheDocument();
  expect(num(rem.textContent)).toContain("7500€безДДС");
});
