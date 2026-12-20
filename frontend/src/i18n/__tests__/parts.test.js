// RC90 WP-00: the per-package label files and their loader.
import fs from "fs";
import path from "path";
import { mergeDeep, partsFromContext, loadParts } from "../parts";

const PARTS_DIR = path.join(__dirname, "..", "parts");

function keyPaths(obj, prefix = "") {
  return Object.entries(obj).flatMap(([k, v]) =>
    v && typeof v === "object" && !Array.isArray(v) ? keyPaths(v, `${prefix}${k}.`) : [`${prefix}${k}`]);
}

function fakeContext(files) {
  const ctx = (key) => files[key];
  ctx.keys = () => Object.keys(files);
  return ctx;
}

describe("i18n parts (RC90 WP-00)", () => {
  test("an empty part changes nothing", () => {
    const base = { nav: { a: "A", b: "B" }, x: "X" };
    expect(mergeDeep(base, {}, {})).toEqual(base);
  });

  test("a part adds keys deep and wins over the base, in name order", () => {
    const base = { nav: { a: "A" }, x: "X" };
    const out = mergeDeep(base, { nav: { b: "B" } }, { nav: { a: "A2" } });
    expect(out).toEqual({ nav: { a: "A2", b: "B" }, x: "X" });
    expect(base).toEqual({ nav: { a: "A" }, x: "X" });
  });

  test("a missing language file and non-object content are ignored", () => {
    const ctx = fakeContext({ "./wp-05.bg.json": { a: 1 }, "./wp-06.en.json": [], "./readme.txt": "x" });
    expect(partsFromContext(ctx)).toEqual({ bg: [{ a: 1 }], en: [] });
    expect(partsFromContext(null)).toEqual({ bg: [], en: [] });
  });

  test("without require.context (Jest) nothing is loaded and nothing breaks", () => {
    expect(loadParts()).toEqual({ bg: [], en: [] });
  });

  test("every part file is a JSON object and bg/en carry the same keys", () => {
    const files = fs.readdirSync(PARTS_DIR).filter((f) => f.endsWith(".json"));
    expect(files.length).toBeGreaterThan(0);
    const byWp = {};
    for (const f of files) {
      const m = /^(wp-\d{2})\.(bg|en)\.json$/.exec(f);
      expect(m).not.toBeNull();
      const data = JSON.parse(fs.readFileSync(path.join(PARTS_DIR, f), "utf8"));
      expect(data && typeof data === "object" && !Array.isArray(data)).toBe(true);
      (byWp[m[1]] = byWp[m[1]] || {})[m[2]] = keyPaths(data).sort();
    }
    for (const [wp, langs] of Object.entries(byWp)) {
      expect({ wp, keys: langs.bg || [] }).toEqual({ wp, keys: langs.en || [] });
    }
  });
});
