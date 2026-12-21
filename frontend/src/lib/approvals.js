/**
 * RC90 WP-14 — „Одобрения“ (FLOW-034). The server returns every waiting record together with the
 * EXISTING route that decides it ({ method, path, body }); the screen only calls that route — e.g.
 * POST /payment-approvals/{id}/approve, /receipts/{id}/reject, /daily-reports/{id}/approve. The
 * permission, the second person and the idempotency stay where they always were: on that route.
 */
import API from "@/lib/api";
import { idempotencyHeaders } from "@/lib/idempotency";

/** Mirror of backend approvals_inbox.INBOX_ROLES — who gets the menu entry. */
export const APPROVAL_ROLES = ["Owner", "Admin", "Accountant", "SiteManager"];
export const CHANGED_EVENT = "beg:approvals-changed";

export const loadApprovals = (tab, kind) =>
  API.get("/approvals", { params: kind ? { tab, kind } : { tab } }).then((r) => r.data);

export const announceChange = () => window.dispatchEvent(new Event(CHANGED_EVENT));

/** Send one decision / execution to the record's own route. */
export function sendCall(call, extra, key) {
  const body = { ...(call.body || {}), ...(extra || {}) };
  const cfg = idempotencyHeaders(call.idempotency_key || key);
  if (call.method === "DELETE") return API.delete(call.path, { ...cfg, data: body });
  return API.post(call.path, body, cfg);
}
