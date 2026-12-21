// RC90 WP-02 — the pure rules of the portal: over 8 h, team calls, „Проверка“ order, „Хора“.
import {
  addDays, buildDayEntries, buildTeamCalls, filedByOther, fmtHours, groupForCheck, groupPeople, hoursByProject,
  isOver8, lineStatus, monthOf, over8People, shiftPeriod, stepHours, todayStr, weekOf, activityNames,
} from "@/lib/portal/rules";

const item = (activity, hours, extra = {}) => ({ activity, hours, notes: "", file_ids: [], ...extra });

test("my day: several objects and activities become one list of entries (Р182)", () => {
  const r = buildDayEntries([
    { project_id: "A", items: [item("Мазилка", 6, { notes: " стая 2 ", file_ids: ["f1"] })] },
    { project_id: "B", items: [item("Боядисване", 2.5), item("", 0)] },
  ]);
  expect(r.total).toBe(8.5);
  expect(r.entries).toEqual([
    { project_id: "A", activity: "Мазилка", hours: 6, notes: "стая 2", file_ids: ["f1"] },
    { project_id: "B", activity: "Боядисване", hours: 2.5, notes: null, file_ids: [] },
  ]);
});

test.each([
  [[], "empty"],
  [[{ project_id: "A", items: [item("", 0)] }], "empty"],
  [[{ project_id: "A", items: [item("", 3)] }], "activity"],
  [[{ project_id: "A", items: [item("Мазилка", 0)] }], "hours"],
  [[{ project_id: "A", items: [item("Мазилка", 2), item(" мазилка ", 1)] }], "duplicate"],
  [[{ project_id: "A", items: [item("Мазилка", 20)] }, { project_id: "B", items: [item("Мазилка", 5)] }], "max"],
])("my day: a gap is named before anything is sent (%#)", (blocks, problem) => {
  expect(buildDayEntries(blocks).problem).toBe(problem);
});

test("the same activity on two objects is allowed", () => {
  expect(buildDayEntries([{ project_id: "A", items: [item("Мазилка", 4)] }, { project_id: "B", items: [item("Мазилка", 4)] }]).total).toBe(8);
});

test("over 8 h counts what is already reported; exactly 8 is not over", () => {
  expect(isOver8(0, 8)).toBe(false);
  expect(isOver8(6, 2)).toBe(false);
  expect(isOver8(6, 2.5)).toBe(true);
});

test("hours go by half an hour and stay between 0 and 24", () => {
  expect(stepHours(0, -0.5)).toBe(0);
  expect(stepHours(7.5, 0.5)).toBe(8);
  expect(stepHours(24, 0.5)).toBe(24);
  expect(fmtHours(2.5)).toBe("2,5");
});

const P = [{ worker_id: "w1", worker_name: "Човек Едно" }, { worker_id: "w2", worker_name: "Човек Две" }, { worker_id: "w3", worker_name: "Човек Три" }];

test("team: the same work for three people is ONE call, two activities are two calls (Р183)", () => {
  const one = buildTeamCalls({ projectId: "A", people: P, same: true, works: [item("Кофраж", 8)] });
  expect(one.calls).toHaveLength(1);
  expect(one.calls[0].workers.map((w) => [w.worker_id, w.activity, w.hours])).toEqual([["w1", "Кофраж", 8], ["w2", "Кофраж", 8], ["w3", "Кофраж", 8]]);
  const two = buildTeamCalls({ projectId: "A", people: P.slice(0, 2), same: true, works: [item("Кофраж", 5), item("Бетон", 3)] });
  expect(two.calls).toHaveLength(2);
  expect(two.totals).toEqual({ w1: 8, w2: 8 });
});

test("team: each his own — nobody appears twice in one call", () => {
  const r = buildTeamCalls({ projectId: "A", people: P.slice(0, 2), same: false,
    perPerson: { w1: [item("Кофраж", 4), item("Бетон", 4)], w2: [item("Бетон", 6)] } });
  expect(r.calls.map((c) => c.workers.map((w) => w.worker_id))).toEqual([["w1", "w2"], ["w1"]]);
  expect(buildTeamCalls({ projectId: "A", people: P.slice(0, 2), same: false, perPerson: { w1: [item("Бетон", 1)] } }))
    .toEqual({ problem: "empty", worker: "Човек Две" });
  expect(buildTeamCalls({ projectId: "A", people: [], same: true, works: [] }).problem).toBe("people");
});

