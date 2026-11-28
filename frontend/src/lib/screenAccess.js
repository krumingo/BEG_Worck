/**
 * FIX-PERM-02 (R98, Krum 16.11.2026) — the screen and the server use ONE rule:
 * a menu item, tab or button is shown only when the server allows it.
 *
 * The backend decides; nothing here grants anything. screenAccess.json is a copy of
 * the server rules, each entry naming the backend function it mirrors, and
 * backend/tests/test_fix_perm_02_screen_access.py fails when a list drifts from it.
 * Same pattern as financeAccess.js / masterDataAccess.js.
 *
 * Found by the 8 role UI bots (docs/audit/BOT_RUN_2026-11-15/INTEGRATION_V2_2026-11-16):
 * menus and buttons the server answered with 403.
 */
import access from "./screenAccess.json";

const own = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

/** Roles of a static rule (see screenAccess.json "rules"). */
export function rolesFor(rule) {
  if (!own(access.rules, rule)) throw new Error(`unknown screen rule: ${rule}`);
  return access.rules[rule].roles;
}

export function allows(rule, role) {
  return typeof role === "string" && rolesFor(rule).includes(role);
}

// ── "Заскладяване" — mirror of backend/app/routes/assets_intake_pending.py::_can_submit
// Admin/Owner always; SiteManager when the company enabled "site_manager";
// Technician/Worker/Warehousekeeper when it enabled "technician"; everyone else never.
// `intakeRoles` is GET /settings/asset-intake-roles ({technician, site_manager}).

/** Does the answer for this role depend on the company setting (→ load it)? */
export function assetIntakeDependsOnSetting(role) {
  return typeof role === "string" && own(access.asset_intake.by_setting, role);
}

export function canSubmitAssetIntake(role, intakeRoles) {
  if (typeof role !== "string") return false;
  if (access.asset_intake.always.includes(role)) return true;
  if (!assetIntakeDependsOnSetting(role)) return false;
  const key = access.asset_intake.by_setting[role];
  return !!(intakeRoles && intakeRoles[key]);
}

// ── Named helpers used by the screens ──────────────────────────────────────────
export const canManageAssets = (role) => allows("asset_admin", role);          // intake review, create asset item/unit, QR generate
export const canPreviewPayRun = (role) => allows("pay_run_generate", role);    // "Ново разплащане" tab (preview)
export const canCreatePayRun = (role) => allows("pay_run_create", role);      // draft / confirm in that tab
export const canUseAiCalibration = (role) => allows("ai_calibration", role);
export const canUseHistoricalOffers = (role) => allows("historical_offers", role);
export const canOpenSiteManagerScreens = (role) => allows("site_manager_screens", role); // site attendance, review reports
export const canManageProjects = (role) => allows("project_manage", role);    // offer versions, project team (SiteManager: own projects)
export const canReadAllProjects = (role) => allows("project_read_all", role); // read-only: project, team, offer versions
export const canCreateProjects = (role) => allows("project_create", role);     // Admin/Owner (R111): object, sub-object, group
export const canManageUsers = (role) => allows("user_manage", role);
export const canEditCompanySettings = (role) => allows("company_settings_write", role);
export const canWriteWarehouses = (role) => allows("warehouse_write", role);
export const canWriteItems = (role) => allows("item_write", role);
export const canDeleteItems = (role) => allows("item_delete", role);
export const canWriteClients = (role) => allows("client_write", role);       // clients and counterparties
export const canWriteOffers = (role) => allows("offer_write", role);         // R67: save / restore an offer version
export const canReadFinanceSettings = (role) => allows("finance_read", role); // invoice settings, hourly rates, sales

/**
 * May this role see the menu entry for `path`? Paths without a rule are not
 * decided here (the existing filters still apply). `ctx.intakeRoles` is needed
 * only for "/assets/batch-intake".
 */
export function canSeeNavPath(path, role, ctx = {}) {
  if (!own(access.nav_paths, path)) return true;
  const rule = access.nav_paths[path];
  if (rule === "asset_intake") return canSubmitAssetIntake(role, ctx.intakeRoles);
  return allows(rule, role);
}

export const NAV_PATH_RULES = Object.freeze({ ...access.nav_paths });
