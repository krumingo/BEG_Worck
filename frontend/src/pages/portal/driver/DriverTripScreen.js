// RC90 WP-06 — "Моят курс" (Р187, Р188, Р192(2)): loading → invoice photo → departure →
// unloading → waiting for the technician. The driver never accepts for the site (Р186).
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { CheckCheck, CheckCircle2, Hand, PackageOpen, PencilLine, Truck, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  canDepart, fmtQty, groupBySource, invoiceMissing, serverToday, tripsApi, unmarkedLines,
} from "@/lib/portal/deliveries";
import { formatTime } from "@/lib/i18nUtils";
import { BigButton, BottomSheet, Card, Empty, LineName, LoadState, Notice, PortalScreen } from "../delivery/ui";
import { useFieldUser, useLoad, useSend } from "../delivery/hooks";
import { sourceLabel } from "../requests/parts";
import LoadSheet from "./LoadSheet";
import TripKm, { useTripKm } from "./TripKm";
import {
  DriverOnly, InvoicePhoto, LoadPill, NavigateLink, TODAY_PATH, useDuration, useProjectNames,
} from "./common";

const POOL_PATH = "/portal/driver/pool";

export default function DriverTripScreen() {
  const { t } = useTranslation();
  return <DriverOnly title={t("wp06.trip.title")}><Trip /></DriverOnly>;
}

/** Unloaded lines of my trips the technician has not counted yet. */
export const waitingLines = (trips) => (trips || []).flatMap((x) => (x.lines || [])
  .filter((ln) => ln.stage === "arrived").map((ln) => ({ ...ln, trip_number: x.trip_number })));

/** The trip that ended last today and still has no kilometres at the end. */
export const endedWithoutKm = (trips) => {
  const done = (trips || []).filter((x) => x.status === "done" && x.departed_at && x.work_date === serverToday())
    .sort((a, b) => String(b.ended_at || "").localeCompare(String(a.ended_at || "")));
  return done[0] && done[0].km_end == null ? done[0] : null;
};

