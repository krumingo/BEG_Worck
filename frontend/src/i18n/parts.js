// RC90 WP-00 (docs/ops/MASTER_PLAN_90.md B1.3): every package keeps its own labels in
// frontend/src/i18n/parts/wp-<NN>.bg.json / wp-<NN>.en.json, so bg.json / en.json stay with WP-00
// and parallel packages never edit the same JSON. A part is merged OVER the base file (deep merge,
// files in name order). A missing or empty part changes nothing; where require.context does not
// exist (Jest) no part is loaded.

export function isPlainObject(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

export function mergeDeep(base, ...parts) {
  const out = { ...base };
  for (const part of parts) {
    if (!isPlainObject(part)) continue;
    for (const [k, v] of Object.entries(part)) {
      out[k] = isPlainObject(v) && isPlainObject(out[k]) ? mergeDeep(out[k], v) : v;
    }
  }
  return out;
}

export function partsFromContext(ctx) {
  const out = { bg: [], en: [] };
  if (!ctx || typeof ctx.keys !== "function") return out;
  for (const key of ctx.keys().slice().sort()) {
    const m = /\.(bg|en)\.json$/.exec(key);
    if (!m) continue;
    const mod = ctx(key);
    const data = mod && mod.default !== undefined ? mod.default : mod;
    if (isPlainObject(data)) out[m[1]].push(data);
  }
  return out;
}

export function loadParts() {
  let ctx = null;
  try {
    // webpack resolves this at build time; it only picks the files that exist
    ctx = require.context("./parts", false, /\.(bg|en)\.json$/);
  } catch (e) {
    ctx = null;
  }
  return partsFromContext(ctx);
}
