// FG-637: the phone tells the user at capture, with the server's own limits (10 MB, image
// types only); FG-639: the button is hidden where the server would refuse the photo.
// glue-02 (BOT6-07): the shared MediaUploader does it; without a connection the photo stays.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockSend = jest.fn(); const mockUpload = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: (...a) => mockUpload(...a), get: jest.fn(() => Promise.reject(new Error("no picture"))) } }));
jest.mock("@/lib/offline", () => ({ __esModule: true, sendOrQueue: (...a) => mockSend(...a) }));
jest.mock("@/lib/offline/crypto", () => ({ __esModule: true, sha256Hex: () => Promise.resolve("a".repeat(64)) }));
jest.mock("react-i18next", () => { const { tBg } = require("@/pages/portal/testKit"); return { useTranslation: () => ({ t: tBg, i18n: { language: "bg" } }) }; });

import SitePhotoButton from "@/components/offline/SitePhotoButton";

const photo = (type = "image/jpeg", size = 3) => Object.defineProperty(new File(["abc"], "снимка.jpg", { type }), "size", { value: size });
const choose = async (file) => { await act(async () => { fireEvent.change(screen.getByTestId("site-photo-button-input"), { target: { files: [file] } }); }); };
beforeEach(() => jest.clearAllMocks());

test("only images up to the server's 10 MB; the reason is on the screen", async () => {
  render(<SitePhotoButton projectId="p1" />);
  await choose(photo("image/svg+xml"));
  expect(screen.getByRole("alert").textContent).toMatch("Само снимка");
  await choose(photo("image/jpeg", 10 * 1024 * 1024 + 1));
  expect(screen.getAllByRole("alert")[0].textContent).toMatch("10 MB");
  await choose(photo("video/mp4"));
  expect(screen.getAllByRole("alert")[0].textContent).toMatch("Само снимка");
  expect(mockSend).not.toHaveBeenCalled();
  mockSend.mockResolvedValueOnce({ queued: true, localId: "l0" });      // exactly 10 MB is allowed
  await choose(photo("image/jpeg", 10 * 1024 * 1024));
  await waitFor(() => expect(mockSend).toHaveBeenCalledTimes(1));
});

test("online: one upload to the object; offline: kept on the phone with its checksum", async () => {
  render(<SitePhotoButton projectId="p1" />);
  mockSend.mockImplementationOnce(async ({ send }) => ({ queued: false, response: await send() }));
  mockUpload.mockResolvedValueOnce({ data: { id: "m1", file_id: "m1" } });
  await choose(photo());
  await screen.findByTestId("site-photo-button-row-ok");
  const [url, body] = mockUpload.mock.calls[0];
  expect([url, body.get("context_type"), body.get("context_id"), body.get("file").name]).toEqual(["/media/upload", "project", "p1", "снимка.jpg"]);
  mockSend.mockResolvedValueOnce({ queued: true, localId: "l1" });
  await choose(photo());
  await waitFor(() => expect(screen.getByTestId("site-photo-button-row-queued").textContent).toContain("Записана на телефона"));
  expect(mockSend.mock.calls[1][0]).toMatchObject({ opType: "media.upload", projectId: "p1",
    payload: { sha256: "a".repeat(64), size: 3, mime: "image/jpeg", context_type: "project", context_id: "p1" } });
});

test("hidden where the server would refuse, shown otherwise", () => {
  const { rerender } = render(<SitePhotoButton projectId="p1" allowed={false} />);
  expect(screen.queryByTestId("site-photo-button")).toBeNull();
  rerender(<SitePhotoButton projectId="p1" allowed />);
  expect(screen.getByTestId("site-photo-button")).toBeInTheDocument();
});
