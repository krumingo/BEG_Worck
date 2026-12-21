/**
 * RC90 WP-01 — the bottom tabs of the phone, per role. ONE registry.
 *
 * Canon: FLOW-037 (role portal: Работник / Техник / Шофьор / Управител), Р182 ("пари вижда
 * само управителят" — a field role has "Часове", never "Пари"), master plan WP-01 (the Worker
 * sees Днес / Отчет / Часове / Инструменти and no amount in € anywhere).
 *
 * How it is used: components/DashboardLayout.js (block "RC90 WP-01 TABS") calls
 *   roleTabsFor(role, legacyTabs)
 * where legacyTabs is the old set of getTabsForRole(); a role no layer touches keeps it
 * byte-for-byte. lib/screenAccess.js (canSeeNavPath) still filters every tab afterwards —
 * nothing here grants access; the server decides.
 *
 * Layers (applied in this order; each is { [role]: rule }):
 *   WP-01  the Worker (this package)
 *   WP-02  portal screens: Работник, Техник, Управител (pages/portal/)
 *   WP-06  portal: Шофьор, заявки, доставки
 *   WP-08  portal: бонове и подотчетни пари
 * A rule is { replace?: Tab[], add?: Tab[], remove?: string[] }:
 *   replace — the role's whole set becomes this list;
 *   remove  — drop the tabs with these paths;
 *   add     — append (a tab whose path is already there replaces it in place).
 * A Tab is { to, icon, labelKey, end? }: `to` must be a route in App.js (the path "/profile"
 * opens the profile sheet), `labelKey` an i18n key in the package's own
 * frontend/src/i18n/parts/wp-NN.{bg,en}.json, `end: true` = active on the exact path only.
 * The bar sets data-testid="tab-<second part of labelKey>". At most 5 tabs fit the bar.
 *
 * Each package writes ONLY inside its own block below (same rule as docs/ops/RC90_ANCHORS.md);
 * src/lib/__tests__/roleTabs.test.js checks the blocks, the rule shapes and the 5-tab limit.
 */
import { Sun, ClipboardPen, Clock, Wrench, User } from "lucide-react";

// === RC90 WP-01 ROLE_TABS BEGIN ===
// The Worker (Работник, FLOW-002 К6): own day, own report, own hours, own tools. Today these
// are the existing screens; WP-02 re-points them to pages/portal/ in its own block.
//   Днес        /my-day       (MyDayPage)
//   Отчет       /tech         (the field report screen)
//   Часове      /tech/my-money (MyMoneyPage → hours only for a field role, Р182)
//   Инструменти /tech/tools   (MyToolsPage)
//   Профил      /profile      (the profile sheet: password, logout — kept from the old set)
const WP01 = {
  Worker: {
    replace: [
      { to: "/my-day", icon: Sun, labelKey: "nav.portalToday" },
      { to: "/tech", icon: ClipboardPen, labelKey: "nav.portalReport", end: true },
      { to: "/tech/my-money", icon: Clock, labelKey: "nav.portalHours" },
      { to: "/tech/tools", icon: Wrench, labelKey: "nav.portalTools" },
      { to: "/profile", icon: User, labelKey: "nav.profile" },   // the profile sheet (logout)
    ],
  },
};
// === RC90 WP-01 ROLE_TABS END ===

// === RC90 WP-02 ROLE_TABS BEGIN ===
// FLOW-037, Р192: Днес · Отчет · Проекти · Часове for the worker and the technician (the chat
// tab comes after the test, Р200 В7); Табло · Проекти · Хора · Проверка for the manager — the
// other screens are tiles of the home screen (lib/portal/registry.js). The profile sheet keeps
// the logout. A tab press starts a new path (Р191).
import { Building2, ClipboardCheck, LayoutDashboard, Users } from "lucide-react";

const PROFILE_TAB = { to: "/profile", icon: User, labelKey: "nav.profile" };
const PROJECTS_TAB = { to: "/portal/projects", icon: Building2, labelKey: "nav.portalProjects" };
const FIELD_TABS = { replace: [
  { to: "/portal", icon: Sun, labelKey: "nav.portalToday", end: true },
  { to: "/portal/report", icon: ClipboardPen, labelKey: "nav.portalReport" },
  PROJECTS_TAB,
  { to: "/portal/hours", icon: Clock, labelKey: "nav.portalHours" },
  PROFILE_TAB,
] };
const MANAGER_TABS = { replace: [
  { to: "/portal", icon: LayoutDashboard, labelKey: "nav.portalBoard", end: true },
  PROJECTS_TAB,
  { to: "/portal/people", icon: Users, labelKey: "nav.portalPeople" },
  { to: "/portal/check", icon: ClipboardCheck, labelKey: "nav.portalCheck" },
  PROFILE_TAB,
] };
const WP02 = {
  Worker: FIELD_TABS, Technician: FIELD_TABS,
  Owner: MANAGER_TABS, Admin: MANAGER_TABS, SiteManager: MANAGER_TABS,
};
// === RC90 WP-02 ROLE_TABS END ===

// === RC90 WP-06 ROLE_TABS BEGIN ===
// The driver (Р192): Днес / Заявки (the free ones) / Моят курс / Фактури and the profile sheet
// (logout). "Часове" is a card on "Днес" (Р190) — there is no sixth place on the bar.
import { Hand, House, ReceiptText, Truck, UserRound } from "lucide-react";
const WP06 = {
  Driver: {
    replace: [
      { to: "/portal/driver", icon: House, labelKey: "nav.driverToday", end: true },
      { to: "/portal/driver/pool", icon: Hand, labelKey: "nav.driverPool" },
      { to: "/portal/trip", icon: Truck, labelKey: "nav.driverTrip" },
      { to: "/portal/driver/invoices", icon: ReceiptText, labelKey: "nav.driverInvoices" },
      { to: "/profile", icon: UserRound, labelKey: "nav.profile" },
    ],
  },
};
// === RC90 WP-06 ROLE_TABS END ===

// === RC90 WP-08 ROLE_TABS BEGIN ===
const WP08 = {};
// === RC90 WP-08 ROLE_TABS END ===

export const ROLE_TAB_LAYERS = Object.freeze([
  ["WP-01", WP01], ["WP-02", WP02], ["WP-06", WP06], ["WP-08", WP08],
]);
export const MAX_TABS = 5;

const own = (obj, key) => obj != null && Object.prototype.hasOwnProperty.call(obj, key);

function applyRule(tabs, rule) {
  let out = Array.isArray(rule.replace) ? rule.replace.slice() : tabs.slice();
  if (Array.isArray(rule.remove)) out = out.filter((t) => !rule.remove.includes(t.to));
  if (Array.isArray(rule.add)) {
    for (const tab of rule.add) {
      const i = out.findIndex((t) => t.to === tab.to);
      if (i >= 0) out[i] = tab; else out.push(tab);
    }
  }
  return out;
}

/** The tabs of `role`: the legacy set with every layer that names the role applied. */
export function roleTabsFor(role, legacyTabs = [], layers = ROLE_TAB_LAYERS) {
  let tabs = Array.isArray(legacyTabs) ? legacyTabs : [];
  if (typeof role !== "string") return tabs;
  for (const [, layer] of layers) {
    if (own(layer, role)) tabs = applyRule(tabs, layer[role]);
  }
  return tabs;
}

/** Roles that some layer changes (for tests and the docs). */
export function rolesWithPortalTabs(layers = ROLE_TAB_LAYERS) {
  return [...new Set(layers.flatMap(([, layer]) => Object.keys(layer)))].sort();
}
