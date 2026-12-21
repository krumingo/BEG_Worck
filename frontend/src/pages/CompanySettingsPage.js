import { useState, useEffect } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import API from "@/lib/api";
import { canEditCompanySettings, canReadFinanceSettings } from "@/lib/screenAccess";
import PaymentLimitSettings from "@/components/approvals/PaymentLimitSettings";   // RC90 WP-14 (Р118)
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import AiSettings from "@/components/AiSettings";   // RC90 WP-09 (Р76)
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Loader2, Save, Building2, Hash, FileText, AlertCircle, CheckCircle2 } from "lucide-react";

/** RC90 WP-14: the end of the period / trial; a missing or broken date is said, never "Invalid Date". */
export function subscriptionEnd(sub) {
  const raw = (sub?.status === "trialing" && sub?.trial_ends_at) || sub?.current_period_end || sub?.expires_at || sub?.trial_ends_at;
  const date = raw ? new Date(raw) : null;
  return date && !Number.isNaN(date.getTime()) ? date.toLocaleDateString() : null;
}

export default function CompanySettingsPage() {
  const { t } = useTranslation();
  const { org, refreshOrg, user } = useAuth();
  const [form, setForm] = useState({ name: "", email: "", phone: "", address: "", attendance_start: "06:00", attendance_end: "10:00" });
  const [sub, setSub] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [intakeRoles, setIntakeRoles] = useState({ technician: false, site_manager: false });
  const [intakeSaving, setIntakeSaving] = useState(false);
  const [workersSeePay, setWorkersSeePay] = useState(false);
  const [wspSaving, setWspSaving] = useState(false);
  
  // Invoice numbering state
  const [invoiceSettings, setInvoiceSettings] = useState(null);
  const [invForm, setInvForm] = useState({
    issued_auto_numbering: true,
    issued_prefix: "INV",
    issued_next_number: 1,
    received_auto_numbering: false,
    received_prefix: "BILL",
    received_next_number: 1,
  });
  const [invSaving, setInvSaving] = useState(false);
  const [invSaved, setInvSaved] = useState(false);

  // Worker rates state
  const [workerRates, setWorkerRates] = useState({});
  const [ratesSource, setRatesSource] = useState("demo");
  const [ratesSaving, setRatesSaving] = useState(false);
  const [ratesSaved, setRatesSaved] = useState(false);

  useEffect(() => {
    if (org) {
      setForm({
        name: org.name || "", email: org.email || "", phone: org.phone || "",
        address: org.address || "",
        attendance_start: org.attendance_start || "06:00",
        attendance_end: org.attendance_end || "10:00",
      });
    }
    API.get("/subscription").then((r) => setSub(r.data)).catch(() => {});
    
    // FIX-PERM-02 (R98): invoice settings (finance.get_settings) and worker hourly
    // rates (require_finance_read) are finance reads — other roles do not ask.
    if (!canReadFinanceSettings(user?.role)) return;

    // Load invoice settings
    API.get("/finance/invoice-settings").then((r) => {
      setInvoiceSettings(r.data);
      setInvForm({
        issued_auto_numbering: r.data.issued_auto_numbering ?? true,
        issued_prefix: r.data.issued_prefix || "INV",
        issued_next_number: r.data.issued_next_number || 1,
        received_auto_numbering: r.data.received_auto_numbering ?? false,
        received_prefix: r.data.received_prefix || "BILL",
        received_next_number: r.data.received_next_number || 1,
      });
    }).catch(() => {});
    
    // Load worker rates
    API.get("/ai-config/hourly-rates").then((r) => {
      setWorkerRates(r.data.rates || {});
      setRatesSource(r.data.source || "demo");
    }).catch(() => {});
  }, [org, user?.role]);

  // FIX-PERM-02 (R98): PUT /organization is require_admin (auth.update_organization).
  const canEditOrg = canEditCompanySettings(user?.role);

  const handleSave = async () => {
    setSaving(true);
    setSaved(false);
    try {
      await API.put("/organization", form);
      await refreshOrg();
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch (err) {
      alert(err.response?.data?.detail || t("toast.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleSaveInvoiceSettings = async () => {
    setInvSaving(true);
    setInvSaved(false);
    try {
      const res = await API.put("/finance/invoice-settings", invForm);
      setInvoiceSettings(res.data);
      setInvForm({
        issued_auto_numbering: res.data.issued_auto_numbering ?? true,
        issued_prefix: res.data.issued_prefix || "INV",
        issued_next_number: res.data.issued_next_number || 1,
        received_auto_numbering: res.data.received_auto_numbering ?? false,
        received_prefix: res.data.received_prefix || "BILL",
        received_next_number: res.data.received_next_number || 1,
      });
      setInvSaved(true);
      setTimeout(() => setInvSaved(false), 2000);
    } catch (err) {
      alert(err.response?.data?.detail || "Грешка при запазване");
    } finally {
      setInvSaving(false);
    }
  };

  const isAdmin = user?.role === "Admin" || user?.role === "Owner";

  const handleSaveRates = async () => {
    setRatesSaving(true);
    setRatesSaved(false);
    try {
      await API.put("/ai-config/hourly-rates", { rates: workerRates });
      setRatesSource("organization");
      setRatesSaved(true);
      setTimeout(() => setRatesSaved(false), 2000);
    } catch (err) {
      alert(err.response?.data?.detail || "Грешка");
    } finally {
      setRatesSaving(false);
    }
  };

  const updateRate = (key, field, value) => {
    setWorkerRates(prev => ({
      ...prev,
      [key]: { ...prev[key], [field]: parseFloat(value) || 0 },
    }));
  };

  useEffect(() => {
    API.get("/settings/asset-intake-roles").then((r) => setIntakeRoles(r.data)).catch(() => {});
  }, []);

  useEffect(() => {
    API.get("/settings/workers-see-pay").then((r) => setWorkersSeePay(!!r.data?.enabled)).catch(() => {});
  }, []);

  const saveWorkersSeePay = async (v) => {
    setWorkersSeePay(v);
    setWspSaving(true);
    try { await API.put("/settings/workers-see-pay", { enabled: v }); } catch { /* ignore */ }
    finally { setWspSaving(false); }
  };

  const saveIntakeRoles = async (next) => {
    setIntakeRoles(next);
    setIntakeSaving(true);
    try { await API.put("/settings/asset-intake-roles", next); } catch { /* ignore */ }
    finally { setIntakeSaving(false); }
  };

  return (
    <div className="p-8 max-w-[800px]" data-testid="company-settings-page">
      <div className="mb-6">
        <h1 className="text-2xl font-bold text-foreground">{t("settings.title")}</h1>
        <p className="text-sm text-muted-foreground mt-1">{t("settings.subtitle")}</p>
      </div>

      {/* Org Details */}
      <div className="rounded-xl border border-border bg-card p-6 mb-6" data-testid="org-form">
        <div className="flex items-center gap-3 mb-6">
          <div className="w-10 h-10 rounded-lg bg-primary/20 flex items-center justify-center">
            <Building2 className="w-5 h-5 text-primary" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-foreground">{t("settings.companyName")}</h2>
            <p className="text-xs text-muted-foreground">{t("settings.subtitle")}</p>
          </div>
        </div>

        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label className="text-muted-foreground">{t("settings.companyName")}</Label>
              <Input
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                className="bg-background"
                data-testid="org-name-input"
                disabled={!canEditOrg}
              />
            </div>
            <div className="space-y-2">
              <Label className="text-muted-foreground">{t("common.email")}</Label>
              <Input
                value={form.email}
                onChange={(e) => setForm({ ...form, email: e.target.value })}
                className="bg-background"
                data-testid="org-email-input"
                disabled={!canEditOrg}
              />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label className="text-muted-foreground">{t("users.phone")}</Label>
              <Input
                value={form.phone}
                onChange={(e) => setForm({ ...form, phone: e.target.value })}
                className="bg-background"
                data-testid="org-phone-input"
                disabled={!canEditOrg}
              />
            </div>
            <div className="space-y-2">
              <Label className="text-muted-foreground">{t("projects.location")}</Label>
              <Input
                value={form.address}
                onChange={(e) => setForm({ ...form, address: e.target.value })}
                className="bg-background"
                data-testid="org-address-input"
                disabled={!canEditOrg}
              />
            </div>
          </div>
          {canEditOrg && (
          <Button onClick={handleSave} disabled={saving} data-testid="org-save-button">
            {saving ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : <Save className="w-4 h-4 mr-2" />}
            {saved ? t("settings.savedSuccessfully") : t("common.saveChanges")}
          </Button>
          )}
        </div>
      </div>

      {/* Attendance Settings */}
      <div className="rounded-xl border border-border bg-card p-6 mb-6" data-testid="attendance-settings">
        <div className="flex items-center gap-3 mb-6">
          <div className="w-10 h-10 rounded-lg bg-emerald-500/20 flex items-center justify-center">
            <Save className="w-5 h-5 text-emerald-400" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-foreground">{t("settings.attendanceWindow")}</h2>
            <p className="text-xs text-muted-foreground">{t("settings.attendanceWindowHint")}</p>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-4">
          <div className="space-y-2">
            <Label className="text-muted-foreground">{t("projects.start")}</Label>
            <Input
              type="time"
              value={form.attendance_start}
              onChange={(e) => setForm({ ...form, attendance_start: e.target.value })}
              className="bg-background"
              data-testid="attendance-start-input"
              disabled={!canEditOrg}
            />
          </div>
          <div className="space-y-2">
            <Label className="text-muted-foreground">{t("attendance.late")}</Label>
            <Input
              type="time"
              value={form.attendance_end}
              onChange={(e) => setForm({ ...form, attendance_end: e.target.value })}
              className="bg-background"
              data-testid="attendance-end-input"
              disabled={!canEditOrg}
            />
          </div>
        </div>
        <p className="text-xs text-muted-foreground mt-3">{t("myDay.markedAsLate")}</p>
      </div>

      {/* Invoice Numbering Settings */}
      {isAdmin && (
        <div className="rounded-xl border border-border bg-card p-6 mb-6" data-testid="invoice-numbering-settings">
          <div className="flex items-center gap-3 mb-6">
            <div className="w-10 h-10 rounded-lg bg-emerald-500/20 flex items-center justify-center">
              <Hash className="w-5 h-5 text-emerald-500" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-foreground">Номерация на фактури</h2>
              <p className="text-xs text-muted-foreground">Настройки за автоматично генериране на номера</p>
            </div>
          </div>

          <div className="space-y-6">
            {/* Sales Invoices */}
            <div className="space-y-4 p-4 rounded-lg bg-muted/30 border border-border">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <FileText className="w-4 h-4 text-primary" />
                  <span className="font-medium text-sm">Продажби (Изходящи фактури)</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="text-xs text-muted-foreground">Автоматична номерация</span>
                  <Switch
                    checked={invForm.issued_auto_numbering}
                    onCheckedChange={(v) => setInvForm({ ...invForm, issued_auto_numbering: v })}
                    data-testid="issued-auto-switch"
                  />
                </div>
              </div>
              
              {invForm.issued_auto_numbering && (
                <div className="grid grid-cols-2 gap-4">
                  <div className="space-y-2">
                    <Label className="text-xs text-muted-foreground">Префикс</Label>
                    <Input
                      value={invForm.issued_prefix}
                      onChange={(e) => setInvForm({ ...invForm, issued_prefix: e.target.value.toUpperCase() })}
                      placeholder="INV"
                      className="bg-background font-mono"
                      data-testid="issued-prefix-input"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label className="text-xs text-muted-foreground">Следващ номер</Label>
                    <Input
                      type="number"
                      min="1"
                      value={invForm.issued_next_number}
                      onChange={(e) => setInvForm({ ...invForm, issued_next_number: parseInt(e.target.value) || 1 })}
                      className="bg-background font-mono"
                      data-testid="issued-next-number-input"
                    />
                  </div>
                </div>
              )}
              
              {invoiceSettings?.issued_last_used && (
                <p className="text-xs text-muted-foreground flex items-center gap-1">
                  <CheckCircle2 className="w-3 h-3 text-emerald-500" />
                  Последен използван номер: <span className="font-mono">{invoiceSettings.issued_last_used}</span>
                </p>
              )}
            </div>

            {/* Purchase Invoices */}
            <div className="space-y-4 p-4 rounded-lg bg-muted/30 border border-border">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <FileText className="w-4 h-4 text-amber-500" />
                  <span className="font-medium text-sm">Покупки (Входящи фактури)</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="text-xs text-muted-foreground">Автоматична номерация</span>
                  <Switch
                    checked={invForm.received_auto_numbering}
                    onCheckedChange={(v) => setInvForm({ ...invForm, received_auto_numbering: v })}
                    data-testid="received-auto-switch"
                  />
                </div>
              </div>
              
              {invForm.received_auto_numbering && (
                <div className="grid grid-cols-2 gap-4">
                  <div className="space-y-2">
                    <Label className="text-xs text-muted-foreground">Префикс</Label>
                    <Input
                      value={invForm.received_prefix}
                      onChange={(e) => setInvForm({ ...invForm, received_prefix: e.target.value.toUpperCase() })}
                      placeholder="BILL"
                      className="bg-background font-mono"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label className="text-xs text-muted-foreground">Следващ номер</Label>
                    <Input
                      type="number"
                      min="1"
                      value={invForm.received_next_number}
                      onChange={(e) => setInvForm({ ...invForm, received_next_number: parseInt(e.target.value) || 1 })}
                      className="bg-background font-mono"
                    />
                  </div>
                </div>
              )}
              
              {!invForm.received_auto_numbering && (
                <p className="text-xs text-amber-400 flex items-center gap-1">
                  <AlertCircle className="w-3 h-3" />
                  Входящите фактури се въвеждат ръчно по номер от доставчика
                </p>
              )}
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <Button
                onClick={handleSaveInvoiceSettings}
                disabled={invSaving}
                className="bg-primary hover:bg-primary/90"
                data-testid="save-invoice-settings-btn"
              >
                {invSaving ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : <Save className="w-4 h-4 mr-2" />}
                {invSaved ? "Запазено!" : "Запази настройките"}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* RC90 WP-14 (Р118): above this amount a payment waits for a second person */}
      {canReadFinanceSettings(user?.role) && <PaymentLimitSettings canEdit={isAdmin} />}

      {/* Subscription Info */}
      {sub && (
        <div className="rounded-xl border border-border bg-card p-6" data-testid="subscription-info">
          <h2 className="text-sm font-semibold text-foreground mb-4">{t("common.status")}</h2>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
            <div>
              <p className="text-xs text-muted-foreground mb-1">{t("common.type")}</p>
              <Badge className="capitalize">{sub.plan_name || sub.plan_id || sub.plan}</Badge>
            </div>
            <div>
              <p className="text-xs text-muted-foreground mb-1">{t("common.status")}</p>
              <Badge variant={sub.status === "active" ? "default" : "destructive"} className="capitalize">{sub.status}</Badge>
            </div>
            <div>
              <p className="text-xs text-muted-foreground mb-1">{t("finance.dueDate")}</p>
              <p className="text-sm text-foreground">{subscriptionEnd(sub) || t("wp14.subscription.none")}</p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground mb-1">{t("common.currency")}</p>
              <p className="text-sm text-foreground">{sub.currency || "EUR"}</p>
            </div>
          </div>
        </div>
      )}

      {/* Worker Rates / Pricing Settings */}
      {isAdmin && (
        <div className="rounded-xl border border-border bg-card p-5 mt-6" data-testid="worker-rates-section">
          <div className="flex items-center justify-between mb-4">
            <div>
              <h2 className="text-lg font-semibold text-foreground flex items-center gap-2">
                Ценообразуване / Часови ставки
              </h2>
              <p className="text-xs text-muted-foreground mt-0.5">
                Тези ставки се използват от AI при ценови предложения. Валута: €.
                {ratesSource === "demo" && <Badge variant="outline" className="ml-2 text-[9px] bg-amber-500/10 text-amber-400 border-amber-500/30">ДЕМО стойности</Badge>}
                {ratesSource === "organization" && <Badge variant="outline" className="ml-2 text-[9px] bg-emerald-500/10 text-emerald-400 border-emerald-500/30">Конфигурирани</Badge>}
              </p>
            </div>
            <Button onClick={handleSaveRates} disabled={ratesSaving} data-testid="save-rates-btn">
              {ratesSaving ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : <Save className="w-4 h-4 mr-1" />}
              {ratesSaved ? "Запазено!" : "Запази ставки"}
            </Button>
          </div>
          <div className="space-y-2">
            <div className="grid grid-cols-4 gap-2 text-xs text-muted-foreground font-medium px-2">
              <span>Категория работник</span>
              <span>Часова ставка (EUR)</span>
              <span>Мин. часове</span>
              <span>Мин. цена работа (EUR)</span>
            </div>
            {Object.entries(workerRates).map(([key, rate]) => (
              <div key={key} className="grid grid-cols-4 gap-2 items-center px-2 py-1 rounded hover:bg-muted/20" data-testid={`rate-${key}`}>
                <span className="text-sm text-foreground capitalize">{key}</span>
                <Input type="number" step="0.5" value={rate.hourly_rate || 0}
                  onChange={e => updateRate(key, "hourly_rate", e.target.value)}
                  className="bg-background h-8 text-sm font-mono" />
                <Input type="number" step="0.5" value={rate.min_hours || 0}
                  onChange={e => updateRate(key, "min_hours", e.target.value)}
                  className="bg-background h-8 text-sm font-mono" />
                <Input type="number" step="1" value={rate.min_job_price || 0}
                  onChange={e => updateRate(key, "min_job_price", e.target.value)}
                  className="bg-background h-8 text-sm font-mono" />
              </div>
            ))}
          </div>
        </div>
      )}

      <AiSettings />

      <div className="rounded-xl border border-border bg-card p-4 mt-4">
        <h3 className="font-semibold mb-1 flex items-center gap-2"><Building2 className="w-4 h-4" />Заскладяване на активи</h3>
        <p className="text-sm text-muted-foreground mb-3">Кой може да снима и заскладява активи (минава през твоето одобрение). Изключи, когато архивът е готов.</p>
        <div className="flex items-center justify-between py-2 border-b border-border">
          <span className="text-sm">Техник може да заскладява</span>
          <Switch checked={intakeRoles.technician} disabled={intakeSaving} onCheckedChange={(v) => saveIntakeRoles({ ...intakeRoles, technician: v })} data-testid="intake-tech-toggle" />
        </div>
        <div className="flex items-center justify-between py-2">
          <span className="text-sm">Site Manager може да заскладява</span>
          <Switch checked={intakeRoles.site_manager} disabled={intakeSaving} onCheckedChange={(v) => saveIntakeRoles({ ...intakeRoles, site_manager: v })} data-testid="intake-sm-toggle" />
        </div>
      </div>

      <div className="rounded-xl border border-border bg-card p-4 mt-4">
        <h3 className="font-semibold mb-1 flex items-center gap-2"><Building2 className="w-4 h-4" />Заплати на работниците</h3>
        <p className="text-sm text-muted-foreground mb-3">Когато е включено, всеки работник вижда в портала „Моите пари" — дължимото за получаване и историята на плащанията си (само своите).</p>
        <div className="flex items-center justify-between py-2">
          <span className="text-sm">Работниците виждат своите пари</span>
          <Switch checked={workersSeePay} disabled={wspSaving} onCheckedChange={saveWorkersSeePay} data-testid="workers-see-pay-toggle" />
        </div>
      </div>
    </div>
  );
}
