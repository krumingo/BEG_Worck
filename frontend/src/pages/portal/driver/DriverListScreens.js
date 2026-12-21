// RC90 WP-06 — the driver's read screens: "Фактури" (Р192(3), the photos of his trips), "Часове"
// (Р188(5), from the trips), "Минали доставки". No money anywhere (Р182).
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Archive, Camera, ChevronRight, Clock, Receipt } from "lucide-react";
import { driverDay, fmtQty, invoiceMissing, serverToday, tripsApi } from "@/lib/portal/deliveries";
import { formatDate, formatTime } from "@/lib/i18nUtils";
import { BigButton, Card, Empty, LoadState, Notice, Pill, PortalScreen } from "../delivery/ui";
import { useLoad } from "../delivery/hooks";
import {
  driverLink, DriverOnly, FileThumb, InvoicePhoto, TODAY_PATH, useDuration, useProjectNames,
} from "./common";

function DriverList(props) {
  return <DriverOnly title={props.title}><DriverListBody {...props} /></DriverOnly>;
}

function DriverListBody({ title, testId, children }) {
  const state = useLoad(() => tripsApi.my(), []);
  const names = useProjectNames(null);
  return (
    <PortalScreen title={title} back={TODAY_PATH} onReload={state.reload} loading={state.loading} testId={testId}>
      <LoadState state={state}>
        {state.data && children({ trips: state.data.trips || [], names, reload: state.reload })}
      </LoadState>
    </PortalScreen>
  );
}

const projectsOf = (trip) => [...new Set((trip.lines || []).map((ln) => ln.project_id))];

export function DriverInvoicesScreen() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [project, setProject] = useState("");
  return (
    <DriverList title={t("wp06.invoices.title")} testId="driver-invoices">
      {({ trips, names, reload }) => {
        const withPhotos = trips.filter((x) => (x.invoice_file_ids || []).length);
        const missing = trips.filter((x) => x.departed_at && invoiceMissing(x));
        const projects = [...new Set(withPhotos.flatMap(projectsOf))];
        const rows = withPhotos.filter((x) => !project || projectsOf(x).includes(project));
        return (
          <div className="space-y-4">
            {driverLink("capture") && (
              <BigButton icon={Camera} onClick={() => navigate(driverLink("capture"), { state: { from: "/portal/driver/invoices" } })} data-testid="capture-invoice">
                {t("wp06.invoices.capture")}
              </BigButton>
            )}
            {missing.map((x) => (
              <Notice key={x.id} tone="warn" testId={`missing-${x.id}`}>
                <p className="mb-2">{t("wp06.invoices.missing", { number: x.trip_number, date: formatDate(x.work_date) })}</p>
                <InvoicePhoto trip={x} onSaved={reload} testId={`missing-photo-${x.id}`} />
              </Notice>
            ))}
            {projects.length > 1 && (
              <select value={project} onChange={(e) => setProject(e.target.value)} aria-label={t("wp06.new.project")}
                data-testid="invoice-project"
                className="h-12 w-full rounded-xl border border-border bg-card px-3 text-base text-foreground">
                <option value="">{t("wp06.invoices.all_projects")}</option>
                {projects.map((p) => <option key={p} value={p}>{names.label(p)}</option>)}
              </select>
            )}
            {rows.length === 0 && !missing.length && <Empty icon={Receipt} testId="no-invoices">{t("wp06.invoices.empty")}</Empty>}
            {rows.map((x) => (
              <Card key={x.id} testId={`invoice-trip-${x.id}`}>
                <p className="text-sm font-semibold text-foreground">
                  {formatDate(x.work_date)} · <span className="font-mono text-primary">{x.trip_number}</span>
                </p>
                <p className="mb-2 break-words text-sm text-muted-foreground">{projectsOf(x).map((p) => names.label(p)).join(", ")}</p>
                <div className="flex flex-wrap gap-2">{x.invoice_file_ids.map((id) => <FileThumb key={id} fileId={id} />)}</div>
              </Card>
            ))}
          </div>
        );
      }}
    </DriverList>
  );
}

