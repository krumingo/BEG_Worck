/**
 * RC90 WP-02 — the field portal registry: who gets which home screen and which big tiles
 * (FLOW-037, Р182, Р190, Р192). ONE list, so WP-06 (driver, requests), WP-08 (receipts) and
 * WP-16 (problem) hang their tiles here without touching the screens.
 *
 * Rules of the file (same as lib/roleTabs.js and docs/ops/RC90_ANCHORS.md): a package writes
 * ONLY between its own "RC90 WP-NN PORTAL" lines; lib/portal/__tests__/registry.test.js
 * checks the blocks. The addresses are agreed in the shared note wp-02-paths.md.
 *
 * A tile is { to, icon, labelKey, roles: kind[], tone?, wide? }:
 *   roles — portal kinds: worker | technician | driver | manager | office (portalKind below);
 *   to    — a portal or an existing address. A tile of another package is shown only when its
 *           screen is registered (its path is in lib/analytics.js ROUTE_TEMPLATES, which the
 *           package must fill for every new <Route>), so nobody lands on an empty screen.
 * Nothing here grants access; the server decides.
 */
import {
  AlertTriangle, BarChart3, Building2, CalendarX, Car, ClipboardCheck, ClipboardPen, Clock, HardHat, LayoutDashboard,
  Package, Receipt, Truck, Users, Wrench, Zap, ClipboardList, Route as RouteIcon, Wallet
} from "lucide-react";
import { ROUTE_TEMPLATES } from "@/lib/analytics";

const KINDS = {
  Worker: "worker", Technician: "technician", Driver: "driver",
  Owner: "manager", Admin: "manager", SiteManager: "manager", Accountant: "office",
};
/** The portal view of a role (Р182: three views + the driver, Р186). Others: only their own hours. */
export function portalKind(role) {
  return Object.prototype.hasOwnProperty.call(KINDS, role) ? KINDS[role] : "other";
}

// Who files / reviews (mirror of labor_report_service.py; the server decides).
export const TEAM_REPORT_ROLES = Object.freeze(["Technician", "SiteManager", "Admin", "Owner"]);
export const APPROVER_ROLES = Object.freeze(["Admin", "Owner", "SiteManager"]);
export const LATE_CONFIRM_ROLES = Object.freeze(["Admin", "Owner", "Accountant"]);
export const REPORT_ROLES = Object.freeze(["Worker", "Technician", "Driver", "SiteManager", "Admin", "Owner"]);
/** ⚡ „Управление“ (Р190): the technician and the manager. */
export const MANAGEMENT_ROLES = Object.freeze(["Technician", "SiteManager", "Admin", "Owner"]);
export const MANAGER_ROLES = Object.freeze(["Admin", "Owner", "SiteManager"]);

// ── the addresses of the WP-02 screens ──────────────────────────────────────────────────
export const PORTAL = Object.freeze({
  home: "/portal",
  report: "/portal/report",
  hours: "/portal/hours",
  team: "/portal/team",
  management: "/portal/management",
  projects: "/portal/projects",
  project: (id) => `/portal/projects/${encodeURIComponent(id)}`,
  check: "/portal/check",
  stats: "/portal/stats",
  people: "/portal/people",
});

// The name of a screen for the bar „‹ Назад — към <екран>“ (Р191).
const TITLES = [
  [/^\/portal\/?$/, "home"], [/^\/portal\/driver\/?$/, "home"], [/^\/portal\/report/, "report"], [/^\/portal\/hours/, "hours"],
  [/^\/portal\/team/, "team"], [/^\/portal\/management/, "management"],
  [/^\/portal\/projects\/[^/]+/, "project"], [/^\/portal\/projects/, "projects"],
  [/^\/portal\/check/, "check"], [/^\/portal\/stats/, "stats"], [/^\/portal\/people/, "people"],
];
export function screenKey(path) {
  if (/^\/tech\/?$/.test(String(path || ""))) return "wp02.tile.panel";
  const hit = TITLES.find(([re]) => re.test(String(path || "")));
  return hit ? `wp02.screen.${hit[1]}` : "wp02.screen.previous";
}

const WP02_TILES = [
  // Работник / Техник / Шофьор — своят ден
  { to: PORTAL.report, icon: ClipboardPen, labelKey: "wp02.tile.report", roles: ["worker", "technician"], tone: "primary", wide: true },
  { to: PORTAL.team, icon: HardHat, labelKey: "wp02.tile.team", roles: ["technician"], tone: "primary", wide: true },
  // Управител — Р190(5): ⚡ е най-отгоре
  { to: PORTAL.management, icon: Zap, labelKey: "wp02.tile.management", roles: ["manager"], tone: "primary", wide: true },
  { to: PORTAL.check, icon: ClipboardCheck, labelKey: "wp02.tile.check", roles: ["manager", "office"], badge: "check" },
  { to: PORTAL.people, icon: Users, labelKey: "wp02.tile.people", roles: ["manager"], badge: "people" },
  { to: PORTAL.projects, icon: Building2, labelKey: "wp02.tile.projects", roles: ["worker", "technician", "driver", "manager"] },
  { to: PORTAL.stats, icon: BarChart3, labelKey: "wp02.tile.stats", roles: ["manager"] },
  { to: PORTAL.hours, icon: Clock, labelKey: "wp02.tile.hours", roles: ["worker", "technician", "driver", "office", "other"] },
  { to: PORTAL.team, icon: HardHat, labelKey: "wp02.tile.team", roles: ["manager"] },
  { to: "/tech/tools", icon: Wrench, labelKey: "wp02.tile.tools", roles: ["worker", "technician", "driver"] },
  { to: "/my-day", icon: CalendarX, labelKey: "wp02.tile.absence", roles: ["worker", "technician", "driver"] },
  { to: "/tech?panel=1", icon: ClipboardList, labelKey: "wp02.tile.panel", roles: ["technician"] },
  { to: "/", icon: LayoutDashboard, labelKey: "wp02.tile.office", roles: ["manager"] },
];
// Roles whose phone opens on the portal home instead of the old /tech panel.
const WP02_HOME_ROLES = ["Worker", "Technician"];

