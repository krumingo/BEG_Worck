/**
 * BOARD-01 — таблото на обекта (Р102, Р103, Р105, Р106 — одобрен макет v3).
 * Reads GET /projects/{id}/cash-board (read-only; Owner/Admin/Accountant, SEC-02 R20-2).
 *
 * Every number is the backend's: this component only lays them out. A number can be
 * clicked to see the official records it is summed from (FLOW-008 drill-down).
 * Colors (Р102): графит = платено, синьо = одобрено/доставено, неплатено,
 * зелено = отчетено, неодобрено (прогноза), сиво = остава / предстои.
 */
import { useCallback, useEffect, useState } from "react";
import API from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Loader2, Wallet } from "lucide-react";

export function eur(n) {
  if (n === null || n === undefined) return "няма данни";
  return `${Number(n).toLocaleString("bg-BG", { maximumFractionDigits: 0 })} €`;
}

const TONE = {
  paid: { tile: "bg-slate-500/15 border-slate-400/30", text: "text-slate-200", bar: "bg-slate-400" },
  appr: { tile: "bg-blue-500/15 border-blue-500/30", text: "text-blue-300", bar: "bg-blue-500" },
  fore: { tile: "bg-emerald-500/15 border-emerald-500/30", text: "text-emerald-300", bar: "bg-emerald-500" },
  rest: { tile: "bg-gray-700/40 border-gray-600/50", text: "text-gray-200", bar: "bg-gray-700" },
};

function Legend() {
  const item = (tone, label) => (
    <span className="inline-flex items-center gap-1.5">
      <span className={`inline-block w-2.5 h-2.5 rounded-sm ${TONE[tone].bar}`} />{label}
    </span>
  );
  return (
    <div className="flex flex-wrap gap-3 text-xs text-gray-400" data-testid="board-legend">
      {item("paid", "платено")}{item("appr", "одобрено, неплатено")}
      {item("fore", "отчетено, прогноза")}{item("rest", "остава / предстои")}
    </div>
  );
}

function sourceLabel(s) {
  if (s.type === "finance_payment") return [s.date, s.invoice_no || s.category || "", s.counterparty, s.note].filter(Boolean).join(" · ");
  if (s.type === "labor_line") return [s.date, s.worker_name, s.activity, `${s.hours} ч`].filter(Boolean).join(" · ");
  if (s.type === "material_line") return [s.material_name, s.invoice_no ? `ф-ра ${s.invoice_no}` : "без фактура"].join(" · ");
  if (s.type === "invoice") return [s.number, s.status, s.issue_date].filter(Boolean).join(" · ");
  if (s.type === "offer") return `Оферта ${s.number || ""}`;
  if (s.type === "contract_tranche") return `${s.worker_name || ""} · транш ${Number(s.tranche_index) + 1}`;
  if (s.type === "activity_budget") return "Бюджет по СМР";
  if (s.type === "financial_account") return s.name || s.id;
  return s.type;
}

function Num({ fig, title, onOpen, className = "" }) {
  const v = fig?.amount;
  const can = (fig?.sources || []).length > 0;
  return (
    <button type="button" disabled={!can} onClick={() => can && onOpen(title, fig)}
      className={`font-mono tabular-nums text-right ${can ? "hover:underline cursor-pointer" : "cursor-default"} ${v === null || v === undefined ? "text-gray-500 italic" : ""} ${className}`}>
      {eur(v)}
    </button>
  );
}

function Tile({ tone, fig, label, sub, onOpen }) {
  return (
    <div className={`rounded-lg border px-3 py-2.5 ${TONE[tone].tile}`}>
      <Num fig={fig} title={label} onOpen={onOpen} className={`block text-left text-xl font-bold ${TONE[tone].text}`} />
      <div className="text-xs text-gray-400 mt-0.5">{label}{sub ? <span className="block">{sub}</span> : null}</div>
    </div>
  );
}

/* BOARD-01c (Р114): one figure, two numbers side by side — с ДДС and без ДДС. */
function TwoTile({ tone, fig, label, onOpen, testid, className = "" }) {
  const unknown = (fig?.vat_unknown || []).length > 0;
  const part = (amount, basis) => (
    <div className="min-w-0">
      <Num fig={{ ...fig, amount }} title={`${label} (${basis})`} onOpen={onOpen} className={`block text-left text-lg font-bold ${TONE[tone].text}`} />
      <div className="text-[11px] text-gray-400">{basis}</div>
    </div>
  );
  return (
    <div className={`rounded-lg border px-3 py-2.5 ${TONE[tone].tile} ${className}`} data-testid={testid}>
      <div className="grid grid-cols-2 gap-2">
        {part(fig?.with_vat, "с ДДС")}
        {part(fig?.without_vat, "без ДДС")}
      </div>
      <div className="text-xs text-gray-400 mt-0.5">{label}
        {unknown ? <span className="block text-amber-300">в договора няма данни за ДДС</span> : null}</div>
    </div>
  );
}

