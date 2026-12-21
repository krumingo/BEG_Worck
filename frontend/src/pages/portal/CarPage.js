/**
 * RC90 WP-11 / FIX-11 — „Колата“ on the phone (Р193): the car I answer for, what waits for my
 * „Прието“, kilometres and oil change by hand, and „Бон за колата“ → the receipt screen of
 * WP-08 (one upload, not a second one). The manager also has the list „Коли“ of the firm.
 *
 * Not for the worker (Р193(1), Р195) — the body is not even mounted for him, so nothing is
 * asked of the server. The amounts are the server's: a field role gets only his own receipts.
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Camera, ChevronDown, ChevronUp, Receipt, Send } from "lucide-react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { usePortalNav } from "@/lib/portal/navigation";
import { MANAGER_ROLES } from "@/lib/portal/registry";
import { useLoad } from "@/lib/portal/useLoad";
import { warrantyStatus } from "@/lib/warranty";
import HandoverForm from "@/components/assets/HandoverForm";
import PendingHandover from "@/components/assets/PendingHandover";
import VehicleCard, { OilBadge } from "@/components/assets/VehicleCard";
import PortalLayout from "./PortalLayout";
import { BigButton, Empty, LoadState } from "./ui";

export const CAR_ROLES = Object.freeze(["Technician", "Driver", ...MANAGER_ROLES]);
const NEW_RECEIPT = "/portal/receipts/new";
const MY_RECEIPTS = "/portal/receipts";
const items = (url) => API.get(url).then((r) => r.data?.items || []);

/** One car: the card, its dates, and the handover (FLOW-011: it moves only at „Прието“). */
function Car({ car, user, onChanged }) {
  const { t } = useTranslation();
  const [giving, setGiving] = useState(false);
  const state = useLoad(() => API.get(`/assets/custody/unit/${car.id}`).then((r) => r.data), [car.id]);
  const c = state.data;
  const due = c?.custody?.due_back_at;
  const warranty = warrantyStatus(car.purchase_date, car.warranty_months);
  return (
    <div className="space-y-3">
      <VehicleCard vehicleId={car.id} canVoid={MANAGER_ROLES.includes(user?.role)} />
      {(due || warranty.until) && (
        <div className="space-y-1 text-sm" data-testid={`dates-${car.id}`}>
          {due && <p className={c.custody.overdue ? "text-red-500" : ""}>{t("wp11.dueShort")} {due}</p>}
          {warranty.until && <p className={warranty.inWarranty ? "" : "text-muted-foreground"}>{t("wp11.car.warranty", { date: warranty.untilLabel })}</p>}
        </div>
      )}
      <LoadState state={state}>
        {c && <p className="text-sm">{t("wp11.holder")}: <b data-testid={`holder-${car.id}`}>{c.holder_user_id === user?.id ? t("wp11.you") : c.holder_name || t("wp11.nobody")}</b></p>}
        {c?.pending ? (
          <PendingHandover rec={c.pending} showUnit={false} canAccept={c.can_accept} onChanged={onChanged}
            canCancel={c.can_give || c.pending.given_by_user_id === user?.id} />
        ) : giving ? (
          <HandoverForm unitId={car.id} kinds={["people", "warehouses"]} onDone={onChanged} onCancel={() => setGiving(false)} />
        ) : c?.can_give ? (
          <BigButton tone="outline" icon={Send} onClick={() => setGiving(true)} data-testid={`give-${car.id}`}>{t("wp11.car.give")}</BigButton>
        ) : null}
      </LoadState>
    </div>
  );
}

const Name = ({ car }) => (
  <span className="font-semibold text-foreground">{car.name}{car.plate && <span className="ml-2 font-mono text-sm font-normal">{car.plate}</span>}</span>
);

function CarBody({ user, onChanged }) {
  const { t } = useTranslation();
  const { go } = usePortalNav();
  const manager = MANAGER_ROLES.includes(user?.role);
  const [open, setOpen] = useState(null);
  const state = useLoad(async () => {
    const [mine, waiting, all] = await Promise.all([
      items("/assets/vehicles/my"), items("/assets/custody/my-pending"), manager ? items("/assets/vehicles") : []]);
    return { mine, waiting: waiting.filter((r) => r.unit_kind === "vehicle"), all };
  }, [manager]);
  const { mine = [], waiting = [], all = [] } = state.data || {};
  const others = all.filter((v) => !mine.some((m) => m.id === v.id));

  return (
    <LoadState state={state}>
      <div className="space-y-4">
        {waiting.map((r) => <PendingHandover key={r.id} rec={r} canAccept onChanged={onChanged} />)}

        {mine.map((v) => (
          <section key={v.id} className="rounded-2xl border border-border bg-card p-4" data-testid={`my-car-${v.id}`}>
            <h2 className="mb-2 text-lg font-semibold text-foreground">{v.name}</h2>
            <Car car={v} user={user} onChanged={onChanged} />
          </section>
        ))}
        {!mine.length && <Empty testId="no-car">{t("wp11.car.none")}</Empty>}

        <div className="grid gap-2">
          <BigButton icon={Camera} onClick={() => go(NEW_RECEIPT)} data-testid="car-receipt">{t("wp11.car.receipt")}</BigButton>
          <BigButton tone="outline" icon={Receipt} onClick={() => go(MY_RECEIPTS)} data-testid="car-receipts">{t("wp11.car.receipts")}</BigButton>
        </div>

        {manager && (
          <section className="space-y-2" data-testid="all-cars">
            <h2 className="text-lg font-bold text-foreground">{t("wp11.vehicles.title")} ({all.length})</h2>
            {!all.length && <Empty testId="no-cars">{t("wp11.vehicles.none")}</Empty>}
            {others.map((v) => (
              <div key={v.id} className="rounded-2xl border border-border bg-card p-4" data-testid={`car-${v.id}`}>
                <button type="button" aria-expanded={open === v.id} onClick={() => setOpen(open === v.id ? null : v.id)}
                  className="flex min-h-[44px] w-full items-center gap-3 text-left" data-testid={`open-${v.id}`}>
                  <span className="min-w-0 flex-1 space-y-1">
                    <Name car={v} />
                    <span className="block text-sm text-muted-foreground">{v.holder_name || t("wp11.nobody")}{v.km != null && ` · ${Number(v.km).toLocaleString("bg-BG")} ${t("wp11.km.unit")}`}</span>
                    <OilBadge oil={v.oil} />
                  </span>
                  {open === v.id ? <ChevronUp className="h-5 w-5 shrink-0" aria-hidden /> : <ChevronDown className="h-5 w-5 shrink-0" aria-hidden />}
                </button>
                {open === v.id && <div className="mt-3 border-t border-border pt-3"><Car car={v} user={user} onChanged={onChanged} /></div>}
              </div>
            ))}
          </section>
        )}
      </div>
    </LoadState>
  );
}

export default function CarPage() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const [turn, setTurn] = useState(0);
  const again = () => setTurn((n) => n + 1);
  return (
    <PortalLayout title={t("wp11.car.title")} roles={CAR_ROLES} onReload={again} testId="portal-car">
      <CarBody key={turn} user={user} onChanged={again} />
    </PortalLayout>
  );
}
