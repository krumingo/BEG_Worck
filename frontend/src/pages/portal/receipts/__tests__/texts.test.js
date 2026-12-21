/** RC90 WP-08 — every text key of the screens exists in both languages. */
import fs from "fs";
import path from "path";
import bg from "@/i18n/parts/wp-08.bg.json";
import en from "@/i18n/parts/wp-08.en.json";

const DIR = path.join(__dirname, "..");
const at = (dict, key) => key.split(".").reduce((o, k) => o?.[k], dict.wp08);
const flat = (o, p = "") => Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? flat(v, `${p}${k}.`) : [`${p}${k}`]));
const source = fs.readdirSync(DIR).filter((f) => f.endsWith(".js")).map((f) => fs.readFileSync(path.join(DIR, f), "utf8")).join("\n");

test("bg and en have the same keys, none empty", () => {
  expect(flat(bg).sort()).toEqual(flat(en).sort());
  for (const k of flat(bg.wp08)) { expect(at(bg, k)).toBeTruthy(); expect(at(en, k)).toBeTruthy(); }
});

test("every literal key used in the code exists", () => {
  // the arguments of t(…): plain strings and both sides of a condition
  const keys = new Set();
  for (const m of source.matchAll(/\bt\(([^`()]*?)[),]/g)) {
    const arg = m[1].includes("?") ? m[1].slice(m[1].lastIndexOf("? ")) : m[1];
    for (const s of arg.matchAll(/"([a-zA-Z.]+)"/g)) keys.add(s[1]);
  }
  for (const m of source.matchAll(/"((?:need|lock)\.[a-zA-Z]+)"/g)) keys.add(m[1]);
  expect(keys.size).toBeGreaterThan(80);
  expect([...keys].filter((k) => typeof at(bg, k) !== "string")).toEqual([]);
});

test("the groups built from data are complete", () => {
  const groups = { pay: ["accountable", "own", "card", "bank"], kind: ["goods", "fuel", "vehicle"], kindAsk: ["goods", "fuel", "vehicle"],
    status: ["draft", "submitted", "returned", "approved", "rejected"], inbox: ["submitted", "returned", "approved", "rejected"],
    lineKind: ["material", "consumable", "tool", "machine"], subkind: ["repair", "consumables", "oil", "other"],
    docType: ["cash_receipt", "invoice"], reason: ["noPhoto", "wrongProject", "wrongSum", "other"], office: ["issue", "return", "reimburse"],
    acc: ["issued", "spent_accountable", "paid_own", "returned", "reimbursed", "owesMe", "companyOwes", "atMe", "atPerson", "settledZero"] };
  for (const [g, ks] of Object.entries(groups)) for (const k of ks) expect([`${g}.${k}`, typeof at(bg, `${g}.${k}`)]).toEqual([`${g}.${k}`, "string"]);
});
