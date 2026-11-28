/**
 * BOARD-01b (Р105) — „Налични" and „Остава след плащане на всичко" are money, с ДДС;
 * the materials breakdown is cost, без ДДС. The component only lays out the backend's
 * numbers and labels the basis.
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

const payload = {
  project: { id: "p3", code: "OB-3", name: "Сграда ДДС" },
  money_basis: { available: "with_vat", due: "with_vat", cost_views: "ex_vat" },
  flows: {
    contract: fig(20000), received: fig(15000, { advance: fig(0), without_document: fig(0) }),
    contract_remaining: fig(9000, { with_vat: 9000, without_vat: 7500 }), paid_labor: fig(0), paid_materials: fig(2400),
    paid_other: fig(0), available: fig(12600), due_labor: fig(0), due_materials: fig(1200),
    due_other: fig(0), due_total: fig(1200), after_all: fig(11400),
    upcoming_materials_ordered: fig(null), upcoming_labor_reported: fig(0),
    forecast_to_completion: fig(null),
  },
  client_invoices: {
    issued_total: 18000, paid_full: fig(12000), partially_paid: fig(3000, { invoiced: 6000 }),
    waiting: fig(0), credit_notes: fig(0), to_issue: fig(6000, { with_vat: 6000, without_vat: 5000 }), not_counted: [],
  },
  labor: {
    budget: fig(null), paid: fig(0), approved_unpaid: fig(0, { in_pay_run: 0 }),
    reported: fig(0), remaining: fig(null), clock_legacy: { sessions: 0 }, by_smr: [],
  },
  materials: {
    budget: fig(null), ordered_not_delivered: fig(null), delivered_total: fig(3000),
    delivered_paid: fig(2000), delivered_unpaid: fig(1000), delivered_untraced: fig(0),
    paid_with_vat: fig(2400), unpaid_with_vat: fig(1200), remaining: fig(null), lines: [],
    cost_basis: "ex_vat",
  },
  read_only: true,
};

test("the Налични and Остава blocks are labelled с ДДС, materials без ДДС", async () => {
  mockGet.mockResolvedValue({ data: payload });
  render(<ObjectCashBoard projectId="p3" />);
  await waitFor(() => expect(screen.getByTestId("object-cash-board")).toBeInTheDocument());
  expect(mockGet).toHaveBeenCalledWith("/projects/p3/cash-board");
  const avail = screen.getByTestId("board-available");
  expect(within(avail).getByText(/с ДДС/)).toBeInTheDocument();
  expect(within(screen.getByTestId("board-after-all")).getByText(/с ДДС/)).toBeInTheDocument();
  expect(within(screen.getByTestId("board-materials")).getAllByText(/без ДДС/).length).toBeGreaterThan(0);
});
