// RC90 WP-02 — the works of one object (or one person): activity, hours, note, photos.
import { useState } from "react";
import { Camera, MessageSquarePlus, Plus, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { MediaUploader } from "@/components/media";
import { emptyItem, needsPhoto } from "@/lib/portal/rules";
import { ActivityPicker } from "./pickers";
import { FIELD, HoursStepper } from "./ui";

export default function WorkRows({ projectId, siteName, items, onChange, photos = true, testId = "work" }) {
  const { t } = useTranslation();
  const [picking, setPicking] = useState(null);           // index of the row whose activity is chosen
  const [noteOpen, setNoteOpen] = useState({});
  const set = (i, patch) => onChange(items.map((it, k) => (k === i ? { ...it, ...patch } : it)));
  const pick = (name) => {
    if (picking === items.length) onChange([...items, { ...emptyItem(), activity: name }]);
    else set(picking, { activity: name });
    setPicking(null);
  };
  return (
    <div className="space-y-3">
      {items.map((it, i) => (
        // eslint-disable-next-line react/no-array-index-key
        <div key={i} className="rounded-xl border border-border bg-background p-3" data-testid={`${testId}-${i}`}>
          <div className="mb-2 flex items-center gap-2">
            <button type="button" onClick={() => setPicking(i)} data-testid={`${testId}-${i}-activity`}
              className={`min-h-[44px] flex-1 rounded-lg px-2 text-left text-base font-medium active:bg-muted ${it.activity ? "text-foreground" : "text-primary"}`}>
              {it.activity || t("wp02.activity.pick")}
            </button>
            {(items.length > 1 || it.activity) && (
              <button type="button" onClick={() => onChange(items.filter((_, k) => k !== i))} aria-label={t("wp02.remove")} data-testid={`${testId}-${i}-remove`}
                className="flex h-11 w-11 items-center justify-center rounded-lg text-muted-foreground active:bg-muted"><Trash2 className="h-4 w-4" /></button>
            )}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <HoursStepper value={it.hours} onChange={(hours) => set(i, { hours })} label={it.activity} testId={`${testId}-${i}-hours`} />
            <div className="flex items-center gap-2">
              {!noteOpen[i] && !it.notes && (
                <button type="button" onClick={() => setNoteOpen((n) => ({ ...n, [i]: true }))} aria-label={t("wp02.note")} data-testid={`${testId}-${i}-note-open`}
                  className="flex h-11 w-11 items-center justify-center rounded-xl border border-border text-muted-foreground active:bg-muted"><MessageSquarePlus className="h-5 w-5" /></button>
              )}
            </div>
          </div>
          {(noteOpen[i] || it.notes) && (
            <input className={`${FIELD} mt-2`} value={it.notes} onChange={(e) => set(i, { notes: e.target.value })} placeholder={t("wp02.note")} aria-label={t("wp02.note")} data-testid={`${testId}-${i}-note`} />
          )}
          {needsPhoto(it) && (
            <p className="mt-2 flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-foreground" role="status" data-testid={`${testId}-${i}-risky`}>
              <Camera className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" aria-hidden />{t("wp02.risky.warn")}
            </p>
          )}
          {photos && it.activity && projectId && (
            <div className="mt-2">
              <MediaUploader contextType="project" contextId={projectId} category="during" multiple label={t("wp02.photo")} testId={`${testId}-${i}-photo`}
                onUploaded={(res) => set(i, { file_ids: [...new Set([...(it.file_ids || []), ...res.map((r) => r.file_id || r.id)])] })} />
            </div>
          )}
        </div>
      ))}
      <button type="button" onClick={() => setPicking(items.length)} data-testid={`${testId}-add`}
        className="flex min-h-[48px] w-full items-center justify-center gap-2 rounded-xl border border-dashed border-border text-sm font-semibold text-primary active:bg-muted">
        <Plus className="h-5 w-5" aria-hidden />{t("wp02.activity.add")}
      </button>
      <ActivityPicker open={picking !== null} projectId={projectId} siteName={siteName} onPick={pick} onClose={() => setPicking(null)} />
    </div>
  );
}
