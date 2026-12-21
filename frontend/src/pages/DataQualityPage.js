// RC90 WP-15 — „Качество на данните“ (/data-quality), FLOW-033 over dq_issues.
// The problem itself is corrected in its own record (the link); here people decide who does
// it, until when, or why it is ignored. The office sees everything, others — what is theirs.
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { AlertTriangle, ExternalLink, Loader2, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import API from "@/lib/api";
import { apiErrorText } from "@/lib/idempotency";
import { day, label, sendOnce } from "@/lib/dataControl";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

const SEVERITY = {
  critical: "border-red-500/50 text-red-400",
  problem: "border-amber-500/50 text-amber-400",
  warning: "border-sky-500/50 text-sky-400",
};
const CLOSED = ["resolved", "ignored"];
const ASSIGN_STATUSES = ["in_progress", "waiting_info", "waiting_decision"];
const SELECT = "w-full rounded border border-border bg-background p-2 text-sm";

/** What the dialog must have before it may be sent; the server checks the same. */
export function dialogMissing(mode, form) {
  if (mode === "assign") return form.assigned_to ? [] : ["assigned_to"];
  if (mode === "ignore" || mode === "reopen") return String(form.reason || "").trim() ? [] : ["reason"];
  return [];
}

export function dialogBody(mode, form) {
  if (mode === "assign") {
    return { assigned_to: form.assigned_to, due_at: form.due_at || null,
      status: form.status || "in_progress", note: String(form.note || "").trim() || null };
  }
  if (mode === "ignore") return { reason: form.reason.trim(), until: form.until || null };
  if (mode === "reopen") return { reason: form.reason.trim() };
  return { note: String(form.note || "").trim() || null };
}

function ActionDialog({ action, people, onClose, onDone }) {
  const { t } = useTranslation();
  const { mode, issue } = action;
  const [form, setForm] = useState({
    assigned_to: issue.assigned_to || "", due_at: "", status: "in_progress", note: "", reason: "", until: "" });
  const [busy, setBusy] = useState(false);
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const missing = dialogMissing(mode, form);

  const send = async () => {
    setBusy(true);
    try {
      await sendOnce(`/dq/issues/${encodeURIComponent(issue.id)}/${mode}`, dialogBody(mode, form));
      toast.success(t(`wp15.dq.done.${mode}`));
      onDone();
    } catch (err) {
      toast.error(apiErrorText(err, t("common.error")));
    } finally { setBusy(false); }
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent data-testid={`dq-dialog-${mode}`}>
        <DialogHeader>
          <DialogTitle>{t(`wp15.dq.action.${mode}`)}</DialogTitle>
          <DialogDescription>{issue.title} — {issue.description}</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          {mode === "assign" && (<>
            <div className="space-y-1">
              <Label className="text-xs">{t("wp15.dq.assignee")} *</Label>
              <select className={SELECT} value={form.assigned_to} onChange={set("assigned_to")} data-testid="dq-assignee">
                <option value="">{t("wp15.dq.pick")}</option>
                {people.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label className="text-xs">{t("wp15.dq.due")}</Label>
                <Input type="date" value={form.due_at} onChange={set("due_at")} data-testid="dq-due" />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">{t("common.status")}</Label>
                <select className={SELECT} value={form.status} onChange={set("status")}>
                  {ASSIGN_STATUSES.map((s) => <option key={s} value={s}>{t(`wp15.dq.status.${s}`)}</option>)}
                </select>
              </div>
            </div>
          </>)}
          {(mode === "ignore" || mode === "reopen") && (
            <div className="space-y-1">
              <Label className="text-xs">{t("wp15.reason")} *</Label>
              <Textarea value={form.reason} onChange={set("reason")} data-testid="dq-reason" />
            </div>
          )}
          {mode === "ignore" && (
            <div className="space-y-1">
              <Label className="text-xs">{t("wp15.dq.until")}</Label>
              <Input type="date" value={form.until} onChange={set("until")} data-testid="dq-until" />
              <p className="text-xs text-muted-foreground">{t("wp15.dq.ignoreHint")}</p>
            </div>
          )}
          {(mode === "assign" || mode === "resolve") && (
            <div className="space-y-1">
              <Label className="text-xs">{t("common.notes")}</Label>
              <Textarea value={form.note} onChange={set("note")} />
            </div>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>{t("common.cancel")}</Button>
          <Button onClick={send} disabled={busy || missing.length > 0} data-testid="dq-send">
            {busy && <Loader2 className="mr-1 h-4 w-4 animate-spin" />}{t(`wp15.dq.action.${mode}`)}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function IssueCard({ issue, canManage, onAction, onOpen }) {
  const { t } = useTranslation();
  const closed = CLOSED.includes(issue.status);
  return (
    <article className={`space-y-2 rounded-lg border bg-card p-3 ${issue.overdue ? "border-red-500/50" : "border-border"}`}
      data-testid={`dq-issue-${issue.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="outline" className={SEVERITY[issue.severity] || ""}>
          {label(t, `wp15.dq.severity.${issue.severity}`, issue.severity)}
        </Badge>
        <h3 className="font-medium">{issue.title}</h3>
        <Badge variant="secondary" className="ml-auto">{label(t, `wp15.dq.status.${issue.status}`, issue.status)}</Badge>
      </div>
      <p className="text-sm">{issue.description}</p>
      <p className="flex flex-wrap gap-x-4 text-xs text-muted-foreground">
        {issue.project_name && <span>{t("wp15.project")}: {issue.project_name}</span>}
        {issue.worker_name && <span>{t("wp15.dq.worker")}: {issue.worker_name}</span>}
        <span>{t("wp15.dq.assignee")}: {issue.assigned_to_name || t("wp15.dq.nobody")}</span>
        {issue.due_at && !closed && (
          <span className={issue.overdue ? "font-medium text-red-400" : ""}>
            {t("wp15.dq.due")}: {day(issue.due_at)}{issue.overdue ? ` · ${t("wp15.dq.overdue")}` : ""}
          </span>
        )}
      </p>
      {issue.blocks && !closed && <p className="text-xs text-amber-400">{issue.blocks}</p>}
      {issue.suggestion && !closed && <p className="text-xs text-muted-foreground">{issue.suggestion}</p>}
      {issue.note && <p className="text-xs">{t("common.notes")}: {issue.note}</p>}
      {issue.ignored && issue.status === "ignored" && (
        <p className="text-xs" data-testid="dq-ignored-reason">
          {t("wp15.reason")}: {issue.ignored.reason}
          {issue.ignored.until ? ` · ${t("wp15.dq.until")} ${day(issue.ignored.until)}` : ` · ${t("wp15.dq.permanent")}`}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {issue.link && !closed && (
          <Button size="sm" onClick={() => onOpen(issue.link)} data-testid="dq-open">
            <ExternalLink className="mr-1 h-4 w-4" />{t("wp15.dq.fix")}
          </Button>
        )}
        {canManage && !closed && (<>
          <Button size="sm" variant="outline" onClick={() => onAction("assign", issue)} data-testid="dq-assign">{t("wp15.dq.action.assign")}</Button>
          <Button size="sm" variant="outline" onClick={() => onAction("ignore", issue)} data-testid="dq-ignore">{t("wp15.dq.action.ignore")}</Button>
        </>)}
        {!closed || (issue.status === "resolved" && !issue.confirmed) ? (
          <Button size="sm" variant="outline" onClick={() => onAction("resolve", issue)} data-testid="dq-resolve">{t("wp15.dq.action.resolve")}</Button>
        ) : null}
        {canManage && issue.status === "ignored" && (
          <Button size="sm" variant="outline" onClick={() => onAction("reopen", issue)} data-testid="dq-reopen">{t("wp15.dq.action.reopen")}</Button>
        )}
      </div>
    </article>
  );
}

export default function DataQualityPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(null);
  const [people, setPeople] = useState([]);
  const [closed, setClosed] = useState(false);
  const [type, setType] = useState("");
  const [action, setAction] = useState(null);

  const load = useCallback(async () => {
    try {
      const res = await API.get(`/dq/issues?include_closed=${closed}`);
      setData(res.data);
      setFailed(null);
    } catch (err) { setFailed(apiErrorText(err, t("common.error"))); }
  }, [closed]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { load(); }, [load]);
  const canManage = !!data?.can_manage;
  useEffect(() => {
    if (!canManage) return;
    API.get("/dq/assignees").then((r) => setPeople(r.data.items || r.data || [])).catch(() => setPeople([]));
  }, [canManage]);

  const shown = useMemo(() => (data?.issues || [])
    .filter((i) => closed || !CLOSED.includes(i.status))
    .filter((i) => !type || i.type === type), [data, closed, type]);

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 md:p-6" data-testid="data-quality-page">
      <header className="flex flex-wrap items-center gap-3">
        <ShieldCheck className="h-6 w-6 text-primary" />
        <div>
          <h1 className="text-xl font-bold">{t("wp15.dq.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("wp15.dq.subtitle")}</p>
        </div>
      </header>
      {failed && <p className="rounded border border-red-500/40 p-3 text-sm text-red-400" role="alert">{failed}</p>}
      {!data && !failed && <Loader2 className="mx-auto h-8 w-8 animate-spin" />}
      {data && (<>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          {["open", "overdue", "unassigned", "ignored"].map((k) => (
            <div key={k} className="rounded-lg border border-border bg-card p-3 text-center" data-testid={`dq-count-${k}`}>
              <p className={`text-2xl font-bold ${k === "overdue" && data.counts[k] ? "text-red-400" : ""}`}>{data.counts[k]}</p>
              <p className="text-xs text-muted-foreground">{t(`wp15.dq.count.${k}`)}</p>
            </div>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <select className="rounded border border-border bg-background p-2 text-sm" value={type} aria-label={t("wp15.dq.kind")}
            onChange={(e) => setType(e.target.value)} data-testid="dq-type">
            <option value="">{t("wp15.dq.allKinds")}</option>
            {Object.entries(data.rules).map(([k, r]) => (
              <option key={k} value={k}>{r.title} ({data.counts.by_type[k] || 0})</option>
            ))}
          </select>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={closed} onChange={(e) => setClosed(e.target.checked)} data-testid="dq-closed" />
            {t("wp15.dq.showClosed")}
          </label>
        </div>
        {shown.length === 0 ? (
          <p className="py-10 text-center text-muted-foreground" data-testid="dq-empty">
            <AlertTriangle className="mx-auto mb-2 h-6 w-6 opacity-40" />{t(canManage ? "wp15.dq.empty" : "wp15.dq.emptyMine")}
          </p>
        ) : shown.map((i) => (
          <IssueCard key={i.id} issue={i} canManage={canManage} onOpen={navigate}
            onAction={(mode, issue) => setAction({ mode, issue })} />
        ))}
      </>)}
      {action && (
        <ActionDialog action={action} people={people} onClose={() => setAction(null)}
          onDone={() => { setAction(null); load(); }} />
      )}
    </div>
  );
}