test("team: only the people whose whole day passes 8 h are named", () => {
  expect(over8People(P, { w1: 5, w2: 5, w3: 9 }, { w1: { total_hours: 4 }, w2: { total_hours: 3 } }))
    .toEqual([{ worker_id: "w1", name: "Човек Едно", total: 9 }, { worker_id: "w3", name: "Човек Три", total: 9 }]);
});

test("statuses and the stamp „отчетен от техник“", () => {
  expect(["SUBMITTED", "Submitted", "APPROVED", "Rejected", "LATEPENDING", "Draft", ""].map((status) => lineStatus({ status })))
    .toEqual(["submitted", "submitted", "approved", "rejected", "late", "draft", "submitted"]);
  expect(filedByOther({ worker_id: "w1", filed_by: "w1", source: "self" })).toBeNull();
  expect(filedByOther({ worker_id: "w1" })).toBeNull();
  expect(filedByOther({ worker_id: "w1", filed_by: "t", filed_by_name: "Техник Т", source: "technician_bulk" })).toEqual({ technician: true, name: "Техник Т" });
  expect(filedByOther({ worker_id: "w1", filed_by: "o", filed_by_name: "Офис", source: "owner" })).toEqual({ technician: false, name: "Офис" });
});

test("„Проверка“: per person and day, over 8 h first, then the newest", () => {
  const g = groupForCheck([
    { id: 1, worker_id: "w1", worker_name: "Б", date: "2026-12-20", hours: 4 },
    { id: 2, worker_id: "w1", worker_name: "Б", date: "2026-12-20", hours: 4 },
    { id: 3, worker_id: "w2", worker_name: "А", date: "2026-12-18", hours: 5 },
    { id: 4, worker_id: "w2", worker_name: "А", date: "2026-12-18", hours: 4 },
    { id: 5, worker_id: "w3", worker_name: "В", date: "2026-12-21", hours: 2 },
  ]);
  expect(g.map((x) => [x.name, x.hours, x.over8, x.lines.length])).toEqual([["А", 9, true, 2], ["В", 2, false, 1], ["Б", 8, false, 2]]);
});

test("„Хора“ comes from the reports (Р189)", () => {
  const g = groupPeople([
    { id: 1, has_report: true, site_id: "A", site_name: "Обект А", day_status: "working" },
    { id: 2, has_report: false, day_status: "working" }, { id: 3, has_report: false, day_status: "unknown" },
    { id: 4, has_report: false, day_status: "leave" }, { id: 5, has_report: false, day_status: "sick" }, { id: 6, has_report: false, day_status: "absent" },
  ]);
  expect([g.sites.length, g.noReport.length, g.leave.length, g.sick.length, g.absent.length]).toEqual([1, 2, 1, 1, 1]);
});

test("statistics: hours per object without the returned lines", () => {
  expect(hoursByProject([
    { project_id: "A", site_name: "А", worker_id: "w1", hours: 4, status: "APPROVED" }, { project_id: "A", worker_id: "w1", hours: 2, status: "SUBMITTED" },
    { project_id: "B", site_name: "Б", worker_id: "w2", hours: 8, status: "SUBMITTED" }, { project_id: "B", worker_id: "w3", hours: 8, status: "REJECTED" },
  ])).toEqual([{ project_id: "B", name: "Б", hours: 8, people: 1 }, { project_id: "A", name: "А", hours: 6, people: 1 }]);
});

test("dates: UTC day like the server, Monday weeks, whole months", () => {
  expect(todayStr(new Date("2026-12-21T23:30:00Z"))).toBe("2026-12-21");
  expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  expect(weekOf("2026-12-27")).toEqual({ from: "2026-12-21", to: "2026-12-27" });
  expect(monthOf("2027-02-10")).toEqual({ from: "2027-02-01", to: "2027-02-28" });
  expect(shiftPeriod("month", "2027-01-01", -1)).toEqual({ from: "2026-12-01", to: "2026-12-31" });
  expect(shiftPeriod("week", "2026-12-21", 1)).toEqual({ from: "2026-12-28", to: "2027-01-03" });
});

test("activities: names once, empty ones skipped", () => {
  expect(activityNames([{ smr_type: "Мазилка" }, { smr_type: " мазилка" }, { smr_type: "" }, { smr_type: "Бетон" }])).toEqual(["Мазилка", "Бетон"]);
});
