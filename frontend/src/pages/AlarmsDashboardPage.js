/**
 * AlarmsDashboardPage — /alarms. FLOW-026: five levels, „видяна“ is not „решена“, „игнорирай“ only
 * with a reason. `?alarm=<id>` (from a notification) shows that one first, whatever the filter.
 * RC90 WP-16; the server gives each person only the alarms he may see.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Bell, Clock, Loader2, RefreshCcw, SlidersHorizontal, UserCheck } from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { canReadFinance } from "@/lib/financeAccess";
import { LEVEL_LOOK, LEVELS, refusal, RULE_ROLES } from "@/lib/alarms";
import AlarmCard from "@/components/alarms/AlarmCard";
import { Button } from "@/components/ui/button";

const STATUSES = ["open", "active", "acknowledged", "resolved", "ignored", ""];
const PAGE = 50;

export default function AlarmsDashboardPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const wanted = params.get("alarm");
  // SEC-02-G (SEC71-05; R20): evaluating every rule is finance-only on the backend
  const canEvaluate = canReadFinance(user?.role);
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState({});
  const [one, setOne] = useState(null);
  const [missing, setMissing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [severity, setSeverity] = useState("");
  const [status, setStatus] = useState("open");
  const [only, setOnly] = useState("");                // "" | "overdue" | "me"
  const [size, setSize] = useState(PAGE);
  const [evaluating, setEvaluating] = useState(false);
  const turn = useRef(0);

  const load = useCallback(async () => {
    turn.current += 1;
    const mine = turn.current;
    setLoading(true);
    setError("");
    try {
      const [list, count] = await Promise.all([
        API.get("/alarms", { params: { status, page_size: size, ...(severity ? { severity } : {}),
          ...(only === "overdue" ? { overdue: true } : only === "me" ? { assigned: "me" } : {}) } }),
        API.get("/alarms/count"),
      ]);
      if (turn.current !== mine) return;
      setItems(list.data.items || []);
      setTotal(list.data.total || 0);
      setCounts(count.data || {});
    } catch (err) {
      if (turn.current === mine) setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
    } finally {
      if (turn.current === mine) setLoading(false);
    }
  }, [severity, status, only, size, t]);
  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    let live = true;
    setOne(null);
    setMissing(false);
    if (!wanted) return undefined;
    API.get(`/alarms/${encodeURIComponent(wanted)}`)
      .then((r) => { if (live) setOne(r.data); })
      .catch(() => { if (live) setMissing(true); });
    return () => { live = false; };
  }, [wanted]);

  const changed = (alarm, step) => {
    setMessage(t(step === "assign" ? "wp16.assign.ok" : `wp16.step.${step}.ok`));
    if (one && one.id === alarm.id) setOne(alarm);
    load();
  };
  const evaluate = async () => {
    setEvaluating(true);
    setMessage("");
    setError("");
    try {
      const r = await API.post("/alarms/evaluate");
      setMessage(t("wp16.checked", { n: r.data.new_events || 0, closed: r.data.resolved_events || 0 }));
      load();
    } catch (err) {
      setError(refusal(err, { offline: t("wp16.offline"), fallback: t("wp16.failed") }));
    } finally { setEvaluating(false); }
  };
  const rest = items.filter((a) => !one || a.id !== one.id);

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 md:p-6" data-testid="alarms-dashboard-page">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-red-500/10"><Bell className="h-5 w-5 text-red-500" aria-hidden /></div>
          <div>
            <h1 className="text-xl font-bold">{t("alarms.title")}</h1>
            <p className="text-sm text-muted-foreground">{t("wp16.subtitle")}</p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {RULE_ROLES.includes(user?.role) && (
            <Button variant="outline" onClick={() => navigate("/alarms/rules")} data-testid="rules-btn"><SlidersHorizontal className="mr-1 h-4 w-4" aria-hidden />{t("wp16.rules.title")}</Button>
          )}
          {canEvaluate && (
            <Button variant="outline" onClick={evaluate} disabled={evaluating} data-testid="evaluate-btn">
              {evaluating ? <Loader2 className="mr-1 h-4 w-4 animate-spin" aria-hidden /> : <RefreshCcw className="mr-1 h-4 w-4" aria-hidden />}{t("alarms.evaluate")}
            </Button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5" role="group" aria-label={t("wp16.byLevel")}>
        {LEVELS.map((code) => {
          const { icon: Icon, color, box } = LEVEL_LOOK[code];
          const n = counts[code] || 0;
          const on = severity === code;
          return (
            <button key={code} type="button" aria-pressed={on} onClick={() => { setSeverity(on ? "" : code); setSize(PAGE); }} data-testid={`count-${code}`}
              className={`rounded-xl border p-3 text-center focus:outline-none focus-visible:ring-2 focus-visible:ring-ring ${n ? box : "border-border bg-card"} ${on ? "ring-2 ring-primary" : ""}`}>
              <Icon className={`mx-auto mb-1 h-5 w-5 ${color}`} aria-hidden />
              <span className={`block text-2xl font-bold ${color}`}>{n}</span>
              <span className="block text-xs text-muted-foreground">{t(`wp16.level.${code}`)}</span>
            </button>
          );
        })}
      </div>
      <p className="text-xs text-muted-foreground">{t("wp16.countHint")}</p>

      <div className="flex flex-wrap gap-2" role="group" aria-label={t("common.status")}>
        {STATUSES.map((s) => (
          <Button key={s || "all"} size="sm" variant={status === s ? "default" : "outline"} aria-pressed={status === s} onClick={() => { setStatus(s); if (only === "overdue" && !["open", "active", "acknowledged"].includes(s)) setOnly(""); setSize(PAGE); }} data-testid={`status-${s || "all"}`}>
            {t(s ? `wp16.filter.${s}` : "common.all")}
          </Button>
        ))}
      </div>
      <div className="flex flex-wrap gap-2" role="group" aria-label={t("wp16.only")}>
        <Button size="sm" variant={only === "overdue" ? "default" : "outline"} aria-pressed={only === "overdue"} data-testid="only-overdue"
          onClick={() => { setOnly(only === "overdue" ? "" : "overdue"); setStatus("open"); setSize(PAGE); }}>
          <Clock className={`mr-1 h-4 w-4 ${counts.overdue && only !== "overdue" ? "text-red-600 dark:text-red-400" : ""}`} aria-hidden />{t("wp16.onlyOverdue", { n: counts.overdue || 0 })}
        </Button>
        <Button size="sm" variant={only === "me" ? "default" : "outline"} aria-pressed={only === "me"} data-testid="only-me"
          onClick={() => { setOnly(only === "me" ? "" : "me"); setSize(PAGE); }}>
          <UserCheck className="mr-1 h-4 w-4" aria-hidden />{t("wp16.onlyMe")}
        </Button>
      </div>

      {message && <p className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-sm" role="status" data-testid="alarms-message">{message}</p>}
      {error && <p className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm" role="alert" data-testid="alarms-error">{error}</p>}
      {missing && <p className="rounded-lg border border-border bg-card px-3 py-2 text-sm" role="status" data-testid="alarm-missing">{t("wp16.notFound")}</p>}

      {one && (
        <section className="space-y-2" data-testid="alarm-wanted">
          <AlarmCard alarm={one} onChanged={changed} onOpen={navigate} highlight />
          <Button size="sm" variant="ghost" onClick={() => setParams({}, { replace: true })}>{t("wp16.showAll")}</Button>
        </section>
      )}

      {loading && !items.length ? (
        <div className="flex justify-center py-12"><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-hidden /></div>
      ) : !rest.length && !error ? (
        !one && <p className="rounded-xl border border-dashed border-border py-12 text-center text-sm text-muted-foreground" data-testid="alarms-empty">{t(status === "open" && !severity && !only ? "wp16.empty" : "wp16.emptyFilter")}</p>
      ) : (
        <div className="space-y-3">{rest.map((a) => <AlarmCard key={a.id} alarm={a} onChanged={changed} onOpen={navigate} />)}</div>
      )}
      {total > items.length && <Button variant="outline" className="w-full" disabled={loading} onClick={() => setSize((n) => n + PAGE)} data-testid="alarms-more">{t("wp16.more", { n: total - items.length })}</Button>}
    </div>
  );
}
