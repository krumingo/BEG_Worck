// Р174: a reported but not yet approved day is shown apart in both calendars and never counted.
import {
  PENDING_STATUSES, isPendingStatus, pendingTitle, dayApproval, hoursByApproval,
} from "@/lib/calendarPending";

test("pending statuses are draft and submitted only", () => {
  expect(PENDING_STATUSES).toEqual(["DRAFT", "SUBMITTED"]);
  expect(isPendingStatus("submitted")).toBe(true);
  expect(isPendingStatus("Draft")).toBe(true);
  for (const s of ["APPROVED", "REJECTED", "", undefined]) expect(isPendingStatus(s)).toBe(false);
});

test("a day with any line waiting is pending, an all-approved day is approved", () => {
  expect(dayApproval({ reports: [{ status: "APPROVED" }, { status: "SUBMITTED" }] })).toBe("pending");
  expect(dayApproval({ reports: [{ status: "APPROVED" }] })).toBe("approved");
  expect(dayApproval({ reports: [{ status: "REJECTED" }] })).toBe(null);
  expect(dayApproval({ attendance: { status: "Present" }, reports: [] })).toBe(null);
  expect(dayApproval(null)).toBe(null);
});

test("month hours split into approved and waiting; rejected counts in neither", () => {
  const days = [
    { reports: [{ status: "APPROVED", hours: 8 }] },
    { reports: [{ status: "APPROVED", hours: 4 }, { status: "SUBMITTED", hours: 4 }] },
    { reports: [{ status: "DRAFT", hours: 8 }, { status: "REJECTED", hours: 8 }] },
  ];
  expect(hoursByApproval(days)).toEqual({ approved: 12, pending: 12 });
  expect(hoursByApproval([])).toEqual({ approved: 0, pending: 0 });
});

test("hover text names the sites and the hours", () => {
  expect(pendingTitle({ project_codes: ["01406_26.1 - 26"], hours: 8 }))
    .toBe("Чака одобрение: 01406_26.1 - 26 · 8ч");
  expect(pendingTitle({ project_codes: [], hours: 4 })).toBe("Чака одобрение · 4ч");
});
