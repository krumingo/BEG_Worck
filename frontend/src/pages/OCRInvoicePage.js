/**
 * OCRInvoicePage — OCR invoice intake: upload, review, then into the receipts flow.
 * RC90 WP-08 (BOT6-04): the file goes through the shared uploader (File Registry: one file
 * per SHA-256) and the reviewed document becomes a receipt (WP-07) — with lines, a paying
 * way and the four-eyes approval — instead of a loose „pending expense“.
 * Route: /ocr-invoices
 */
import { useState, useEffect, useCallback } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  ScanLine, Loader2, Search, Check, X, FileText, ChevronDown,
} from "lucide-react";
import { toast } from "sonner";
import SmartAutocomplete from "@/components/common/SmartAutocomplete";
import { MediaUploader } from "@/components/media";
import { aiAvailable, intakeFromMedia, readReceipt, receiptFromIntake } from "@/pages/portal/receipts/receiptsApi";
import ReceiptEdit from "@/pages/portal/receipts/ReceiptEdit";

// FIX-SEC-06 (CLAUDE §10): the OCR never invents a currency. When the invoice text shows
// none, the reviewer picks one of these; the approval needs the picked one saved.
export const OCR_CURRENCIES = ["BGN", "EUR"];
export const savedCurrencyOk = (item) =>
  OCR_CURRENCIES.includes((item?.reviewed_data || {}).currency);
/** „20.12.2026“ or „2026-12-20“ → ISO; anything else is left for the person to type. */
export const isoDate = (v) => {
  const s = String(v || "").trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  const m = s.match(/^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$/);
  return m ? `${m[3]}-${m[2].padStart(2, "0")}-${m[1].padStart(2, "0")}` : null;
};
const errText = (err, fallback) => {
  const d = err?.response?.data?.detail;
  return (d && typeof d === "object" ? d.message : d) || fallback;
};

const STATUS_CFG = {
  uploaded: { label: "Качен", color: "bg-slate-100 text-slate-700" },
  processed: { label: "Обработен", color: "bg-blue-50 text-blue-700" },
  reviewed: { label: "Прегледан", color: "bg-amber-50 text-amber-700" },
  approved: { label: "Одобрен", color: "bg-emerald-50 text-emerald-700" },
  rejected: { label: "Отказан", color: "bg-red-50 text-red-700" },
  failed: { label: "Грешка", color: "bg-zinc-100 text-zinc-500" },
};

