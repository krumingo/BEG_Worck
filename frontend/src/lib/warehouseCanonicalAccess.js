/**
 * Who may see and act on the canonical warehouse screen (/warehouse/canonical).
 * 5C-C19 F-6.
 *
 * The backend decides: every request is authorized server-side by the
 * Permission Service against the canonical catalog
 * (backend/app/permissions/catalog.py). This mirror only keeps the UI honest:
 *   - a role is let onto the screen when it may read stock or history;
 *   - the "Движения" (write) tab and each action in its picker are shown only
 *     for the canonical actions the role holds.
 * So a read-only Accountant never sees a write form, and a Warehousekeeper
 * (who may receive / dispatch / accept) gets the screen instead of /tech.
 *
 * warehouseCanonicalAccess.json is a copy of the catalog for exactly these
 * actions; a backend test fails when the two drift apart. Same pattern as
 * masterDataAccess.js.
 *
 * RC90 WP-01 (BOT5-08) — the field delivery rights (Driver dispatches, Technician
 * accepts / receives from a supplier / brings it himself, SiteManager receives from a
 * supplier) exist on the server only while RC90_FIELD_WAREHOUSE_RIGHTS is on. Their copy
 * is the JSON's "field_warehouse_grants" block, and GET /auth/me says whether the flag is
 * on (`field_warehouse_rights`). Every helper below takes either the session role string
 * (as before: no flag grants) or the session user, via warehouseSubject(user). Whether
 * the project is the person's own (Р28) stays the server's check.
 */
import access from "./warehouseCanonicalAccess.json";

export const WH_READ_STOCK = "warehouse.read_stock";
export const WH_READ_HISTORY = "warehouse.read_history";
export const WH_WRITE_COMMAND = "warehouse.write_command";

/** Canonical action → Permission Service action — the JSON's copy of backend
 * `actions.py::PERMISSION_ACTION` (the same backend test pins it). Its order
 * is the order the action picker shows. */
export const PERMISSION_FOR_ACTION = Object.freeze({ ...access.permission_for_action });

const own = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

const FIELD_GRANTS = (access.field_warehouse_grants && access.field_warehouse_grants.role_actions) || {};
const fieldSubjects = new Map();

/** RC90 WP-01 (BOT5-08): what the helpers below take for the session user — the role
 * string when the field delivery rights are off (unchanged behaviour), else one stable
 * frozen { role, field_warehouse_rights: true } per role (safe as a memo dependency). */
export function warehouseSubject(user) {
  const role = user && typeof user === "object" ? user.role : undefined;
  if (!user || user.field_warehouse_rights !== true || typeof role !== "string") return role;
  if (!fieldSubjects.has(role)) fieldSubjects.set(role, Object.freeze({ role, field_warehouse_rights: true }));
  return fieldSubjects.get(role);
}

function split(who) {
  if (who && typeof who === "object") return { role: who.role, field: who.field_warehouse_rights === true };
  return { role: who, field: false };
}

/** The screen's permission actions a session role holds. Sessions carry the
 * legacy role strings (Admin, Warehousekeeper, …); a canonical role id is used
 * as it is — the same translation the backend applies. `who` is the role string
 * or the session user / warehouseSubject(user) (RC90 WP-01). */
export function warehouseActions(who) {
  const { role, field } = split(who);
  if (!role || typeof role !== "string") return new Set();
  const canonical = own(access.legacy_role_map, role) ? access.legacy_role_map[role] : role;
  const held = new Set(own(access.role_actions, canonical) ? access.role_actions[canonical] : []);
  if (field && own(FIELD_GRANTS, canonical)) FIELD_GRANTS[canonical].forEach((a) => held.add(a));
  return held;
}

export const canReadWarehouseStock = (role) => warehouseActions(role).has(WH_READ_STOCK);
export const canReadWarehouseHistory = (role) => warehouseActions(role).has(WH_READ_HISTORY);

function catalogRole(who) {
  const { role } = split(who);
  if (!role || typeof role !== "string") return null;
  return own(access.legacy_role_map, role) ? access.legacy_role_map[role] : role;
}

/** 5C-C26j — Р35: the central warehouse (stock + prices, read only) and the
 * per-project purchase price history. The legacy Technician holds these
 * through the catalog's rule tables only (copied here, pinned by the backend
 * F-6 test). */
export const canReadCentralStock = (role) =>
  (access.central_stock_read_roles || []).includes(catalogRole(role));
export const canReadPriceHistory = (role) =>
  (access.price_history_roles || []).includes(catalogRole(role));

export const canOpenCanonicalWarehouse = (role) =>
  canReadWarehouseStock(role) || canReadWarehouseHistory(role)
  || canReadCentralStock(role) || canReadPriceHistory(role);

/** Canonical actions this role may post, in picker order.
 * Needs both the outer route gate and the per-action right. */
export function allowedCommandActions(role) {
  const held = warehouseActions(role);
  if (!held.has(WH_WRITE_COMMAND)) return [];
  return Object.keys(PERMISSION_FOR_ACTION).filter((a) => held.has(PERMISSION_FOR_ACTION[a]));
}

export const canWriteWarehouse = (role) => allowedCommandActions(role).length > 0;
