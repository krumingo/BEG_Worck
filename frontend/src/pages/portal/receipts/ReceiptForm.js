// RC90 WP-08 — the receipt as the person checks it: project, lines, „Платих с“ (Р194, Р196–Р199).
// Used by „📷 Снимай фактура“, by the correction of a returned receipt and by the office.
import { useState } from "react";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { lineAmounts, parseNum, rescale } from "./receiptMath";
import { GROSS, NET, VEHICLE_SUBKINDS, emptyLine, formTotals, isAssetLine, isOffice, modeOf, setAllProjects } from "./formState";
import { LineProjects, ProjectPicker, payWaysFor } from "./pickers";
import { BigButton, FIELD, FullSheet, KIND_ICON, PAY_ICON, Tile, cash, useText } from "./ui";

const LINE_ICON = { material: "🧱", consumable: "🧴", tool: "🔧", machine: "🛠️" };

export function PayTiles({ value, onChange, role }) {
  const t = useText();
  const ways = payWaysFor(role);
  return (
    <section className="space-y-2" data-testid="pay-tiles">
      <h3 className="text-sm font-semibold">{t("paidWith")}</h3>
      <div className={`grid gap-2 ${ways.length === 2 ? "grid-cols-2" : "grid-cols-4"}`}>
        {ways.map((w) => <Tile key={w} icon={PAY_ICON[w]} label={t(`pay.${w}`)} active={value === w} onClick={() => onChange(w)} testId={`pay-${w}`} />)}
      </div>
    </section>
  );
}

/** Where a line goes, in words. */
export function useDestination(projects, vehicles = []) {
  const t = useText();
  const name = (id) => projects.find((p) => p.id === id)?.name || id;
  return (line) => {
    if (isAssetLine(line)) return `🏢 ${t("companyAsset")}`;
    const parts = line.parts || [];
    if (parts.length === 1) return `🏗️ ${name(parts[0].ref_id)}`;
    if (parts.length > 1) return `🏗️ ${parts.map((p) => `${name(p.ref_id)} ${p.qty}`).join(" · ")}`;
    const other = (line.other || [])[0];
    if (other?.type === "vehicle") return `🚐 ${vehicles.find((v) => v.id === other.ref_id)?.name || t("kind.vehicle")}`;
    if (other) return `🏢 ${t("companyAsset")}`;
    return `🏗️ ${t("choose")}`;
  };
}

