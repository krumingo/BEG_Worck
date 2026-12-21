// RC90 glue-02 (BOT1-19) — the day of one object as a PDF: the lines, the chosen photos, no amounts.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockGet(...a) } }));
jest.mock("@/lib/offline", () => ({ __esModule: true, sendOrQueue: jest.fn() }));
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });

import DayReportPdf, { byActivity } from "@/components/reports/DayReportPdf";

const LINES = [
  { id: "1", worker_id: "a", worker_name: "Човек 1", smr_type: "Мазилка", hours: 6, status: "APPROVED", approved_by_name: "Човек 9", notes: "стая 2", labor_value: 77.77, hourly_rate: 12.34, file_ids: ["m1"] },
  { id: "2", worker_id: "b", worker_name: "Човек 2", smr_type: "мазилка", hours: 2.5, status: "SUBMITTED", project_paused: true, pause_reason: "авария" },
  { id: "3", worker_id: "b", worker_name: "Човек 2", smr_type: "Кофраж", hours: 4, status: "REJECTED" },
];
let total;
let mockPhotos;
const mockArrive = () => mockPhotos.forEach((ok) => ok());
beforeEach(() => {
  total = LINES.length; mockPhotos = [];
  URL.createObjectURL = () => "blob:x"; URL.revokeObjectURL = () => {};
  mockGet.mockImplementation((url) => {
    if (url === "/all-reports") return Promise.resolve({ data: { items: LINES, total, total_pages: 1 } });
    if (url === "/media/gallery") return Promise.resolve({ data: { items: [{ id: "m1", url: "/api/media/file/m1", mime_type: "image/jpeg", category: "during" }, { id: "m2", url: "/api/media/file/m2", mime_type: "image/jpeg", category: "general" }, { id: "bon", url: "/api/media/file/bon", mime_type: "image/jpeg", category: "receipt" }] } });
    return new Promise((ok) => { mockPhotos.push(() => ok({ data: new Blob(["x"]) })); });
  });
  window.print = jest.fn();
});
const open = () => render(<DayReportPdf projectId="A" siteName="Обект А" date="2026-12-21" onClose={() => {}} />);

test("the sheet has the people, hours, reasons and who checked; no amounts; a returned line is not in the total", async () => {
  open();
  const text = (await screen.findByTestId("pdf-sheet")).textContent;
  for (const s of ["Обект А", "21.12.2026", "Човек 1", "стая 2", "Проверен — Човек 9", "временно спрян: авария", "Върнат", "Общо8,5 ч"]) expect(text).toContain(s);
  expect(text).not.toMatch(/77|12[.,]34|€|EUR/);
  expect(byActivity(LINES)).toEqual([{ name: "Мазилка", hours: 8.5, people: 2 }]);
});

test("the person chooses the photos; a receipt is never offered; the button opens the print window", async () => {
  open();
  const sheet = await screen.findByTestId("pdf-sheet");
  expect(sheet.querySelectorAll(".shot")).toHaveLength(2);
  expect(screen.queryByTestId("pdf-photo-bon")).toBeNull();
  fireEvent.click(screen.getByTestId("pdf-photo-m2"));
  expect(sheet.querySelectorAll(".shot")).toHaveLength(1);
  fireEvent.click(within(screen.getByTestId("day-report-pdf")).getByTestId("pdf-print"));
  expect(window.print).not.toHaveBeenCalled();               // the photo is not here yet
  expect(screen.getByTestId("pdf-wait")).toBeTruthy();
  mockArrive();
  await waitFor(() => expect(sheet.querySelectorAll(".shot img")).toHaveLength(1));
  fireEvent.click(screen.getByTestId("pdf-print"));
  expect(window.print).toHaveBeenCalledTimes(1);
});

test("a day that is not loaded in full gives no PDF", async () => {
  total = 5000;
  open();
  await screen.findByTestId("pdf-sheet");
  expect(screen.getByTestId("pdf-print").disabled).toBe(true);
  expect(screen.getByRole("alert").textContent).toContain("не са заредени всички");
});
