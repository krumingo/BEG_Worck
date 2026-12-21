/**
 * FIX-WH-02 — Р126 / Р127 / Р128 / Р130: стоката на обекта и документите в офиса се
 * потвърждават взаимно. Приемането на обекта е само количество — НЕ е разход (Р128);
 * цената идва само от документ.
 *
 *  • Офис (Owner/Admin/Accountant): „дошло е количество, закачи цена от документ“
 *    („чака цена от документ“) — количество, материал, обект, без цена; въпрос
 *    „това ли е?“ при съвпадащ ред от фактура, и сигнали от техника „не са за този
 *    обект“. Решение: ред от фактура / изписване от склада (само сочи съществуващо,
 *    Р127) / „материал на възложителя“ (Р130: доставен от клиента, 0 €). „Друго
 *    обяснение“ отпада (Р130); старо такова решение се показва отново като отворено
 *    („нужно е ново решение“) и се решава с корекция (corrects_resolution_id + причина).
 *    Всяко решение носи Idempotency-Key и се записва в одита.
 *  • Техник на обекта: редове от фактури към обекта без приемане — „потвърждавам“
 *    или „не са за този обект“. Без суми (R20).
 */
import { useCallback, useEffect, useState } from "react";
import API from "@/lib/api";
import { toast } from "sonner";
import { useAuth } from "@/contexts/AuthContext";
import { SiteReceiptChecks } from "@/pages/portal/receipts";

const OFFICE_ROLES = ["Owner", "Admin", "Accountant"];
const TECH_ROLES = ["SiteManager", "Technician"];

