// RC90 fix-03b (Р182): the old object form asks about a day over 8 h and sends again, confirmed.
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import API from "@/lib/api";
import ObjectDailyReportTab from "@/components/ObjectDailyReportTab";

jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn() }), { virtual: true });
jest.mock("react-i18next", () => ({ useTranslation: () => ({ t: (k) => k }) }));

const refusal = { response: { status: 400, data: { detail: { error_code: "OVER_8_CONFIRM_REQUIRED", message: "W0: 9 ч." } } } };

beforeEach(() => {
  API.get.mockImplementation((url) => Promise.resolve({ data: url === "/employees" ? [{ id: "w0", first_name: "W0" }]
    : url.includes("available-smr") ? { smr: [] }
      : { by_employee: [{ employee_id: "w0", entries: [{ line_id: "l1", hours_worked: 9, work_description: "A" }] }], by_smr: [] } }));
  API.post.mockReset();
});

const save = async () => {
  render(<ObjectDailyReportTab projectId="p1" />);
  fireEvent.click(await screen.findByTestId("save-daily-btn"));
};

test("confirmed → sent once more with over_8_confirmed", async () => {
  jest.spyOn(window, "confirm").mockReturnValue(true);
  API.post.mockRejectedValueOnce(refusal).mockResolvedValueOnce({ data: { ok: true } });
  await save();
  await screen.findByText("Запазено!");
  expect(API.post.mock.calls.map((c) => c[1].over_8_confirmed)).toEqual([false, true]);
});

test("not confirmed → nothing more is sent and the form does not say „saved“", async () => {
  const ask = jest.spyOn(window, "confirm").mockReturnValue(false);
  API.post.mockRejectedValueOnce(refusal);
  await save();
  await waitFor(() => expect(ask).toHaveBeenCalled());
  await waitFor(() => expect(screen.getByTestId("save-daily-btn")).not.toBeDisabled());
  expect(API.post).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Запазено!")).toBeNull();
});
