// PWA-02 — a site photo: uploaded at once when online; without a connection it is kept
// encrypted on the phone with its SHA-256 and waits („Чака качване на файл“) — without a File
// Registry it never becomes final (orchestrator Q1). RC90 glue-02 (BOT6-07): the button, the
// type / size checks (FG-637) and the result row are the shared MediaUploader of WP-10; this
// file only gives it the way through the offline queue.
import { MediaUploader, uploadFile } from "@/components/media";
import { sendOrQueue } from "@/lib/offline";
import { sha256Hex } from "@/lib/offline/crypto";

/** The `upload` of MediaUploader for an object's photo: send it, or keep it on the phone. */
export async function sendOrKeep(file, ctx) {
  const r = await sendOrQueue({
    opType: "media.upload",
    projectId: ctx.contextId,
    file,
    payload: { sha256: await sha256Hex(file), size: file.size, mime: file.type, filename: file.name,
      context_type: "project", context_id: ctx.contextId },
    send: () => uploadFile(file, ctx),
  });
  return r.queued ? r : r.response;
}

export default function SitePhotoButton({ projectId, allowed = true, className = "" }) {
  // FG-639: hidden where the server would refuse the photo (role / not on the project)
  if (allowed === false) return null;
  return (
    <MediaUploader contextType="project" contextId={projectId} label="Снимка на обекта" compact={false}
      disabled={!projectId} upload={sendOrKeep} className={`[&>button]:w-full ${className}`} testId="site-photo-button" />
  );
}