function Trip() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const state = useLoad(async () => {
    const [mine, pool] = await Promise.all([tripsApi.my(), tripsApi.pool().catch(() => [])]);
    return { ...mine, pool };
  }, []);
  const names = useProjectNames(state.data && state.data.pool);
  const { user, known } = useFieldUser();
  const { run, busy, error, clearError } = useSend(t);
  const duration = useDuration();
  const [line, setLine] = useState(null);
  const [askInvoice, setAskInvoice] = useState(false);
  const [ended, setEnded] = useState(null);
  const { active: trip = null, trips = [] } = state.data || {};
  const waiting = waitingLines(trips);
  const kms = useTripKm();
  const late = trip || ended ? null : endedWithoutKm(trips);

  const act = async (name, url, body) => {
    const r = await run(name, url, body);
    await state.reload();
    return r;
  };
  const depart = async (current, withoutInvoice) => {
    if (!withoutInvoice && invoiceMissing(current)) { clearError(); setAskInvoice(true); return; }
    const r = await act("depart", tripsApi.url(current.id, "depart"), withoutInvoice ? { without_invoice: true } : {});
    if (!r) return;
    setAskInvoice(false);
    if (r.trip.status === "done") setEnded(r.trip); // nothing was loaded: no road, no hours
  };
  const unload = async (projectId) => {
    const r = await act(`unload-${projectId}`, tripsApi.stopUrl(trip.id, projectId, "unload"), {});
    if (r && r.trip.status === "done") setEnded(r.trip);
  };

  return (
    <PortalScreen title={t("wp06.trip.title")} back={TODAY_PATH} onReload={state.reload} loading={state.loading} testId="driver-trip">
      <LoadState state={state}>
        {!trip && (
          <div className="space-y-4">
            <Empty icon={Truck} testId="no-trip">{t("wp06.trip.none")}</Empty>
            <BigButton icon={Hand} onClick={() => navigate(POOL_PATH)} data-testid="go-pool">{t("wp06.pool.title")}</BigButton>
            {late && <TripKm key={late.id} trip={late} moment="end" kms={kms} />}
          </div>
        )}
        {trip && trip.status === "loading" && (
          <Loading trip={trip} names={names} kms={kms} busy={busy} rightsKnown={known} mayDepart={canDepart(user, trip)}
            error={askInvoice ? null : error}
            onLoad={(ln) => { clearError(); setLine(ln); }}
            onRelease={(ln) => act(`release-${ln.line_id}`, tripsApi.url(trip.id, "release"), { request_id: ln.request_id, line_id: ln.line_id })}
            onAll={() => act("all", tripsApi.url(trip.id, "load-all"), {})}
            onDepart={() => depart(trip)} onInvoice={state.reload} onPool={() => navigate(POOL_PATH)} />
        )}
        {trip && trip.status === "on_road" && (
          <OnRoad trip={trip} names={names} kms={kms} busy={busy} error={error} onUnload={unload} onInvoice={state.reload} />
        )}
        {waiting.length > 0 && (
          <Card className="mt-5" testId="waiting-acceptance">
            <h2 className="text-sm font-semibold text-foreground">{t("wp06.trip.waiting")}</h2>
            <p className="mb-2 text-xs text-muted-foreground">{t("wp06.err.DRIVER_CANNOT_ACCEPT")}</p>
            <ul className="space-y-1.5 text-sm text-muted-foreground">
              {waiting.map((ln) => (
                <li key={`${ln.request_id}:${ln.line_id}:${ln.leg}`} className="break-words">
                  {ln.material_name} · {fmtQty(ln.qty_loaded)} {ln.unit} → {names.label(ln.project_id, ln)}
                </li>
              ))}
            </ul>
          </Card>
        )}
      </LoadState>

      <LoadSheet trip={trip} line={trip ? line : null} place={line ? names.label(line.project_id, line) : ""}
        onClose={() => setLine(null)} onSaved={() => { setLine(null); state.reload(); }} />

      <BottomSheet open={askInvoice && !!trip} onClose={() => setAskInvoice(false)} title={t("wp06.trip.no_invoice")} testId="invoice-sheet">
        {trip && (
          <div className="space-y-3">
            <InvoicePhoto trip={trip} compact={false} label={t("wp06.trip.snap_now")} testId="snap-now"
              onSaved={(updated) => depart(updated)} />
            {error && <Notice tone="bad" testId="depart-error-sheet">{error.text}</Notice>}
            <BigButton tone="plain" busy={busy === "depart"} onClick={() => depart(trip, true)} data-testid="depart-without">
              {t("wp06.trip.without_invoice")}
            </BigButton>
          </div>
        )}
      </BottomSheet>

      <BottomSheet open={!!ended} onClose={() => setEnded(null)} title={t("wp06.trip.ended")} testId="trip-ended">
        {ended && (
          <>
            <p className="mb-3 text-3xl font-bold text-foreground">{duration(ended.minutes)}</p>
            <ul className="mb-4 space-y-1.5 text-sm">
              {(ended.allocation || []).map((a) => (
                <li key={a.project_id} className="flex justify-between gap-3">
                  <span className="min-w-0 break-words text-foreground">{names.label(a.project_id, a)}</span>
                  <span className="shrink-0 text-muted-foreground">{duration(a.minutes)}</span>
                </li>
              ))}
            </ul>
            {ended.departed_at && <div className="mb-4"><TripKm trip={ended} moment="end" kms={kms} /></div>}
            <BigButton onClick={() => { setEnded(null); navigate(TODAY_PATH); }}>{t("wp06.today.title")}</BigButton>
          </>
        )}
      </BottomSheet>
    </PortalScreen>
  );
}

