/**
 * RC90 WP-11 (Р193) — „Коли“: every company car with its km, oil state and responsible person.
 * New car and plate / oil interval: Admin and Owner (server: require_admin). The card opens
 * in place; the asset itself (QR, repairs, movements) stays on /assets/units/:id.
 */
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { canManageAssets } from "@/lib/screenAccess";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Loader2, Pencil, Plus, Truck, User } from "lucide-react";
import { toast } from "sonner";
import VehicleCard, { OilBadge } from "@/components/assets/VehicleCard";
import { errorText } from "@/components/assets/HandoverForm";

const EMPTY = { name: "", plate: "", brand: "", model: "", km: "", oil_last_km: "", oil_last_date: "", oil_interval_km: "" };
const FIELDS = [["name", "text"], ["plate", "text"], ["brand", "text"], ["model", "text"], ["km", "number"],
  ["oil_last_km", "number"], ["oil_last_date", "date"], ["oil_interval_km", "number"]];
const EDIT = ["plate", "oil_interval_km"];

export default function AssetsVehiclesPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { user } = useAuth();
  const canWrite = canManageAssets(user?.role);
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(null);
  const [form, setForm] = useState(null);       // null | {id?, ...EMPTY}
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setFailed(false);
    return API.get("/assets/vehicles").then((r) => setItems(r.data?.items || [])).catch(() => { setItems([]); setFailed(true); });
  }, []);
  useEffect(() => { load(); }, [load]);

  const save = async () => {
    setBusy(true);
    try {
      const body = {};
      FIELDS.filter(([k]) => !form.id || EDIT.includes(k)).forEach(([k, type]) => {
        const v = String(form[k] ?? "").trim();
        body[k] = v === "" ? null : type === "number" ? Number(v) : v;
      });
      if (form.id) await API.put(`/assets/vehicles/${form.id}`, body);
      else await API.post("/assets/vehicles", body);
      toast.success(t("wp11.saved"));
      setForm(null);
      load();
    } catch (e) {
      toast.error(errorText(e, t("wp11.error")));
    } finally {
      setBusy(false);
    }
  };

  const ready = form && String(form.plate || "").trim() && (form.id || form.name.trim());

  return (
    <div className="p-4 md:p-6 max-w-4xl mx-auto space-y-4">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2"><Truck className="w-6 h-6" />{t("wp11.vehicles.title")}</h1>
          <p className="text-sm text-muted-foreground">{t("wp11.vehicles.subtitle")}</p>
        </div>
        {canWrite && <Button onClick={() => setForm(EMPTY)} data-testid="new-vehicle"><Plus className="w-4 h-4 mr-1" />{t("wp11.vehicles.new")}</Button>}
      </div>

      {items === null ? (
        <div className="flex justify-center py-12"><Loader2 className="w-6 h-6 animate-spin" /></div>
      ) : failed ? (
        <p className="text-center py-12 text-muted-foreground">{t("wp11.error")}</p>
      ) : items.length === 0 ? (
        <p className="text-center py-12 text-muted-foreground" data-testid="no-vehicles">{t("wp11.vehicles.none")}</p>
      ) : items.map((v) => (
        <div key={v.id} className="rounded-xl border border-border bg-card p-4" data-testid={`vehicle-${v.id}`}>
          <div className="flex items-start gap-2">
            <button type="button" className="flex-1 min-w-0 text-left" onClick={() => setOpen(open === v.id ? null : v.id)}>
              <span className="font-semibold">{v.name}</span>
              {v.plate && <span className="ml-2 font-mono text-sm">{v.plate}</span>}
              <span className="block text-sm text-muted-foreground mt-1">
                <User className="w-3.5 h-3.5 inline mr-1" />{v.holder_name || t("wp11.nobody")}
                {v.km != null && ` · ${Number(v.km).toLocaleString("bg-BG")} ${t("wp11.km.unit")}`}
              </span>
            </button>
            <OilBadge oil={v.oil} />
            {canWrite && (
              <Button variant="ghost" size="icon" data-testid={`edit-${v.id}`} aria-label={t("wp11.vehicles.edit")}
                onClick={() => setForm({ ...EMPTY, id: v.id, name: v.name, plate: v.plate || "", oil_interval_km: v.oil?.interval_km ?? "" })}><Pencil className="w-4 h-4" /></Button>
            )}
          </div>
          {open === v.id && (
            <div className="mt-3 pt-3 border-t border-border space-y-3">
              <VehicleCard vehicleId={v.id} canVoid={["Owner", "Admin", "Accountant", "SiteManager"].includes(user?.role)} onChanged={load} />
              <Button variant="outline" size="sm" onClick={() => navigate(`/assets/units/${v.id}`)}>{t("wp11.vehicles.asset")}</Button>
            </div>
          )}
        </div>
      ))}

      <Dialog open={!!form} onOpenChange={(o) => !o && setForm(null)}>
        <DialogContent className="max-w-md max-h-[85vh] overflow-y-auto">
          <DialogHeader><DialogTitle>{form?.id ? form.name : t("wp11.vehicles.new")}</DialogTitle></DialogHeader>
          {form && (
            <div className="space-y-3">
              {FIELDS.filter(([k]) => !form.id || EDIT.includes(k)).map(([k, type]) => (
                <div key={k}>
                  <Label htmlFor={`v-${k}`}>{t(`wp11.vehicles.${k}`)}</Label>
                  <Input id={`v-${k}`} type={type} value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} data-testid={`v-${k}`} />
                </div>
              ))}
            </div>
          )}
          <DialogFooter>
            <Button onClick={save} disabled={busy || !ready} data-testid="save-vehicle">{busy ? <Loader2 className="w-4 h-4 animate-spin" /> : t("wp11.save")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
