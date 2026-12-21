/**
 * RC90 WP-02 — „Отчет“: my day on several objects with several activities (Р182), over 8 h →
 * „Потвърждавам“; the technician sees two big buttons „Моят отчет“ / „Екип“ (Р190). What was
 * sent today stands below with its status, the stamp „отчетен от техник <име>“ (Р183) and,
 * when returned, the reason and „Поправи“. A report for yesterday goes to the office as
 * „Закъснял — чака офиса“ (Р61(3)).
 */
import { useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Building2, HardHat, Pencil, Send, User, Zap } from "lucide-react";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { correctLine, createLaborWriter, dayReport, markPresent, myDayLines, refusal, refusalCode, refusalText } from "@/lib/portal/api";
import { usePortalNav } from "@/lib/portal/navigation";
import { blocksOf, LABOR } from "@/lib/offline/laborReports";
import { SLOT } from "@/lib/portal/offlineData";
import { MANAGEMENT_ROLES, PORTAL, portalKind, REPORT_ROLES } from "@/lib/portal/registry";
import { addDays, buildDayEntries, countsForDay, emptyItem, fmtHours, isOver8, lineStatus, r2, sumHours, todayStr } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import PausedField, { usePauseReason } from "./PausedField";
import KeptData from "./KeptData";
import OfflineReports, { FixNotice, useOfflineFix } from "./OfflineReports";
import PortalLayout from "./PortalLayout";
import ReportPhoto from "./ReportPhoto";
import { SitePicker } from "./pickers";
import { BigButton, BottomSheet, FIELD, HoursStepper, LoadState, Notice, Over8Sheet, ReasonSheet, ReportLine, Tile } from "./ui";
import WorkRows from "./WorkRows";

async function loadDay(userId, date) {
  const { sites, items, unknown } = await myDayLines(userId, date);
  // The list has no reason of a returned line; it is read only for those (never shown: money).
  const returned = items.filter((l) => lineStatus(l) === "rejected");
  const reasons = {};
  await Promise.all(returned.map(async (l) => {
    try { reasons[l.id] = (await dayReport(l.id)).reject_reason || ""; } catch { /* the line is still shown */ }
  }));
  return { sites, lines: items, reasons, unknown };
}

