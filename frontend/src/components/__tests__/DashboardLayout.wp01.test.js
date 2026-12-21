/**
 * RC90 WP-01 — the phone tabs come from lib/roleTabs.js through the TABS block of
 * DashboardLayout: the Worker gets Днес / Отчет / Часове / Инструменти (+ profile) and no
 * money entry; every other role keeps its old tabs.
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
  expect(hrefs(tabs)).toEqual(["/my-day", "/tech", "/tech/my-money", "/tech/tools"]);
  expect(tabs.querySelector('[data-testid="tab-portalHours"]')).not.toBeNull();
  expect(tabs.querySelector('[data-testid="tab-profile"]')).not.toBeNull();
  expect(tabs.textContent).not.toMatch(/€|EUR|nav\.(myPay|money|myPayslips)/);
});

test("Worker on /tech/tools: only Инструменти is active, not Отчет (/tech is exact)", () => {
  const tabs = tabsAs("Worker", "/tech/tools");
  const active = [...tabs.querySelectorAll("a")].filter((a) => a.className.includes("text-primary"))
    .map((a) => a.getAttribute("href"));
  expect(active).toEqual(["/tech/tools"]);
});

test("Technician keeps the old tabs (the portal is WP-02)", () => {
  expect(hrefs(tabsAs("Technician"))).toEqual(["/my-day", "/attendance-history"]);
});

test("Driver has the WP-06 portal tabs, Admin keeps the old ones", () => {
  expect(hrefs(tabsAs("Driver"))).toEqual(["/portal/driver", "/portal/driver/pool", "/portal/trip", "/portal/driver/invoices"]);
  expect(hrefs(tabsAs("Admin", "/"))).toEqual(["/", "/review-reports", "/attendance-history"]);
});
