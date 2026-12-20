// BOT-5 (RC90) — which menu entries does each role see?  Code-level, no browser, no React.
//
// Reads the REAL source of frontend/src/components/DashboardLayout.js (the arrays NAV_GROUPS,
// WORKER_NAV, TECHNICIAN_TABS, DRIVER_TABS, ADMIN_TABS, PROFILE_MENU), lib/roleTabs.js (the RC90
// tab layers) and the JSON mirrors (screenAccess.json, masterDataAccess.json,
// warehouseCanonicalAccess.json), and re-applies the filters of DashboardLayout's render
// function (the lines `getGroups`, `workerNav`, `visibleMobileTabs`) for the 9 roles.
// The filters are COPIED here: if DashboardLayout.js changes them, this file must follow
// (BOT5 limitation, written in docs/qa/rc90/BOT-5.md).
//
// usage: node rc90_bot5_menu_eval.js <frontend/src dir>  → JSON on stdout
const fs = require("fs");
const path = require("path");

const SRC = process.argv[2];
const read = (p) => fs.readFileSync(path.join(SRC, p), "utf8");

function sliceLiteral(src, startMarker, open, close) {
  const at = src.indexOf(startMarker);
  if (at < 0) throw new Error("marker not found: " + startMarker);
  let i = src.indexOf(open, at + startMarker.length - 1);
  let depth = 0, out = "", inStr = null, inLine = false, inBlock = false;
  for (let k = i; k < src.length; k++) {
    const ch = src[k], nx = src[k + 1];
    out += ch;
    if (inLine) { if (ch === "\n") inLine = false; continue; }
    if (inBlock) { if (ch === "*" && nx === "/") { inBlock = false; out += "/"; k++; } continue; }
    if (inStr) { if (ch === "\\") { out += nx; k++; } else if (ch === inStr) inStr = null; continue; }
    if (ch === "/" && nx === "/") { inLine = true; continue; }
    if (ch === "/" && nx === "*") { inBlock = true; continue; }
    if (ch === '"' || ch === "'" || ch === "`") { inStr = ch; continue; }
    if (ch === open) depth++;
    if (ch === close) { depth--; if (depth === 0) return out; }
  }
  throw new Error("unbalanced literal after " + startMarker);
}

// every unknown identifier (icons, ...) evaluates to its own name
function evalLiteral(text, extra) {
  const scope = new Proxy(Object.assign({}, extra || {}), {
    has: () => true,
    get: (t, k) => (k === Symbol.unscopables ? undefined : (k in t ? t[k] : String(k))),
  });
  // eslint-disable-next-line no-new-func
  return new Function("scope", "with (scope) { return (" + text + "); }")(scope);
}

const layout = read("components/DashboardLayout.js");
const roleTabsSrc = read("lib/roleTabs.js");
const fin = read("lib/financeAccess.js");
const listOf = (name) => JSON.parse(fin.match(new RegExp("export const " + name + " = (\\[[^\\]]*\\])"))[1]);
const FINANCE_ROLES = listOf("FINANCE_ROLES");
const FIELD_ROLES = listOf("FIELD_ROLES");

const NAV_GROUPS = evalLiteral(sliceLiteral(layout, "const NAV_GROUPS = [", "[", "]"));
const WORKER_NAV = evalLiteral(sliceLiteral(layout, "const WORKER_NAV = [", "[", "]"));
const TECHNICIAN_TABS = evalLiteral(sliceLiteral(layout, "const TECHNICIAN_TABS = [", "[", "]"));
const DRIVER_TABS = evalLiteral(sliceLiteral(layout, "const DRIVER_TABS = [", "[", "]"));
const ADMIN_TABS = evalLiteral(sliceLiteral(layout, "const ADMIN_TABS = [", "[", "]"));
const PROFILE_MENU = evalLiteral(sliceLiteral(layout, "const PROFILE_MENU = [", "[", "]"));
const MASTER_DATA_NAV_ITEM = evalLiteral(sliceLiteral(layout, "const MASTER_DATA_NAV_ITEM = {", "{", "}"));
const CANONICAL_WAREHOUSE_NAV_ITEM = evalLiteral(sliceLiteral(layout, "const CANONICAL_WAREHOUSE_NAV_ITEM = {", "{", "}"));
const MATERIAL_MATCHING_NAV_ITEM = evalLiteral(sliceLiteral(layout, "const MATERIAL_MATCHING_NAV_ITEM = {", "{", "}"));
const ADMIN_ROLES = JSON.parse(read("App.js").match(/const ADMIN_ROLES = (\[[^\]]*\])/)[1]);

