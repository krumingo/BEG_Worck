/**
 * RC90 WP-10 — the shared upload component, the gallery and the detail panel.
 * The server decides (backend/tests/test_wp10_01_media_register.py); these tests check
 * that the screens send the right calls and show the server's answer.
 */
import React from "react";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";

jest.mock("react-i18next", () => ({ __esModule: true, useTranslation: () => ({ t: (key, def) => def || key }) }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));

import API from "@/lib/api";
import MediaUploader, { MEDIA_UPLOADER_PROPS } from "../MediaUploader";
import ProjectGallery from "../ProjectGallery";
import MediaDetailPanel from "../MediaDetailPanel";
import { fileProblem } from "../mediaApi";

const TAXONOMY = {
  categories: [{ code: "general", label: "Общи снимки" }, { code: "receipt", label: "Бележка / фактура" }],
  statuses: [{ code: "uploaded", label: "Качена", settable: true }, { code: "for_act", label: "За актуване", settable: true },
    { code: "archived", label: "Архивирана", settable: false }],
  relation_types: [{ code: "project", label: "Обект" }, { code: "ocrIntake", label: "Бележка / бон" }],
  tags: [{ code: "facade", label: "Фасада", aliases: [] }],
};

beforeAll(() => {
  global.URL.createObjectURL = jest.fn(() => "blob:x");
  global.URL.revokeObjectURL = jest.fn();
});
beforeEach(() => {
  API.get.mockReset();
  API.post.mockReset();
  API.patch.mockReset();
});

const jpeg = (name = "a.jpg") => new File([new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2])], name, { type: "image/jpeg" });

describe("MediaUploader", () => {
  it("documents every prop it takes", () => {
    for (const p of ["contextType", "contextId", "category", "tags", "accept", "multiple", "onUploaded"]) {
      expect(MEDIA_UPLOADER_PROPS[p]).toBeTruthy();
    }
  });

  it("sends the file with its record and reports a duplicate as the same file", async () => {
    API.post.mockResolvedValueOnce({ data: { id: "m1", file_id: "m1", url: "/api/media/file/m1.jpg", duplicate: true, mime_type: "image/jpeg" } });
    API.get.mockResolvedValue({ data: new Blob(["x"]) });
    const onUploaded = jest.fn();
    render(<MediaUploader contextType="dailyReport" contextId="dr-1" category="during" tags={["facade"]} onUploaded={onUploaded} />);
    await act(async () => {
      fireEvent.change(screen.getByTestId("media-uploader-input"), { target: { files: [jpeg()] } });
    });
    await waitFor(() => expect(onUploaded).toHaveBeenCalled());
    const [url, fd] = API.post.mock.calls[0];
    expect(url).toBe("/media/upload");
    expect(fd.get("context_type")).toBe("dailyReport");
    expect(fd.get("context_id")).toBe("dr-1");
    expect(fd.get("category")).toBe("during");
    expect(fd.get("tags")).toBe("facade");
    expect(onUploaded.mock.calls[0][0][0].file_id).toBe("m1");
    expect(screen.getByTestId("media-uploader-row-dup")).toBeTruthy();
  });

  it("refuses a wrong type before sending and shows the server's refusal", async () => {
    const onError = jest.fn();
    render(<MediaUploader onError={onError} />);
    const svg = new File(["<svg/>"], "x.svg", { type: "image/svg+xml" });
    await act(async () => {
      fireEvent.change(screen.getByTestId("media-uploader-input"), { target: { files: [svg] } });
    });
    expect(API.post).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalled();
    API.post.mockRejectedValueOnce({ response: { data: { detail: { error_code: "MEDIA_DUPLICATE_ARCHIVED", file_id: "m9" } } } });
    await act(async () => {
      fireEvent.change(screen.getByTestId("media-uploader-input"), { target: { files: [jpeg()] } });
    });
    expect(screen.getAllByTestId("media-uploader-row-error").length).toBe(2);
    expect(screen.getByText(/архивирана/)).toBeTruthy();
  });

  it("BOT6-07: takes another upload path (receipt, offline queue) with the same checks", async () => {
    const upload = jest.fn()
      .mockResolvedValueOnce({ id: "rc-1", status: "draft" })
      .mockResolvedValueOnce({ queued: true, localId: "l-1" });
    const onUploaded = jest.fn();
    render(<MediaUploader contextType="project" contextId="p1" upload={upload} onUploaded={onUploaded} multiple />);
    const svg = new File(["<svg/>"], "x.svg", { type: "image/svg+xml" });
    await act(async () => {
      fireEvent.change(screen.getByTestId("media-uploader-input"), { target: { files: [jpeg("bon.jpg"), jpeg("wall.jpg"), svg] } });
    });
    await waitFor(() => expect(onUploaded).toHaveBeenCalled());
    expect(API.post).not.toHaveBeenCalled();
    expect(upload).toHaveBeenCalledTimes(2);                  // the wrong type never leaves the phone
    expect(upload.mock.calls[0][1]).toEqual({ contextType: "project", contextId: "p1", category: undefined, tags: undefined });
    expect(onUploaded.mock.calls[0][0]).toEqual([{ id: "rc-1", status: "draft" }, { queued: true, localId: "l-1" }]);
    expect(screen.getByTestId("media-uploader-row-ok")).toBeTruthy();
    expect(screen.getByTestId("media-uploader-row-queued")).toBeTruthy();
    expect(screen.queryByTestId("media-thumb-file")).toBeNull();
    expect(MEDIA_UPLOADER_PROPS.upload).toBeTruthy();
  });

  it("accepts a PDF only in file mode", () => {
    const pdf = new File(["%PDF-1.4"], "f.pdf", { type: "application/pdf" });
    expect(fileProblem(pdf, { accept: "photo" })).toBeTruthy();
    expect(fileProblem(pdf, { accept: "file" })).toBeNull();
  });
});

