/**
 * FIX-PERM-02 (R98): a menu entry is shown only when the server allows it
 * (lib/screenAccess.js). The bots found "Заскладяване" shown to every non-admin while
 * assets_intake_pending._can_submit refused them (343 x 403), and Admin/Owner-only
 * screens in the grouped navigation of Accountant / SiteManager.
 */
import React from "react";
import { render, screen } from "@testing-library/react";

let mockPath = "/tech";
jest.mock("react-router-dom", () => ({
  __esModule: true,
  NavLink: ({ to, children, className, end, ...rest }) => (
    <a href={to} {...rest}>{typeof children === "function" ? children({ isActive: false }) : children}</a>
  ),
  useLocation: () => ({ pathname: mockPath }),
  useNavigate: () => () => {},
}), { virtual: true });

let mockRole = "Technician";
let mockIntake = null;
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
jest.mock("@/hooks/useAssetIntakeRoles", () => ({ __esModule: true, default: () => mockIntake }));
jest.mock("@/components/offline/OfflineQueueUI", () => ({ __esModule: true, UnsentBadge: () => null,
  useLogoutGuard: (fn) => ({ request: fn, dialog: null }) }));

import DashboardLayout from "@/components/DashboardLayout";

function renderAs(role, at = "/tech", intake = null) {
  document.body.innerHTML = "";
  mockRole = role;
  mockPath = at;
  mockIntake = intake;
  render(<DashboardLayout><div /></DashboardLayout>);
  return { nav: screen.getByTestId("sidebar-nav"), tabs: screen.getByTestId("mobile-bottom-tabs") };
}
const has = (el, href) => el.querySelector(`a[href="${href}"]`) !== null;

test.each(["Driver", "Viewer", "Warehousekeeper", "Technician", "Worker"])(
  "%s: no Заскладяване while the company has not enabled it", (role) => {
    const { nav } = renderAs(role, "/tech", { technician: false, site_manager: false });
    expect(has(nav, "/assets/batch-intake")).toBe(false);
    expect(has(nav, "/my-day")).toBe(true);          // the rest of the menu stays
  });

test.each(["Warehousekeeper", "Technician", "Worker"])(
  "%s: Заскладяване once the company enabled it for technicians", (role) => {
    const { nav } = renderAs(role, "/tech", { technician: true, site_manager: false });
    expect(has(nav, "/assets/batch-intake")).toBe(true);
  });

test.each(["Driver", "Viewer"])("%s: never, even with every setting on", (role) => {
  const { nav } = renderAs(role, "/tech", { technician: true, site_manager: true });
  expect(has(nav, "/assets/batch-intake")).toBe(false);
});

test("SiteManager: Заскладяване only with its own setting; never the intake review", () => {
  let { nav } = renderAs("SiteManager", "/assets/items", { technician: true, site_manager: false });
  expect(has(nav, "/assets/items")).toBe(true);
  expect(has(nav, "/assets/batch-intake")).toBe(false);
  expect(has(nav, "/assets/intake-review")).toBe(false);
  ({ nav } = renderAs("SiteManager", "/assets/items", { technician: false, site_manager: true }));
  expect(has(nav, "/assets/batch-intake")).toBe(true);
});

test("Accountant: no Заскладяване, no intake review, no AI calibration / historical offers, no site attendance", () => {
  let { nav } = renderAs("Accountant", "/assets/items", { technician: true, site_manager: true });
  expect(has(nav, "/assets/items")).toBe(true);
  expect(has(nav, "/assets/batch-intake")).toBe(false);
  expect(has(nav, "/assets/intake-review")).toBe(false);
  ({ nav } = renderAs("Accountant", "/offers"));
  expect(has(nav, "/offers")).toBe(true);
  expect(has(nav, "/ai-calibration")).toBe(false);
  expect(has(nav, "/historical-offers")).toBe(false);
  ({ nav } = renderAs("Accountant", "/reports"));
  expect(has(nav, "/reports")).toBe(true);
  expect(has(nav, "/site-attendance")).toBe(false);
  ({ nav } = renderAs("Accountant", "/sales"));
  expect(has(nav, "/sales")).toBe(true);               // finance role
});

test("SiteManager: no AI calibration / historical offers / sales; keeps site attendance", () => {
  let { nav } = renderAs("SiteManager", "/offers");
  expect(has(nav, "/ai-calibration")).toBe(false);
  expect(has(nav, "/historical-offers")).toBe(false);
  ({ nav } = renderAs("SiteManager", "/reports"));
  expect(has(nav, "/site-attendance")).toBe(true);
  ({ nav } = renderAs("SiteManager", "/inventory"));
  expect(has(nav, "/inventory")).toBe(true);
  expect(has(nav, "/sales")).toBe(false);
});

test.each(["Admin", "Owner"])("%s keeps every entry", (role) => {
  const cases = [["/assets/items", ["/assets/batch-intake", "/assets/intake-review"]],
    ["/offers", ["/ai-calibration", "/historical-offers"]],
    ["/reports", ["/site-attendance"]], ["/sales", ["/sales"]]];
  for (const [at, hrefs] of cases) {
    const { nav } = renderAs(role, at);
    for (const href of hrefs) expect(has(nav, href)).toBe(true);
  }
});

// RC90 WP-02: the phone's review tab is „Проверка“ of the portal (it replaced /review-reports).
test("mobile tabs: the review tab only for roles the server lets approve", () => {
  for (const [role, sees] of [["Accountant", false], ["Technician", false], ["Worker", false], ["Driver", false], ["SiteManager", true], ["Admin", true], ["Owner", true]]) {
    const { tabs } = renderAs(role, "/");
    expect([role, has(tabs, "/portal/check"), has(tabs, "/review-reports")]).toEqual([role, sees, false]);
  }
});
