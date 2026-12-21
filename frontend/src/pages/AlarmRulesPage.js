/**
 * RC90 WP-16 (FLOW-026) — /alarms/rules, Owner and Admin: when the program raises an alarm, on
 * which level and who gets it. The built-in rules are there from the start and are not deleted,
 * only switched off; „Проблем от обекта“ is always on.
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ChevronLeft, Loader2, Pencil } from "lucide-react";
import API from "@/lib/api";
import { LEVELS, levelOf, refusal } from "@/lib/alarms";
import { LevelBadge } from "@/components/alarms/AlarmCard";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";

/** What the threshold counts — a rule of another metric is shown with its number only. */
export const UNITS = Object.freeze({
  hours_since_unload: "hours", hours_waiting: "hours", day_hours: "hours", days_overdue: "days", km_to_oil: "km",
});
const roleKey = (r) => `users.roles.${r.toLowerCase()}`;
/** „SiteManager“ here is the manager of the object the alarm is about. */
const assignLabel = (t, r) => (r === "SiteManager" ? t("wp16.rules.siteManager") : t(roleKey(r), r));

/** Mirror of backend services/alarm_rules.py MAX_DUE_HOURS. */
export const MAX_DUE_HOURS = 2160;

/** The body of the change, or a problem code when a number is not good. An empty term = by level (0). */
export function ruleBody(form, limits) {
  const due = String(form.due ?? "").trim();
  if (due && !/^\d+$/.test(due)) return { problem: "dueNumber" };
  if (Number(due) > MAX_DUE_HOURS) return { problem: "dueRange" };
  const body = { severity: form.severity, notify_roles: form.roles, assign_to: form.assign, due_hours: Number(due) };
  if (form.threshold === null) return { body };
  const text = String(form.threshold).trim().replace(",", ".");
  const n = Number(text);
  if (!text || Number.isNaN(n)) return { problem: "number" };
  if (limits && (n < limits[0] || n > limits[1])) return { problem: "range" };
  return { body: { ...body, condition: { threshold: n } } };
}

