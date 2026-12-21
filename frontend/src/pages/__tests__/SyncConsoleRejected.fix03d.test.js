// RC90 fix-03d — the console: what the server refused stays with the office, read-only.
import React from "react";
import { render, screen, within } from "@testing-library/react";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a), post: jest.fn() } }));
import SyncConsolePage from "@/pages/SyncConsolePage";

const EMPTY = { enabled: true, server_time: "2026-12-21T08:00:00Z", conflicts: [], late: [], quarantine: [], devices: [], counts: {} };

test("a refused report: who, why and what was written; nothing to decide", async () => {
  mockGet.mockImplementation(async (url) => (url === "/sync/console" ? { data: { ...EMPTY, counts: { rejected: 1 }, rejected: [{
    id: "r1", op_type: "labor.day_report", user_id: "w", author_name: "Първи Човек", captured_at: "2026-12-21T08:00:00Z", received_at: "2026-12-21T09:00:00Z",
    result: { error_code: "HTTP_400", message: "Обектът е Приключен" }, payload: { entries: [{ activity: "Мазилка", hours: 6 }] } }] } } : { data: [] }));
  render(<SyncConsolePage />);
  const box = await screen.findByTestId("console-rejected-item");
  for (const text of ["Дневен отчет", "Обектът е Приключен", "Първи Човек", "Мазилка 6 ч"]) expect(box.textContent).toContain(text);
  expect(within(box).queryAllByRole("button")).toHaveLength(0);
});

test("an older server without the list shows an empty section", async () => {
  mockGet.mockImplementation(async (url) => ({ data: url === "/sync/console" ? EMPTY : [] }));
  render(<SyncConsolePage />);
  expect((await screen.findByTestId("console-rejected")).textContent).toContain("Няма отказани записи.");
});
