// Р174: „Работен календар“ shows a reported but not yet approved day in its own colour,
// and an approved (calendar) day stays as before. Names and ids are invented.
import { render, screen, waitFor } from "@testing-library/react";

jest.mock("react-i18next", () => ({ useTranslation: () => ({ t: (k) => k }) }));
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { role: "SiteManager" } }) }));
jest.mock("sonner", () => ({ __esModule: true, toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));

import API from "@/lib/api";
import WorkerCalendarPage from "@/pages/WorkerCalendarPage";

test("a waiting day is yellow with its site and hours; an approved day is not", async () => {
  const n = new Date();
  const month = `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, "0")}`;
  const d1 = `${month}-01`;
  const d2 = `${month}-02`;
  API.get.mockImplementation((url) => {
    if (url.startsWith("/employees")) return Promise.resolve({ data: [{ id: "w1", name: "Работник Едно" }] });
    return Promise.resolve({ data: {
      items: [{ worker_id: "w1", date: d1, status: "working", hours: 8 }],
      pending: [{ worker_id: "w1", date: d2, hours: 8, project_codes: ["OBJ-7"], project_ids: ["p7"], lines: 1 }],
    } });
  });
  render(<WorkerCalendarPage />);
  const cell = await waitFor(() => screen.getByTestId(`pending-w1-${d2}`));
  expect(cell.className).toMatch("border-dashed");
  expect(cell.getAttribute("title")).toBe("Чака одобрение: OBJ-7 · 8ч");
  expect(screen.queryByTestId(`pending-w1-${d1}`)).toBeNull();
  expect(screen.getByTestId("legend-pending").textContent).toMatch("Чака одобрение");
});