function LineEditor({ line, role, mode, currency, lockProject, onSave, onRemove, onBack }) {
  const t = useText();
  const [row, setRow] = useState(line);
  const set = (k, v) => setRow((r) => ({ ...r, [k]: v }));
  const qty = parseNum(row.qty);
  const amounts = lineAmounts(row, mode);
  const ok = row.description.trim() && qty > 0 && parseNum(row.price) > 0;
  const worker = role === "Worker";
  // Р198: back from tool / machine to material → the company-property destination falls away
  const other = isAssetLine(row) ? row.other : (row.other || []).filter((a) => a.type !== "company_asset");
  const save = () => onSave({ ...row, description: row.description.trim(), qty, check: false, other,
    parts: lockProject ? row.parts : rescale(row.parts || [], qty) });
  return (
    <FullSheet title={t("line")} onBack={onBack} testId="line-editor"
      footer={<BigButton onClick={save} disabled={!ok} data-testid="line-save">{t("done")}</BigButton>}>
      <label className="block space-y-1 text-sm">{t("name")}
        <input className={FIELD} value={row.description} maxLength={300} onChange={(e) => set("description", e.target.value)} data-testid="line-name" />
      </label>
      <div className="space-y-1 text-sm">
        <span>{t("qty")}</span>
        <div className="flex items-center gap-2">
          <button type="button" className="h-12 w-12 rounded-xl border border-border text-xl" aria-label={`− ${t("qty")}`}
            disabled={!(qty > 1)} onClick={() => set("qty", Math.round((qty - 1) * 1e6) / 1e6)}>−</button>
          <input className={`${FIELD} text-center`} inputMode="decimal" value={row.qty} aria-label={t("qty")}
            onChange={(e) => set("qty", e.target.value)} data-testid="line-qty" />
          <button type="button" className="h-12 w-12 rounded-xl border border-border text-xl" aria-label={`+ ${t("qty")}`}
            onClick={() => set("qty", Math.round(((qty || 0) + 1) * 1e6) / 1e6)}>＋</button>
          <input className={`${FIELD} w-20`} value={row.unit || ""} maxLength={20} placeholder={t("unit")} aria-label={t("unit")}
            onChange={(e) => set("unit", e.target.value)} />
        </div>
      </div>
      <label className="block space-y-1 text-sm">{worker ? t("price") : t(mode === GROSS ? "priceGross" : "priceNet")}
        <input className={FIELD} inputMode="decimal" value={row.price} onChange={(e) => set("price", e.target.value)} data-testid="line-price" />
      </label>
      {!worker && (
        <div className="space-y-1 text-sm">
          <span>{t("vatRate")}</span>
          <div className="grid grid-cols-3 gap-2">
            {[20, 9, 0].map((v) => <Tile key={v} label={`${v} %`} active={Number(row.vat) === v} onClick={() => set("vat", v)} testId={`vat-${v}`} />)}
          </div>
        </div>
      )}
      {isOffice(role) && (
        <div className="grid grid-cols-4 gap-2" data-testid="line-kinds">
          {Object.keys(LINE_ICON).map((k) => (
            <Tile key={k} icon={LINE_ICON[k]} label={t(`lineKind.${k}`)} active={(row.line_kind || "material") === k}
              onClick={() => set("line_kind", k)} testId={`line-kind-${k}`} />
          ))}
        </div>
      )}
      <p className="text-right text-lg font-bold" data-testid="line-total">{cash(amounts.inc, currency)}</p>
      {onRemove && <BigButton variant="danger" onClick={onRemove} data-testid="line-remove"><Trash2 className="h-5 w-5" /> {t("removeLine")}</BigButton>}
    </FullSheet>
  );
}

