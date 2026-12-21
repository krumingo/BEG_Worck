/**
 * RC90 WP-02 — Р191 „Връщане назад“: every screen but the home one has the bar
 * „‹ Назад — към <екран>“, it goes back exactly where the person came from, the phone's own
 * back does the same, an open sheet closes first, and the bottom bar starts a new path.
 *
 * How: a portal link carries the address it was pressed on in the router state
 * ({ from: "/portal/projects" }), so the browser history IS the remembered path — both backs are
 * one step in it. A bottom tab carries no state → no "from" → back goes to the home screen.
 */
import { useCallback, useEffect, useRef } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { PORTAL, screenKey } from "./registry";

export function usePortalNav() {
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state && location.state.from) || null;
  const here = `${location.pathname}${location.search || ""}`;
  const go = useCallback((to) => navigate(to, { state: { from: here } }), [navigate, here]);
  const back = useCallback(() => {
    if (from) navigate(-1);
    else navigate(PORTAL.home, { replace: true });
  }, [navigate, from]);
  return { go, back, backKey: screenKey(from ? from.split("?")[0] : PORTAL.home), from };
}

let seq = 0;
let closing = null;                 // a layer whose history step is about to be taken back
const openLayers = () => (window.history.state && window.history.state.portalLayers) || [];

function pushLayer(id) {
  const layers = openLayers();
  if (closing && layers[layers.length - 1] === closing) {
    // One sheet gave way to the next in the same moment („над 8 ч“ → „Причина“): the new one
    // takes over its step, otherwise the delayed back would close the new sheet.
    closing = null;
    window.history.replaceState({ ...window.history.state, portalLayers: [...layers.slice(0, -1), id] }, "");
    return;
  }
  window.history.pushState({ ...window.history.state, portalLayers: [...layers, id] }, "");
}
function popLayer(id) {
  if (!openLayers().includes(id)) return;
  closing = id;
  setTimeout(() => {
    if (closing !== id) return;
    closing = null;
    if (openLayers().includes(id)) window.history.back();
  }, 0);
}

/** An open sheet / full-screen picker is one step of the phone's back: back closes it first. */
export function useBackCloses(open, onClose) {
  const id = useRef(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    if (open && !id.current) {
      seq += 1;
      id.current = `layer-${seq}`;
      pushLayer(id.current);
    } else if (!open && id.current) {
      const mine = id.current;
      id.current = null;
      popLayer(mine);
    }
  }, [open]);
  useEffect(() => {
    const onPop = () => {
      if (!id.current || openLayers().includes(id.current)) return;
      id.current = null;
      close.current();
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
}
