// RC90 WP-10 — the photos of one project (FLOW-029 §Галерия и филтри): every file that
// belongs to the project, whatever record brought it (project, daily report, delivery,
// receipt …). Filters, mass tagging, the detail panel, upload to the project.
import { useCallback, useEffect, useMemo, useState } from "react";
import { RefreshCw, Tags, CheckSquare } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import MediaThumb from "./MediaThumb";
import MediaUploader from "./MediaUploader";
import MediaDetailPanel from "./MediaDetailPanel";
import { bulkTag, errorText, getGallery, getMedia, getTaxonomy } from "./mediaApi";

const LOAD_FAILED = "Снимките не се заредиха";
const EMPTY = { category: "", status: "", tag: "", relation_type: "", date_from: "", date_to: "", include_archived: false };

export default function ProjectGallery({ projectId, role, userId, canUpload = true }) {
  const { t } = useTranslation();
  const [taxonomy, setTaxonomy] = useState(null);
  const [filters, setFilters] = useState(EMPTY);
  const [data, setData] = useState({ items: [], total: 0, counts: { category: {}, status: {} } });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [selected, setSelected] = useState([]);
  const [selectMode, setSelectMode] = useState(false);
  const [bulkCode, setBulkCode] = useState("");
  const [open, setOpen] = useState(null);
  const admin = ["Owner", "Admin"].includes(role);

  useEffect(() => { getTaxonomy().then(setTaxonomy).catch(() => setTaxonomy(null)); }, []);

  const load = useCallback(async () => {
    if (!projectId) return;
    setLoading(true);
    setError(null);
    const params = { project_id: projectId };
    Object.entries(filters).forEach(([k, v]) => { if (v) params[k] = v; });
    try {
      setData(await getGallery(params));
    } catch (err) {
      setError(errorText(err, LOAD_FAILED));
      setData({ items: [], total: 0, counts: { category: {}, status: {} } });
    } finally {
      setLoading(false);
    }
  }, [projectId, filters]);
  useEffect(() => { load(); setSelected([]); }, [load]);

  const label = useMemo(() => {
    const m = (list) => Object.fromEntries((list || []).map((x) => [x.code, x.label]));
    return { cat: m(taxonomy && taxonomy.categories), st: m(taxonomy && taxonomy.statuses),
      rel: m(taxonomy && taxonomy.relation_types), tag: m(taxonomy && taxonomy.tags) };
  }, [taxonomy]);

  const openItem = async (item) => {
    try { setOpen(await getMedia(item.id)); } catch { setOpen(item); }
  };
  const toggle = (id) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  const applyBulk = async () => {
    if (!bulkCode || !selected.length) return;
    try {
      await bulkTag(selected, [bulkCode], []);
      setSelected([]);
      load();
    } catch (err) {
      setError(errorText(err));
    }
  };
  const set = (k) => (e) => setFilters((f) => ({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));
  const select = (k, map, all) => (
    <select className="rounded border border-border bg-background p-1.5 text-xs" value={filters[k]} onChange={set(k)} data-testid={`gallery-filter-${k}`}>
      <option value="">{all}</option>
      {Object.entries(map).map(([code, l]) => <option key={code} value={code}>{l}</option>)}
    </select>
  );

  if (!projectId) return <p className="text-sm text-muted-foreground" data-testid="gallery-no-project">{t("wp10.gallery.pickProject", "Изберете обект")}</p>;
  return (
    <div className="space-y-3" data-testid="project-gallery">
      <div className="flex flex-wrap items-center gap-2">
        {select("category", label.cat, t("wp10.gallery.allCategories", "Всички категории"))}
        {select("status", label.st, t("wp10.gallery.allStatuses", "Всички статуси"))}
        {select("tag", label.tag, t("wp10.gallery.allTags", "Всички тагове"))}
        {select("relation_type", label.rel, t("wp10.gallery.allSources", "От всички записи"))}
        <input type="date" className="rounded border border-border bg-background p-1 text-xs" value={filters.date_from} onChange={set("date_from")} data-testid="gallery-filter-from" />
        <input type="date" className="rounded border border-border bg-background p-1 text-xs" value={filters.date_to} onChange={set("date_to")} data-testid="gallery-filter-to" />
        {admin && (
          <label className="flex items-center gap-1 text-xs">
            <input type="checkbox" checked={filters.include_archived} onChange={set("include_archived")} data-testid="gallery-filter-archived" />
            {t("wp10.gallery.showArchived", "и архивираните")}
          </label>
        )}
        <Button variant="ghost" size="sm" onClick={load} data-testid="gallery-refresh"><RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} /></Button>
        <span className="ml-auto text-xs text-muted-foreground" data-testid="gallery-total">{t("wp10.gallery.total", "Файлове")}: {data.total}</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {canUpload && role !== "Viewer" && (
          <MediaUploader contextType="project" contextId={projectId} multiple accept="file" capture={false}
            label={t("wp10.gallery.upload", "Качи към обекта")} onUploaded={load} testId="gallery-upload" />
        )}
        {role !== "Viewer" && (
          <Button variant={selectMode ? "default" : "outline"} size="sm" onClick={() => { setSelectMode(!selectMode); setSelected([]); }} data-testid="gallery-select-mode">
            <CheckSquare className="mr-1 h-4 w-4" />{t("wp10.gallery.select", "Избор")}
          </Button>
        )}
        {selectMode && (
          <>
            <select className="rounded border border-border bg-background p-1.5 text-xs" value={bulkCode} onChange={(e) => setBulkCode(e.target.value)} data-testid="gallery-bulk-tag">
              <option value="">{t("wp10.gallery.pickTag", "Таг…")}</option>
              {Object.entries(label.tag).map(([code, l]) => <option key={code} value={code}>{l}</option>)}
            </select>
            <Button size="sm" disabled={!bulkCode || !selected.length} onClick={applyBulk} data-testid="gallery-bulk-apply">
              <Tags className="mr-1 h-4 w-4" />{t("wp10.gallery.tagSelected", "Тагни избраните")} ({selected.length})
            </Button>
          </>
        )}
      </div>
      {error && <p className="text-xs text-red-500" role="alert" data-testid="gallery-error">{error === LOAD_FAILED ? t("wp10.gallery.loadFailed", LOAD_FAILED) : error}</p>}
      {!loading && data.items.length === 0 && !error && (
        <p className="text-sm text-muted-foreground" data-testid="gallery-empty">{t("wp10.gallery.empty", "Няма снимки по тези филтри")}</p>
      )}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-6">
        {data.items.map((item) => (
          <button type="button" key={item.id} data-testid="gallery-item"
            onClick={() => (selectMode ? toggle(item.id) : openItem(item))}
            className={`text-left rounded-lg border p-1 ${selected.includes(item.id) ? "border-primary ring-2 ring-primary" : "border-border"} ${item.status === "archived" ? "opacity-50" : ""}`}>
            <MediaThumb item={item} className="h-28 w-full" />
            <div className="mt-1 truncate text-[11px] font-medium">{label.cat[item.category] || item.category_label}</div>
            <div className="truncate text-[10px] text-muted-foreground">
              {(item.created_at || "").slice(0, 10)} · {item.owner_user_name || ""}
            </div>
            <div className="flex flex-wrap gap-0.5">
              <span className="rounded bg-muted px-1 text-[10px]">{label.st[item.status] || item.status_label}</span>
              {(item.via || []).map((v) => <span key={v} className="rounded bg-muted px-1 text-[10px]">{label.rel[v] || v}</span>)}
            </div>
          </button>
        ))}
      </div>
      <MediaDetailPanel item={open} taxonomy={taxonomy} role={role} userId={userId}
        onClose={() => setOpen(null)} onChanged={() => { setOpen(null); load(); }} />
    </div>
  );
}
