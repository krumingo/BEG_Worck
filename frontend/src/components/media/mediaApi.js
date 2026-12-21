// RC90 WP-10 — the client of /api/media (FLOW-016 interim register, FLOW-029 archive).
// One place for the calls, the client-side checks and the error texts; the server decides.
import API from "@/lib/api";
import { newIdempotencyKey } from "@/lib/idempotency";

export const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp", "image/heic"];
export const FILE_TYPES = [...PHOTO_TYPES, "application/pdf"];
export const MAX_SIZE_MB = 10;

/** Text of the first problem with a file before it is sent, or null. */
export function fileProblem(file, { accept = "photo", maxSizeMb = MAX_SIZE_MB } = {}) {
  if (!file) return "Няма файл";
  const types = accept === "file" ? FILE_TYPES : PHOTO_TYPES;
  if (!types.includes(file.type)) {
    return accept === "file" ? "Само снимка (JPEG, PNG, WebP, HEIC) или PDF" : "Само снимка (JPEG, PNG, WebP, HEIC)";
  }
  if (file.size > maxSizeMb * 1024 * 1024) return `Файлът е по-голям от ${maxSizeMb} MB`;
  return null;
}

/** The server's message for a refused call (detail.message / detail.reason / detail). */
export function errorText(err, fallback = "Неуспешна заявка") {
  const d = err && err.response && err.response.data && err.response.data.detail;
  if (!d) return fallback;
  if (typeof d === "string") return d;
  return d.message || d.reason || fallback;
}

export function errorCode(err) {
  const d = err && err.response && err.response.data && err.response.data.detail;
  return d && typeof d === "object" ? d.error_code || null : null;
}

/** POST /media/upload → {id, file_id, url, duplicate, sha256, category, tags, status, ...}. */
export async function uploadFile(file, { contextType, contextId, category, tags, comment } = {}) {
  const fd = new FormData();
  fd.append("file", file);
  if (contextType && contextId) {
    fd.append("context_type", contextType);
    fd.append("context_id", contextId);
  }
  if (category) fd.append("category", category);
  if (tags && tags.length) fd.append("tags", tags.join(","));
  if (comment) fd.append("comment", comment);
  const r = await API.post("/media/upload", fd, { headers: { "Content-Type": "multipart/form-data" } });
  return r.data;
}

/** The photo of an employee (cropped, JPEG) → the address to keep in ``avatar_url``. The server
 *  shows that address without a login only while the employee carries it (fix-10b). */
export async function uploadEmployeePhoto(userId, blob) {
  const file = new File([blob], "avatar.jpg", { type: "image/jpeg" });
  const r = await uploadFile(file, { contextType: "profile", contextId: userId });
  return `/api/media/avatar/${r.url.split("/").pop()}`;
}

/** Why the photo of an employee did not go through, for the screen. */
export function employeePhotoError(err, t) {
  if (!err || !err.response) return t("wp10.employeePhoto.noConnection");
  if (err.response.status === 403) return t("wp10.employeePhoto.noRight");
  return errorText(err, t("wp10.employeePhoto.serverError"));
}

export const getTaxonomy = () => API.get("/media/taxonomy").then((r) => r.data);
export const getGallery = (params) => API.get("/media/gallery", { params }).then((r) => r.data);
export const getMedia = (id) => API.get(`/media/${id}`).then((r) => r.data);
export const patchMedia = (id, body) => API.patch(`/media/${id}`, body).then((r) => r.data);
export const bulkTag = (fileIds, add = [], remove = []) =>
  API.post("/media/bulk-tag", { file_ids: fileIds, add, remove }).then((r) => r.data);
export const linkMedia = (mediaId, contextType, contextId) =>
  API.post("/media/link", { media_id: mediaId, context_type: contextType, context_id: contextId }).then((r) => r.data);
export const unlinkMedia = (mediaId, contextType, contextId, reason) =>
  API.post(`/media/${mediaId}/unlink`, { context_type: contextType, context_id: contextId, reason }).then((r) => r.data);
export const listMedia = (params) => API.get("/media", { params }).then((r) => r.data);

/** Archive ("изтрий") with a reason; `key` = one Idempotency-Key per confirmed dialog. */
export const archiveMedia = (id, reason, key = newIdempotencyKey()) =>
  API.post(`/media/${id}/archive`, { reason }, { headers: { "Idempotency-Key": key } }).then((r) => r.data);
/** Restore — the Owner only (Р88). */
export const restoreMedia = (id, reason, key = newIdempotencyKey()) =>
  API.post(`/media/${id}/restore`, { reason }, { headers: { "Idempotency-Key": key } }).then((r) => r.data);

/** Bytes of a protected file as an object URL (the caller revokes it). */
export async function fetchObjectUrl(url) {
  const path = String(url || "").replace(/^\/api/, "");
  const r = await API.get(path, { responseType: "blob" });
  return URL.createObjectURL(r.data);
}

export const isImage = (item) => String((item && (item.mime_type || item.content_type)) || "").startsWith("image/");
