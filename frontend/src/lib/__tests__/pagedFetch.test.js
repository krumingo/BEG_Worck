// FIX-UI-01: GET /items allows page_size <= 100 — the client pages instead of asking 500.
import { fetchAllPages, MAX_PAGE_SIZE } from "@/lib/pagedFetch";

function fakeServer(total) {
  const rows = Array.from({ length: total }, (_, i) => ({ id: `i${i}` }));
  const calls = [];
  const get = jest.fn(async (path, { params }) => {
    calls.push(params);
    if (params.page_size > 100) {
      const err = new Error("422"); err.response = { status: 422 }; throw err;
    }
    const start = (params.page - 1) * params.page_size;
    return { data: { items: rows.slice(start, start + params.page_size), total,
      page: params.page, page_size: params.page_size,
      total_pages: Math.ceil(total / params.page_size) } };
  });
  return { get, calls };
}

test("reads every page with page_size 100", async () => {
  const { get, calls } = fakeServer(250);
  const items = await fetchAllPages(get, "/items");
  expect(items).toHaveLength(250);
  expect(new Set(items.map((x) => x.id)).size).toBe(250);
  expect(calls.map((c) => c.page)).toEqual([1, 2, 3]);
  expect(calls.every((c) => c.page_size === MAX_PAGE_SIZE)).toBe(true);
});

test("never asks for more than the server allows", async () => {
  const { get, calls } = fakeServer(30);
  await fetchAllPages(get, "/items", { pageSize: 500 });
  expect(calls[0].page_size).toBe(100);
});

test("empty list = one call; extra params are kept", async () => {
  const { get, calls } = fakeServer(0);
  expect(await fetchAllPages(get, "/items", { params: { search: "x" } })).toEqual([]);
  expect(calls).toEqual([{ search: "x", page: 1, page_size: 100 }]);
});

test("a plain array answer is taken as is", async () => {
  const get = jest.fn(async () => ({ data: [{ id: 1 }] }));
  expect(await fetchAllPages(get, "/x")).toEqual([{ id: 1 }]);
  expect(get).toHaveBeenCalledTimes(1);
});

test("stops after maxPages even if the server never ends", async () => {
  const get = jest.fn(async () => ({ data: { items: [{ id: 1 }], total_pages: 1e9 } }));
  await fetchAllPages(get, "/x", { maxPages: 3 });
  expect(get).toHaveBeenCalledTimes(3);
});
