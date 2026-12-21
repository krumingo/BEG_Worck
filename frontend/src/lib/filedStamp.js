// RC90 WP-03: who filed the line for whom (Р183 „отчетен от техник <име>", Р190 ⚡) — one text
// for every list of reports. A row is a flat line (worker_id) or a table row (employee_id).
export function filedStamp(r, t) {
  if (!r || !r.filed_by || r.filed_by === (r.worker_id || r.employee_id)) {
    return r && r.source === "quick_mgmt" ? t("wp03.stamp.quickMgmt") : null;
  }
  if (r.source === "technician" || r.source === "technician_bulk") return t("wp03.stamp.technician", { name: r.filed_by_name || "" });
  if (r.source === "auto_driver_trips") return t("wp03.stamp.driver");
  return t("wp03.stamp.office", { name: r.filed_by_name || "" });
}
