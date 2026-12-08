/**
 * Р171 (Krum, 07.12.2026; FLOW-048 §5) — the „Умения“ tab of the employee card.
 *
 * Rows = the CONFIRMED skills (level 0–100 %, set by Owner/Admin) plus the types the
 * system SUGGESTS from the approved reports but nobody has confirmed yet („Приеми“).
 * The suggestion is only a hint: the confirmed level is what counts, and the server never
 * changes it by itself. Every change needs a reason and lands in „История“.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import API from "@/lib/api";
import { apiErrorText, createKeyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Slider } from "@/components/ui/slider";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { History, Info, Loader2, Pencil, Plus, Settings2, Trash2 } from "lucide-react";
import { toast } from "sonner";

const fmtDate = (iso) => (iso ? new Date(iso).toLocaleDateString("bg-BG") : "—");
const fmtDateTime = (iso) => (iso ? new Date(iso).toLocaleString("bg-BG") : "—");
const fmtHours = (h) => (h ? `${Math.round(h * 10) / 10}` : "—");
const ACTION_LABELS = { create: "добавено", update: "променено", remove: "премахнато", reactivate: "върнато" };

function LevelBar({ value }) {
  return (
    <div className="flex items-center gap-2 min-w-[110px]">
      <div className="h-1.5 w-16 rounded-full bg-primary/15 overflow-hidden">
        <div className="h-full bg-primary" style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
      </div>
      <span className="font-semibold tabular-nums">{value}%</span>
    </div>
  );
}

/** Build the table rows: confirmed skills first (catalog order), then unconfirmed suggestions. */
export function buildSkillRows(skills, suggestions) {
  const sugg = new Map((suggestions || []).map((s) => [s.work_type_id, s]));
  const rows = (skills || []).map((s) => ({
    key: s.work_type_id,
    work_type_id: s.work_type_id,
    name: s.work_type_name || "—",
    level: s.level,
    note: s.note || "",
    confirmed: true,
    typeActive: s.work_type_active !== false,
    suggestion: sugg.get(s.work_type_id) || null,
  }));
  const confirmed = new Set(rows.map((r) => r.work_type_id));
  (suggestions || []).forEach((s) => {
    if (!confirmed.has(s.work_type_id)) {
      rows.push({
        key: s.work_type_id, work_type_id: s.work_type_id, name: s.name, level: null,
        note: "", confirmed: false, typeActive: true, suggestion: s,
      });
    }
  });
  return rows;
}

