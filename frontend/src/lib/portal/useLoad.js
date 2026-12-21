// RC90 WP-02 — load on open, reload on demand; a late answer of an old request is ignored.
import { useCallback, useEffect, useRef, useState } from "react";

export function useLoad(fn, deps) {
  const [state, setState] = useState({ data: null, loading: true, error: null });
  const turn = useRef(0);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const load = useCallback(fn, deps);
  const reload = useCallback(async () => {
    turn.current += 1;
    const mine = turn.current;
    setState((s) => ({ ...s, loading: true, error: null }));
    try {
      const data = await load();
      if (turn.current === mine) setState({ data, loading: false, error: null });
    } catch (error) {
      if (turn.current === mine) setState((s) => ({ ...s, loading: false, error }));
    }
  }, [load]);
  useEffect(() => {
    reload();
    return () => { turn.current += 1; };
  }, [reload]);
  return { ...state, reload };
}
