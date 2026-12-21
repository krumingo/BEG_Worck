// RC90 WP-15 — tab „История“ of the project (FLOW-036): the business events in date order and,
// on the second view, the record changes (AuditEvents). Read-only projections of the server.
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { FileText, FolderKanban, HandCoins, Loader2, Pause, Receipt, Truck } from "lucide-react";
import API from "@/lib/api";
import { apiErrorText } from "@/lib/idempotency";
import { day, label, money } from "@/lib/dataControl";
import AuditEventsList from "@/components/AuditEventsList";
import { Button } from "@/components/ui/button";

export const TIMELINE_ROLES = ["Owner", "Admin", "Accountant", "SiteManager", "Technician"];
const ICONS = { general: FolderKanban, client: FileText, materials: Truck, finance: HandCoins, pause: Pause };

export function TimelineRow({ event, onOpen }) {
  const { t } = useTranslation();
  const Icon = event.kind.startsWith("invoice.") ? Receipt : ICONS[event.category] || FolderKanban;
  const p = event.params || {};
  const about = [p.no, p.title, p.party].filter(Boolean).join(" · ");
  return (
    <li className="flex gap-3 border-b border-border py-2" data-testid="timeline-event" data-kind={event.kind}>
      <Icon className="mt-0.5 h-4 w-4 flex-shrink-0 text-primary" />
      <div className="min-w-0 flex-1 space-y-0.5">
        <div className="flex flex-wrap items-baseline gap-x-3">
          <time className="font-mono text-xs text-muted-foreground">{day(event.date)}</time>
          <span className="text-sm font-medium">{label(t, `wp15.timeline.kind.${event.kind.replace(".", "_")}`, event.kind)}</span>
          {about && (event.link
            ? <button type="button" className="text-sm text-primary underline-offset-2 hover:underline" onClick={() => onOpen(event.link)}>{about}</button>
            : <span className="text-sm">{about}</span>)}
          {event.amount && (
            <span className="ml-auto font-mono text-sm">{money(event.amount.value)} {event.amount.currency === "EUR" ? "€" : event.amount.currency}</span>
          )}
        </div>
        {(p.items || []).length > 0 && (
          <p className="text-xs text-muted-foreground">
            {p.items.map((i) => `${i.name || "—"} ${i.qty ?? ""} ${i.unit || ""}`.trim()).join("; ")}
          </p>
        )}
        {p.reason && <p className="text-xs text-muted-foreground">{t("wp15.reason")}: {p.reason}</p>}
        {event.by_name && <p className="text-xs text-muted-foreground">{event.by_name}</p>}
      </div>
    </li>
  );
}

export default function ProjectTimeline({ projectId }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [view, setView] = useState("events");
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState("");
  const [category, setCategory] = useState("");
  const [newestFirst, setNewestFirst] = useState(false);

  useEffect(() => {
    let live = true;
    setData(null);
    setFailed("");
    API.get(`/projects/${projectId}/timeline`)
      .then((r) => live && setData(r.data))
      .catch((err) => live && setFailed(apiErrorText(err, t("common.error"))));
    return () => { live = false; };
  }, [projectId]); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => {
    const rows = (data?.events || []).filter((e) => !category || e.category === category);
    return newestFirst ? [...rows].reverse() : rows;
  }, [data, category, newestFirst]);
  const categories = (data?.categories || []).filter((c) => data.finance || c !== "finance");

  return (
    <section className="space-y-3 rounded-lg border border-border bg-card p-4" data-testid="project-timeline">
      <div className="flex flex-wrap items-center gap-2">
        {["events", "changes"].map((v) => (
          <Button key={v} size="sm" variant={view === v ? "default" : "outline"} onClick={() => setView(v)}
            data-testid={`timeline-view-${v}`}>{t(`wp15.timeline.view.${v}`)}</Button>
        ))}
        {view === "events" && (<>
          <select className="ml-auto rounded border border-border bg-background p-1.5 text-sm" value={category}
            aria-label={t("wp15.timeline.filter")} onChange={(e) => setCategory(e.target.value)} data-testid="timeline-category">
            <option value="">{t("wp15.timeline.all")}</option>
            {categories.map((c) => <option key={c} value={c}>{t(`wp15.timeline.category.${c}`)}</option>)}
          </select>
          <Button size="sm" variant="ghost" onClick={() => setNewestFirst((v) => !v)} data-testid="timeline-order">
            {t(newestFirst ? "wp15.timeline.newest" : "wp15.timeline.oldest")}
          </Button>
        </>)}
      </div>
      {view === "changes" ? <AuditEventsList filters={{ project_id: projectId }} /> : (<>
        {failed && <p className="text-sm text-red-400" role="alert">{failed}</p>}
        {!data && !failed && <Loader2 className="mx-auto h-6 w-6 animate-spin" />}
        {data && shown.length === 0 && <p className="py-8 text-center text-sm text-muted-foreground">{t("wp15.timeline.empty")}</p>}
        <ul>{shown.map((e) => <TimelineRow key={e.id} event={e} onOpen={navigate} />)}</ul>
      </>)}
    </section>
  );
}