describe("ProjectGallery", () => {
  const items = [
    { id: "m1", file_id: "m1", url: "/api/media/file/m1.jpg", mime_type: "image/jpeg", category: "receipt",
      status: "uploaded", tags: [], via: ["ocrIntake"], created_at: "2026-12-20T10:00:00Z", owner_user_name: "Техник" },
    { id: "m2", file_id: "m2", url: "/api/media/file/m2.pdf", mime_type: "application/pdf", category: "general",
      status: "uploaded", tags: [], via: ["project"], created_at: "2026-12-19T10:00:00Z" },
  ];
  const route = (gallery) => (url, cfg) => {
    if (url === "/media/taxonomy") return Promise.resolve({ data: TAXONOMY });
    if (url === "/media/gallery") return Promise.resolve({ data: gallery(cfg.params) });
    return Promise.resolve({ data: new Blob(["x"]) });
  };

  it("shows the project's files from every record and filters on the server", async () => {
    const seen = [];
    API.get.mockImplementation(route((params) => { seen.push(params); return { items, total: 2, counts: { category: {}, status: {} } }; }));
    render(<ProjectGallery projectId="p1" role="Owner" userId="owner" />);
    await waitFor(() => expect(screen.getAllByTestId("gallery-item").length).toBe(2));
    expect(screen.getAllByText("Бележка / бон").length).toBe(2);   // the filter option + the badge
    expect(seen[0]).toEqual({ project_id: "p1" });
    await act(async () => {
      fireEvent.change(screen.getByTestId("gallery-filter-category"), { target: { value: "receipt" } });
    });
    await waitFor(() => expect(seen[seen.length - 1]).toEqual({ project_id: "p1", category: "receipt" }));
    expect(screen.getByTestId("gallery-filter-archived")).toBeTruthy();   // Owner/Admin only
  });

  it("tags the selected files in one call; the Viewer gets no upload and no selection", async () => {
    API.get.mockImplementation(route(() => ({ items, total: 2, counts: { category: {}, status: {} } })));
    API.post.mockResolvedValue({ data: { changed: ["m1"], count: 1 } });
    const { unmount } = render(<ProjectGallery projectId="p1" role="SiteManager" userId="sm" />);
    await waitFor(() => expect(screen.getAllByTestId("gallery-item").length).toBe(2));
    expect(screen.queryByTestId("gallery-filter-archived")).toBeNull();
    fireEvent.click(screen.getByTestId("gallery-select-mode"));
    fireEvent.click(screen.getAllByTestId("gallery-item")[0]);
    fireEvent.change(screen.getByTestId("gallery-bulk-tag"), { target: { value: "facade" } });
    await act(async () => { fireEvent.click(screen.getByTestId("gallery-bulk-apply")); });
    expect(API.post).toHaveBeenCalledWith("/media/bulk-tag", { file_ids: ["m1"], add: ["facade"], remove: [] });
    unmount();
    render(<ProjectGallery projectId="p1" role="Viewer" userId="v" />);
    await waitFor(() => expect(screen.getAllByTestId("gallery-item").length).toBe(2));
    expect(screen.queryByTestId("gallery-upload")).toBeNull();
    expect(screen.queryByTestId("gallery-select-mode")).toBeNull();
  });
});

