/**
 * RC90 fix-03d — what of the portal's lists stays on the phone (lib/offline/snapshot.js), so a
 * report can be STARTED without a connection. Only the fields named here: no money, rates, phones,
 * addresses, photos, hours or statuses of people.
 */
export const SLOT = Object.freeze({
  sites: "sites",
  tasks: (id) => `tasks:${id}`,
  people: (id) => `people:${id}`,
  full: "full",
});

const only = (row, keys) => Object.fromEntries(keys.filter((k) => row[k] !== undefined && row[k] !== null).map((k) => [k, row[k]]));

export const slimSites = (rows) => (rows || []).map((s) => ({
  ...only(s, ["project_id", "name", "code", "parent_name", "is_subproject", "can_upload_photo"]),
  paused: s.paused ? only(s.paused, ["from", "known", "message"]) : null,       // Р203
}));
export const slimTasks = (rows) => (rows || []).map((t) => ({ smr_type: t.smr_type || t.name || "" })).filter((t) => t.smr_type);
export const slimPeople = (rows) => (rows || []).map((p) => only(p, ["employee_id", "first_name", "last_name"]));

/** The object of a slot, or null: `tasks:P1` → P1. */
export const slotObject = (slot) => (/^(tasks|people):/.test(slot) ? slot.slice(slot.indexOf(":") + 1) : null);
