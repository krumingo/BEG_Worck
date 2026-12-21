/**
 * RC90 glue-02 — tools that wait for this person's „Прието“, on the home screen of the worker,
 * the technician and the driver: the first ones are answered right here (WP-11), the rest are
 * one tap away on „Инструменти“.
 */
import { Wrench } from "lucide-react";
import { useTranslation } from "react-i18next";
import PendingHandover from "@/components/assets/PendingHandover";

const SHOWN = 2;

export default function HomeHandovers({ records, onOpen, onChanged }) {
  const { t } = useTranslation();
  if (!records || !records.length) return null;
  return (
    <section className="mb-4 space-y-2" data-testid="home-handovers">
      <button type="button" onClick={onOpen} data-testid="home-custody"
        className="flex min-h-[52px] w-full items-center gap-3 rounded-2xl border border-amber-500/50 bg-amber-500/10 px-4 text-left text-sm font-semibold text-foreground active:scale-[0.99]">
        <Wrench className="h-5 w-5 shrink-0 text-amber-500" aria-hidden />{t("wp02.home.custody", { n: records.length })}
      </button>
      {records.slice(0, SHOWN).map((r) => <PendingHandover key={r.id} rec={r} canAccept onChanged={onChanged} />)}
    </section>
  );
}
