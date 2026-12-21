// RC90 WP-15 — „Одит“ (/audit): who did what and when. Read-only; what each role sees is
// decided by the server (FLOW-040 §11).
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ScrollText } from "lucide-react";
import AuditEventsList from "@/components/AuditEventsList";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const EMPTY = { action: "", entity_type: "", result: "", date_from: "", date_to: "" };
const AREAS = ["", "finance", "client_act", "offers", "project", "warehouse", "delivery_trip",
  "material_request", "attendance", "labor_quantity", "pay_run", "counterparty", "dq", "media", "user"];
const SELECT = "w-full rounded border border-border bg-background p-2 text-sm";

export default function AuditEventsPage() {
  const { t } = useTranslation();
  const [form, setForm] = useState(EMPTY);
  const [filters, setFilters] = useState(EMPTY);
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 md:p-6" data-testid="audit-events-page">
      <header className="flex items-center gap-3">
        <ScrollText className="h-6 w-6 text-primary" />
        <div>
          <h1 className="text-xl font-bold">{t("wp15.audit.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("wp15.audit.subtitle")}</p>
        </div>
      </header>
      <form className="grid grid-cols-2 items-end gap-3 md:grid-cols-5"
        onSubmit={(e) => { e.preventDefault(); setFilters(form); }}>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp15.audit.areaLabel")}</Label>
          <select className={SELECT} value={form.action} onChange={set("action")} data-testid="audit-area">
            {AREAS.map((a) => <option key={a} value={a}>{a ? t(`wp15.audit.area.${a}`) : t("wp15.audit.all")}</option>)}
          </select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp15.audit.resultLabel")}</Label>
          <select className={SELECT} value={form.result} onChange={set("result")}>
            <option value="">{t("wp15.audit.all")}</option>
            {["success", "denied", "failure"].map((r) => <option key={r} value={r}>{t(`wp15.audit.result.${r}`)}</option>)}
          </select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp15.from")}</Label>
          <Input type="date" value={form.date_from} onChange={set("date_from")} />
        </div>
        <div className="space-y-1">
          <Label className="text-xs">{t("wp15.to")}</Label>
          <Input type="date" value={form.date_to} onChange={set("date_to")} />
        </div>
        <Button type="submit" data-testid="audit-search">{t("wp15.audit.search")}</Button>
      </form>
      <AuditEventsList filters={filters} />
    </div>
  );
}
