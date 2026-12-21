// RC90 WP-06 — "Свободни" (Р188(4), Р192(1)): the driver picks what he carries, article by
// article (✋) or the whole request; a line taken by somebody else is shown as taken.
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Hand, PackageCheck, Truck, Undo2 } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { Button } from "@/components/ui/button";
import { fmtQty, sourceOf, tripsApi } from "@/lib/portal/deliveries";
import { BigButton, Card, Empty, LineName, LoadState, Notice, Pill, PortalScreen } from "../delivery/ui";
import { useLoad, useSend } from "../delivery/hooks";
import { sourceLabel, StagePill, whenLabel } from "../requests/parts";
import { DriverOnly, TODAY_PATH, useProjectNames } from "./common";

/** free | mine (in my trip) | assigned (the owner gave it to me, not in a trip yet) | other. */
export function lineState(line, meId) {
  if (line.stage === "pick" && !line.assigned_driver_id) return "free";
  if (line.stage === "load" && line.assigned_driver_id === meId) return line.delivery_id ? "mine" : "assigned";
  return "other";
}

/** How many lines wait for this driver: the free ones and the ones the owner gave to him. */
export const waitingForMe = (pool, meId) => (pool || []).reduce((n, r) => n
  + (r.lines || []).filter((ln) => ["free", "assigned"].includes(lineState(ln, meId))).length, 0);

export default function DriverPoolScreen() {
  const { t } = useTranslation();
  return <DriverOnly title={t("wp06.pool.title")}><Pool /></DriverOnly>;
}

function Pool() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const state = useLoad(async () => {
    const [pool, mine] = await Promise.all([tripsApi.pool(), tripsApi.my()]);
    return { pool, active: mine.active };
  }, []);
  const { label } = useProjectNames(state.data && state.data.pool);
  const { run, busy, error } = useSend(t);
  const [errorAt, setErrorAt] = useState(null);
  const { pool = [], active = null } = state.data || {};
  const onRoad = !!active && active.status === "on_road";
  const inTrip = active && active.status === "loading" ? (active.lines || []).length : 0;

  const act = async (name, reqId, url, body) => {
    setErrorAt(reqId);
    await run(name, url, body);
    await state.reload();                       // after a refusal too: somebody may have taken it
  };
  return (
    <PortalScreen title={t("wp06.pool.title")} back={TODAY_PATH} onReload={state.reload} loading={state.loading} testId="driver-pool">
      <LoadState state={state}>
        {onRoad && <Notice tone="warn" testId="pool-on-road">{t("wp06.err.TRIP_ON_ROAD")}</Notice>}
        {inTrip > 0 && <BigButton icon={Truck} className="mb-4" onClick={() => navigate("/portal/trip")} data-testid="to-trip">{t("wp06.pool.to_trip", { n: inTrip })}</BigButton>}
        {pool.length === 0 && <Empty icon={PackageCheck} testId="pool-empty">{t("wp06.pool.empty")}</Empty>}
        <div className="space-y-4">
          {pool.map((r) => {
            const states = (r.lines || []).map((ln) => lineState(ln, user?.id));
            const given = states.filter((s) => s === "assigned").length;
            const takeable = states.filter((s) => s === "free").length + given;
            return (
              <Card key={r.id} testId={`pool-${r.id}`}>
                <div className="mb-1 flex items-start justify-between gap-2">
                  <button type="button" className="min-w-0 text-left" onClick={() => navigate(`/portal/requests/${r.id}`)}>
                    <span className="block break-words text-base font-semibold text-foreground">{label(r.project_id, r)}</span>
                    <span className="font-mono text-xs text-primary">{r.request_number}</span>
                  </button>
                  <Pill tone={takeable ? "warn" : "ok"} testId={`free-${r.id}`}>{!takeable ? t("wp06.pool.all_taken") : t(given === takeable ? "wp06.pool.given" : "wp06.pool.free", { n: takeable })}</Pill>
                </div>
                <p className="mb-3 text-sm text-muted-foreground">{t("wp06.for_when", { when: whenLabel(r, t) })}{r.requested_by_name ? ` · ${r.requested_by_name}` : ""}</p>
                <ul>
                  {(r.lines || []).map((ln, i) => {
                    const st = states[i];
                    if (st === "other" && ["recv", "closed"].includes(ln.stage)) return null;
                    return (
                      <li key={ln.id} className="flex items-center gap-3 border-t border-border py-2.5" data-testid={`pool-line-${ln.id}`} data-state={st}>
                        <span className="min-w-0 flex-1">
                          <LineName line={ln} qty={ln.qty_open ?? ln.qty_requested} />
                          <span className="block text-xs text-muted-foreground">{sourceLabel(sourceOf(ln, r), t)}{ln.from_rest ? ` · ${t("wp06.pool.from_rest")}` : ""}</span>
                          {st === "assigned" && <span className="block text-xs font-semibold text-primary" data-testid={`given-${ln.id}`}>{t("wp06.pool.given_line")}</span>}
                        </span>
                        {(st === "free" || st === "assigned") && (
                          <Button className="h-12 shrink-0 gap-2 rounded-xl px-4" disabled={!!busy || onRoad} data-testid={`take-${ln.id}`}
                            onClick={() => act(`take-${ln.id}`, r.id, tripsApi.takeUrl, { request_id: r.id, line_ids: [ln.id] })}>
                            <Hand className="h-5 w-5" />{t("wp06.pool.take")}
                          </Button>
                        )}
                        {st === "mine" && (
                          <span className="flex shrink-0 items-center gap-1">
                            <Pill tone="ok">{t("wp06.stage.mine")}</Pill>
                            <button type="button" aria-label={t("wp06.pool.release", { name: ln.material_name })} disabled={!!busy || onRoad} data-testid={`release-${ln.id}`}
                              onClick={() => act(`release-${ln.id}`, r.id, tripsApi.url(ln.delivery_id, "release"), { request_id: r.id, line_id: ln.id })}
                              className="flex h-12 w-11 items-center justify-center rounded-xl text-muted-foreground disabled:opacity-50"><Undo2 className="h-5 w-5" /></button>
                          </span>
                        )}
                        {st === "other" && (ln.stage === "load" ? <Pill testId={`other-${ln.id}`}>{t("wp06.pool.other")}</Pill> : <StagePill line={ln} />)}
                      </li>
                    );
                  })}
                </ul>
                {errorAt === r.id && error && <Notice tone="bad" testId="pool-error">{error.text}</Notice>}
                {takeable > 1 && (
                  <BigButton icon={Hand} tone="plain" className="mt-2" busy={busy === `all-${r.id}`} disabled={!!busy || onRoad} data-testid={`take-all-${r.id}`}
                    onClick={() => act(`all-${r.id}`, r.id, tripsApi.takeUrl, { request_id: r.id, all: true })}>
                    {t("wp06.pool.take_all", { n: fmtQty(takeable) })}
                  </BigButton>
                )}
              </Card>
            );
          })}
        </div>
      </LoadState>
    </PortalScreen>
  );
}