function Line({ sign, fig, label, strong, onOpen }) {
  return (
    <div className={`grid grid-cols-[1fr_auto] gap-x-4 py-1 ${strong ? "border-t border-gray-600 mt-1 pt-2 text-base font-semibold text-white" : "text-sm text-gray-300"}`}>
      <span>{label}</span>
      <span className="text-right whitespace-nowrap">{sign ? <span className="text-gray-500 mr-1">{sign}</span> : null}<Num fig={fig} title={label} onOpen={onOpen} /></span>
    </div>
  );
}

function Bar({ parts, total }) {
  const t = total || parts.reduce((a, p) => a + Math.max(p.v || 0, 0), 0) || 1;
  return (
    <div className="flex h-3 rounded-md overflow-hidden bg-gray-700 w-full" aria-hidden>
      {parts.map((p, i) => <span key={i} className={TONE[p.tone].bar} style={{ width: `${Math.max(p.v || 0, 0) / t * 100}%` }} />)}
    </div>
  );
}

function Box({ title, right, children, testid }) {
  return (
    <section className="bg-gray-800/50 border border-gray-700 rounded-lg p-4 flex flex-col gap-3 min-w-0" data-testid={testid}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="font-semibold text-white">{title}</h3>
        {right ? <span className="text-xs text-gray-400">{right}</span> : null}
      </div>
      {children}
    </section>
  );
}

