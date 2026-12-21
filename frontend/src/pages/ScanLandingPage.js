import { useState, useEffect, useCallback } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import API from "@/lib/api";
import { Loader2, Hand, ArrowLeft, Wrench, Send, Warehouse } from "lucide-react";
import { toast } from "sonner";
import HandoverForm, { errorText } from "@/components/assets/HandoverForm";
import PendingHandover from "@/components/assets/PendingHandover";
import VehicleCard from "@/components/assets/VehicleCard";

const STATUS = {
  available: { label: "наличен", color: "#16a34a" },
  in_use: { label: "зает", color: "#d97706" },
  repair: { label: "в ремонт", color: "#2563eb" },
  written_off: { label: "бракуван", color: "#9ca3af" },
};

const TYPE_LABEL = {
  employee: "Служител", warehouse: "Склад", project: "Обект",
  guest: "Гост", repair: "Ремонт",
};

export default function ScanLandingPage() {
  const { qrId } = useParams();
  const navigate = useNavigate();
  const { user } = useAuth();
  const { t } = useTranslation();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [kind, setKind] = useState(null);   // "unit" | "other"
  const [info, setInfo] = useState(null);    // { type, name }
  const [unit, setUnit] = useState(null);
  const [custody, setCustody] = useState(null); // RC90 WP-11: who answers, what is waiting
  const [picker, setPicker] = useState(null); // null | "people" | "warehouses"
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true); setError(""); setPicker(null);
    try {
      const res = await API.get(`/assets/qr/resolve/${qrId}`);
      const et = res.data?.entity_type;
      if (et === "asset_unit") {
        const [u, c] = await Promise.all([
          API.get(`/assets/units/${res.data.entity_id}`),
          API.get(`/assets/custody/unit/${res.data.entity_id}`),
        ]);
        setUnit(u.data);
        setCustody(c.data);
        setKind("unit");
      } else {
        setInfo({ type: et, name: res.data?.name || "" }); setKind("other");
      }
    } catch (err) {
      setError(err.response?.status === 404 ? "QR кодът не е намерен" : "Грешка при зареждане");
    } finally {
      setLoading(false);
    }
  }, [qrId]);

  useEffect(() => { load(); }, [load]);

  // „Вземам“ — I am the receiver, so my own act is the „Прието“
  const take = async () => {
    setBusy(true);
    try {
      await API.post(`/assets/units/${unit.id}/move`, { action: "take" });
      toast.success(t("wp11.scan.taken"));
      await load();
    } catch (err) {
      toast.error(errorText(err, t("wp11.error")));
    } finally {
      setBusy(false);
    }
  };

  const st = unit ? (STATUS[unit.status] || {}) : {};
  const isMine = !!custody?.holder_user_id && custody.holder_user_id === user?.id;

  const btn = "w-full py-3.5 rounded-xl font-semibold flex items-center justify-center gap-2 disabled:opacity-50";
  const pri = `${btn} bg-primary text-primary-foreground`;
  const out = `${btn} border border-border`;

  const renderActions = () => {
    const pending = custody?.pending;
    if (pending) {
      const own = isMine || pending.given_by_user_id === user?.id;
      return <PendingHandover rec={pending} showUnit={false} canAccept={!!custody.can_accept} canCancel={own} onChanged={load} />;
    }
    if (picker) {
      return <HandoverForm key={picker} unitId={unit.id} start={picker} onDone={load} onCancel={() => setPicker(null)} />;
    }
    if (unit.status === "written_off") return null;
    return (
      <div className="flex flex-col gap-2">
        {!isMine && (
          <>
            <button onClick={take} disabled={busy} className={pri} data-testid="take">{busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Hand className="w-4 h-4" />} {custody?.holder_name ? t("wp11.scan.takeFrom", { name: custody.holder_name }) : t("wp11.scan.take")}</button>
            <p className="text-center text-xs text-muted-foreground">{t("wp11.scan.takeRule")}</p>
          </>
        )}
        {custody?.can_give && <button onClick={() => setPicker("people")} disabled={busy} className={isMine ? pri : out} data-testid="give"><Send className="w-4 h-4" /> {t("wp11.give.button")}</button>}
        {custody?.can_give && (isMine || custody?.holder_name || unit.status === "repair") && <button onClick={() => setPicker("warehouses")} disabled={busy} className={out} data-testid="return"><Warehouse className="w-4 h-4" /> {t("wp11.return")}</button>}
      </div>
    );
  };

  return (
    <div className="min-h-screen flex flex-col items-center p-4 bg-background">
      <div className="w-full max-w-sm">
        <button onClick={() => navigate(-1)} className="text-sm text-muted-foreground flex items-center gap-1 mb-4">
          <ArrowLeft className="w-4 h-4" /> Назад
        </button>

        {loading ? (
          <div className="flex items-center gap-2 text-muted-foreground justify-center py-20"><Loader2 className="w-5 h-5 animate-spin" /> Зареждане…</div>
        ) : error ? (
          <div className="text-center py-20 text-muted-foreground">{error}<div className="text-xs mt-1 font-mono">{qrId}</div></div>
        ) : kind === "unit" ? (
          <div className="rounded-2xl bg-card border border-border p-5 shadow-sm">
            <div className="h-24 rounded-xl bg-muted flex items-center justify-center text-muted-foreground mb-4">
              {unit.photo_url ? <img src={unit.photo_url} alt="" className="h-full object-contain" /> : <Wrench className="w-9 h-9" />}
            </div>
            <p className="text-lg font-bold">{unit.item_name || "Актив"}</p>
            <p className="text-xs font-mono text-muted-foreground">{unit.qr_id}{unit.model ? ` · ${unit.model}` : ""}</p>
            <div className="mt-2 mb-4 text-sm flex items-center flex-wrap gap-2">
              <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-muted">
                <span style={{ color: st.color }}>●</span> {isMine ? "при теб" : (st.label || unit.status)}
              </span>
              {!isMine && unit.location_name && <span className="text-muted-foreground">{unit.location_type === "employee" ? "при " : ""}{unit.location_name}</span>}
            </div>
            <p className="text-sm mb-4" data-testid="holder">{t("wp11.holder")}: <b>{isMine ? t("wp11.you") : custody?.holder_name || t("wp11.nobody")}</b></p>
            {unit.kind === "vehicle" && isMine && <div className="mb-4"><VehicleCard vehicleId={unit.id} /></div>}
            {renderActions()}
          </div>
        ) : (
          <div className="rounded-2xl bg-card border border-border p-5 text-center">
            <p className="text-sm text-muted-foreground">Това е {TYPE_LABEL[info?.type] || "запис"}:</p>
            <p className="text-lg font-bold mt-1">{info?.name}</p>
            <p className="text-xs font-mono text-muted-foreground mt-2">{qrId}</p>
          </div>
        )}
      </div>
    </div>
  );
}
