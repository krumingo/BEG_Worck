/**
 * RC90 WP-16 (FLOW-026) — one alarm: what happened, where, the photos, and the steps a person may
 * take. „Видяна“ is not „решена“; „Игнорирай“ and „Отвори отново“ need a reason (the server
 * refuses without one, and writes it to the audit log).
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowRight, Check, Clock, Eye, EyeOff, Loader2, RotateCcw, UserCog } from "lucide-react";
import API from "@/lib/api";
import { LEVEL_LOOK, levelOf, moment, OPEN, refusal } from "@/lib/alarms";
import { getMedia, fetchObjectUrl } from "@/components/media/mediaApi";
import MediaThumb from "@/components/media/MediaThumb";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

export function LevelBadge({ level }) {
  const { t } = useTranslation();
  const code = levelOf(level);
  const { icon: Icon, color, box } = LEVEL_LOOK[code];
  return (
    <span className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-semibold ${box} ${color}`} data-testid={`level-${code}`}>
      <Icon className="h-3.5 w-3.5" aria-hidden />{t(`wp16.level.${code}`)}
    </span>
  );
}

/** Past its term and still open — said with a word, not only with a colour. */
export function OverdueBadge({ id }) {
  const { t } = useTranslation();
  return (
    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-red-600 px-2 py-0.5 text-xs font-semibold text-white" data-testid={`overdue-${id}`}>
      <Clock className="h-3.5 w-3.5" aria-hidden />{t("wp16.overdue")}
    </span>
  );
}

/** The photos of a report: each opens large; a photo that cannot be read says so. */
export function AlarmPhotos({ ids }) {
  const { t } = useTranslation();
  const [rows, setRows] = useState(null);
  const key = (ids || []).join(",");
  useEffect(() => {
    let live = true;
    setRows(null);
    if (!key) return undefined;
    Promise.all(key.split(",").map((id) => getMedia(id).catch(() => null))).then((r) => { if (live) setRows(r); });
    return () => { live = false; };
  }, [key]);
  if (!key || !rows) return null;
  const good = rows.filter(Boolean);
  const open = async (item) => {
    const tab = window.open("", "_blank");
    try { const url = await fetchObjectUrl(item.url); if (tab) tab.location = url; } catch { if (tab) tab.close(); }
  };
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2" data-testid="alarm-photos">
      {good.map((m) => (
        <button key={m.id} type="button" onClick={() => open(m)} aria-label={t("wp16.photo")} className="rounded-lg focus:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          <MediaThumb item={m} className="h-20 w-20" />
        </button>
      ))}
      {good.length < rows.length && <span className="text-xs text-muted-foreground">{t("wp16.photoHidden", { n: rows.length - good.length })}</span>}
    </div>
  );
}

const STEP_BODY = { acknowledge: () => ({}), resolve: (text) => ({ notes: text || null }), ignore: (text) => ({ reason: text }), reopen: (text) => ({ reason: text }) };
export const needsReason = (step) => step === "ignore" || step === "reopen";