export function DriverHoursScreen() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const duration = useDuration();
  return (
    <DriverList title={t("wp06.hours.title")} testId="driver-hours">
      {({ trips, names }) => {
        const day = driverDay(trips, serverToday());
        return (
          <div className="space-y-4">
            <Card testId="hours-today">
              <p className="text-sm text-muted-foreground">{t("wp06.hours.today")}</p>
              <p className="text-3xl font-bold text-foreground" data-testid="hours-total">{duration(day.minutes)}</p>
              {day.closed && <p className="mt-1 text-sm text-emerald-300">{t("wp06.day.closed_title")}</p>}
              <ul className="mt-3 space-y-1.5 text-sm">
                {day.perProject.map((p) => (
                  <li key={p.project_id} className="flex justify-between gap-3">
                    <span className="min-w-0 break-words text-foreground">{names.label(p.project_id)}</span>
                    <span className="shrink-0 text-muted-foreground">{duration(p.minutes)}</span>
                  </li>
                ))}
              </ul>
            </Card>
            {day.trips.length === 0 && <Empty icon={Clock} testId="no-hours">{t("wp06.hours.empty")}</Empty>}
            {day.trips.map((x) => (
              <Card key={x.id} testId={`hours-trip-${x.id}`}>
                <div className="flex items-center justify-between gap-3 text-sm">
                  <span className="font-mono text-primary">{x.trip_number}</span>
                  <span className="text-muted-foreground">{formatTime(x.departed_at)} – {formatTime(x.ended_at)}</span>
                  <span className="font-semibold text-foreground">{duration(x.minutes)}</span>
                </div>
              </Card>
            ))}
            <BigButton tone="plain" icon={ChevronRight} onClick={() => navigate("/tech/my-money")} data-testid="all-hours">
              {t("wp06.hours.all")}
            </BigButton>
          </div>
        );
      }}
    </DriverList>
  );
}

export function DriverHistoryScreen() {
  const { t } = useTranslation();
  return (
    <DriverList title={t("wp06.today.history")} testId="driver-history">
      {({ trips, names }) => {
        const done = trips.filter((x) => x.status === "done");
        if (!done.length) return <Empty icon={Archive} testId="no-history">{t("wp06.past.empty")}</Empty>;
        return (
          <div className="space-y-3">
            {done.map((x) => {
              const waits = (x.lines || []).some((ln) => ln.stage === "arrived");
              return (
                <Card key={x.id} testId={`past-${x.id}`}>
                  <div className="mb-1 flex items-start justify-between gap-2">
                    <span className="text-sm font-semibold text-foreground">
                      {formatDate(x.work_date)} · <span className="font-mono text-primary">{x.trip_number}</span>
                    </span>
                    <Pill tone={waits ? "warn" : "ok"}>{waits ? t("wp06.stage.arrived") : t("wp06.past.closed")}</Pill>
                  </div>
                  {projectsOf(x).map((p) => (
                    <div key={p} className="mt-2">
                      <p className="break-words text-sm text-foreground">{names.label(p)}</p>
                      <ul className="text-sm text-muted-foreground">
                        {x.lines.filter((ln) => ln.project_id === p).map((ln) => (
                          <li key={`${ln.request_id}:${ln.line_id}:${ln.leg}`} className="break-words">
                            {ln.material_name} · {t("wp06.fact.loaded", { qty: fmtQty(ln.qty_loaded), unit: ln.unit })}
                            {ln.qty_accepted != null ? ` · ${t("wp06.fact.accepted", { qty: fmtQty(ln.qty_accepted), unit: ln.unit })}` : ""}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </Card>
              );
            })}
          </div>
        );
      }}
    </DriverList>
  );
}
