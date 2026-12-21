import { useState, useEffect, useCallback, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import API from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ArrowLeft, Loader2, QrCode, Truck, Wrench, Send, Warehouse, X } from "lucide-react";
import { toast } from "sonner";
import HandoverForm from "@/components/assets/HandoverForm";
import PendingHandover from "@/components/assets/PendingHandover";
import VehicleCard from "@/components/assets/VehicleCard";

// "https://host/s/QR-000012" -> "QR-000012";  plain "QR-000012" -> "QR-000012"
function parseCode(raw) {
  if (!raw) return "";
  const m = String(raw).match(/\/s\/([^/?#]+)/);
  return (m ? m[1] : String(raw)).trim();
}

export default function MyToolsPage() {
  const navigate = useNavigate();
  const { user } = useAuth();
  const { t } = useTranslation();
  const [loading, setLoading] = useState(true);
  // RC90 WP-11: what I answer for, what waits for my „Прието“; an asset I gave stays mine
  // until the other one accepts it (it carries its `pending` handover)
  const [mine, setMine] = useState({ items: [], incoming: [] });
  const [failed, setFailed] = useState(false);
  const [actionFor, setActionFor] = useState(null); // { id, start: "people" | "warehouses" }

  // scanning
  const [scanning, setScanning] = useState(false);
  const [scanErr, setScanErr] = useState("");
  const [code, setCode] = useState("");
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const rafRef = useRef(null);

  const load = useCallback(async () => {
    if (!user?.id) return;
    try {
      const r = await API.get("/assets/custody/my");
      setMine({ items: r.data?.items || [], incoming: r.data?.incoming || [] });
      setFailed(false);
    } catch (err) {
      setFailed(true);
      toast.error(t("wp11.error"));
    } finally {
      setLoading(false);
    }
  }, [user, t]);

  useEffect(() => { load(); }, [load]);

  const stopScan = useCallback(() => {
    if (rafRef.current) { cancelAnimationFrame(rafRef.current); rafRef.current = null; }
    if (streamRef.current) { streamRef.current.getTracks().forEach((t) => t.stop()); streamRef.current = null; }
    setScanning(false);
  }, []);

  useEffect(() => () => stopScan(), [stopScan]);

  const onCode = (raw) => {
    const c = parseCode(raw);
    if (!c) return;
    stopScan();
    navigate(`/s/${c}`);
  };

  const startScan = async () => {
    setScanErr(""); setScanning(true);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
      streamRef.current = stream;
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        videoRef.current.setAttribute("playsinline", "true");
        await videoRef.current.play().catch(() => {});
      }
      let detector = null;
      if ("BarcodeDetector" in window) {
        try { detector = new window.BarcodeDetector({ formats: ["qr_code"] }); } catch { detector = null; }
      }
      if (!detector) {
        setScanErr("Този телефон не поддържа авто-сканиране. Въведи кода ръчно отдолу.");
        return;
      }
      const tick = async () => {
        if (!streamRef.current || !videoRef.current) return;
        try {
          const codes = await detector.detect(videoRef.current);
          if (codes && codes.length) { onCode(codes[0].rawValue || ""); return; }
        } catch { /* keep scanning */ }
        rafRef.current = requestAnimationFrame(tick);
      };
      rafRef.current = requestAnimationFrame(tick);
    } catch (err) {
      setScanErr("Няма достъп до камерата. Въведи кода ръчно отдолу.");
    }
  };

  const tools = mine.items;
  const changed = () => { setActionFor(null); load(); };

  return (
    <div className="min-h-screen bg-background p-4 max-w-md mx-auto">
      <div className="flex items-center gap-2 mb-4">
        <Button variant="ghost" size="sm" onClick={() => navigate("/tech")}><ArrowLeft className="w-4 h-4" /></Button>
        <h1 className="text-lg font-bold">Моите инструменти</h1>
      </div>

      {scanning ? (
        <div className="mb-4">
          <div className="relative rounded-2xl overflow-hidden bg-black aspect-square">
            <video ref={videoRef} className="w-full h-full object-cover" muted autoPlay playsInline />
            <div className="absolute inset-8 border-2 border-white/80 rounded-2xl pointer-events-none" />
            <Button size="sm" variant="secondary" onClick={stopScan} className="absolute top-2 right-2"><X className="w-4 h-4" /></Button>
          </div>
          <p className="text-center text-xs text-muted-foreground mt-2">Насочи камерата към QR стикера на инструмента</p>
          {scanErr && <p className="text-center text-xs text-amber-500 mt-1">{scanErr}</p>}
          <div className="flex gap-2 mt-3">
            <Input placeholder="или въведи код (QR-000012)" value={code} onChange={(e) => setCode(e.target.value)} />
            <Button onClick={() => onCode(code)}>Отвори</Button>
          </div>
        </div>
      ) : (
        <Button onClick={startScan} className="w-full h-12 rounded-2xl mb-4 flex items-center justify-center gap-2">
          <QrCode className="w-5 h-5" /> Сканирай инструмент
        </Button>
      )}

      {mine.incoming.length > 0 && (
        <div className="mb-4 space-y-2" data-testid="incoming">
          <p className="text-xs font-semibold text-amber-500">{t("wp11.my.incoming", { n: mine.incoming.length })}</p>
          {mine.incoming.map((r) => <PendingHandover key={r.id} rec={r} canAccept onChanged={changed} />)}
        </div>
      )}

      <p className="text-xs text-muted-foreground mb-2">{t("wp11.my.held", { n: tools.length })}</p>
      {loading ? (
        <div className="py-12 flex justify-center"><Loader2 className="w-6 h-6 animate-spin text-muted-foreground" /></div>
      ) : failed ? (
        <div className="py-10 text-center text-sm">
          <p className="text-muted-foreground mb-3">{t("wp11.error")}</p>
          <Button variant="outline" onClick={load}>{t("wp11.retry")}</Button>
        </div>
      ) : tools.length === 0 ? (
        <div className="py-10 text-center text-muted-foreground text-sm">{t("wp11.my.none")}</div>
      ) : (
        <div className="flex flex-col gap-2">
          {tools.map((it) => (
            <div key={it.id} className="rounded-xl border border-border p-3" data-testid={`mine-${it.id}`}>
              <div className="flex items-center gap-3">
                {it.kind === "vehicle" ? <Truck className="w-5 h-5 text-muted-foreground shrink-0" /> : <Wrench className="w-5 h-5 text-muted-foreground shrink-0" />}
                <div className="flex-1 min-w-0">
                  <p className="text-sm font-semibold truncate">{it.item_name || "Актив"}{it.model ? ` · ${it.model}` : ""}</p>
                  <p className="text-[11px] text-muted-foreground font-mono">{it.qr_id}</p>
                </div>
              </div>
              {it.kind === "vehicle" && <div className="mt-3"><VehicleCard vehicleId={it.id} /></div>}
              {it.pending ? (
                <div className="mt-3"><PendingHandover rec={it.pending} showUnit={false} canCancel canAccept={it.pending.recipient_type === "guest"} onChanged={changed} /></div>
              ) : actionFor?.id === it.id ? (
                <div className="mt-3"><HandoverForm key={actionFor.start} unitId={it.id} start={actionFor.start} onDone={changed} onCancel={() => setActionFor(null)} /></div>
              ) : (
                <div className="mt-2 flex gap-2">
                  <Button variant="outline" className="flex-1 h-11" onClick={() => setActionFor({ id: it.id, start: "people" })} data-testid={`give-${it.id}`}><Send className="w-3.5 h-3.5 mr-1" />{t("wp11.give.button")}</Button>
                  <Button variant="outline" className="flex-1 h-11" onClick={() => setActionFor({ id: it.id, start: "warehouses" })} data-testid={`return-${it.id}`}><Warehouse className="w-3.5 h-3.5 mr-1" />{t("wp11.return")}</Button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
