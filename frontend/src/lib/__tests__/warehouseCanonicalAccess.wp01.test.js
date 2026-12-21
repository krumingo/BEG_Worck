/**
 * RC90 WP-01 (BOT5-08) — the canonical warehouse screen offers the field delivery
 * actions only while the server's RC90_FIELD_WAREHOUSE_RIGHTS is on (GET /auth/me
 * field_warehouse_rights). The role string alone keeps the old behaviour.
 */
import {
  allowedCommandActions, canOpenCanonicalWarehouse, warehouseActions, warehouseSubject,
} from "../warehouseCanonicalAccess";

const on = (role) => warehouseSubject({ role, field_warehouse_rights: true });
const off = (role) => warehouseSubject({ role, field_warehouse_rights: false });

describe("field delivery rights in the warehouse mirror", () => {
  test("flag off: the subject is the plain role string, nothing new", () => {
    expect(off("Technician")).toBe("Technician");
    expect(warehouseSubject({ role: "Driver" })).toBe("Driver");
    expect(warehouseSubject(null)).toBeUndefined();
    expect(allowedCommandActions(off("Technician"))).toEqual([]);
    expect(allowedCommandActions(off("Driver"))).toEqual([]);
    expect(allowedCommandActions("SiteManager")).not.toContain("receive_from_supplier_to_project");
  });

  test("flag on: the driver dispatches, never accepts", () => {
    expect(allowedCommandActions(on("Driver"))).toEqual(["dispatch_warehouse_to_project"]);
    expect(warehouseActions(on("Driver")).has("warehouse.accept_delivery")).toBe(false);
    expect(canOpenCanonicalWarehouse(on("Driver"))).toBe(false);   // no read right: own screens (WP-05/06)
  });

  test("flag on: the technician accepts, receives on the site and brings it himself", () => {
    const acts = allowedCommandActions(on("Technician"));
    expect(acts.sort()).toEqual(
      ["accept_project_delivery", "dispatch_warehouse_to_project", "receive_from_supplier_to_project"]);
    expect(canOpenCanonicalWarehouse(on("Technician"))).toBe(true);
  });

  test("flag on: the site manager also receives from a supplier on the site", () => {
    expect(allowedCommandActions(on("SiteManager"))).toContain("receive_from_supplier_to_project");
    expect(allowedCommandActions("SiteManager")).toEqual(
      allowedCommandActions(on("SiteManager")).filter((a) => a !== "receive_from_supplier_to_project"));
  });

  test("flag on: other roles are unchanged", () => {
    for (const role of ["Owner", "Admin", "Accountant", "Warehousekeeper", "Worker", "Viewer"]) {
      expect(allowedCommandActions(on(role))).toEqual(allowedCommandActions(role));
    }
  });

  test("the subject is stable per role (a safe memo dependency)", () => {
    expect(on("Technician")).toBe(on("Technician"));
    expect(Object.isFrozen(on("Technician"))).toBe(true);
  });
});
