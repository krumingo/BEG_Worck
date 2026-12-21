/**
 * RC90 glue-02 (BOT1-19, FLOW-014 §PDF / експорт) — the daily report of ONE object for ONE day as
 * a PDF: people, hours, activities, notes, status / who checked it, and the photos the person
 * chooses. The sheet goes to the browser's print window („Запази като PDF“) — no second copy of
 * the report is stored. No amounts: the sheet may leave the company (Р182).
 */
import { useState } from "react";
import { createPortal } from "react-dom";
import { Check, FileDown } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { getGallery, isImage, MediaThumb } from "@/components/media";
import { reportLines } from "@/lib/portal/api";
import { countsForDay, fmtHours, lineStatus, normActivity, r2, sumHours } from "@/lib/portal/rules";
import { useLoad } from "@/lib/portal/useLoad";

const PRINT_ID = "day-report-print";
// Only the sheet is printed; the app behind it is hidden for the moment of the print.
const PRINT_CSS = `#${PRINT_ID}{display:none}
@media print{html,body{overflow:visible!important;height:auto!important}body>*:not(#${PRINT_ID}){display:none!important}
#${PRINT_ID}{display:block!important;color:#000;background:#fff;font:12px sans-serif}
#${PRINT_ID} table{width:100%;border-collapse:collapse;margin:8px 0 14px}
#${PRINT_ID} th,#${PRINT_ID} td{border:1px solid #999;padding:4px 6px;text-align:left;vertical-align:top}
#${PRINT_ID} tr,#${PRINT_ID} .shot{break-inside:avoid}
#${PRINT_ID} .shots{display:flex;flex-wrap:wrap;gap:8px}}`;

/** Hours per activity — only the lines that count (a returned one does not). */
export function byActivity(lines) {
  const map = new Map();
  for (const l of lines.filter(countsForDay)) {
    const k = normActivity(l.smr_type);
    const g = map.get(k) || { name: l.smr_type || "—", hours: 0, people: new Set() };
    g.hours = r2(g.hours + (Number(l.hours) || 0));
    g.people.add(l.worker_id);
    map.set(k, g);
  }
  return [...map.values()].map((g) => ({ ...g, people: g.people.size })).sort((a, b) => b.hours - a.hours);
}
export const dayText = (d) => String(d || "").split("-").reverse().join(".");

async function load(projectId, date) {
  const [day, gallery] = await Promise.all([
    reportLines({ project_id: projectId, date_from: date, date_to: date }),
    getGallery({ project_id: projectId, date_from: date, date_to: date }).catch(() => null),
  ]);
  const photos = ((gallery && gallery.items) || []).filter((p) => isImage(p) && p.category !== "receipt");
  return { lines: day.items, partial: day.partial, photos, noPhotos: gallery === null };
}