function Loading({ trip, names, kms, busy, error, mayDepart, rightsKnown, onLoad, onRelease, onAll, onDepart, onInvoice, onPool }) {
  const { t } = useTranslation();
  const left = unmarkedLines(trip).length;
  const lines = trip.lines || [];
  const invoices = (trip.invoice_file_ids || []).length;
  if (!lines.length) {
    return (
      <div className="space-y-4">
        <Empty icon={PackageOpen} testId="trip-empty">{t("wp06.trip.empty")}</Empty>
        <BigButton icon={Hand} onClick={onPool}>{t("wp06.pool.title")}</BigButton>
      </div>
    );
  }
  return (
    <div className="space-y-4" data-testid="trip-loading">
      <p className="text-sm text-muted-foreground">
        <span className="font-mono text-primary">{trip.trip_number}</span> · {t("wp06.trip.loading")}
      </p>
      {groupBySource(lines).map((g) => (
        <Card key={g.key} testId={`source-${g.key}`}>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h2 className="min-w-0 break-words text-base font-semibold text-foreground">{sourceLabel(g.source, t)}</h2>
            {g.source.type === "supplier" && (
              <InvoicePhoto trip={trip} onSaved={onInvoice} testId={`invoice-${g.key}`}
                label={invoices ? t("wp06.trip.invoice_n", { n: invoices }) : t("wp06.trip.invoice")} />
            )}
          </div>
          <ul>
            {g.lines.map((ln) => {
              const fresh = ln.load_status == null;
              return (
                <li key={`${ln.request_id}:${ln.line_id}`} className="border-t border-border py-3" data-testid={`trip-line-${ln.line_id}`}>
                  <div className="flex items-start gap-3"><LineName line={ln} qty={ln.qty_planned} /><LoadPill line={ln} /></div>
                  <p className="mt-0.5 break-words text-xs text-muted-foreground">→ {names.label(ln.project_id, ln)} · {ln.request_number}</p>
                  <div className="mt-2 flex gap-2">
                    <Button variant={fresh ? "default" : "outline"} className="h-12 flex-1 gap-2 rounded-xl text-[15px]"
                      disabled={!!busy} onClick={() => onLoad(ln)} data-testid={`load-btn-${ln.line_id}`}>
                      {fresh ? <PackageOpen className="h-5 w-5" /> : <PencilLine className="h-5 w-5" />}
                      {fresh ? t("wp06.trip.load") : t("wp06.trip.edit")}
                    </Button>
                    {fresh && (
                      <Button variant="outline" className="h-12 w-12 rounded-xl p-0" disabled={!!busy}
                        aria-label={t("wp06.pool.release", { name: ln.material_name })}
                        onClick={() => onRelease(ln)} data-testid={`release-${ln.line_id}`}><Undo2 className="h-5 w-5" /></Button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </Card>
      ))}
      {left > 0 && (
        <BigButton tone="plain" icon={CheckCheck} busy={busy === "all"} disabled={!!busy} onClick={onAll} data-testid="load-all">
          {t("wp06.trip.all_loaded", { n: left })}
        </BigButton>
      )}
      <TripKm trip={trip} moment="start" kms={kms} />
      {left === 0 && rightsKnown && !mayDepart && <Notice tone="warn" testId="rights-off">{t("wp06.err.rights_depart")}</Notice>}
      {error && <Notice tone="bad" testId="trip-error">{error.text}</Notice>}
      <BigButton icon={Truck} busy={busy === "depart"} disabled={!!busy || left > 0 || !rightsKnown || !mayDepart}
        onClick={onDepart} data-testid="depart">
        {left > 0 ? t("wp06.trip.mark_left", { n: left }) : t("wp06.trip.depart")}
      </BigButton>
    </div>
  );
}

function OnRoad({ trip, names, kms, busy, error, onUnload, onInvoice }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-4" data-testid="trip-on-road">
      <Notice tone="ok" testId="running">
        {t("wp06.trip.running", { number: trip.trip_number, time: formatTime(trip.departed_at) })}
      </Notice>
      {invoiceMissing(trip) && (
        <Notice tone="warn" testId="invoice-late">
          <p className="mb-2">{t("wp06.trip.no_invoice")}</p>
          <InvoicePhoto trip={trip} onSaved={onInvoice} testId="invoice-late-photo" />
        </Notice>
      )}
      <TripKm trip={trip} moment="start" kms={kms} />
      {error && <Notice tone="bad" testId="trip-error">{error.text}</Notice>}
      {(trip.stops || []).map((s) => {
        const lines = (trip.lines || []).filter((ln) => ln.project_id === s.project_id && ln.stage !== "closed");
        return (
          <Card key={s.project_id} testId={`stop-${s.project_id}`}>
            <h2 className="break-words text-base font-semibold text-foreground">{names.label(s.project_id, s)}</h2>
            <ul className="my-2 space-y-1 text-sm text-muted-foreground">
              {lines.map((ln) => (
                <li key={`${ln.request_id}:${ln.line_id}`} className="break-words">
                  {ln.bulky ? "🪵 " : ""}{ln.material_name} · {fmtQty(ln.qty_loaded)} {ln.unit}
                </li>
              ))}
            </ul>
            {!s.unloaded_at && <NavigateLink address={names.address(s.project_id, s)} testId={`nav-${s.project_id}`} />}
            {s.unloaded_at ? (
              <p className="mt-2 flex items-center gap-2 text-sm text-emerald-300" data-testid={`unloaded-${s.project_id}`}>
                <CheckCircle2 className="h-5 w-5" />{t("wp06.trip.unloaded_at", { time: formatTime(s.unloaded_at) })}
              </p>
            ) : (
              <BigButton className="mt-3" icon={PackageOpen} busy={busy === `unload-${s.project_id}`} disabled={!!busy}
                onClick={() => onUnload(s.project_id)} data-testid={`unload-${s.project_id}`}>{t("wp06.trip.unload")}</BigButton>
            )}
          </Card>
        );
      })}
    </div>
  );
}
