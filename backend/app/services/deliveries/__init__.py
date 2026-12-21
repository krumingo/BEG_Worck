"""
RC90 WP-05 — material requests, driver trips (deliveries) and acceptance on the site.

FLOW-012 / FLOW-020 / FLOW-009; Р180 (delivered only from an acceptance record),
Р181 (a request from the phone gets a number and status "wait" at once),
Р186 (path of a request, the driver never accepts for the site), Р187 (loading
per article: loaded / missing / damaged / wrong), Р188 (rests and claims are
decided by the owner; the driver's hours are split equally between the
projects of a trip and become a report for review), Р192 (driver cards).

Storage (В3, Крум 20.12.2026: no new collection):
  * ``material_requests`` — the request and its lines (new fields, see
    ``constants.REQUEST_FIELDS`` / ``constants.LINE_FIELDS``);
  * ``deliveries``        — one document per driver trip (the name existed,
    nothing wrote it before WP-05);
  * ``audit_events``      — the history of a request and of a trip;
  * ``warehouse_transactions`` — only through the canonical CommandService
    (``warehouse_bridge``): a dispatch at departure (warehouse source) and the
    acceptance movement on the site. Only the acceptance raises ``qty_fulfilled``.
"""
