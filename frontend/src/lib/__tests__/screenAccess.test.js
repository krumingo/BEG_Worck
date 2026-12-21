// FIX-PERM-02 (R98): the UI mirror of the server rules. The backend test
// tests/test_fix_perm_02_screen_access.py checks the same lists against the backend functions.
import {
  canSubmitAssetIntake, assetIntakeDependsOnSetting, canSeeNavPath, rolesFor, allows,
  canManageAssets, canPreviewPayRun, canCreatePayRun, canUseAiCalibration, canUseHistoricalOffers,
  canOpenSiteManagerScreens, canManageProjects, canReadAllProjects, canCreateProjects, canManageUsers,
  canEditCompanySettings, canWriteWarehouses, canWriteItems, canDeleteItems, canWriteClients,
  canReadFinanceSettings, canWriteOffers,
} from "@/lib/screenAccess";
import { FINANCE_ROLES } from "@/lib/financeAccess";

const ROLES = ["Owner", "Admin", "SiteManager", "Accountant", "Technician", "Worker",
  "Warehousekeeper", "Driver", "Viewer"];
const OFF = { technician: false, site_manager: false };
const TECH = { technician: true, site_manager: false };
const SM = { technician: false, site_manager: true };
const ALL = { technician: true, site_manager: true };

describe("Заскладяване = assets_intake_pending._can_submit", () => {
  // role → [none, technician on, site_manager on, both on]
  const expected = {
    Owner: [true, true, true, true],
    Admin: [true, true, true, true],
    SiteManager: [false, false, true, true],
    Technician: [false, true, false, true],
    Worker: [false, true, false, true],
    Warehousekeeper: [false, true, false, true],
    Accountant: [false, false, false, false],
    Driver: [false, false, false, false],
    Viewer: [false, false, false, false],
  };
  test.each(ROLES)("%s", (role) => {
    expect([OFF, TECH, SM, ALL].map((s) => canSubmitAssetIntake(role, s))).toEqual(expected[role]);
  });
  test("setting not loaded (null) = not enabled; no role = never", () => {
    expect(canSubmitAssetIntake("Technician", null)).toBe(false);
    expect(canSubmitAssetIntake("Admin", null)).toBe(true);
    expect(canSubmitAssetIntake(undefined, ALL)).toBe(false);
  });
  test("the setting is loaded only for roles that depend on it", () => {
    expect(ROLES.filter(assetIntakeDependsOnSetting).sort())
      .toEqual(["SiteManager", "Technician", "Warehousekeeper", "Worker"]);
  });
});

describe("menu entries (canSeeNavPath)", () => {
  const nav = (path, role, intakeRoles = OFF) => canSeeNavPath(path, role, { intakeRoles });
  test("the 343 x 403 of the bots: field roles do not see Заскладяване unless enabled", () => {
    for (const role of ["Driver", "Viewer", "Warehousekeeper", "Technician", "Worker", "SiteManager", "Accountant"]) {
      expect(nav("/assets/batch-intake", role)).toBe(false);
    }
    expect(nav("/assets/batch-intake", "Technician", TECH)).toBe(true);
    expect(nav("/assets/batch-intake", "SiteManager", SM)).toBe(true);
    expect(nav("/assets/batch-intake", "Accountant", ALL)).toBe(false);
    expect(nav("/assets/batch-intake", "Owner")).toBe(true);
  });
  test("Admin/Owner-only screens", () => {
    for (const p of ["/assets/intake-review", "/ai-calibration", "/historical-offers"]) {
      expect(ROLES.filter((r) => nav(p, r)).sort()).toEqual(["Admin", "Owner"]);
    }
  });
  test("site attendance and review reports: Admin/Owner/SiteManager", () => {
    for (const p of ["/site-attendance", "/review-reports"]) {
      expect(ROLES.filter((r) => nav(p, r)).sort()).toEqual(["Admin", "Owner", "SiteManager"]);
    }
  });
  test("sales: finance roles (SiteManager no longer)", () => {
    expect(ROLES.filter((r) => nav("/sales", r)).sort()).toEqual([...FINANCE_ROLES].sort());
  });
  test("paths without a rule are not decided here", () => {
    for (const r of ROLES) {
      expect(nav("/my-day", r)).toBe(true);
      expect(nav("/tech", r)).toBe(true);
    }
  });
  test("RC90 BOT5-09: the entries a route guard sends back to /tech are not shown", () => {
    for (const p of ["/", "/settings"]) {
      expect(ROLES.filter((r) => nav(p, r)).sort()).toEqual(["Accountant", "Admin", "Owner", "SiteManager"]);
    }
  });
  test("RC90 BOT5-10: the payslips entry = the roles the server answers (fix-04b)", () => {
    expect(ROLES.filter((r) => nav("/my-payslips", r)).sort()).toEqual([...FINANCE_ROLES].sort());
  });
});

describe("buttons and tabs", () => {
  const who = (fn) => ROLES.filter(fn).sort();
  test.each([
    [canManageAssets, ["Admin", "Owner"]],
    [canPreviewPayRun, ["Accountant", "Admin", "Owner"]],   // FIX-PERM-03 (R20): preview read
    [canCreatePayRun, ["Admin", "Owner"]],
    [canUseAiCalibration, ["Admin", "Owner"]],
    [canUseHistoricalOffers, ["Admin", "Owner"]],
    [canManageUsers, ["Admin", "Owner"]],
    [canEditCompanySettings, ["Admin", "Owner"]],
    [canDeleteItems, ["Admin", "Owner"]],
    [canOpenSiteManagerScreens, ["Admin", "Owner", "SiteManager"]],
    [canManageProjects, ["Admin", "Owner", "SiteManager"]],
    [canReadAllProjects, ["Accountant", "Admin", "Owner"]], // FIX-PERM-03 (R20): read only
    [canCreateProjects, ["Admin", "Owner"]],                // FIX-PERM-03 (R111)
    [canWriteWarehouses, ["Admin", "Owner", "SiteManager", "Warehousekeeper"]],
    [canWriteItems, ["Accountant", "Admin", "Owner", "Warehousekeeper"]],
    [canWriteClients, ["Accountant", "Admin", "Owner"]],
    [canWriteOffers, ["Accountant", "Admin", "Owner"]],     // FIX-PERM-04 (R67): save / restore a version
    [canReadFinanceSettings, ["Accountant", "Admin", "Owner"]],
  ])("%p", (fn, roles) => {
    expect(who(fn)).toEqual(roles);
    expect(fn(undefined)).toBe(false);
  });
  test("finance_read equals the SEC-02 finance roles", () => {
    expect([...rolesFor("finance_read")].sort()).toEqual([...FINANCE_ROLES].sort());
  });
  test("FIX-PERM-04 (R67): offer version writes = the SEC-02 finance roles; SiteManager reads only", () => {
    expect([...rolesFor("offer_write")].sort()).toEqual([...FINANCE_ROLES].sort());
    expect(canWriteOffers("SiteManager")).toBe(false);
    expect(canManageProjects("SiteManager")).toBe(true);   // still sees the panel (list / preview)
  });
  test("an unknown rule is an error, not a silent yes", () => {
    expect(() => allows("no_such_rule", "Admin")).toThrow();
  });
});
