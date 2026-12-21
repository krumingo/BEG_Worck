// RC90 WP-08 — the office's side of the accountable money (Р194, Р123, В11): who holds how
// much, „💵 Дай пари“, „Върна ми“, „Изплати“ and „Уреден“. Every movement goes through the
// Payment Core of the server; above the firm's limit „Изплати“ waits for a second person.
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/contexts/AuthContext";
import { apiErrorText, createIdempotencyHolder } from "@/lib/idempotency";
import AccountableReport, { useNames } from "./AccountableReport";
import { parseNum } from "./receiptMath";
import { accountableAccounts, accountableReport, approvePayment, companyAccounts, issueMoney, listPeople, paymentApprovals, reimburse, returnMoney, settleAccount } from "./receiptsApi";
import { BigButton, FIELD, FullSheet, Loading, cash, useText } from "./ui";

const REIMBURSE = "accountable_reimburse";

/** Amount + company account: one form for the three movements. */
function MoneyForm({ kind, accounts, people, max, busy, onSave, onCancel }) {
  const t = useText();
  const [amount, setAmount] = useState(max > 0 ? String(max) : "");
  const [accountId, setAccountId] = useState(accounts.length === 1 ? accounts[0].id : "");
  const [person, setPerson] = useState("");
  const [note, setNote] = useState("");
  const value = parseNum(amount);
  const ok = value > 0 && accountId && (kind !== "issue" || person) && !(max > 0 && value > max + 0.005);
  return (
    <div className="space-y-3 rounded-2xl border border-primary/40 p-4" data-testid={`money-${kind}`}>
      <h3 className="font-semibold">{t(`office.${kind}`)}</h3>
      {kind === "issue" && (
        <select className={FIELD} value={person} aria-label={t("person")} onChange={(e) => setPerson(e.target.value)} data-testid="money-person">
          <option value="">{t("person")}…</option>
          {people.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      )}
      <input className={FIELD} inputMode="decimal" value={amount} placeholder={t("amount")} aria-label={t("amount")} onChange={(e) => setAmount(e.target.value)} data-testid="money-amount" />
      <select className={FIELD} value={accountId} aria-label={t(kind === "return" ? "toAccount" : "fromAccount")} onChange={(e) => setAccountId(e.target.value)} data-testid="money-account">
        <option value="">{t(kind === "return" ? "toAccount" : "fromAccount")}…</option>
        {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
      </select>
      {kind === "issue" && <input className={FIELD} value={note} maxLength={500} placeholder={t("note")} aria-label={t("note")} onChange={(e) => setNote(e.target.value)} />}
      <div className="grid grid-cols-2 gap-2">
        <BigButton variant="outline" onClick={onCancel}>{t("cancel")}</BigButton>
        <BigButton busy={busy} disabled={!ok} onClick={() => onSave({ amount: value, accountId, person, note: note.trim() })} data-testid="money-save">✓ {t("save")}</BigButton>
      </div>
    </div>
  );
}

export default function AccountableOffice({ onChanged }) {
  const t = useText();
  const { user } = useAuth();
  const [items, setItems] = useState(null);
  const [failed, setFailed] = useState(false);
  const [accounts, setAccounts] = useState([]);
  const [people, setPeople] = useState([]);
  const [approvals, setApprovals] = useState([]);   // „Изплати“ above the limit: pending / approved
  const [open, setOpen] = useState(null);           // account_id
  const [report, setReport] = useState(null);
  const [form, setForm] = useState(null);           // issue | return | reimburse
  const [busy, setBusy] = useState(false);
  const keys = useRef({}).current;
  const projectName = useNames();

  const load = useCallback(async () => {
    try {
      const d = await accountableAccounts();
      setItems(d.items || []);
      setFailed(false);
    } catch { setItems([]); setFailed(true); }
    const lists = await Promise.all(["pending", "approved"].map((s) => paymentApprovals(s).catch(() => [])));
    setApprovals(lists.flat().filter((a) => a?.subject?.type === REIMBURSE));
  }, []);
  useEffect(() => {
    load();
    companyAccounts().then(setAccounts).catch(() => setAccounts([]));
    listPeople().then(setPeople).catch(() => setPeople([]));
  }, [load]);
  const show = useCallback(async (id) => {
    setOpen(id);
    setReport(null);
    try { setReport(await accountableReport(id)); } catch (err) { toast.error(apiErrorText(err, t("error"))); setOpen(null); }
  }, []);  // eslint-disable-line react-hooks/exhaustive-deps

  const holder = (what) => (keys[what] = keys[what] || createIdempotencyHolder());
  /** One movement: the same body after a lost answer keeps its key, so it is paid once. */
  const move = async (what, body, call, done) => {
    setBusy(true);
    try {
      const out = await call(body, holder(what).keyFor(what, body));
      holder(what).done();
      toast.success(done(out));
      setForm(null);
      await load();
      if (open) await show(open);
      if (onChanged) onChanged();
    } catch (err) { toast.error(apiErrorText(err, t("error"))); } finally { setBusy(false); }
  };

  const saveForm = (v) => {
    if (form === "issue") {
      return move("issue", { holder_user_id: v.person, amount: v.amount, from_account_id: v.accountId, ...(v.note ? { note: v.note } : {}) }, issueMoney, () => t("office.issued"));
    }
    if (form === "return") {
      return move(`return:${open}`, { to_account_id: v.accountId, amount: v.amount }, (b, k) => returnMoney(open, b, k), () => t("saved"));
    }
    return move(`reimburse:${open}`, { from_account_id: v.accountId, amount: v.amount }, (b, k) => reimburse(open, b, k),
      (out) => t(out.status === 202 ? "office.waitsSecond" : "office.paid"));
  };
  // the requester repeats exactly the approved request, plus its approval
  const payApproved = (a) => move(`approved:${a.id}`, { from_account_id: a.subject.from_account_id, amount: a.amount, approval_id: a.id },
    (b, k) => reimburse(a.subject.account_id, b, k), () => t("office.paid"));
  const approve = (a) => move(`second:${a.id}`, {}, (b, k) => approvePayment(a.id, k), () => t("office.secondDone"));

  if (!items) return <Loading />;
  const nameOf = (id) => items.find((x) => x.account_id === id)?.name || "";
  const current = items.find((x) => x.account_id === open);
  return (
    <section className="space-y-3" data-testid="accountable-office">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">💵 {t("office.title")}</h2>
        <button type="button" className="min-h-[44px] rounded-xl bg-primary px-4 font-semibold text-primary-foreground" onClick={() => setForm("issue")} data-testid="give-money">＋ {t("office.issue")}</button>
      </div>
      {failed && <p className="text-sm text-destructive" role="alert">{t("loadFailed")} <button type="button" className="underline" onClick={load}>{t("retry")}</button></p>}
      {form === "issue" && <MoneyForm kind="issue" accounts={accounts} people={people} busy={busy} onSave={saveForm} onCancel={() => setForm(null)} />}

      {approvals.map((a) => (
        <div key={a.id} className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-500/60 p-3 text-sm" data-testid={`approval-${a.id}`}>
          <span>👛 {t("office.reimburse")}: {nameOf(a.subject.account_id)} — <b>{cash(a.amount, a.currency)}</b></span>
          {a.status === "approved" && a.requested_by === user?.id && <button type="button" disabled={busy} className="min-h-[44px] rounded-xl bg-primary px-4 text-primary-foreground" onClick={() => payApproved(a)} data-testid={`pay-approved-${a.id}`}>✓ {t("office.reimburse")}</button>}
          {a.status === "approved" && a.requested_by !== user?.id && <span>✓ {t("office.secondDone")}</span>}
          {a.status === "pending" && a.requested_by !== user?.id && <button type="button" disabled={busy} className="min-h-[44px] rounded-xl bg-primary px-4 text-primary-foreground" onClick={() => approve(a)} data-testid={`second-${a.id}`}>✓ {t("approve")}</button>}
          {a.status === "pending" && a.requested_by === user?.id && <span data-testid={`waits-${a.id}`}>⏳ {t("office.waitsSecond")}</span>}
        </div>
      ))}

      {!failed && items.length === 0 && <p className="text-sm text-muted-foreground" data-testid="no-accountable">{t("office.none")}</p>}
      <div className="grid gap-2 md:grid-cols-2">
        {items.map((a) => (
          <button key={a.account_id} type="button" onClick={() => show(a.account_id)} data-testid={`holder-${a.account_id}`}
            className="flex items-center justify-between gap-3 rounded-2xl border border-border bg-card p-4 text-left">
            <span><span className="block font-medium">{a.name}</span>
              <span className="block text-xs text-muted-foreground">{a.pending_handovers ? `⏳ ${t("office.pending", { n: a.pending_handovers })} ` : ""}{a.open_receipts ? `🧾 ${a.open_receipts}` : ""}</span></span>
            <span className="text-right"><span className={`block font-mono text-lg font-bold ${a.company_owes > 0 ? "text-amber-600" : ""}`}>{cash(a.company_owes > 0 ? a.company_owes : a.returns_to_company)}</span>
              <span className="block text-xs text-muted-foreground">{t(a.company_owes > 0 ? "acc.companyOwes" : "acc.atPerson")}</span></span>
          </button>
        ))}
      </div>

      {open && (
        <FullSheet title={current?.name} onBack={() => { setOpen(null); setForm(null); }} testId="holder-sheet">
          {!report ? <Loading /> : (
            <>
              <AccountableReport report={report} projectName={projectName} />
              {form && form !== "issue" ? (
                <MoneyForm key={form} kind={form} accounts={accounts} people={people} busy={busy} onSave={saveForm} onCancel={() => setForm(null)}
                  max={form === "return" ? report.returns_to_company : report.company_owes} />
              ) : (
                <div className="grid grid-cols-2 gap-2">
                  {report.returns_to_company > 0 && <BigButton variant="outline" onClick={() => setForm("return")} data-testid="do-return">↩ {t("office.return")}</BigButton>}
                  {report.company_owes > 0 && <BigButton onClick={() => setForm("reimburse")} data-testid="do-reimburse">👛 {t("office.reimburse")}</BigButton>}
                  <BigButton variant="outline" disabled={!report.can_settle || busy} data-testid="do-settle"
                    onClick={() => move(`settle:${open}`, {}, (b, k) => settleAccount(open, "", k), () => t("office.settled"))}>✓ {t("office.settle")}</BigButton>
                </div>
              )}
              {!report.can_settle && <p className="text-sm text-muted-foreground" data-testid="not-settleable">🔒 {t("office.notSettleable")}</p>}
            </>
          )}
        </FullSheet>
      )}
    </section>
  );
}