// === RC90 WP-06 PORTAL BEGIN ===
export const DRIVER_HOME = "/portal/driver";       // „Днес“ of the driver (Р192)
const WP06_TILES = [
  { to: DRIVER_HOME, icon: RouteIcon, labelKey: "wp02.tile.trip", roles: ["driver"], tone: "primary", wide: true },
  // who may do it: backend/app/services/deliveries/constants.py — CREATOR_ROLES (never the
  // driver) and ACCEPTOR_ROLES (never the worker or the driver, Р186)
  { to: "/portal/requests", icon: Package, labelKey: "wp02.tile.requests", roles: ["worker", "technician", "manager"] },
  { to: "/portal/delivery", icon: Truck, labelKey: "wp02.tile.delivery", roles: ["technician", "manager"] },
];
const WP06_HOME_ROLES = [];
// === RC90 WP-06 PORTAL END ===

// === RC90 WP-08 PORTAL BEGIN ===
const WP08_TILES = [
  { to: "/portal/receipts", icon: Receipt, labelKey: "wp02.tile.receipts", roles: ["worker", "technician", "driver"] },
  { to: "/portal/receipts/checks", icon: ClipboardCheck, labelKey: "wp02.tile.receiptChecks", roles: ["technician"] },
  // the person's OWN accountable account — the one exception of Р182 (Р194)
  { to: "/portal/money", icon: Wallet, labelKey: "wp02.tile.accountable", roles: ["worker", "technician", "driver", "manager"] },
];
// === RC90 WP-08 PORTAL END ===

// === RC90 WP-16 PORTAL BEGIN ===
const WP16_TILES = [
  { to: "/portal/problem", icon: AlertTriangle, labelKey: "wp16.tile", roles: ["worker", "technician", "driver", "manager"], badge: "alarms" },
];
// === RC90 WP-16 PORTAL END ===

// WP-11 „Колата“ (Р193): the card shows as soon as WP-11 registers its /portal/car route.
const WP11_TILES = [
  { to: "/portal/car", icon: Car, labelKey: "wp02.tile.car", roles: ["technician", "driver", "manager"] },
];

export const PORTAL_TILES = Object.freeze([...WP02_TILES, ...WP06_TILES, ...WP08_TILES, ...WP16_TILES, ...WP11_TILES]);
export const PORTAL_HOME_ROLES = Object.freeze([...WP02_HOME_ROLES, ...WP06_HOME_ROLES]);

/** Where a field role lands after the login (App.js RoleLanding, /tech without ?panel). */
export function fieldHome(role) {
  if (role === "Driver") return DRIVER_HOME;
  return PORTAL_HOME_ROLES.includes(role) ? PORTAL.home : "/tech";
}

const pathOnly = (to) => String(to || "").split("?")[0];
/** Is there a screen on this address in this build? */
export function routeExists(to, templates = ROUTE_TEMPLATES) {
  return templates.includes(pathOnly(to));
}
/** The tiles of a role, only those with a real screen behind them. */
export function tilesFor(role, { tiles = PORTAL_TILES, templates = ROUTE_TEMPLATES } = {}) {
  const kind = portalKind(role);
  return tiles.filter((tile) => tile.roles.includes(kind) && routeExists(tile.to, templates));
}

// ── the four buttons that said „Идва скоро“ on /tech (BOT1-13) ──────────────────────────
// Each opens the screen of its package; until that package is merged /portal/* answers with
// an honest "not ready" screen (pages/portal/NotReadyPage.js).
export const QUICK_LINKS = Object.freeze({
  invoice: "/portal/receipts/new",                 // WP-08 „📷 Снимай фактура“
  trip: "/portal/requests/new?kind=trip",          // WP-06 „Заявка за курс“
  waste: "/portal/requests/new?kind=waste",        // WP-06 „Извозване отпадък“
  problem: "/portal/problem",                      // WP-16 „⚠️ Проблем“
});
export function quickLink(name, projectId) {
  const to = QUICK_LINKS[name];
  if (!projectId) return to;
  return `${to}${to.includes("?") ? "&" : "?"}project_id=${encodeURIComponent(projectId)}`;
}
