/**
 * PayslipDialog — the worker's payment slip from a Pay Run.
 *
 * RC90 WP-04: reads the one slip record, GET /payment-slips/{id} (the old /payslip/{batch}/{worker}
 * endpoint does not exist). Pass `slipId`, or an already loaded `slip`.
 * Shows: period, days/hours (normal / overtime / downtime), the frozen rate (Р158), earned,
 * bonuses and deductions (incl. the bonus kind, FLOW-028), previously paid / paid now /
 * remaining, the whole-euro roundup (Р115), the report lines and the paid status + account.
 */
import { useState, useEffect } from "react";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { FileText, Loader2, Check } from "lucide-react";

const money = (v) => (Number(v) || 0).toFixed(2);

export function adjustmentLabel(t, a) {
  if (a.type === "bonus") {
    if (a.bonus_kind && a.bonus_kind !== "general") return t(`wp04.bonusKind.${a.bonus_kind}`);
    return t("payslip.adjBonus");
  }
  const known = {
    deduction: "payslip.adjDeduction", loan: "payslip.adjLoan", rent: "payslip.adjRent",
    fine: "payslip.adjFine", advance: "wp04.adj.advance", loan_repayment: "wp04.adj.loan_repayment",
    manual_correction: "wp04.adj.manual_correction",
  };
  return known[a.type] ? t(known[a.type]) : a.type;
}

