// RC90 WP-02 — test helper (not imported by the app): the real Bulgarian labels for the screen
// tests, because Jest has no require.context and i18n/parts.js loads nothing there. A missing
// key comes back as the key itself, so a test that looks for the text fails.
import bg from "@/i18n/bg.json";
import part from "@/i18n/parts/wp-02.bg.json";
import wp01 from "@/i18n/parts/wp-01.bg.json";
import wp16 from "@/i18n/parts/wp-16.bg.json";
import wp03 from "@/i18n/parts/wp-03.bg.json";
import wp10 from "@/i18n/parts/wp-10.bg.json";
import wp11 from "@/i18n/parts/wp-11.bg.json";
import { mergeDeep } from "@/i18n/parts";

const LABELS = mergeDeep(bg, wp01, wp03, wp10, wp11, part, wp16);
export function tBg(key, opts) {
  const v = key.split(".").reduce((o, k) => (o ? o[k] : undefined), LABELS);
  if (typeof v !== "string") return typeof opts === "string" ? opts : key;
  return v.replace(/\{\{(\w+)\}\}/g, (_, k) => (opts && opts[k] !== undefined ? String(opts[k]) : ""));
}
export const refuse = (status, detail) => Object.assign(new Error("refused"), { response: { status, data: { detail } } });
