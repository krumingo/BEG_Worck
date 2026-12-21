// RC90 WP-15 — a read-only list of AuditEvents (FLOW-040 §12): the „Одит“ page and every
// „История“ tab. The server masks ЕГН / IBAN / phones and leaves out what the role may not see.
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2 } from "lucide-react";
import API from "@/lib/api";
import { apiErrorText } from "@/lib/idempotency";
import { actionLabel, diffRows, label, moment } from "@/lib/dataControl";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

export function AuditEventRow({ event }) {
  const { t } = useTranslation();
  const rows = diffRows(event.diff);
  const who = event.actor_name || label(t, `wp15.audit.actor.${event.actor_type}`, event.actor_type);
  return (
    <li className="space-y-1 border-b border-border py-2 text-sm" data-testid={`audit-event-${event.sequence}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <time className="font-mono text-xs text-muted-foreground">{moment(event.occurred_at)}</time>
        <span className="font-medium" title={event.action}>{actionLabel(t, event.action)}</span>
        {event.result && event.result !== "success" && (
          <Badge variant="outline" className="border-red-500/50 text-red-400">
            {label(t, `wp15.audit.result.${event.result}`, event.result)}
          </Badge>
        )}
        <span className="text-xs text-muted-foreground">{who}</span>
        {event.project_name && <span className="text-xs text-muted-foreground">{event.project_name}</span>}
      </div>
      {event.reason && <p className="text-xs">{t("wp15.reason")}: {event.reason}</p>}
      {rows.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer text-muted-foreground">{t("wp15.audit.changes")} ({rows.length})</summary>
          <dl className="mt-1 space-y-0.5 break-words pl-3">
            {rows.map((r, i) => (
              <div key={`${r.field}-${i}`}>
                {r.field && <dt className="inline font-mono text-muted-foreground">{r.field}: </dt>}
                <dd className="inline">{"value" in r ? r.value : `${r.before} → ${r.after}`}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </li>
  );
}

/** `filters` — the query of GET /audit/events; a new object value reloads from the start. */
export default function AuditEventsList({ filters }) {
  const { t } = useTranslation();
  const [items, setItems] = useState([]);
  const [next, setNext] = useState(null);
  const [state, setState] = useState("loading");
  const [failed, setFailed] = useState("");
  const query = new URLSearchParams(Object.entries(filters || {}).filter(([, v]) => v)).toString();

  const load = useCallback(async (before) => {
    setState("loading");
    try {
      const res = await API.get(`/audit/events?${query}${before ? `${query ? "&" : ""}before=${before}` : ""}`);
      setItems((old) => (before ? [...old, ...res.data.items] : res.data.items));
      setNext(res.data.next_before);
      setState("ready");
    } catch (err) {
      setFailed(apiErrorText(err, t("common.error")));
      setState("failed");
    }
  }, [query]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { setItems([]); load(null); }, [load]);

  return (
    <div data-testid="audit-events">
      {state === "failed" && <p className="text-sm text-red-400" role="alert">{failed}</p>}
      {state === "ready" && items.length === 0 && (
        <p className="py-8 text-center text-sm text-muted-foreground">{t("wp15.audit.empty")}</p>
      )}
      <ul>{items.map((e) => <AuditEventRow key={e.event_id || e.sequence} event={e} />)}</ul>
      {state === "loading" && <Loader2 className="mx-auto my-4 h-5 w-5 animate-spin" />}
      {state === "ready" && next && (
        <Button variant="outline" size="sm" className="mt-3" onClick={() => load(next)} data-testid="audit-more">
          {t("wp15.audit.more")}
        </Button>
      )}
    </div>
  );
}