export default function ReportPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const { go } = usePortalNav();
  const [params] = useSearchParams();
  const kind = portalKind(user?.role);
  const today = todayStr();
  const [date, setDate] = useState(today);
  const state = useLoad(() => loadDay(user?.id, date), [user?.id, date]);
  const [blocks, setBlocks] = useState(() => {
    const p = params.get("project_id");
    return p ? [{ project_id: p, items: [emptyItem()] }] : [];
  });
  const [picking, setPicking] = useState(false);
  const [problem, setProblem] = useState(null);
  const [busy, setBusy] = useState(false);
  const [over8, setOver8] = useState(null);        // total hours waiting for „Потвърждавам“
  const [presence, setPresence] = useState(false); // the company still wants the presence first
  const [late, setLate] = useState({ open: false, reason: "", over8: false });
  const [fixing, setFixing] = useState(null);
  const writer = useRef(null);
  if (!writer.current) writer.current = createLaborWriter();

  const sites = useMemo(() => state.data?.sites || [], [state.data]);
  const siteName = (id) => sites.find((s) => s.project_id === id)?.name || t("wp02.object");
  const already = sumHours((state.data?.lines || []).filter(countsForDay));
  const pause = usePauseReason(sites, blocks.map((b) => b.project_id), date);        // Р203
  const fixPause = usePauseReason([], [fixing?.project_id], date);
  const fix = useOfflineFix(LABOR.day, (payload, day) => {                               // „Поправи“ (fix-03c)
    setBlocks(blocksOf(payload)); setDate(day); setProblem(null); setPresence(false);
    pause.setValue(payload.pause_reason || "");
  });
  const adding = r2(blocks.reduce((s, b) => s + sumHours(b.items), 0));

  const setSites = (ids) => {
    setBlocks((cur) => ids.map((id) => cur.find((b) => b.project_id === id) || { project_id: id, items: [emptyItem()] }));
    setPicking(false);
    setProblem(null);
  };

  const send = async ({ confirmed = false, lateReason = null } = {}) => {
    const built = buildDayEntries(blocks);
    if (built.problem) {
      setProblem(t(`wp02.problem.${built.problem}`, { site: built.project_id ? siteName(built.project_id) : "", activity: built.activity || "" }));
      return;
    }
    if (!pause.ok) { setProblem(t("wp02.paused.need")); return; }
    setProblem(null);
    if (!confirmed && isOver8(already, built.total)) { setOver8(r2(already + built.total)); return; }
    if (date !== today && lateReason === null) { setOver8(null); setLate({ open: true, reason: fix.reason, over8: confirmed }); return; }
    setBusy(true);
    try {
      const res = await writer.current.dayReport({ date: date === today ? undefined : date, entries: built.entries,
        over8: confirmed, late: lateReason !== null && !["Admin", "Owner"].includes(user?.role), reason: lateReason || undefined, pauseReason: pause.reason });
      setBlocks([]); pause.clear();
      setOver8(null); setLate({ open: false, reason: "", over8: false }); setPresence(false);
      if (fix.id) { setDate(today); await fix.done(); }
      if (res.queued) { toast.success(t("wp03.offline.saved")); return; }
      toast.success(t(res.late_request ? "wp02.report.sentLate" : "wp02.report.sent", { n: fmtHours(res.total_hours) }));
      state.reload();
    } catch (err) {
      const code = refusalCode(err);
      if (code === "OVER_8_CONFIRM_REQUIRED") { setLate((l) => ({ ...l, open: false })); setOver8(refusal(err).total_hours); }
      else if (pause.refused(err)) { setOver8(null); setLate((l) => ({ ...l, open: false })); setProblem(t("wp02.paused.need")); }
      else {
        setOver8(null); setLate((l) => ({ ...l, open: false }));
        setPresence(code === "PRESENCE_REQUIRED_ON_OBJECT" && date === today ? { over8: confirmed } : false);
        setProblem(refusalText(err, t));
      }
    } finally { setBusy(false); }
  };

  const confirmPresence = async () => {
    if (!pause.ok) { setProblem(t("wp02.paused.need")); return; }
    setBusy(true);
    // „already marked“ on one of the objects is no reason to stop — the report says the rest.
    for (const b of blocks) {
      // eslint-disable-next-line no-await-in-loop
      try { await markPresent(b.project_id, pause.reasonFor(b.project_id)); } catch { /* the next send shows the server's reason */ }
    }
    const c = presence;
    setPresence(false);
    // without a connection both wait on the phone and go in this order: the presence, then the report
    await send({ confirmed: !!c?.over8 });
  };

  const saveFix = async () => {
    setBusy(true);
    try {
      await correctLine(fixing.id, { activity: fixing.activity, hours: fixing.hours, notes: fixing.notes }, t("wp02.report.fixReason"), fixPause.reason);
      setFixing(null); fixPause.clear();
      toast.success(t("wp02.report.fixed"));
      state.reload();
    } catch (err) { if (!fixPause.refused(err)) toast.error(refusalText(err, t)); } finally { setBusy(false); }
  };

  return (
    <PortalLayout title={t("wp02.screen.report")} roles={REPORT_ROLES} onReload={state.reload} loading={state.loading} testId="portal-report">
      {kind === "technician" && (
        <div className="mb-4 grid grid-cols-2 gap-3">
          <Tile icon={User} label={t("wp02.report.mine")} tone="primary" testId="report-mine" onClick={() => setPicking(true)} />
          <Tile icon={HardHat} label={t("wp02.tile.team")} testId="report-team" onClick={() => go(PORTAL.team)} />
        </div>
      )}
      {MANAGEMENT_ROLES.includes(user?.role) && (
        <BigButton tone="outline" icon={Zap} className="mb-4" onClick={() => go(PORTAL.management)} data-testid="report-management">{t("wp02.tile.management")}</BigButton>
      )}
      {!fix.id && (<div className="mb-4 grid grid-cols-2 gap-2" role="group" aria-label={t("wp02.report.day")}>
        {[[today, "today"], [addDays(today, -1), "yesterday"]].map(([d, key]) => (
          <button key={key} type="button" aria-pressed={date === d} onClick={() => { setDate(d); setProblem(null); }} data-testid={`report-day-${key}`}
            className={`min-h-[44px] rounded-xl border text-sm font-semibold ${date === d ? "border-primary bg-primary/10 text-primary" : "border-border bg-card text-muted-foreground"}`}>{t(`wp02.day.${key}`)}</button>
        ))}
      </div>)}
      <OfflineReports fixing={fix.id} onSent={state.reload} />
      <FixNotice fix={fix} />
      <KeptData slots={[SLOT.sites]} onBack={state.reload}>
        {state.data?.unknown && <p data-testid="sent-unknown">{t("wp03.offline.sentUnknown")}</p>}
      </KeptData>
      <LoadState state={state}>
        <div className="space-y-4">
          <BigButton tone={blocks.length ? "outline" : "primary"} icon={Building2} onClick={() => setPicking(true)} data-testid="pick-sites">
            {t(blocks.length ? "wp02.sites.change" : "wp02.sites.pick")}
          </BigButton>
          {blocks.map((b) => (
            <section key={b.project_id} className="rounded-2xl border border-border bg-card p-3.5" data-testid={`block-${b.project_id}`}>
              <h2 className="mb-3 flex items-center gap-2 text-base font-bold text-foreground"><Building2 className="h-5 w-5 shrink-0 text-primary" aria-hidden />{siteName(b.project_id)}</h2>
              <WorkRows projectId={b.project_id} siteName={siteName(b.project_id)} items={b.items} testId={`work-${b.project_id}`}
                photos={sites.find((x) => x.project_id === b.project_id)?.can_upload_photo !== false}
                onChange={(items) => setBlocks((cur) => cur.map((x) => (x.project_id === b.project_id ? { ...x, items } : x)))} />
            </section>
          ))}
          {blocks.length > 0 && <PausedField pause={pause} />}
          {problem && <Notice tone="error" testId="report-problem">{problem}</Notice>}
          {presence && (
            <BigButton tone="outline" onClick={confirmPresence} busy={busy} data-testid="presence-confirm">{t("wp02.report.presence")}</BigButton>
          )}
          {blocks.length > 0 && (
            <div className="sticky bottom-2 z-10 rounded-2xl border border-border bg-card p-3 shadow-lg md:static md:shadow-none">
              <div className="mb-2 flex items-baseline justify-between text-sm text-muted-foreground">
                <span>{already > 0 ? t("wp02.report.already", { n: fmtHours(already) }) : t("wp02.report.total")}</span>
                <b className={`text-xl ${isOver8(already, adding) ? "text-orange-500" : "text-foreground"}`} data-testid="day-total">{t("wp02.h", { n: fmtHours(already + adding) })}</b>
              </div>
              <BigButton icon={Send} onClick={() => send()} busy={busy && !over8 && !late.open} data-testid="report-send">{t("wp02.send")}</BigButton>
            </div>
          )}
          {(state.data?.lines || []).length > 0 && (
            <section data-testid="sent-lines">
              <h2 className="mb-2 mt-2 text-sm font-semibold text-muted-foreground">{t("wp02.report.sentTitle")}</h2>
              <div className="space-y-2.5">
                {state.data.lines.map((l) => (
                  <ReportLine key={l.id} line={l}>
                    {l.source_type !== "old" && lineStatus(l) !== "rejected" && (
                      <ReportPhoto className="mt-3" contextType="dailyReport" contextId={l.id}
                        testId={`line-photo-${l.id}`} onUploaded={state.reload} />
                    )}
                    {lineStatus(l) === "rejected" && (
                      <div className="mt-3 border-t border-border pt-3">
                        {state.data.reasons[l.id] ? <p className="mb-2 text-sm text-foreground" data-testid="reject-reason">↩ {state.data.reasons[l.id]}</p> : null}
                        <BigButton tone="outline" icon={Pencil} data-testid={`fix-${l.id}`}
                          onClick={() => setFixing({ id: l.id, project_id: l.project_id, activity: l.smr_type || "", hours: Number(l.hours) || 0, notes: l.notes || "" })}>{t("wp02.report.fix")}</BigButton>
                      </div>
                    )}
                  </ReportLine>
                ))}
              </div>
            </section>
          )}
        </div>
      </LoadState>

      <SitePicker open={picking} sites={sites} chosen={blocks.map((b) => b.project_id)} multi onDone={setSites} onClose={() => setPicking(false)} />
      <Over8Sheet open={over8 !== null} people={[{ name: t("wp02.report.dayTotal"), total: over8 || 0 }]} busy={busy}
        onConfirm={() => send({ confirmed: true, lateReason: late.reason.trim() ? late.reason.trim() : null })} onClose={() => setOver8(null)} />
      <ReasonSheet open={late.open} title={t(fix.id ? "wp03.offline.lateTitle" : "wp02.late.title")} label={t("wp02.late.label")} action={t("wp02.late.send")} value={late.reason} busy={busy}
        onChange={(reason) => setLate((l) => ({ ...l, reason }))} onConfirm={() => send({ confirmed: late.over8, lateReason: late.reason.trim() })}
        onClose={() => setLate({ open: false, reason: "", over8: false })} />
      <BottomSheet open={!!fixing} onClose={() => setFixing(null)} title={t("wp02.report.fix")} testId="fix-sheet">
        {fixing && (
          <div className="space-y-3">
            <input className={FIELD} value={fixing.activity} aria-label={t("wp02.activity.title")} onChange={(e) => setFixing({ ...fixing, activity: e.target.value })} data-testid="fix-activity" />
            <HoursStepper value={fixing.hours} onChange={(hours) => setFixing({ ...fixing, hours })} testId="fix-hours" />
            <input className={FIELD} value={fixing.notes} placeholder={t("wp02.note")} aria-label={t("wp02.note")} onChange={(e) => setFixing({ ...fixing, notes: e.target.value })} />
            <PausedField pause={fixPause} testId="fix-paused" />
            <BigButton onClick={saveFix} busy={busy} disabled={!fixing.activity.trim() || !(fixing.hours > 0) || !fixPause.ok} data-testid="fix-send">{t("wp02.report.fixSend")}</BigButton>
          </div>
        )}
      </BottomSheet>
    </PortalLayout>
  );
}
