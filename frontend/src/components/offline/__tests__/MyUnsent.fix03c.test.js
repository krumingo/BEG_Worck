// RC90 fix-03c — „Моите неизпратени“: a refused report shows the reason and „Поправи“.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("react-router-dom", () => ({ __esModule: true, Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a> }), { virtual: true });
let mockState; const mockDiscard = jest.fn(async () => true);
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg }) }; });
jest.mock("@/lib/offline", () => ({ offlineQueue: { flush: jest.fn(), retry: jest.fn(), discard: (...a) => mockDiscard(...a) }, useOfflineQueue: () => mockState,
  STATUS: { needs_review: "Изисква проверка", pending: "Чака синхронизация", late: "Закъснял — чака офиса" } }));
import { MyUnsentPage } from "../OfflineQueueUI";

const row = (id, patch) => ({ local_id: id, op_type: "labor.team_report", captured_at: "2026-12-21T08:00:00.000Z", ...patch });

test("the reason of a refusal and the way to correct it", () => {
  mockState = { enabled: true, unsent: 4, items: [
    row("a", { status: "needs_review", result: { error_code: "DAY_HOURS_LIMIT", message: "едно денонощие има 24 часа" } }),
    row("b", { status: "needs_review", sub: "late", result: { late_id: "l" } }),
    row("c", { status: "needs_review", last_error: "RETRY_LIMIT" }),
    row("d", { op_type: "attendance.mark", status: "needs_review", result: { error_code: "X", message: "Няма право" } })] };
  render(<MyUnsentPage />);
  expect(screen.getAllByTestId("offline-item-reason").map((x) => x.textContent)).toEqual(["едно денонощие има 24 часа", "Няма право"]);
  expect(screen.getAllByTestId("offline-item-fix").map((x) => x.getAttribute("href"))).toEqual(["/portal/team?fix=a"]);
  expect(screen.getAllByText("Опитай пак")).toHaveLength(2);
  expect(screen.getAllByText("Отчет за екипа")).toHaveLength(3);
});

test("fix-03d: a refused record is removed only after a question that says where the refusal stays", async () => {
  const refused = { status: "needs_review", result: { error_code: "HTTP_400", message: "Обектът е Приключен" } };
  mockState = { enabled: true, unsent: 4, items: [row("a", { ...refused, on_server: true }), row("b", { ...refused, on_server: false }),
    row("c", { status: "pending" }), row("d", { status: "needs_review", sub: "late", result: { late_id: "l" } }), row("e", { status: "conflict", result: {} })] };
  render(<MyUnsentPage />);
  expect(screen.getAllByText("Махни от телефона")).toHaveLength(2);
  fireEvent.click(screen.getByTestId("offline-discard-b"));
  expect(screen.getByTestId("offline-discard-office").textContent).toMatch(/няма да го има никъде/);
  fireEvent.click(screen.getByTestId("offline-discard-keep"));
  expect(mockDiscard).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("offline-discard-a"));
  expect(screen.getByTestId("offline-discard-office").textContent).toMatch(/остава при офиса/);
  await act(async () => { fireEvent.click(screen.getByTestId("offline-discard-confirm")); });
  expect(mockDiscard).toHaveBeenCalledWith("a");
  expect(screen.queryByTestId("offline-discard-dialog")).toBeNull();
});
