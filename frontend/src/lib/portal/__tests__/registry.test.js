// RC90 WP-02 — the portal registry: tiles per role, anchors for the other packages, no money.
import fs from "fs";
import path from "path";
import { fieldHome, PORTAL, PORTAL_TILES, portalKind, QUICK_LINKS, quickLink, routeExists, screenKey, tilesFor } from "@/lib/portal/registry";
import { ROUTE_TEMPLATES } from "@/lib/analytics";
import { tBg } from "@/pages/portal/testKit";

const src = (...p) => fs.readFileSync(path.join(__dirname, "../../..", ...p), "utf8");
const labels = (role) => tilesFor(role).map((x) => tBg(x.labelKey));

test("the worker, the technician and the manager get their own tiles (Р190, Р192)", () => {
  expect(labels("Worker")).toEqual(expect.arrayContaining(["Отчет", "Проекти", "Часове", "Инструменти"]));
  expect(labels("Worker")).not.toEqual(expect.arrayContaining(["Екип"]));
  expect(labels("Technician")).toEqual(expect.arrayContaining(["Отчет", "Екип", "Проекти", "Часове"]));
  for (const role of ["Owner", "Admin", "SiteManager"]) {
    expect(labels(role)[0]).toBe("Управление");
    expect(labels(role)).toEqual(expect.arrayContaining(["Проверка", "Хора", "Статистика", "Проекти"]));
  }
  expect(labels("Accountant")).toEqual(["Проверка", "Часове"]);
  expect(labels("Viewer")).toEqual(["Часове"]);
  expect(portalKind(undefined)).toBe("other");
});

test("requests, deliveries, the car and the driver's day are where the server lets the role in", () => {
  const all = [...ROUTE_TEMPLATES, "/portal/car"];
  const has = (role, to) => tilesFor(role, { templates: all }).some((x) => x.to === to);
  const who = (to) => ["Worker", "Technician", "Driver", "SiteManager", "Admin", "Owner", "Accountant"].filter((r) => has(r, to));
  expect(who("/portal/requests")).toEqual(["Worker", "Technician", "SiteManager", "Admin", "Owner"]);
  expect(who("/portal/delivery")).toEqual(["Technician", "SiteManager", "Admin", "Owner"]);
  expect(who("/portal/car")).toEqual(["Technician", "Driver", "SiteManager", "Admin", "Owner"]);
  expect(who("/portal/driver")).toEqual(["Driver"]);
  expect(who("/portal/problem")).toEqual(["Worker", "Technician", "Driver", "SiteManager", "Admin", "Owner"]);
  // the same roles as the server's constants
  const server = src("..", "..", "backend", "app", "services", "deliveries", "constants.py");
  expect(server).toContain('CREATOR_ROLES = ("Owner", "Admin", "SiteManager", "Technician", "Worker")');
  expect(server).toContain('ACCEPTOR_ROLES = ("Owner", "Admin", "SiteManager", "Technician")');
});

test("after the login the driver lands on his day, the worker and the technician on the portal", () => {
  expect(["Driver", "Worker", "Technician", "Viewer"].map(fieldHome)).toEqual(["/portal/driver", "/portal", "/portal", "/tech"]);
  expect(src("App.js")).toContain("<Navigate to={fieldHome(user.role)} replace />");
});

test("no tile speaks of money or salary for a field role (Р182)", () => {
  for (const role of ["Worker", "Technician", "Driver"]) {
    // „Подотчет“ is the person's own accountable account — allowed by Р194
    for (const tile of tilesFor(role).filter((x) => x.to !== "/portal/money")) expect(`${tile.to} ${tBg(tile.labelKey)}`).not.toMatch(/money|pay|finance|пари|заплат|€/i);
  }
});

test("a tile of another package appears only when its screen is registered", () => {
  expect(tilesFor("Worker").map((x) => x.to)).not.toContain("/portal/receipts-not-there");
  const withReceipts = [...ROUTE_TEMPLATES, "/portal/receipts"];
  expect(tilesFor("Worker", { templates: withReceipts }).map((x) => x.to)).toContain("/portal/receipts");
  expect(tilesFor("Worker", { templates: ROUTE_TEMPLATES.filter((p) => p !== "/portal/receipts") }).map((x) => x.to)).not.toContain("/portal/receipts");
});

