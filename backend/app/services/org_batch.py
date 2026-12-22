"""
RC90 fix-r4 — one read per collection for a screen over EVERY object of the company.

The org-wide screens (``GET /org/objects-cash``, ``/org/pnl-overview``, ``/org/pnl-attribution``)
compute the same per-object figures as the object's own screen, object by object. Each object
costs ~40 reads, so 120 objects cost ~5 000 round trips plus the same company-wide reads again
and again (the :8091 test data, 22.12.2026: 504 after 300 s, 63 s, 95 s).

``org_batch(org_id)`` opens a request-scoped batch. Inside it the readers below answer a
per-object read from ONE company-wide read of the same collection with the same conditions,
split by the object in memory; outside it they run the caller's own query unchanged. So the
figures are computed by the same code with the same rule — only the number of reads changes.

* ``find_many(tenant, coll, query, projection, *, base, path, values, …)`` — the caller's
  ``query`` is ``{**base, path: {"$in": values}}`` (or ``path: value``, see ``find_eq``). In a
  batch: ``coll.find(base, projection)`` once, then the documents whose ``path`` matches, in the
  order of that read (the natural / sorted order of the same query), with the same limit.
* ``memo(key, make)`` — a company-wide result computed once per batch (e.g. the warehouse
  cutover, the overhead publish pointers, the „фактури за разпределяне“).

Read only; nothing is stored between requests (a batch lives for one ``async with``).
"""
from __future__ import annotations

import copy
import json
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

_CURRENT: ContextVar[Optional["OrgBatch"]] = ContextVar("rc90_org_batch", default=None)


class OrgBatch:
    def __init__(self, org_id: str):
        self.org_id = org_id
        self._memo: Dict[Any, Any] = {}
        self._reads: Dict[str, Tuple[List[dict], Dict[Any, List[int]]]] = {}
        self.reads = 0                      # company-wide reads made (for the tests)

    async def memo(self, key: Any, make: Callable[[], Awaitable[Any]]) -> Any:
        if key not in self._memo:
            self._memo[key] = await make()
        return self._memo[key]


@asynccontextmanager
async def org_batch(org_id: str):
    """``async with org_batch(org_id):`` — the per-object readers share company-wide reads."""
    outer = _CURRENT.get()
    if outer is not None and outer.org_id == org_id:
        yield outer                          # nested: the outer batch already serves
        return
    token = _CURRENT.set(OrgBatch(org_id))
    try:
        yield _CURRENT.get()
    finally:
        _CURRENT.reset(token)


def current(org_id: Any) -> Optional[OrgBatch]:
    """The open batch of ``org_id`` (``None`` outside one, or for another company)."""
    b = _CURRENT.get()
    return b if b is not None and org_id is not None and b.org_id == org_id else None


async def memo(org_id: Any, key: Any, make: Callable[[], Awaitable[Any]]) -> Any:
    """``make()`` once per batch; outside a batch every call runs ``make()``."""
    b = current(org_id)
    if b is None:
        return await make()
    return await b.memo(key, make)


# ═══════════════════════════════════════════════════════════════════ path matching
def path_values(doc: Any, path: str) -> List[Any]:
    """The values MongoDB compares for ``{path: x}`` on ``doc``: a dotted path walks into
    sub-documents and through arrays; an array at the end gives its elements and itself."""
    cur = [doc]
    for part in path.split("."):
        nxt: List[Any] = []
        for v in cur:
            if isinstance(v, dict):
                if part in v:
                    nxt.append(v[part])
            elif isinstance(v, list):
                for el in v:
                    if isinstance(el, dict) and part in el:
                        nxt.append(el[part])
        cur = nxt
    out: List[Any] = []
    for v in cur:
        if isinstance(v, list):
            out.extend(v)
        out.append(v)
    return out


def raw_values(doc: Any, path: str) -> List[Any]:
    """The values at ``path`` without opening a final array (for ``$elemMatch``)."""
    cur = [doc]
    parts = path.split(".")
    for n, part in enumerate(parts):
        nxt: List[Any] = []
        for v in cur:
            if isinstance(v, dict):
                if part in v:
                    nxt.append(v[part])
            elif isinstance(v, list):
                for el in v:
                    if isinstance(el, dict) and part in el:
                        nxt.append(el[part])
        cur = nxt
    return cur


def elem_match_values(doc: Any, array_path: str, conds: Dict[str, Any], take: str) -> List[Any]:
    """The ``take`` values of the elements of the array(s) at ``array_path`` whose fields equal
    ``conds`` — what ``{array_path: {"$elemMatch": {**conds, take: x}}}`` matches x against."""
    out: List[Any] = []
    for arr in raw_values(doc, array_path):
        if not isinstance(arr, list):
            continue
        for el in arr:
            if isinstance(el, dict) and all(c in path_values(el, f) for f, c in conds.items()):
                out.extend(path_values(el, take))
    return out


