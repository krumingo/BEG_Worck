/**
 * Р169 / Етап А №8 (FLOW-024) — „Постоянни месечни разходи“ in „Режийни“.
 * The screen reads and writes the existing GET/PUT /fixed-expenses (one document a month).
 */
import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";

const mockGet = jest.fn();
const mockPut = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), put: (...a) => mockPut(...a) },
}));

// eslint-disable-next-line import/first
import FixedExpensesTab, { previousMonth, validateRows, currentMonth } from "@/components/overhead/FixedExpensesTab";

const month = (m, categories, total) => ({ data: { month: m, categories, total } });

beforeEach(() => { mockGet.mockReset(); mockPut.mockReset(); });

test("loads the current month and shows its rows and total", async () => {
  mockGet.mockResolvedValueOnce(month(currentMonth(), [
    { name: "Наем офис", amount: 2000 }, { name: "Счетоводство", amount: 800 }], 2800));
  render(<FixedExpensesTab canEdit />);
  await waitFor(() => expect(screen.getAllByTestId("fixed-expenses-row")).toHaveLength(2));
  expect(mockGet).toHaveBeenCalledWith("/fixed-expenses", { params: { month: currentMonth() } });
  expect(screen.getAllByTestId("fixed-expenses-name")[0]).toHaveValue("Наем офис");
  expect(screen.getByTestId("fixed-expenses-total")).toHaveTextContent("2");
});

test("adding a row and saving sends the whole month to PUT /fixed-expenses", async () => {
  mockGet.mockResolvedValueOnce(month(currentMonth(), [{ name: "Наем офис", amount: 2000 }], 2000));
  mockPut.mockResolvedValueOnce(month(currentMonth(), [
    { name: "Наем офис", amount: 2000 }, { name: "Телефони", amount: 150.5 }], 2150.5));
  render(<FixedExpensesTab canEdit />);
  await waitFor(() => expect(screen.getAllByTestId("fixed-expenses-row")).toHaveLength(1));
  fireEvent.click(screen.getByTestId("fixed-expenses-add"));
  const names = screen.getAllByTestId("fixed-expenses-name");
  const amounts = screen.getAllByTestId("fixed-expenses-amount");
  fireEvent.change(names[1], { target: { value: "Телефони" } });
  fireEvent.change(amounts[1], { target: { value: "150,5" } });
  fireEvent.click(screen.getByTestId("fixed-expenses-save"));
  await waitFor(() => expect(mockPut).toHaveBeenCalled());
  expect(mockPut).toHaveBeenCalledWith("/fixed-expenses", {
    month: currentMonth(),
    categories: [{ name: "Наем офис", amount: 2000 }, { name: "Телефони", amount: 150.5 }],
  });
  expect(await screen.findByTestId("fixed-expenses-notice")).toHaveTextContent("Записано");
});

test("an invalid amount or a row without a category is refused before any request", async () => {
  mockGet.mockResolvedValueOnce(month(currentMonth(), [], 0));
  render(<FixedExpensesTab canEdit />);
  await waitFor(() => expect(screen.getByTestId("fixed-expenses-empty")).toBeInTheDocument());
  fireEvent.click(screen.getByTestId("fixed-expenses-add"));
  fireEvent.change(screen.getByTestId("fixed-expenses-name"), { target: { value: "Гориво" } });
  fireEvent.change(screen.getByTestId("fixed-expenses-amount"), { target: { value: "-5" } });
  fireEvent.click(screen.getByTestId("fixed-expenses-save"));
  expect(await screen.findByTestId("fixed-expenses-error")).toHaveTextContent("Невалидна сума");
  expect(mockPut).not.toHaveBeenCalled();
  expect(validateRows([{ name: "", amount: "10" }]).error).toMatch("категория");
  expect(validateRows([{ name: "", amount: "" }])).toEqual({ categories: [] });
});

test("changing the month loads that month", async () => {
  mockGet.mockResolvedValue(month("2026-11", [], 0));
  render(<FixedExpensesTab canEdit />);
  await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByTestId("fixed-expenses-month"), { target: { value: "2026-11" } });
  await waitFor(() => expect(mockGet).toHaveBeenLastCalledWith("/fixed-expenses", { params: { month: "2026-11" } }));
});

test("copy from the previous month fills the editor but saves nothing", async () => {
  mockGet.mockResolvedValueOnce(month(currentMonth(), [], 0));
  mockGet.mockResolvedValueOnce(month(previousMonth(currentMonth()), [{ name: "Наем офис", amount: 2000 }], 2000));
  render(<FixedExpensesTab canEdit />);
  await waitFor(() => expect(screen.getByTestId("fixed-expenses-empty")).toBeInTheDocument());
  fireEvent.click(screen.getByTestId("fixed-expenses-copy-prev"));
  await waitFor(() => expect(screen.getAllByTestId("fixed-expenses-row")).toHaveLength(1));
  expect(mockGet).toHaveBeenLastCalledWith("/fixed-expenses", { params: { month: previousMonth(currentMonth()) } });
  expect(mockPut).not.toHaveBeenCalled();
  expect(previousMonth("2026-01")).toBe("2025-12");
  expect(previousMonth("2026-12")).toBe("2026-11");
});

test("forbidden: a 403 from the server is shown and nothing is editable without rights", async () => {
  mockGet.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Forbidden" } } });
  render(<FixedExpensesTab canEdit={false} />);
  expect(await screen.findByTestId("fixed-expenses-error")).toHaveTextContent("Нямате права");
  expect(screen.queryByTestId("fixed-expenses-save")).not.toBeInTheDocument();
  expect(screen.queryByTestId("fixed-expenses-add")).not.toBeInTheDocument();
  expect(screen.queryByTestId("fixed-expenses-copy-prev")).not.toBeInTheDocument();
});

test("a server refusal on save is shown, the rows stay", async () => {
  mockGet.mockResolvedValueOnce(month(currentMonth(), [{ name: "Наем офис", amount: 2000 }], 2000));
  mockPut.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Insufficient permissions" } } });
  render(<FixedExpensesTab canEdit />);
  await waitFor(() => expect(screen.getAllByTestId("fixed-expenses-row")).toHaveLength(1));
  fireEvent.click(screen.getByTestId("fixed-expenses-save"));
  expect(await screen.findByTestId("fixed-expenses-error")).toHaveTextContent("Нямате права");
  expect(screen.getAllByTestId("fixed-expenses-row")).toHaveLength(1);
});