test("every label and every screen name exists in Bulgarian", () => {
  for (const tile of PORTAL_TILES) expect(tBg(tile.labelKey)).not.toBe(tile.labelKey);
  const paths = [...Object.values(PORTAL).filter((p) => typeof p === "string"), PORTAL.project("p1"), "/tech", "/elsewhere"];
  for (const p of paths) expect(tBg(screenKey(p))).not.toBe(screenKey(p));
  expect(tBg(screenKey("/portal/projects/p1"))).toBe("Обект");
});

test("the WP-02 addresses are real routes in App.js", () => {
  const app = src("App.js");
  for (const p of [...Object.values(PORTAL).filter((x) => typeof x === "string"), "/portal/projects/:projectId"]) {
    expect(app).toContain(`path="${p}"`);
    expect(routeExists(p)).toBe(true);
  }
  expect(app).toContain('path="/portal/*"');
});

test("the four former „Идва скоро“ buttons open portal addresses and carry the object", () => {
  expect(Object.keys(QUICK_LINKS)).toEqual(["invoice", "trip", "waste", "problem"]);
  for (const to of Object.values(QUICK_LINKS)) expect(to.startsWith("/portal/")).toBe(true);
  expect(quickLink("invoice", "p 1")).toBe("/portal/receipts/new?project_id=p%201");
  expect(quickLink("waste", "p1")).toBe("/portal/requests/new?kind=waste&project_id=p1");
  expect(quickLink("problem")).toBe("/portal/problem");
  const dash = src("pages", "TechnicianDashboard.js");
  expect(dash).not.toMatch(/Идва скоро|my-money|Моите пари|photo-invoice/);
  for (const k of Object.keys(QUICK_LINKS)) expect(dash).toContain(`quickLink("${k}"`);
});

test("the anchors of WP-06, WP-08 and WP-16 are there once each, in order", () => {
  const found = [...src("lib", "portal", "registry.js").matchAll(/^\/\/ === RC90 WP-(\d{2}) PORTAL (BEGIN|END) ===$/gm)].map((m) => `${m[1]}:${m[2]}`);
  expect(found).toEqual(["06:BEGIN", "06:END", "08:BEGIN", "08:END", "16:BEGIN", "16:END"]);
});

test("every wp02.* key used by the screens has Bulgarian and English text", () => {
  const read = (lang) => JSON.parse(src("i18n", "parts", `wp-02.${lang}.json`));
  const has = (dict, key) => typeof key.split(".").reduce((o, k) => (o ? o[k] : undefined), dict) === "string";
  const files = [...fs.readdirSync(path.join(__dirname, "../../../pages/portal")).filter((f) => f.endsWith(".js")).map((f) => `pages/portal/${f}`),
    "lib/portal/api.js", "lib/portal/registry.js", "lib/portal/navigation.js", "pages/MyDayPage.js"];
  const used = new Set(files.flatMap((f) => [...src(f).matchAll(/["'`](wp02\.[A-Za-z0-9_.]+[A-Za-z0-9])["'`]/g)].map((m) => m[1])));
  expect(used.size).toBeGreaterThan(80);
  for (const lang of ["bg", "en"]) expect([lang, [...used].filter((k) => !has(read(lang), k))]).toEqual([lang, []]);
});

test("no clock, no old report routes and no amounts in the portal and on „Моят ден“ (Р101, Р182, BOT5-02)", () => {
  const dir = path.join(__dirname, "../../../pages/portal");
  const own = fs.readdirSync(dir).filter((f) => f.endsWith(".js") && f !== "testKit.js").map((f) => `pages/portal/${f}`);
  for (const f of [...own, "lib/portal/api.js", "pages/MyDayPage.js"]) {
    const code = src(f).replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, "");
    expect(`${f}: ${(code.match(/work-sessions|work-reports|labor_cost|total_cost|labor_value|hourly_rate|rate_snapshot|€|EUR/g) || []).join()}`).toBe(`${f}: `);
  }
});
