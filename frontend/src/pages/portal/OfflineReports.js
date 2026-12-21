/**
 * RC90 fix-03c — a report written without a connection (PWA-02 queue). It is on the phone, not in
 * the open screen: closing the screen or the app loses nothing. This box says so, counts what
 * still waits, and keeps a refused report in sight with the server's reason and „Поправи“.
 */
import { useEffect, useRef, useState } from "react";
import { CloudOff, Pencil } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import DiscardRecord from "@/components/offline/DiscardRecord";
import { offlineQueue, useOfflineQueue } from "@/lib/offline";
import { dayOf, fixPath, isLaborOp, LABOR_LABELS, laborState } from "@/lib/offline/laborReports";
import { usePortalNav } from "@/lib/portal/navigation";
import { dayLabel, todayStr } from "@/lib/portal/rules";
import { BigButton, Notice } from "./ui";

export const when = (iso, lang) => new Date(iso).toLocaleString(lang === "en" ? "en-GB" : "bg-BG",
  { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

/** `fixing` — the record open in the form now (not listed twice); `onSent` — something just went. */
export default function OfflineReports({ fixing = null, onSent }) {
  const { t, i18n } = useTranslation();
  const { go } = usePortalNav();
  const { items = [] } = useOfflineQueue();
  const mine = items.filter((r) => isLaborOp(r.op_type) && r.local_id !== fixing);
  const of = (state) => mine.filter((r) => laborState(r) === state);
  const waiting = of("waiting");
  const sent = of("synced").length;
  const before = useRef(sent);
  const tell = useRef(onSent);
  tell.current = onSent;
  useEffect(() => {
    if (sent > before.current && tell.current) tell.current();
    before.current = sent;
  }, [sent]);
  const written = (r) => t("wp03.offline.written", { at: when(r.captured_at, i18n?.language) });
  const quiet = [...of("late").map((r) => [r, "late"]), ...of("conflict").map((r) => [r, "conflict"]), ...of("stuck").map((r) => [r, "stuck"])];
  if (!waiting.length && !quiet.length && !of("refused").length) return null;
  return (
    <section data-testid="offline-reports">
      {waiting.length > 0 && (
        <Notice tone="warn" testId="offline-waiting">
          <p className="flex items-center gap-2 font-semibold"><CloudOff className="h-4 w-4 shrink-0" aria-hidden />{t("wp03.offline.saved")}</p>
          <p data-testid="offline-waiting-count">{t("wp03.offline.waiting", { n: waiting.length })}</p>
          <p className="mt-1 text-xs opacity-80">{t("wp03.offline.photos")}</p>
        </Notice>
      )}
      {quiet.map(([r, state]) => (
        <Notice key={r.local_id} tone="info" testId={`offline-${state}`}>
          <b>{LABOR_LABELS[r.op_type]}</b> · {written(r)}
          <p>{t(`wp03.offline.${state}`)}</p>
        </Notice>
      ))}
      {of("refused").map((r) => (
        <Notice key={r.local_id} tone="error" testId="offline-refused">
          <p><b>{t("wp03.offline.refused", { what: LABOR_LABELS[r.op_type] })}</b> · {written(r)}</p>
          <p className="my-1.5" data-testid="offline-refused-reason">{r.result.message || r.result.error_code}</p>
          <BigButton tone="outline" icon={Pencil} onClick={() => go(fixPath(r))} data-testid={`offline-fix-${r.local_id}`}>{t("wp03.offline.fix")}</BigButton>
          <DiscardRecord row={r} className="mt-1 w-full" />
        </Notice>
      ))}
    </section>
  );
}

/**
 * „Поправи“: the form opened with ?fix=<local id>. `apply(payload)` fills it. The refused record
 * stays on the phone until the corrected one is accepted or saved — then `done()` lets it go.
 * → { id, day, reason, done() }; `day` is the day of the original, `reason` — for a past day.
 */
export function useOfflineFix(op, apply) {
  const { t, i18n } = useTranslation();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const location = useLocation();
  const { enabled } = useOfflineQueue();
  const wanted = params.get("fix");
  const [fix, setFix] = useState(null);
  const fill = useRef(apply);
  fill.current = apply;
  useEffect(() => {
    setFix(null);
    if (!wanted || !enabled) return undefined;
    let alive = true;
    offlineQueue.read(wanted).then((r) => {
      if (!alive || !r || r.op_type !== op) return;
      const next = { id: wanted, day: dayOf(r, todayStr()), at: r.captured_at };
      setFix(next);
      fill.current(r.payload, next.day);
    }).catch(() => {});
    return () => { alive = false; };
  }, [wanted, enabled, op]);
  const done = async () => {
    if (!fix) return;
    setFix(null);
    await offlineQueue.discard(fix.id).catch(() => {});
    navigate(location.pathname, { replace: true, state: location.state });
  };
  return { id: fix?.id || null, day: fix?.day || todayStr(), past: !!fix && fix.day < todayStr(),
    reason: fix ? t("wp03.offline.fixReason", { at: when(fix.at, i18n?.language) }) : "", done };
}

export function FixNotice({ fix }) {
  const { t, i18n } = useTranslation();
  if (!fix.id) return null;
  return <Notice tone="warn" testId="offline-fixing">{t(fix.past ? "wp03.offline.fixingPast" : "wp03.offline.fixing", { day: dayLabel(fix.day, i18n?.language) })}</Notice>;
}