export default function OCRInvoicePage() {
  const { t } = useTranslation();
  const [items, setItems] = useState([]);
  const [projects, setProjects] = useState([]);
  const [loading, setLoading] = useState(true);
  const [allClients, setAllClients] = useState([]);
  const [fStatus, setFStatus] = useState("");
  const [uploading, setUploading] = useState(false);
  const [receiptId, setReceiptId] = useState(null);   // the document as a receipt, being filled in
  const [uploadProject, setUploadProject] = useState("");

  // Detail/review
  const [selected, setSelected] = useState(null);
  const [showDetail, setShowDetail] = useState(false);
  const [reviewForm, setReviewForm] = useState({});
  const [saving, setSaving] = useState(false);
  const [showRaw, setShowRaw] = useState(false);

  useEffect(() => {
    API.get("/projects").then(r => setProjects(r.data.items || r.data || [])).catch(() => {});
    API.get("/clients?page_size=100").then(r => setAllClients((r.data?.items || r.data || []).map(c => ({ id: c.id, name: c.companyName || c.fullName || c.name || "", eik: c.eik || "" })))).catch(() => {});
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const p = new URLSearchParams();
      if (fStatus) p.append("status", fStatus);
      const res = await API.get(`/ocr-invoice?${p}`);
      // a document taken into the receipts flow lives in „Бонове от хората“
      setItems((res.data.items || []).filter((it) => it.flow !== "receipt"));
    } catch { /* */ }
    finally { setLoading(false); }
  }, [fStatus]);

  useEffect(() => { load(); }, [load]);

  const handleUploaded = async ([file]) => {
    setUploading(true);
    try {
      const intake = await intakeFromMedia(file.id, uploadProject);
      toast.success(t("ocrInvoice.uploaded"));
      load();
      openDetail(intake);
    } catch (err) { toast.error(errText(err, t("common.error"))); }
    finally { setUploading(false); }
  };

  const openDetail = (item) => {
    setSelected(item);
    const d = item.reviewed_data || item.detected_data || {};
    setReviewForm({
      supplier_name: d.supplier_name || "",
      invoice_number: d.invoice_number || "",
      invoice_date: d.invoice_date || "",
      total_amount: d.total_amount || "",
      vat_amount: d.vat_amount || "",
      currency: OCR_CURRENCIES.includes(d.currency) ? d.currency : "",
      notes: d.notes || "",
    });
    setShowDetail(true);
    setShowRaw(false);
  };

  const handleReview = async () => {
    if (!selected) return;
    setSaving(true);
    try {
      const res = await API.put(`/ocr-invoice/${selected.id}/review`, {
        ...reviewForm,
        total_amount: parseFloat(reviewForm.total_amount) || null,
        vat_amount: parseFloat(reviewForm.vat_amount) || null,
      });
      setSelected(res.data);
      toast.success(t("ocrInvoice.reviewed"));
      load();
    } catch (err) { toast.error(errText(err, t("common.error"))); }
    finally { setSaving(false); }
  };

  const handleApprove = async () => {
    if (!selected) return;
    const d = selected.reviewed_data || {};
    setSaving(true);
    try {
      // the reviewed values, said explicitly: the server takes only the detected ones by itself
      const doc = await receiptFromIntake(selected.id, {
        document_type: "invoice", supplier_name: d.supplier_name || null, receipt_no: d.invoice_number || null,
        receipt_date: isoDate(d.invoice_date), currency: d.currency, note: d.notes || null,
      });
      // the lines: read by the AI when it is on, otherwise typed in the next screen
      if (await aiAvailable()) await readReceipt(doc.id).catch(() => null);
      setShowDetail(false);
      setReceiptId(doc.id);
      load();
    } catch (err) { toast.error(errText(err, t("ocrInvoice.currencyRequired"))); }
    finally { setSaving(false); }
  };

  const handleReject = async () => {
    if (!selected) return;
    try {
      await API.put(`/ocr-invoice/${selected.id}/reject`, { reason: "Отказано от потребител" });
      setShowDetail(false);
      toast.success(t("ocrInvoice.rejected"));
      load();
    } catch (err) { toast.error(errText(err, t("common.error"))); }
  };

  return (
    <div className="p-4 md:p-6 space-y-4 max-w-5xl mx-auto" data-testid="ocr-invoice-page">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-lg bg-violet-500/10 flex items-center justify-center"><ScanLine className="w-5 h-5 text-violet-500" /></div>
          <div><h1 className="text-xl font-bold">{t("ocrInvoice.title")}</h1><p className="text-sm text-muted-foreground">{t("ocrInvoice.subtitle")}</p></div>
        </div>
        <div className="flex items-center gap-2">
          <Select value={uploadProject || "none"} onValueChange={v => setUploadProject(v === "none" ? "" : v)}>
            <SelectTrigger className="w-40"><SelectValue placeholder={t("ocrInvoice.project")} /></SelectTrigger>
            <SelectContent><SelectItem value="none">—</SelectItem>{projects.map(p => <SelectItem key={p.id} value={p.id}>{p.code || p.name}</SelectItem>)}</SelectContent>
          </Select>
          <MediaUploader accept="file" capture={false} category="receipt" showList={false} disabled={uploading}
            label={t("ocrInvoice.upload")} onUploaded={handleUploaded} onError={(m) => toast.error(m)} testId="ocr-upload" />
        </div>
      </div>

      <Card><CardContent className="p-4"><div className="flex gap-3">
        <Select value={fStatus || "all"} onValueChange={v => setFStatus(v === "all" ? "" : v)}>
          <SelectTrigger className="w-40"><SelectValue placeholder={t("common.all")} /></SelectTrigger>
          <SelectContent><SelectItem value="all">{t("common.all")}</SelectItem>{Object.entries(STATUS_CFG).map(([k, v]) => <SelectItem key={k} value={k}>{v.label}</SelectItem>)}</SelectContent>
        </Select>
      </div></CardContent></Card>

      <Card><CardContent className="p-0">
        {loading ? <div className="flex items-center justify-center py-12"><Loader2 className="w-6 h-6 animate-spin" /></div> : items.length === 0 ? (
          <div className="text-center py-16 text-muted-foreground"><Search className="w-8 h-8 mx-auto mb-2 opacity-40" /><p className="text-sm">{t("ocrInvoice.noItems")}</p></div>
        ) : (
          <Table><TableHeader><TableRow>
            <TableHead>{t("ocrInvoice.file")}</TableHead><TableHead>{t("ocrInvoice.supplier")}</TableHead>
            <TableHead className="text-right">{t("ocrInvoice.amount")}</TableHead>
            <TableHead>{t("ocrInvoice.confidence")}</TableHead><TableHead>{t("common.status")}</TableHead>
            <TableHead>{t("common.date")}</TableHead>
          </TableRow></TableHeader><TableBody>
            {items.map(it => {
              const st = STATUS_CFG[it.status] || STATUS_CFG.uploaded;
              const d = it.reviewed_data || it.detected_data || {};
              return (
                <TableRow key={it.id} className="cursor-pointer hover:bg-muted/30" onClick={() => openDetail(it)}>
                  <TableCell className="text-sm">{it.file_name || "—"}</TableCell>
                  <TableCell className="text-sm">{d.supplier_name || "—"}</TableCell>
                  <TableCell className="text-right font-mono">{d.total_amount?.toFixed(2) || "—"}</TableCell>
                  <TableCell><Badge variant="outline" className="text-[10px]">{Math.round((it.confidence_score || 0) * 100)}%</Badge></TableCell>
                  <TableCell><Badge className={`text-xs ${st.color}`} variant="outline">{st.label}</Badge></TableCell>
                  <TableCell className="text-xs text-muted-foreground">{new Date(it.created_at).toLocaleDateString("bg-BG")}</TableCell>
                </TableRow>
              );
            })}
          </TableBody></Table>
        )}
      </CardContent></Card>

      {/* Detail / Review Dialog */}
      <Dialog open={showDetail} onOpenChange={setShowDetail}>
        <DialogContent className="max-w-lg max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2"><FileText className="w-5 h-5" />{t("ocrInvoice.review")}</DialogTitle>
            <DialogDescription>{selected?.file_name} | {Math.round((selected?.confidence_score || 0) * 100)}% {t("ocrInvoice.confidence")}</DialogDescription>
          </DialogHeader>
          {selected && (
            <div className="space-y-4">
              {selected.warnings?.length > 0 && (
                <div className="space-y-1">{selected.warnings.map((w, i) => <p key={i} className="text-xs text-amber-400">{w}</p>)}</div>
              )}
              <Badge className={`${STATUS_CFG[selected.status]?.color || ""}`} variant="outline">{STATUS_CFG[selected.status]?.label}</Badge>

              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1"><Label className="text-xs">{t("ocrInvoice.supplierName")}</Label><SmartAutocomplete items={allClients} searchFields={["name","eik"]} displayField="name" value={reviewForm.supplier_name} onChange={v => setReviewForm(f => ({ ...f, supplier_name: v }))} onSelect={c => { if (c) setReviewForm(f => ({ ...f, supplier_name: c.name })); }} placeholder="Търси доставчик..." /></div>
                <div className="space-y-1"><Label className="text-xs">{t("ocrInvoice.invoiceNumber")}</Label><Input value={reviewForm.invoice_number} onChange={e => setReviewForm(f => ({ ...f, invoice_number: e.target.value }))} /></div>
                <div className="space-y-1"><Label className="text-xs">{t("ocrInvoice.invoiceDate")}</Label><Input value={reviewForm.invoice_date} onChange={e => setReviewForm(f => ({ ...f, invoice_date: e.target.value }))} /></div>
                <div className="space-y-1"><Label className="text-xs">{t("ocrInvoice.totalAmount")}</Label><Input type="number" value={reviewForm.total_amount} onChange={e => setReviewForm(f => ({ ...f, total_amount: e.target.value }))} /></div>
                <div className="space-y-1"><Label className="text-xs">{t("ocrInvoice.vatAmount")}</Label><Input type="number" value={reviewForm.vat_amount} onChange={e => setReviewForm(f => ({ ...f, vat_amount: e.target.value }))} /></div>
                <div className="space-y-1">
                  <Label className="text-xs" htmlFor="ocr-currency">{t("ocrInvoice.currency")}</Label>
                  <select id="ocr-currency" data-testid="ocr-currency"
                    className={`flex h-9 w-full rounded-md border bg-transparent px-3 py-1 text-sm ${reviewForm.currency ? "border-input" : "border-red-500"}`}
                    value={reviewForm.currency || ""}
                    onChange={e => setReviewForm(f => ({ ...f, currency: e.target.value }))}>
                    <option value="">{t("ocrInvoice.pickCurrency")}</option>
                    {OCR_CURRENCIES.map(c => <option key={c} value={c}>{c === "EUR" ? "EUR (€)" : "BGN (лв.)"}</option>)}
                  </select>
                  {!reviewForm.currency && <p className="text-[11px] text-red-500" data-testid="ocr-currency-missing">{t("ocrInvoice.currencyMissing")}</p>}
                </div>
              </div>
              <div className="space-y-1"><Label className="text-xs">{t("ocrInvoice.notes")}</Label><Input value={reviewForm.notes} onChange={e => setReviewForm(f => ({ ...f, notes: e.target.value }))} /></div>

              <button onClick={() => setShowRaw(!showRaw)} className="text-xs text-muted-foreground hover:text-foreground flex items-center gap-1">
                <ChevronDown className="w-3 h-3" /> {t("ocrInvoice.rawText")}
              </button>
              {showRaw && <pre className="text-[10px] bg-muted/10 p-2 rounded max-h-[150px] overflow-auto whitespace-pre-wrap">{(selected.detected_data || {}).raw_text || "—"}</pre>}
            </div>
          )}
          <DialogFooter className="gap-2">
            {selected?.status !== "approved" && selected?.status !== "rejected" && (
              <>
                <Button variant="destructive" size="sm" onClick={handleReject}><X className="w-4 h-4 mr-1" />{t("ocrInvoice.reject")}</Button>
                <Button variant="outline" size="sm" onClick={handleReview} disabled={saving}>{saving && <Loader2 className="w-4 h-4 mr-1 animate-spin" />}{t("ocrInvoice.saveReview")}</Button>
                {selected?.status === "reviewed" && (
                  <Button size="sm" onClick={handleApprove} data-testid="ocr-approve"
                    disabled={saving || !savedCurrencyOk(selected) || reviewForm.currency !== selected.reviewed_data.currency}
                    title={savedCurrencyOk(selected) ? undefined : t("ocrInvoice.currencyRequired")}>
                    <Check className="w-4 h-4 mr-1" />{t("wp08.toReceipt")}
                  </Button>
                )}
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {receiptId && <ReceiptEdit receiptId={receiptId} onBack={() => setReceiptId(null)} onSaved={() => { setReceiptId(null); load(); }} />}
    </div>
  );
}
