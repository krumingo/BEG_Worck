/**
 * RC90 WP-02 — „Проверка“: the reports waiting for a second person (Р100), per person and day,
 * over 8 h first. ✓ approves, ↩ returns with a reason the worker reads. The owner's ⚡ records
 * never come here (saved as checked, Р190). Late reports („Закъснял — чака офиса“) are decided
 * by Owner / Admin / Accountant (В4). Hours only — no amounts.
 */
import { useState } from "react";
import { Check, CheckCheck, Undo2 } from "lucide-react";
import { toast } from "sonner";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import { approveLine, confirmLate, latePending, refusalCode, refusalText, rejectLate, rejectLine, reportLines } from "@/lib/portal/api";
import { APPROVER_ROLES, LATE_CONFIRM_ROLES } from "@/lib/portal/registry";
import { addDays, dayLabel, fmtHours, groupForCheck, todayStr } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";
import PortalLayout from "./PortalLayout";
import { BigButton, Empty, LoadState, Notice, Over8Pill, ReasonSheet, ReportLine } from "./ui";

export const CHECK_ROLES = [...new Set([...APPROVER_ROLES, ...LATE_CONFIRM_ROLES])];
const BACK_DAYS = 60;
const ASK = {
  return: { title: "wp02.check.return", tone: "danger", fn: rejectLine, ok: "wp02.check.returned" },
  lateYes: { title: "wp02.check.accept", tone: "ok", fn: confirmLate, ok: "wp02.check.lateAccepted" },
  lateNo: { title: "wp02.check.refuse", tone: "danger", fn: rejectLate, ok: "wp02.check.lateRefused" },
};

export default function CheckPage() {
  const { t, i18n } = useTranslation();
  const { user } = useAuth();
  const approves = APPROVER_ROLES.includes(user?.role);
  const decidesLate = LATE_CONFIRM_ROLES.includes(user?.role);
  const state = useLoad(async () => {
    const today = todayStr();
    const [wait, late] = await Promise.all([
      approves ? reportLines({ report_status: "Submitted", date_from: addDays(today, -BACK_DAYS), date_to: today }) : { items: [], partial: false },
      decidesLate ? latePending(today) : [],
    ]);
    return { groups: groupForCheck(wait.items), partial: wait.partial, late };
  }, [approves, decidesLate]);
  const [busy, setBusy] = useState(null);            // the group / line being worked on
  const [ask, setAsk] = useState(null);              // { kind: key of ASK, lines, key }
  const [reason, setReason] = useState("");
  const [failed, setFailed] = useState([]);

  /** One line at a time: what was accepted stays accepted, what was refused is named. */
  const each = async (key, lines, fn, okKey) => {
    setBusy(key);
    setFailed([]);
    const bad = [];
    let ok = 0;
    for (const l of lines) {
      try {
        // eslint-disable-next-line no-await-in-loop
        await fn(l);
        ok += 1;
      } catch (err) {
        const why = refusalCode(err) === "FOUR_EYES" ? t("wp02.check.fourEyes") : refusalText(err, t);
        bad.push({ id: l.id, text: `${l.worker_name || ""} · ${l.smr_type || ""}: ${why}` });
      }
    }
    if (ok) toast.success(t(okKey, { n: ok }));
    setFailed(bad);
    setBusy(null); setAsk(null); setReason("");
    state.reload();
  };
  const run = () => {
    const a = ASK[ask.kind];
    return each(ask.key, ask.lines, (l) => a.fn(l.id, reason.trim()), a.ok);
  };
  const approve = (key, lines) => each(key, lines, (l) => approveLine(l.id), "wp02.check.approved");

  const groups = state.data?.groups || [];
  const late = state.data?.late || [];
  const normal = groups.filter((g) => !g.over8);
  const asking = ask ? ASK[ask.kind] : ASK.return;
  return (
    <PortalLayout title={t("wp02.screen.check")} roles={CHECK_ROLES} onReload={state.reload} loading={state.loading} testId="portal-check">
      {failed.length > 0 && (
        <Notice tone="error" testId="check-failed"><ul className="space-y-1">{failed.map((f) => <li key={f.id}>{f.text}</li>)}</ul></Notice>
      )}
      <LoadState state={state}>
        {!groups.length && !late.length && <Empty testId="check-empty">{t("wp02.check.empty")}</Empty>}
        {state.data?.partial && <Notice tone="warn" testId="check-partial">{t("wp02.check.partial")}</Notice>}
        {late.length > 0 && (
          <section className="mb-5 space-y-2.5" data-testid="check-late">
            <h2 className="text-sm font-semibold text-muted-foreground">{t("wp02.check.lateTitle", { n: late.length })}</h2>
            {late.map((l) => (
              <ReportLine key={l.id} line={l} showPerson>
                <p className="mt-2 text-sm text-foreground">{dayLabel(l.date, i18n?.language)}{l.late_reason ? ` · ${l.late_reason}` : ""}</p>
                <div className="mt-3 grid grid-cols-2 gap-2">
                  <BigButton tone="ok" icon={Check} disabled={!!busy} onClick={() => setAsk({ kind: "lateYes", lines: [l], key: l.id })} data-testid={`late-yes-${l.id}`}>{t("wp02.check.accept")}</BigButton>
                  <BigButton tone="danger" icon={Undo2} disabled={!!busy} onClick={() => setAsk({ kind: "lateNo", lines: [l], key: l.id })} data-testid={`late-no-${l.id}`}>{t("wp02.check.refuse")}</BigButton>
                </div>
              </ReportLine>
            ))}
          </section>
        )}
        {normal.length > 1 && (
          <BigButton icon={CheckCheck} className="mb-4" busy={busy === "all"} disabled={!!busy} data-testid="approve-normal"
            onClick={() => approve("all", normal.flatMap((g) => g.lines))}>{t("wp02.check.approveAll", { n: normal.length })}</BigButton>
        )}
        <div className="space-y-4">
          {groups.map((g) => (
            <section key={g.key} className={`rounded-2xl border bg-card p-3.5 ${g.over8 ? "border-orange-500/60" : "border-border"}`} data-testid={`check-${g.key}`}>
              <div className="mb-2.5 flex items-center justify-between gap-3">
                <div className="min-w-0"><p className="truncate text-base font-bold text-foreground">{g.name}</p><p className="text-xs text-muted-foreground">{dayLabel(g.date, i18n?.language)}</p></div>
                <span className="flex items-center gap-2">{g.over8 && <Over8Pill />}<b className="text-lg text-foreground">{t("wp02.h", { n: fmtHours(g.hours) })}</b></span>
              </div>
              <div className="space-y-2">{g.lines.map((l) => <ReportLine key={l.id} line={l} />)}</div>
              <div className="mt-3 grid grid-cols-2 gap-2">
                <BigButton tone="ok" icon={Check} busy={busy === g.key} disabled={!!busy} data-testid={`approve-${g.key}`} onClick={() => approve(g.key, g.lines)}>{t("wp02.check.approve")}</BigButton>
                <BigButton tone="danger" icon={Undo2} disabled={!!busy} data-testid={`return-${g.key}`} onClick={() => setAsk({ kind: "return", lines: g.lines, key: g.key })}>{t("wp02.check.return")}</BigButton>
              </div>
            </section>
          ))}
        </div>
      </LoadState>
      <ReasonSheet open={!!ask} title={t(asking.title)} label={t("wp02.check.reason")} action={t("wp02.check.confirm")} tone={asking.tone} value={reason}
        onChange={setReason} onConfirm={run} onClose={() => { setAsk(null); setReason(""); }} busy={!!busy} />
    </PortalLayout>
  );
}
