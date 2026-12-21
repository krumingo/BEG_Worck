import { useEffect, useState, useCallback } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import API from "@/lib/api";
import ItemPicker from "@/components/ItemPicker";
import { useTranslation } from "react-i18next";
import { createIdempotencyHolder, idempotencyHeaders, apiErrorText } from "@/lib/idempotency";
import { formatDate, formatCurrency } from "@/lib/i18nUtils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { ITEMS_URL } from "@/lib/portal/deliveries";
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
  Package, FileText, Plus, Loader2, Trash2, Search, Upload, Eye,
  ClipboardList, Warehouse, ArrowRight, Check, ExternalLink,
} from "lucide-react";

// RC90 WP-05 (Р181, Р186): the request statuses; labels from i18n/parts/wp-05.*.json
const REQ_STATUS_KEYS = ["draft", "submitted", "wait", "approved", "in_progress", "part", "done", "rejected", "partially_fulfilled", "fulfilled", "cancelled"];
const REQ_COLORS = { draft: "bg-gray-500/20 text-gray-400", submitted: "bg-blue-500/20 text-blue-400", wait: "bg-blue-500/20 text-blue-400", approved: "bg-violet-500/20 text-violet-400", in_progress: "bg-amber-500/20 text-amber-400", part: "bg-orange-500/20 text-orange-400", done: "bg-emerald-500/20 text-emerald-400", rejected: "bg-red-500/20 text-red-400", partially_fulfilled: "bg-amber-500/20 text-amber-400", fulfilled: "bg-emerald-500/20 text-emerald-400", cancelled: "bg-red-500/20 text-red-400" };
const decisionKeys = createIdempotencyHolder();
// RC90 (BOT2-01): the articles of the nomenclature, for the choice at approval
const searchItems = (q) => API.get(ITEMS_URL, { params: { q } }).then((r) => r.data);
const INV_STATUS = { uploaded: "Качена", reviewed: "Прегледана", posted_to_warehouse: "В склада" };
const INV_COLORS = { uploaded: "bg-blue-500/20 text-blue-400", reviewed: "bg-amber-500/20 text-amber-400", posted_to_warehouse: "bg-emerald-500/20 text-emerald-400" };

