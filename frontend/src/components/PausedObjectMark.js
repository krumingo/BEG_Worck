import { useTranslation } from "react-i18next";
import { Badge } from "@/components/ui/badge";

// Р203: the record is for a day on which its object was paused — the reason, or „без причина – за проверка“
export default function PausedObjectMark({ r }) {
  const { t } = useTranslation();
  if (!r?.project_paused) return null;
  const text = r.pause_reason_missing ? t("wp03.badge.pausedNoReason") : `${t("wp03.badge.paused")}${r.pause_reason ? `: ${r.pause_reason}` : ""}`;
  const cls = r.pause_reason_missing ? "bg-red-500/10 text-red-400 border-red-500/30" : "bg-amber-500/10 text-amber-400 border-amber-500/30";
  return <Badge variant="outline" title={text} data-testid="paused-object-mark" className={`text-[8px] px-1 py-0 max-w-[220px] ${cls}`}><span className="truncate">{text}</span></Badge>;
}
