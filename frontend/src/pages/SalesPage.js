/**
 * SalesPage (/sales) — RC90 WP-15: „Продажби“ by client: offers → acts → invoiced → received
 * → due (GET /sales/overview, a projection over the official registers), and below it the
 * history of the old warehouse sales. The „Нова продажба“ window is not opened from here any
 * more: its server route is closed (410) — a sale starts from an offer.
 */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { FileText, Loader2, ShoppingCart } from "lucide-react";
import API from "@/lib/api";
import { apiErrorText } from "@/lib/idempotency";
import { money } from "@/lib/dataControl";
import { Button } from "@/components/ui/button";
import {
  Table, TableBody, TableCell, TableFooter, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import SalesHistoryTable from "@/components/sales/SalesHistoryTable";

const NET = ["offers_sent_net", "offers_accepted_net", "acts_net"];
const GROSS = ["invoiced_gross", "received_gross", "due_gross"];

export default function SalesPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState("");

  useEffect(() => {
    API.get("/sales/overview").then((r) => setData(r.data))
      .catch((err) => setFailed(apiErrorText(err, t("common.error"))));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const cells = (r) => [...NET, ...GROSS].map((k) => (
    <TableCell key={k} className={`text-right font-mono ${k === "due_gross" && r[k] > 0 ? "text-red-400" : ""}`}>{money(r[k])}</TableCell>
  ));
  return (
    <div className="space-y-6 p-4 md:p-6" data-testid="sales-page">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="rounded-lg bg-primary/10 p-2"><ShoppingCart className="h-6 w-6 text-primary" /></div>
          <div>
            <h1 className="text-2xl font-bold">{t("wp15.sales.title")}</h1>
            <p className="text-sm text-muted-foreground">{t("wp15.sales.subtitle")}</p>
          </div>
        </div>
        <Button onClick={() => navigate("/offers/new")} data-testid="sales-new-offer">
          <FileText className="mr-2 h-4 w-4" />{t("wp15.sales.newOffer")}
        </Button>
      </div>
      {failed && <p className="text-sm text-red-400" role="alert">{failed}</p>}
      {!data && !failed && <Loader2 className="mx-auto h-8 w-8 animate-spin" />}
      {data && data.clients.length === 0 && (
        <p className="py-8 text-center text-muted-foreground" data-testid="sales-empty">{t("wp15.sales.empty")}</p>
      )}
      {data && data.clients.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-border">
          <Table data-testid="sales-overview">
            <TableHeader><TableRow>
              <TableHead>{t("wp15.sales.client")}</TableHead>
              {[...NET, ...GROSS].map((k) => (
                <TableHead key={k} className="text-right">
                  {t(`wp15.sales.col.${k}`)}
                  <span className="block text-[10px] font-normal text-muted-foreground">{t(NET.includes(k) ? "wp15.sales.net" : "wp15.sales.gross")}</span>
                </TableHead>
              ))}
            </TableRow></TableHeader>
            <TableBody>
              {data.clients.map((r) => (
                <TableRow key={r.client_id || "none"} data-testid={`sales-row-${r.client_id || "none"}`}
                  className={r.client_id ? "cursor-pointer hover:bg-muted/30" : ""}
                  onClick={() => r.client_id && navigate(`/clients/${r.client_id}`)}>
                  <TableCell className="font-medium">{r.client_name || t("wp15.sales.noClient")}</TableCell>
                  {cells(r)}
                </TableRow>
              ))}
            </TableBody>
            <TableFooter><TableRow>
              <TableCell>{t("wp15.sales.total")}</TableCell>{cells(data.totals)}
            </TableRow></TableFooter>
          </Table>
        </div>
      )}
      <section className="space-y-2">
        <h2 className="text-lg font-semibold">{t("wp15.sales.history")}</h2>
        <SalesHistoryTable />
      </section>
    </div>
  );
}
