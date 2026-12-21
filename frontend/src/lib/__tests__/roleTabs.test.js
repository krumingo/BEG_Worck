/**
 * RC90 WP-01 — lib/roleTabs.js: one registry of the phone tabs per role.
 * The Worker sees Днес / Отчет / Часове / Инструменти (+ profile) — master plan WP-01;
 * a role no block names keeps its legacy set; the package blocks are intact.
 */
import fs from "fs";
import path from "path";
import { roleTabsFor, rolesWithPortalTabs, ROLE_TAB_LAYERS, MAX_TABS } from "@/lib/roleTabs";
import bg from "@/i18n/bg.json";
import wp01bg from "@/i18n/parts/wp-01.bg.json";
import { mergeDeep } from "@/i18n/parts";

const LEGACY = [{ to: "/my-day", labelKey: "nav.requests" }, { to: "/profile", labelKey: "nav.profile" }];
const paths = (tabs) => tabs.map((t) => t.to);

test("Worker: Днес / Отчет / Часове / Инструменти and the profile sheet", () => {
  const tabs = roleTabsFor("Worker", LEGACY);
  expect(paths(tabs)).toEqual(["/my-day", "/tech", "/tech/my-money", "/tech/tools", "/profile"]);
  expect(tabs.map((t) => t.labelKey)).toEqual(
    ["nav.portalToday", "nav.portalReport", "nav.portalHours", "nav.portalTools", "nav.profile"]);
  expect(tabs.find((t) => t.to === "/tech").end).toBe(true);
  for (const t of tabs) expect(typeof t.icon === "function" || typeof t.icon === "object").toBe(true);
});

test("every label of the Worker tabs exists in Bulgarian (base + part)", () => {
  const merged = mergeDeep(bg, wp01bg);
  const get = (key) => key.split(".").reduce((o, k) => (o ? o[k] : undefined), merged);
  for (const t of roleTabsFor("Worker", [])) expect(typeof get(t.labelKey)).toBe("string");
  expect(get("nav.portalHours")).toBe("Часове");
});

test.each(["Technician", "Admin", "Owner", "SiteManager", "Accountant", "Warehousekeeper", "Viewer"])(
  "%s keeps its legacy tabs untouched", (role) => {
    expect(roleTabsFor(role, LEGACY)).toBe(LEGACY);
  });

test("Driver (WP-06, Р192): Днес / Свободни / Курс / Фактури and the profile sheet", () => {
  const tabs = roleTabsFor("Driver", LEGACY);
  expect(paths(tabs)).toEqual(["/portal/driver", "/portal/driver/pool", "/portal/trip", "/portal/driver/invoices", "/profile"]);
  expect(tabs[0].end).toBe(true);
});

test("no role, unknown role or bad legacy input → legacy / empty", () => {
  expect(roleTabsFor(undefined, LEGACY)).toBe(LEGACY);
  expect(roleTabsFor("Nobody", LEGACY)).toBe(LEGACY);
  expect(roleTabsFor("Nobody", null)).toEqual([]);
});

test("rules: replace, remove, add (same path replaces in place), applied layer by layer", () => {
  const layers = [
    ["A", { R: { replace: [{ to: "/a" }, { to: "/b" }] } }],
    ["B", { R: { remove: ["/a"], add: [{ to: "/c" }, { to: "/b", labelKey: "x" }] } }],
  ];
  const out = roleTabsFor("R", LEGACY, layers);
  expect(out).toEqual([{ to: "/b", labelKey: "x" }, { to: "/c" }]);
  expect(rolesWithPortalTabs(layers)).toEqual(["R"]);
});

test("every role a layer names fits the bar (≤ 5 tabs) and has unique paths", () => {
  for (const role of rolesWithPortalTabs()) {
    const tabs = roleTabsFor(role, LEGACY);
    expect(tabs.length).toBeLessThanOrEqual(MAX_TABS);
    expect(new Set(paths(tabs)).size).toBe(tabs.length);
    for (const t of tabs) expect(t.to.startsWith("/") && typeof t.labelKey === "string").toBe(true);
  }
});

test("the package blocks are intact: WP-01, WP-02, WP-06, WP-08 once each, in order", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "roleTabs.js"), "utf8");
  const anchors = [...src.matchAll(/^\/\/ === RC90 WP-(\d{2}) ROLE_TABS (BEGIN|END) ===$/gm)]
    .map((m) => `${m[1]}:${m[2]}`);
  expect(anchors).toEqual(["01:BEGIN", "01:END", "02:BEGIN", "02:END", "06:BEGIN", "06:END", "08:BEGIN", "08:END"]);
  expect(ROLE_TAB_LAYERS.map(([wp]) => wp)).toEqual(["WP-01", "WP-02", "WP-06", "WP-08"]);
});