export function SourcesDialog({ open, onClose }) {
  if (!open) return null;
  const { title, fig } = open;
  const rows = fig?.sources || [];
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-2xl max-h-[80vh] overflow-y-auto">
        <DialogHeader><DialogTitle>{title}: {eur(fig?.amount)}</DialogTitle></DialogHeader>
        <p className="text-xs text-gray-400">Официалните записи, от които е сумата ({rows.length}).</p>
        <div className="divide-y divide-gray-700" data-testid="board-sources">
          {rows.map((s, i) => (
            <div key={`${s.id}-${i}`} className="flex items-start justify-between gap-3 py-1.5 text-sm">
              <div className="min-w-0">
                <div className="text-gray-200 truncate">{sourceLabel(s)}</div>
                <div className="text-[11px] text-gray-500 font-mono truncate">{s.type} · {s.id}</div>
              </div>
              <div className="font-mono tabular-nums whitespace-nowrap">{eur(s.amount ?? s.total)}</div>
            </div>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}

export default function ObjectCashBoard({ projectId }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(null);

  const load = useCallback(async () => {
    try {
      const res = await API.get(`/projects/${projectId}/cash-board`);
      setData(res.data);
    } catch (e) {
      setError(e?.response?.status === 403 ? "Нямате право да виждате парите на обекта." : "Таблото не може да се зареди.");
    } finally { setLoading(false); }
  }, [projectId]);
  useEffect(() => { load(); }, [load]);

  if (loading) return <div className="flex justify-center py-6"><Loader2 className="w-5 h-5 animate-spin" /></div>;
  if (error) return <p className="text-sm text-gray-400">{error}</p>;
  if (!data) return null;

  const f = data.flows;
  const inv = data.client_invoices;
  const lab = data.labor;
  const mat = data.materials;
  const onOpen = (title, fig) => setOpen({ title, fig });
  const a = (fig) => fig?.amount || 0;

  return (
    <div className="flex flex-col gap-4" data-testid="object-cash-board">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2"><Wallet className="w-5 h-5 text-yellow-500" /><h2 className="text-lg font-semibold text-white">Табло на обекта</h2></div>
        <Legend />
      </div>

      {/* ── Парични потоци (Р106) ─────────────────────────────── */}
      <Box title="Парични потоци" right="обобщено табло" testid="board-flows">
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
          <Tile tone="rest" fig={f.contract} label="Договор, без ДДС"
            sub={f.contract?.amount !== null && f.contract?.amount !== undefined ? `с ДДС ${eur(f.contract.amount_with_vat)}` : null}
            onOpen={onOpen} />
          <Tile tone="paid" fig={f.received} label="Платено от клиента (аванс / по фактура)"
            sub={a(f.received.advance) || a(f.received.without_document)
              ? `аванс ${eur(a(f.received.advance))} · без документ ${eur(a(f.received.without_document))}` : null}
            onOpen={onOpen} />
          <TwoTile tone="rest" fig={f.contract_remaining} label="Остава по договор" onOpen={onOpen} testid="board-contract-remaining" />
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="rounded-lg border border-gray-700 p-3" data-testid="board-available">
            <p className="text-[11px] uppercase tracking-wide text-gray-500 mb-1">в пари, с ДДС (сверка с касата)</p>
            <Line fig={f.received} label="Получено" onOpen={onOpen} />
            <Line sign="−" fig={f.paid_labor} label="Платен труд" onOpen={onOpen} />
            <Line sign="−" fig={f.paid_materials} label="Платени материали" onOpen={onOpen} />
            {a(f.paid_other) !== 0 && <Line sign="−" fig={f.paid_other} label="Платени други (по обекта)" onOpen={onOpen} />}
            <Line sign="=" fig={f.available} label="Налични" strong onOpen={onOpen} />
          </div>
          <div className="rounded-lg border border-gray-700 p-3" data-testid="board-after-all">
            <p className="text-[11px] uppercase tracking-wide text-gray-500 mb-1">в пари, с ДДС</p>
            <Line fig={f.available} label="Налични" onOpen={onOpen} />
            <Line sign="−" fig={f.due_labor} label="Има да се плаща: труд, изработен, неплатен" onOpen={onOpen} />
            <Line sign="−" fig={f.due_materials} label="Има да се плаща: материали, доставени, неплатени" onOpen={onOpen} />
            {a(f.due_other) !== 0 && <Line sign="−" fig={f.due_other} label="Има да се плаща: други (траншове)" onOpen={onOpen} />}
            <Line sign="=" fig={f.after_all} label="Остава след плащане на всичко" strong onOpen={onOpen} />
          </div>
        </div>
        <div className="text-sm text-gray-400 space-y-1">
          <div className="flex justify-between gap-3"><span>Следват, още не са дължими: поръчани, недоставени материали</span><Num fig={f.upcoming_materials_ordered} title="Поръчани, недоставени" onOpen={onOpen} /></div>
          <div className="flex justify-between gap-3"><span className="text-emerald-300">Следват: отчетен труд, чака одобрение (прогноза)</span><Num fig={f.upcoming_labor_reported} title="Отчетен труд (прогноза)" onOpen={onOpen} className="text-emerald-300" /></div>
          <div className="flex justify-between gap-3"><span>Прогноза до завършване (договор − целият бюджет за труд и материали)</span><Num fig={f.forecast_to_completion} title="Прогноза до завършване" onOpen={onOpen} /></div>
        </div>
      </Box>

      {/* ── Фактури към клиента (Р103) ──────────────────────────── */}
      <Box title="Разбивка: фактури към клиента" right={`издадено ${eur(inv.issued_total)} от ${eur(f.contract.amount)}`} testid="board-invoices">
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5">
          <Tile tone="paid" fig={inv.paid_full} label="издадени и платени изцяло" onOpen={onOpen} />
          <Tile tone="appr" fig={inv.partially_paid} label={`частично платени: платено / фактура ${eur(inv.partially_paid.invoiced)}`} onOpen={onOpen} />
          <Tile tone="appr" fig={inv.waiting} label="издадени, чакат плащане" onOpen={onOpen} />
          <TwoTile tone="fore" fig={inv.to_issue} label="прогнозни приходи: фактури за издаване" onOpen={onOpen} testid="board-to-issue" className="col-span-2 lg:col-span-1" />
        </div>
        {a(inv.credit_notes) !== 0 && <p className="text-xs text-gray-400">Кредитни известия: <Num fig={inv.credit_notes} title="Кредитни известия" onOpen={onOpen} /></p>}
      </Box>

      {/* ── Труд (Р102) ─────────────────────────────────────────── */}
      <Box title="Труд: обобщено и разбивка по СМР" right={`бюджет ${eur(lab.budget.amount)}`} testid="board-labor">
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5">
          <Tile tone="paid" fig={lab.paid} label="платено" onOpen={onOpen} />
          <Tile tone="appr" fig={lab.approved_unpaid} label="заработено, одобрено, неплатено"
            sub={lab.approved_unpaid.in_pay_run ? `от тях във ведомост ${eur(lab.approved_unpaid.in_pay_run)}` : null} onOpen={onOpen} />
          <Tile tone="fore" fig={lab.reported} label="отчетено, чака одобрение (прогноза)" onOpen={onOpen} />
          <Tile tone="rest" fig={lab.remaining} label="остава по бюджета" onOpen={onOpen} />
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm tabular-nums">
            <thead><tr className="text-[11px] uppercase tracking-wide text-gray-500 border-b border-gray-700">
              <th className="text-left py-1.5 pr-2">СМР</th><th className="text-right px-2">Бюджет</th><th className="text-right px-2">Платено</th>
              <th className="text-right px-2">Одобрено</th><th className="text-right px-2">Отчетено</th><th className="text-right px-2">Остава</th><th className="text-left pl-2 min-w-[140px]">Разход</th>
            </tr></thead>
            <tbody>
              {lab.by_smr.map((r) => (
                <tr key={r.activity_key} className="border-b border-gray-700/60">
                  <td className="text-left py-1.5 pr-2 text-gray-200 whitespace-nowrap">{r.activity || "—"}</td>
                  <td className="text-right px-2 font-mono">{eur(r.budget)}</td>
                  <td className="text-right px-2"><Num fig={{ amount: r.paid, sources: r.lines.paid }} title={`${r.activity}: платено`} onOpen={onOpen} className={TONE.paid.text} /></td>
                  <td className="text-right px-2"><Num fig={{ amount: r.approved_unpaid, sources: r.lines.approved_unpaid }} title={`${r.activity}: одобрено, неплатено`} onOpen={onOpen} className={TONE.appr.text} /></td>
                  <td className="text-right px-2"><Num fig={{ amount: r.reported, sources: r.lines.reported }} title={`${r.activity}: отчетено`} onOpen={onOpen} className={TONE.fore.text} /></td>
                  <td className="text-right px-2 font-mono">{eur(r.remaining)}</td>
                  <td className="pl-2"><Bar total={r.budget || 0} parts={[{ tone: "paid", v: r.paid }, { tone: "appr", v: r.approved_unpaid }, { tone: "fore", v: r.reported }]} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-xs text-gray-400">Числото се отваря до отчетите на хората по дни. Зеленото е отчетено, но още не е одобрено.
          {lab.clock_legacy?.sessions > 0 && <> Стари записи от часовника ({lab.clock_legacy.sessions}, {eur(lab.clock_legacy.cost)}) са показани отделно и не са в таблото.</>}</p>
      </Box>

      {/* ── Материали (Р103, CLAUDE §7, Р99) ────────────────────── */}
      <Box title="Материали: обобщено и разбивка" right={`разход, без ДДС · бюджет ${eur(mat.budget.amount)}`} testid="board-materials">
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5">
          <Tile tone="fore" fig={mat.ordered_not_delivered} label="за доставка, неплатени (поръчани)" onOpen={onOpen} />
          <Tile tone="appr" fig={mat.delivered_unpaid} label="доставени, неплатени" onOpen={onOpen} />
          <Tile tone="paid" fig={mat.delivered_paid} label="доставени и платени" onOpen={onOpen} />
          <Tile tone="rest" fig={mat.remaining} label="остава по бюджета" onOpen={onOpen} />
        </div>
        {a(mat.delivered_untraced) !== 0 && (
          <p className="text-xs text-amber-300">Доставени без връзка с фактура (от склада / стари записи): <Num fig={mat.delivered_untraced} title="Доставени без връзка с фактура" onOpen={onOpen} /> — не са нито платени, нито неплатени в таблото.</p>
        )}
        {mat.lines.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm tabular-nums">
              <thead><tr className="text-[11px] uppercase tracking-wide text-gray-500 border-b border-gray-700">
                <th className="text-left py-1.5 pr-2">Материал</th><th className="text-left px-2">Фактура</th><th className="text-right px-2">Доставено</th><th className="text-right px-2">Платено</th><th className="text-right px-2">Неплатено</th>
              </tr></thead>
              <tbody>
                {mat.lines.map((l, i) => (
                  <tr key={`${l.id}-${i}`} className="border-b border-gray-700/60">
                    <td className="text-left py-1.5 pr-2 text-gray-200">{l.material_name || "—"}</td>
                    <td className="text-left px-2 text-gray-400 whitespace-nowrap">{l.invoice_no || (l.invoice_id ? l.invoice_id : "без фактура")}</td>
                    <td className="text-right px-2 font-mono">{eur(l.value)}</td>
                    <td className={`text-right px-2 font-mono ${TONE.paid.text}`}>{eur(l.paid)}</td>
                    <td className={`text-right px-2 font-mono ${TONE.appr.text}`}>{eur(l.unpaid)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="text-xs text-gray-400">Материалът се брои веднъж: доставката и фактурата са един разход (CLAUDE.md §7). Чернова или анулирана фактура не е разход (Р99). Тук сумите са без ДДС (разход); в „Налични“ и „Има да се плаща“ същите материали са в пари, с ДДС.</p>
      </Box>

      <SourcesDialog open={open} onClose={() => setOpen(null)} />
    </div>
  );
}