def _hashable(v: Any) -> Any:
    try:
        hash(v)
        return v
    except TypeError:
        return json.dumps(v, sort_keys=True, default=str)


def _key(*parts: Any) -> str:
    return json.dumps(parts, sort_keys=True, default=str)


class _FindOnly:
    def __init__(self, find):
        self.find = find


def _coll(tenant, coll: str, source):
    """The collection to read: ``source`` (a raw Master Data collection the caller scopes
    itself, or a ``find(query, projection)`` function) or the tenant's own ``coll``."""
    if source is None:
        return getattr(tenant, coll)
    return source if hasattr(source, "find") else _FindOnly(source)


async def _company_read(tenant, b: OrgBatch, coll: str, base: Dict[str, Any],
                        projection: Optional[Dict[str, Any]], sort, index_name: str,
                        index: Callable[[dict], Iterable[Any]], need: Iterable[str], source=None):
    """One read of ``base`` per batch, indexed by ``index(doc)`` (the values a per-object
    query would match). ``need`` — the fields ``index`` reads (added to an inclusion
    projection and stripped from the rows again)."""
    proj, strip = projection, []
    if projection and any(v for k, v in projection.items() if k != "_id"):
        for f in need:
            root = f.split(".")[0]
            if root not in projection and not any(k.startswith(root + ".") for k in projection):
                proj = {**proj, root: 1}
                strip.append(root)
    k = _key(coll, base, proj, sort, index_name, source is not None)
    if k not in b._reads:
        cursor = _coll(tenant, coll, source).find(base, proj)
        if sort:
            cursor = cursor.sort(sort)
        docs = [d async for d in cursor]
        b.reads += 1
        idx: Dict[Any, List[int]] = {}
        for i, d in enumerate(docs):
            seen = set()
            for v in index(d):
                h = _hashable(v)
                if h not in seen:
                    seen.add(h)
                    idx.setdefault(h, []).append(i)
        b._reads[k] = (docs, idx)
    docs, idx = b._reads[k]
    return docs, idx, strip


def _rows(docs, idx, values, strip, limit):
    rows = sorted({i for v in values for i in idx.get(_hashable(v), [])})
    if limit:
        rows = rows[:limit]
    # a fresh copy per caller, as a database read gives (callers may change their rows)
    return [copy.deepcopy({k: v for k, v in docs[i].items() if k not in strip}) for i in rows]


async def find_indexed(tenant, coll: str, query: Dict[str, Any], projection: Optional[Dict[str, Any]] = None,
                       *, base: Dict[str, Any], index_name: str, index: Callable[[dict], Iterable[Any]],
                       need: Iterable[str], values: Iterable[Any], sort=None,
                       limit: Optional[int] = None, **kw) -> List[dict]:
    """``coll.find(query, projection)`` where ``query`` = ``base`` AND "the document matches one
    of ``values``" as ``index(doc)`` says (e.g. an ``$or`` / ``$elemMatch`` on the object).
    Outside a batch: the caller's ``query`` as it is."""
    b = current(getattr(tenant, "org_id", None))
    values = list(values)
    kw = {k: v for k, v in kw.items() if v is not None}     # e.g. session=None
    if b is None or kw or any(v is None or isinstance(v, (list, dict)) for v in values):
        cursor = getattr(tenant, coll).find(query, projection, **kw)
        if sort:
            cursor = cursor.sort(sort)
        return await cursor.to_list(limit)
    docs, idx, strip = await _company_read(tenant, b, coll, base, projection, sort, index_name, index, need)
    return _rows(docs, idx, values, strip, limit)


async def find_many(tenant, coll: str, query: Dict[str, Any], projection: Optional[Dict[str, Any]] = None,
                    *, base: Dict[str, Any], path: str, values: Iterable[Any], sort=None,
                    limit: Optional[int] = None, source=None, **kw) -> List[dict]:
    """``coll.find(query, projection)[.sort(sort)].to_list(limit)`` where ``query`` IS
    ``{**base, path: {"$in": values}}``. In a batch of the tenant's company: one read of
    ``base`` for all callers, the matching documents in that read's order."""
    b = current(getattr(tenant, "org_id", None))
    values = list(values)
    # None matches a MISSING field and an array value matches as a whole — not by element:
    # such a read is left to the database, as it was
    kw = {k: v for k, v in kw.items() if v is not None}     # e.g. session=None
    if b is None or kw or any(v is None or isinstance(v, (list, dict)) for v in values):
        cursor = _coll(tenant, coll, source).find(query, projection, **kw)
        if sort:
            cursor = cursor.sort(sort)
        return await cursor.to_list(limit)
    docs, idx, strip = await _company_read(tenant, b, coll, base, projection, sort, "path:" + path,
                                           lambda d: path_values(d, path), [path], source)
    return _rows(docs, idx, values, strip, limit)