function newKey() {
  if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  return `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function errorText(err) {
  const d = err?.response?.data?.detail;
  if (d && typeof d === "object") return d.message || d.error_code;
  return typeof d === "string" ? d : "Грешка — опитайте отново";
}

function money(v) {
  return v == null ? "—" : `${Number(v).toFixed(2)} €`;
}

function ResolveForm({ receipt, onDone }) {
  const [kind, setKind] = useState(receipt.candidates?.length ? "invoice_line" : "");
  const [lineId, setLineId] = useState(receipt.candidates?.[0]?.id || "");
  const [whMovement, setWhMovement] = useState("");
  const [note, setNote] = useState("");
  // Р130: a legacy „друго обяснение" is re-resolved through the correction path.
  const legacy = receipt.needs_re_resolution ? receipt.resolution : null;
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  // One key per decision: a retry of the same decision replays, never doubles.
  const [key] = useState(newKey);

  const submit = async () => {
    const body = { kind };
    if (kind === "invoice_line") body.invoice_line_id = lineId;
    if (kind === "warehouse_issue") body.warehouse_movement_id = whMovement;
    if (kind === "client_supplied" && note.trim()) body.note = note.trim();
    if (legacy) {
      if (!reason.trim()) {
        toast.error("Корекцията изисква причина");
        return;
      }
      body.corrects_resolution_id = legacy.id;
      body.reason = reason.trim();
    }
    setBusy(true);
    try {
      await API.post(`/material-matching/receipts/${receipt.movement_id}/resolve`, body,
        { headers: { "Idempotency-Key": key } });
      toast.success("Решението е записано");
      onDone();
    } catch (err) {
      toast.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 space-y-2" data-testid={`resolve-form-${receipt.movement_id}`}>
      <div className="flex flex-wrap gap-3 text-sm">
        <label><input type="radio" name={`k-${receipt.movement_id}`} checked={kind === "invoice_line"}
          onChange={() => setKind("invoice_line")} data-testid="kind-invoice_line" /> Ред от фактура</label>
        <label><input type="radio" name={`k-${receipt.movement_id}`} checked={kind === "warehouse_issue"}
          onChange={() => setKind("warehouse_issue")} data-testid="kind-warehouse_issue" /> Изписване от склада</label>
        <label><input type="radio" name={`k-${receipt.movement_id}`} checked={kind === "client_supplied"}
          onChange={() => setKind("client_supplied")} data-testid="kind-client_supplied" /> Материал на възложителя</label>
      </div>
      {legacy && (
        <div className="space-y-1" data-testid="re-resolve">
          <p className="text-xs text-muted-foreground">Старо решение „друго обяснение“{legacy.explanation ? `: „${legacy.explanation}“` : ""} — отпада (Р130). Записът остава в историята.</p>
          <input className="w-full border rounded px-2 py-1 bg-background" placeholder="Причина за корекцията (задължителна)"
            value={reason} onChange={(e) => setReason(e.target.value)} data-testid="reason-input" />
        </div>
      )}
      {kind === "invoice_line" && (
        receipt.candidates?.length ? (
          <select className="w-full border rounded px-2 py-1 bg-background" value={lineId}
            onChange={(e) => setLineId(e.target.value)} data-testid="line-select">
            {receipt.candidates.map((c) => (
              <option key={c.id} value={c.id}>{c.description} — {c.qty} {c.unit} ({money(c.line_total_ex_vat)})</option>
            ))}
          </select>
        ) : (
          <input className="w-full border rounded px-2 py-1 bg-background" placeholder="Номер на реда от фактурата"
            value={lineId} onChange={(e) => setLineId(e.target.value)} data-testid="line-input" />
        )
      )}
      {kind === "warehouse_issue" && (
        <input className="w-full border rounded px-2 py-1 bg-background"
          placeholder="Номер на приемането на обекта на изписването от склада (първо запиши изписването)"
          value={whMovement} onChange={(e) => setWhMovement(e.target.value)} data-testid="wh-input" />
      )}
      {kind === "client_supplied" && (
        <>
          <p className="text-sm" data-testid="client-supplied-note">Клиентът сам е доставил материала — не е наш, разходът е 0 €.</p>
          <input className="w-full border rounded px-2 py-1 bg-background" placeholder="Бележка (по желание)"
            value={note} onChange={(e) => setNote(e.target.value)} data-testid="note-input" />
        </>
      )}
      <button type="button" className="px-3 py-1.5 rounded bg-primary text-primary-foreground text-sm disabled:opacity-50"
        disabled={busy || !kind} onClick={submit} data-testid="resolve-submit">Запиши решението</button>
    </div>
  );
}

function OfficeInbox() {
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);
  const load = useCallback(async () => {
    try {
      const res = await API.get("/material-matching/office-inbox");
      setData(res.data);
    } catch (err) {
      toast.error(errorText(err));
      setData({ receipts: [], wrong_project_flags: [] });
    }
  }, []);
  useEffect(() => { load(); }, [load]);
  if (!data) return <p className="text-sm text-muted-foreground">Зареждане…</p>;
  return (
    <section className="space-y-3" data-testid="office-inbox">
      <h2 className="text-lg font-semibold">Дошло е количество — закачи цена от документ</h2>
      {data.receipts.length === 0 && <p className="text-sm text-muted-foreground" data-testid="inbox-empty">Няма чакащи приемания.</p>}
      {data.receipts.map((r) => (
        <div key={r.movement_id} className="p-3 rounded-lg border bg-card" data-testid={`receipt-${r.movement_id}`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="font-medium">{r.material_name} — {r.qty} {r.unit}</p>
              <p className="text-xs text-muted-foreground">Обект {r.project_id} · приемане {r.movement_id}</p>
            </div>
            <span className="text-xs px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-600" data-testid="status-label">{r.status_label}</span>
          </div>
          <p className="text-sm mt-1" data-testid="no-cost-note">Не е разход, докато не се закачи цена от документ.</p>
          {r.candidates?.length > 0 && (
            <p className="text-sm mt-1" data-testid="candidate-question">Това ли е: {r.candidates.map((c) => `„${c.description}“ ${c.qty} ${c.unit}`).join(", ")}?</p>
          )}
          {open === r.movement_id
            ? <ResolveForm receipt={r} onDone={() => { setOpen(null); load(); }} />
            : <button type="button" className="mt-2 text-sm underline" onClick={() => setOpen(r.movement_id)} data-testid="open-resolve">Реши</button>}
        </div>
      ))}
      {data.wrong_project_flags.length > 0 && (
        <>
          <h2 className="text-lg font-semibold pt-2">Техникът: не са за този обект</h2>
          {data.wrong_project_flags.map((f) => (
            <div key={`${f.invoice_line_id}:${f.project_id}`} className="p-3 rounded-lg border border-destructive/40 bg-destructive/5" data-testid={`flag-${f.invoice_line_id}`}>
              <p className="font-medium">{f.description} — {f.allocated_qty} {f.unit}</p>
              <p className="text-xs text-muted-foreground">Обект {f.project_id} · фактура {f.invoice_id}</p>
              {f.check?.note && <p className="text-sm mt-1">„{f.check.note}“</p>}
              <p className="text-xs mt-1">Поправете разпределението на реда (корекция) — сигналът изчезва, когато редът вече не е към този обект.</p>
            </div>
          ))}
        </>
      )}
    </section>
  );
}

function TechnicianChecks() {
  const [data, setData] = useState(null);
  const [notes, setNotes] = useState({});
  const [keys] = useState(() => ({}));
  const load = useCallback(async () => {
    try {
      const res = await API.get("/material-matching/my-checks");
      setData(res.data);
    } catch (err) {
      toast.error(errorText(err));
      setData({ tasks: [] });
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const decide = async (task, decision) => {
    const id = `${task.invoice_line_id}:${task.project_id}:${decision}`;
    keys[id] = keys[id] || newKey();
    const note = notes[`${task.invoice_line_id}:${task.project_id}`] || "";
    if (decision === "not_for_this_project" && !note.trim()) {
      toast.error("Напишете защо не са за този обект");
      return;
    }
    try {
      await API.post(`/material-matching/invoice-lines/${task.invoice_line_id}/check`,
        { project_id: task.project_id, decision, note: note || undefined },
        { headers: { "Idempotency-Key": keys[id] } });
      toast.success(decision === "confirmed" ? "Потвърдено" : "Сигналът е изпратен до офиса");
      load();
    } catch (err) {
      toast.error(errorText(err));
    }
  };

  if (!data) return <p className="text-sm text-muted-foreground">Зареждане…</p>;
  return (
    <section className="space-y-3" data-testid="technician-checks">
      <h2 className="text-lg font-semibold">Провери материали по фактура</h2>
      {data.tasks.length === 0 && <p className="text-sm text-muted-foreground" data-testid="checks-empty">Няма редове за проверка.</p>}
      {data.tasks.map((t) => {
        const k = `${t.invoice_line_id}:${t.project_id}`;
        return (
          <div key={k} className="p-3 rounded-lg border bg-card" data-testid={`task-${t.invoice_line_id}`}>
            <p className="font-medium">{t.description} — {t.allocated_qty} {t.unit}</p>
            <p className="text-xs text-muted-foreground">Обект {t.project?.code || t.project_id} · фактурирано от офиса, без приемане на обекта</p>
            <textarea className="w-full border rounded px-2 py-1 mt-2 bg-background" rows={1}
              placeholder="Бележка (задължителна при „не са за този обект“)" value={notes[k] || ""}
              onChange={(e) => setNotes({ ...notes, [k]: e.target.value })} data-testid="check-note" />
            <div className="flex gap-2 mt-2">
              <button type="button" className="px-3 py-1.5 rounded bg-primary text-primary-foreground text-sm"
                onClick={() => decide(t, "confirmed")} data-testid="check-confirm">Да, за този обект са</button>
              <button type="button" className="px-3 py-1.5 rounded border border-destructive text-destructive text-sm"
                onClick={() => decide(t, "not_for_this_project")} data-testid="check-reject">Не са за този обект</button>
            </div>
          </div>
        );
      })}
    </section>
  );
}

export default function MaterialMatchingPage() {
  const { user } = useAuth();
  const role = user?.role;
  return (
    <div className="p-4 md:p-6 max-w-3xl mx-auto space-y-8" data-testid="material-matching-page">
      <h1 className="text-xl font-bold">Стока на обекта ↔ фактура</h1>
      {OFFICE_ROLES.includes(role) && <OfficeInbox />}
      {/* RC90 WP-08: the receipts sent from the phone are checked line by line on the same screen */}
      {OFFICE_ROLES.includes(role) && <a className="inline-block text-sm underline" href="/finance/receipts" data-testid="to-receipts-inbox">🧾 Бонове от хората</a>}
      {TECH_ROLES.includes(role) && <SiteReceiptChecks hideEmpty />}
      {TECH_ROLES.includes(role) && <TechnicianChecks />}
      {!OFFICE_ROLES.includes(role) && !TECH_ROLES.includes(role) && (
        <p className="text-sm text-muted-foreground">Няма задачи за вашата роля.</p>
      )}
    </div>
  );
}