function RuleForm({ rule, meta, onSaved, onCancel }) {
  const { t } = useTranslation();
  const has = rule.condition && rule.condition.threshold !== undefined && rule.condition.threshold !== null;
  const [form, setForm] = useState({ threshold: has ? String(rule.condition.threshold) : null,
    severity: levelOf(rule.severity), roles: rule.notify_roles || [],
    assign: rule.assign_to || "Owner", due: rule.due_hours ? String(rule.due_hours) : "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const limits = (meta.limits || {})[rule.type];
  const unit = UNITS[(rule.condition || {}).metric];
  const save = async () => {
    const { body, problem } = ruleBody(form, limits);
    if (problem) {
      setError(problem.startsWith("due") ? t(`wp16.rules.${problem}`, { to: MAX_DUE_HOURS })
        : t(`wp16.rules.${problem}`, { from: limits ? limits[0] : "", to: limits ? limits[1] : "" }));
      return;
    }
    // a rule a person made keeps the rest of its condition
    if (body.condition && !limits) body.condition = { ...rule.condition, ...body.condition };
    setBusy(true);
    setError("");
    try {
      const r = await API.put(`/alarm-rules/${encodeURIComponent(rule.id)}`, body);
      onSaved(r.data);
    } catch (err) {
      setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
      setBusy(false);
    }
  };
  return (
    <div className="mt-4 space-y-4 border-t border-border pt-4" data-testid={`rule-form-${rule.type}`}>
      {has && (
        <div>
          <label className="mb-1 block text-sm font-medium" htmlFor={`thr-${rule.id}`}>{t(`wp16.rules.threshold.${rule.type}`, t("wp16.rules.threshold.other"))}</label>
          <div className="flex items-center gap-2">
            <Input id={`thr-${rule.id}`} className="w-28" inputMode="decimal" value={form.threshold} onChange={(e) => setForm({ ...form, threshold: e.target.value })} data-testid="rule-threshold" />
            {unit && <span className="text-sm text-muted-foreground">{t(`wp16.rules.unit.${unit}`)}</span>}
          </div>
        </div>
      )}
      <fieldset>
        <legend className="mb-1 text-sm font-medium">{t("wp16.rules.level")}</legend>
        <div className="flex flex-wrap gap-2">
          {[...LEVELS].reverse().map((code) => (
            <button key={code} type="button" aria-pressed={form.severity === code} onClick={() => setForm({ ...form, severity: code })} data-testid={`rule-level-${code}`}
              className={`min-h-[40px] rounded-lg border px-3 text-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-ring ${form.severity === code ? "border-primary bg-primary text-primary-foreground" : "border-border bg-background text-foreground"}`}>{t(`wp16.level.${code}`)}</button>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend className="mb-1 text-sm font-medium">{t("wp16.rules.who")}</legend>
        <p className="mb-2 text-xs text-muted-foreground">{t("wp16.rules.whoHint")}</p>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {(meta.roles || []).map((r) => (
            <label key={r} className="flex min-h-[40px] items-center gap-2 rounded-lg border border-border px-3 text-sm">
              <Checkbox checked={form.roles.includes(r)} data-testid={`rule-role-${r}`}
                onCheckedChange={(on) => setForm({ ...form, roles: on ? [...form.roles, r] : form.roles.filter((x) => x !== r) })} />
              {t(roleKey(r), r)}
            </label>
          ))}
        </div>
        {!form.roles.length && <p className="mt-2 text-xs text-amber-600 dark:text-amber-400">{t("wp16.rules.nobody")}</p>}
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <label className="mb-1 block text-sm font-medium" htmlFor={`who-${rule.id}`}>{t("wp16.rules.answers")}</label>
          <select id={`who-${rule.id}`} value={form.assign} onChange={(e) => setForm({ ...form, assign: e.target.value })} data-testid="rule-assign"
            className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm text-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            {(meta.assign_roles || []).map((r) => <option key={r} value={r}>{assignLabel(t, r)}</option>)}
          </select>
          <p className="mt-1 text-xs text-muted-foreground">{t("wp16.rules.answersHint")}</p>
        </div>
        <div>
          <label className="mb-1 block text-sm font-medium" htmlFor={`due-${rule.id}`}>{t("wp16.rules.due")}</label>
          <div className="flex items-center gap-2">
            <Input id={`due-${rule.id}`} className="w-28" inputMode="numeric" value={form.due} placeholder={String((meta.due_by_level || {})[form.severity] || "")}
              onChange={(e) => setForm({ ...form, due: e.target.value })} data-testid="rule-due" />
            <span className="text-sm text-muted-foreground">{t("wp16.rules.unit.hours")}</span>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">{t("wp16.rules.dueHint", { n: (meta.due_by_level || {})[form.severity] })}</p>
        </div>
      </div>
      {error && <p className="text-sm text-red-600 dark:text-red-400" role="alert" data-testid="rule-error">{error}</p>}
      <div className="flex gap-2">
        <Button onClick={save} disabled={busy} data-testid="rule-save">{busy && <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden />}{t("common.save")}</Button>
        <Button variant="outline" onClick={onCancel} disabled={busy}>{t("common.cancel")}</Button>
      </div>
    </div>
  );
}

export default function AlarmRulesPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(null);

  const load = useCallback(() => {
    setError("");
    return API.get("/alarm-rules").then((r) => setData(r.data))
      .catch((err) => setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") })));
  }, [t]);
  useEffect(() => { load(); }, [load]);

  const put = (rule) => setData((d) => ({ ...d, items: d.items.map((r) => (r.id === rule.id ? rule : r)) }));
  const toggle = async (rule) => {
    setBusy(rule.id);
    setMessage("");
    setError("");
    try {
      const r = await API.put(`/alarm-rules/${encodeURIComponent(rule.id)}/toggle`);
      put(r.data);
      setMessage(t(r.data.is_active ? "wp16.rules.on" : "wp16.rules.off", { name: rule.name }));
    } catch (err) {
      setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
    } finally { setBusy(null); }
  };
  const line = (r) => {
    const n = (r.condition || {}).threshold;
    if (n === undefined || n === null) return t(`wp16.rules.what.${r.type}`, "");
    return t(`wp16.rules.what.${r.type}`, { n, defaultValue: t("wp16.rules.what.other", { n }) });
  };

  return (
    <div className="mx-auto max-w-3xl space-y-4 p-4 md:p-6" data-testid="alarm-rules-page">
      <button type="button" onClick={() => navigate("/alarms")} className="-ml-2 flex min-h-[40px] items-center gap-1 rounded-lg px-2 text-sm text-muted-foreground"><ChevronLeft className="h-4 w-4" aria-hidden />{t("alarms.title")}</button>
      <div>
        <h1 className="text-xl font-bold">{t("wp16.rules.title")}</h1>
        <p className="text-sm text-muted-foreground">{t("wp16.rules.subtitle")}</p>
      </div>
      {message && <p className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-sm" role="status" data-testid="rules-message">{message}</p>}
      {error && <p className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm" role="alert" data-testid="rules-error">{error}</p>}
      {!data && !error && <div className="flex justify-center py-12"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-hidden /></div>}
      {data && data.items.map((r) => {
        const on = r.is_active !== false;
        const always = r.type === "field_problem";
        return (
          <section key={r.id} className="rounded-xl border border-border bg-card p-4" data-testid={`rule-${r.type}`}>
            <div className="flex items-start justify-between gap-3">
              <div className={on ? "min-w-0" : "min-w-0 opacity-60"}>
                <h2 className="text-base font-semibold">{r.name}</h2>
                <p className="text-sm text-muted-foreground">{line(r)}</p>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                  <LevelBadge level={r.severity} />
                  <span>{t("wp16.rules.gets")}: {(r.notify_roles && r.notify_roles.length ? r.notify_roles : ["Owner", "Admin"]).map((x) => t(roleKey(x), x)).join(", ")}</span>
                  <span data-testid={`rule-answers-${r.type}`}>{t("wp16.rules.answersLine", { who: assignLabel(t, r.assign_to || "Owner"), n: r.due_hours || (data.due_by_level || {})[levelOf(r.severity)] })}</span>
                </div>
              </div>
              {always
                ? <span className="shrink-0 text-xs text-muted-foreground" data-testid="rule-always">{t("wp16.rules.always")}</span>
                : <Switch checked={on} disabled={busy === r.id} onCheckedChange={() => toggle(r)} aria-label={t("wp16.rules.switch", { name: r.name })} data-testid={`rule-toggle-${r.type}`} />}
            </div>
            {editing === r.id
              ? <RuleForm rule={r} meta={data} onCancel={() => setEditing(null)}
                onSaved={(x) => { put(x); setEditing(null); setMessage(t("wp16.rules.saved", { name: x.name })); }} />
              : <Button size="sm" variant="outline" className="mt-3" onClick={() => { setEditing(r.id); setMessage(""); }} data-testid={`rule-edit-${r.type}`}><Pencil className="mr-1 h-4 w-4" aria-hidden />{t("wp16.rules.edit")}</Button>}
          </section>
        );
      })}
    </div>
  );
}
