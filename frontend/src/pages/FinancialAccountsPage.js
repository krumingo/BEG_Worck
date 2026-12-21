import { useEffect, useState, useCallback, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "@/contexts/AuthContext";
import API from "@/lib/api";
import { apiErrorText, createKeyHolder, idempotencyHeaders } from "@/lib/idempotency";
import { formatCurrency } from "@/lib/i18nUtils";
import { AccountableOffice } from "@/pages/portal/receipts";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from "@/components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  ArrowLeft,
  Plus,
  Wallet,
  Building2,
  Pencil,
  Trash2,
  Loader2,
  ArrowLeftRight,
} from "lucide-react";

export default function FinancialAccountsPage() {
  const movementKey = useRef(createKeyHolder()).current; // R29: one Idempotency-Key per submission
  const { t } = useTranslation();
  const { user } = useAuth();
  const navigate = useNavigate();
  const [accounts, setAccounts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const canManage = ["Admin", "Owner", "Accountant"].includes(user?.role);

  const [dialogOpen, setDialogOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState(null);
  const [movementOpen, setMovementOpen] = useState(false);
  const [movementType, setMovementType] = useState("transfer"); // transfer | funding
  const [movement, setMovement] = useState({ from_account_id: "", to_account_id: "", amount: "", date: "", note: "" });
  const [formData, setFormData] = useState({
    name: "",
    type: "Cash",
    currency: "EUR",
    opening_balance: 0,
    active: true,
  });

  const fetchData = useCallback(async () => {
    setLoading(true);
    try {
      const res = await API.get("/finance/accounts");
      setAccounts(res.data);
    } catch (err) {
      console.error(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { fetchData(); }, [fetchData]);

  const openCreateDialog = () => {
    setEditingAccount(null);
    setFormData({
      name: "",
      type: "Cash",
      currency: "EUR",
      opening_balance: 0,
      active: true,
    });
    setDialogOpen(true);
  };

  const openEditDialog = (account) => {
    setEditingAccount(account);
    setFormData({
      name: account.name,
      type: account.type,
      currency: account.currency,
      opening_balance: account.opening_balance,
      active: account.active,
    });
    setDialogOpen(true);
  };

  const handleSave = async () => {
    if (!formData.name.trim()) {
      alert(t("validation.required"));
      return;
    }
    setSaving(true);
    try {
      if (editingAccount) {
        await API.put(`/finance/accounts/${editingAccount.id}`, formData);
      } else {
        await API.post("/finance/accounts", formData);
      }
      setDialogOpen(false);
      await fetchData();
    } catch (err) {
      alert(err.response?.data?.detail || t("toast.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const openMovement = () => {
    setMovementType("transfer");
    setMovement({ from_account_id: "", to_account_id: "", amount: "", date: new Date().toISOString().slice(0, 10), note: "" });
    setMovementOpen(true);
  };

  const handleMovement = async () => {
    const amt = parseFloat(movement.amount);
    if (!amt || amt <= 0) { alert("Сумата трябва да е положителна"); return; }
    setSaving(true);
    try {
      if (movementType === "transfer") {
        if (!movement.from_account_id || !movement.to_account_id || movement.from_account_id === movement.to_account_id) {
          alert("Изберете две различни сметки"); setSaving(false); return;
        }
        await API.post("/finance/transfers", {
          from_account_id: movement.from_account_id,
          to_account_id: movement.to_account_id,
          amount: amt, date: movement.date, note: movement.note,
        }, idempotencyHeaders(movementKey.get()));
      } else {
        if (!movement.to_account_id) { alert("Изберете сметка"); setSaving(false); return; }
        await API.post("/finance/account-funding", {
          account_id: movement.to_account_id, amount: amt, date: movement.date, note: movement.note,
        }, idempotencyHeaders(movementKey.get()));
      }
      movementKey.settle();
      setMovementOpen(false);
      await fetchData();
    } catch (err) {
      movementKey.settle(err);
      alert(apiErrorText(err, t("toast.saveFailed")));
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (account) => {    if (!window.confirm(t("finance.confirmDeleteAccount", { name: account.name }))) return;
    try {
      await API.delete(`/finance/accounts/${account.id}`);
      await fetchData();
    } catch (err) {
      alert(err.response?.data?.detail || t("toast.deleteFailed"));
    }
  };

  return (
    <div className="p-8 max-w-[1200px]" data-testid="financial-accounts-page">
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <div className="flex items-center gap-4">
          <Button variant="ghost" size="sm" onClick={() => navigate("/finance")} data-testid="back-btn">
            <ArrowLeft className="w-4 h-4 mr-1" /> {t("common.back")}
          </Button>
          <div>
            <h1 className="text-2xl font-bold text-foreground">{t("finance.financialAccounts")}</h1>
            <p className="text-sm text-muted-foreground mt-1">{t("finance.accountsSubtitle")}</p>
          </div>
        </div>
        {canManage && (
          <div className="flex gap-2">
            <Button variant="outline" onClick={openMovement} data-testid="movement-btn">
              <ArrowLeftRight className="w-4 h-4 mr-2" /> Движение
            </Button>
            <Button onClick={openCreateDialog} data-testid="create-account-btn">
              <Plus className="w-4 h-4 mr-2" /> {t("finance.newAccount")}
            </Button>
          </div>
        )}
      </div>

      {/* Table */}
      {loading ? (
        <div className="flex items-center justify-center py-20">
          <div className="w-8 h-8 border-2 border-primary border-t-transparent rounded-full animate-spin" />
        </div>
      ) : (
        <div className="rounded-xl border border-border bg-card overflow-hidden" data-testid="accounts-table">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="text-xs uppercase tracking-wider text-muted-foreground">{t("finance.accounts")}</TableHead>
                <TableHead className="text-xs uppercase tracking-wider text-muted-foreground">{t("common.type")}</TableHead>
                <TableHead className="text-xs uppercase tracking-wider text-muted-foreground">{t("common.currency")}</TableHead>
                <TableHead className="text-xs uppercase tracking-wider text-muted-foreground text-right">{t("finance.openingBalance")}</TableHead>
                <TableHead className="text-xs uppercase tracking-wider text-muted-foreground text-right">{t("finance.currentBalance")}</TableHead>
                <TableHead className="text-xs uppercase tracking-wider text-muted-foreground">{t("common.status")}</TableHead>
                {canManage && <TableHead className="text-xs uppercase tracking-wider text-muted-foreground text-right">{t("common.actions")}</TableHead>}
              </TableRow>
            </TableHeader>
            <TableBody>
              {accounts.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={canManage ? 7 : 6} className="text-center py-12 text-muted-foreground">
                    <Wallet className="w-10 h-10 mx-auto mb-3 opacity-30" />
                    <p>{t("finance.noAccounts")}</p>
                    {canManage && (
                      <Button variant="outline" className="mt-4" onClick={openCreateDialog}>
                        {t("finance.createFirstAccount")}
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ) : (
                accounts.map((account) => (
                  <TableRow key={account.id} className="table-row-hover" data-testid={`account-row-${account.id}`}>
                    <TableCell>
                      <div className="flex items-center gap-3">
                        <div className={`w-9 h-9 rounded-lg flex items-center justify-center ${
                          account.type === "Cash" ? "bg-amber-500/20" : "bg-blue-500/20"
                        }`}>
                          {account.type === "Cash" ? (
                            <Wallet className="w-4 h-4 text-amber-400" />
                          ) : (
                            <Building2 className="w-4 h-4 text-blue-400" />
                          )}
                        </div>
                        <span className="font-medium text-foreground">{account.name}</span>
                      </div>
                    </TableCell>
                    <TableCell className="text-muted-foreground">{t(`finance.accountType.${account.type.toLowerCase()}`)}</TableCell>
                    <TableCell className="font-mono text-muted-foreground">{account.currency}</TableCell>
                    <TableCell className="text-right font-mono text-muted-foreground">
                      {formatCurrency(account.opening_balance, account.currency)}
                    </TableCell>
                    <TableCell className="text-right font-mono font-medium text-foreground">
                      {formatCurrency(account.current_balance, account.currency)}
                    </TableCell>
                    <TableCell>
                      <Badge variant="outline" className={account.active 
                        ? "bg-emerald-500/20 text-emerald-400 border-emerald-500/30"
                        : "bg-gray-500/20 text-gray-400 border-gray-500/30"
                      }>
                        {account.active ? t("common.active") : t("common.inactive")}
                      </Badge>
                    </TableCell>
                    {canManage && (
                      <TableCell className="text-right">
                        <div className={`flex items-center justify-end gap-1 ${account.kind === "accountable" ? "hidden" : ""}`}>
                          <Button variant="ghost" size="sm" onClick={() => openEditDialog(account)} data-testid={`edit-btn-${account.id}`}>
                            <Pencil className="w-4 h-4" />
                          </Button>
                          <Button 
                            variant="ghost" 
                            size="sm" 
                            className="text-destructive hover:text-destructive"
                            onClick={() => handleDelete(account)}
                            data-testid={`delete-btn-${account.id}`}
                          >
                            <Trash2 className="w-4 h-4" />
                          </Button>
                        </div>
                      </TableCell>
                    )}
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </div>
      )}

      {/* RC90 WP-08: accountable money (Р194) — a person's account moves only through its own actions */}
      {canManage && <div className="mt-8"><AccountableOffice onChanged={fetchData} /></div>}

      {/* Create/Edit Dialog */}
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-[400px] bg-card border-border" data-testid="account-dialog">
          <DialogHeader>
            <DialogTitle>{editingAccount ? t("finance.editAccount") : t("finance.newAccount")}</DialogTitle>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label>{t("finance.accountName")} *</Label>
              <Input
                value={formData.name}
                onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                placeholder={t("finance.accountNamePlaceholder")}
                className="bg-background"
                data-testid="account-name-input"
              />
            </div>
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label>{t("common.type")}</Label>
                <Select value={formData.type} onValueChange={(v) => setFormData({ ...formData, type: v })}>
                  <SelectTrigger className="bg-background" data-testid="account-type-select">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="Cash">{t("finance.accountType.cash")}</SelectItem>
                    <SelectItem value="Bank">{t("finance.accountType.bank")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2">
                <Label>{t("common.currency")}</Label>
                <Select value={formData.currency} onValueChange={(v) => setFormData({ ...formData, currency: v })} disabled={!!editingAccount}>
                  <SelectTrigger className="bg-background" data-testid="account-currency-select">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="EUR">EUR</SelectItem>
                    <SelectItem value="GBP">GBP</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="space-y-2">
              <Label>{t("finance.openingBalance")}</Label>
              <Input
                type="number"
                step="0.01"
                value={formData.opening_balance}
                onChange={(e) => setFormData({ ...formData, opening_balance: parseFloat(e.target.value) || 0 })}
                className="bg-background"
                data-testid="opening-balance-input"
              />
            </div>
            {editingAccount && (
              <div className="flex items-center gap-2">
                <input
                  type="checkbox"
                  id="active"
                  checked={formData.active}
                  onChange={(e) => setFormData({ ...formData, active: e.target.checked })}
                  className="rounded border-border"
                />
                <Label htmlFor="active">{t("common.active")}</Label>
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialogOpen(false)}>{t("common.cancel")}</Button>
            <Button onClick={handleSave} disabled={saving} data-testid="save-account-btn">
              {saving && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
              {editingAccount ? t("common.update") : t("common.create")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Movement dialog — transfer between accounts / fund an account */}
      <Dialog open={movementOpen} onOpenChange={setMovementOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Движение по сметка</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div className="flex gap-1 bg-muted/40 p-1 rounded-md">
              <button type="button" onClick={() => setMovementType("transfer")}
                className={`flex-1 text-sm py-1.5 rounded ${movementType === "transfer" ? "bg-card font-medium" : "text-muted-foreground"}`}>
                Прехвърляне
              </button>
              <button type="button" onClick={() => setMovementType("funding")}
                className={`flex-1 text-sm py-1.5 rounded ${movementType === "funding" ? "bg-card font-medium" : "text-muted-foreground"}`}>
                Захранване
              </button>
            </div>

            {movementType === "transfer" && (
              <div>
                <Label>От сметка</Label>
                <Select value={movement.from_account_id} onValueChange={(v) => setMovement({ ...movement, from_account_id: v })}>
                  <SelectTrigger data-testid="movement-from"><SelectValue placeholder="Изберете сметка" /></SelectTrigger>
                  <SelectContent>
                    {accounts.map((a) => (
                      <SelectItem key={a.id} value={a.id}>{a.name} ({formatCurrency(a.current_balance, a.currency)})</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}

            <div>
              <Label>{movementType === "transfer" ? "Към сметка" : "Сметка"}</Label>
              <Select value={movement.to_account_id} onValueChange={(v) => setMovement({ ...movement, to_account_id: v })}>
                <SelectTrigger data-testid="movement-to"><SelectValue placeholder="Изберете сметка" /></SelectTrigger>
                <SelectContent>
                  {accounts.map((a) => (
                    <SelectItem key={a.id} value={a.id}>{a.name} ({formatCurrency(a.current_balance, a.currency)})</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label>Сума</Label>
                <Input type="number" step="0.01" value={movement.amount} onChange={(e) => setMovement({ ...movement, amount: e.target.value })} data-testid="movement-amount" />
              </div>
              <div>
                <Label>Дата</Label>
                <Input type="date" value={movement.date} onChange={(e) => setMovement({ ...movement, date: e.target.value })} />
              </div>
            </div>

            <div>
              <Label>Бележка (по избор)</Label>
              <Input value={movement.note} onChange={(e) => setMovement({ ...movement, note: e.target.value })} />
            </div>

            <p className="text-xs text-muted-foreground">
              {movementType === "transfer"
                ? "Създава 2 записа: − от едната сметка, + в другата."
                : "Захранване с пари отвън. Не е приход в печалбата."}
            </p>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setMovementOpen(false)}>{t("common.cancel")}</Button>
            <Button onClick={handleMovement} disabled={saving} data-testid="save-movement-btn">
              {saving && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
              {movementType === "transfer" ? "Прехвърли" : "Захрани"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
