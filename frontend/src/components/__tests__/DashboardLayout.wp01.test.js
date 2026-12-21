/**
 * RC90 WP-01 — the phone tabs come from lib/roleTabs.js through the TABS block of
 * DashboardLayout. RC90 WP-02 set the canon's tabs (Р192, FLOW-037): Днес / Отчет / Проекти /
 * Часове for the Worker and the Technician, Табло / Проекти / Хора / Проверка for the manager,
 * no money entry; every other role keeps its old tabs.
 */
import React from "react";
import { render, screen } from "@testing-library/react";

let mockPath = "/tech";
jest.mock("react-router-dom", () => ({
  __esModule: true,
  NavLink: ({ to, children, className, end, ...rest }) => (
    <a href={to} className={typeof className === "function" ? className({ isActive: false }) : className} {...rest}>
      {typeof children === "function" ? children({ isActive: false }) : children}
    </a>
  ),
  useLocation: () => ({ pathname: mockPath }),
  useNavigate: () => () => {},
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

function tabsAs(role, at = "/tech") {
  document.body.innerHTML = "";
  mockRole = role;
  mockPath = at;
  render(<DashboardLayout><div /></DashboardLayout>);
  return screen.getByTestId("mobile-bottom-tabs");
}
const hrefs = (el) => [...el.querySelectorAll("a")].map((a) => a.getAttribute("href"));

test("Worker: the four portal tabs and the profile sheet", () => {
  const tabs = tabsAs("Worker");
  expect(hrefs(tabs)).toEqual(["/portal", "/portal/report", "/portal/projects", "/portal/hours"]);
  expect(tabs.querySelector('[data-testid="tab-portalHours"]')).not.toBeNull();
  expect(tabs.querySelector('[data-testid="tab-profile"]')).not.toBeNull();
  expect(tabs.textContent).not.toMatch(/€|EUR|nav\.(myPay|money|myPayslips)/);
});

test("Worker on /portal/hours: only Часове is active, not Днес (/portal is exact)", () => {
  const tabs = tabsAs("Worker", "/portal/hours");
  const active = [...tabs.querySelectorAll("a")].filter((a) => a.className.includes("text-primary"))
    .map((a) => a.getAttribute("href"));
  expect(active).toEqual(["/portal/hours"]);
});

test("Technician has the same portal tabs", () => {
  expect(hrefs(tabsAs("Technician"))).toEqual(["/portal", "/portal/report", "/portal/projects", "/portal/hours"]);
});

test("the manager has the portal board; the Driver has the WP-06 portal tabs", () => {
  expect(hrefs(tabsAs("Driver"))).toEqual(["/portal/driver", "/portal/driver/pool", "/portal/trip", "/portal/driver/invoices"]);
  for (const role of ["Admin", "Owner", "SiteManager"]) {
    expect(hrefs(tabsAs(role, "/"))).toEqual(["/portal", "/portal/projects", "/portal/people", "/portal/check"]);
  }
});
