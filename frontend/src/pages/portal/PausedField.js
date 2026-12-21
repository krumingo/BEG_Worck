/**
 * RC90 glue-02 (Р203) — a temporarily paused object: the warning „Обектът е временно спрян
 * от <дата>“ and ONE field for the reason, sent as `pause_reason`. The rule is the server's
 * (services/paused_object.py); lib/pausedObject.js reads its answer. The field appears before
 * the send when my-sites already says the object is paused, or after a refusal when it does not.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { pausedRefusal, pausedToday } from "@/lib/pausedObject";
import { FIELD, Notice } from "./ui";

const MIN = 3;                 // as every reason of the portal (ReasonSheet)
const MAX = 500;               // paused_object.MAX_REASON

/**
 * `sites` — the rows of /technician/my-sites; `ids` — the objects of this report; `day` — its day.
 * → { rows, ok, reason, value, setValue, reasonFor(id), refused(err), clear() }
 */
export function usePauseReason(sites, ids, day) {
  const [value, setValue] = useState("");
  const [told, setTold] = useState({});          // what the server said: { "<id>|<day>": message }
  const noon = new Date(`${day}T12:00:00`);
  const rows = [...new Set(ids)].filter(Boolean).map((id) => {
    const site = (sites || []).find((s) => s.project_id === id);
    const message = told[`${id}|${day}`] || (pausedToday(site?.paused, noon) ? site.paused.message : null);
    return message ? { id, name: site?.name || "", message } : null;
  }).filter(Boolean);
  const text = value.trim();
  const ok = !rows.length || text.length >= MIN;
  const reason = rows.length && ok ? text : undefined;
  return {
    rows, ok, reason, value, setValue,
    reasonFor: (id) => (rows.some((r) => r.id === id) ? reason : undefined),
    /** true — the server wants the reason and the field is now on the screen. */
    refused: (err) => {
      const d = pausedRefusal(err);
      if (!d || reason) return false;             // with a reason already sent it is another refusal
      setTold((m) => ({ ...m, [`${d.project_id || ids[0]}|${day}`]: d.message }));
      return true;
    },
    clear: () => { setValue(""); setTold({}); },
  };
}

export default function PausedField({ pause, testId = "paused" }) {
  const { t } = useTranslation();
  if (!pause.rows.length) return null;
  return (
    <div data-testid={testId}>
      <Notice tone="warn" testId={`${testId}-warning`}>
        {pause.rows.map((r) => <p key={r.id}>{pause.rows.length > 1 && r.name ? <b>{r.name}: </b> : null}{r.message}</p>)}
      </Notice>
      <label className="mb-3 block text-sm font-medium text-foreground">
        {t("wp02.paused.label")}
        <textarea rows={2} maxLength={MAX} className={`${FIELD} mt-1.5 h-auto py-2.5`} value={pause.value}
          onChange={(e) => pause.setValue(e.target.value)} data-testid={`${testId}-reason`} />
      </label>
    </div>
  );
}
