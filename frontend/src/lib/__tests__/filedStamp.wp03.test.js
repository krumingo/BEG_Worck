import { filedStamp } from "@/lib/filedStamp";

const t = (k, o) => (o ? `${k}:${o.name}` : k);

test("a line filed by the technician carries his name in both shapes of a row", () => {
  const by = { filed_by: "tech", filed_by_name: "Техник Т", source: "technician_bulk" };
  expect(filedStamp({ ...by, worker_id: "w" }, t)).toBe("wp03.stamp.technician:Техник Т");
  expect(filedStamp({ ...by, employee_id: "w" }, t)).toBe("wp03.stamp.technician:Техник Т");
});

test("own report has no stamp, ⚡ and the driver day have their own, the office is named", () => {
  expect(filedStamp({ employee_id: "w", filed_by: "w", source: "self" }, t)).toBeNull();
  expect(filedStamp({ employee_id: "w" }, t)).toBeNull();
  expect(filedStamp({ worker_id: "o", filed_by: "o", source: "quick_mgmt" }, t)).toBe("wp03.stamp.quickMgmt");
  expect(filedStamp({ worker_id: "d", filed_by: "o", source: "auto_driver_trips" }, t)).toBe("wp03.stamp.driver");
  expect(filedStamp({ worker_id: "w", filed_by: "a", filed_by_name: "Офис", source: "owner" }, t)).toBe("wp03.stamp.office:Офис");
});
