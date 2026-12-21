// RC90 WP-06 — "🏁 Приключвам за днес" (Р188(5), Р189). The report is made by the server from the
// trips; the driver only confirms. Refusals said plainly: an unfinished trip, no presence on an
// object (FLOW-013, WP-03), a day over 8 hours (Р182: "Потвърждавам"), hours on a paused
// object, the first ones too (Р203: a reason, as in the report).
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { CheckCircle2, Flag } from "lucide-react";
import { pausedRefusal } from "@/lib/pausedObject";
import { driverDay, fmtQty, refusalCode, tripsApi } from "@/lib/portal/deliveries";
import { BigButton, BottomSheet, Notice } from "../delivery/ui";
import { useSend } from "../delivery/hooks";
import { useDuration } from "./common";

export default function DayCloseSheet({ open, onClose, trips, active, label, onClosed }) {
  const { t } = useTranslation();
  const duration = useDuration();
  const { run, busy, error, clearError } = useSend(t);
  const [result, setResult] = useState(null);
  const [answers, setAnswers] = useState({});        // what the driver already confirmed
  const [reason, setReason] = useState("");
  useEffect(() => { if (open) { setResult(null); setAnswers({}); setReason(""); clearError(); } }, [open, clearError]);
  const day = driverDay(trips);
  const code = error && refusalCode(error.err);
  const over8 = code === "OVER_8_CONFIRM_REQUIRED";
  const noPresence = code === "PRESENCE_REQUIRED_ON_OBJECT";
  const paused = error && pausedRefusal(error.err);
  // one question for all paused objects of the day; the reason stays only on their lines
  const pausedRows = !paused ? [] : paused.paused_projects?.length ? paused.paused_projects : [paused];
  const report = (result && result.report) || day.report;
  const closed = !!result || day.closed;

  const close = async (more = {}) => {
    const body = { ...answers, ...more };
    setAnswers(body);
    const r = await run("close", tripsApi.dayCloseUrl, body);
    if (r) { setResult(r); onClosed(); }
  };

  return (
    <BottomSheet open={open} onClose={onClose} title={closed ? t("wp06.day.closed_title") : t("wp06.day.title")} testId="day-close-sheet">
      {closed ? (
        <div data-testid="day-closed">
          <div className="mb-4 flex flex-col items-center gap-2 rounded-2xl border border-emerald-500/40 bg-emerald-500/10 p-5 text-center">
            <CheckCircle2 className="h-10 w-10 text-emerald-400" />
            {report && report.total_hours != null && <p className="text-3xl font-bold text-foreground">{t("wp06.hours_n", { n: fmtQty(report.total_hours) })}</p>}
            <p className="text-sm text-emerald-300">{t("wp06.day.sent")}</p>
          </div>
          {report && report.split && <ul className="mb-4 space-y-1.5 text-sm">
            {Object.entries(report.split).map(([pid, h]) => <li key={pid} className="flex justify-between gap-3"><span className="min-w-0 break-words text-foreground">{label(pid)}</span>
              <span className="shrink-0 text-muted-foreground">{t("wp06.hours_n", { n: fmtQty(h) })}</span></li>)}</ul>}
          <BigButton tone="plain" onClick={onClose}>{t("wp06.close")}</BigButton>
        </div>
      ) : active ? (
        <Notice tone="warn" testId="day-unfinished">{t("wp06.err.TRIP_UNFINISHED")}</Notice>
      ) : day.trips.length === 0 ? (
        <Notice testId="day-no-trips">{t("wp06.day.no_trips")}</Notice>
      ) : (
        <>
          <p className="mb-3 text-3xl font-bold text-foreground" data-testid="day-total">{duration(day.minutes)}</p>
          <ul className="mb-4 space-y-1.5 text-sm" data-testid="day-projects">
            {day.perProject.map((p) => <li key={p.project_id} className="flex justify-between gap-3"><span className="min-w-0 break-words text-foreground">{label(p.project_id)}</span>
              <span className="shrink-0 text-muted-foreground">{duration(p.minutes)}</span></li>)}
          </ul>
          {noPresence && (
            <Notice tone="bad" testId="no-presence">
              <p className="font-semibold">{t("wp06.day.no_presence")}</p>
              <ul className="my-1.5 list-disc pl-5">{day.perProject.map((p) => <li key={p.project_id}>{label(p.project_id)}</li>)}</ul>
              <p>{t("wp06.day.no_presence_do")}</p>
            </Notice>
          )}
          {over8 && <Notice tone="warn" testId="over-8">{t("wp06.day.over8")}</Notice>}
          {paused && (
            <Notice tone="warn" testId="day-paused">
              {pausedRows.map((p) => (
                <div key={p.project_id}><p className="font-semibold">{label(p.project_id)}</p><p className="my-1.5">{p.message}</p></div>
              ))}
              <label className="block text-sm">{t("wp03.pausedAsk")}
                <textarea rows={2} maxLength={500} value={reason} onChange={(ev) => setReason(ev.target.value)} data-testid="pause-reason"
                  className="mt-1 w-full rounded-xl border border-border bg-background p-3 text-base text-foreground" />
              </label>
            </Notice>
          )}
          {error && !noPresence && !over8 && !paused && <Notice tone="bad" testId="day-error">{error.text}</Notice>}
          {over8
            ? <BigButton busy={busy === "close"} onClick={() => close({ over_8_confirmed: true })} data-testid="confirm-over-8">{t("wp06.day.confirm_over8")}</BigButton>
            : <BigButton icon={Flag} busy={busy === "close"} disabled={!!paused && !reason.trim()}
                onClick={() => close(paused ? { pause_reason: reason.trim() } : {})} data-testid="confirm-day-close">{noPresence ? t("wp06.retry") : t("wp06.day.confirm")}</BigButton>}
        </>
      )}
    </BottomSheet>
  );
}