// roleTabs.js: layers WP01..WP08
const layers = [];
for (const wp of ["WP01", "WP02", "WP06", "WP08"]) {
  layers.push([wp, evalLiteral(sliceLiteral(roleTabsSrc, "const " + wp + " = {", "{", "}"))]);
}
const own = (o, k) => o != null && Object.prototype.hasOwnProperty.call(o, k);
function applyRule(tabs, rule) {
  let out = Array.isArray(rule.replace) ? rule.replace.slice() : tabs.slice();
  if (Array.isArray(rule.remove)) out = out.filter((t) => !rule.remove.includes(t.to));
  if (Array.isArray(rule.add)) for (const tab of rule.add) {
    const i = out.findIndex((t) => t.to === tab.to); if (i >= 0) out[i] = tab; else out.push(tab);
  }
  return out;
}
function roleTabsFor(role, legacy) {
  let tabs = legacy;
  for (const [, layer] of layers) if (own(layer, role)) tabs = applyRule(tabs, layer[role]);
  return tabs;
}
function getTabsForRole(role) {
  switch (role) {
    case "Technician": case "Worker": case "Warehousekeeper": return TECHNICIAN_TABS;
    case "Driver": return DRIVER_TABS;
    default: return ADMIN_TABS;
  }
}

// screenAccess / masterDataAccess / warehouseCanonicalAccess mirrors
const access = JSON.parse(read("lib/screenAccess.json"));
const md = JSON.parse(read("lib/masterDataAccess.json"));
const wh = JSON.parse(read("lib/warehouseCanonicalAccess.json"));
const canonical = (map, role) => (own(map.legacy_role_map, role) ? map.legacy_role_map[role] : role);
const mdActions = (role) => new Set(md.role_actions[canonical(md, role)] || []);
const whActions = (role) => new Set(wh.role_actions[canonical(wh, role)] || []);
const canReadMasterData = (role) => mdActions(role).has("master_data.pending.read");
const canOpenCanonicalWarehouse = (role) =>
  whActions(role).has("warehouse.read_stock") || whActions(role).has("warehouse.read_history")
  || (wh.central_stock_read_roles || []).includes(canonical(wh, role))
  || (wh.price_history_roles || []).includes(canonical(wh, role));
const canSubmitAssetIntake = (role, intake) => {
  if (access.asset_intake.always.includes(role)) return true;
  const key = access.asset_intake.by_setting[role];
  return !!(key && intake && intake[key]);
};
function canSeeNavPath(p, role, ctx) {
  if (!own(access.nav_paths, p)) return true;
  const rule = access.nav_paths[p];
  if (rule === "asset_intake") return canSubmitAssetIntake(role, ctx.intakeRoles);
  return access.rules[rule].roles.includes(role);
}

const ROLES = ["Owner", "Admin", "SiteManager", "Technician", "Worker", "Accountant",
               "Warehousekeeper", "Driver", "Viewer"];
// the asset-intake company setting: both on (the most open case) — what the screen can show
const INTAKE = { technician: true, site_manager: true };
const out = { admin_roles: ADMIN_ROLES, finance_roles: FINANCE_ROLES, field_roles: FIELD_ROLES, roles: {} };
for (const role of ROLES) {
  const navAllowed = (item) => canSeeNavPath(item.to, role, { intakeRoles: INTAKE });
  const isAdmin = ADMIN_ROLES.includes(role);
  const seesFinance = FINANCE_ROLES.includes(role);
  let desktop = [];
  if (isAdmin) {
    for (const g of NAV_GROUPS.filter((g) => seesFinance || !g.finance)) {
      if (g.standalone) { desktop.push({ to: g.to, labelKey: g.labelKey, group: g.id }); continue; }
      for (const c of (g.children || [])) {
        if ((seesFinance || !c.finance) && (!c.ownerAdminOnly || ["Owner", "Admin"].includes(role)) && navAllowed(c))
          desktop.push({ to: c.to, labelKey: c.labelKey, group: g.id });
      }
    }
  } else {
    desktop = WORKER_NAV.filter(navAllowed).map((i) => ({ to: i.to, labelKey: i.labelKey, group: "worker_nav" }));
    if (canReadMasterData(role)) desktop.push({ to: MASTER_DATA_NAV_ITEM.to, labelKey: MASTER_DATA_NAV_ITEM.labelKey, group: "worker_nav" });
    if (canOpenCanonicalWarehouse(role)) desktop.push({ to: CANONICAL_WAREHOUSE_NAV_ITEM.to, labelKey: CANONICAL_WAREHOUSE_NAV_ITEM.labelKey, group: "worker_nav" });
    if (role === "Technician") desktop.push({ to: MATERIAL_MATCHING_NAV_ITEM.to, labelKey: MATERIAL_MATCHING_NAV_ITEM.labelKey, group: "worker_nav" });
  }
  const tabs = roleTabsFor(role, getTabsForRole(role)).filter(navAllowed)
    .map((t) => ({ to: t.to, labelKey: t.labelKey }));
  const profile = PROFILE_MENU.filter((i) => i.to && (i.to !== "/my-payslips" || ["Admin", "Owner", "SiteManager", "Accountant"].includes(role)))
    .map((i) => ({ to: i.to, labelKey: i.labelKey }));
  out.roles[role] = {
    desktop, mobile_tabs: tabs, profile_menu: profile,
    can_read_master_data: canReadMasterData(role), can_open_canonical_warehouse: canOpenCanonicalWarehouse(role),
  };
}
process.stdout.write(JSON.stringify(out));
