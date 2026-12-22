import { useEffect, useState, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { isFieldRole } from "@/lib/financeAccess";
import { payTypeLabel } from "@/lib/payTypes";
import { Badge } from "@/components/ui/badge";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { ArrowLeft, Calendar, Wallet, Loader2, Clock } from "lucide-react";

const STATUS = {
  confirmed: { label: "Потвърден", cls: "bg-blue-500/20 text-blue-400 border-blue-500/30" },
  paid: { label: "Платен", cls: "bg-emerald-500/20 text-emerald-400 border-emerald-500/30" },
  reopened: { label: "Отворен", cls: "bg-amber-500/20 text-amber-400 border-amber-500/30" },
};

function eur(a) {
  return new Intl.NumberFormat("bg-BG", { style: "currency", currency: "EUR" }).format(a || 0);
}

// RC90 WP-01 (Р182, FLOW-037 §3.4): /tech/my-money is "Часове" for a field role (Worker,
// Technician, Driver) — own hours from the reports, never an amount. GET /my-hours-summary
// returns an allow-list without money; the server also refuses /my-pay-summary to them.
// Every other role keeps the money self-view below (governed by "workers see pay").
export default function MyMoneyPage() {
  const { user } = useAuth();
  if (isFieldRole(user?.role)) return <MyHoursView />;
  return <MyPayView />;
}

function monthRange(offset = 0) {
  const now = new Date();
  const first = new Date(now.getFullYear(), now.getMonth() + offset, 1);
  const last = new Date(now.getFullYear(), now.getMonth() + offset + 1, 0);
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  return { date_from: iso(first), date_to: iso(last) };
}

const HOURS_STATUS_CLS = {
  approved: "bg-emerald-500/20 text-emerald-400 border-emerald-500/30",
  pending: "bg-amber-500/20 text-amber-400 border-amber-500/30",
  draft: "bg-gray-500/20 text-gray-400 border-gray-500/30",
  rejected: "bg-red-500/20 text-red-400 border-red-500/30",
};

export function MyHoursView() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(false);
    API.get("/my-hours-summary", { params: monthRange(offset) })
      .then((res) => { if (alive) setData(res.data); })
      .catch(() => { if (alive) { setData(null); setError(true); } })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [offset]);

  const h = (v) => `${Number(v || 0).toLocaleString("bg-BG", { maximumFractionDigits: 2 })} ${t("wp01.hours.hoursShort")}`;

  return (
    <div className="min-h-screen bg-background" data-testid="my-hours-page">
      <div className="max-w-[480px] mx-auto p-4">
        <div className="flex items-center gap-3 mb-1">
          <button onClick={() => navigate("/tech")} className="w-9 h-9 rounded-xl border border-border bg-card flex items-center justify-center active:scale-95 transition-all" aria-label={t("wp01.hours.back")}>
            <ArrowLeft className="w-4 h-4" />
          </button>
          <h1 className="text-lg font-semibold text-foreground">{t("wp01.hours.title")}</h1>
        </div>
        <p className="text-xs text-muted-foreground mb-4 ml-12">{t("wp01.hours.subtitle")}</p>

        <div className="flex gap-2 mb-4" role="group" aria-label={t("wp01.hours.period")}>
          {[0, -1].map((o) => (
            <button key={o} onClick={() => setOffset(o)} data-testid={`hours-period-${o === 0 ? "this" : "last"}`}
              className={`flex-1 rounded-xl border px-3 py-2 text-sm ${offset === o ? "border-primary bg-primary/10 text-primary" : "border-border bg-card text-muted-foreground"}`}>
              {o === 0 ? t("wp01.hours.thisMonth") : t("wp01.hours.lastMonth")}
            </button>
          ))}
        </div>

        {loading ? (
          <div className="flex justify-center py-20"><Loader2 className="w-6 h-6 animate-spin text-muted-foreground" /></div>
        ) : error ? (
          <div className="text-center py-12 text-sm text-destructive" data-testid="hours-error">{t("wp01.hours.loadError")}</div>
        ) : (
          <div className="space-y-4">
            <div className="rounded-2xl border border-primary/30 bg-primary/10 p-4" data-testid="hours-total">
              <p className="text-xs text-muted-foreground flex items-center gap-1.5"><Clock className="w-3.5 h-3.5 text-primary" /> {t("wp01.hours.total")}</p>
              <p className="text-3xl font-bold text-primary mt-1">{h(data?.total_hours)}</p>
              <div className="grid grid-cols-3 gap-2 mt-3 text-xs">
                <div><p className="text-muted-foreground">{t("wp01.hours.approved")}</p><p className="font-semibold text-emerald-400">{h(data?.approved_hours)}</p></div>
                <div><p className="text-muted-foreground">{t("wp01.hours.pending")}</p><p className="font-semibold text-amber-400">{h((data?.pending_hours || 0) + (data?.draft_hours || 0))}</p></div>
                <div><p className="text-muted-foreground">{t("wp01.hours.daysWorked")}</p><p className="font-semibold text-foreground">{data?.days_worked || 0}</p></div>
              </div>
            </div>

            {(data?.days || []).length === 0 ? (
              <div className="text-center py-12 text-muted-foreground text-sm" data-testid="hours-empty">{t("wp01.hours.empty")}</div>
            ) : (
              <div className="space-y-2">
                {data.days.map((d) => (
                  <div key={d.date} className="rounded-2xl border border-border bg-card p-3.5" data-testid={`hours-day-${d.date}`}>
                    <div className="flex items-center justify-between mb-2">
                      <span className="text-sm text-foreground flex items-center gap-2"><Calendar className="w-4 h-4 text-muted-foreground" />{d.date}</span>
                      <span className="text-sm font-semibold text-foreground">{h(d.total_hours)}</span>
                    </div>
                    <div className="space-y-1.5">
                      {d.lines.map((l, i) => (
                        <div key={i} className="flex items-center justify-between gap-2 text-xs">
                          <span className="text-muted-foreground truncate">{[l.project_code, l.project_name].filter(Boolean).join(" · ") || "—"}{l.smr_type ? ` — ${l.smr_type}` : ""}</span>
                          <span className="flex items-center gap-1.5 shrink-0">
                            <span className="text-foreground">{h(l.hours)}</span>
                            <Badge variant="outline" className={`text-[10px] ${HOURS_STATUS_CLS[l.status] || ""}`}>{t(`wp01.hours.status.${l.status}`, l.status)}</Badge>
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// fix-r4-05: why /my-pay-summary gave no money view. "Disabled" = the company switch
// "Работниците виждат своите пари" is off (Настройки → Заплати на работниците).
export function payRefusal(err) {
  const status = err?.response?.status;
  const detail = err?.response?.data?.detail;
  if (status === 403 && detail === "Disabled") {
    return {
      kind: "disabled",
      title: "Прегледът на собствените пари е изключен за фирмата",
      text: "Включва се от Настройки → „Заплати на работниците“ → „Работниците виждат своите пари“.",
    };
  }
  if (status === 403) {
    const msg = (detail && typeof detail === "object" ? detail.message : detail) || "";
    return { kind: "forbidden", title: "Нямате достъп до този преглед", text: msg };
  }
  return { kind: "error", title: "Данните не се заредиха", text: "Опитайте отново по-късно." };
}

function MyPayView() {
  const navigate = useNavigate();
  const [loading, setLoading] = useState(true);
  const [owed, setOwed] = useState(0);
  const [slips, setSlips] = useState([]);
  const [sel, setSel] = useState(null);
  // fix-r4-05: a refused or failed load is said as such — never "0,00 € за получаване".
  const [refusal, setRefusal] = useState(null);

  const load = useCallback(async () => {
    try {
      const res = await API.get("/my-pay-summary");
      setOwed(res.data.owed || 0);
      setSlips(res.data.slips || []);
    } catch (err) {
      setRefusal(payRefusal(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const badge = (st) => STATUS[st] || { label: st, cls: "bg-gray-500/20 text-gray-400 border-gray-500/30" };

  return (
    <div className="min-h-screen bg-background">
      <div className="max-w-[480px] mx-auto p-4">
        <div className="flex items-center gap-3 mb-4">
          <button onClick={() => navigate("/tech")} className="w-9 h-9 rounded-xl border border-border bg-card flex items-center justify-center active:scale-95 transition-all" aria-label="Назад">
            <ArrowLeft className="w-4 h-4" />
          </button>
          <h1 className="text-lg font-semibold text-foreground">Моите пари</h1>
        </div>

        {loading ? (
          <div className="flex justify-center py-20"><Loader2 className="w-6 h-6 animate-spin text-muted-foreground" /></div>
        ) : refusal ? (
          <div className="rounded-2xl border border-border bg-card p-4 text-sm" data-testid={`pay-refused-${refusal.kind}`}>
            <p className="font-medium text-foreground">{refusal.title}</p>
            <p className="text-muted-foreground mt-1">{refusal.text}</p>
          </div>
        ) : (
          <div className="space-y-4">
            {/* Owed */}
            <div className="rounded-2xl border border-amber-500/30 bg-amber-500/10 p-4">
              <p className="text-xs text-muted-foreground flex items-center gap-1.5"><Wallet className="w-3.5 h-3.5 text-amber-400" /> За получаване сега</p>
              <p className="text-3xl font-bold text-amber-400 mt-1">{eur(owed)}</p>
              <p className="text-xs text-muted-foreground mt-1">от одобрени, още неплатени периоди</p>
            </div>

            {/* History */}
            <div>
              <p className="text-xs text-muted-foreground mb-2 px-1">История на плащания</p>
              {slips.length === 0 ? (
                <div className="text-center py-12 text-muted-foreground text-sm">Все още няма фишове</div>
              ) : (
                <div className="space-y-2">
                  {slips.map((s) => (
                    <button
                      key={s.id}
                      onClick={() => setSel(s)}
                      className="w-full rounded-2xl border border-border bg-card p-3.5 flex items-center justify-between gap-3 active:scale-[0.98] transition-all text-left"
                    >
                      <div className="flex items-center gap-2.5">
                        <Calendar className="w-4 h-4 text-muted-foreground" />
                        <div>
                          <p className="text-sm text-foreground">{s.period_start} – {s.period_end}</p>
                          <p className="text-xs text-muted-foreground">{s.paid_at ? `Платено на ${s.paid_at.slice(0, 10)}` : "Очаква изплащане"}</p>
                        </div>
                      </div>
                      <div className="text-right">
                        <p className="text-sm font-semibold text-foreground">{eur(s.net_period)}</p>
                        <Badge variant="outline" className={`text-[10px] ${badge(s.status).cls}`}>{badge(s.status).label}</Badge>
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Detail */}
      <Dialog open={!!sel} onOpenChange={(o) => !o && setSel(null)}>
        <DialogContent className="sm:max-w-[460px] bg-card border-border">
          <DialogHeader><DialogTitle>Фиш</DialogTitle></DialogHeader>
          {sel && (
            <div className="space-y-4 py-2">
              <div className="p-3 rounded-lg bg-muted/40">
                <div className="flex items-center gap-2 mb-2">
                  <Calendar className="w-4 h-4 text-muted-foreground" />
                  <span className="text-sm text-muted-foreground">{sel.period_start} – {sel.period_end}</span>
                </div>
                <Badge variant="outline" className={`text-xs ${badge(sel.status).cls}`}>{badge(sel.status).label}</Badge>
              </div>

              <div className="space-y-2.5">
                <Row label="Тип заплащане" value={payTypeLabel(sel.pay_type) || "-"} />
                {sel.approved_days !== undefined && <Row label="Дни" value={sel.approved_days} />}
                {sel.approved_hours !== undefined && <Row label="Часове" value={`${sel.approved_hours}ч${sel.overtime_hours > 0 ? ` (вкл. ${sel.overtime_hours}ч овъртайм)` : ""}`} />}
                {sel.frozen_hourly_rate > 0 && <Row label="Ставка" value={eur(sel.frozen_hourly_rate)} />}
                <Row label="Заработено" value={eur(sel.earned_amount)} />
                {sel.bonuses_amount > 0 && <Row label="Бонуси" value={`+${eur(sel.bonuses_amount)}`} valueClass="text-emerald-400" />}
                {sel.deductions_amount > 0 && <Row label="Удръжки" value={`-${eur(sel.deductions_amount)}`} valueClass="text-red-400" />}
              </div>

              <div className="p-3.5 rounded-lg bg-amber-500/10 border border-amber-500/30 flex justify-between items-center">
                <span className="font-semibold text-foreground">Нето за периода</span>
                <span className="text-2xl font-bold text-amber-400">{eur(sel.net_period)}</span>
              </div>

              {sel.paid_at && (
                <p className="text-center text-sm text-emerald-400">Платено на {sel.paid_at.slice(0, 10)}</p>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

function Row({ label, value, valueClass = "" }) {
  return (
    <div className="flex justify-between py-1.5 border-b border-border">
      <span className="text-sm text-muted-foreground">{label}</span>
      <span className={`text-sm font-medium text-foreground ${valueClass}`}>{value}</span>
    </div>
  );
}
