/**
 * RC90 fix-04b (Р182): slips are for Owner / Admin / Accountant. SiteManager, Warehousekeeper and
 * Viewer get a note and no request; the finance roles still load the list.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockGet = jest.fn();
let mockRole = "Viewer";
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) } }));
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn() }), { virtual: true });
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: mockRole } }) }));
jest.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (k) => k, i18n: { language: "bg" } }),
}));

// eslint-disable-next-line import/first
import MyPayslipsPage from "@/pages/MyPayslipsPage";

beforeEach(() => { mockGet.mockReset(); mockGet.mockResolvedValue({ data: { items: [] } }); });

test.each(["SiteManager", "Warehousekeeper", "Viewer"])("%s sees the note, no request", (role) => {
  mockRole = role;
  const { container } = render(<MyPayslipsPage />);
  expect(screen.getByTestId("payslips-office-only")).toBeInTheDocument();
  expect(container.textContent).not.toMatch(/€|EUR/);
  expect(mockGet).not.toHaveBeenCalled();
});

test.each(["Owner", "Admin", "Accountant"])("%s still loads the slips", async (role) => {
  mockRole = role;
  render(<MyPayslipsPage />);
  await waitFor(() => expect(mockGet).toHaveBeenCalledWith("/payment-slips?page_size=100"));
  expect(await screen.findByTestId("my-payslips-page")).toBeInTheDocument();
});
