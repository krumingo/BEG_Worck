/** RC90 WP-02 — the old technician panel: refusing a tool sends its reason (WP-11), and the
 * invoice photo opens the receipt screen of WP-08 instead of the deprecated route (BOT3-13). */
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockNavigate = jest.fn();
let mockSearch = "?panel=1";
jest.mock("react-router-dom", () => ({ __esModule: true, useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: "/tech", search: mockSearch, state: null }), Link: ({ children }) => <a>{children}</a>,
  Navigate: ({ to }) => <div data-testid="redirect">{to}</div>, useSearchParams: () => [new URLSearchParams(mockSearch)] }), { virtual: true });
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });
const mockGet = jest.fn(); const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: (...a) => mockPost(...a) } }));
let mockUser;                       // one object: the panel reloads when it changes
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));

// jest.mock is hoisted above this import
import TechnicianDashboard from "@/pages/TechnicianDashboard";

beforeEach(() => {
  jest.clearAllMocks(); mockSearch = "?panel=1"; mockUser = { id: "t1", role: "Technician", first_name: "Име" };
  mockGet.mockImplementation((url) => Promise.resolve({ data: url === "/assets/custody/my-pending" ? { items: [{ id: "c1", asset_name: "Къртач" }] } : url === "/technician/my-sites" ? { sites: [{ project_id: "A", name: "Обект А" }] } : { items: [], employees: [], tasks: [] } }));
});

test("a refused tool needs a reason and sends it", async () => {
  render(<TechnicianDashboard />);
  fireEvent.click(await screen.findByTestId("decline-c1"));
  expect((await screen.findByTestId("reason-confirm")).disabled).toBe(true);
  expect(mockPost).not.toHaveBeenCalled();
  fireEvent.change(screen.getByTestId("reason-input"), { target: { value: " счупена дръжка " } });
  mockPost.mockResolvedValueOnce({ data: { ok: true } });
  await act(async () => { fireEvent.click(screen.getByTestId("reason-confirm")); });
  expect(mockPost).toHaveBeenCalledWith("/assets/custody/c1/decline", { reason: "счупена дръжка", kind: "refused" });
  await waitFor(() => expect(screen.queryByTestId("reason-sheet")).toBeNull());
});

test("„Сканирай фактура“ opens the receipt screen with the object", async () => {
  render(<TechnicianDashboard />);
  await screen.findByTestId("decline-c1");
  fireEvent.click(screen.getByTestId("qa-invoice"));
  expect(mockNavigate).toHaveBeenCalledWith("/portal/receipts/new?project_id=A", { state: { from: "/tech?panel=1" } });
});

test("/tech sends the field roles to the portal; the office stays", () => {
  mockSearch = "";
  const { unmount } = render(<TechnicianDashboard />);
  expect(screen.getByTestId("redirect").textContent).toBe("/portal");
  unmount();
  mockUser = { id: "d1", role: "Driver", first_name: "Име" };
  const driver = render(<TechnicianDashboard />);
  expect(screen.getByTestId("redirect").textContent).toBe("/portal/driver");
  driver.unmount();
  mockUser = { id: "a1", role: "Admin", first_name: "Име" };
  render(<TechnicianDashboard />);
  expect(screen.queryByTestId("redirect")).toBeNull();
});
