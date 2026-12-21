import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Pause, Play, Lock, Loader2 } from "lucide-react";
import API from "@/lib/api";
import { apiErrorText, createKeyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogFooter,
} from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

/**
 * RC90 WP-12 — FLOW-001 statuses on the project page.
 *  P-04A  Активен → Временно спрян: reason, who asked, responsible party, scope, date and the
 *         resume condition; back to Активен only after the seven resume checks.
 *  P-10   Приключен технически → Приключен финансово: the server lists what is still open
 *         (blockers stop the close, retentions with a future due date are only tracked).
 * Owner / Admin only (P-07) — the server refuses everyone else.
 */
export const PARTIES = ["client", "beg", "subcontractor", "supplier", "designer", "authority", "weather", "other"];
export const RESUME_CHECKS = ["conditions", "prices", "materials", "resources", "risk", "schedule", "contract_effect"];
export const LIFECYCLE_ROLES = ["Owner", "Admin"];

const today = () => new Date().toISOString().slice(0, 10);
const keys = { pause: createKeyHolder(), resume: createKeyHolder(), close: createKeyHolder(),
  retention: createKeyHolder() };

async function send(kind, url, body) {
  const holder = keys[kind];
  try {
    const res = await API.post(url, body, idempotencyHeaders(holder.get()));
    holder.settle(null);
    return res;
  } catch (err) {
    holder.settle(err);
    throw err;
  }
}

export function statusLabel(t, status) {
  const key = `wp12.status.${status}`;
  const out = t(key);
  return out && out !== key ? out : status;
}

