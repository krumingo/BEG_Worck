/**
 * RC90 WP-09 (BOT6-05, Р76) — the firm's AI key, model and switch. Only the Owner sees it.
 *
 * The key goes one way: it is sent once with PUT /ai/settings and dropped from the screen; the
 * server answers only "there is a key, ending in …". The models are the ones Anthropic gives for
 * that key (GET /ai/settings?with_models=true) — no model name lives in the code.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { CheckCircle2, KeyRound, Loader2, RefreshCw, Sparkles, Trash2 } from "lucide-react";
import { toast } from "sonner";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { apiErrorText } from "@/lib/idempotency";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";

const PATH = "/ai/settings";
const MIN_KEY = 8;                                       // as AISettingsUpdate on the server

export default function AiSettings() {
  const { user } = useAuth();
  return user?.role === "Owner" ? <Card /> : null;
}

function Card() {
  const { t } = useTranslation();
  const [view, setView] = useState(null);                // the server's answer, never with a key
  const [failed, setFailed] = useState(false);
  const [found, setFound] = useState(null);              // {status, models}
  const [checking, setChecking] = useState(false);
  const [keyText, setKeyText] = useState("");
  const [busy, setBusy] = useState(false);
  const asked = useRef(0);                               // only the newest list counts

  const check = useCallback(async () => {
    const mine = ++asked.current;
    setChecking(true);
    let next;
    try {
      const { data } = await API.get(PATH, { params: { with_models: true } });
      next = { status: data.models_status, models: data.models || [] };
    } catch { next = { status: "unavailable", models: [] }; }
    if (mine !== asked.current) return;
    setFound(next);
    setChecking(false);
  }, []);

  const show = useCallback((data, keyChanged) => {
    setView(data);
    if (!keyChanged) return;
    asked.current += 1;                                  // a list of the previous key is void
    setFound(null);
    setChecking(false);
    if (data.key_configured) check();
  }, [check]);

  useEffect(() => {
    let live = true;
    API.get(PATH).then(({ data }) => { if (live) show(data, true); }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; asked.current += 1; };
  }, [show]);

  const save = async (body, done) => {
    if (busy) return;
    setBusy(true);
    const keyChanged = "api_key" in body || "clear_api_key" in body;
    try {
      const { data } = await API.put(PATH, body);
      if (keyChanged) setKeyText("");
      show(data, keyChanged);
      toast.success(done);
    } catch (err) { toast.error(apiErrorText(err, t("aiSettings.error"))); } finally { setBusy(false); }
  };

  if (failed) return <Frame t={t}><p className="text-sm text-destructive" role="alert">{t("aiSettings.loadFailed")}</p></Frame>;
  if (!view) return <Frame t={t}><Loader2 className="h-4 w-4 animate-spin" /></Frame>;

  const hasKey = view.key_configured;
  const ready = hasKey && !!view.model;
  const state = view.available ? "on" : !hasKey ? "noKey" : !view.model ? "noModel" : "off";
  const key = keyText.trim();
  const keyOk = key.length >= MIN_KEY && !/\s/.test(key);
  const models = found?.models || [];
  const listed = models.some((m) => m.id === view.model);

  const removeKey = () => {
    if (window.confirm(t("aiSettings.removeConfirm"))) save({ clear_api_key: true }, t("aiSettings.keyRemoved"));
  };

  return (
    <Frame t={t} badge={<Badge variant={view.available ? "default" : "outline"} className="shrink-0 whitespace-nowrap" data-testid="ai-state">{t(`aiSettings.badge.${state}`)}</Badge>}>
      <p className="mb-4 text-sm" data-testid="ai-state-text">{t(`aiSettings.state.${state}`)}</p>

      <div className="space-y-2 border-t border-border py-4">
        <Label htmlFor="ai-key" className="flex items-center gap-2"><KeyRound className="h-4 w-4" />{t("aiSettings.key")}</Label>
        {view.key_source === "settings" && (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm" data-testid="ai-key-stored">{t("aiSettings.keyStored")} <span className="font-mono">…{view.key_last4}</span></p>
            <Button variant="outline" size="sm" onClick={removeKey} disabled={busy} data-testid="ai-key-remove"><Trash2 className="mr-1 h-4 w-4" />{t("aiSettings.remove")}</Button>
          </div>
        )}
        {view.key_source === "env" && <p className="text-sm" data-testid="ai-key-env">{t("aiSettings.keyFromServer")}</p>}
        {view.stored_key_unreadable && <p className="text-sm text-destructive" role="alert" data-testid="ai-key-unreadable">{t("aiSettings.keyUnreadable")}</p>}
        {view.can_store_key ? (
          <>
            <form className="flex flex-col gap-2 sm:flex-row" onSubmit={(e) => { e.preventDefault(); if (keyOk) save({ api_key: key }, t("aiSettings.keySaved")); }}>
              <Input id="ai-key" type="password" autoComplete="new-password" spellCheck={false} maxLength={400} value={keyText} disabled={busy}
                onChange={(e) => setKeyText(e.target.value)} placeholder={t(hasKey ? "aiSettings.keyNew" : "aiSettings.keyPaste")}
                className="bg-background sm:flex-1" data-testid="ai-key-input" />
              <Button type="submit" disabled={busy || !keyOk} data-testid="ai-key-save">{t("aiSettings.keySave")}</Button>
            </form>
            <p className="text-xs text-muted-foreground">{t("aiSettings.keyHint")}</p>
          </>
        ) : <p className="text-sm text-amber-600" data-testid="ai-key-no-store">{t("aiSettings.cannotStore")}</p>}
      </div>

      {hasKey && (
        <div className="space-y-2 border-t border-border py-4">
          <Label htmlFor="ai-model">{t("aiSettings.model")}</Label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <select id="ai-model" value={view.model || ""} disabled={busy || !models.length} data-testid="ai-model"
              onChange={(e) => save({ model: e.target.value }, t("aiSettings.modelSaved"))}
              className="h-10 w-full min-w-0 rounded-md sm:flex-1 border border-input bg-background px-3 text-sm">
              {!view.model && <option value="" disabled>{t("aiSettings.modelPick")}</option>}
              {view.model && !listed && <option value={view.model}>{view.model}</option>}
              {models.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
            <Button variant="outline" onClick={check} disabled={busy || checking} data-testid="ai-check">
              {checking ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-1 h-4 w-4" />}{t("aiSettings.check")}
            </Button>
          </div>
          {found && !checking && (found.status === "ok"
            ? <p className="flex items-center gap-1 text-xs text-muted-foreground" data-testid="ai-check-result"><CheckCircle2 className="h-3 w-3" />{t("aiSettings.check_ok")}</p>
            : <p className="text-sm text-destructive" role="alert" data-testid="ai-check-result">{t(`aiSettings.check_${found.status}`)}</p>)}
          {found?.status === "ok" && view.model && !listed && <p className="text-sm text-amber-600" data-testid="ai-model-gone">{t("aiSettings.modelNotListed")}</p>}
        </div>
      )}

      <div className="flex items-center justify-between gap-3 border-t border-border pt-4">
        <Label htmlFor="ai-on">{t("aiSettings.enabled")}</Label>
        <Switch id="ai-on" checked={view.enabled} disabled={busy || (!ready && !view.enabled)} data-testid="ai-toggle"
          onCheckedChange={(on) => save({ enabled: on }, t(on ? "aiSettings.turnedOn" : "aiSettings.turnedOff"))} />
      </div>
    </Frame>
  );
}

function Frame({ t, badge, children }) {
  return (
    <div className="mt-4 rounded-xl border border-border bg-card p-4" data-testid="ai-settings">
      <div className="mb-1 flex items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 font-semibold"><Sparkles className="h-4 w-4 shrink-0" />{t("aiSettings.title")}</h3>
        {badge}
      </div>
      <p className="mb-3 text-sm text-muted-foreground">{t("aiSettings.hint")}</p>
      {children}
    </div>
  );
}
