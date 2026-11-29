/**
 * FIX-UI-01: read every page of a paginated list instead of asking for more than
 * the server allows. GET /items accepts page_size ≤ 100 (backend/app/routes/items.py
 * list_items) and answers {items, total, page, page_size, total_pages}; asking for
 * 500 was a 422.
 *
 * `get(path, config)` is an axios-like function (API.get). Stops at the last page,
 * on an empty page, or after `maxPages` (a guard against a server that never ends).
 */
export const MAX_PAGE_SIZE = 100;

export async function fetchAllPages(get, path, { params = {}, pageSize = MAX_PAGE_SIZE, maxPages = 50 } = {}) {
  const size = Math.min(Math.max(1, pageSize), MAX_PAGE_SIZE);
  const all = [];
  for (let page = 1; page <= maxPages; page += 1) {
    const res = await get(path, { params: { ...params, page, page_size: size } });
    const data = res?.data;
    const rows = Array.isArray(data) ? data : (data?.items || []);
    all.push(...rows);
    if (Array.isArray(data)) break;               // not paginated — one answer is all
    const totalPages = Number(data?.total_pages);
    if (!rows.length || !Number.isFinite(totalPages) || page >= totalPages) break;
  }
  return all;
}