export default function ProcurementPage() {
  const navigate = useNavigate();
  const { user } = useAuth();
  const { t } = useTranslation();
  const reqStatus = (st) => (REQ_STATUS_KEYS.includes(st) ? t(`wp05.status.${st}`) : st);
  const isDecider = ["Owner", "Admin"].includes(user?.role);
  const [warehouses, setWarehouses] = useState([]);
  const [drivers, setDrivers] = useState([]);
  const [decideReq, setDecideReq] = useState(null);
  const [decideForm, setDecideForm] = useState({ source: "warehouse", warehouse_id: "", supplier_id: "", supplier_name: "", delivery_mode: "pool", driver_id: "", items: {}, reason: "" });
  const [deciding, setDeciding] = useState(false);
  const [decideError, setDecideError] = useState("");
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = searchParams.get("tab") || "requests";
  const [requests, setRequests] = useState([]);
  const [invoices, setInvoices] = useState([]);
  const [projects, setProjects] = useState([]);
  const [counterparties, setCounterparties] = useState([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");

  // Dialogs
  const [invDialogOpen, setInvDialogOpen] = useState(false);
  const [invForm, setInvForm] = useState({ supplier_name: "", invoice_number: "", invoice_date: new Date().toISOString().split("T")[0], project_id: "", purchased_by: "", notes: "" });
  const [saving, setSaving] = useState(false);

  // Review dialog
  const [reviewOpen, setReviewOpen] = useState(false);
  const [reviewInv, setReviewInv] = useState(null);
  const [reviewLines, setReviewLines] = useState([]);
  const [posting, setPosting] = useState(false);

  const fetchData = useCallback(async () => {
    setLoading(true);
    try {
      const [reqRes, invRes, projRes, cpRes] = await Promise.all([
        API.get("/material-requests"),
        API.get("/supplier-invoices"),
        API.get("/projects"),
        API.get("/counterparties").catch(() => ({ data: [] })),
      ]);
      setRequests(reqRes.data);
      setInvoices(invRes.data);
      setProjects(projRes.data);
      setCounterparties(cpRes.data?.items || cpRes.data || []);
    } catch (err) { console.error(err); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { fetchData(); }, [fetchData]);

  // RC90 WP-05 (Р186): Owner/Admin approve (where from, who brings it) or reject with a reason
  const openDecide = async (r) => {
    setDecideError("");
    setDecideReq(r);
    const items = {};
    (r.lines || []).forEach((ln) => { items[ln.id] = ln.item_id || ""; });
    setDecideForm({ source: "warehouse", warehouse_id: "", supplier_id: "", supplier_name: "", delivery_mode: "pool", driver_id: "", items, reason: "" });
    if (!warehouses.length) {
      const [wh, us] = await Promise.all([
        API.get("/warehouses").catch(() => ({ data: [] })),
        API.get("/users").catch(() => ({ data: [] })),
      ]);
      setWarehouses(wh.data?.items || wh.data || []);
      const list = us.data?.items || us.data || [];
      setDrivers(list.filter((u) => u.role === "Driver"));
    }
  };

  // every line needs its article before the approval (the server refuses it otherwise)
  const itemsReady = (decideReq?.lines || []).every((ln) => decideForm.items[ln.id]);

  const sendDecision = async (kind) => {
    if (!decideReq) return;
    const f = decideForm;
    const body = kind === "reject" ? { reason: f.reason } : {
      source: f.source === "warehouse" ? { type: "warehouse", warehouse_id: f.warehouse_id }
        : { type: "supplier", supplier_id: f.supplier_id || null, supplier_name: f.supplier_name },
      delivery_mode: f.delivery_mode,
      driver_id: f.delivery_mode === "driver" ? f.driver_id : null,
      items: f.items,
    };
    const url = `/material-requests/${decideReq.id}/${kind}`;
    setDeciding(true);
    setDecideError("");
    try {
      await API.post(url, body, idempotencyHeaders(decisionKeys.keyFor(url, body)));
      decisionKeys.done();
      setDecideReq(null);
      fetchData();
    } catch (err) {
      if (err.response) decisionKeys.done();
      setDecideError(apiErrorText(err, t("wp05.decide.error")));
    } finally { setDeciding(false); }
  };

  // Create supplier invoice
  const handleCreateInvoice = async () => {
    if (!invForm.invoice_number.trim()) return;
    setSaving(true);
    try {
      const res = await API.post("/supplier-invoices", invForm);
      setInvDialogOpen(false);
      // Open review for new invoice
      openReview(res.data);
      fetchData();
    } catch (err) { alert(err.response?.data?.detail || "Грешка"); }
    finally { setSaving(false); }
  };

  // Open review for invoice
  const openReview = async (inv) => {
    if (typeof inv === "string") {
      const res = await API.get(`/supplier-invoices/${inv}`);
      inv = res.data;
    }
    setReviewInv(inv);
    setReviewLines(inv.lines?.length > 0 ? inv.lines : [{ id: Date.now().toString(), material_name: "", qty: 1, unit: "бр", unit_price: 0, discount_percent: 0 }]);
    setReviewOpen(true);
  };

  // Save review
  const saveReview = async () => {
    if (!reviewInv) return;
    setSaving(true);
    try {
      await API.put(`/supplier-invoices/${reviewInv.id}`, { lines: reviewLines, status: "reviewed" });
      setReviewOpen(false);
      fetchData();
    } catch (err) { alert(err.response?.data?.detail || "Грешка"); }
    finally { setSaving(false); }
  };

  // CODEX C11.9 — the invoice-to-warehouse post has been retired here
  // in favor of the canonical warehouse page. v6 §4.6 requires full
  // typed invoice allocation with Σ(qty) and Σ(value) line-sum
  // constraints and double-post protection; posting one supplier
  // receipt per invoice line with a client-derived price bypasses
  // that contract. The button now opens the canonical warehouse page
  // with the invoice preselected for proper per-destination
  // acceptance under Rule B.
  const postToWarehouse = async (invId) => {
    const inv = invoices.find((i) => i.id === invId);
    if (!inv) { alert("Фактурата не е намерена"); return; }
    const explanation =
      "Приемането в склад минава през каноничния склад (FLOW-009 §4.6).\n\n" +
      "Отворете каноничната страница и за всеки ред на фактурата запишете " +
      "приемане към съответната дестинация (склад / обект). Директното " +
      "посткване от тази страница е спряно, защото не покрива правилата за " +
      "типизирана алокация и двойно постване.";
    if (window.confirm(`${explanation}\n\nДа отворя каноничната страница?`)) {
      try {
        const url = `/warehouse/canonical?invoice_id=${encodeURIComponent(inv.id)}`;
        window.open(url, "_blank", "noopener");
      } catch (err) {
        alert(err?.message || "Грешка при отваряне");
      }
    }
  };

  // Review line helpers
  const addReviewLine = () => setReviewLines([...reviewLines, { id: Date.now().toString(), material_name: "", qty: 1, unit: "бр", unit_price: 0, discount_percent: 0 }]);
  const removeReviewLine = (i) => setReviewLines(reviewLines.filter((_, idx) => idx !== i));
  const updateReviewLine = (i, f, v) => { const u = [...reviewLines]; u[i] = { ...u[i], [f]: v }; setReviewLines(u); };

  const filteredReqs = search ? requests.filter(r => r.request_number?.toLowerCase().includes(search.toLowerCase()) || r.project_code?.toLowerCase().includes(search.toLowerCase())) : requests;
  const filteredInvs = search ? invoices.filter(r => r.invoice_number?.toLowerCase().includes(search.toLowerCase()) || r.supplier_name?.toLowerCase().includes(search.toLowerCase())) : invoices;

  if (loading) return <div className="flex items-center justify-center h-64"><Loader2 className="w-8 h-8 animate-spin text-primary" /></div>;

  return (
    <div className="p-6 max-w-[1400px]" data-testid="procurement-page">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold text-foreground flex items-center gap-2"><Package className="w-6 h-6 text-amber-500" /> Снабдяване</h1>
          <p className="text-sm text-muted-foreground mt-1">Заявки за материали, входящи фактури и складов прием</p>
        </div>
        <div className="flex gap-2">
          <Button onClick={() => { setInvForm({ supplier_name: "", invoice_number: "", invoice_date: new Date().toISOString().split("T")[0], project_id: "", purchased_by: "", notes: "" }); setInvDialogOpen(true); }} data-testid="new-invoice-btn">
            <Plus className="w-4 h-4 mr-1" /> Входяща фактура
          </Button>
        </div>
      </div>

      <div className="relative max-w-[300px] mb-4">
        <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground" />
        <Input placeholder="Търсене..." value={search} onChange={e => setSearch(e.target.value)} className="pl-9 bg-card" />
      </div>

      <Tabs value={tab} onValueChange={v => setSearchParams({ tab: v })}>
        <TabsList className="mb-4">
          <TabsTrigger value="requests" data-testid="tab-requests"><ClipboardList className="w-4 h-4 mr-1" /> Заявки ({requests.length})</TabsTrigger>
          <TabsTrigger value="invoices" data-testid="tab-invoices"><FileText className="w-4 h-4 mr-1" /> Входящи фактури ({invoices.length})</TabsTrigger>
        </TabsList>

        {/* Material Requests Tab */}
        <TabsContent value="requests">
          <div className="rounded-xl border border-border bg-card overflow-hidden" data-testid="requests-table">
            <Table>
              <TableHeader><TableRow className="hover:bg-transparent">
                <TableHead className="text-xs uppercase text-muted-foreground">Номер</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Проект</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Етап</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Редове</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Нужна дата</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Статус</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Дата</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">{t("wp05.col.decision")}</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {filteredReqs.length === 0 ? (
                  <TableRow><TableCell colSpan={8} className="text-center py-12 text-muted-foreground"><ClipboardList className="w-10 h-10 mx-auto mb-3 opacity-30" /><p>Няма заявки</p></TableCell></TableRow>
                ) : filteredReqs.map(r => (
                  <TableRow key={r.id} className="cursor-pointer hover:bg-muted/30" data-testid={`req-row-${r.id}`}>
                    <TableCell className="font-mono text-sm text-primary">{r.request_number}</TableCell>
                    <TableCell className="text-sm">{r.project_code} {r.project_name}</TableCell>
                    <TableCell className="text-sm text-muted-foreground">{r.stage_name || "—"}</TableCell>
                    <TableCell className="text-sm font-mono">{r.lines?.length || 0}</TableCell>
                    <TableCell className="text-sm text-muted-foreground">{r.needed_date ? formatDate(r.needed_date) : "—"}</TableCell>
                    <TableCell>
                      <Badge variant="outline" className={`text-[10px] ${REQ_COLORS[r.status] || ""}`}>{reqStatus(r.status)}</Badge>
                      {r.summary?.untaken > 0 && <div className="text-[10px] text-amber-400 mt-1">⚠ {t("wp05.warn.untaken", { n: r.summary.untaken })}</div>}
                      {r.summary?.open_rests > 0 && <div className="text-[10px] text-orange-400 mt-1">↻ {t("wp05.warn.rests", { n: r.summary.open_rests })}</div>}
                      {r.summary?.open_claims > 0 && <div className="text-[10px] text-red-400 mt-1">💥 {t("wp05.warn.claims", { n: r.summary.open_claims })}</div>}
                      {r.status === "rejected" && r.rejected_reason && <div className="text-[10px] text-muted-foreground mt-1">{r.rejected_reason}</div>}
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">{formatDate(r.created_at)}</TableCell>
                    <TableCell>
                      {isDecider && ["wait", "submitted"].includes(r.status) && (
                        <Button size="sm" variant="outline" onClick={(e) => { e.stopPropagation(); openDecide(r); }} data-testid={`req-decide-${r.id}`}>
                          {t("wp05.decide.open")}
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </TabsContent>

        {/* Supplier Invoices Tab */}
        <TabsContent value="invoices">
          <div className="rounded-xl border border-border bg-card overflow-hidden" data-testid="invoices-table">
            <Table>
              <TableHeader><TableRow className="hover:bg-transparent">
                <TableHead className="text-xs uppercase text-muted-foreground">Фактура №</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Доставчик</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Проект</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Дата</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground text-right">Сума</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Документ</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground">Статус</TableHead>
                <TableHead className="text-xs uppercase text-muted-foreground text-right">Действия</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {filteredInvs.length === 0 ? (
                  <TableRow><TableCell colSpan={8} className="text-center py-12 text-muted-foreground"><FileText className="w-10 h-10 mx-auto mb-3 opacity-30" /><p>Няма входящи фактури</p></TableCell></TableRow>
                ) : filteredInvs.map(inv => (
                  <TableRow key={inv.id} className="hover:bg-muted/30" data-testid={`inv-row-${inv.id}`}>
                    <TableCell className="font-mono text-sm text-primary">{inv.invoice_number}</TableCell>
                    <TableCell className="text-sm">{inv.supplier_name || "—"}</TableCell>
                    <TableCell className="text-sm text-muted-foreground">{inv.project_code || "—"}</TableCell>
                    <TableCell className="text-sm text-muted-foreground">{formatDate(inv.invoice_date)}</TableCell>
                    <TableCell className="text-right font-mono text-sm">{inv.total > 0 ? formatCurrency(inv.total, "EUR") : "—"}</TableCell>
                    <TableCell>
                      {inv.original_file_url ? (
                        <Button variant="ghost" size="sm" onClick={() => window.open(inv.original_file_url, '_blank')} className="text-xs text-primary"><Eye className="w-3 h-3 mr-1" /> Документ</Button>
                      ) : <span className="text-xs text-muted-foreground">—</span>}
                    </TableCell>
                    <TableCell><Badge variant="outline" className={`text-[10px] ${INV_COLORS[inv.status] || ""}`}>{INV_STATUS[inv.status] || inv.status}</Badge></TableCell>
                    <TableCell className="text-right">
                      <div className="flex items-center justify-end gap-1">
                        {inv.status !== "posted_to_warehouse" && (
                          <Button variant="ghost" size="sm" onClick={() => openReview(inv.id)} data-testid={`review-btn-${inv.id}`}><Eye className="w-4 h-4" /></Button>
                        )}
                        {inv.status === "reviewed" && (
                          <Button variant="ghost" size="sm" onClick={() => postToWarehouse(inv.id)} className="text-emerald-400" data-testid={`post-btn-${inv.id}`}><Warehouse className="w-4 h-4" /></Button>
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </TabsContent>
      </Tabs>

      {/* New Invoice Dialog */}
      <Dialog open={invDialogOpen} onOpenChange={setInvDialogOpen}>
        <DialogContent className="sm:max-w-[500px] bg-card border-border" data-testid="new-invoice-dialog">
          <DialogHeader><DialogTitle className="flex items-center gap-2"><FileText className="w-5 h-5 text-primary" /> Нова входяща фактура</DialogTitle></DialogHeader>
          <div className="space-y-3 py-2">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1"><Label>Фактура № *</Label><Input value={invForm.invoice_number} onChange={e => setInvForm({...invForm, invoice_number: e.target.value})} className="bg-background font-mono" data-testid="inv-number" /></div>
              <div className="space-y-1"><Label>Дата *</Label><Input type="date" value={invForm.invoice_date} onChange={e => setInvForm({...invForm, invoice_date: e.target.value})} className="bg-background" /></div>
            </div>
            <div className="space-y-1"><Label>Доставчик</Label><Input value={invForm.supplier_name} onChange={e => setInvForm({...invForm, supplier_name: e.target.value})} placeholder="Име на доставчик" className="bg-background" data-testid="inv-supplier" /></div>
            <div className="space-y-1">
              <Label>Проект</Label>
              <Select value={invForm.project_id || "none"} onValueChange={v => setInvForm({...invForm, project_id: v === "none" ? "" : v})}>
                <SelectTrigger className="bg-background"><SelectValue placeholder="Без проект" /></SelectTrigger>
                <SelectContent><SelectItem value="none">Без проект</SelectItem>{projects.map(p => <SelectItem key={p.id} value={p.id}>{p.code} - {p.name}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div className="space-y-1"><Label>Купил</Label><Input value={invForm.purchased_by} onChange={e => setInvForm({...invForm, purchased_by: e.target.value})} placeholder="Име на купуващия" className="bg-background" /></div>
            <div className="space-y-1"><Label>Бележки</Label><Textarea value={invForm.notes} onChange={e => setInvForm({...invForm, notes: e.target.value})} className="bg-background min-h-[50px]" /></div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setInvDialogOpen(false)}>Затвори</Button>
            <Button onClick={handleCreateInvoice} disabled={saving || !invForm.invoice_number.trim()} data-testid="save-invoice-btn">{saving ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Plus className="w-4 h-4 mr-1" />} Създай</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Review/Correction Dialog */}
      <Dialog open={reviewOpen} onOpenChange={setReviewOpen}>
        <DialogContent className="sm:max-w-[800px] bg-card border-border max-h-[90vh] overflow-y-auto" data-testid="review-dialog">
          <DialogHeader><DialogTitle className="flex items-center gap-2"><Eye className="w-5 h-5 text-amber-500" /> Преглед: {reviewInv?.invoice_number}</DialogTitle></DialogHeader>
          {reviewInv && (
            <div className="space-y-4 py-2">
              {/* Header info */}
              <div className="grid grid-cols-3 gap-3 text-sm p-3 rounded-lg bg-muted/30 border border-border">
                <div><span className="text-muted-foreground">Доставчик:</span> <span className="text-foreground">{reviewInv.supplier_name || "—"}</span></div>
                <div><span className="text-muted-foreground">Дата:</span> <span className="text-foreground">{reviewInv.invoice_date}</span></div>
                <div><span className="text-muted-foreground">Купил:</span> <span className="text-foreground">{reviewInv.purchased_by || "—"}</span></div>
              </div>

              {reviewInv.original_file_url && (
                <Button variant="outline" size="sm" onClick={() => window.open(reviewInv.original_file_url, '_blank')} className="text-primary"><ExternalLink className="w-4 h-4 mr-1" /> Оригинален документ</Button>
              )}

              {/* Lines */}
              <div>
                <div className="flex items-center justify-between mb-2">
                  <Label className="text-sm font-medium">Редове</Label>
                  <Button size="sm" variant="outline" onClick={addReviewLine}><Plus className="w-3 h-3 mr-1" /> Добави</Button>
                </div>
                <div className="space-y-2">
                  {reviewLines.map((line, i) => {
                    const qty = parseFloat(line.qty) || 0;
                    const up = parseFloat(line.unit_price) || 0;
                    const disc = parseFloat(line.discount_percent) || 0;
                    const finalUp = up * (1 - disc / 100);
                    const total = qty * finalUp;
                    return (
                      <div key={line.id || i} className="grid grid-cols-12 gap-2 items-end p-2 rounded bg-muted/20 border border-border" data-testid={`review-line-${i}`}>
                        <div className="col-span-3"><Input value={line.material_name} onChange={e => updateReviewLine(i, "material_name", e.target.value)} placeholder="Материал" className="bg-background text-sm h-8" /></div>
                        <div className="col-span-1"><Input type="number" value={line.qty} onChange={e => updateReviewLine(i, "qty", e.target.value)} className="bg-background text-sm h-8 font-mono" /></div>
                        <div className="col-span-1"><Input value={line.unit} onChange={e => updateReviewLine(i, "unit", e.target.value)} className="bg-background text-sm h-8" /></div>
                        <div className="col-span-1"><Input value={line.dimension_spec || ""} onChange={e => updateReviewLine(i, "dimension_spec", e.target.value)} placeholder="Разм." className="bg-background text-sm h-8" /></div>
                        <div className="col-span-2"><Input type="number" step="0.01" value={line.unit_price} onChange={e => updateReviewLine(i, "unit_price", e.target.value)} placeholder="Цена" className="bg-background text-sm h-8 font-mono" /></div>
                        <div className="col-span-1"><Input type="number" step="0.1" value={line.discount_percent} onChange={e => updateReviewLine(i, "discount_percent", e.target.value)} placeholder="%" className="bg-background text-sm h-8 font-mono" /></div>
                        <div className="col-span-2 flex items-center gap-1">
                          <span className="font-mono text-sm text-foreground">{formatCurrency(total)}</span>
                          <Button variant="ghost" size="sm" onClick={() => removeReviewLine(i)} className="text-destructive h-7 w-7 p-0"><Trash2 className="w-3 h-3" /></Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
                <div className="text-right mt-2 font-mono text-sm">
                  Общо: <span className="font-bold text-primary">{formatCurrency(reviewLines.reduce((s, l) => s + (parseFloat(l.qty) || 0) * ((parseFloat(l.unit_price) || 0) * (1 - (parseFloat(l.discount_percent) || 0) / 100)), 0))}</span>
                </div>
              </div>
            </div>
          )}
          <DialogFooter className="flex-col sm:flex-row gap-2">
            <Button variant="outline" onClick={() => setReviewOpen(false)}>Затвори</Button>
            <Button onClick={saveReview} disabled={saving} data-testid="save-review-btn">{saving ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Check className="w-4 h-4 mr-1" />} Запази преглед</Button>
            {reviewInv?.status === "reviewed" && (
              <Button onClick={() => postToWarehouse(reviewInv.id)} disabled={posting} className="bg-emerald-600 hover:bg-emerald-700" data-testid="post-warehouse-btn">
                {posting ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Warehouse className="w-4 h-4 mr-1" />} Приеми в склад
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* RC90 WP-05 (Р186): approve / reject a request */}
      <Dialog open={!!decideReq} onOpenChange={(o) => { if (!o) setDecideReq(null); }}>
        <DialogContent className="max-w-lg max-h-[90vh] overflow-y-auto" data-testid="req-decide-dialog">
          <DialogHeader><DialogTitle>{t("wp05.decide.title", { number: decideReq?.request_number || "" })}</DialogTitle></DialogHeader>
          {decideReq && (
            <div className="space-y-3 text-sm">
              <div className="space-y-3">
                <Label>{t("wp05.decide.item_id")}</Label>
                {(decideReq.lines || []).map((ln) => (
                  <div key={ln.id} className="space-y-1" data-testid={`decide-line-${ln.id}`}>
                    <span className="block">{ln.material_name} — {ln.qty_requested} {ln.unit}</span>
                    <ItemPicker key={`${decideReq.id}-${ln.id}`} lineId={ln.id} name={ln.material_name} itemId={ln.item_id} search={searchItems}
                      onPick={(item) => setDecideForm((f) => ({ ...f, items: { ...f.items, [ln.id]: item.id } }))} />
                  </div>
                ))}
              </div>
              <div>
                <Label>{t("wp05.decide.source")}</Label>
                <Select value={decideForm.source} onValueChange={(v) => setDecideForm((f) => ({ ...f, source: v }))}>
                  <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="warehouse">{t("wp05.decide.source_warehouse")}</SelectItem>
                    <SelectItem value="supplier">{t("wp05.decide.source_supplier")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              {decideForm.source === "warehouse" ? (
                <Select value={decideForm.warehouse_id} onValueChange={(v) => setDecideForm((f) => ({ ...f, warehouse_id: v }))}>
                  <SelectTrigger className="h-8"><SelectValue placeholder={t("wp05.decide.warehouse")} /></SelectTrigger>
                  <SelectContent>{warehouses.map((w) => <SelectItem key={w.id} value={w.id}>{w.name || w.id}</SelectItem>)}</SelectContent>
                </Select>
              ) : (
                <Select value={decideForm.supplier_id} onValueChange={(v) => setDecideForm((f) => ({ ...f, supplier_id: v }))}>
                  <SelectTrigger className="h-8"><SelectValue placeholder={t("wp05.decide.supplier")} /></SelectTrigger>
                  <SelectContent>{counterparties.map((c) => <SelectItem key={c.id} value={c.id}>{c.name}</SelectItem>)}</SelectContent>
                </Select>
              )}
              <div>
                <Label>{t("wp05.decide.who")}</Label>
                <Select value={decideForm.delivery_mode} onValueChange={(v) => setDecideForm((f) => ({ ...f, delivery_mode: v }))}>
                  <SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="pool">{t("wp05.decide.mode_pool")}</SelectItem>
                    <SelectItem value="driver">{t("wp05.decide.mode_driver")}</SelectItem>
                    <SelectItem value="technician_self">{t("wp05.decide.mode_self")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              {decideForm.delivery_mode === "driver" && (
                <Select value={decideForm.driver_id} onValueChange={(v) => setDecideForm((f) => ({ ...f, driver_id: v }))}>
                  <SelectTrigger className="h-8"><SelectValue placeholder={t("wp05.decide.driver")} /></SelectTrigger>
                  <SelectContent>{drivers.map((d) => <SelectItem key={d.id} value={d.id}>{[d.first_name, d.last_name].filter(Boolean).join(" ") || d.email}</SelectItem>)}</SelectContent>
                </Select>
              )}
              <div>
                <Label>{t("wp05.decide.reason")}</Label>
                <Textarea rows={2} value={decideForm.reason} onChange={(e) => setDecideForm((f) => ({ ...f, reason: e.target.value }))} placeholder={t("wp05.decide.reason_hint")} />
              </div>
              {decideError && <p className="text-xs text-red-400" data-testid="req-decide-error">{decideError}</p>}
            </div>
          )}
          <DialogFooter className="gap-2">
            <Button variant="outline" disabled={deciding || !decideForm.reason.trim()} onClick={() => sendDecision("reject")} data-testid="req-reject-btn">{t("wp05.decide.reject")}</Button>
            <Button disabled={deciding || !itemsReady} onClick={() => sendDecision("approve")} data-testid="req-approve-btn">
              {deciding ? <Loader2 className="w-4 h-4 animate-spin" /> : <Check className="w-4 h-4 mr-1" />}{t("wp05.decide.approve")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