export default function EmployeeSkillsTab({ userId }) {
  const [data, setData] = useState(null);        // GET /workers/:id/skills
  const [sugg, setSugg] = useState(null);        // GET /workers/:id/skills/suggestions
  const [suggError, setSuggError] = useState(""); // the suggestion failed — shown, never a silent empty
  const [loading, setLoading] = useState(true);
  const [history, setHistory] = useState(null);  // null = closed
  const [edit, setEdit] = useState(null);        // { mode, work_type_id, name, level, note, reason }
  const [removing, setRemoving] = useState(null);
  const [catalogOpen, setCatalogOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  // one key holder per kind of write: a failed save never lends its key to a removal
  const [saveKeys] = useState(() => createKeyHolder());
  const [removeKeys] = useState(() => createKeyHolder());

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [s, g] = await Promise.all([
        API.get(`/workers/${userId}/skills`),
        API.get(`/workers/${userId}/skills/suggestions`).catch((err) => ({ error: err })),
      ]);
      setData(s.data);
      setSugg(g.error ? null : g.data);
      setSuggError(g.error ? apiErrorText(g.error, "Предложенията от отчетите не можаха да се заредят") : "");
    } catch (err) {
      setData({ skills: [], work_types: [], can_edit: false, error: apiErrorText(err, "Уменията не можаха да се заредят") });
      setSugg(null);
    } finally {
      setLoading(false);
    }
  }, [userId]);

  useEffect(() => { if (userId) load(); }, [userId, load]);

  const loadHistory = async () => {
    try {
      const r = await API.get(`/workers/${userId}/skills/history`);
      setHistory(r.data?.items || []);
    } catch (err) {
      toast.error(apiErrorText(err, "Историята не можа да се зареди"));
    }
  };

  const rows = useMemo(() => buildSkillRows(data?.skills, sugg?.items), [data, sugg]);
  const canEdit = !!data?.can_edit;
  const types = data?.work_types || [];
  const confirmedIds = new Set((data?.skills || []).map((s) => s.work_type_id));
  const addable = types.filter((t) => t.active !== false && !confirmedIds.has(t.id));

  const openEdit = (row, mode) => setEdit({
    mode, work_type_id: row.work_type_id, name: row.name,
    level: mode === "accept" ? (row.suggestion?.suggested_percent ?? 0) : (row.level ?? 0),
    note: row.note || "", reason: mode === "accept" ? "Прието предложение от отчетите" : "",
  });

  const openAdd = () => setEdit({
    mode: "add", work_type_id: addable[0]?.id || "", name: "", level: 50, note: "", reason: "",
  });

  const levelOk = edit && Number.isInteger(edit.level) && edit.level >= 0 && edit.level <= 100;
  const canSave = edit && levelOk && edit.reason.trim() && edit.work_type_id && !saving;

  const saveEdit = async () => {
    if (!canSave) return;
    setSaving(true);
    let err = null;
    try {
      await API.put(`/workers/${userId}/skills/${encodeURIComponent(edit.work_type_id)}`,
        { level: edit.level, note: edit.note, reason: edit.reason.trim() },
        idempotencyHeaders(saveKeys.get()));
      toast.success("Нивото е записано");
      setEdit(null);
      if (history) loadHistory();
      load();
    } catch (e) {
      err = e;
      toast.error(apiErrorText(e, "Нивото не е записано"));
    } finally {
      saveKeys.settle(err);
      setSaving(false);
    }
  };

  const confirmRemove = async () => {
    if (!removing?.reason?.trim() || saving) return;
    setSaving(true);
    let err = null;
    try {
      await API.post(`/workers/${userId}/skills/${encodeURIComponent(removing.work_type_id)}/remove`,
        { reason: removing.reason.trim() }, idempotencyHeaders(removeKeys.get()));
      toast.success("Умението е премахнато (остава в историята)");
      setRemoving(null);
      if (history) loadHistory();
      load();
    } catch (e) {
      err = e;
      toast.error(apiErrorText(e, "Умението не е премахнато"));
    } finally {
      removeKeys.settle(err);
      setSaving(false);
    }
  };

  if (loading) {
    return <div className="flex items-center gap-2 text-muted-foreground py-10 justify-center"><Loader2 className="w-5 h-5 animate-spin" /> Зареждане…</div>;
  }
  if (data?.error) {
    return <p className="text-sm text-destructive py-6 text-center" data-testid="skills-error">{data.error}</p>;
  }

  const f = sugg?.formula;
  return (
    <div className="space-y-4" data-testid="skills-tab">
      <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs" data-testid="skills-hint">
        <Info className="w-4 h-4 mt-0.5 text-amber-500 shrink-0" />
        <p>
          <b>Важи само потвърденото ниво.</b> „Предложение %“ е подсказка от одобрените отчети
          {f ? ` за последните ${f.lookback_months} мес. (${f.full_hours} ч = 100 %; ×${f.stale_factor}, ако последният отчет е по-стар от ${f.stale_after_months} мес.)` : ""}
          {" "}— системата никога не променя нивото сама.
        </p>
      </div>

      {suggError && (
        <p className="text-xs text-destructive" data-testid="skills-sugg-error">
          {suggError} — показани са само потвърдените нива.
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {canEdit && <Button size="sm" onClick={openAdd} disabled={!addable.length} data-testid="skill-add-btn"><Plus className="w-4 h-4 mr-1" /> Добави умение</Button>}
        <Button size="sm" variant="outline" onClick={() => (history ? setHistory(null) : loadHistory())} data-testid="skill-history-btn">
          <History className="w-4 h-4 mr-1" /> История
        </Button>
        {canEdit && <Button size="sm" variant="ghost" onClick={() => setCatalogOpen(true)} data-testid="skill-catalog-btn"><Settings2 className="w-4 h-4 mr-1" /> Типове работа</Button>}
      </div>

      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground py-6 text-center" data-testid="skills-empty">{suggError ? "Няма потвърдени умения." : "Няма потвърдени умения и няма одобрени отчети за предложение."}</p>
      ) : (
        <div className="rounded-lg border overflow-x-auto">
          <Table>
            <TableHeader><TableRow>
              <TableHead className="text-[11px]">Тип работа</TableHead>
              <TableHead className="text-[11px]">Ниво %</TableHead>
              <TableHead className="text-[11px]">Предложение %</TableHead>
              <TableHead className="text-[11px] text-right">Опит (ч)</TableHead>
              <TableHead className="text-[11px]">Последно</TableHead>
              <TableHead className="text-[11px] text-right" />
            </TableRow></TableHeader>
            <TableBody>
              {rows.map((r) => (
                <TableRow key={r.key} data-testid={`skill-row-${r.work_type_id}`}>
                  <TableCell className="text-sm">
                    {r.name}
                    {!r.typeActive && <Badge variant="outline" className="ml-2 text-[10px]">деактивиран тип</Badge>}
                    {r.note && <p className="text-[11px] text-muted-foreground">{r.note}</p>}
                  </TableCell>
                  <TableCell>{r.confirmed ? <LevelBar value={r.level} /> : <span className="text-xs text-muted-foreground">не е потвърдено</span>}</TableCell>
                  <TableCell className="text-sm text-muted-foreground tabular-nums">
                    {r.suggestion ? `${r.suggestion.suggested_percent}%` : "—"}
                    {r.suggestion?.stale && <span className="ml-1 text-[10px]" title="Последният отчет е по-стар от 12 месеца">(стар)</span>}
                  </TableCell>
                  <TableCell className="text-sm text-right tabular-nums">{fmtHours(r.suggestion?.hours)}</TableCell>
                  <TableCell className="text-sm">{fmtDate(r.suggestion?.last_date)}</TableCell>
                  <TableCell className="text-right whitespace-nowrap">
                    {canEdit && r.confirmed && <>
                      <Button size="sm" variant="ghost" onClick={() => openEdit(r, "edit")} data-testid={`skill-edit-${r.work_type_id}`}><Pencil className="w-3.5 h-3.5" /></Button>
                      <Button size="sm" variant="ghost" onClick={() => setRemoving({ work_type_id: r.work_type_id, name: r.name, reason: "" })} data-testid={`skill-remove-${r.work_type_id}`}><Trash2 className="w-3.5 h-3.5" /></Button>
                    </>}
                    {canEdit && !r.confirmed && <Button size="sm" variant="outline" onClick={() => openEdit(r, "accept")} data-testid={`skill-accept-${r.work_type_id}`}>Приеми</Button>}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      {sugg?.other?.hours > 0 && (
        <p className="text-xs text-muted-foreground" data-testid="skills-other">
          Неразпознати дейности („Друго“): {fmtHours(sugg.other.hours)} ч — не се записват като умение.
        </p>
      )}

      {history && (
        <div className="rounded-lg border p-3 space-y-2" data-testid="skill-history">
          <p className="text-sm font-medium">История на промените</p>
          {history.length === 0 ? <p className="text-xs text-muted-foreground">Няма промени.</p> : history.map((h) => (
            <div key={h.id} className="text-xs border-b last:border-0 pb-1.5" data-testid="skill-history-row">
              <span className="font-medium">{h.by_name || h.by}</span> · {fmtDateTime(h.at)} · {h.work_type_name}:{" "}
              <span className="tabular-nums">{h.old_level ?? "—"} → {h.new_level ?? "—"}</span>
              {" "}<span className="text-muted-foreground">({ACTION_LABELS[h.action] || h.action})</span>
              <p className="text-muted-foreground">Причина: {h.reason}</p>
            </div>
          ))}
        </div>
      )}

      <Dialog open={!!edit} onOpenChange={(o) => !o && setEdit(null)}>
        <DialogContent className="sm:max-w-md" aria-describedby={undefined}>
          <DialogHeader><DialogTitle>{edit?.mode === "add" ? "Добави умение" : `Ниво: ${edit?.name || ""}`}</DialogTitle></DialogHeader>
          {edit && <div className="space-y-3">
            {edit.mode === "add" && (
              <div>
                <Label htmlFor="skill-type">Тип работа</Label>
                <select id="skill-type" className="mt-1 w-full rounded-md border bg-background h-9 px-2 text-sm"
                  value={edit.work_type_id} onChange={(e) => setEdit({ ...edit, work_type_id: e.target.value })} data-testid="skill-type-select">
                  {addable.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </div>
            )}
            <div>
              <Label htmlFor="skill-level">Ниво %</Label>
              <div className="flex items-center gap-3 mt-1">
                <Slider value={[levelOk ? edit.level : 0]} min={0} max={100} step={1}
                  onValueChange={(v) => setEdit({ ...edit, level: v[0] })} className="flex-1" />
                <Input id="skill-level" type="number" min={0} max={100} step={1} className="w-20 h-8"
                  value={Number.isNaN(edit.level) ? "" : edit.level}
                  onChange={(e) => setEdit({ ...edit, level: e.target.value === "" ? NaN : Number(e.target.value) })}
                  data-testid="skill-level-input" />
              </div>
              {!levelOk && <p className="text-[11px] text-destructive mt-1">Цяло число от 0 до 100</p>}
            </div>
            <div>
              <Label htmlFor="skill-note">Бележка (по желание)</Label>
              <Input id="skill-note" className="mt-1 h-8" value={edit.note} maxLength={500}
                onChange={(e) => setEdit({ ...edit, note: e.target.value })} />
            </div>
            <div>
              <Label htmlFor="skill-reason">Причина *</Label>
              <Input id="skill-reason" className="mt-1 h-8" value={edit.reason} maxLength={500}
                placeholder="Защо е това ниво" onChange={(e) => setEdit({ ...edit, reason: e.target.value })}
                data-testid="skill-reason-input" />
            </div>
          </div>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEdit(null)}>Отказ</Button>
            <Button onClick={saveEdit} disabled={!canSave} data-testid="skill-save-btn">
              {saving && <Loader2 className="w-4 h-4 mr-1 animate-spin" />} Запази
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!removing} onOpenChange={(o) => !o && setRemoving(null)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader><DialogTitle>Премахни умение: {removing?.name}</DialogTitle></DialogHeader>
          <DialogDescription className="text-xs">Умението не се изтрива — остава в историята.</DialogDescription>
          <div>
            <Label htmlFor="skill-remove-reason">Причина *</Label>
            <Input id="skill-remove-reason" className="mt-1 h-8" value={removing?.reason || ""} maxLength={500}
              onChange={(e) => setRemoving({ ...removing, reason: e.target.value })} data-testid="skill-remove-reason" />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRemoving(null)}>Отказ</Button>
            <Button variant="destructive" onClick={confirmRemove} disabled={!removing?.reason?.trim() || saving} data-testid="skill-remove-confirm">Премахни</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {catalogOpen && <SkillCatalogDialog types={types} onClose={() => setCatalogOpen(false)} onChanged={load} />}
    </div>
  );
}

/** „Типове работа“ — Owner/Admin: add, rename, edit keywords, generic, deactivate / activate.
 *  Every change needs a „Причина“ (kept in the audit, like the levels). */
export function SkillCatalogDialog({ types, onClose, onChanged }) {
  const [drafts, setDrafts] = useState(() => Object.fromEntries(
    types.map((t) => [t.id, { name: t.name, keywords: (t.keywords || []).join(", ") }])));
  const [fresh, setFresh] = useState({ name: "", keywords: "" });
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  // one key holder per operation (the new type, each type's edit) — never shared between them
  const [holders] = useState(() => new Map());
  const holder = (op) => {
    if (!holders.has(op)) holders.set(op, createKeyHolder());
    return holders.get(op);
  };

  const splitKeys = (s) => s.split(",").map((k) => k.trim()).filter(Boolean);
  const hasReason = !!reason.trim();

  const send = async (op, fn, okText) => {
    if (!hasReason) return false;
    setBusy(true);
    const keys = holder(op);
    let err = null;
    try {
      await fn(idempotencyHeaders(keys.get()));
      toast.success(okText);
      onChanged();
    } catch (e) {
      err = e;
      toast.error(apiErrorText(e, "Не е записано"));
    } finally {
      keys.settle(err);
      setBusy(false);
    }
    return !err;
  };

  const patch = (t, body, okText) => send(`patch:${t.id}`,
    (h) => API.patch(`/skills/work-types/${encodeURIComponent(t.id)}`, { ...body, reason: reason.trim() }, h), okText);

  const add = async () => {
    if (!fresh.name.trim()) return;
    const ok = await send("create", (h) => API.post("/skills/work-types",
      { name: fresh.name.trim(), keywords: splitKeys(fresh.keywords), reason: reason.trim() }, h), "Типът е добавен");
    if (ok) setFresh({ name: "", keywords: "" });
  };

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-2xl max-h-[85vh] overflow-y-auto" data-testid="skill-catalog">
        <DialogHeader><DialogTitle>Типове работа</DialogTitle></DialogHeader>
        <DialogDescription className="text-xs">
          Ключовите думи (разделени със запетая) разпознават дейността в отчетите: думата хваща началото на дума
          („шпакл“ → „Шпакловка“), в кавички — само цялата дума („"вик"“). Първо се търсят занаятите;
          „общ“ тип (офис, доставка, монтажи…) взима само това, което никой занаят не е разпознал.
          Тип не се изтрива — само се деактивира.
        </DialogDescription>
        <div>
          <Label htmlFor="catalog-reason">Причина за промяната *</Label>
          <Input id="catalog-reason" className="mt-1 h-8" value={reason} maxLength={500}
            placeholder="Защо променяте типовете" onChange={(e) => setReason(e.target.value)} data-testid="catalog-reason" />
        </div>
        <div className="space-y-2">
          {types.map((t) => {
            const d = drafts[t.id] || { name: t.name, keywords: (t.keywords || []).join(", ") };
            const changed = d.name !== t.name || d.keywords !== (t.keywords || []).join(", ");
            return (
              <div key={t.id} className={`grid grid-cols-1 sm:grid-cols-[1fr_2fr_auto] gap-2 items-center ${t.active === false ? "opacity-60" : ""}`} data-testid={`catalog-row-${t.id}`}>
                <Input className="h-8 text-sm" value={d.name} onChange={(e) => setDrafts({ ...drafts, [t.id]: { ...d, name: e.target.value } })} />
                <Input className="h-8 text-xs font-mono" value={d.keywords} onChange={(e) => setDrafts({ ...drafts, [t.id]: { ...d, keywords: e.target.value } })} />
                <div className="flex gap-1 items-center">
                  <label className="flex items-center gap-1 text-[11px] text-muted-foreground mr-1" title="Общ тип: само ако никой занаят не е разпознал дейността">
                    <input type="checkbox" checked={!!t.generic} disabled={busy || !hasReason}
                      onChange={() => patch(t, { generic: !t.generic }, t.generic ? "Типът е занаят" : "Типът е общ")}
                      data-testid={`catalog-generic-${t.id}`} /> общ
                  </label>
                  <Button size="sm" variant="outline" disabled={!changed || busy || !hasReason}
                    onClick={() => patch(t, { name: d.name.trim(), keywords: splitKeys(d.keywords) }, "Записано")}
                    data-testid={`catalog-save-${t.id}`}>Запази</Button>
                  <Button size="sm" variant="ghost" disabled={busy || !hasReason} data-testid={`catalog-toggle-${t.id}`}
                    onClick={() => patch(t, { active: t.active === false }, t.active === false ? "Типът е активиран" : "Типът е деактивиран")}>
                    {t.active === false ? "Активирай" : "Деактивирай"}
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
        <div className="border-t pt-3 grid grid-cols-1 sm:grid-cols-[1fr_2fr_auto] gap-2 items-center">
          <Input className="h-8 text-sm" placeholder="Нов тип" value={fresh.name} onChange={(e) => setFresh({ ...fresh, name: e.target.value })} data-testid="catalog-new-name" />
          <Input className="h-8 text-xs font-mono" placeholder="ключови, думи" value={fresh.keywords} onChange={(e) => setFresh({ ...fresh, keywords: e.target.value })} data-testid="catalog-new-keywords" />
          <Button size="sm" onClick={add} disabled={!fresh.name.trim() || busy || !hasReason} data-testid="catalog-add-btn"><Plus className="w-4 h-4 mr-1" /> Добави</Button>
        </div>
        {!hasReason && <p className="text-[11px] text-muted-foreground" data-testid="catalog-reason-hint">Напишете причина, за да запишете промяна.</p>}
      </DialogContent>
    </Dialog>
  );
}
