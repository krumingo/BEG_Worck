// RC90 WP-10 — one file: who / when / where it is linked; category, tags, status, comment;
// „Архивирай“ (reason, the file stays) and, for the Owner, „Върни“ (Р88).
import { useEffect, useState } from "react";
import { X, Archive, RotateCcw, Save } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { newIdempotencyKey } from "@/lib/idempotency";
import MediaThumb from "./MediaThumb";
import { archiveMedia, errorText, patchMedia, restoreMedia } from "./mediaApi";

const fmt = (iso) => (iso ? new Date(iso).toLocaleString("bg-BG") : "—");

export default function MediaDetailPanel({ item, taxonomy, role, userId, onClose, onChanged }) {
  const { t } = useTranslation();
  const [form, setForm] = useState({ category: "", status: "", tags: [], comment: "" });
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [key, setKey] = useState(newIdempotencyKey());
  useEffect(() => {
    if (!item) return;
    setForm({ category: item.category || "general", status: item.status || "uploaded",
      tags: item.tags || [], comment: item.comment || "" });
    setReason("");
    setError(null);
    setKey(newIdempotencyKey());
  }, [item]);
  if (!item) return null;
  const archived = item.status === "archived";
  const manager = ["Owner", "Admin", "SiteManager"].includes(role);
  const canEdit = !archived && role !== "Viewer";
  const labels = (list) => Object.fromEntries((list || []).map((x) => [x.code, x.label]));
  const catLabels = labels(taxonomy && taxonomy.categories);
  const relLabels = labels(taxonomy && taxonomy.relation_types);
  const tagLabels = labels(taxonomy && taxonomy.tags);

  const run = async (fn) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      if (onChanged) onChanged();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const save = () => run(async () => {
    const body = { category: form.category, tags: form.tags, comment: form.comment };
    if (manager && form.status !== item.status) body.status = form.status;
    await patchMedia(item.id, body);
  });
  const archive = () => run(async () => {
    if (!reason.trim()) throw Object.assign(new Error("reason"), { response: { data: { detail: t("wp10.detail.reasonRequired", "Посочете причина") } } });
    await archiveMedia(item.id, reason.trim(), key);
  });
  const restore = () => run(async () => {
    if (!reason.trim()) throw Object.assign(new Error("reason"), { response: { data: { detail: t("wp10.detail.reasonRequired", "Посочете причина") } } });
    await restoreMedia(item.id, reason.trim(), key);
  });
  const toggleTag = (code) => setForm((f) => ({ ...f, tags: f.tags.includes(code) ? f.tags.filter((x) => x !== code) : [...f.tags, code] }));

  return (
    <aside className="fixed inset-y-0 right-0 z-40 w-full max-w-md overflow-y-auto border-l border-border bg-card p-4 shadow-xl" data-testid="media-detail">
      <div className="mb-3 flex items-center gap-2">
        <h2 className="flex-1 truncate text-sm font-semibold">{item.filename || item.file_id}</h2>
        <Button variant="ghost" size="sm" onClick={onClose} data-testid="media-detail-close"><X className="h-4 w-4" /></Button>
      </div>
      <MediaThumb item={item} className="h-64 w-full" />
      <dl className="mt-3 grid grid-cols-3 gap-1 text-xs">
        <dt className="text-muted-foreground">{t("wp10.detail.uploadedBy", "Качил")}</dt><dd className="col-span-2">{item.owner_user_name || item.owner_user_id || "—"}</dd>
        <dt className="text-muted-foreground">{t("wp10.detail.when", "Кога")}</dt><dd className="col-span-2">{fmt(item.created_at)}</dd>
        <dt className="text-muted-foreground">{t("wp10.detail.status", "Статус")}</dt><dd className="col-span-2" data-testid="media-detail-status">{item.status_label || item.status}</dd>
        <dt className="text-muted-foreground">{t("wp10.detail.links", "Свързана с")}</dt>
        <dd className="col-span-2" data-testid="media-detail-links">
          {(item.relations || []).filter((r) => !r.removed_at).map((r) => (
            <span key={`${r.type}-${r.id}`} className="mr-1 inline-block rounded bg-muted px-1.5 py-0.5">{relLabels[r.type] || r.type}</span>
          ))}
        </dd>
        {archived && <><dt className="text-muted-foreground">{t("wp10.detail.archiveReason", "Причина")}</dt><dd className="col-span-2">{item.archive_reason || "—"}</dd></>}
      </dl>

      {canEdit && (
        <div className="mt-4 space-y-3 text-sm">
          <label className="block">
            <span className="text-xs text-muted-foreground">{t("wp10.detail.category", "Категория")}</span>
            <select className="mt-1 w-full rounded border border-border bg-background p-2" value={form.category}
              onChange={(e) => setForm((f) => ({ ...f, category: e.target.value }))} data-testid="media-detail-category">
              {Object.entries(catLabels).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
            </select>
          </label>
          {manager && (
            <label className="block">
              <span className="text-xs text-muted-foreground">{t("wp10.detail.status", "Статус")}</span>
              <select className="mt-1 w-full rounded border border-border bg-background p-2" value={form.status}
                onChange={(e) => setForm((f) => ({ ...f, status: e.target.value }))} data-testid="media-detail-status-select">
                {((taxonomy && taxonomy.statuses) || []).filter((s) => s.settable).map((s) => <option key={s.code} value={s.code}>{s.label}</option>)}
              </select>
            </label>
          )}
          <div>
            <span className="text-xs text-muted-foreground">{t("wp10.detail.tags", "Тагове")}</span>
            <div className="mt-1 flex flex-wrap gap-1">
              {Object.entries(tagLabels).map(([code, label]) => (
                <button type="button" key={code} onClick={() => toggleTag(code)} data-testid={`media-tag-${code}`}
                  className={`rounded-full border px-2 py-0.5 text-xs ${form.tags.includes(code) ? "border-primary bg-primary/10" : "border-border"}`}>{label}</button>
              ))}
            </div>
          </div>
          <label className="block">
            <span className="text-xs text-muted-foreground">{t("wp10.detail.comment", "Коментар")}</span>
            <textarea className="mt-1 w-full rounded border border-border bg-background p-2" rows={2} maxLength={500}
              value={form.comment} onChange={(e) => setForm((f) => ({ ...f, comment: e.target.value }))} />
          </label>
          <Button size="sm" disabled={busy} onClick={save} data-testid="media-detail-save"><Save className="mr-1 h-4 w-4" />{t("wp10.detail.save", "Запази")}</Button>
        </div>
      )}

      {(!archived || role === "Owner") && role !== "Viewer" && (
        <div className="mt-5 space-y-2 border-t border-border pt-3 text-sm">
          <input className="w-full rounded border border-border bg-background p-2 text-sm" placeholder={t("wp10.detail.reason", "Причина")}
            value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} data-testid="media-detail-reason" />
          {!archived && (item.owner_user_id === userId || ["Owner", "Admin"].includes(role)) && (
            <Button size="sm" variant="outline" disabled={busy} onClick={archive} data-testid="media-detail-archive">
              <Archive className="mr-1 h-4 w-4" />{t("wp10.detail.archive", "Архивирай (файлът остава)")}
            </Button>
          )}
          {archived && role === "Owner" && (
            <Button size="sm" variant="outline" disabled={busy} onClick={restore} data-testid="media-detail-restore">
              <RotateCcw className="mr-1 h-4 w-4" />{t("wp10.detail.restore", "Върни")}
            </Button>
          )}
          {item.in_use && !archived && role !== "Owner" && (
            <p className="text-xs text-muted-foreground">{t("wp10.detail.inUse", "Свързана със запис — архивира я само Собственикът")}</p>
          )}
        </div>
      )}
      {error && <p className="mt-2 text-xs text-red-500" role="alert" data-testid="media-detail-error">{error}</p>}
    </aside>
  );
}
