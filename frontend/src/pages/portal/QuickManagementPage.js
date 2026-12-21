/**
 * RC90 WP-02 — ⚡ „Управление“ (Р190(1)): tap the objects, set the hours, one send. The owner's
 * own record is saved as checked and does not enter „Проверка“; everybody else's waits there.
 */
import { useRef, useState } from "react";
import { Zap } from "lucide-react";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { createLaborWriter, mySites, refusal, refusalCode, refusalText } from "@/lib/portal/api";
import { hoursOf, LABOR } from "@/lib/offline/laborReports";
import { SLOT } from "@/lib/portal/offlineData";
import { MANAGEMENT_ROLES } from "@/lib/portal/registry";
import { fmtHours, isOver8, r2 } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import KeptData from "./KeptData";
import OfflineReports, { FixNotice, useOfflineFix } from "./OfflineReports";
import PausedField, { usePauseReason } from "./PausedField";
import PortalLayout from "./PortalLayout";
import { SiteTiles } from "./pickers";
import { BigButton, HoursStepper, LoadState, Notice, Over8Sheet, ReasonSheet } from "./ui";

const FIRST = 1;                      // a tapped object starts with one hour
export default function QuickManagementPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const state = useLoad(() => mySites(), []);
  const [hours, setHours] = useState({});            // { project_id: hours }
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState(null);
  const [over8, setOver8] = useState(null);
  const [late, setLate] = useState({ open: false, reason: "", over8: false });   // a corrected record of a past day
  const [done, setDone] = useState(null);            // { checked, total }
  const writer = useRef(null);
  if (!writer.current) writer.current = createLaborWriter();
  const ids = Object.keys(hours);
  const fix = useOfflineFix(LABOR.quick, (payload) => {                                  // „Поправи“ (fix-03c)
    setHours(hoursOf(payload)); setProblem(null); setDone(null);
    pause.setValue(payload.pause_reason || "");
  });
  const pause = usePauseReason(state.data, ids, fix.day);                               // Р203
  const total = r2(ids.reduce((s, id) => s + hours[id], 0));
  const name = (id) => (state.data || []).find((s) => s.project_id === id)?.name || "";
  const tap = (s) => {
    setDone(null); setProblem(null);
    setHours((h) => {
      const { [s.project_id]: had, ...rest } = h;
      return had === undefined ? { ...h, [s.project_id]: FIRST } : rest;
    });
  };
  const send = async (confirmed = false, lateReason = null) => {
    if (!pause.ok) { setProblem(t("wp02.paused.need")); return; }
    // asked here too: a record that goes to the phone cannot be asked by the server
    if (!confirmed && isOver8(0, total)) { setOver8(total); return; }
    if (fix.past && lateReason === null) { setOver8(null); setLate({ open: true, reason: fix.reason, over8: confirmed }); return; }
    setBusy(true); setProblem(null);
    try {
      const res = await writer.current.quickManagement({ items: ids.map((id) => ({ project_id: id, hours: hours[id] })), over8: confirmed, pauseReason: pause.reason,
        ...(fix.past ? { date: fix.day, reason: lateReason, late: !["Admin", "Owner"].includes(user?.role) } : {}) });
      setHours({}); setOver8(null); pause.clear(); setLate({ open: false, reason: "", over8: false });
      await fix.done();
      if (res.queued) { toast.success(t("wp03.offline.saved")); return; }
      setDone({ checked: res.r190_self_approved === true, total: res.total_hours });
      toast.success(t("wp02.management.saved"));
    } catch (err) {
      setLate((l) => ({ ...l, open: false }));
      if (refusalCode(err) === "OVER_8_CONFIRM_REQUIRED") setOver8(refusal(err).total_hours);
      else if (pause.refused(err)) { setOver8(null); setProblem(t("wp02.paused.need")); }
      else { setOver8(null); setProblem(refusalText(err, t)); }
    } finally { setBusy(false); }
  };
  return (
    <PortalLayout title={`⚡ ${t("wp02.screen.management")}`} roles={MANAGEMENT_ROLES} testId="portal-management">
      <OfflineReports fixing={fix.id} />
      <FixNotice fix={fix} />
      <KeptData slots={[SLOT.sites]} onBack={state.reload} />
      {done && (
        <Notice tone="ok" testId="management-done">{t(done.checked ? "wp02.management.checked" : "wp02.management.waiting", { n: fmtHours(done.total) })}</Notice>
      )}
      <LoadState state={state}>
        <SiteTiles sites={state.data || []} chosen={ids} onTap={tap} testId="mgmt" />
        {ids.length > 0 && (
          <div className="mt-4 space-y-3">
            {ids.map((id) => (
              <div key={id} className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-border bg-card p-3" data-testid={`mgmt-row-${id}`}>
                <span className="min-w-0 flex-1 truncate text-sm font-semibold text-foreground">{name(id)}</span>
                <HoursStepper value={hours[id]} label={name(id)} onChange={(v) => setHours((h) => ({ ...h, [id]: v }))} testId={`mgmt-hours-${id}`} />
              </div>
            ))}
            <PausedField pause={pause} />
            {problem && <Notice tone="error" testId="management-problem">{problem}</Notice>}
            <BigButton icon={Zap} busy={busy && over8 === null} disabled={ids.some((id) => !(hours[id] > 0))} onClick={() => send(false)} data-testid="management-send">
              {t("wp02.management.save", { n: fmtHours(total) })}
            </BigButton>
          </div>
        )}
      </LoadState>
      <Over8Sheet open={over8 !== null} people={[{ name: user?.first_name || "", total: over8 || 0 }]} busy={busy} onConfirm={() => send(true, late.reason.trim() || null)} onClose={() => setOver8(null)} />
      <ReasonSheet open={late.open} title={t("wp03.offline.lateTitle")} label={t("wp02.late.label")} action={t("wp02.late.send")} value={late.reason} busy={busy}
        onChange={(reason) => setLate((l) => ({ ...l, reason }))} onConfirm={() => send(late.over8, late.reason.trim())}
        onClose={() => setLate({ open: false, reason: "", over8: false })} />
    </PortalLayout>
  );
}