export function PauseForm({ form, setForm, t }) {
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e?.target ? e.target.value : e }));
  return (
    <div className="space-y-3">
      <div className="space-y-1">
        <Label className="text-xs">{t("wp12.life.reason")} *</Label>
        <Textarea value={form.reason} onChange={set("reason")} data-testid="pause-reason" />
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <Label className="text-xs">{t("wp12.life.requestedBy")} *</Label>
          <Input value={form.requested_by} onChange={set("requested_by")} data-testid="pause-requested-by" />
        </div>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp12.life.party")} *</Label>
          <Select value={form.responsible_party} onValueChange={set("responsible_party")}>
            <SelectTrigger data-testid="pause-party"><SelectValue placeholder="—" /></SelectTrigger>
            <SelectContent>
              {PARTIES.map((p) => <SelectItem key={p} value={p}>{t(`wp12.life.parties.${p}`)}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp12.life.scope")}</Label>
          <Select value={form.scope} onValueChange={set("scope")}>
            <SelectTrigger data-testid="pause-scope"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="whole">{t("wp12.life.scopeWhole")}</SelectItem>
              <SelectItem value="part">{t("wp12.life.scopePart")}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp12.life.pauseDate")} *</Label>
          <Input type="date" value={form.pause_date} onChange={set("pause_date")} data-testid="pause-date" />
        </div>
      </div>
      {form.scope === "part" && (
        <div className="space-y-1">
          <Label className="text-xs">{t("wp12.life.scopeNote")} *</Label>
          <Input value={form.scope_note} onChange={set("scope_note")} data-testid="pause-scope-note" />
        </div>
      )}
      <div className="space-y-1">
        <Label className="text-xs">{t("wp12.life.resumeCondition")} *</Label>
        <Input value={form.resume_condition} onChange={set("resume_condition")} data-testid="pause-resume-condition" />
      </div>
      <div className="space-y-1">
        <Label className="text-xs">{t("wp12.life.expectedResume")}</Label>
        <Input type="date" value={form.expected_resume_date} onChange={set("expected_resume_date")} />
      </div>
    </div>
  );
}

export function pauseFormMissing(form) {
  const need = ["reason", "requested_by", "responsible_party", "pause_date", "resume_condition"];
  if (form.scope === "part") need.push("scope_note");
  return need.filter((k) => !String(form[k] || "").trim());
}

// BOT4-06: a retention without a due date stops the close until its date is entered here
function RetentionDateRow({ item, t, onSetDate }) {
  const [due, setDue] = useState("");
  return (
    <li className="flex items-center gap-2 text-xs text-red-300">
      <span className="flex-1">{item.number || item.act_id} · {Number(item.amount).toFixed(2)}</span>
      <Input type="date" value={due} onChange={(e) => setDue(e.target.value)} className="h-7 w-36 text-xs"
        aria-label={t("wp12.acts.retentionDue")} data-testid={`retention-date-${item.act_id}`} />
      <Button size="sm" variant="outline" className="h-7" disabled={!due} onClick={() => onSetDate(item, due)}
        data-testid={`retention-save-${item.act_id}`}>{t("wp12.life.setDate")}</Button>
    </li>
  );
}

export function CloseCheckList({ check, t, onSetDate }) {
  if (!check) return <p className="text-xs text-gray-400">{t("wp12.life.checking")}</p>;
  const row = (b, cls) => (
    <li key={b.kind} className={`text-xs ${cls}`} data-testid={`close-${b.kind}`}>
      {b.label} — {b.count}{b.amount != null ? ` · ${Number(b.amount).toFixed(2)}` : ""}
    </li>
  );
  const undated = check.blockers.find((b) => b.kind === "retention_no_date")?.items || [];
  return (
    <div className="space-y-2" data-testid="financial-close-check">
      {check.can_close
        ? <p className="text-xs text-emerald-400">{t("wp12.life.canClose")}</p>
        : (<div><p className="text-xs font-semibold text-red-400">{t("wp12.life.blockers")}</p>
            <ul className="list-disc pl-4">{check.blockers.map((b) => row(b, "text-red-300"))}</ul></div>)}
      {onSetDate && undated.length > 0 && (
        <ul className="space-y-1" data-testid="retention-dates">
          {undated.map((i) => <RetentionDateRow key={i.act_id} item={i} t={t} onSetDate={onSetDate} />)}
        </ul>
      )}
      {check.tracked?.length > 0 && (
        <div><p className="text-xs font-semibold text-amber-400">{t("wp12.life.tracked")}</p>
          <ul className="list-disc pl-4">{check.tracked.map((b) => row(b, "text-amber-300"))}</ul></div>
      )}
      {check.not_checked?.length > 0 && (
        <p className="text-[11px] text-gray-500">{t("wp12.life.notChecked")}: {check.not_checked.join(", ")}</p>
      )}
    </div>
  );
}

export default function ProjectLifecycleBar({ project, role, onDone }) {
  const { t } = useTranslation();
  const [dialog, setDialog] = useState(null);   // "pause" | "resume" | "close"
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [form, setForm] = useState({});
  const [checks, setChecks] = useState({});
  const [check, setCheck] = useState(null);
  if (!project || !LIFECYCLE_ROLES.includes(role)) return null;
  const status = project.status;

  const loadCheck = () => {
    setCheck(null);
    API.get(`/projects/${project.id}/financial-close-check`)
      .then((r) => setCheck(r.data))
      .catch((err) => setError(apiErrorText(err, t("wp12.life.failed"))));
  };

  const setRetentionDate = async (item, due) => {
    setError("");
    try {
      await send("retention", `/projects/${project.id}/retention-due-date`,
        { act_type: item.act_type, act_id: item.act_id, due_date: due });
      loadCheck();
    } catch (err) { setError(apiErrorText(err, t("wp12.life.failed"))); }
  };

  const open = (kind) => {
    setError(""); setDialog(kind);
    if (kind === "pause") {
      setForm({ reason: "", requested_by: "", responsible_party: "", scope: "whole", scope_note: "",
        pause_date: today(), resume_condition: "", expected_resume_date: "" });
    } else if (kind === "resume") {
      setForm({ reason: "", needs_annex_or_extra_offer: false }); setChecks({});
    } else {
      setForm({ reason: "" }); loadCheck();
    }
  };

  const submit = async () => {
    setError("");
    let url; let body; let missing = [];
    if (dialog === "pause") {
      missing = pauseFormMissing(form);
      body = { ...form, expected_resume_date: form.expected_resume_date || null,
        scope_note: form.scope === "part" ? form.scope_note : null };
      url = `/projects/${project.id}/pause`;
    } else if (dialog === "resume") {
      if (!form.reason?.trim() || RESUME_CHECKS.some((c) => !checks[c])) missing = ["reason"];
      body = { reason: form.reason, checks, needs_annex_or_extra_offer: !!form.needs_annex_or_extra_offer };
      url = `/projects/${project.id}/resume`;
    } else {
      if (!form.reason?.trim()) missing = ["reason"];
      body = { reason: form.reason };
      url = `/projects/${project.id}/financial-close`;
    }
    if (missing.length) { setError(t("wp12.life.fillRequired")); return; }
    setSaving(true);
    try {
      const res = await send(dialog, url, body);
      setDialog(null);
      onDone && onDone(res.data);
    } catch (err) {
      setError(apiErrorText(err, t("wp12.life.failed")));
    } finally { setSaving(false); }
  };

  const title = { pause: "wp12.life.pauseTitle", resume: "wp12.life.resumeTitle", close: "wp12.life.finTitle" }[dialog];
  const help = { pause: "wp12.life.pauseHelp", resume: "wp12.life.resumeHelp", close: "wp12.life.finHelp" }[dialog];

  return (
    <>
      {status === "Active" && (
        <Button size="sm" variant="outline" onClick={() => open("pause")} className="text-amber-400 border-amber-500/30" data-testid="project-pause-btn">
          <Pause className="w-4 h-4 mr-1" /> {t("wp12.life.pause")}
        </Button>
      )}
      {(status === "Paused" || status === "Stopped") && (
        <Button size="sm" variant="outline" onClick={() => open("resume")} className="text-emerald-400 border-emerald-500/30" data-testid="project-resume-btn">
          <Play className="w-4 h-4 mr-1" /> {t("wp12.life.resume")}
        </Button>
      )}
      {status === "Completed" && (
        <Button size="sm" variant="outline" onClick={() => open("close")} className="text-blue-400 border-blue-500/30" data-testid="project-finclose-btn">
          <Lock className="w-4 h-4 mr-1" /> {t("wp12.life.finClose")}
        </Button>
      )}
      <Dialog open={!!dialog} onOpenChange={(v) => !v && setDialog(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{title && t(title)}</DialogTitle>
            <DialogDescription>{help && t(help)}</DialogDescription>
          </DialogHeader>
          {dialog === "pause" && <PauseForm form={form} setForm={setForm} t={t} />}
          {dialog === "resume" && (
            <div className="space-y-2">
              {RESUME_CHECKS.map((c) => (
                <label key={c} className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={!!checks[c]} data-testid={`resume-check-${c}`}
                    onChange={(e) => setChecks((s) => ({ ...s, [c]: e.target.checked }))} />
                  {t(`wp12.life.checks.${c}`)}
                </label>
              ))}
              <label className="flex items-center gap-2 text-sm text-amber-300">
                <input type="checkbox" checked={!!form.needs_annex_or_extra_offer}
                  onChange={(e) => setForm((f) => ({ ...f, needs_annex_or_extra_offer: e.target.checked }))} />
                {t("wp12.life.needsAnnex")}
              </label>
            </div>
          )}
          {dialog === "close" && <CloseCheckList check={check} t={t} onSetDate={setRetentionDate} />}
          {dialog !== "pause" && dialog && (
            <div className="space-y-1">
              <Label className="text-xs">{t("wp12.life.reason")} *</Label>
              <Textarea value={form.reason || ""} data-testid="lifecycle-reason"
                onChange={(e) => setForm((f) => ({ ...f, reason: e.target.value }))} />
            </div>
          )}
          {error && <p className="text-xs text-red-400" data-testid="lifecycle-error">{error}</p>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>{t("wp12.life.cancel")}</Button>
            <Button onClick={submit} disabled={saving || (dialog === "close" && !check?.can_close)} data-testid="lifecycle-submit">
              {saving && <Loader2 className="w-4 h-4 mr-1 animate-spin" />} {t("wp12.life.confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
