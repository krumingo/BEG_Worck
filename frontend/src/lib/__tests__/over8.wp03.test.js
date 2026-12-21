import { askOver8, over8People, over8Refusal, sendWithOver8 } from "@/lib/over8";

const refusal = { response: { status: 400, data: { detail: { error_code: "OVER_8_CONFIRM_REQUIRED", message: "W0: 9 ч.", total_hours: 9 } } } };

test("sums the lines being sent with what the person already has that day", () => {
  const entries = [{ worker_id: "a", worker_name: "А", hours: 4 }, { worker_id: "a", hours: 1 }, { worker_id: "b", worker_name: "Б", hours: 8 }];
  expect(over8People(entries)).toEqual([]);
  expect(over8People(entries, { a: { total_hours: 4 } })).toEqual([{ worker_id: "a", name: "А", total: 9 }]);
});

test("the drafts this send replaces are not counted twice", () => {
  expect(over8People([{ worker_id: "a", hours: 8 }], { a: { total_hours: 8 } }, [{ worker_id: "a", hours: 8 }])).toEqual([]);
});

test("the server asks → confirm → sent once more, confirmed", async () => {
  const send = jest.fn().mockRejectedValueOnce(refusal).mockResolvedValueOnce("ok");
  const ask = jest.fn(() => true);
  expect(await sendWithOver8(send, false, ask)).toBe("ok");
  expect(ask).toHaveBeenCalledWith("W0: 9 ч.");
  expect(send.mock.calls).toEqual([[false], [true]]);
});

test("not confirmed → nothing is sent again; another error passes through", async () => {
  const send = jest.fn().mockRejectedValue(refusal);
  expect(await sendWithOver8(send, false, () => false)).toBeNull();
  expect(send).toHaveBeenCalledTimes(1);
  const other = new Error("x");
  await expect(sendWithOver8(jest.fn().mockRejectedValue(other), false, () => true)).rejects.toBe(other);
  expect(over8Refusal(other)).toBeNull();
});

test("every form asks the same question: the server's text and „Потвърждавам“", () => {
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  expect(askOver8((k) => k)("W0: 9 ч.")).toBe(true);
  expect(confirm).toHaveBeenCalledWith("W0: 9 ч.\n\nwp03.over8Ask");
  confirm.mockRestore();
});
