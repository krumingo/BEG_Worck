/**
 * RC90 WP-01 / Р182 — a field role (Работник, Техник, Шофьор) opens /tech/my-money and sees
 * "Часове": only hours, never an amount in €, and the page never asks for /my-pay-summary.
 * A non-field role keeps the old money view.
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockGet = jest.fn();
let mockRole = "Worker";
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), post: jest.fn(), put: jest.fn() },
}));
// jest 27 cannot load react-router-dom 7 (see MasterDataRoute.test.js): the page only needs navigate.
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn() }), { virtual: true });
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: mockRole } }) }));
jest.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (k, d) => (typeof d === "string" ? d : k), i18n: { language: "bg" } }),
}));

// eslint-disable-next-line import/first
import MyMoneyPage from "@/pages/MyMoneyPage";

const HOURS = {
  total_hours: 16, approved_hours: 8, pending_hours: 8, draft_hours: 0, rejected_hours: 0, days_worked: 2,
  days: [
    { date: "2026-12-02", total_hours: 8, lines: [{ date: "2026-12-02", project_code: "P-1", project_name: "Обект", smr_type: "Шпакловка", hours: 8, status: "approved" }] },
    { date: "2026-12-01", total_hours: 8, lines: [{ date: "2026-12-01", project_code: "P-1", project_name: "Обект", smr_type: "Боя", hours: 8, status: "pending" }] },
  ],
};

const renderPage = () => render(<MyMoneyPage />);

beforeEach(() => { mockGet.mockReset(); mockRole = "Worker"; });

test.each(["Worker", "Technician", "Driver"])("%s sees hours only, never €, never the pay summary", async (role) => {
  mockRole = role;
  mockGet.mockResolvedValue({ data: HOURS });
  const { container } = renderPage();
  await waitFor(() => expect(screen.getByTestId("hours-total")).toBeInTheDocument());
  expect(screen.getByTestId("my-hours-page")).toBeInTheDocument();
  expect(screen.getByTestId("hours-day-2026-12-02")).toBeInTheDocument();
  expect(screen.getByTestId("hours-day-2026-12-01")).toBeInTheDocument();
  const urls = mockGet.mock.calls.map((c) => c[0]);
  expect(urls).toEqual(["/my-hours-summary"]);
  expect(urls).not.toContain("/my-pay-summary");
  const params = mockGet.mock.calls[0][1].params;
  expect(params.date_from).toMatch(/^\d{4}-\d{2}-01$/);
  expect(params.date_to).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  expect(container.textContent).not.toMatch(/€|EUR|лв/);
});

test("the last-month button asks for the previous month", async () => {
  mockGet.mockResolvedValue({ data: HOURS });
  renderPage();
  await waitFor(() => expect(screen.getByTestId("hours-total")).toBeInTheDocument());
  fireEvent.click(screen.getByTestId("hours-period-last"));
  await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
  const first = mockGet.mock.calls[0][1].params.date_from;
  const second = mockGet.mock.calls[1][1].params.date_from;
  expect(second < first).toBe(true);
});

test("an empty month and a failed load are shown, without money", async () => {
  mockGet.mockResolvedValueOnce({ data: { ...HOURS, total_hours: 0, approved_hours: 0, pending_hours: 0, days_worked: 0, days: [] } });
  const { unmount } = renderPage();
  await waitFor(() => expect(screen.getByTestId("hours-empty")).toBeInTheDocument());
  unmount();
  mockGet.mockRejectedValueOnce(new Error("403"));
  renderPage();
  await waitFor(() => expect(screen.getByTestId("hours-error")).toBeInTheDocument());
});

test("a non-field role keeps the money view (/my-pay-summary)", async () => {
  mockRole = "Warehousekeeper";
  mockGet.mockResolvedValue({ data: { owed: 0, slips: [] } });
  renderPage();
  await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/my-pay-summary"));
  expect(screen.queryByTestId("my-hours-page")).not.toBeInTheDocument();
});
