import { reportStatus } from "@/lib/reportStatus";

test("old-format and flat rows have the same label", () => {
  for (const [a, b, label] of [["DRAFT", "Draft", "Чернова"], ["SUBMITTED", "Submitted", "Изпратен"],
    ["APPROVED", "Approved", "Одобрен"], ["REJECTED", "Rejected", "Отхвърлен"]]) {
    expect(reportStatus(a)).toEqual(reportStatus(b));
    expect(reportStatus(b).label).toBe(label);
  }
  expect(reportStatus("LatePending").label).toBe("Закъснял — чака офиса");
});

test("an unknown or missing status never gives an empty badge", () => {
  expect(reportStatus("Voided").label).toBe("Voided");
  expect(reportStatus(undefined).label).toBe("—");
});
