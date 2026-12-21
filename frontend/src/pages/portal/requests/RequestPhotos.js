// RC90 fix-06 (BOT6-07) — the photos of a request, through the shared uploader of WP-10. The
// server gives only the files the person may see.
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { listMedia, MediaThumb, MediaUploader } from "@/components/media";
import { canCreateRequest } from "@/lib/portal/deliveries";
import { Card, Notice } from "../delivery/ui";
import { useLoad } from "../delivery/hooks";

export default function RequestPhotos({ requestId }) {
  const { t } = useTranslation();
  const { user } = useAuth();
  const state = useLoad(() => listMedia({ context_type: "materialRequest", context_id: requestId }), [requestId]);
  const photos = Array.isArray(state.data) ? state.data : [];
  const may = canCreateRequest(user?.role);
  if (!may && !photos.length) return null;
  return (
    <Card testId="request-photos">
      <h2 className="mb-2 text-sm font-semibold text-foreground">{t("wp06.photos.title")}</h2>
      {photos.length > 0 && <div className="mb-3 flex flex-wrap gap-2" data-testid="request-photo-list">
        {photos.map((p) => <MediaThumb key={p.id} item={p} />)}</div>}
      {state.error && <Notice tone="warn" testId="photos-error">{t("wp06.photos.failed")}</Notice>}
      {may && <MediaUploader contextType="materialRequest" contextId={requestId} multiple compact={false} className="[&>button]:w-full"
        testId="request-photo" label={t("wp06.photos.add")} showList={false} onUploaded={state.reload} />}
    </Card>
  );
}
