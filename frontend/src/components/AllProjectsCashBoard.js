/**
 * BOARD-01 — „Всички обекти: сверка с касата" (Р105, макет v3).
 * Reads GET /cash-board/all-projects (read-only; Owner/Admin/Accountant, SEC-02 R20-1).
 * The same three numbers per object and in total, against Каса + Банка of the payment
 * ledger; the difference opens to the ledger rows outside the objects.
 */
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import API from "@/lib/api";
import { Loader2, Scale } from "lucide-react";
import { eur, SourcesDialog } from "@/components/ObjectCashBoard";

function Amount({ v, fig, title, onOpen, className = "" }) {
  const can = fig && (fig.sources || []).length > 0;
  return (
    <button type="button" disabled={!can} onClick={() => can && onOpen(title, fig)}
      className={`font-mono tabular-nums ${v < 0 ? "text-red-400" : ""} ${can ? "hover:underline" : "cursor-default"} ${className}`}>
      {eur(v)}
    </button>
  );
}

export default function AllProjectsCashBoard() {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [open, setOpen] = useState(null);
  const onOpen = (title, fig) => setOpen({ title, fig });

  const load = useCallback(async () => {
    try {
      const res = await API.get("/cash-board/all-projects");
      setData(res.data);
    } catch (e) {
      setError(e?.response?.status === 403 ? "Нямате право да виждате сверката." : "Сверката не може да се зареди.");
    } finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  if (loading) return <div className="flex justify-center py-6"><Loader2 className="w-5 h-5 animate-spin" /></div>;
  if (error) return <p className="text-sm text-gray-400">{error}</p>;
  if (!data) return null;
  const br = data.difference_breakdown;

  return (
    <section className="bg-gray-800/50 border border-gray-700 rounded-lg p-4 flex flex-col gap-3" data-testid="all-projects-cash-board">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex items-center gap-2"><Scale className="w-5 h-5 text-yellow-500" /><h3 className="font-semibold text-white">Всички обекти: сверка с касата</h3></div>
        <span className="text-xs text-gray-400" data-testid="all-projects-money-basis">същите три числа, по обект и общо · в пари, с ДДС</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm tabular-nums">
          <thead><tr className="text-[11px] uppercase tracking-wide text-gray-500 border-b border-gray-700">
            <th className="text-left py-1.5 pr-2">Обект</th><th className="text-right px-2">1. Налични</th>
            <th className="text-right px-2">2. Предстои да се плати</th><th className="text-right px-2">3. Остава след всичко</th>
          </tr></thead>
          <tbody>
            {data.projects.map((r) => (
              <tr key={r.project_id} className="border-b border-gray-700/60 hover:bg-gray-700/30 cursor-pointer" onClick={() => navigate(`/projects/${r.project_id}`)}>
                <td className="text-left py-1.5 pr-2 text-gray-200"><span className="font-mono text-yellow-500/90 mr-2">{r.code}</span>{r.name}</td>
                <td className="text-right px-2"><Amount v={r.available} /></td>
                <td className="text-right px-2"><Amount v={r.due} /></td>
                <td className="text-right px-2"><Amount v={r.after_all} /></td>
              </tr>
            ))}
            <tr className="font-semibold text-white border-t border-gray-600">
              <td className="text-left py-2 pr-2">Общо по обекти</td>
              <td className="text-right px-2"><Amount v={data.totals.available} /></td>
              <td className="text-right px-2"><Amount v={data.totals.due} /></td>
              <td className="text-right px-2"><Amount v={data.totals.after_all} /></td>
            </tr>
            <tr className="text-gray-300">
              <td className="text-left py-1.5 pr-2">Каса + банка по регистъра на плащанията</td>
              <td className="text-right px-2"><Amount v={data.cash.amount} fig={data.cash} title="Каса + банка" onOpen={onOpen} /></td><td /><td />
            </tr>
            <tr className="text-amber-300">
              <td className="text-left py-1.5 pr-2">Разлика: пари извън обектите (общи разходи, аванси, заеми, начални салда)</td>
              <td className="text-right px-2"><Amount v={data.difference.amount} /></td><td /><td />
            </tr>
          </tbody>
        </table>
      </div>
      <div className="text-xs text-gray-400 grid gap-1 sm:grid-cols-2" data-testid="difference-breakdown">
        <div className="flex justify-between gap-2"><span>Начални салда на сметките</span><Amount v={br.opening_balances.amount} fig={br.opening_balances} title="Начални салда" onOpen={onOpen} /></div>
        <div className="flex justify-between gap-2"><span>Движения без обект</span><Amount v={br.outside_projects.amount} fig={br.outside_projects} title="Движения без обект" onOpen={onOpen} /></div>
        <div className="flex justify-between gap-2"><span>Заплати в регистъра спрямо платен труд по обекти</span><Amount v={br.salary_vs_paid_labor.amount} fig={br.salary_vs_paid_labor} title="Заплати в регистъра" onOpen={onOpen} /></div>
        <div className="flex justify-between gap-2"><span>Плащания към доставчици спрямо платени материали по обекти</span><Amount v={br.supplier_payments_vs_paid_materials.amount} fig={br.supplier_payments_vs_paid_materials} title="Плащания към доставчици" onOpen={onOpen} /></div>
        {Math.abs(br.unexplained.amount || 0) >= 0.01 && <div className="flex justify-between gap-2 text-red-400"><span>Необяснено</span><Amount v={br.unexplained.amount} /></div>}
      </div>
      <p className="text-xs text-gray-400">Разликата се отваря до движенията без обект, за да се види откъде идва. Обект на минус показва причината в своето табло (FLOW-008).</p>
      <SourcesDialog open={open} onClose={() => setOpen(null)} />
    </section>
  );
}
