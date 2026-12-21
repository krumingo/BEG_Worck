/** RC90 WP-13 — the CSV export reads page by page: the server allows page_size ≤ 100. */
import fs from "fs";
import path from "path";
import { fetchAllPages } from "@/lib/pagedFetch";

test("the export never asks for more than the server allows", () => {
  const src = fs.readFileSync(path.join(__dirname, "../FinanceDetailsPage.js"), "utf8");
  expect(src).not.toMatch(/page_size=\d{4,}/);
  expect(src).toMatch(/fetchAllPages\(API\.get, "\/reports\/finance-details\/transactions"/);
});

test("250 rows arrive in three pages, with the filters kept", async () => {
  const get = jest.fn((_path, { params }) => Promise.resolve({ data: {
    items: Array.from({ length: params.page === 3 ? 50 : 100 }, (_, i) => ({ id: `${params.page}-${i}` })), total_pages: 3 } }));
  const rows = await fetchAllPages(get, "/reports/finance-details/transactions", { params: { date_from: "2026-01-01" }, maxPages: 1000 });
  expect(rows).toHaveLength(250);
  expect(get.mock.calls.map(([, c]) => c.params)).toEqual([1, 2, 3].map((page) => ({ date_from: "2026-01-01", page, page_size: 100 })));
});
