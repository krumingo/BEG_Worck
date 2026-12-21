// RC90 fix-10b (BOT6-07) — the photo of an employee goes through the shared upload; when it does
// not go through, the person is told the employee exists and can send the photo again.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import bg from "@/i18n/parts/wp-10.bg.json";
import en from "@/i18n/parts/wp-10.en.json";

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate }), { virtual: true });
jest.mock("react-i18next", () => {
  const texts = jest.requireActual("@/i18n/parts/wp-10.bg.json");
  const t = (k, o) => String(k.split(".").reduce((a, p) => (a || {})[p], texts) || k)
    .replace("{{name}}", (o && o.name) || "");
  return { useTranslation: () => ({ t }) };
});
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { id: "o", role: "Owner" } }) }));
const mockApi = { get: jest.fn(), post: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({ __esModule: true,
  default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a), put: (...a) => mockApi.put(...a) } }));
const mockToast = { success: jest.fn(), error: jest.fn() };
jest.mock("sonner", () => ({ toast: { success: (...a) => mockToast.success(...a), error: (...a) => mockToast.error(...a) } }));
jest.mock("@/components/ImageCropDialog", () => ({ __esModule: true,
  default: ({ onCropComplete }) => (
    <button data-testid="crop" onClick={() => onCropComplete(new Blob(["face"], { type: "image/jpeg" }))} />) }));

import EmployeesPage from "@/pages/EmployeesPage";

const T = bg.wp10.employeePhoto;
let upload;

beforeEach(() => {
  jest.clearAllMocks();
  global.URL.createObjectURL = jest.fn(() => "blob:x");
  mockApi.get.mockResolvedValue({ data: [] });
  mockApi.put.mockResolvedValue({ data: {} });
  upload = jest.fn();
  mockApi.post.mockImplementation((url, body) => {
    if (url === "/users") return Promise.resolve({ data: { id: "new-1" } });
    if (url === "/media/upload") return upload(body);
    return Promise.resolve({ data: {} });
  });
});

const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });

async function create({ withPhoto = true } = {}) {
  render(<EmployeesPage />);
  fireEvent.click(await screen.findByTestId("new-employee-btn"));
  type("create-first-name", "Тест");
  type("create-last-name", "Работник");
  type("create-email", "t@firm.example");
  type("create-password", "test-only");
  if (withPhoto) {
    const input = document.querySelector('input[type="file"]');
    fireEvent.change(input, { target: { files: [new File(["x"], "a.jpg", { type: "image/jpeg" })] } });
    fireEvent.click(await screen.findByTestId("crop"));
  }
  await act(async () => { fireEvent.click(screen.getByTestId("confirm-create-btn")); });
}

const posts = (url) => mockApi.post.mock.calls.filter((c) => c[0] === url);

test("the photo is uploaded to the profile and kept under the address the pages can show", async () => {
  upload.mockResolvedValue({ data: { id: "m1", url: "/api/media/file/abc.jpg" } });
  await create();
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/employees/new-1"));
  const form = upload.mock.calls[0][0];
  expect(form.get("context_type")).toBe("profile");
  expect(form.get("context_id")).toBe("new-1");
  expect(mockApi.put).toHaveBeenCalledWith("/users/new-1", { avatar_url: "/api/media/avatar/abc.jpg" });
  expect(mockToast.success).toHaveBeenCalledWith("Служителят е създаден");
});

test("a failed photo is said and sent again without a second employee", async () => {
  upload.mockRejectedValueOnce(new Error("Network Error"))
    .mockRejectedValueOnce({ response: { status: 400, data: { detail: { message: "Файлът е празен" } } } })
    .mockResolvedValue({ data: { id: "m1", url: "/api/media/file/abc.jpg" } });
  await create();
  const dialog = await screen.findByTestId("photo-left-dialog");
  expect(dialog).toHaveTextContent("Служителят Тест Работник е създаден, но снимката не е качена.");
  expect(screen.getByTestId("photo-left-error")).toHaveTextContent(T.noConnection);
  expect(mockNavigate).not.toHaveBeenCalled();
  expect(mockToast.success).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByTestId("photo-left-retry")); });
  expect(screen.getByTestId("photo-left-error")).toHaveTextContent("Файлът е празен");
  await act(async () => { fireEvent.click(screen.getByTestId("photo-left-retry")); });
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/employees/new-1"));
  expect(mockToast.success).toHaveBeenCalledWith(T.saved);
  expect(upload).toHaveBeenCalledTimes(3);
  expect(upload.mock.calls[2][0].get("file").name).toBe("avatar.jpg");
  expect(posts("/users")).toHaveLength(1);
  expect(posts("/employees")).toHaveLength(1);
});

test("the photo uploaded but not kept on the employee is a failed photo too", async () => {
  upload.mockResolvedValue({ data: { id: "m1", url: "/api/media/file/abc.jpg" } });
  mockApi.put.mockRejectedValueOnce({ response: { status: 500, data: {} } });
  await create();
  expect(await screen.findByTestId("photo-left-error")).toHaveTextContent(T.serverError);
  fireEvent.click(screen.getByTestId("photo-left-skip"));
  expect(mockNavigate).toHaveBeenCalledWith("/employees/new-1");
});

test("no photo chosen → nothing is uploaded and nothing is said about a photo", async () => {
  await create({ withPhoto: false });
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith("/employees/new-1"));
  expect(upload).not.toHaveBeenCalled();
  expect(screen.queryByTestId("photo-left-dialog")).toBeNull();
});

test("the texts exist in both languages", () => {
  expect(Object.keys(en.wp10.employeePhoto)).toEqual(Object.keys(T));
});
