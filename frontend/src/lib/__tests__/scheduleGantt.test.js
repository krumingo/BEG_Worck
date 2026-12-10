/**
 * Е1 „График“ (Р170) — the time axis of the Gantt screen.
 */
import {
  addDays, arrowPath, barGeometry, buildTimeline, dateAtX, daysBetween, deadlineX, formatPredecessors, holidaySetOf,
  parsePredecessors,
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

// ═══════════════════════════════════════════════ Р177: „Предх.“ as text, the deadline
describe("„Предх.“ — parse and show back", () => {
  const idOf = { 1: "a", 2: "b", 3: "c" };
  const noOf = { a: 1, b: 2, c: 3 };

  test("1 = КН after №1; 2НН+3 = НН with +3; 1КН-2 = КН with −2; several with „;“", () => {
    expect(parsePredecessors("1", idOf, "c").deps).toEqual(
      [{ predecessor_id: "a", type: "FS", lag_days: 0, overlap_percent: null }]);
    expect(parsePredecessors("2НН+3", idOf, "c").deps).toEqual(
      [{ predecessor_id: "b", type: "SS", lag_days: 3, overlap_percent: null }]);
    expect(parsePredecessors("1кн-2", idOf, "c").deps).toEqual(
      [{ predecessor_id: "a", type: "FS", lag_days: -2, overlap_percent: null }]);
    expect(parsePredecessors(" 1 ; 2 нн + 3 ", idOf, "c").deps.map((d) => [d.predecessor_id, d.type, d.lag_days]))
      .toEqual([["a", "FS", 0], ["b", "SS", 3]]);
    expect(parsePredecessors("", idOf, "c").deps).toEqual([]);
    // the % overlap set in the dialog survives the text
    expect(parsePredecessors("2(20%)", idOf, "c").deps[0]).toEqual(
      { predecessor_id: "b", type: "FS", lag_days: 0, overlap_percent: 20 });
  });

  test("invalid text → an error, nothing to send", () => {
    expect(parsePredecessors("абв", idOf, "c").error).toMatch(/не е връзка/);
    expect(parsePredecessors("1XX", idOf, "c").error).toMatch(/не е връзка/);
    expect(parsePredecessors("9", idOf, "c").error).toBe("Няма задача №9 в графика");
    expect(parsePredecessors("3", idOf, "c").error).toBe("Задача не може да зависи от себе си");
    expect(parsePredecessors("1; 1НН", idOf, "c").error).toBe("№1 е посочена два пъти");
    expect(parsePredecessors("1КН+999", idOf, "c").error).toMatch(/не е връзка|365/);
    expect(parsePredecessors("1(150%)", idOf, "c").error).toBe("Застъпването е до 100 %");
  });

  test("shown back the same way", () => {
    const deps = [{ predecessor_id: "a", type: "FS", lag_days: 0 },
      { predecessor_id: "b", type: "SS", lag_days: 3 },
      { predecessor_id: "c", type: "FS", lag_days: -2 },
      { predecessor_id: "gone", type: "FS", lag_days: 0 }];
    const text = formatPredecessors(deps, noOf);
    expect(text).toBe("1; 2НН+3; 3КН-2");
    expect(parsePredecessors(text, idOf, "x").deps.map((d) => [d.predecessor_id, d.type, d.lag_days]))
      .toEqual([["a", "FS", 0], ["b", "SS", 3], ["c", "FS", -2]]);
    expect(formatPredecessors([{ predecessor_id: "b", type: "FS", lag_days: 0, overlap_percent: 20 }], noOf)).toBe("2(20%)");
  });
});

describe("the deadline on the axis", () => {
  test("the line is at the END of the deadline day; the axis reaches it", () => {
    expect(deadlineX("2026-12-16", "2026-12-14", 28)).toBe(84);
    const tasks = [{ current_start: "2026-12-14", current_finish: "2026-12-15" }];
    const plain = buildTimeline(tasks, [], 0);
    const withDeadline = buildTimeline(tasks, [], 0, undefined, ["2027-01-20"]);
    expect(plain.days[plain.days.length - 1].iso).toBe("2026-12-20");
    expect(withDeadline.days[withDeadline.days.length - 1].iso).toBe("2027-01-24");
  });
});
