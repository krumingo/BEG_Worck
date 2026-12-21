import { useEffect, useState, useCallback, useRef } from "react";
import { useParams, useNavigate } from "react-router-dom";
import API from "@/lib/api";
import { createIdempotencyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter,
} from "@/components/ui/dialog";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  Tabs, TabsContent, TabsList, TabsTrigger,
} from "@/components/ui/tabs";
import {
  ArrowLeft, Loader2, Plus, Check, X, Hammer, FileText, CreditCard,
  Shield, AlertTriangle, DollarSign, Building2,
} from "lucide-react";
import { formatDate, formatCurrency } from "@/lib/i18nUtils";
import { useTranslation } from "react-i18next";

// SEC-01-C03: the money POSTs of this page carry an Idempotency-Key (a retry or a
// double click never writes a second payment). SUB-ADV-01: the advance too.
const MONEY_POSTS = new Set(["/subcontractor-payments", "/overhead-snapshots"]);
const isMoneyPost = (endpoint) => MONEY_POSTS.has(endpoint) || /^\/subcontractor-packages\/[^/]+\/advances$/.test(endpoint);
const money = (v) => (Number(v) || 0).toFixed(2);
const moneyKeys = createIdempotencyHolder();
const qty = (v) => (v == null ? "—" : String(Math.round(Number(v) * 100) / 100));

// R169 PR-A (FLOW-021): the subcontractor-package and subcontractor-act endpoints answer in
// English; the person sees the reason in Bulgarian. Unknown texts are shown as they came.
export function subcontractorError(detail) {
  const text = (detail && typeof detail === "object" ? detail.message : detail) || "";
  if (!text) return "Грешка";
  if (text === "No lines provided") return "Няма редове за добавяне (в офертата няма свободно количество).";
  if (text === "Package has no lines") return "Нарядът няма редове — добави редове преди да го потвърдиш.";
  if (text === "Package must be draft" || text === "Can only add lines to draft packages")
    return "Редове се добавят само към наряд в чернова.";
  if (text === "Can only remove lines from draft packages") return "Редове се махат само от наряд в чернова.";
  if (text === "Package must be confirmed before creating acts") return "Нарядът трябва да е потвърден преди акт.";
  if (text === "Only draft acts can be confirmed") return "Само акт в чернова може да се потвърди.";
  if (text.startsWith("Over-allocation:")) return `Надвишено количество спрямо офертата: ${text.slice(16).trim()}`;
  if (text.startsWith("Certification exceeds remaining:")) return `Количеството надвишава остатъка: ${text.slice(33).trim()}`;
  return text;
}

const PKG_STATUS_BG = {
  draft: "Чернова", confirmed: "Потвърден", in_progress: "В изпълнение",
  partially_certified: "Частично актуван", completed: "Изпълнен", closed: "Приключен",
};
const SUB_ACT_STATUS_BG = { draft: "Чернова", confirmed: "Потвърден" };

// RC90 WP-12 (FLOW-004): the deduction layers of a client act — sent only when filled in.
export function actLayerPayload(form) {
  const out = {};
  const num = (v) => (v === "" || v == null ? null : Number(v));
  if (num(form.retention_percent) != null) out.retention_percent = num(form.retention_percent);
  if (form.retention_due_date) out.retention_due_date = form.retention_due_date;
  if (num(form.advance_offset_amount) != null) out.advance_offset_amount = num(form.advance_offset_amount);
  if (num(form.other_deductions) != null) out.other_deductions = num(form.other_deductions);
  if ((form.other_deductions_note || "").trim()) out.other_deductions_note = form.other_deductions_note.trim();
  return out;
}

// RC90 WP-12: which act actions the row offers (the server decides again).
export function clientActActions(act) {
  const accepted = act.status === "Accepted";
  const isReversal = act.kind === "reversal";
  return {
    invoice: accepted && !isReversal && !act.reversed_by_act_id && !act.invoice_id,
    reverse: accepted && !isReversal && !act.reversed_by_act_id,
  };
}
const EMPTY_LINE = { activity_name: "", unit: "m2", assigned_qty: "", subcontract_unit_price: "", sale_unit_price: "" };

