/**
 * RC90 WP-09 (BOT6-05, Р76) — the Owner's AI card: the key goes to the server once and is never
 * shown, the models come from the server, and without a key AI cannot be switched on.
 * The API is a mock: nothing reaches Anthropic.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { toast } from "sonner";
import AiSettings from "@/components/AiSettings";

jest.mock("react-i18next", () => {
  const dict = require("@/i18n/parts/wp-09.bg.json");
  const t = (key) => key.split(".").reduce((o, k) => (o ? o[k] : undefined), dict) ?? key;
  return { useTranslation: () => ({ t }) };
});
const mockApi = { get: jest.fn(), put: jest.fn() };
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: (...a) => mockApi.get(...a), put: (...a) => mockApi.put(...a) } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
let mockRole = "Owner";
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: mockRole } }) }));

const KEY = "test-only-key-WXYZ";
const EMPTY = { enabled: false, model: null, model_source: null, key_configured: false, key_source: null, key_last4: null,
  stored_key_unreadable: false, can_store_key: true, available: false };
const WITH_KEY = { ...EMPTY, key_configured: true, key_source: "settings", key_last4: "WXYZ" };
const READY = { ...WITH_KEY, model: "m-1", model_source: "settings" };
const MODELS = [{ id: "m-1", name: "Модел 1" }, { id: "m-2", name: "Модел 2" }];

const serve = (view, status = "ok", models = MODELS) => mockApi.get.mockImplementation((url, cfg) =>
  Promise.resolve({ data: cfg?.params?.with_models ? { ...view, models, models_status: status } : view }));
const id = (x) => screen.getByTestId(x);
const none = (x) => expect(screen.queryByTestId(x)).toBeNull();
const listCalls = () => mockApi.get.mock.calls.filter(([, cfg]) => cfg?.params?.with_models).length;

beforeEach(() => { jest.clearAllMocks(); mockRole = "Owner"; });

test.each(["Admin", "Accountant", "SiteManager", "Technician", undefined])("%s sees nothing and nothing is asked", (role) => {
  mockRole = role;
  const { container } = render(<AiSettings />);
  expect(container).toBeEmptyDOMElement();
  expect(mockApi.get).not.toHaveBeenCalled();
});

test("without a key: a clear message, no switch-on, no question to the provider", async () => {
  serve(EMPTY);
  render(<AiSettings />);
  expect(await screen.findByTestId("ai-state-text")).toHaveTextContent("Няма ключ, затова AI не работи. Данните се въвеждат ръчно.");
  expect(id("ai-state")).toHaveTextContent("Няма ключ");
  expect(id("ai-toggle")).toBeDisabled();
  none("ai-model"); none("ai-key-remove");
  expect(listCalls()).toBe(0);
});

test("the key is sent once and leaves the screen; then only its last 4 are shown and the models load", async () => {
  serve(EMPTY);
  const { container } = render(<AiSettings />);
  const input = await screen.findByTestId("ai-key-input");
  expect(input).toHaveAttribute("type", "password");
  expect(id("ai-key-save")).toBeDisabled();
  fireEvent.change(input, { target: { value: "to o short" } });
  expect(id("ai-key-save")).toBeDisabled();
  fireEvent.change(input, { target: { value: ` ${KEY} ` } });
  serve(WITH_KEY);
  mockApi.put.mockResolvedValue({ data: WITH_KEY });
  fireEvent.click(id("ai-key-save"));
  expect(await screen.findByTestId("ai-key-stored")).toHaveTextContent("Има записан ключ, завършва на …WXYZ");
  expect(mockApi.put.mock.calls).toEqual([["/ai/settings", { api_key: KEY }]]);
  expect(input).toHaveValue("");
  expect(container.innerHTML).not.toContain(KEY);
  expect(await screen.findByText("Модел 2")).toBeInTheDocument();
  expect(id("ai-state")).toHaveTextContent("Няма модел");
  expect(id("ai-toggle")).toBeDisabled();
});

test("the model is picked from the server's list, then AI is switched on and off", async () => {
  serve(WITH_KEY);
  render(<AiSettings />);
  await screen.findByText("Модел 1");
  mockApi.put.mockResolvedValueOnce({ data: READY });
  fireEvent.change(id("ai-model"), { target: { value: "m-1" } });
  await waitFor(() => expect(id("ai-toggle")).toBeEnabled());
  expect(mockApi.put).toHaveBeenLastCalledWith("/ai/settings", { model: "m-1" });
  mockApi.put.mockResolvedValueOnce({ data: { ...READY, enabled: true, available: true } });
  fireEvent.click(id("ai-toggle"));
  await waitFor(() => expect(id("ai-state")).toHaveTextContent("Включен"));
  expect(mockApi.put).toHaveBeenLastCalledWith("/ai/settings", { enabled: true });
  mockApi.put.mockResolvedValueOnce({ data: READY });
  await waitFor(() => expect(id("ai-toggle")).toBeEnabled());
  fireEvent.click(id("ai-toggle"));
  await waitFor(() => expect(id("ai-state")).toHaveTextContent("Изключен"));
  expect(mockApi.put).toHaveBeenLastCalledWith("/ai/settings", { enabled: false });
  expect(listCalls()).toBe(1);                              // the switch and the model ask nothing again
});

test("a refused key is said; the check button asks again", async () => {
  serve(READY, "invalid_key", []);
  render(<AiSettings />);
  expect(await screen.findByTestId("ai-check-result")).toHaveTextContent("Anthropic не приема ключа");
  expect(id("ai-model")).toBeDisabled();
  expect(id("ai-model")).toHaveValue("m-1");                // the chosen model stays visible
  serve(READY);
  fireEvent.click(id("ai-check"));
  await waitFor(() => expect(id("ai-check-result")).toHaveTextContent("Anthropic приема ключа."));
  expect(id("ai-model")).toBeEnabled();
});

test("a model the key no longer offers is said", async () => {
  serve({ ...READY, model: "m-old" });
  render(<AiSettings />);
  expect(await screen.findByTestId("ai-model-gone")).toBeInTheDocument();
});

test("the key is removed only after a yes; AI left on can still be switched off", async () => {
  serve({ ...READY, enabled: true, available: true });
  render(<AiSettings />);
  const ask = jest.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  fireEvent.click(await screen.findByTestId("ai-key-remove"));
  expect(mockApi.put).not.toHaveBeenCalled();
  mockApi.put.mockResolvedValue({ data: { ...EMPTY, model: "m-1", enabled: true } });
  fireEvent.click(id("ai-key-remove"));
  await waitFor(() => expect(id("ai-state")).toHaveTextContent("Няма ключ"));
  expect(mockApi.put).toHaveBeenCalledWith("/ai/settings", { clear_api_key: true });
  await waitFor(() => expect(id("ai-toggle")).toBeEnabled());
  ask.mockRestore();
});

test("a list of the previous key that arrives late is not shown", async () => {
  let late;
  mockApi.get.mockImplementation((url, cfg) => (cfg?.params?.with_models
    ? new Promise((r) => { late = r; }) : Promise.resolve({ data: READY })));
  render(<AiSettings />);
  await screen.findByTestId("ai-key-remove");
  const ask = jest.spyOn(window, "confirm").mockReturnValue(true);
  mockApi.put.mockResolvedValue({ data: { ...READY, key_source: "env", key_last4: null } });
  const old = late;
  fireEvent.click(id("ai-key-remove"));
  await screen.findByTestId("ai-key-env");
  await act(async () => { old({ data: { models: MODELS, models_status: "ok" } }); });
  expect(screen.queryByText("Модел 2")).toBeNull();
  ask.mockRestore();
});

test("a refusal of the server is shown and changes nothing; a server that cannot store a key says so", async () => {
  serve(EMPTY);
  const { unmount } = render(<AiSettings />);
  fireEvent.change(await screen.findByTestId("ai-key-input"), { target: { value: KEY } });
  mockApi.put.mockRejectedValue({ response: { status: 409, data: { detail: { error_code: "AI_KEY_STORE_UNAVAILABLE", message: "няма къде" } } } });
  fireEvent.click(id("ai-key-save"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("няма къде"));
  none("ai-key-stored");
  unmount();
  serve({ ...EMPTY, can_store_key: false });
  render(<AiSettings />);
  expect(await screen.findByTestId("ai-key-no-store")).toBeInTheDocument();
  none("ai-key-input");
});

test("an unreadable stored key and a failed load are said", async () => {
  serve({ ...EMPTY, stored_key_unreadable: true });
  const { unmount } = render(<AiSettings />);
  expect(await screen.findByTestId("ai-key-unreadable")).toBeInTheDocument();
  unmount();
  mockApi.get.mockRejectedValue(new Error("x"));
  render(<AiSettings />);
  expect(await screen.findByRole("alert")).toHaveTextContent("не се заредиха");
});