describe("MediaDetailPanel", () => {
  const base = { id: "m1", file_id: "m1", url: "/api/media/file/m1.jpg", mime_type: "image/jpeg", category: "general",
    status: "uploaded", tags: [], relations: [{ type: "project", id: "p1" }], owner_user_id: "tech", in_use: false };

  it("archives with a reason and an Idempotency-Key; no reason → nothing sent", async () => {
    API.get.mockResolvedValue({ data: new Blob(["x"]) });
    API.post.mockResolvedValue({ data: { status: "archived" } });
    const onChanged = jest.fn();
    render(<MediaDetailPanel item={base} taxonomy={TAXONOMY} role="Technician" userId="tech" onChanged={onChanged} onClose={() => {}} />);
    await act(async () => { fireEvent.click(screen.getByTestId("media-detail-archive")); });
    expect(API.post).not.toHaveBeenCalled();
    expect(screen.getByTestId("media-detail-error")).toBeTruthy();
    fireEvent.change(screen.getByTestId("media-detail-reason"), { target: { value: "размазана" } });
    await act(async () => { fireEvent.click(screen.getByTestId("media-detail-archive")); });
    const [url, body, cfg] = API.post.mock.calls[0];
    expect(url).toBe("/media/m1/archive");
    expect(body).toEqual({ reason: "размазана" });
    expect(cfg.headers["Idempotency-Key"]).toBeTruthy();
    expect(onChanged).toHaveBeenCalled();
    expect(screen.queryByTestId("media-detail-status-select")).toBeNull();   // the uploader sets no status
  });

  it("only the Owner sees „Върни“ on an archived file", () => {
    API.get.mockResolvedValue({ data: new Blob(["x"]) });
    const archived = { ...base, status: "archived", archive_reason: "x" };
    const { unmount } = render(<MediaDetailPanel item={archived} taxonomy={TAXONOMY} role="Admin" userId="a" onClose={() => {}} />);
    expect(screen.queryByTestId("media-detail-restore")).toBeNull();
    unmount();
    render(<MediaDetailPanel item={archived} taxonomy={TAXONOMY} role="Owner" userId="o" onClose={() => {}} />);
    expect(screen.getByTestId("media-detail-restore")).toBeTruthy();
  });

  it("a manager changes the status through PATCH", async () => {
    API.get.mockResolvedValue({ data: new Blob(["x"]) });
    API.patch.mockResolvedValue({ data: {} });
    render(<MediaDetailPanel item={base} taxonomy={TAXONOMY} role="SiteManager" userId="sm" onClose={() => {}} onChanged={() => {}} />);
    fireEvent.change(screen.getByTestId("media-detail-status-select"), { target: { value: "for_act" } });
    fireEvent.click(screen.getByTestId("media-tag-facade"));
    await act(async () => { fireEvent.click(screen.getByTestId("media-detail-save")); });
    expect(API.patch).toHaveBeenCalledWith("/media/m1", { category: "general", tags: ["facade"], comment: "", status: "for_act" });
  });
});