export default function DayReportPdf({ projectId, siteName, date, onClose }) {
  const { t } = useTranslation();
  const state = useLoad(() => load(projectId, date), [projectId, date]);
  const { lines = [], photos = [], partial, noPhotos } = state.data || {};
  const [off, setOff] = useState([]);                 // photos left out by the person
  const [wait, setWait] = useState(false);
  const chosen = photos.filter((p) => !off.includes(p.id));
  const title = `${t("wp02.pdf.title")} — ${siteName || ""} — ${dayText(date)}`;

  const print = () => {
    // a photo that has not arrived yet would be missing on the paper
    const got = document.querySelectorAll(`#${PRINT_ID} .shot img`).length + document.querySelectorAll(`#${PRINT_ID} [data-testid="media-thumb-failed"]`).length;
    setWait(got < chosen.length);
    if (got < chosen.length) return;
    const before = document.title;
    document.title = title;                           // the browser offers it as the file name
    try { window.print(); } finally { document.title = before; }
  };
  const status = (l) => t(`wp02.status.${lineStatus(l)}`);

  return (
    <Dialog open onOpenChange={(v) => { if (!v) onClose(); }}>
      <DialogContent className="max-h-[88vh] max-w-xl overflow-y-auto" data-testid="day-report-pdf">
        <DialogHeader><DialogTitle>{title}</DialogTitle></DialogHeader>
        {state.error && !state.data && <p className="text-sm text-red-500" role="alert">{t("wp02.err.generic")}</p>}
        {!state.data && !state.error && <p className="text-sm text-muted-foreground">{t("wp02.loading")}</p>}
        {state.data && (
          <div className="space-y-3">
            <p className="text-sm">{t("wp02.pdf.summary", { people: new Set(lines.filter(countsForDay).map((l) => l.worker_id)).size, hours: fmtHours(sumHours(lines.filter(countsForDay))) })}</p>
            {partial && <p className="text-sm text-amber-500" role="alert">{t("wp02.pdf.partial")}</p>}
            {noPhotos && <p className="text-sm text-amber-500">{t("wp02.pdf.photosFailed")}</p>}
            {photos.length > 0 && (
              <>
                <p className="text-xs text-muted-foreground">{t("wp02.pdf.pick", { n: chosen.length, all: photos.length })}</p>
                <div className="flex flex-wrap gap-2">
                  {photos.map((p) => {
                    const on = !off.includes(p.id);
                    return (
                      <button key={p.id} type="button" aria-pressed={on} aria-label={p.filename || t("wp02.photo")} data-testid={`pdf-photo-${p.id}`}
                        onClick={() => setOff((x) => (on ? [...x, p.id] : x.filter((i) => i !== p.id)))}
                        className={`relative rounded-lg border-2 ${on ? "border-primary" : "border-transparent opacity-40"}`}>
                        <MediaThumb item={p} className="h-20 w-20" />
                        {on && <Check className="absolute right-1 top-1 h-4 w-4 rounded-full bg-primary text-primary-foreground" aria-hidden />}
                      </button>
                    );
                  })}
                </div>
              </>
            )}
            {wait && <p className="text-sm text-amber-500" role="status" data-testid="pdf-wait">{t("wp02.pdf.wait")}</p>}
            <Button onClick={print} disabled={!lines.length || partial} data-testid="pdf-print"><FileDown className="mr-2 h-4 w-4" />{t("wp02.pdf.print")}</Button>
          </div>
        )}
      </DialogContent>
      {state.data && createPortal(
        <div id={PRINT_ID} data-testid="pdf-sheet">
          <style>{PRINT_CSS}</style>
          <h1>{t("wp02.pdf.title")}</h1>
          <p>{t("wp02.object")}: <b>{siteName}</b> · {dayText(date)}</p>
          <table>
            <thead><tr>{["person", "activity", "hours", "note", "status"].map((k) => <th key={k}>{t(`wp02.pdf.col.${k}`)}</th>)}</tr></thead>
            <tbody>
              {lines.map((l) => (
                <tr key={l.id}>
                  <td>{l.worker_name}</td>
                  <td>{l.smr_type}{(l.file_ids || []).length ? ` · ${t("wp02.pdf.withPhoto")}` : ""}</td>
                  <td>{fmtHours(l.hours)}{l.over_8_confirmed ? ` (${t("wp02.over8.badge")})` : ""}</td>
                  <td>{[l.notes, l.pause_reason && `${t("wp02.paused.badge")}: ${l.pause_reason}`].filter(Boolean).join(" · ")}</td>
                  <td>{status(l)}{l.approved_by_name ? ` — ${l.approved_by_name}` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h3>{t("wp02.pdf.byActivity")}</h3>
          <table><tbody>
            {byActivity(lines).map((g) => <tr key={g.name}><td>{g.name}</td><td>{t("wp02.stats.men", { n: g.people })}</td><td>{t("wp02.h", { n: fmtHours(g.hours) })}</td></tr>)}
            <tr><td><b>{t("wp02.report.total")}</b></td><td /><td><b>{t("wp02.h", { n: fmtHours(sumHours(lines.filter(countsForDay))) })}</b></td></tr>
          </tbody></table>
          {chosen.length > 0 && (
            <><h3>{t("wp02.pdf.photos")}</h3>
              <div className="shots">{chosen.map((p) => <div className="shot" key={p.id}><MediaThumb item={p} className="h-56 w-56" /></div>)}</div></>
          )}
        </div>, document.body)}
    </Dialog>
  );
}
