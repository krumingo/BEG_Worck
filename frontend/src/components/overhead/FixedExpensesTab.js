/**
 * Р169 / Етап А №8 (FLOW-024) — „Постоянни месечни разходи“.
 *
 * The monthly fixed expenses (office rent, accounting, phones …) had an API
 * (`GET/PUT /fixed-expenses`, one document per month) but no screen, so the
 * company overhead of the month was 0 everywhere it is read (the realtime
 * overhead and the cash-flow forecast). This tab enters them: month, rows of
 * category + amount, total. The server keeps one document per month and
 * recomputes the total; the screen sends the whole month on save.
 *
 * Read and write are the finance roles (Owner / Admin / Accountant — R20-1);
 * the page shows the tab only to them, and a server refusal is shown as is.
 */
import { useCallback, useEffect, useState } from "react";
import API from "@/lib/api";
import { formatCurrency } from "@/lib/i18nUtils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Loader2, Plus, Trash2, Save, Copy } from "lucide-react";

export const currentMonth = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
};

export const previousMonth = (month) => {
  const [y, m] = month.split("-").map(Number);
  return m === 1 ? `${y - 1}-12` : `${y}-${String(m - 1).padStart(2, "0")}`;
};

const MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;

const errorText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (err?.response?.status === 403) return "Нямате права за постоянните разходи.";
  return (detail && (detail.message || (typeof detail === "string" ? detail : null))) || fallback;
};

let rowSeq = 0;
const newRow = (name = "", amount = "") => ({ key: `r${++rowSeq}`, name, amount: String(amount) });

const toRows = (doc) => (doc?.categories || []).map((c) => newRow(c?.name || c?.category || "", c?.amount ?? ""));

/** The rows as the server wants them, or an error text. Empty rows are dropped. */
export const validateRows = (rows) => {
  const out = [];
  for (const r of rows) {
    const name = (r.name || "").trim();
    const raw = String(r.amount ?? "").trim().replace(",", ".");
    if (!name && !raw) continue;
    if (!name) return { error: "Всеки ред трябва да има категория." };
    const amount = Number(raw);
    if (raw === "" || !Number.isFinite(amount) || amount < 0) {
      return { error: `Невалидна сума за „${name}“.` };
    }
    out.push({ name, amount: Math.round(amount * 100) / 100 });
  }
  return { categories: out };
};

