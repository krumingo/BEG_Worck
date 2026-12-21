/**
 * RC90 fix-01 (BOT5-09, BOT5-10) — the menu shows no entry that a route guard sends back to
 * /tech ("/", "/settings") and no „Моите фишове“ to a role the server answers with 403
 * (rc90/fix-04b: only Owner, Admin, Accountant).
 */
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({
  __esModule: true,
  NavLink: ({ to, children, className, end, ...rest }) => (
    <a href={to} {...rest}>{typeof children === "function" ? children({ isActive: false }) : children}</a>
  ),
  useLocation: () => ({ pathname: "/tech" }),
  useNavigate: () => mockNavigate,
}), { virtual: true });

let mockRole = "Worker";
jest.mock("@/contexts/AuthContext", () => ({
  __esModule: true,
  useAuth: () => ({ user: { id: "u-1", role: mockRole, first_name: "A", last_name: "B" }, org: null, logout: jest.fn() }),
}));
jest.mock("@/contexts/ProjectContext", () => ({
  __esModule: true,
  useActiveProject: () => ({ activeProject: null, clearActiveProject: jest.fn() }),
}));
jest.mock("react-i18next", () => ({ __esModule: true, useTranslation: () => ({ t: (key) => key }) }));
jest.mock("@/components/NotificationBell", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/approvals/ApprovalsNavIcon", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/LanguageSwitcher", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/ChangePasswordModal", () => ({ __esModule: true, default: () => null }));
jest.mock("@/hooks/useAssetIntakeRoles", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/offline/OfflineQueueUI", () => ({ __esModule: true, UnsentBadge: () => null,
  useLogoutGuard: (fn) => ({ request: fn, dialog: null }) }));

import DashboardLayout from "@/components/DashboardLayout";

const NOT_ADMIN = ["Worker", "Technician", "Driver", "Warehousekeeper", "Viewer"];
const ADMIN = ["Owner", "Admin", "SiteManager", "Accountant"];

function layoutAs(role) {
  document.body.innerHTML = "";
  mockRole = role;
  render(<DashboardLayout><div /></DashboardLayout>);
}
const has = (el, href) => el.querySelector(`a[href="${href}"]`) !== null;
function profileEntries(role) {
  layoutAs(role);
  fireEvent.click(screen.getByTestId("tab-profile"));
  return ["nav.settings", "nav.myPayslips", "nav.notifications", "auth.signOut"]
    .filter((key) => [...document.body.querySelectorAll('[role="dialog"] button')].some((b) => b.textContent === key));
}

test.each(NOT_ADMIN)("%s: no Табло entry (the route sends the role to /tech), the rest stays", (role) => {
  layoutAs(role);
  for (const id of ["sidebar-nav", "mobile-bottom-tabs"]) expect(has(screen.getByTestId(id), "/")).toBe(false);
  expect(has(screen.getByTestId("sidebar-nav"), "/tech")).toBe(true);
  expect(has(screen.getByTestId("sidebar-nav"), "/my-day")).toBe(true);
});

test.each(ADMIN)("%s keeps Табло", (role) => {
  layoutAs(role);
  expect(has(screen.getByTestId("sidebar-nav"), "/")).toBe(true);
});

test.each(NOT_ADMIN)("%s: the profile sheet has no Настройки and no Моите фишове", (role) => {
  expect(profileEntries(role)).toEqual(["nav.notifications", "auth.signOut"]);
});

test("SiteManager: Настройки, but no Моите фишове", () => {
  expect(profileEntries("SiteManager")).toEqual(["nav.settings", "nav.notifications", "auth.signOut"]);
});

test.each(["Owner", "Admin", "Accountant"])("%s: Настройки and Моите фишове", (role) => {
  expect(profileEntries(role)).toEqual(["nav.settings", "nav.myPayslips", "nav.notifications", "auth.signOut"]);
});