async def find_eq(tenant, coll: str, query: Dict[str, Any], projection: Optional[Dict[str, Any]] = None,
                  *, base: Dict[str, Any], path: str, value: Any, sort=None,
                  limit: Optional[int] = None, **kw) -> List[dict]:
    """``find_many`` for ``query`` = ``{**base, path: value}`` (equality)."""
    return await find_many(tenant, coll, query, projection, base=base, path=path, values=[value],
                           sort=sort, limit=limit, **kw)


async def distinct_many(tenant, coll: str, field: str, query: Dict[str, Any], *,
                        base: Dict[str, Any], path: str, values: Iterable[Any], **kw) -> List[Any]:
    """``coll.distinct(field, query)`` where ``query`` = ``{**base, path: {"$in": values}}`` (or
    ``path: value`` with one value). In a batch: from the company-wide read of ``base``."""
    b = current(getattr(tenant, "org_id", None))
    values = list(values)
    kw = {k: v for k, v in kw.items() if v is not None}
    if b is None or kw or any(v is None or isinstance(v, (list, dict)) for v in values):
        return await getattr(tenant, coll).distinct(field, query, **kw)
    docs, idx, _strip = await _company_read(tenant, b, coll, base, {"_id": 0, field: 1, path: 1},
                                            None, "path:" + path, lambda d: path_values(d, path), [path])
    out, seen = [], set()
    for i in sorted({i for v in values for i in idx.get(_hashable(v), [])}):
        for v in path_values(docs[i], field):
            if isinstance(v, list):
                continue                       # distinct opens an array: its elements are listed
            h = _hashable(v)
            if h not in seen:
                seen.add(h)
                out.append(v)
    return out


async def find_one_eq(tenant, coll: str, query: Dict[str, Any], projection: Optional[Dict[str, Any]] = None,
                      *, base: Dict[str, Any], path: str, value: Any) -> Optional[dict]:
    """``coll.find_one(query, projection)`` for ``query`` = ``{**base, path: value}``."""
    if current(getattr(tenant, "org_id", None)) is None:
        return await getattr(tenant, coll).find_one(query, projection)
    rows = await find_eq(tenant, coll, query, projection, base=base, path=path, value=value, limit=1)
    return rows[0] if rows else None


async def get_many(tenant, coll: str, ids: Iterable[Any], projection: Optional[Dict[str, Any]] = None
                   ) -> Dict[Any, Dict]:
    """``tenant.<coll>.get_many(ids, projection)``; in a batch from one company-wide read."""
    ids = list(ids)
    if current(getattr(tenant, "org_id", None)) is None:
        return await getattr(tenant, coll).get_many(ids, projection)
    wanted = sorted({i for i in ids if i not in (None, "")}, key=str)
    if not wanted:
        return {}
    proj = projection
    if proj is not None and proj.get("id") == 0:
        return await getattr(tenant, coll).get_many(ids, projection)     # the same refusal
    if proj is not None and any(v for k, v in proj.items() if k != "_id") and "id" not in proj:
        proj = {**proj, "id": 1}
    rows = await find_many(tenant, coll, {"id": {"$in": wanted}}, proj, base={}, path="id", values=wanted)
    return {d["id"]: d for d in rows}


async def aggregate_sum_by(tenant, coll: str, match: Dict[str, Any], field: str, *,
                           base: Dict[str, Any], path: str, value: Any) -> float:
    """``subcontract_cost._sum``: Σ ``field`` over ``match`` (= ``{**base, path: value}``),
    rounded to the cent; in a batch one ``$group`` by ``path`` for the whole company."""
    b = current(getattr(tenant, "org_id", None))
    if b is None or value is None or isinstance(value, (list, dict)) or "." in path:
        rows = await getattr(tenant, coll).aggregate([
            {"$match": match}, {"$group": {"_id": None, "total": {"$sum": "$" + field}}},
        ]).to_list(1)
        return round(float(rows[0]["total"]) if rows else 0.0, 2)

    async def read():
        b.reads += 1
        out = {}
        async for r in getattr(tenant, coll).aggregate([
                {"$match": base}, {"$group": {"_id": "$" + path, "total": {"$sum": "$" + field}}}]):
            if isinstance(r["_id"], (list, dict)):
                return None                    # an array / document key matches by element: as it was
            out[_hashable(r["_id"])] = r["total"]
        return out
    totals = await b.memo(("sum_by", _key(coll, base, field, path)), read)
    if totals is None:
        rows = await getattr(tenant, coll).aggregate([
            {"$match": match}, {"$group": {"_id": None, "total": {"$sum": "$" + field}}},
        ]).to_list(1)
        return round(float(rows[0]["total"]) if rows else 0.0, 2)
    total = totals.get(_hashable(value))
    return round(float(total) if total is not None else 0.0, 2)