function StepDialog({ alarm, step, onClose, onDone }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const send = async () => {
    setBusy(true);
    setError("");
    try {
      const r = await API.put(`/alarms/${encodeURIComponent(alarm.id)}/${step}`, STEP_BODY[step](text.trim()));
      onDone(r.data, step);
    } catch (err) {
      setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
      setBusy(false);
    }
  };
  const blocked = needsReason(step) && text.trim().length < 3;
  return (
    <Dialog open onOpenChange={(v) => { if (!v && !busy) onClose(); }}>
      <DialogContent data-testid={`dialog-${step}`}>
        <DialogHeader>
          <DialogTitle>{t(`wp16.step.${step}.title`)}</DialogTitle>
          <DialogDescription>{alarm.message}</DialogDescription>
        </DialogHeader>
        <label className="block text-sm font-medium" htmlFor="alarm-step-text">{t(`wp16.step.${step}.label`)}</label>
        <Textarea id="alarm-step-text" rows={3} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} data-testid="step-text" />
        <p className="text-xs text-muted-foreground">{t(`wp16.step.${step}.hint`)}</p>
        {error && <p className="text-sm text-red-600 dark:text-red-400" role="alert" data-testid="step-error">{error}</p>}
        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={onClose} disabled={busy}>{t("common.cancel")}</Button>
          <Button onClick={send} disabled={busy || blocked} data-testid="step-send">
            {busy && <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />}{t(`wp16.step.${step}.action`)}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Another answerable person — Owner and Admin; the server checks the person and writes the audit row. */
function AssignDialog({ alarm, onClose, onDone }) {
  const { t } = useTranslation();
  const [people, setPeople] = useState(null);
  const [who, setWho] = useState(alarm.assignee_id || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    API.get("/users")
      .then((r) => { if (live) setPeople((r.data?.items || r.data || []).filter((u) => u.is_active !== false)); })
      .catch((err) => { if (live) setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") })); });
    return () => { live = false; };
  }, [t]);
  const nameOf = (u) => `${u.first_name || ""} ${u.last_name || ""}`.trim() || t("wp16.assign.noName");
  const send = async () => {
    setBusy(true);
    setError("");
    try {
      const r = await API.put(`/alarms/${encodeURIComponent(alarm.id)}/assignee`, { user_id: who });
      onDone(r.data);
    } catch (err) {
      setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
      setBusy(false);
    }
  };
  return (
    <Dialog open onOpenChange={(v) => { if (!v && !busy) onClose(); }}>
      <DialogContent data-testid="dialog-assign">
        <DialogHeader>
          <DialogTitle>{t("wp16.assign.title")}</DialogTitle>
          <DialogDescription>{alarm.message}</DialogDescription>
        </DialogHeader>
        <label className="block text-sm font-medium" htmlFor="alarm-assignee">{t("wp16.assign.label")}</label>
        <select id="alarm-assignee" value={people ? who : ""} disabled={!people || busy} onChange={(e) => setWho(e.target.value)} data-testid="assign-who"
          className="h-11 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          <option value="">{people || error ? t("wp16.assign.choose") : t("common.loading")}</option>
          {[...(people || [])].sort((a, b) => nameOf(a).localeCompare(nameOf(b), "bg")).map((u) => (
            <option key={u.id} value={u.id}>{nameOf(u)} · {t(`users.roles.${String(u.role || "").toLowerCase()}`, u.role)}</option>
          ))}
        </select>
        <p className="text-xs text-muted-foreground">{t("wp16.assign.hint")}</p>
        {error && <p className="text-sm text-red-600 dark:text-red-400" role="alert" data-testid="assign-error">{error}</p>}
        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={onClose} disabled={busy}>{t("common.cancel")}</Button>
          <Button onClick={send} disabled={busy || !people || !who || who === alarm.assignee_id} data-testid="assign-send">
            {busy && <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />}{t("common.save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function AlarmCard({ alarm, onChanged, onOpen, highlight = false }) {
  const { t } = useTranslation();
  const [dialog, setDialog] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { box } = LEVEL_LOOK[levelOf(alarm.severity)];
  const open = OPEN.includes(alarm.status);
  const said = alarm.status === "ignored" ? alarm.ignore_reason : alarm.status === "resolved" ? alarm.resolve_notes : null;
  const seen = async () => {
    setBusy(true);
    setError("");
    try {
      const r = await API.put(`/alarms/${encodeURIComponent(alarm.id)}/acknowledge`, {});
      onChanged(r.data, "acknowledge");
    } catch (err) {
      setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
    } finally { setBusy(false); }
  };
  const record = alarm.link && !alarm.link.startsWith("/alarms") ? alarm.link : null;
  const site = alarm.site_id && alarm.site_name;
  return (
    <article className={`rounded-xl border p-4 ${alarm.status === "active" ? box : "border-border bg-card"} ${highlight ? "ring-2 ring-primary" : ""}`} data-testid={`alarm-row-${alarm.id}`}>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <LevelBadge level={alarm.severity} />
        {alarm.overdue && <OverdueBadge id={alarm.id} />}
        <span className="rounded-full border border-border bg-background px-2 py-0.5 font-medium" data-testid="alarm-status">{t(`wp16.status.${alarm.status}`)}</span>
        <span>{alarm.rule_name}</span>
        <time dateTime={alarm.triggered_at}>{moment(alarm.triggered_at)}</time>
      </div>
      <p className="mt-2 break-words text-sm font-medium text-foreground">{alarm.message}</p>
      {alarm.note && alarm.note.length > 160 && <p className="mt-2 whitespace-pre-wrap break-words text-sm text-foreground">{alarm.note}</p>}
      <p className="mt-1 text-xs text-muted-foreground" data-testid={`answers-${alarm.id}`}>
        {alarm.assignee_id ? t("wp16.answers", { name: alarm.assignee_name || t("wp16.assign.noName") }) : t("wp16.noAnswers")}
        {alarm.due_at && <> · <time dateTime={alarm.due_at} className={alarm.overdue ? "font-semibold text-red-600 dark:text-red-400" : ""}>{t("wp16.due", { when: moment(alarm.due_at) })}</time></>}
      </p>
      {alarm.reported_by_name && <p className="mt-1 text-xs text-muted-foreground">{t("wp16.reportedBy", { name: alarm.reported_by_name })}</p>}
      <AlarmPhotos ids={alarm.file_ids} />
      {said && <p className="mt-2 text-xs text-muted-foreground">{t(alarm.status === "ignored" ? "wp16.because" : "wp16.done")}: {said}</p>}
      {alarm.status === "resolved" && alarm.resolved_by === "auto" && !said && <p className="mt-2 text-xs text-muted-foreground">{t("wp16.autoClosed")}</p>}
      {error && <p className="mt-2 text-sm text-red-600 dark:text-red-400" role="alert">{error}</p>}
      <div className="mt-3 flex flex-wrap gap-2">
        {record && onOpen && <Button size="sm" variant="outline" onClick={() => onOpen(record)} data-testid={`open-${alarm.id}`}>{t("wp16.openRecord")}<ArrowRight className="ml-1 h-4 w-4" aria-hidden /></Button>}
        {!record && site && onOpen && <Button size="sm" variant="outline" onClick={() => onOpen(`/projects/${encodeURIComponent(alarm.site_id)}`)} data-testid={`open-${alarm.id}`}>{t("wp16.openSite")}<ArrowRight className="ml-1 h-4 w-4" aria-hidden /></Button>}
        {alarm.can_act && alarm.status === "active" && <Button size="sm" variant="outline" disabled={busy} onClick={seen} data-testid={`ack-${alarm.id}`}><Eye className="mr-1 h-4 w-4" aria-hidden />{t("wp16.step.acknowledge.action")}</Button>}
        {alarm.can_act && open && <Button size="sm" disabled={busy} onClick={() => setDialog("resolve")} data-testid={`resolve-${alarm.id}`}><Check className="mr-1 h-4 w-4" aria-hidden />{t("wp16.step.resolve.action")}</Button>}
        {alarm.can_ignore && open && <Button size="sm" variant="ghost" disabled={busy} onClick={() => setDialog("ignore")} data-testid={`ignore-${alarm.id}`}><EyeOff className="mr-1 h-4 w-4" aria-hidden />{t("wp16.step.ignore.action")}</Button>}
        {alarm.can_assign && open && <Button size="sm" variant="ghost" disabled={busy} onClick={() => setDialog("assign")} data-testid={`assign-${alarm.id}`}><UserCog className="mr-1 h-4 w-4" aria-hidden />{t("wp16.assign.action")}</Button>}
        {alarm.can_reopen && !open && <Button size="sm" variant="ghost" onClick={() => setDialog("reopen")} data-testid={`reopen-${alarm.id}`}><RotateCcw className="mr-1 h-4 w-4" aria-hidden />{t("wp16.step.reopen.action")}</Button>}
      </div>
      {open && alarm.can_act && !alarm.can_ignore && alarm.severity === "blocking" && <p className="mt-2 text-xs text-muted-foreground" data-testid={`blocking-${alarm.id}`}>{t("wp16.blockingHint")}</p>}
      {dialog === "assign" && <AssignDialog alarm={alarm} onClose={() => setDialog(null)} onDone={(a) => { setDialog(null); onChanged(a, "assign"); }} />}
      {dialog && dialog !== "assign" && <StepDialog alarm={alarm} step={dialog} onClose={() => setDialog(null)} onDone={(a, s) => { setDialog(null); onChanged(a, s); }} />}
    </article>
  );
}