export default function PayslipDialog({ open, onClose, slipId, slip }) {
  const { t } = useTranslation();
  const [data, setData] = useState(slip || null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const id = slipId || slip?.id;

  useEffect(() => {
    if (!open || !id) { setData(slip || null); setError(null); return; }
    let live = true;
    setLoading(true);
    setError(null);
    API.get(`/payment-slips/${id}`)
      .then((r) => { if (live) setData(r.data); })
      .catch((e) => { if (live) { setData(null); setError(e?.response?.status === 404 ? "notFound" : "failed"); } })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [open, id]); // eslint-disable-line react-hooks/exhaustive-deps

  const s = data || {};
  const paid = s.status === "paid";
  const adjustments = Array.isArray(s.adjustments) ? s.adjustments : [];
  const lines = Array.isArray(s.report_lines) ? s.report_lines : [];

  return (
    <Dialog open={open} onOpenChange={onClose}>
      <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto" data-testid="payslip-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <FileText className="w-4 h-4" /> {t("payslip.title")}
            {s.slip_number && <span className="text-xs font-mono text-muted-foreground">{s.slip_number}</span>}
          </DialogTitle>
        </DialogHeader>

        {loading ? (
          <div className="flex justify-center py-12"><Loader2 className="w-6 h-6 animate-spin" /></div>
        ) : !data ? (
          <div className="text-center py-12 text-muted-foreground" data-testid="payslip-empty">
            {error === "notFound" ? t("wp04.slip.notFound") : error ? t("wp04.slip.loadFailed") : t("payslip.noData")}
          </div>
        ) : (
          <div className="space-y-4">
            <div className="flex items-center justify-between p-3 rounded-lg bg-muted/30">
              <div>
                <p className="font-semibold" data-testid="payslip-worker">{s.first_name} {s.last_name}</p>
                <p className="text-xs text-muted-foreground">
                  {s.position || "—"} | {s.pay_type || "—"} | {Number(s.frozen_hourly_rate) > 0 ? `${s.frozen_hourly_rate} €/ч` : "—"}
                </p>
                {Number(s.frozen_hourly_rate) > 0 && <p className="text-[9px] text-emerald-400/70">{t("payslip.rateFrozen")}</p>}
              </div>
              <div className="text-right">
                <Badge variant="outline" className={paid
                  ? "bg-emerald-500/15 text-emerald-400 border-emerald-500/30"
                  : "bg-violet-500/15 text-violet-400 border-violet-500/30"} data-testid="payslip-status">
                  {paid ? t("payslip.paid") : t("wp04.slip.unpaid")}
                </Badge>
                <p className="text-[10px] text-muted-foreground mt-1">{s.period_start} → {s.period_end}</p>
                {s.pay_run_number && <p className="text-[10px] text-muted-foreground">{s.pay_run_number}</p>}
              </div>
            </div>

            <div className="grid grid-cols-3 sm:grid-cols-6 gap-2" data-testid="payslip-summary">
              <SumCard label={t("payslip.days")} value={s.approved_days ?? 0} />
              <SumCard label={t("payslip.hours")} value={`${s.approved_hours ?? 0}ч`} />
              <SumCard label={t("payslip.normal")} value={`${s.normal_hours ?? 0}ч`} color="text-emerald-400" />
              <SumCard label={t("payslip.overtime")} value={Number(s.overtime_hours) > 0 ? `+${s.overtime_hours}ч` : "—"} color={Number(s.overtime_hours) > 0 ? "text-amber-400" : ""} />
              <SumCard label={t("wp04.slip.downtime")} value={Number(s.downtime_hours) > 0 ? `${s.downtime_hours}ч` : "—"} />
              <SumCard label={t("wp04.slip.earned")} value={`${money(s.earned_amount)} €`} color="text-primary" bold />
            </div>

            {adjustments.length > 0 && (
              <div>
                <p className="text-[10px] text-muted-foreground font-semibold uppercase mb-1">{t("payslip.adjustments")}</p>
                <div className="space-y-1" data-testid="payslip-adjustments">
                  {adjustments.map((a, i) => (
                    <div key={i} className="flex items-center justify-between px-3 py-2 rounded-lg bg-muted/10">
                      <span className={`text-xs ${a.type === "bonus" ? "text-emerald-400" : "text-red-400"}`}>
                        {adjustmentLabel(t, a)}{(a.title || a.note) && ` (${a.title || a.note})`}
                      </span>
                      <span className="text-xs font-mono">{a.type === "bonus" ? "+" : "-"}{money(a.amount)} €</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="rounded-lg border border-primary/30 bg-primary/5 p-3 space-y-1" data-testid="payslip-totals">
              <Row label={t("wp04.slip.earned")} value={money(s.earned_amount)} />
              {Number(s.bonuses_amount) > 0 && <Row label={`+ ${t("payslip.bonusesTotal")}`} value={`+${money(s.bonuses_amount)}`} cls="text-emerald-400" />}
              {Number(s.deductions_amount) > 0 && <Row label={`- ${t("payslip.deductionsTotal")}`} value={`-${money(s.deductions_amount)}`} cls="text-red-400" />}
              {Number(s.previously_paid) > 0 && <Row label={t("wp04.slip.previouslyPaid")} value={money(s.previously_paid)} />}
              {Number(s.roundup_amount) > 0 && <Row label={t("wp04.slip.roundup")} value={`+${money(s.roundup_amount)}`} />}
              <div className="flex justify-between font-bold text-sm pt-1 border-t border-border">
                <span>{t("wp04.slip.paidNow")}</span>
                <span className="font-mono text-primary" data-testid="payslip-paid-now">{money(s.paid_now_amount)} €</span>
              </div>
              <Row label={t("wp04.slip.remaining")} value={money(s.remaining_after_payment)} />
            </div>

            {lines.length > 0 && (
              <div>
                <p className="text-[10px] text-muted-foreground font-semibold uppercase mb-1">{t("wp04.slip.reportLines")}</p>
                <div className="rounded-lg border border-border overflow-hidden">
                  <Table>
                    <TableHeader><TableRow>
                      <TableHead className="text-[10px]">{t("payslip.date")}</TableHead>
                      <TableHead className="text-[10px]">{t("wp04.slip.project")}</TableHead>
                      <TableHead className="text-[10px] text-center">{t("payslip.hours")}</TableHead>
                      <TableHead className="text-[10px] text-right">€</TableHead>
                    </TableRow></TableHeader>
                    <TableBody>
                      {lines.map((l, i) => (
                        <TableRow key={l.report_id || i}>
                          <TableCell className="text-xs font-mono">{l.date}</TableCell>
                          <TableCell className="text-xs">{l.project_name || l.project_id || "—"}</TableCell>
                          <TableCell className="text-center text-xs font-mono">{l.hours}</TableCell>
                          <TableCell className="text-right text-xs font-mono">{money(l.amount)}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              </div>
            )}

            {paid && (
              <div className="flex items-center gap-2 text-xs text-emerald-400" data-testid="payslip-paid-info">
                <Check className="w-3 h-3" />
                {t("payslip.paidOn")} {s.paid_at?.slice(0, 10)}
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Row({ label, value, cls = "" }) {
  return (
    <div className={`flex justify-between text-xs ${cls}`}>
      <span>{label}</span><span className="font-mono">{value} €</span>
    </div>
  );
}

function SumCard({ label, value, color = "", bold = false }) {
  return (
    <div className="rounded-lg bg-muted/30 p-2 text-center">
      <p className={`text-sm font-mono ${bold ? "font-bold" : ""} ${color}`}>{value}</p>
      <p className="text-[8px] text-muted-foreground">{label}</p>
    </div>
  );
}
