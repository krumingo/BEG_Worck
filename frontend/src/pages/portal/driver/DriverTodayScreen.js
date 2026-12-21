// RC90 WP-06 — the driver's "Днес": only big cards (Р190, Р192, Р193). No "Започвам работа"
// (Р189); the day ends with "🏁 Приключвам за днес".
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Archive, Car, Clock, Flag, Hand, Receipt, Truck } from "lucide-react";
import { useAuth } from "@/contexts/AuthContext";
import { driverDay, tripsApi } from "@/lib/portal/deliveries";
import { LoadState, Notice, PortalScreen, Tile } from "../delivery/ui";
import { useLoad } from "../delivery/hooks";
import { waitingForMe } from "./DriverPoolScreen";
import DayCloseSheet from "./DayCloseSheet";
import { driverLink, DriverOnly, TODAY_PATH, useDuration, useProjectNames } from "./common";

export default function DriverTodayScreen() {
  const { t } = useTranslation();
  return <DriverOnly title={t("wp06.today.title")}><Today /></DriverOnly>;
}

function Today() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { user } = useAuth();
  const duration = useDuration();
  const state = useLoad(async () => {
    const [mine, pool] = await Promise.all([tripsApi.my(), tripsApi.pool()]);
    return { ...mine, pool };
  }, []);
  const { label } = useProjectNames(state.data && state.data.pool);
  const [closing, setClosing] = useState(false);
  const [soon, setSoon] = useState(null);
  const { active = null, trips = [], pool = [] } = state.data || {};
  const day = driverDay(trips);
  const free = waitingForMe(pool, user?.id);
  const invoices = trips.reduce((n, x) => n + (x.invoice_file_ids || []).length, 0);
  const external = (key) => () => {
    const to = driverLink(key);
    if (to) navigate(to, { state: { from: TODAY_PATH } }); else setSoon(key);
  };
  const tripBadge = !active ? null : active.status === "on_road" ? t("wp06.today.running") : (active.lines || []).length;
  return (
    <PortalScreen title={t("wp06.today.title")} home onReload={state.reload} loading={state.loading} testId="driver-today">
      <LoadState state={state}>
        {soon && <Notice tone="warn" testId={`soon-${soon}`} role="status">{t("wp06.today.soon", { name: t(`wp06.today.${soon}`) })}</Notice>}
        <div className="grid grid-cols-2 gap-3">
          <Tile icon={Truck} label={t("wp06.today.trip")} badge={tripBadge} tone="info" onClick={() => navigate("/portal/trip")} testId="tile-trip" />
          <Tile icon={Hand} label={t("wp06.today.pool")} badge={free || null} tone="warn" onClick={() => navigate("/portal/driver/pool")} testId="tile-pool" />
          <Tile icon={Receipt} label={t("wp06.today.invoices")} badge={invoices || null} onClick={() => navigate("/portal/driver/invoices")} testId="tile-invoices" />
          <Tile icon={Clock} label={t("wp06.today.hours")} badge={day.minutes ? duration(day.minutes) : null} onClick={() => navigate("/portal/driver/hours")} testId="tile-hours" />
          <Tile icon={Archive} label={t("wp06.today.history")} onClick={() => navigate("/portal/driver/history")} testId="tile-history" />
          <Tile icon={AlertTriangle} label={t("wp06.today.problem")} onClick={external("problem")} testId="tile-problem" />
          <Tile icon={Car} label={t("wp06.today.car")} onClick={external("car")} testId="tile-car" />
          <Tile icon={Flag} wide label={day.closed && !active ? t("wp06.day.closed_title") : t("wp06.day.title")} tone="ok"
            onClick={() => setClosing(true)} testId="tile-day-close" />
        </div>
        <DayCloseSheet open={closing} onClose={() => setClosing(false)} trips={trips} active={active} label={label} onClosed={state.reload} />
      </LoadState>
    </PortalScreen>
  );
}
