/**
 * RC90 WP-02 — choosing the object on its own screen with big tiles (Р199) and the activity
 * from the object's SMR list (Р182). The object picker is one or several; chosen = coloured.
 */
import { useEffect, useState } from "react";
import { Building2, Check } from "lucide-react";
import { useTranslation } from "react-i18next";
import { siteTasks } from "@/lib/portal/api";
import { activityNames } from "@/lib/portal/rules";
import { BigButton, BottomSheet, Empty, FIELD, FullStep } from "./ui";

export function SiteTiles({ sites, chosen = [], onTap, testId = "site" }) {
  const { t } = useTranslation();
  const [q, setQ] = useState("");
  const s = q.trim().toLowerCase();
  const rows = (sites || []).filter((x) => !s || `${x.name} ${x.code} ${x.address_text || ""}`.toLowerCase().includes(s));
  if (!(sites || []).length) return <Empty testId="no-sites">{t("wp02.sites.none")}</Empty>;
  return (
    <>
      {sites.length > 8 && (
        <input className={`${FIELD} mb-3`} value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("wp02.search")} aria-label={t("wp02.search")} data-testid="site-search" />
      )}
      <div className="grid grid-cols-2 gap-3">
        {rows.map((x) => {
          const on = chosen.includes(x.project_id);
          return (
            <button key={x.project_id} type="button" aria-pressed={on} onClick={() => onTap(x)} data-testid={`${testId}-${x.project_id}`}
              className={`relative flex min-h-[112px] flex-col items-start justify-between gap-2 rounded-2xl border p-3.5 text-left transition-transform active:scale-[0.98] focus:outline-none focus-visible:ring-2 focus-visible:ring-ring ${on ? "border-primary bg-primary text-primary-foreground" : "border-border bg-card text-foreground"}`}>
              <Building2 className={`h-6 w-6 ${on ? "" : "text-primary"}`} aria-hidden />
              {on && <Check className="absolute right-3 top-3 h-5 w-5" aria-hidden />}
              <span className="w-full">
                <span className="line-clamp-2 text-sm font-semibold">{x.name || x.code}</span>
                {x.is_subproject && x.parent_name ? <span className={`block truncate text-xs ${on ? "" : "text-muted-foreground"}`}>{x.parent_name}</span> : null}
                {x.paused ? <span className={`block text-xs font-semibold ${on ? "" : "text-amber-600 dark:text-amber-400"}`} data-testid={`${testId}-${x.project_id}-paused`}>{t("wp02.paused.badge")}</span> : null}
              </span>
            </button>
          );
        })}
      </div>
    </>
  );
}

/** The object choice of a report: `multi` → several objects, then „Готово“. */
export function SitePicker({ open, sites, chosen, multi = false, onDone, onClose }) {
  const { t } = useTranslation();
  const [picked, setPicked] = useState(chosen || []);
  useEffect(() => { if (open) setPicked(chosen || []); }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  const tap = (x) => {
    if (!multi) { onDone([x.project_id]); return; }
    setPicked((c) => (c.includes(x.project_id) ? c.filter((i) => i !== x.project_id) : [...c, x.project_id]));
  };
  return (
    <FullStep open={open} onClose={onClose} title={t(multi ? "wp02.sites.pickMany" : "wp02.sites.pickOne")} testId="site-picker"
      footer={multi ? <BigButton onClick={() => onDone(picked)} disabled={!picked.length} data-testid="site-picker-done">{t("wp02.sites.done", { n: picked.length })}</BigButton> : null}>
      <SiteTiles sites={sites} chosen={picked} onTap={tap} testId="pick" />
    </FullStep>
  );
}

/** Activity of an object: big rows from its SMR list, or a few words typed by the person. */
export function ActivityPicker({ open, projectId, siteName, onPick, onClose }) {
  const { t } = useTranslation();
  const [names, setNames] = useState(null);
  const [text, setText] = useState("");
  useEffect(() => {
    if (!open || !projectId) return undefined;
    let alive = true;
    setNames(null);
    setText("");
    siteTasks(projectId).then((r) => { if (alive) setNames(activityNames(r)); }).catch(() => { if (alive) setNames([]); });
    return () => { alive = false; };
  }, [open, projectId]);
  const typed = text.trim();
  const rows = (names || []).filter((n) => !typed || n.toLowerCase().includes(typed.toLowerCase()));
  return (
    <BottomSheet open={open} onClose={onClose} title={siteName || t("wp02.activity.title")} testId="activity-picker">
      <input className={`${FIELD} mb-3`} value={text} onChange={(e) => setText(e.target.value)} placeholder={t("wp02.activity.search")} aria-label={t("wp02.activity.search")} data-testid="activity-text" />
      {typed && !rows.some((n) => n.toLowerCase() === typed.toLowerCase()) && (
        <BigButton tone="outline" className="mb-3" onClick={() => onPick(typed)} data-testid="activity-custom">{t("wp02.activity.use", { name: typed })}</BigButton>
      )}
      {names && !names.length && !typed && <p className="mb-3 text-sm text-muted-foreground">{t("wp02.activity.none")}</p>}
      <div className="grid gap-2">
        {rows.slice(0, 60).map((n) => (
          <button key={n} type="button" onClick={() => onPick(n)} data-testid="activity-option"
            className="min-h-[48px] rounded-xl border border-border bg-card px-4 py-2.5 text-left text-base text-foreground active:bg-muted">{n}</button>
        ))}
      </div>
    </BottomSheet>
  );
}
