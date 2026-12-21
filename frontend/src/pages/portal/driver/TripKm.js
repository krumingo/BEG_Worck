// RC90 fix-06 — the kilometres of a trip (WP-11, Р193): at the start and at the end, only if the
// driver wants to. They never hold the trip: nothing here disables a button, the number is saved
// on its own call, and a refusal stays in this card.
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Gauge } from "lucide-react";
import { Input } from "@/components/ui/input";
import { carsApi, fmtQty, kmProblem, lastKm, parseKm } from "@/lib/portal/deliveries";
import { Card, Notice } from "../delivery/ui";
import { useSend } from "../delivery/hooks";

/** The cars to choose from (mine first) and what was saved here; loaded once, quietly: without
 * the list the card is simply not shown. */
export function useTripKm() {
  const [cars, setCars] = useState([]);
  const [saved, setSaved] = useState({});          // { [tripId]: { car, start, end, low } }
  useEffect(() => {
    let live = true;
    carsApi.list().then((rows) => { if (live) setCars(rows); }).catch(() => {});
    return () => { live = false; };
  }, []);
  const onSaved = (tripId, moment, car, km, low) => setSaved((s) => ({
    ...s, [tripId]: { ...s[tripId], car, [moment]: km, low: { ...(s[tripId] || {}).low, [moment]: low } } }));
  /** The trip with the kilometres saved a moment ago (the list may still carry the old row). */
  const merge = (trip) => {
    const k = trip && saved[trip.id];
    return k ? { ...trip, vehicle_unit_id: k.car, km_start: k.start ?? trip.km_start, km_end: k.end ?? trip.km_end, km_low: k.low } : trip;
  };
  return { cars, merge, onSaved };
}

export default function TripKm({ trip: raw, moment, kms }) {
  const { t } = useTranslation();
  const { run, busy, error, clearError } = useSend(t);
  const trip = kms.merge(raw);
  const done = trip[`km_${moment}`];
  const mine = kms.cars.filter((c) => c.mine);
  const [text, setText] = useState("");
  const [pick, setPick] = useState("");
  const [editing, setEditing] = useState(false);
  const lastTry = useRef("");                      // a blur and a press on "Запиши" are one saving
  // one car a trip: the server refuses another one after the first reading
  const cars = trip.vehicle_unit_id ? kms.cars.filter((c) => c.id === trip.vehicle_unit_id) : kms.cars;
  const carId = trip.vehicle_unit_id || pick || (mine.length === 1 ? mine[0].id : "");
  const car = cars.find((c) => c.id === carId);
  if (!cars.length) return null;

  const km = parseKm(text);
  const last = car ? lastKm(car, trip) : null;
  const problem = kmProblem(trip, moment, km, last);
  const save = async (chosen = carId) => {
    if (km == null || !chosen || problem === "order") return;
    const what = `${chosen}:${km}`;
    if (lastTry.current === what) return;
    lastTry.current = what;
    const chosenCar = cars.find((c) => c.id === chosen);
    const low = kmProblem(trip, moment, km, chosenCar ? lastKm(chosenCar, trip) : null) === "low";
    const r = await run("km", carsApi.kmUrl(chosen), { km, trip_id: trip.id, moment });
    if (!r) { lastTry.current = ""; return; }
    kms.onSaved(trip.id, moment, chosen, km, low);
    setEditing(false);
    setText("");
  };
  const title = t(`wp06.km.${moment}`);
  if (done != null && !editing) {
    return (
      <Card testId={`km-${moment}`}>
        <div className="flex items-center gap-2 text-sm text-foreground">
          <Gauge className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="min-w-0 flex-1" data-testid={`km-${moment}-value`}>{title}: {fmtQty(done)} {t("wp06.km.unit")}</span>
          <button type="button" className="min-h-[44px] px-2 text-sm text-primary underline" data-testid={`km-${moment}-edit`}
            onClick={() => { lastTry.current = ""; clearError(); setText(String(done)); setEditing(true); }}>{t("wp06.trip.edit")}</button>
        </div>
        {trip.km_low && trip.km_low[moment] && <Notice tone="warn" testId={`km-${moment}-low`}>{t("wp06.km.low_saved")}</Notice>}
      </Card>
    );
  }
  return (
    <Card testId={`km-${moment}`}>
      <label className="mb-2 block text-sm font-semibold text-foreground" htmlFor={`km-${moment}-input`}>
        {title} <span className="font-normal text-muted-foreground">{t("wp06.km.optional")}</span></label>
      {!trip.vehicle_unit_id && kms.cars.length > 1 && (
        <select value={carId} className="mb-2 h-12 w-full rounded-lg border border-input bg-card px-3 text-base text-foreground" aria-label={t("wp06.km.car")}
          data-testid={`km-${moment}-car`} onChange={(e) => { setPick(e.target.value); save(e.target.value); }}>
          <option value="">{t("wp06.km.car")}</option>
          {cars.map((c) => <option key={c.id} value={c.id}>{[c.plate, c.name !== c.plate && c.name].filter(Boolean).join(" · ")}</option>)}
        </select>
      )}
      <div className="flex gap-2">
        <Input id={`km-${moment}-input`} value={text} inputMode="numeric" autoComplete="off" className="h-12 text-base" data-testid={`km-${moment}-input`}
          placeholder={last != null ? t("wp06.km.last", { n: fmtQty(last) }) : ""} onChange={(e) => { clearError(); lastTry.current = ""; setText(e.target.value); }} onBlur={() => save()} />
        <button type="button" onClick={() => save()} disabled={km == null || !carId || problem === "order" || !!busy} data-testid={`km-${moment}-save`}
          className="min-h-[48px] shrink-0 rounded-lg border border-border bg-card px-4 text-sm font-medium text-foreground disabled:opacity-50">{t("wp06.save")}</button>
      </div>
      {text.trim() && km == null && <Notice tone="warn" testId={`km-${moment}-bad`}>{t("wp06.km.bad")}</Notice>}
      {km != null && !carId && <Notice tone="warn" testId={`km-${moment}-pick`}>{t("wp06.km.pick_car")}</Notice>}
      {problem === "order" && <Notice tone="warn" testId={`km-${moment}-order`}>
        {t(moment === "end" ? "wp06.km.below_start" : "wp06.km.above_end", { n: fmtQty(moment === "end" ? trip.km_start : trip.km_end) })}</Notice>}
      {problem === "low" && <Notice tone="warn" testId={`km-${moment}-low`}>{t("wp06.km.low", { n: fmtQty(last) })}</Notice>}
      {error && <Notice tone="warn" testId={`km-${moment}-error`}>{error.text} {t("wp06.km.goes_on")}</Notice>}
    </Card>
  );
}