export default function FixedExpensesTab({ canEdit = false, categoryNames = [] }) {
  const [month, setMonth] = useState(currentMonth);
  const [rows, setRows] = useState([]);
  const [savedTotal, setSavedTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async (m) => {
    if (!MONTH_RE.test(m)) return;
    setLoading(true); setError(""); setNotice("");
    try {
      const res = await API.get("/fixed-expenses", { params: { month: m } });
      setRows(toRows(res.data));
      setSavedTotal(Number(res.data?.total) || 0);
    } catch (err) {
      setRows([]); setSavedTotal(0);
      setError(errorText(err, "Грешка при зареждане"));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { load(month); }, [month, load]);

  const copyPrevious = async () => {
    setError(""); setNotice("");
    try {
      const res = await API.get("/fixed-expenses", { params: { month: previousMonth(month) } });
      const prev = toRows(res.data);
      if (!prev.length) { setNotice("Предходният месец няма въведени разходи."); return; }
      setRows(prev);
      setNotice("Копирано от предходния месец — прегледайте и запишете.");
    } catch (err) { setError(errorText(err, "Грешка при зареждане")); }
  };

  const save = async () => {
    const { categories, error: invalid } = validateRows(rows);
    if (invalid) { setError(invalid); return; }
    setSaving(true); setError(""); setNotice("");
    try {
      const res = await API.put("/fixed-expenses", { month, categories });
      setRows(toRows(res.data));
      setSavedTotal(Number(res.data?.total) || 0);
      setNotice("Записано.");
    } catch (err) { setError(errorText(err, "Грешка при запис")); }
    finally { setSaving(false); }
  };

  const setRow = (key, field, value) => setRows((rs) => rs.map((r) => (r.key === key ? { ...r, [field]: value } : r)));
  const draft = validateRows(rows);
  const draftTotal = (draft.categories || []).reduce((s, c) => s + c.amount, 0);

  return (
    <div className="space-y-4" data-testid="fixed-expenses-tab">
      <div className="flex flex-wrap items-end gap-3">
        <div>
          <Label className="text-sm">Месец</Label>
          <Input type="month" value={month} onChange={(e) => setMonth(e.target.value)}
                 className="w-[170px] bg-background" data-testid="fixed-expenses-month" />
        </div>
        {canEdit && (
          <Button variant="outline" size="sm" onClick={copyPrevious} disabled={loading}
                  data-testid="fixed-expenses-copy-prev">
            <Copy className="w-4 h-4 mr-1" /> Копирай от предходния месец
          </Button>
        )}
        <p className="text-sm text-muted-foreground ml-auto">
          Влиза в режийните на фирмата за месеца и в прогнозата за паричния поток.
        </p>
      </div>

      {error && <p className="text-sm text-red-400" data-testid="fixed-expenses-error">{error}</p>}
      {notice && <p className="text-sm text-emerald-400" data-testid="fixed-expenses-notice">{notice}</p>}

      <div className="rounded-xl border border-border bg-card overflow-hidden">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Категория</TableHead>
              <TableHead className="w-[180px] text-right">Сума (EUR)</TableHead>
              {canEdit && <TableHead className="w-[60px]" />}
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading ? (
              <TableRow><TableCell colSpan={3} className="text-center py-6">
                <Loader2 className="w-5 h-5 animate-spin inline" />
              </TableCell></TableRow>
            ) : rows.length === 0 ? (
              <TableRow><TableCell colSpan={3} className="text-center text-muted-foreground py-6"
                                   data-testid="fixed-expenses-empty">
                Няма въведени постоянни разходи за този месец.
              </TableCell></TableRow>
            ) : rows.map((r) => (
              <TableRow key={r.key} data-testid="fixed-expenses-row">
                <TableCell>
                  <Input value={r.name} disabled={!canEdit} list="fixed-expense-categories"
                         onChange={(e) => setRow(r.key, "name", e.target.value)}
                         placeholder="напр. Наем офис" className="bg-background"
                         data-testid="fixed-expenses-name" />
                </TableCell>
                <TableCell>
                  <Input value={r.amount} disabled={!canEdit} inputMode="decimal"
                         onChange={(e) => setRow(r.key, "amount", e.target.value)}
                         className="bg-background text-right" data-testid="fixed-expenses-amount" />
                </TableCell>
                {canEdit && (
                  <TableCell>
                    <Button variant="ghost" size="sm" aria-label="Премахни ред"
                            onClick={() => setRows((rs) => rs.filter((x) => x.key !== r.key))}
                            data-testid="fixed-expenses-remove">
                      <Trash2 className="w-4 h-4 text-red-400" />
                    </Button>
                  </TableCell>
                )}
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <datalist id="fixed-expense-categories">
          {categoryNames.map((n) => <option key={n} value={n} />)}
        </datalist>
      </div>

      <div className="flex flex-wrap items-center gap-3">
        {canEdit && (
          <Button variant="outline" size="sm" onClick={() => setRows((rs) => [...rs, newRow()])}
                  disabled={loading} data-testid="fixed-expenses-add">
            <Plus className="w-4 h-4 mr-1" /> Ред
          </Button>
        )}
        <p className="text-sm" data-testid="fixed-expenses-total">
          Общо за месеца: <strong>{formatCurrency(draft.error ? savedTotal : draftTotal)}</strong>
          <span className="text-muted-foreground"> · записано {formatCurrency(savedTotal)}</span>
        </p>
        {canEdit && (
          <Button size="sm" onClick={save} disabled={saving || loading} className="ml-auto"
                  data-testid="fixed-expenses-save">
            {saving ? <Loader2 className="w-4 h-4 mr-1 animate-spin" /> : <Save className="w-4 h-4 mr-1" />}
            Запиши месеца
          </Button>
        )}
      </div>
    </div>
  );
}
