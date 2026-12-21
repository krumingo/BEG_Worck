// RC90 WP-06 — "Товари" for one article (Р187, FLOW-037 §3.2): Натоварено / Липсва / Повредено /
// Грешен артикул, the quantity with a slider (no keyboard), a photo — required when damaged.
// Less than planned = "частично": the rest goes to the owner, never decided here (Р188(1)).
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Camera, CheckCircle2, PackageX, RefreshCcw, Zap } from "lucide-react";
import { MediaUploader } from "@/components/media";
import { buildLoad, fileIdOf, fmtQty, LOAD_STATUSES, r4, tripsApi } from "@/lib/portal/deliveries";
import { BigButton, BottomSheet, Notice, QtyPicker } from "../delivery/ui";
import { useSend } from "../delivery/hooks";

const ICONS = { ok: CheckCircle2, miss: PackageX, dmg: Zap, wrong: RefreshCcw };
const ON = {
  ok: "border-emerald-500 bg-emerald-500/15 text-emerald-300",
  miss: "border-red-500 bg-red-500/15 text-red-300",
  dmg: "border-red-500 bg-red-500/15 text-red-300",
  wrong: "border-amber-500 bg-amber-500/15 text-amber-300",
};

export function initialForm(line) {
  const planned = r4(line.qty_planned);
  if (line.load_status == null) return { status: "ok", qty: planned, qtyBad: 0, fileIds: [] };
  return {
    status: line.load_status === "part" ? "ok" : line.load_status,
    qty: r4(line.qty_loaded), qtyBad: r4(line.qty_bad), fileIds: line.file_ids || [],
  };
}

export default function LoadSheet({ trip, line, onClose, onSaved, place }) {
  const { t } = useTranslation();
  const { run, busy, error, clearError } = useSend(t);
  const [form, setForm] = useState(null);
  const [problem, setProblem] = useState(null);
  useEffect(() => {
    setForm(line ? initialForm(line) : null);
    setProblem(null);
    clearError();
  }, [line, clearError]);
  if (!line || !form) return null;

  const planned = r4(line.qty_planned);
  const change = (patch) => { setProblem(null); clearError(); setForm((f) => ({ ...f, ...patch })); };
  const pick = (status) => {
    if (status === form.status) return;
    // damaged / wrong start at one piece bad, the others loaded; "Натоварено" starts at all of it
    const one = Math.min(1, planned);
    if (status === "ok") change({ status, qty: planned, qtyBad: 0 });
    else if (status === "miss") change({ status, qty: 0, qtyBad: 0 });
    else if (form.status === "dmg" || form.status === "wrong") change({ status });
    else change({ status, qtyBad: one, qty: r4(planned - one) });
  };
  const setBad = (qtyBad) => change({ qtyBad, qty: Math.min(form.qty, r4(planned - qtyBad)) });
  const save = async () => {
    const built = buildLoad(line, form);
    if (built.problem) { setProblem(built.problem); return; }
    const r = await run("load", tripsApi.url(trip.id, "load"), built.body);
    if (r) onSaved(r.trip);
  };

  const badKind = form.status === "dmg" || form.status === "wrong";
  const goodMax = r4(planned - form.qtyBad);
  const rest = r4(planned - form.qty);
  return (
    <BottomSheet open onClose={onClose} title={line.material_name} testId="load-sheet">
      <p className="-mt-2 mb-4 text-sm text-muted-foreground" data-testid="load-asked">
        {t("wp06.load.asked", { qty: fmtQty(planned), unit: line.unit })}{place ? ` · ${place}` : ""}
      </p>
      <div className="mb-4 grid grid-cols-2 gap-2" role="group" aria-label={t("wp06.load.title")}>
        {LOAD_STATUSES.map((s) => {
          const Icon = ICONS[s];
          const on = form.status === s;
          return (
            <button key={s} type="button" aria-pressed={on} onClick={() => pick(s)} data-testid={`status-${s}`}
              className={`flex min-h-[64px] items-center gap-2.5 rounded-xl border px-3 text-left text-sm font-semibold ${on ? ON[s] : "border-border bg-card text-foreground"}`}>
              <Icon className="h-6 w-6 shrink-0" />{t(`wp06.load.${s}`)}
            </button>
          );
        })}
      </div>
      <div className="mb-4 space-y-3">
        {form.status === "ok" && (
          <QtyPicker label={t("wp06.load.how_many")} value={form.qty} max={planned} unit={line.unit}
            onChange={(qty) => change({ qty })} testId="qty-loaded" />
        )}
        {badKind && (
          <QtyPicker label={t(form.status === "dmg" ? "wp06.load.how_many_dmg" : "wp06.load.how_many_wrong")}
            value={form.qtyBad} max={planned} unit={line.unit} onChange={setBad} testId="qty-bad" />
        )}
        {badKind && goodMax > 0 && (
          <QtyPicker label={t("wp06.load.how_many_good")} value={form.qty} max={goodMax} unit={line.unit}
            onChange={(qty) => change({ qty })} testId="qty-good" />
        )}
        {rest > 0 && (
          <Notice tone="warn" testId="rest-note">{t("wp06.load.rest_note", { qty: fmtQty(rest), unit: line.unit })}</Notice>
        )}
      </div>
      <div className="mb-4">
        <MediaUploader contextType="delivery" contextId={trip.id} category="delivery" multiple compact={false}
          className="[&>button]:w-full" testId="load-photo"
          label={form.status === "dmg" ? t("wp06.load.photo_required") : t("wp06.load.photo")}
          onUploaded={(rows) => change({
            fileIds: [...new Set([...form.fileIds, ...rows.map(fileIdOf).filter(Boolean)])],
          })} />
        {form.fileIds.length > 0 && (
          <p className="mt-2 flex items-center gap-1.5 text-sm text-emerald-300" data-testid="photo-count">
            <Camera className="h-4 w-4" />{t("wp06.load.photos", { n: form.fileIds.length })}
          </p>
        )}
      </div>
      {problem && <Notice tone="bad" testId="load-problem">{t(`wp06.load.problem_${problem}`)}</Notice>}
      {error && <Notice tone="bad" testId="load-error">{error.text}</Notice>}
      <BigButton className="mt-2" busy={busy === "load"} onClick={save} data-testid="save-load">{t("wp06.save")}</BigButton>
    </BottomSheet>
  );
}
