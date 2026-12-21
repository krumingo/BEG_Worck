import { askPauseReason, pausedToday, sendLabor, sendWithPauseReason } from "@/lib/pausedObject";

const refuse = (status, detail) => ({ response: { status, data: { detail } } });
const PAUSED = refuse(422, { error_code: "PROJECT_PAUSED_REASON_REQUIRED", message: "Обектът е временно спрян от 01.12.2026." });
const OVER8 = refuse(400, { error_code: "OVER_8_CONFIRM_REQUIRED", message: "9 ч." });
const t = (k) => k;
afterEach(() => jest.restoreAllMocks());

test("the warning is shown, the reason is asked and sent once more", async () => {
  const prompt = jest.spyOn(window, "prompt").mockReturnValue("  охрана ");
  const send = jest.fn().mockRejectedValueOnce(PAUSED).mockResolvedValueOnce("ok");
  expect(await sendWithPauseReason(send, null, askPauseReason(t))).toBe("ok");
  expect(prompt.mock.calls[0][0]).toBe("Обектът е временно спрян от 01.12.2026.\n\nwp03.pausedAsk");
  expect(send.mock.calls).toEqual([[{}], [{ pause_reason: "охрана" }]]);
});

test("no reason → nothing is sent again; another error passes through", async () => {
  jest.spyOn(window, "prompt").mockReturnValue("  ");
  const send = jest.fn().mockRejectedValue(PAUSED);
  expect(await sendWithPauseReason(send, null, askPauseReason(t))).toBeNull();
  expect(send).toHaveBeenCalledTimes(1);
  const other = new Error("x");
  await expect(sendWithPauseReason(jest.fn().mockRejectedValue(other), null, () => "y")).rejects.toBe(other);
});

test("over 8 h and a paused object are both asked, once each, in any order", async () => {
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  const prompt = jest.spyOn(window, "prompt").mockReturnValue("охрана");
  const both = { over_8_confirmed: true, pause_reason: "охрана" };
  for (const order of [[OVER8, PAUSED], [PAUSED, OVER8]]) {
    const send = jest.fn().mockRejectedValueOnce(order[0]).mockRejectedValueOnce(order[1]).mockResolvedValueOnce("ok");
    expect(await sendLabor(send, t)).toBe("ok");
    expect(send).toHaveBeenCalledTimes(3);
    expect(send).toHaveBeenLastCalledWith(both);
  }
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(prompt).toHaveBeenCalledTimes(2);
});

test("a pause from a later day does not hold today", () => {
  const now = new Date(2026, 11, 21);
  expect(pausedToday({ from: "2026-12-21" }, now)).toBe(true);
  expect(pausedToday({ from: "2026-12-22" }, now)).toBe(false);
  expect(pausedToday(null, now)).toBe(false);
});
