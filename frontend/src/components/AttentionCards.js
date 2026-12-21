/**
 * RC90 WP-13 (FLOW-015) — the cards „какво чака човек“: неотчетени дни, отчети / заявки /
 * бонове за проверка, неприети доставки, инструменти без място. Counts only, no money
 * (GET /dashboard/attention); a card the server sent as null is not this role's work.
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ChevronDown, ChevronUp } from "lucide-react";
import API from "@/lib/api";
import { formatDate } from "@/lib/i18nUtils";

export const CARD_ORDER = ["unreported_days", "reports_to_approve", "late_reports", "requests_waiting",
  "deliveries_to_accept", "receipts_waiting", "tools_without_place"];

export function AttentionCardsView({ data, t }) {
  const [openList, setOpenList] = useState(false);
  if (!data) return null;
  const shown = CARD_ORDER.filter((k) => data.cards[k]);
  const missing = data.cards.unreported_days;
  return (
    <section className="mb-6 space-y-3" data-testid="attention-cards">
      <h2 className="text-sm font-semibold">{t("wp13.attention.title")}</h2>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {shown.map((k) => (
          <Link key={k} to={data.cards[k].link} data-testid={`attention-${k}`}
            className={`rounded-xl border p-4 hover:border-primary/60 ${data.cards[k].count ? "border-amber-500/40 bg-amber-500/5" : "border-border bg-card"}`}>
            <span className="block text-2xl font-bold tabular-nums">{data.cards[k].count}</span>
            <span className="block text-xs text-muted-foreground">{t(`wp13.attention.${k}`, { days: missing?.days })}</span>
          </Link>
        ))}
      </div>
      {missing?.count > 0 && (
        <div>
          <button type="button" className="text-xs text-primary flex items-center gap-1" data-testid="unreported-toggle"
            aria-expanded={openList} onClick={() => setOpenList(!openList)}>
            {t("wp13.attention.who")} {openList ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
          </button>
          {openList && (
            <ul className="mt-2 divide-y divide-border rounded-lg border border-border" data-testid="unreported-list">
              {missing.items.map((x) => (
                <li key={`${x.user_id}:${x.date}`}>
                  <Link to={x.link} className="flex justify-between gap-3 px-3 py-2 text-sm hover:bg-muted/40">
                    <span>{x.name}</span>
                    <span className="text-muted-foreground">{formatDate(x.date)} · {t(`wp13.attention.state.${x.state}`)}{x.rest_day ? ` · ${t("wp13.attention.restDay")}` : ""}</span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

export default function AttentionCards() {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  useEffect(() => {
    let alive = true;
    API.get("/dashboard/attention").then((r) => { if (alive) setData(r.data); }).catch(() => {});
    return () => { alive = false; };
  }, []);
  return <AttentionCardsView data={data} t={t} />;
}