export default function ProjectOperationsPage() {
  const { t } = useTranslation();
  const clientActKey = useRef(null); // ACT-01 (R29): Idempotency-Key of the pending act
  const { projectId } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState(null);
  const [loading, setLoading] = useState(true);

  // Subcontractors
  const [subs, setSubs] = useState([]);
  const [packages, setPackages] = useState([]);
  const [subActs, setSubActs] = useState([]);
  const [subPayments, setSubPayments] = useState([]);

  // Client acts
  const [clientActs, setClientActs] = useState([]);
  // R169 №14 (FLOW-004): contracted / acted / remaining per offer line; null = not loaded,
  // { hidden: true } = the server refused it (finance read) or failed.
  const [remaining, setRemaining] = useState(null);

  // R169 №4/№5 (FLOW-021): the package with its lines, for the lines and act dialogs
  const [pkgDetail, setPkgDetail] = useState(null); // { pkg, lines } | { loading: true }
  const [newLines, setNewLines] = useState([{ ...EMPTY_LINE }]);
  const [fromOfferId, setFromOfferId] = useState("");
  const [actQty, setActQty] = useState({});
  const [createdAct, setCreatedAct] = useState(null);

  // Revenue snapshots
  const [snapshots, setSnapshots] = useState([]);

  // Overhead
  const [ohSnapshots, setOhSnapshots] = useState([]);

  // Offers for dropdowns
  const [offers, setOffers] = useState([]);
  const [accounts, setAccounts] = useState([]);

  // Dialogs
  const [dialog, setDialog] = useState(null); // { type, data }
  const [form, setForm] = useState({});
  const [saving, setSaving] = useState(false);
  const [confirmDialog, setConfirmDialog] = useState(null);

  const fetchAll = useCallback(async () => {
    try {
      const [projRes, subsRes, pkgRes, actsRes, payRes, caRes, snapRes, ohRes, offRes, accRes] = await Promise.all([
        API.get(`/projects/${projectId}`),
        API.get("/subcontractors"),
        API.get(`/subcontractor-packages?project_id=${projectId}`),
        API.get(`/subcontractor-acts?project_id=${projectId}`),
        API.get(`/subcontractor-payments?project_id=${projectId}`),
        API.get(`/client-acts?project_id=${projectId}`),
        API.get(`/revenue-snapshots?project_id=${projectId}`),
        API.get("/overhead-snapshots"),
        API.get("/offers"),
        API.get("/finance/accounts"),
      ]);
      setProject(projRes.data);
      setSubs(subsRes.data);
      setPackages(pkgRes.data);
      setSubActs(actsRes.data);
      setSubPayments(payRes.data);
      setClientActs(caRes.data);
      setSnapshots(snapRes.data);
      setOhSnapshots(ohRes.data);
      setOffers(offRes.data.filter(o => o.project_id === projectId));
      setAccounts(accRes.data || []);
    } catch (err) { console.error(err); }
    finally { setLoading(false); }
    // R169 №14: apart from the page load — a refusal hides only this table.
    try {
      const remRes = await API.get(`/client-acts/remaining/${projectId}`);
      setRemaining(remRes.data || { lines: [] });
    } catch { setRemaining({ hidden: true }); }
  }, [projectId]);

  // ── R169 №5: package lines (FLOW-021 — the package needs lines before it is confirmed) ──
  const loadPackage = useCallback(async (pkgId) => {
    setPkgDetail({ loading: true });
    try {
      const res = await API.get(`/subcontractor-packages/${pkgId}`);
      const { lines, ...pkg } = res.data || {};
      setPkgDetail({ pkg, lines: lines || [] });
      return lines || [];
    } catch (err) {
      setPkgDetail(null);
      alert(subcontractorError(err.response?.data?.detail));
      return [];
    }
  }, []);

  const openLines = (pkg) => {
    setNewLines([{ ...EMPTY_LINE }]);
    setFromOfferId(pkg.source_offer_id || offers.find(o => o.status === "Accepted")?.id || "");
    setDialog({ type: "pkg-lines", pkg });
    loadPackage(pkg.id);
  };

  const createPackage = async () => {
    setSaving(true);
    try {
      const res = await API.post("/subcontractor-packages", { ...form, project_id: projectId });
      fetchAll();
      openLines(res.data);           // the next step: the lines of the new package
    } catch (err) {
      alert(subcontractorError(err.response?.data?.detail));
    } finally { setSaving(false); }
  };

  const linesWrite = async (call) => {
    setSaving(true);
    try {
      await call();
      await loadPackage(dialog.pkg.id);
      fetchAll();
      return true;
    } catch (err) {
      alert(subcontractorError(err.response?.data?.detail));
      return false;
    } finally { setSaving(false); }
  };

  const addLinesFromOffer = () => linesWrite(() =>
    API.post(`/subcontractor-packages/${dialog.pkg.id}/lines-from-offer/${fromOfferId}`, {}));

  const filledLines = newLines.filter(l => (l.activity_name || "").trim() && Number(l.assigned_qty) > 0);
  const addManualLines = async () => {
    const lines = filledLines.map(l => ({
      activity_name: l.activity_name.trim(), unit: (l.unit || "").trim() || "m2",
      assigned_qty: Number(l.assigned_qty),
      subcontract_unit_price: Number(l.subcontract_unit_price) || 0,
      sale_unit_price: Number(l.sale_unit_price) || 0,
    }));
    if (await linesWrite(() => API.post(`/subcontractor-packages/${dialog.pkg.id}/lines`, { lines }))) {
      setNewLines([{ ...EMPTY_LINE }]);
    }
  };

  const removeLine = (line) => linesWrite(() => API.delete(`/subcontractor-package-lines/${line.id}`));

  const setLineField = (idx, field, value) =>
    setNewLines(rows => rows.map((r, i) => (i === idx ? { ...r, [field]: value } : r)));

  // ── R169 №4: act of a subcontractor (FLOW-021 D-02: an approved measured quantity) ──
  const openAct = (pkg) => {
    setActQty({});
    setCreatedAct(null);
    setForm({ package_id: pkg.id, act_date: new Date().toISOString().split("T")[0], notes: "" });
    setDialog({ type: "new-act", pkg });
    loadPackage(pkg.id);
  };

  const createSubAct = async () => {
    const lines = (pkgDetail?.lines || [])
      .filter(l => Number(actQty[l.id]) > 0)
      .map(l => ({ package_line_id: l.id, current_certified_qty: Number(actQty[l.id]) }));
    setSaving(true);
    try {
      const body = {
        package_id: dialog.pkg.id, act_date: form.act_date, notes: form.notes || "", lines,
        // RC90 WP-12 (FLOW-021): retention held from this act, optional
        ...(form.retention_percent !== undefined && form.retention_percent !== ""
          ? { retention_percent: Number(form.retention_percent) } : {}),
        ...(form.retention_due_date ? { retention_due_date: form.retention_due_date } : {}) };
      // BOT4-28 (R29): a double click or a retry never writes a second act
      const res = await API.post("/subcontractor-acts", body,
        idempotencyHeaders(moneyKeys.keyFor("/subcontractor-acts", body)));
      moneyKeys.done();
      setCreatedAct(res.data);
      fetchAll();
    } catch (err) {
      alert(subcontractorError(err.response?.data?.detail));
    } finally { setSaving(false); }
  };

  const confirmSubAct = (act) => showConfirm("confirm-sub-act",
    `Потвърди акт ${act.act_no} за ${money(act.certified_total)} €? Количествата се записват в наряда.`,
    async () => {
      setSaving(true);
      try {
        await API.post(`/subcontractor-acts/${act.id}/confirm`, {});
        setConfirmDialog(null);
        setDialog(null);
        fetchAll();
      } catch (err) {
        alert(subcontractorError(err.response?.data?.detail));
      } finally { setSaving(false); }
    });

  useEffect(() => { fetchAll(); }, [fetchAll]);

  // Generic save with confirm
  const handleSave = async (endpoint, payload, method = "post") => {
    setSaving(true);
    try {
      if (method === "post" && isMoneyPost(endpoint)) {
        await API.post(endpoint, payload, idempotencyHeaders(moneyKeys.keyFor(endpoint, payload)));
        moneyKeys.done();
      } else if (method === "post") await API.post(endpoint, payload);
      else await API.put(endpoint, payload);
      setDialog(null);
      setConfirmDialog(null);
      fetchAll();
    } catch (err) {
      alert(subcontractorError(err.response?.data?.detail));
    } finally { setSaving(false); }
  };

  // Confirm wrapper
  const showConfirm = (action, label, onConfirm) => {
    setConfirmDialog({ action, label, onConfirm });
  };

  // ACT-01: a client act is a money write — one Idempotency-Key per submission (R29), kept
  // for a retry only while the server has not answered; the 409/422 reason is shown in
  // Bulgarian (e.g. "над остатъка", "различна цена от офертата").
  const createClientActFromOffer = (offerId, payload) =>
    postClientActWrite(`/client-acts/from-offer/${offerId}`, payload);
  // FG-119: confirming an act is a money write too (finance roles, key, Bulgarian reason).
  // FG-142: the confirmation names the values shown; if the server recomputes a different
  // value (409 ACT_VALUE_CHANGED) the new total is shown and confirmed again (new key).
  const confirmClientAct = async (act) => {
    const shown = {
      expected_total: act.total,
      expected_line_values: Object.fromEntries((act.lines || []).map(l => [l.id, l.line_total])),
    };
    const changed = await postClientActWrite(`/client-acts/${act.id}/confirm`, shown, true);
    if (changed && window.confirm(`${changed.message}\nНова сума: ${Number(changed.total).toFixed(2)} € с ДДС. Потвърждавате ли тази сума?`)) {
      await postClientActWrite(`/client-acts/${act.id}/confirm`,
        { expected_total: changed.total, expected_line_values: changed.line_values });
    }
  };
  // RC90 WP-12 (FLOW-004): „Фактурирай акта“ → a Draft invoice linked to the act; „Сторно“ →
  // a reversal act with the reason (the act itself is never edited).
  const invoiceClientAct = (act) => showConfirm("invoice-act", `${t("wp12.acts.invoice")} ${act.act_number}?`,
    () => postClientActWrite(`/client-acts/${act.id}/invoice`, {}));
  const reverseClientAct = (act) => {
    const reason = window.prompt(t("wp12.acts.reverseReason"));
    if (!reason || !reason.trim()) return;
    postClientActWrite(`/client-acts/${act.id}/reverse`, { reason: reason.trim() });
  };
  const postClientActWrite = async (endpoint, payload, returnValueChanged = false) => {
    setSaving(true);
    if (!clientActKey.current) {
      clientActKey.current = window.crypto?.randomUUID ? window.crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    }
    try {
      await API.post(endpoint, payload,
        { headers: { "Idempotency-Key": clientActKey.current } });
      clientActKey.current = null;
      setDialog(null);
      setConfirmDialog(null);
      fetchAll();
    } catch (err) {
      if (err.response) clientActKey.current = null;
      const detail = err.response?.data?.detail;
      if (returnValueChanged && detail?.error_code === "ACT_VALUE_CHANGED") {
        setSaving(false);
        return detail;
      }
      alert((detail && typeof detail === "object" ? detail.message : detail) || "Грешка");
    } finally { setSaving(false); }
  };

  if (loading) return <div className="flex items-center justify-center h-64"><Loader2 className="w-8 h-8 animate-spin text-primary" /></div>;

  const acceptedOffers = offers.filter(o => o.status === "Accepted");
  // SUB-ADV-01-B (FG-128): the server sends the advance only to the finance roles.
  const showAdvance = packages.some(p => p.advance);

  return (
    <div className="p-6 max-w-[1400px]" data-testid="project-operations-page">
      <div className="flex items-center gap-3 mb-6">
        <Button variant="ghost" size="sm" onClick={() => navigate(`/projects/${projectId}`)}><ArrowLeft className="w-4 h-4 mr-1" /> Обект</Button>
        <div>
          <h1 className="text-xl font-bold text-foreground">Операции</h1>
          <p className="text-sm text-muted-foreground">{project?.code} — {project?.name}</p>
        </div>
      </div>

      <Tabs defaultValue="subcontractors">
        <TabsList className="mb-4 flex-wrap">
          <TabsTrigger value="subcontractors"><Hammer className="w-4 h-4 mr-1" /> Подизпълнители ({packages.length})</TabsTrigger>
          <TabsTrigger value="client-acts"><FileText className="w-4 h-4 mr-1" /> Актове ({clientActs.length})</TabsTrigger>
          <TabsTrigger value="revenue"><Shield className="w-4 h-4 mr-1" /> Приходи ({snapshots.length})</TabsTrigger>
          <TabsTrigger value="overhead"><DollarSign className="w-4 h-4 mr-1" /> Режийни ({ohSnapshots.length})</TabsTrigger>
        </TabsList>

        {/* ═══ SUBCONTRACTORS TAB ═══ */}
        <TabsContent value="subcontractors">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-semibold">Пакети подизпълнители</h3>
            <div className="flex gap-2">
              <Button size="sm" variant="outline" onClick={() => { setForm({ name: "", phone: "", contact_person: "" }); setDialog({ type: "new-sub" }); }} data-testid="new-sub-btn"><Plus className="w-3 h-3 mr-1" /> Подизпълнител</Button>
              <Button size="sm" onClick={() => { setForm({ subcontractor_id: "", title: "", source_offer_id: "" }); setDialog({ type: "new-pkg" }); }} data-testid="new-pkg-btn"><Plus className="w-3 h-3 mr-1" /> Нов пакет</Button>
            </div>
          </div>
          <div className="rounded-xl border border-border bg-card overflow-hidden">
            <Table>
              <TableHeader><TableRow className="hover:bg-transparent">
                <TableHead className="text-[10px] uppercase text-muted-foreground">Пакет</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Подизпълнител</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Договор</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Сертифицирано</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Платено</TableHead>
                {showAdvance && <>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right" title="Дадени аванси към подизпълнителя">Аванси</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right" title="Аванс, приспаднат по актове">Приспаднато</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right" title="Аванс, който още не е приспаднат">Остатък аванс</TableHead>
                </>}
                <TableHead className="text-[10px] uppercase text-muted-foreground">Статус</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground w-[160px]">Действия</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {packages.length === 0 ? (
                  <TableRow><TableCell colSpan={showAdvance ? 10 : 7} className="text-center py-8 text-muted-foreground">Няма пакети</TableCell></TableRow>
                ) : packages.map((pkg, i) => {
                  const sub = subs.find(s => s.id === pkg.subcontractor_id);
                  return (
                    <TableRow key={i} data-testid={`pkg-row-${i}`}>
                      <TableCell className="font-mono text-sm text-primary">{pkg.package_no}</TableCell>
                      <TableCell className="text-sm">{sub?.name || "—"}</TableCell>
                      <TableCell className="text-right font-mono text-sm">{pkg.contract_total?.toFixed(2)}</TableCell>
                      <TableCell className="text-right font-mono text-sm text-emerald-400">{pkg.certified_total?.toFixed(2)}</TableCell>
                      <TableCell className="text-right font-mono text-sm">{pkg.paid_total?.toFixed(2)}</TableCell>
                      {showAdvance && <>
                      <TableCell className="text-right font-mono text-sm" data-testid={`pkg-advance-${i}`}>{money(pkg.advance?.given)}</TableCell>
                      <TableCell className="text-right font-mono text-sm" data-testid={`pkg-advance-deducted-${i}`}>{money(pkg.advance?.deducted)}</TableCell>
                      <TableCell className="text-right font-mono text-sm text-amber-400" data-testid={`pkg-advance-outstanding-${i}`}>{money(pkg.advance?.outstanding)}</TableCell>
                      </>}
                      <TableCell><Badge variant="outline" className="text-[9px]">{PKG_STATUS_BG[pkg.status] || pkg.status}</Badge></TableCell>
                      <TableCell>
                        <div className="flex gap-1">
                          {pkg.status === "draft" && <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => openLines(pkg)} data-testid={`pkg-lines-${i}`}><Plus className="w-3 h-3 mr-0.5" />Редове</Button>}
                          {pkg.status === "draft" && <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => showConfirm("confirm-pkg", `Потвърди ${pkg.package_no}?`, () => handleSave(`/subcontractor-packages/${pkg.id}/confirm`, {}))} data-testid={`confirm-pkg-${i}`}><Check className="w-3 h-3 mr-0.5" />Потвърди</Button>}
                          {pkg.status !== "draft" && pkg.status !== "closed" && (
                            <>
                              <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => openAct(pkg)} data-testid={`new-act-${i}`}><FileText className="w-3 h-3 mr-0.5" />Акт</Button>
                              <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => { setForm({ package_id: pkg.id, amount: "", payment_date: new Date().toISOString().split("T")[0], payment_type: "partial", payment_method: "bank", account_id: (accounts.find(a => a.account_type === "Cash") || accounts[0] || {}).id || "", notes: "" }); setDialog({ type: "new-pay", pkg }); }} data-testid={`new-pay-${i}`}><CreditCard className="w-3 h-3 mr-0.5" />Плати</Button>
                              {showAdvance && <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => { setForm({ amount: "", reason: "", advance_date: new Date().toISOString().split("T")[0], account_id: (accounts.find(a => a.account_type === "Cash") || accounts[0] || {}).id || "", notes: "" }); setDialog({ type: "new-advance", pkg }); }} data-testid={`new-advance-${i}`}><DollarSign className="w-3 h-3 mr-0.5" />Аванс</Button>}
                            </>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>

          {/* R169 №4: the acts of the subcontractors — a draft act waits for "Потвърди" */}
          <h3 className="text-sm font-semibold mt-6 mb-3">Актове на подизпълнители</h3>
          <div className="rounded-xl border border-border bg-card overflow-hidden" data-testid="sub-acts-table">
            <Table>
              <TableHeader><TableRow className="hover:bg-transparent">
                <TableHead className="text-[10px] uppercase text-muted-foreground">Акт</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Пакет</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Дата</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Сума</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Статус</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Действия</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {subActs.length === 0 ? (
                  <TableRow><TableCell colSpan={6} className="text-center py-6 text-muted-foreground">Няма актове</TableCell></TableRow>
                ) : subActs.map((act, i) => (
                  <TableRow key={act.id || i} data-testid={`sub-act-row-${i}`}>
                    <TableCell className="font-mono text-sm text-primary">{act.act_no}</TableCell>
                    <TableCell className="font-mono text-sm">{packages.find(p => p.id === act.package_id)?.package_no || "—"}</TableCell>
                    <TableCell className="text-sm">{formatDate(act.act_date)}</TableCell>
                    <TableCell className="text-right font-mono text-sm">{money(act.certified_total)}</TableCell>
                    <TableCell><Badge variant="outline" className={`text-[9px] ${act.status === "confirmed" ? "bg-emerald-500/15 text-emerald-400" : ""}`}>{SUB_ACT_STATUS_BG[act.status] || act.status}</Badge></TableCell>
                    <TableCell>
                      {act.status === "draft" && <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => confirmSubAct(act)} data-testid={`confirm-sub-act-${i}`}><Check className="w-3 h-3 mr-0.5" />Потвърди</Button>}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </TabsContent>

        {/* ═══ CLIENT ACTS TAB ═══ */}
        <TabsContent value="client-acts">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-semibold">Клиентски актове</h3>
            <Button size="sm" onClick={() => { setForm({ source_offer_id: acceptedOffers[0]?.id || "", percent: 100, act_date: new Date().toISOString().split("T")[0] }); setDialog({ type: "new-client-act" }); }} data-testid="new-client-act-btn"><Plus className="w-3 h-3 mr-1" /> Нов акт</Button>
          </div>
          <div className="rounded-xl border border-border bg-card overflow-hidden">
            <Table>
              <TableHeader><TableRow className="hover:bg-transparent">
                <TableHead className="text-[10px] uppercase text-muted-foreground">Номер</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Дата</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Сума</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Статус</TableHead>
                <TableHead className="text-[10px] uppercase text-muted-foreground">Действия</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {clientActs.length === 0 ? (
                  <TableRow><TableCell colSpan={5} className="text-center py-8 text-muted-foreground">Няма актове</TableCell></TableRow>
                ) : clientActs.map((act, i) => (
                  <TableRow key={i}>
                    <TableCell className="font-mono text-sm text-primary">{act.act_number}</TableCell>
                    <TableCell className="text-sm">{formatDate(act.act_date)}</TableCell>
                    <TableCell className="text-right font-mono text-sm">
                      {act.subtotal != null ? `${act.subtotal.toFixed(2)} €` : "—"}
                      {act.layers && act.layers.net !== act.layers.gross && (
                        <div className="text-[10px] text-muted-foreground" data-testid={`ca-net-${i}`}>{t("wp12.acts.net")}: {Number(act.layers.net).toFixed(2)} €</div>
                      )}
                    </TableCell>
                    <TableCell>
                      <Badge variant="outline" className={`text-[9px] ${act.status === "Accepted" ? "bg-emerald-500/15 text-emerald-400" : ""}`}>{act.status === "Draft" ? "Чернова" : act.status === "Accepted" ? "Приет" : act.status}</Badge>
                      {act.kind === "reversal" && <Badge variant="outline" className="text-[9px] ml-1 bg-red-500/15 text-red-400">{t("wp12.acts.reversal")}</Badge>}
                      {act.reversed_by_act_id && <Badge variant="outline" className="text-[9px] ml-1 bg-red-500/10 text-red-300">{t("wp12.acts.reversed")}</Badge>}
                      {act.invoice_id && <Badge variant="outline" className="text-[9px] ml-1 bg-blue-500/15 text-blue-300">{t("wp12.acts.invoiced")}</Badge>}
                    </TableCell>
                    <TableCell className="space-x-1 whitespace-nowrap">
                      {act.status === "Draft" && <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => showConfirm("confirm-act", `Потвърди акт ${act.act_number}?`, () => confirmClientAct(act))} data-testid={`confirm-ca-${i}`}><Check className="w-3 h-3 mr-0.5" />Потвърди</Button>}
                      {clientActActions(act).invoice && <Button size="sm" variant="outline" className="h-6 text-[10px] px-2" onClick={() => invoiceClientAct(act)} disabled={saving} data-testid={`invoice-ca-${i}`}><CreditCard className="w-3 h-3 mr-0.5" />{t("wp12.acts.invoice")}</Button>}
                      {clientActActions(act).reverse && <Button size="sm" variant="outline" className="h-6 text-[10px] px-2 text-red-400" onClick={() => reverseClientAct(act)} disabled={saving} data-testid={`reverse-ca-${i}`}><X className="w-3 h-3 mr-0.5" />{t("wp12.acts.reverse")}</Button>}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>

          {/* R169 №14 (FLOW-004): contracted / acted / remaining per offer line */}
          {remaining && !remaining.hidden && (
            <div className="mt-6" data-testid="client-act-remaining">
              <h3 className="text-sm font-semibold mb-3">Остатък по редове на офертата<span className="text-[8px] px-1 py-px rounded-full bg-blue-500/15 text-blue-300 ml-1.5">без ДДС</span></h3>
              <div className="rounded-xl border border-border bg-card overflow-hidden">
                <Table>
                  <TableHeader><TableRow className="hover:bg-transparent">
                    <TableHead className="text-[10px] uppercase text-muted-foreground">Оферта</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground">Ред</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground">М.ед.</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Договорено</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Актувано</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Остава</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Остава (€)</TableHead>
                  </TableRow></TableHeader>
                  <TableBody>
                    {(remaining.lines || []).length === 0 ? (
                      <TableRow><TableCell colSpan={7} className="text-center py-6 text-muted-foreground">Няма приета оферта</TableCell></TableRow>
                    ) : remaining.lines.map((r, i) => (
                      <TableRow key={r.offer_line_id || i} data-testid={`remaining-row-${i}`}>
                        <TableCell className="font-mono text-xs">{r.offer_no}{r.version > 1 ? ` v${r.version}` : ""}</TableCell>
                        <TableCell className="text-sm">{r.activity_name}</TableCell>
                        <TableCell className="text-xs text-muted-foreground">{r.unit}</TableCell>
                        <TableCell className="text-right font-mono text-sm">{qty(r.contracted_qty)}</TableCell>
                        <TableCell className="text-right font-mono text-sm">{qty(r.acted_qty)}</TableCell>
                        <TableCell className={`text-right font-mono text-sm ${r.over_acted ? "text-red-400" : ""}`} data-testid={`remaining-qty-${i}`}>
                          {r.acting_blocked ? <span className="text-amber-400" title="Приети са няколко версии на офертата — остатъкът не може да се смята">няма</span> : qty(r.remaining_qty)}
                        </TableCell>
                        <TableCell className="text-right font-mono text-sm">{r.remaining_value == null ? "—" : money(r.remaining_value)}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
              {(remaining.lines || []).some(r => r.acting_blocked) && (
                <p className="text-[11px] text-amber-400 mt-2" data-testid="remaining-blocked">Приети са няколко версии на една оферта — остатъкът не се смята, докато не остане една приета версия.</p>
              )}
              {(remaining.acted_on_superseded_versions || []).length > 0 && (
                <p className="text-[11px] text-muted-foreground mt-2" data-testid="remaining-superseded">
                  Актувано по стари версии: {remaining.acted_on_superseded_versions.map(r => `${r.offer_no} v${r.version} · ${r.activity_name} ${qty(r.acted_qty)} ${r.unit}`).join("; ")}
                </p>
              )}
            </div>
          )}
        </TabsContent>

        {/* ═══ REVENUE TAB ═══ */}
        <TabsContent value="revenue">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-semibold flex items-center">Revenue Snapshots<span className="text-[8px] px-1 py-px rounded-full bg-blue-500/15 text-blue-300 ml-1.5">без ДДС</span></h3>
            {acceptedOffers.length > 0 && (
              <Button size="sm" onClick={() => showConfirm("create-snapshot", `Замрази приходна база от ${acceptedOffers[0].offer_no}?`, () => handleSave(`/revenue-snapshots/from-offer/${acceptedOffers[0].id}`, {}))} data-testid="new-snapshot-btn"><Shield className="w-3 h-3 mr-1" /> Замрази</Button>
            )}
          </div>
          <div className="space-y-2">
            {snapshots.length === 0 ? (
              <p className="text-sm text-muted-foreground text-center py-8">Няма замразени приходни бази</p>
            ) : snapshots.map((s, i) => (
              <div key={i} className="flex items-center justify-between p-3 rounded-lg border border-border bg-card" data-testid={`snapshot-${i}`}>
                <div>
                  <span className="font-mono text-sm text-primary">{s.offer_no}</span>
                  <Badge variant="outline" className="text-[9px] ml-2">{s.offer_type === "extra" ? "Допълнителна" : "Основна"}</Badge>
                  <span className="text-xs text-muted-foreground ml-2">v{s.version}</span>
                </div>
                <div className="flex items-center gap-3">
                  <span className="font-mono text-sm font-bold">{s.total_contract_value?.toFixed(2)} €</span>
                  <span className="text-xs text-muted-foreground">{formatDate(s.frozen_at)}</span>
                </div>
              </div>
            ))}
          </div>
        </TabsContent>

        {/* ═══ OVERHEAD TAB ═══ */}
        <TabsContent value="overhead">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-semibold">Режийни разходи</h3>
            <div className="flex gap-2">
              <Button size="sm" variant="outline" onClick={() => { setForm({ category_code: "general", category_name: "", period_key: new Date().toISOString().slice(0, 7), amount: "", notes: "" }); setDialog({ type: "new-overhead" }); }} data-testid="new-oh-btn"><Plus className="w-3 h-3 mr-1" /> Режиен разход</Button>
              <Button size="sm" onClick={() => showConfirm("allocate-oh", "Разпредели режийни към този проект?", () => handleSave(`/overhead-allocation/compute/${projectId}`, {}))} data-testid="allocate-oh-btn"><DollarSign className="w-3 h-3 mr-1" /> Разпредели</Button>
            </div>
          </div>
          <div className="space-y-2">
            {ohSnapshots.length === 0 ? (
              <p className="text-sm text-muted-foreground text-center py-8">Няма режийни записи</p>
            ) : ohSnapshots.slice(0, 10).map((o, i) => (
              <div key={i} className="flex items-center justify-between p-2 rounded border border-border text-sm">
                <div><span className="text-foreground">{o.category_name || o.category_code}</span> <span className="text-muted-foreground">• {o.period_key}</span></div>
                <span className="font-mono">{o.amount?.toFixed(2)} €</span>
              </div>
            ))}
          </div>
        </TabsContent>
      </Tabs>

      {/* ═══ CREATE DIALOGS ═══ */}

      {/* New Subcontractor */}
      <Dialog open={dialog?.type === "new-sub"} onOpenChange={() => setDialog(null)}>
        <DialogContent className="sm:max-w-[400px] bg-card border-border" data-testid="new-sub-dialog">
          <DialogHeader><DialogTitle><Building2 className="w-5 h-5 text-primary inline mr-2" />Нов подизпълнител</DialogTitle></DialogHeader>
          <div className="space-y-2 py-2">
            <div><Label className="text-xs">Име *</Label><Input value={form.name || ""} onChange={e => setForm({...form, name: e.target.value})} className="bg-background" /></div>
            <div><Label className="text-xs">Контакт</Label><Input value={form.contact_person || ""} onChange={e => setForm({...form, contact_person: e.target.value})} className="bg-background" /></div>
            <div><Label className="text-xs">Телефон</Label><Input value={form.phone || ""} onChange={e => setForm({...form, phone: e.target.value})} className="bg-background" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>Отказ</Button>
            <Button onClick={() => handleSave("/subcontractors", form)} disabled={saving || !form.name} data-testid="save-sub-btn">{saving ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Check className="w-4 h-4 mr-1" />}Създай</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* New Package */}
      <Dialog open={dialog?.type === "new-pkg"} onOpenChange={() => setDialog(null)}>
        <DialogContent className="sm:max-w-[400px] bg-card border-border" data-testid="new-pkg-dialog">
          <DialogHeader><DialogTitle><Hammer className="w-5 h-5 text-primary inline mr-2" />Нов пакет</DialogTitle></DialogHeader>
          <div className="space-y-2 py-2">
            <div><Label className="text-xs">Подизпълнител *</Label>
              <Select value={form.subcontractor_id || ""} onValueChange={v => setForm({...form, subcontractor_id: v})}>
                <SelectTrigger className="bg-background"><SelectValue placeholder="Избери" /></SelectTrigger>
                <SelectContent>{subs.map(s => <SelectItem key={s.id} value={s.id}>{s.name}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div><Label className="text-xs">Заглавие *</Label><Input value={form.title || ""} onChange={e => setForm({...form, title: e.target.value})} className="bg-background" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>Отказ</Button>
            <Button onClick={createPackage} disabled={saving || !form.subcontractor_id || !form.title} data-testid="save-pkg-btn">{saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Check className="w-4 h-4 mr-1" />}Създай</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* R169 №5 (FLOW-021): lines of a draft package — from the offer or by hand */}
      <Dialog open={dialog?.type === "pkg-lines"} onOpenChange={() => { setDialog(null); setPkgDetail(null); }}>
        <DialogContent className="sm:max-w-[860px] bg-card border-border max-h-[90vh] overflow-y-auto" data-testid="pkg-lines-dialog">
          <DialogHeader><DialogTitle><Hammer className="w-5 h-5 text-primary inline mr-2" />Редове на наряда {dialog?.pkg?.package_no}</DialogTitle></DialogHeader>
          <p className="text-xs text-muted-foreground">{dialog?.pkg?.title} · {subs.find(s => s.id === dialog?.pkg?.subcontractor_id)?.name || "—"}</p>
          {pkgDetail?.loading ? (
            <div className="flex justify-center py-6"><Loader2 className="w-6 h-6 animate-spin text-primary" /></div>
          ) : (
            <div className="space-y-4 py-2">
              <div className="flex items-end gap-2 flex-wrap">
                <div className="flex-1 min-w-[220px]"><Label className="text-xs">Приета оферта</Label>
                  <select value={fromOfferId} onChange={e => setFromOfferId(e.target.value)} className="w-full h-9 rounded-md border border-input bg-background px-2 text-sm" data-testid="lines-offer-select">
                    {acceptedOffers.length === 0 && <option value="">Няма приета оферта</option>}
                    {acceptedOffers.map(o => <option key={o.id} value={o.id}>{o.offer_no}{o.title ? ` — ${o.title}` : ""}</option>)}
                  </select>
                </div>
                <Button size="sm" variant="outline" onClick={addLinesFromOffer} disabled={saving || !fromOfferId} data-testid="lines-from-offer-btn"><FileText className="w-3 h-3 mr-1" />Редове от оферта</Button>
              </div>
              <p className="text-[11px] text-muted-foreground">„Редове от оферта“ добавя всички редове със свободно количество, с цена за подизпълнителя 0 — за ред с цена го добави ръчно отдолу.</p>

              <div className="rounded-lg border border-border overflow-hidden">
                <Table>
                  <TableHeader><TableRow className="hover:bg-transparent">
                    <TableHead className="text-[10px] uppercase text-muted-foreground">Дейност</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground">М.ед.</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Количество</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Цена подизп.</TableHead>
                    <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Сума</TableHead>
                    <TableHead className="w-[40px]" />
                  </TableRow></TableHeader>
                  <TableBody>
                    {(pkgDetail?.lines || []).length === 0 ? (
                      <TableRow><TableCell colSpan={6} className="text-center py-4 text-muted-foreground" data-testid="pkg-no-lines">Нарядът още няма редове</TableCell></TableRow>
                    ) : pkgDetail.lines.map((l, i) => (
                      <TableRow key={l.id} data-testid={`pkg-line-${i}`}>
                        <TableCell className="text-sm">{l.activity_name}</TableCell>
                        <TableCell className="text-xs text-muted-foreground">{l.unit}</TableCell>
                        <TableCell className="text-right font-mono text-sm">{qty(l.assigned_qty)}</TableCell>
                        <TableCell className={`text-right font-mono text-sm ${!Number(l.subcontract_unit_price) ? "text-amber-400" : ""}`}>{money(l.subcontract_unit_price)}</TableCell>
                        <TableCell className="text-right font-mono text-sm">{money(l.subcontract_total)}</TableCell>
                        <TableCell>{pkgDetail.pkg?.status === "draft" && <Button size="sm" variant="ghost" className="h-6 w-6 p-0" title="Махни реда" onClick={() => removeLine(l)} disabled={saving} data-testid={`pkg-line-remove-${i}`}><X className="w-3 h-3" /></Button>}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
              {(pkgDetail?.lines || []).some(l => !Number(l.subcontract_unit_price)) && (
                <p className="text-[11px] text-amber-400" data-testid="pkg-zero-price-warning">Има редове с цена за подизпълнителя 0 — при потвърждаване те не влизат в сумата на договора.</p>
              )}

              <div>
                <h4 className="text-xs font-semibold mb-2">Нови редове (ръчно)</h4>
                <div className="space-y-1">
                  <div className="grid grid-cols-[1fr_70px_90px_100px_100px_28px] gap-1 text-[10px] uppercase text-muted-foreground">
                    <span>Дейност *</span><span>М.ед.</span><span className="text-right">Количество *</span><span className="text-right">Цена подизп.</span><span className="text-right" title="Единична цена към клиента — за планирания марж">Цена клиент</span><span />
                  </div>
                  {newLines.map((l, idx) => (
                    <div key={idx} className="grid grid-cols-[1fr_70px_90px_100px_100px_28px] gap-1" data-testid={`new-line-${idx}`}>
                      <Input value={l.activity_name} onChange={e => setLineField(idx, "activity_name", e.target.value)} className="bg-background h-8 text-sm" placeholder="Гипсокартон стена" data-testid={`new-line-name-${idx}`} />
                      <Input value={l.unit} onChange={e => setLineField(idx, "unit", e.target.value)} className="bg-background h-8 text-sm" data-testid={`new-line-unit-${idx}`} />
                      <Input type="number" step="0.01" min="0" value={l.assigned_qty} onChange={e => setLineField(idx, "assigned_qty", e.target.value)} className="bg-background h-8 text-sm font-mono text-right" data-testid={`new-line-qty-${idx}`} />
                      <Input type="number" step="0.01" min="0" value={l.subcontract_unit_price} onChange={e => setLineField(idx, "subcontract_unit_price", e.target.value)} className="bg-background h-8 text-sm font-mono text-right" data-testid={`new-line-price-${idx}`} />
                      <Input type="number" step="0.01" min="0" value={l.sale_unit_price} onChange={e => setLineField(idx, "sale_unit_price", e.target.value)} className="bg-background h-8 text-sm font-mono text-right" data-testid={`new-line-sale-${idx}`} />
                      <Button size="sm" variant="ghost" className="h-8 w-7 p-0" onClick={() => setNewLines(rows => rows.length > 1 ? rows.filter((_, i) => i !== idx) : [{ ...EMPTY_LINE }])} title="Махни"><X className="w-3 h-3" /></Button>
                    </div>
                  ))}
                </div>
                <div className="flex gap-2 mt-2">
                  <Button size="sm" variant="outline" onClick={() => setNewLines(rows => [...rows, { ...EMPTY_LINE }])} data-testid="new-line-add-row"><Plus className="w-3 h-3 mr-1" />ред</Button>
                  <Button size="sm" onClick={addManualLines} disabled={saving || filledLines.length === 0} data-testid="save-lines-btn"><Check className="w-3 h-3 mr-1" />Добави редовете ({filledLines.length})</Button>
                </div>
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => { setDialog(null); setPkgDetail(null); }}>Затвори</Button>
            {pkgDetail?.pkg?.status === "draft" && (
              <Button onClick={() => showConfirm("confirm-pkg", `Потвърди наряд ${pkgDetail.pkg.package_no} с ${pkgDetail.lines.length} реда?`, () => handleSave(`/subcontractor-packages/${pkgDetail.pkg.id}/confirm`, {}))} disabled={saving || !(pkgDetail.lines || []).length} className="bg-emerald-600 hover:bg-emerald-700" data-testid="lines-confirm-pkg-btn"><Check className="w-4 h-4 mr-1" />Потвърди наряда</Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* R169 №4 (FLOW-021 D-02): act of a subcontractor — quantity per package line */}
      <Dialog open={dialog?.type === "new-act"} onOpenChange={() => { setDialog(null); setPkgDetail(null); }}>
        <DialogContent className="sm:max-w-[820px] bg-card border-border max-h-[90vh] overflow-y-auto" data-testid="new-act-dialog">
          <DialogHeader><DialogTitle><FileText className="w-5 h-5 text-primary inline mr-2" />Акт на подизпълнител — {dialog?.pkg?.package_no}</DialogTitle></DialogHeader>
          {(() => {
            const pkgId = dialog?.pkg?.id;
            const draftActs = subActs.filter(a => a.package_id === pkgId && a.status === "draft");
            if (createdAct) {
              return (
                <div className="space-y-3 py-2" data-testid="sub-act-created">
                  <p className="text-sm">Актът <span className="font-mono text-primary">{createdAct.act_no}</span> е записан като чернова: <span className="font-mono">{money(createdAct.certified_total)} €</span>.</p>
                  <p className="text-[11px] text-muted-foreground">След „Потвърди“ количествата се записват в наряда и актът може да се плати.</p>
                  <Button onClick={() => confirmSubAct(createdAct)} disabled={saving} className="bg-emerald-600 hover:bg-emerald-700" data-testid="created-act-confirm-btn"><Check className="w-4 h-4 mr-1" />Потвърди акта</Button>
                </div>
              );
            }
            if (draftActs.length > 0) {
              return (
                <div className="space-y-2 py-2" data-testid="sub-act-draft-pending">
                  <p className="text-sm text-amber-400">Има непотвърден акт по този наряд. Потвърди го, преди да правиш нов — иначе количествата се смятат от стария остатък.</p>
                  {draftActs.map(a => (
                    <div key={a.id} className="flex items-center justify-between p-2 rounded border border-border text-sm">
                      <span><span className="font-mono text-primary">{a.act_no}</span> · {formatDate(a.act_date)} · <span className="font-mono">{money(a.certified_total)} €</span></span>
                      <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => confirmSubAct(a)} disabled={saving} data-testid={`draft-act-confirm-${a.id}`}><Check className="w-3 h-3 mr-1" />Потвърди</Button>
                    </div>
                  ))}
                </div>
              );
            }
            if (pkgDetail?.loading) return <div className="flex justify-center py-6"><Loader2 className="w-6 h-6 animate-spin text-primary" /></div>;
            const lines = pkgDetail?.lines || [];
            const over = lines.filter(l => Number(actQty[l.id]) > Number(l.remaining_qty || 0) + 0.01);
            const total = lines.reduce((s, l) => s + (Number(actQty[l.id]) || 0) * (Number(l.subcontract_unit_price) || 0), 0);
            const any = lines.some(l => Number(actQty[l.id]) > 0);
            return (
              <div className="space-y-3 py-2">
                <div className="rounded-lg border border-border overflow-hidden">
                  <Table>
                    <TableHeader><TableRow className="hover:bg-transparent">
                      <TableHead className="text-[10px] uppercase text-muted-foreground">Дейност</TableHead>
                      <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Възложено</TableHead>
                      <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Актувано</TableHead>
                      <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Остатък</TableHead>
                      <TableHead className="text-[10px] uppercase text-muted-foreground text-right w-[110px]">За този акт</TableHead>
                      <TableHead className="text-[10px] uppercase text-muted-foreground text-right">Сума</TableHead>
                    </TableRow></TableHeader>
                    <TableBody>
                      {lines.length === 0 ? (
                        <TableRow><TableCell colSpan={6} className="text-center py-4 text-muted-foreground">Нарядът няма редове</TableCell></TableRow>
                      ) : lines.map((l, i) => {
                        const isOver = over.includes(l);
                        return (
                          <TableRow key={l.id} data-testid={`act-line-${i}`}>
                            <TableCell className="text-sm">{l.activity_name} <span className="text-xs text-muted-foreground">({l.unit})</span></TableCell>
                            <TableCell className="text-right font-mono text-sm">{qty(l.assigned_qty)}</TableCell>
                            <TableCell className="text-right font-mono text-sm">{qty(l.certified_qty)}</TableCell>
                            <TableCell className="text-right font-mono text-sm">{qty(l.remaining_qty)}</TableCell>
                            <TableCell><Input type="number" step="0.01" min="0" value={actQty[l.id] ?? ""} onChange={e => setActQty({ ...actQty, [l.id]: e.target.value })} disabled={!(Number(l.remaining_qty) > 0)} className={`bg-background h-8 text-sm font-mono text-right ${isOver ? "border-red-500" : ""}`} data-testid={`act-qty-${i}`} /></TableCell>
                            <TableCell className="text-right font-mono text-sm">{money((Number(actQty[l.id]) || 0) * (Number(l.subcontract_unit_price) || 0))}</TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>
                </div>
                {over.length > 0 && <p className="text-[11px] text-red-400" data-testid="act-over-remaining">Количеството надвишава остатъка: {over.map(l => l.activity_name).join(", ")}</p>}
                <div className="grid grid-cols-2 gap-2">
                  <div><Label className="text-xs">Дата</Label><Input type="date" value={form.act_date || ""} onChange={e => setForm({ ...form, act_date: e.target.value })} className="bg-background" /></div>
                  <div><Label className="text-xs">Бележка</Label><Input value={form.notes || ""} onChange={e => setForm({ ...form, notes: e.target.value })} className="bg-background" /></div>
                  <div className="grid grid-cols-2 gap-2 col-span-2">
                    <div><Label className="text-xs">{t("wp12.acts.subRetention")} %</Label><Input type="number" min="0" max="100" step="0.01" value={form.retention_percent ?? ""} onChange={e => setForm({ ...form, retention_percent: e.target.value })} className="bg-background font-mono" data-testid="sub-act-retention" /></div>
                    <div><Label className="text-xs">{t("wp12.acts.retentionDue")}</Label><Input type="date" value={form.retention_due_date || ""} onChange={e => setForm({ ...form, retention_due_date: e.target.value })} className="bg-background" /></div>
                  </div>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-sm">Сума на акта: <span className="font-mono font-bold" data-testid="act-total">{money(total)} €</span></span>
                  <Button onClick={createSubAct} disabled={saving || !any || over.length > 0} data-testid="save-act-btn">{saving ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Check className="w-4 h-4 mr-1" />}Запиши акта</Button>
                </div>
              </div>
            );
          })()}
          <DialogFooter>
            <Button variant="outline" onClick={() => { setDialog(null); setPkgDetail(null); }}>Затвори</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* New Subcontractor Payment */}
      <Dialog open={dialog?.type === "new-pay"} onOpenChange={() => setDialog(null)}>
        <DialogContent className="sm:max-w-[400px] bg-card border-border" data-testid="new-pay-dialog">
          <DialogHeader><DialogTitle><CreditCard className="w-5 h-5 text-emerald-500 inline mr-2" />Плащане</DialogTitle></DialogHeader>
          <div className="space-y-2 py-2">
            <div className="p-2 rounded bg-muted/30 text-sm"><span className="text-muted-foreground">Пакет:</span> <span className="font-mono">{dialog?.pkg?.package_no}</span></div>
            {dialog?.pkg?.advance && <div className="p-2 rounded bg-muted/30 text-xs grid grid-cols-2 gap-1" data-testid="pay-pkg-summary">
              <span className="text-muted-foreground">Удостоверено:</span><span className="font-mono text-right">{money(dialog?.pkg?.certified_total)}</span>
              <span className="text-muted-foreground">Платено:</span><span className="font-mono text-right">{money(dialog?.pkg?.paid_total)}</span>
              <span className="text-muted-foreground">Аванси:</span><span className="font-mono text-right">{money(dialog?.pkg?.advance?.given)}</span>
              <span className="text-muted-foreground">Приспаднато:</span><span className="font-mono text-right">{money(dialog?.pkg?.advance?.deducted)}</span>
              <span className="text-muted-foreground">Остатък аванс:</span><span className="font-mono text-right text-amber-400">{money(dialog?.pkg?.advance?.outstanding)}</span>
            </div>}
            <div><Label className="text-xs">По акт</Label>
              <Select value={form.act_id || "none"} onValueChange={v => setForm({...form, act_id: v === "none" ? "" : v, advance_deducted: v === "none" ? "" : form.advance_deducted})}>
                <SelectTrigger className="bg-background h-9"><SelectValue placeholder="Без акт" /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Без акт</SelectItem>
                  {subActs.filter(a => a.package_id === dialog?.pkg?.id && a.status === "confirmed").map(a => <SelectItem key={a.id} value={a.id}>{a.act_no} ({money(a.certified_total)} €{a.advance_deducted ? `, приспаднат аванс ${money(a.advance_deducted)}` : ""})</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div><Label className="text-xs">Сума (EUR) *</Label><Input type="number" step="0.01" value={form.amount || ""} onChange={e => setForm({...form, amount: e.target.value})} className="bg-background font-mono" /></div>
            {form.act_id && (Number(dialog?.pkg?.advance?.outstanding) || 0) > 0 && (
              <div><Label className="text-xs">Приспаднат аванс (EUR) — остатък {money(dialog?.pkg?.advance?.outstanding)}</Label><Input type="number" step="0.01" min="0" value={form.advance_deducted || ""} onChange={e => setForm({...form, advance_deducted: e.target.value})} className="bg-background font-mono" data-testid="pay-advance-deducted" /></div>
            )}
            <div><Label className="text-xs">От сметка (Каса/Банка)</Label>
              <Select value={form.account_id || ""} onValueChange={v => setForm({...form, account_id: v})}>
                <SelectTrigger className="bg-background h-9"><SelectValue placeholder="Избери сметка…" /></SelectTrigger>
                <SelectContent>
                  {accounts.map(a => <SelectItem key={a.id} value={a.id}>{a.name} ({a.account_type === "Cash" ? "Каса" : "Банка"})</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div><Label className="text-xs">Дата</Label><Input type="date" value={form.payment_date || ""} onChange={e => setForm({...form, payment_date: e.target.value})} className="bg-background" /></div>
            <div><Label className="text-xs">Бележка</Label><Input value={form.notes || ""} onChange={e => setForm({...form, notes: e.target.value})} className="bg-background" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>Отказ</Button>
            <Button onClick={() => {
              const { act_id, advance_deducted, ...rest } = form;
              const deducted = Number(advance_deducted) || 0;
              const payload = { ...rest, amount: Number(form.amount), ...(act_id ? { act_id } : {}), ...(act_id && deducted > 0 ? { advance_deducted: deducted } : {}) };
              showConfirm("pay", deducted > 0 ? `Потвърди плащане ${form.amount} € и приспаднат аванс ${money(deducted)} €?` : `Потвърди плащане ${form.amount} €?`, () => handleSave("/subcontractor-payments", payload));
            }} disabled={saving || !form.amount} className="bg-emerald-600 hover:bg-emerald-700" data-testid="save-pay-btn"><CreditCard className="w-4 h-4 mr-1" />Плати</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* SUB-ADV-01: Advance to a subcontractor (Owner/Accountant, R39) */}
      <Dialog open={dialog?.type === "new-advance"} onOpenChange={() => setDialog(null)}>
        <DialogContent className="sm:max-w-[400px] bg-card border-border" data-testid="new-advance-dialog">
          <DialogHeader><DialogTitle><DollarSign className="w-5 h-5 text-amber-500 inline mr-2" />Аванс към подизпълнител</DialogTitle></DialogHeader>
          <div className="space-y-2 py-2">
            <div className="p-2 rounded bg-muted/30 text-sm"><span className="text-muted-foreground">Пакет:</span> <span className="font-mono">{dialog?.pkg?.package_no}</span> · <span className="text-muted-foreground">Остатък аванс:</span> <span className="font-mono">{money(dialog?.pkg?.advance?.outstanding)}</span></div>
            <p className="text-[11px] text-muted-foreground">Авансът се приспада изрично от следващите актове („Приспаднат аванс“ при плащане).</p>
            <div><Label className="text-xs">Сума (EUR) *</Label><Input type="number" step="0.01" value={form.amount || ""} onChange={e => setForm({...form, amount: e.target.value})} className="bg-background font-mono" data-testid="advance-amount" /></div>
            <div><Label className="text-xs">Причина *</Label><Input value={form.reason || ""} onChange={e => setForm({...form, reason: e.target.value})} maxLength={500} placeholder="Аванс по договор…" className="bg-background" data-testid="advance-reason" /></div>
            <div><Label className="text-xs">От сметка (Каса/Банка)</Label>
              <Select value={form.account_id || ""} onValueChange={v => setForm({...form, account_id: v})}>
                <SelectTrigger className="bg-background h-9"><SelectValue placeholder="Избери сметка…" /></SelectTrigger>
                <SelectContent>
                  {accounts.map(a => <SelectItem key={a.id} value={a.id}>{a.name} ({a.account_type === "Cash" ? "Каса" : "Банка"})</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div><Label className="text-xs">Дата</Label><Input type="date" value={form.advance_date || ""} onChange={e => setForm({...form, advance_date: e.target.value})} className="bg-background" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>Отказ</Button>
            <Button onClick={() => showConfirm("advance", `Потвърди аванс ${form.amount} €?`, () => handleSave(`/subcontractor-packages/${dialog?.pkg?.id}/advances`, { ...form, amount: Number(form.amount) }))} disabled={saving || !form.amount || !(form.reason || "").trim()} className="bg-amber-600 hover:bg-amber-700" data-testid="save-advance-btn"><DollarSign className="w-4 h-4 mr-1" />Дай аванс</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* New Client Act */}
      <Dialog open={dialog?.type === "new-client-act"} onOpenChange={() => setDialog(null)}>
        <DialogContent className="sm:max-w-[400px] bg-card border-border" data-testid="new-client-act-dialog">
          <DialogHeader><DialogTitle><FileText className="w-5 h-5 text-primary inline mr-2" />Нов клиентски акт</DialogTitle></DialogHeader>
          <div className="space-y-2 py-2">
            <div><Label className="text-xs">Оферта *</Label>
              <Select value={form.source_offer_id || ""} onValueChange={v => setForm({...form, source_offer_id: v})}>
                <SelectTrigger className="bg-background"><SelectValue placeholder="Избери оферта" /></SelectTrigger>
                <SelectContent>{acceptedOffers.map(o => <SelectItem key={o.id} value={o.id}>{o.offer_no} ({o.total} €)</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div><Label className="text-xs">% изпълнение</Label><Input type="number" min="0" max="100" value={form.percent || 100} onChange={e => setForm({...form, percent: e.target.value})} className="bg-background font-mono" /></div>
            <div><Label className="text-xs">Дата</Label><Input type="date" value={form.act_date || ""} onChange={e => setForm({...form, act_date: e.target.value})} className="bg-background" /></div>
            {/* RC90 WP-12 (FLOW-004): deduction layers — optional */}
            <p className="text-[11px] text-muted-foreground pt-1">{t("wp12.acts.layers")}</p>
            <div className="grid grid-cols-2 gap-2" data-testid="ca-layers">
              <div><Label className="text-xs">{t("wp12.acts.retentionPercent")}</Label><Input type="number" min="0" max="100" step="0.01" value={form.retention_percent ?? ""} onChange={e => setForm({...form, retention_percent: e.target.value})} className="bg-background font-mono" data-testid="ca-retention" /></div>
              <div><Label className="text-xs">{t("wp12.acts.retentionDue")}</Label><Input type="date" value={form.retention_due_date || ""} onChange={e => setForm({...form, retention_due_date: e.target.value})} className="bg-background" /></div>
              <div><Label className="text-xs">{t("wp12.acts.advanceOffset")}</Label><Input type="number" min="0" step="0.01" value={form.advance_offset_amount ?? ""} onChange={e => setForm({...form, advance_offset_amount: e.target.value})} className="bg-background font-mono" data-testid="ca-advance" /></div>
              <div><Label className="text-xs">{t("wp12.acts.otherDeductions")}</Label><Input type="number" min="0" step="0.01" value={form.other_deductions ?? ""} onChange={e => setForm({...form, other_deductions: e.target.value})} className="bg-background font-mono" /></div>
            </div>
            {Number(form.other_deductions) > 0 && <div><Label className="text-xs">{t("wp12.acts.otherNote")}</Label><Input value={form.other_deductions_note || ""} onChange={e => setForm({...form, other_deductions_note: e.target.value})} className="bg-background" /></div>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>Отказ</Button>
            <Button onClick={() => createClientActFromOffer(form.source_offer_id, { percent: parseFloat(form.percent) || 100, act_date: form.act_date, ...actLayerPayload(form) })} disabled={saving || !form.source_offer_id} data-testid="save-ca-btn"><Check className="w-4 h-4 mr-1" />Създай</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* New Overhead */}
      <Dialog open={dialog?.type === "new-overhead"} onOpenChange={() => setDialog(null)}>
        <DialogContent className="sm:max-w-[400px] bg-card border-border" data-testid="new-oh-dialog">
          <DialogHeader><DialogTitle><DollarSign className="w-5 h-5 text-primary inline mr-2" />Режиен разход</DialogTitle></DialogHeader>
          <div className="space-y-2 py-2">
            <div><Label className="text-xs">Категория</Label><Input value={form.category_name || ""} onChange={e => setForm({...form, category_name: e.target.value})} placeholder="Наем, Комунални..." className="bg-background" /></div>
            <div><Label className="text-xs">Период</Label><Input type="month" value={form.period_key || ""} onChange={e => setForm({...form, period_key: e.target.value})} className="bg-background" /></div>
            <div><Label className="text-xs">Сума (EUR) *</Label><Input type="number" step="0.01" value={form.amount || ""} onChange={e => setForm({...form, amount: e.target.value})} className="bg-background font-mono" /></div>
            <div><Label className="text-xs">Бележка</Label><Input value={form.notes || ""} onChange={e => setForm({...form, notes: e.target.value})} className="bg-background" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>Отказ</Button>
            <Button onClick={() => handleSave("/overhead-snapshots", { ...form, amount: parseFloat(form.amount) || 0 })} disabled={saving || !form.amount} data-testid="save-oh-btn"><Check className="w-4 h-4 mr-1" />Запази</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ═══ CONFIRM DIALOG ═══ */}
      <Dialog open={!!confirmDialog} onOpenChange={() => setConfirmDialog(null)}>
        <DialogContent className="sm:max-w-[350px] bg-card border-border" data-testid="confirm-dialog">
          <DialogHeader><DialogTitle className="flex items-center gap-2"><AlertTriangle className="w-5 h-5 text-amber-500" />Потвърждение</DialogTitle></DialogHeader>
          <p className="text-sm text-foreground py-2">{confirmDialog?.label}</p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmDialog(null)}>Отказ</Button>
            <Button onClick={() => { confirmDialog?.onConfirm(); }} disabled={saving} className="bg-emerald-600 hover:bg-emerald-700" data-testid="confirm-action-btn">
              {saving ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Check className="w-4 h-4 mr-1" />}Потвърди
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