export default function ReceiptForm({ form, setForm, role, projects, vehicles = [], accounts = [], showAccount = false }) {
  const t = useText();
  const [screen, setScreen] = useState(null);        // {type: project | line | split, key}
  const [details, setDetails] = useState(false);
  const dest = useDestination(projects, vehicles);
  const worker = role === "Worker";
  const mode = modeOf(form);
  const sum = formTotals(form);
  const fuel = form.doc_kind === "fuel";
  const carDoc = form.doc_kind !== "goods";
  const byProject = !carDoc || !form.vehicle_id;
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));
  const close = () => setScreen(null);
  const putLine = (row) => setForm((f) => ({ ...f,
    lines: f.lines.some((l) => l.key === row.key) ? f.lines.map((l) => (l.key === row.key ? row : l)) : [...f.lines, row] }));
  const car = carDoc ? vehicles.find((v) => v.id === form.vehicle_id) : null;
  const oil = form.doc_kind === "vehicle" && form.doc_subkind === "oil";
  const current = screen?.key ? form.lines.find((l) => l.key === screen.key) : null;

  const chosen = [...new Set(form.lines.filter((l) => !isAssetLine(l)).flatMap((l) => (l.parts || []).map((p) => p.ref_id)))];
  const whole = fuel || !form.lines.length ? form.project_id : chosen.length === 1 ? chosen[0] : null;
  const projectLabel = whole ? projects.find((p) => p.id === whole)?.name || whole : chosen.length > 1 ? t("different") : t("choose");

  return (
    <div className="space-y-5" data-testid="receipt-form">
      {carDoc && (
        <section className="space-y-2">
          <h3 className="text-sm font-semibold">{KIND_ICON.vehicle} {t("vehicle")}</h3>
          {vehicles.length === 0 ? <p className="text-sm text-muted-foreground" data-testid="no-vehicles">{t("noVehicles")}</p> : (
            <div className="grid grid-cols-2 gap-2">
              {vehicles.map((v) => <Tile key={v.id} icon="🚐" label={v.name} active={form.vehicle_id === v.id}
                onClick={() => set("vehicle_id", form.vehicle_id === v.id ? null : v.id)} testId={`vehicle-${v.id}`} />)}
            </div>
          )}
        </section>
      )}
      {form.doc_kind === "vehicle" && (
        <div className="grid grid-cols-4 gap-2">
          {VEHICLE_SUBKINDS.map((k) => <Tile key={k} label={t(`subkind.${k}`)} active={form.doc_subkind === k} onClick={() => set("doc_subkind", k)} testId={`subkind-${k}`} />)}
        </div>
      )}
      {car?.tracksKm && (
        <label className="block space-y-1 text-sm">{t("km")}
          <input className={FIELD} inputMode="numeric" value={form.odometer_km} onChange={(e) => set("odometer_km", e.target.value)} data-testid="odometer" />
          <span className="block text-xs text-muted-foreground" data-testid="odometer-hint">{car.km != null ? t("kmLast", { n: car.km }) : ""}{oil ? ` 🛢️ ${t("kmOil")}` : ""}</span>
        </label>
      )}
      {byProject && (
        <button type="button" onClick={() => setScreen({ type: "project" })} data-testid="receipt-project"
          className="flex min-h-[56px] w-full items-center justify-between rounded-2xl border border-border bg-card px-4 text-left text-base font-semibold">
          <span>🏗️ {t("project")}: {projectLabel}</span><span aria-hidden="true">›</span>
        </button>
      )}

      {fuel ? (
        <div className="grid grid-cols-2 gap-3">
          <label className="space-y-1 text-sm">{t("litres")}
            <input className={FIELD} inputMode="decimal" value={form.litres} onChange={(e) => set("litres", e.target.value)} data-testid="fuel-litres" />
          </label>
          <label className="space-y-1 text-sm">{t("amount")}
            <input className={FIELD} inputMode="decimal" value={form.amount} onChange={(e) => set("amount", e.target.value)} data-testid="fuel-amount" />
          </label>
        </div>
      ) : (
        <section className="space-y-2">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold">{t("lines")}</h3>
            {!worker && (
              <div className="flex overflow-hidden rounded-lg border border-border text-xs" data-testid="price-mode">
                {[GROSS, NET].map((m) => (
                  <button key={m} type="button" aria-pressed={form.mode === m} data-testid={`mode-${m}`}
                    className={`px-3 py-2 ${form.mode === m ? "bg-primary/20 font-semibold" : ""}`} onClick={() => set("mode", m)}>
                    {t(m === GROSS ? "withVat" : "withoutVat")}</button>
                ))}
              </div>
            )}
          </div>
          {form.lines.map((l) => (
            <div key={l.key} className={`rounded-2xl border bg-card ${l.check ? "border-amber-500" : "border-border"}`} data-testid={`line-${l.key}`}>
              <button type="button" className="flex w-full items-center gap-2 p-3 text-left" onClick={() => setScreen({ type: "line", key: l.key })} data-testid={`line-open-${l.key}`}>
                <span aria-hidden="true">{l.check ? "⚠️" : LINE_ICON[l.line_kind || "material"]}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{l.description || t("noName")}</span>
                  <span className="block text-xs text-muted-foreground">{l.qty} {l.unit} × {l.price === "" ? "?" : cash(parseNum(l.price), form.currency)}
                    {l.asset && isOffice(role) ? ` · 🔧 ${t("maybeAsset")}` : ""}</span>
                </span>
                <span className="font-mono font-semibold">{cash(lineAmounts(l, mode).inc, form.currency)}</span>
                <Pencil className="h-4 w-4 text-muted-foreground" />
              </button>
              {byProject && (
                <button type="button" disabled={isAssetLine(l)} onClick={() => setScreen({ type: "split", key: l.key })} data-testid={`line-project-${l.key}`}
                  className="flex min-h-[44px] w-full items-center justify-between border-t border-border px-3 text-left text-sm disabled:opacity-70">
                  <span className="truncate">{dest(l)}{l.suggested ? ` · 📦 ${l.suggested === true ? t("fromRequest") : l.suggested}` : ""}</span>
                  <span aria-hidden="true">{isAssetLine(l) ? "🔒" : "›"}</span>
                </button>
              )}
            </div>
          ))}
          <BigButton variant="outline" onClick={() => setScreen({ type: "line", key: null, row: emptyLine(form.project_id || whole) })} data-testid="add-line">
            <Plus className="h-5 w-5" /> {t("addLine")}</BigButton>
        </section>
      )}

      <section className="rounded-2xl border border-border bg-card p-3 text-sm" data-testid="receipt-totals">
        {!worker && <>
          <div className="flex justify-between"><span>{t("net")}</span><span className="font-mono" data-testid="total-net">{cash(sum.ex, form.currency)}</span></div>
          <div className="flex justify-between"><span>{t("vat")}</span><span className="font-mono" data-testid="total-vat">{cash(sum.vat, form.currency)}</span></div>
        </>}
        <div className="flex justify-between text-lg font-bold"><span>{t("total")}</span><span className="font-mono" data-testid="total-inc">{cash(sum.inc, form.currency)}</span></div>
      </section>

      <PayTiles value={form.paid_with} role={role} onChange={(v) => set("paid_with", v)} />
      {showAccount && form.paid_with === "card" && (
        <label className="block space-y-1 text-sm">{t("cardAccount")}
          <select className={FIELD} value={form.account_id || ""} onChange={(e) => set("account_id", e.target.value || null)} data-testid="card-account">
            <option value="">{t("choose")}</option>
            {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </label>
      )}

      {(!form.currency || details) && (
        <div className="grid grid-cols-2 gap-2" data-testid="currency-tiles">
          {["EUR", "BGN"].map((c) => <Tile key={c} label={c === "EUR" ? "€ EUR" : "лв. BGN"} active={form.currency === c} onClick={() => set("currency", c)} testId={`currency-${c}`} />)}
        </div>
      )}
      <div className="grid grid-cols-2 gap-2">
        {["cash_receipt", "invoice"].map((d) => <Tile key={d} icon={d === "invoice" ? "📄" : "🧾"} label={t(`docType.${d}`)} active={form.document_type === d}
          onClick={() => set("document_type", d)} testId={`doctype-${d}`} />)}
      </div>
      <label className="block space-y-1 text-sm">🏬 {t("shop")}
        <input className={FIELD} value={form.supplier_name} maxLength={200} onChange={(e) => set("supplier_name", e.target.value)} data-testid="supplier" />
      </label>
      {!details ? (
        <button type="button" className="text-sm underline" onClick={() => setDetails(true)} data-testid="more">{t("more")}</button>
      ) : (
        <div className="grid grid-cols-2 gap-3">
          <label className="space-y-1 text-sm">{t("number")}
            <input className={FIELD} value={form.receipt_no} maxLength={200} onChange={(e) => set("receipt_no", e.target.value)} /></label>
          <label className="space-y-1 text-sm">{t("date")}
            <input type="date" className={FIELD} value={form.receipt_date} onChange={(e) => set("receipt_date", e.target.value)} /></label>
          <label className="col-span-2 space-y-1 text-sm">{t("note")}
            <input className={FIELD} value={form.note} maxLength={500} onChange={(e) => set("note", e.target.value)} /></label>
        </div>
      )}

      {screen?.type === "project" && (
        <ProjectPicker projects={projects} value={whole} onBack={close} onPick={(id) => { setForm((f) => setAllProjects(f, id)); close(); }} />
      )}
      {screen?.type === "line" && (current || screen.row) && (
        <LineEditor line={current || screen.row} role={role} mode={mode} currency={form.currency} onBack={close}
          onSave={(row) => { putLine(row); close(); }}
          onRemove={current ? () => { setForm((f) => ({ ...f, lines: f.lines.filter((l) => l.key !== current.key) })); close(); } : null} />
      )}
      {screen?.type === "split" && current && (
        <LineProjects line={current} projects={projects} onBack={close}
          onSave={(parts) => { putLine({ ...current, parts, other: [], suggested: null }); close(); }} />
      )}
    </div>
  );
}
