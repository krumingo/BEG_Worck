// RC90 WP-06 — small hooks shared by the request, driver and delivery screens.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import API from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { createWriter, refusalText } from "@/lib/portal/deliveries";

/** Load on mount, again when the person comes back to the app, and on `reload()`.
 * The old data stays on the screen while a reload runs or fails. */
export function useLoad(loader, deps = []) {
  const [state, setState] = useState({ data: null, loading: true, error: null });
  const alive = useRef(true);
  const seq = useRef(0);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const load = useCallback(loader, deps);
  const reload = useCallback(async () => {
    const mine = ++seq.current;
    setState((s) => ({ ...s, loading: true }));
    try {
      const data = await load();
      if (alive.current && mine === seq.current) setState({ data, loading: false, error: null });
    } catch (error) {
      if (alive.current && mine === seq.current) setState((s) => ({ data: s.data, loading: false, error }));
    }
  }, [load]);
  useEffect(() => {
    alive.current = true;
    reload();
    const onVisible = () => { if (document.visibilityState === "visible") reload(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => { alive.current = false; document.removeEventListener("visibilitychange", onVisible); };
  }, [reload]);
  return { ...state, reload };
}

/** One action at a time: `run(name, url, body)` → the answer, or null after a refusal whose
 * text is in `error`. A second tap while one runs does nothing. */
export function useSend(t) {
  const writer = useMemo(() => createWriter(), []);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);          // { text, err }
  const lock = useRef(false);
  const run = useCallback(async (name, url, body) => {
    if (lock.current) return null;
    lock.current = true;
    setBusy(name);
    setError(null);
    try {
      return await writer(url, body);
    } catch (err) {
      setError({ text: refusalText(err, t), err });
      return null;
    } finally {
      lock.current = false;
      setBusy(null);
    }
  }, [writer, t]);
  return { run, busy, error, clearError: useCallback(() => setError(null), []) };
}

/** The session user with `field_warehouse_rights`. Right after a login the user comes from
 * POST /auth/login, which does not carry the flag — then GET /auth/me is asked once.
 * `known` is false until the answer is here (the buttons wait instead of guessing). */
export function useFieldUser() {
  const { user } = useAuth();
  const [flag, setFlag] = useState(undefined);
  const own = user ? user.field_warehouse_rights : undefined;
  useEffect(() => {
    if (!user || own !== undefined) return undefined;
    let live = true;
    API.get("/auth/me")
      .then((r) => live && setFlag(!!(r.data && r.data.field_warehouse_rights)))
      .catch(() => live && setFlag(false));
    return () => { live = false; };
  }, [user, own]);
  const value = own !== undefined ? own : flag;
  const full = useMemo(() => (user ? { ...user, field_warehouse_rights: value === true } : null), [user, value]);
  return { user: full, known: value !== undefined };
}
