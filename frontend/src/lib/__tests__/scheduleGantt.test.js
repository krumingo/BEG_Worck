/**
 * Е1 „График“ (Р170) — the time axis of the Gantt screen.
 */
import {
  addDays, arrowPath, barGeometry, buildTimeline, dateAtX, daysBetween, holidaySetOf,
  isWorkday, workdaysBetween, xOf,
} from "@/lib/scheduleGantt";

const HOL = [{ date: "2026-12-24", name: "Бъдни вечер" }, { date: "2026-12-25", name: "Рождество" },
  { date: "2026-12-28", name: "Рождество (почивен ден)" }];

test("dates are computed in UTC, whole days", () => {
  expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  expect(daysBetween("2026-12-14", "2027-01-04")).toBe(21);
});

test("working days skip weekends and the listed holidays", () => {
  const set = holidaySetOf(HOL);
  expect(isWorkday("2026-12-23", set)).toBe(true);
  expect(isWorkday("2026-12-24", set)).toBe(false);
  expect(isWorkday("2026-12-26", set)).toBe(false); // Saturday
  // 23.12 → 31.12: 23, 29, 30, 31 (24–28 off)
  expect(workdaysBetween("2026-12-23", "2026-12-31", set)).toBe(4);
  expect(workdaysBetween("2026-12-31", "2026-12-23", set)).toBe(0);
});

test("the timeline starts on a Monday and marks weekends and holidays", () => {
  const tasks = [{ current_start: "2026-12-23", current_finish: "2026-12-31" }];
  const { origin, days } = buildTimeline(tasks, HOL, 0);
  expect(origin).toBe("2026-12-21");
  expect(days[days.length - 1].iso).toBe("2027-01-03"); // the Sunday after the last finish
  expect(days.find((d) => d.iso === "2026-12-24").holiday).toBe("Бъдни вечер");
  expect(days.find((d) => d.iso === "2026-12-26").weekend).toBe(true);
});

test("bars, pixels and the date under the mouse", () => {
  const g = barGeometry({ current_start: "2026-12-23", current_finish: "2026-12-29" }, "2026-12-21", 10);
  expect(g).toEqual({ x: 20, w: 70 });
  expect(xOf("2026-12-22", "2026-12-21", 10)).toBe(10);
  expect(dateAtX(29, "2026-12-21", 10)).toBe("2026-12-23");
});

test("arrows: FS from the end, SS / overlap from the start", () => {
  const p = { x: 0, w: 50, y: 0 };
  const s = { x: 80, w: 20, y: 34 };
  expect(arrowPath(p, s, { type: "FS" }, 34).startsWith("M50,17")).toBe(true);
  expect(arrowPath(p, s, { type: "FS", overlap_percent: 30 }, 34).startsWith("M0,17")).toBe(true);
  // a successor that starts before the link point still gets a path that ends at its start
  expect(arrowPath(p, { x: 30, w: 20, y: 34 }, { type: "FS" }, 34).endsWith("H30")).toBe(true);
});
