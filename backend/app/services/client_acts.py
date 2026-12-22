"""
ACT-01 — a client act is acted against the offer: price and contracted quantity from the
offer line, a remainder per line, never the same quantity twice (FLOW-004, FG-106).

Package: ``docs/architecture/tasks/ACT-01_CLIENT_ACT_FROM_OFFER.md``. Canon (FLOW-004,
BUSINESS LOCK) — "Какво НЕ трябва да позволява този FLOW":

* "акт над договорения обхват при крайна цена"      -> 409 ``ACT_EXCEEDS_REMAINING``;
* "различна единична цена в акт без анекс"          -> 422 ``UNIT_PRICE_MISMATCH``;
* "акт по допълнително СМР без договорно основание" -> every act line names an offer line
  of an ACCEPTED offer (main or additional, ``offer_type`` "extra") of the SAME project and
  tenant, resolved on the server; anything else -> 422 ``OFFER_LINE_REQUIRED`` /
  ``OFFER_LINE_NOT_FOUND``;
* "стар акт да се редактира тихо след одобрение"    -> only a Draft is edited (400
  ``ACT_NOT_DRAFT``); a correction of an accepted act is debt (no model yet);
* "едно и също количество да се актува два пъти"    -> a reservation per offer line.

The remainder (fixed_price — the only actuation mode the model has; FLOW-004 also names
remeasurement, which has no field anywhere, so fixed_price is assumed and the gap is debt):

    acted(line) = Σ executed_qty of that offer line over EVERY act of the tenant
                  (drafts included; there is no annulment state for an act)
    acted(line) + new ≤ offer qty

How it is kept under concurrency. ``client_act_line_totals`` holds one document per offer
line with the acted quantity in integer units of 1/10 000 (no float drift between 3+3+4 and
10). It is a guard, not a second source of truth: it is created from the acts themselves
the first time a line is touched (so acts made before ACT-01 count), and afterwards it
changes only in the SAME MongoDB transaction that writes the act — a conditional ``$inc``
(``acted ≤ cap − delta``) — so the act and its reservation commit together or not at all.
Two transactions on the same line conflict; the driver retries the loser, which then sees
the winner's total.

The act number comes from one counter per tenant (``org_counters``, ``counter_type``
"client_act_number"), incremented in the same transaction; on first use it starts after
the highest existing ``ACT-NNNN`` of the tenant. A unique index on (org_id, act_number)
for acts numbered by the counter (``number_source`` "counter") backs it.

One canonical W0-04 AuditEvent (``client_act.created`` / ``client_act.updated``, FLOW-004,
retention R1) is appended in the same transaction.

Repeated requests: the ``Idempotency-Key`` (R29) is reserved on the shared W0-04 registry
(``app.audit.idempotency`` through ``app.permissions.workflow.RecoverableWrite``, the same
mechanism PR #69/#70 use): same key + same body -> the stored answer; same key + another
body -> 409 ``IDEMPOTENCY_CONFLICT``; still running -> 409 ``IDEMPOTENCY_IN_PROGRESS``;
no key -> 428 ``IDEMPOTENCY_KEY_REQUIRED``. The id of a created act is derived from the key,
so a retry of a FAILED attempt whose transaction did commit finds that act instead of
writing a second one.
"""
from __future__ import annotations

import hashlib
import math
from decimal import ROUND_HALF_UP, Decimal
import json
import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError

from app.audit.idempotency import IDEMPOTENCY_DUPLICATE, IDEMPOTENCY_STARTED, request_fingerprint
from app.permissions.workflow import RecoverableWrite
from app.services.auth_tx import TransactionsUnavailable, run_in_transaction
from app.tenancy.data_access import TenantData
from app.services.project_guards import refuse_if_closed

TOTALS = "client_act_line_totals"
COUNTER_TYPE = "client_act_number"
NUMBER_SOURCE = "counter"
QTY_SCALE = 10_000                    # quantities are compared in 1/10 000 of a unit
PRICE_TOLERANCE = 1e-9                # FG-121: the offer's unit price EXACTLY (no rounding)
VAT_PERCENT = 20                      # the offer model's default (models/offers.py)
ACCEPTED = "Accepted"
DRAFT = "Draft"
MAX_KEY_LENGTH = 200
MAX_TXN_ATTEMPTS = 5
_NS = uuid.UUID("a0c7f1e2-4b3d-4c5a-9e01-ac7010000001")
_ACT_NO = re.compile(r"^ACT-(\d+)$")

ACTION_CREATE = "revenue.client_act.create"
ACTION_UPDATE = "finance.client_act.update"
ACTION_FROM_OFFER = "finance.client_act_from_offer.execute"
ACTION_REMAINING_READ = "finance.client_act_remaining.read"
ACTION_CONFIRM = "revenue.client_act_confirm.execute"     # the name SEC-01-C02 (#69) gives it
# FG-122 (R20): the keys of an act that are money — removed for a reader without the right.
ACT_MONEY_KEYS = frozenset({"subtotal", "vat_amount", "total",
                            # RC90 WP-12: the act layers (FLOW-004 бруто → аванс → задържане → нето)
                            "layers", "retention_amount", "advance_offset_amount",
                            "other_deductions"})
LINE_MONEY_KEYS = frozenset({"unit_price", "line_total", "contracted_value", "acted_value_total",
                             "remaining_value"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message,
                                                     **extra})


def q(value: float) -> int:
    """A quantity in integer units of 1/QTY_SCALE."""
    return int(round(float(value) * QTY_SCALE))


def unq(units: int) -> float:
    return round(units / QTY_SCALE, 4)


def _number(value: Any, field: str, *, positive: bool = True) -> float:
    """A JSON number, finite (and > 0 unless ``positive`` is False), else 422."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _err(422, "QTY_INVALID" if field != "unit_price" else "UNIT_PRICE_INVALID",
                   "Полето %s трябва да е число" % field, field=field)
    if positive and value <= 0:
        raise _err(422, "QTY_INVALID", "Количеството (%s) трябва да е по-голямо от 0" % field,
                   field=field)
    return float(value)


def _dec(value: Any) -> Decimal:
    return Decimal(str(float(value or 0)))


def offer_unit_price(offer_line: Dict[str, Any]) -> float:
    """The unit price of an offer line — material + labor of the offer line, EXACTLY.

    FG-121 (FLOW-004 "различна единична цена в акт без анекс"): the price is not rounded
    before the multiplication (12.345 stays 12.345); only a line value is rounded."""
    return float(_dec(offer_line.get("material_unit_cost")) + _dec(offer_line.get("labor_unit_cost")))


def money(qty: Any, price: Any) -> float:
    """qty × price rounded once, to the cent, half up (the only rounding of a value)."""
    return float((_dec(qty) * _dec(price)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def value_at(units: int, price: Any) -> Decimal:
    """round(cumulative quantity × price) to the cent, half up — FG-131 (addendum C)."""
    return (Decimal(units) / QTY_SCALE * _dec(price)).quantize(Decimal("0.01"),
                                                                rounding=ROUND_HALF_UP)


def cents(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# ═══════════════════════════════════════════════════════════════════ idempotency (R29)
def require_key(raw: Optional[str]) -> str:
    key = (raw or "").strip()
    if len(key) > MAX_KEY_LENGTH:
        raise _err(422, "IDEMPOTENCY_KEY_INVALID",
                   "Idempotency-Key е по-дълъг от %d знака" % MAX_KEY_LENGTH)
    if not key:
        # R29 (Krum 06.11.2026): a money write without a key is refused.
        raise _err(428, "IDEMPOTENCY_KEY_REQUIRED",
                   "Записът на акт изисква заглавие Idempotency-Key")
    return key


class KeyedWrite:
    """One ACT-01 write under its Idempotency-Key (W0-04 registry, RecoverableWrite)."""

    _PAYLOAD = "json:"

    def __init__(self, database, user: Dict[str, Any], action: str, raw_key: Optional[str]):
        self.database = database
        self.user = user
        self.action = action
        self.key = "%s:%s" % (user["id"], require_key(raw_key))   # per user (as #69)
        self.wf: Optional[RecoverableWrite] = None

    @property
    def key_ref(self) -> str:
        """A hash of the scoped key, stored on the act an update changed (no raw key)."""
        return hashlib.sha256(("%s\x1f%s" % (self.action, self.key)).encode()).hexdigest()[:32]

    def derived_id(self, name: str) -> str:
        return str(uuid.uuid5(_NS, "%s\x1f%s\x1f%s\x1f%s" % (
            self.user["org_id"], self.action, self.key, name)))

    async def begin(self, fingerprint_payload: Any) -> Optional[Any]:
        """Reserve the key. Returns the stored answer of a completed request, else None."""
        self.wf = await RecoverableWrite(
            self.database, tenant_id=self.user["org_id"], action=self.action, key=self.key,
            fingerprint=request_fingerprint(fingerprint_payload)).begin()   # 409 on a new body
        if self.wf.already_completed:
            ref = self.wf.completed_reference or ""
            if ref.startswith(self._PAYLOAD):
                return json.loads(ref[len(self._PAYLOAD):])
            return None
        state = self.wf.state
        if (state.get("status") == IDEMPOTENCY_DUPLICATE
                and state.get("prior_status") == IDEMPOTENCY_STARTED):
            raise _err(409, "IDEMPOTENCY_IN_PROGRESS",
                       "Същата заявка още се изпълнява; опитайте отново след малко",
                       **self.wf.record_ref)
        return None

    async def run(self, fingerprint_payload: Any, write) -> Any:
        """Reserve the key, perform ``write()`` once, store its answer.

        Any failure — of the write or of storing the answer — marks the key FAILED, so the
        SAME request may be repeated: a committed act is then found by its key-derived id
        (``create_act``) or by its applied key (``update_act``) and nothing is written twice.
        A process killed between the commit and the mark leaves the key STARTED (409
        IDEMPOTENCY_IN_PROGRESS for that key) — the same limit as PR #69 (HANDOFF debt)."""
        replay = await self.begin(fingerprint_payload)
        if replay is not None:
            return replay
        try:
            result = await write()
            await self.complete(result)
        except BaseException as exc:
            await self.fail(exc)
            raise
        return result

    async def complete(self, payload: Any) -> None:
        await self.wf.complete(self._PAYLOAD + json.dumps(payload, default=str,
                                                          ensure_ascii=False, sort_keys=True))

    async def fail(self, exc: BaseException) -> None:
        code = "CLIENT_ACT_WRITE_FAILED"
        if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
            code = exc.detail.get("error_code") or code
        await self.wf.fail(code)


# ═══════════════════════════════════════════════════════════════════ offer resolution
async def resolve_offer_lines(tenant: TenantData, project_id: str, line_ids: List[str],
                              session=None) -> Dict[str, Tuple[Dict, Dict]]:
    """``{offer_line_id: (offer, offer_line)}`` for lines of ACCEPTED offers of this project
    and tenant. A line found nowhere (another tenant, another project, a draft / sent /
    rejected offer, a typo) is absent — the caller answers 422 without saying which."""
    wanted = sorted(set(line_ids))
    if not wanted:
        return {}
    out: Dict[str, Tuple[Dict, Dict]] = {}
    cursor = tenant.offers.find({"project_id": project_id, "status": ACCEPTED,
                                 "lines.id": {"$in": wanted}}, {"_id": 0}, session=session)
    async for offer in cursor:
        for ol in offer.get("lines") or []:
            if ol.get("id") in wanted and ol.get("id") not in out:
                out[ol["id"]] = (offer, ol)
    return out


async def check_offer_version(tenant: TenantData, offer: Dict[str, Any], session=None) -> None:
    """ACT-01 addendum A (FLOW-003 "Версии", FLOW-005): the versions of one offer are ONE
    scope — acting is allowed only on the latest accepted version.

    A version family is the set of offers of the same project and ``offer_no`` linked by
    ``parent_offer_id`` (``POST /offers/{id}/new-version``) — the link, not the number alone,
    because offer numbers are not guaranteed unique. With more than one accepted version:
      * a line of a superseded version -> 409 ``OFFER_VERSION_SUPERSEDED``;
      * a line of the latest version   -> 409 ``OFFER_VERSION_LINEAGE_UNKNOWN``: the model has
        no line-to-line link between versions (a new version clones the lines with new ids,
        a line edit regenerates every id, ``activity_code`` is optional free text), so the
        quantity already acted on the previous version cannot be counted into the current
        cap — and two caps are never added together. Debt D1.
    An additional offer (``offer_type`` "extra", its own number) is new scope with its own cap.
    """
    accepted, latest, _family_ids = await offer_family(tenant, offer, session)
    if len(accepted) <= 1:
        return
    if latest["id"] != offer["id"]:
        raise _err(409, "OFFER_VERSION_SUPERSEDED",
                   "Тази версия на офертата е заменена от по-нова приета версия (v%s). "
                   "Актува се само по действащата версия." % latest.get("version"),
                   offer_id=offer["id"], current_offer_id=latest["id"],
                   current_version=latest.get("version"))
    raise _err(409, "OFFER_VERSION_LINEAGE_UNKNOWN",
               "Офертата има повече от една приета версия, а редовете на версиите не са "
               "свързани помежду си — вече актуваното по старата версия не може да се "
               "приспадне. Актуването по тази оферта е спряно до решение.",
               offer_id=offer["id"], accepted_versions=sorted(
                   int(o.get("version") or 1) for o in accepted))


def _project_offer_no(o: Dict[str, Any]) -> List[Tuple[Any, Any]]:
    """fix-r4 — the (project_id, offer_no) pairs ``{project_id: P, offer_no: N}`` matches on
    ``o`` (a missing ``offer_no`` matches N = None, as in MongoDB)."""
    from app.services.org_batch import path_values
    nos = path_values(o, "offer_no") if "offer_no" in o else [None]
    return [(p, n) for p in path_values(o, "project_id") for n in nos]


async def offer_family(tenant: TenantData, offer: Dict[str, Any], session=None):
    """(accepted versions, latest accepted version or None, every family offer id)."""
    from app.services import org_batch       # fix-r4: one company-wide read in an org batch
    query = {"project_id": offer.get("project_id"), "offer_no": offer.get("offer_no")}
    proj = {"_id": 0, "id": 1, "parent_offer_id": 1, "version": 1, "status": 1,
            "accepted_at": 1, "created_at": 1}
    if offer.get("project_id") is None:
        family_candidates = await tenant.offers.find(query, proj, session=session).to_list(None)
    else:
        family_candidates = await org_batch.find_indexed(
            tenant, "offers", query, proj, base={}, index_name="project_offer_no",
            index=_project_offer_no, need=("project_id", "offer_no"),
            values=[(offer["project_id"], offer.get("offer_no"))], session=session)
    by_id = {o["id"]: o for o in family_candidates}
    links: Dict[str, set] = {oid: set() for oid in by_id}
    for o in family_candidates:
        parent = o.get("parent_offer_id")
        if parent in by_id:
            links[o["id"]].add(parent)
            links[parent].add(o["id"])
    family, todo = set(), [offer["id"]]
    while todo:
        oid = todo.pop()
        if oid in family or oid not in by_id:
            continue
        family.add(oid)
        todo.extend(links[oid])
    accepted = [by_id[oid] for oid in family if by_id[oid].get("status") == ACCEPTED]
    latest = max(accepted, key=lambda o: (int(o.get("version") or 1),
                                          str(o.get("accepted_at") or ""),
                                          str(o.get("created_at") or ""))) if accepted else None
    return accepted, latest, sorted(family)


async def guard_offer_family(tenant: TenantData, offer: Dict[str, Any], session) -> None:
    """FG-123: make an act and a concurrent change of the offer's versions conflict.

    A MongoDB transaction reads a snapshot; a version accepted by someone else after that
    snapshot would not be seen. So the act's transaction also WRITES every offer of the
    family (``act_version_guard`` +1, a technical counter, not offer content): an accept /
    reject / new version written meanwhile makes this transaction conflict, and its retry
    re-reads the versions (and is refused when it is superseded now)."""
    _accepted, _latest, family_ids = await offer_family(tenant, offer, session)
    await tenant.offers.update_many({"id": {"$in": family_ids or [offer["id"]]}},
                                    {"$inc": {"act_version_guard": 1}}, session=session)


async def check_versions_for(tenant: TenantData, resolved: Dict[str, Tuple[Dict, Dict]],
                             deltas: Dict[str, int], session) -> None:
    """The version rule for every offer whose lines GROW in this write (a reduction —
    releasing quantity — is always allowed)."""
    seen = set()
    for olid, delta in sorted(deltas.items()):
        if delta <= 0 or olid not in resolved:
            continue
        offer = resolved[olid][0]
        if offer["id"] in seen:
            continue
        seen.add(offer["id"])
        await guard_offer_family(tenant, offer, session)
        await check_offer_version(tenant, offer, session)


def build_lines(raw_lines: List[Dict[str, Any]], resolved: Dict[str, Tuple[Dict, Dict]],
                keep_ids: bool = False) -> List[Dict[str, Any]]:
    """The stored act lines: everything money-relevant from the offer line."""
    lines = []
    for n, raw in enumerate(raw_lines):
        offer, ol = resolved[raw["offer_line_id"]]
        price = offer_unit_price(ol)
        contracted = float(ol.get("qty") or 0)
        executed = raw["executed_qty"]
        line_id = raw.get("id") if keep_ids and isinstance(raw.get("id"), str) and raw.get("id") else None
        lines.append({
            "id": line_id or str(uuid.uuid4()),
            "offer_id": offer["id"],
            "offer_line_id": ol["id"],
            "activity_code": ol.get("activity_code"),
            "activity_name": ol.get("activity_name", ""),
            "unit": ol.get("unit", "m2"),
            "contracted_qty": contracted,
            "executed_qty": executed,
            "executed_percent": round(executed / contracted * 100, 1) if contracted > 0 else 0,
            "unit_price": price,
            "line_total": money(executed, price),
            "vat_percent": _offer_vat(offer),
            "currency": offer.get("currency") or "EUR",
            "note": raw.get("note"),
            "sort_order": n,
        })
    return lines


def validate_raw_lines(raw_lines: Any) -> List[Dict[str, Any]]:
    """Shape-only checks (no database): every line names an offer line and a quantity."""
    if raw_lines is None:
        return []
    if not isinstance(raw_lines, list):
        raise _err(422, "LINES_INVALID", "Редовете на акта трябва да са списък")
    out = []
    for raw in raw_lines:
        if not isinstance(raw, dict):
            raise _err(422, "LINES_INVALID", "Всеки ред на акта трябва да е обект")
        olid = raw.get("offer_line_id")
        if not isinstance(olid, str) or not olid.strip():
            raise _err(422, "OFFER_LINE_REQUIRED",
                       "Всеки ред на акта трябва да е свързан с ред от приета оферта или "
                       "допълнителна оферта на обекта (договорно основание)")
        executed = _number(raw.get("executed_qty"), "executed_qty")
        line = {"offer_line_id": olid, "executed_qty": executed, "note": raw.get("note"),
                "id": raw.get("id")}
        if raw.get("unit_price") is not None:
            line["unit_price"] = _number(raw.get("unit_price"), "unit_price", positive=False)
        if raw.get("contracted_qty") is not None:
            line["contracted_qty"] = _number(raw.get("contracted_qty"), "contracted_qty",
                                             positive=False)
        out.append(line)
    return out


def check_against_offer(raw_lines: List[Dict[str, Any]],
                        resolved: Dict[str, Tuple[Dict, Dict]]) -> None:
    for raw in raw_lines:
        hit = resolved.get(raw["offer_line_id"])
        if hit is None:
            raise _err(422, "OFFER_LINE_NOT_FOUND",
                       "Редът от офертата не е намерен в приета оферта на този обект",
                       offer_line_id=raw["offer_line_id"])
        _offer, ol = hit
        price = offer_unit_price(ol)
        if "unit_price" in raw and abs(raw["unit_price"] - price) > PRICE_TOLERANCE:
            raise _err(422, "UNIT_PRICE_MISMATCH",
                       "Единичната цена в акта (%.2f) се различава от цената в офертата (%.2f). "
                       "Различна цена е възможна само с анекс." % (raw["unit_price"], price),
                       offer_line_id=ol["id"], offer_unit_price=price,
                       requested_unit_price=raw["unit_price"])
        contracted = float(ol.get("qty") or 0)
        if "contracted_qty" in raw and q(raw["contracted_qty"]) != q(contracted):
            raise _err(422, "CONTRACTED_QTY_MISMATCH",
                       "Договореното количество идва от офертата (%s), не от заявката"
                       % unq(q(contracted)), offer_line_id=ol["id"],
                       offer_qty=unq(q(contracted)))


def _deltas(lines: List[Dict[str, Any]]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for ln in lines or []:
        olid = ln.get("offer_line_id")
        if olid:
            out[olid] = out.get(olid, 0) + q(float(ln.get("executed_qty") or 0))
    return out


# ═══════════════════════════════════════════════════════════════════ reservation
def _totals_id(org_id: str, offer_line_id: str) -> str:
    return "%s|%s" % (org_id, offer_line_id)


async def _acted_from_acts(tenant: TenantData, offer_line_id: str, session=None) -> int:
    """Σ executed_qty of one offer line over every act of the tenant (source of truth)."""
    total = 0
    cursor = tenant.client_acts.find({"lines.offer_line_id": offer_line_id},
                                     {"_id": 0, "lines": 1}, session=session)
    async for act in cursor:
        for ln in act.get("lines") or []:
            if ln.get("offer_line_id") == offer_line_id:
                total += q(float(ln.get("executed_qty") or 0))
    return total


async def _value_from_acts(tenant: TenantData, offer_line_id: str, session=None) -> Decimal:
    total = Decimal(0)
    cursor = tenant.client_acts.find({"lines.offer_line_id": offer_line_id},
                                     {"_id": 0, "lines": 1}, session=session)
    async for act in cursor:
        for ln in act.get("lines") or []:
            if ln.get("offer_line_id") == offer_line_id:
                total += _dec(ln.get("line_total"))
    return total


async def reserve(tenant: TenantData, *, offer: Dict, offer_line: Dict, delta: int,
                  session, verify_cap: bool = False) -> Dict[str, Any]:
    """Move the acted total of one offer line by ``delta`` units, capped by the offer qty.

    Runs inside the act's transaction. Raises 409 ``ACT_EXCEEDS_REMAINING`` (nothing is
    written — the transaction aborts)."""
    coll = tenant.collection(TOTALS)
    tid = _totals_id(tenant.org_id, offer_line["id"])
    cap = q(float(offer_line.get("qty") or 0))
    current = await coll.find_one({"_id": tid}, {"_id": 0}, session=session)
    if current is None:
        # First touch of this line: start from the acts that already exist (pre-ACT-01
        # acts count). Inside the transaction, so it matches the acts exactly.
        legacy = await _acted_from_acts(tenant, offer_line["id"], session=session)
        await coll.update_one({"_id": tid}, {"$setOnInsert": {
            "id": tid, "offer_id": offer["id"], "offer_line_id": offer_line["id"],
            "project_id": offer.get("project_id"), "acted_units": legacy,
            "units_per_qty": QTY_SCALE, "initialized_from_acts": legacy,
            "acted_value": float(await _value_from_acts(tenant, offer_line["id"], session)),
            "created_at": _now()}},
            upsert=True, session=session)
    flt: Dict[str, Any] = {"_id": tid}
    if delta > 0 or verify_cap:       # confirm (delta 0): the total must still fit the cap
        flt["acted_units"] = {"$lte": cap - delta}
    after = await coll.find_one_and_update(
        flt, {"$inc": {"acted_units": delta},
              "$set": {"offer_qty_units": cap, "updated_at": _now()}},
        return_document=ReturnDocument.AFTER, session=session)
    if after is None:
        now_doc = await coll.find_one({"_id": tid}, {"_id": 0}, session=session) or {}
        acted = int(now_doc.get("acted_units") or 0)
        raise _err(409, "ACT_EXCEEDS_REMAINING",
                   "Актуваното количество по „%s“ ще надхвърли офертното: договорено %s, "
                   "вече актувано %s, остатък %s, заявено %s"
                   % (offer_line.get("activity_name", ""), unq(cap), unq(acted),
                      unq(max(cap - acted, 0)), unq(delta)),
                   offer_line_id=offer_line["id"], contracted_qty=unq(cap),
                   acted_qty=unq(acted), remaining_qty=unq(max(cap - acted, 0)),
                   requested_qty=unq(delta))
    return after


async def next_act_number(tenant: TenantData, session) -> str:
    coll = tenant.org_counters
    cid = "%s|%s" % (COUNTER_TYPE, tenant.org_id)
    if await coll.find_one({"_id": cid}, {"_id": 1}, session=session) is None:
        highest = 0
        cursor = tenant.client_acts.find({}, {"_id": 0, "act_number": 1}, session=session)
        async for act in cursor:
            m = _ACT_NO.match(str(act.get("act_number") or ""))
            if m:
                highest = max(highest, int(m.group(1)))
        await coll.update_one({"_id": cid}, {"$setOnInsert": {
            "counter_type": COUNTER_TYPE, "value": highest, "started_after": highest,
            "created_at": _now()}}, upsert=True, session=session)
    doc = await coll.find_one_and_update({"_id": cid}, {"$inc": {"value": 1}},
                                         return_document=ReturnDocument.AFTER, session=session)
    return "ACT-%04d" % int(doc["value"])


#: Every collection the act transaction writes. MongoDB creates a missing collection
#: implicitly inside a transaction, and concurrent first writes then fail with
#: "namespace … is already in use" (ACT77-01). So they are created OUTSIDE it.
TXN_COLLECTIONS = ("client_acts", TOTALS, "org_counters", "audit_events")


async def ensure_collections(database) -> None:
    """Create the missing transaction collections (and the act indexes) outside any
    transaction. Idempotent; one ``listCollections`` round trip when all exist. Called at
    startup (``ensure_indexes``) and before every act write — a new tenant database
    (database-per-tenant) gets them on its first act."""
    present = set(await database.list_collection_names(
        filter={"name": {"$in": list(TXN_COLLECTIONS)}}))
    missing = [name for name in TXN_COLLECTIONS if name not in present]
    for name in missing:
        try:
            await database.create_collection(name)
        except CollectionInvalid:
            pass                                    # created concurrently — fine
        except OperationFailure as exc:
            if exc.code != 48:                      # NamespaceExists
                raise
    if "client_acts" in missing:
        await _act_indexes(database)


async def ensure_indexes(database) -> None:
    await ensure_collections(database)
    await _act_indexes(database)


async def _act_indexes(database) -> None:
    """Unique act number per tenant for counter-numbered acts (pre-ACT-01 duplicates, if
    any, stay as they are and are reported, never rewritten)."""
    await database.client_acts.create_index(
        [("org_id", 1), ("act_number", 1)], unique=True, name="act01_org_act_number_unique",
        partialFilterExpression={"number_source": NUMBER_SOURCE})
    await database.client_acts.create_index(
        [("org_id", 1), ("lines.offer_line_id", 1)], name="act01_org_offer_line")


# ═══════════════════════════════════════════════════════════════════ views
def _line_view(line: Dict[str, Any], totals: Dict[str, int]) -> Dict[str, Any]:
    out = dict(line)
    olid = line.get("offer_line_id")
    if olid and olid in totals:
        cap = q(float(line.get("contracted_qty") or 0))
        acted = totals[olid]
        price = float(line.get("unit_price") or 0)
        out.update({
            "acted_qty_total": unq(acted), "remaining_qty": unq(cap - acted),
            "contracted_value": money(unq(cap), price),
            "acted_value_total": money(unq(acted), price),
            "remaining_value": money(unq(cap - acted), price),
        })
    return out


async def acted_by_line(tenant: TenantData, offer_line_ids: List[str], session=None) -> Dict[str, int]:
    out = {olid: 0 for olid in offer_line_ids}
    if not offer_line_ids:
        return out
    cursor = tenant.client_acts.find({"lines.offer_line_id": {"$in": list(offer_line_ids)}},
                                     {"_id": 0, "lines": 1}, session=session)
    async for act in cursor:
        for ln in act.get("lines") or []:
            if ln.get("offer_line_id") in out:
                out[ln["offer_line_id"]] += q(float(ln.get("executed_qty") or 0))
    return out


async def act_view(tenant: TenantData, act: Dict[str, Any], session=None) -> Dict[str, Any]:
    """The act with contracted / acted / remaining per offer-linked line (FLOW-004)."""
    view = {k: v for k, v in act.items() if k not in ("_id", "applied_update_keys")}
    olids = [ln["offer_line_id"] for ln in act.get("lines") or [] if ln.get("offer_line_id")]
    totals = await acted_by_line(tenant, olids, session=session)
    view["lines"] = [_line_view(ln, totals) for ln in act.get("lines") or []]
    return with_layers(view)                                   # RC90 WP-12 (FLOW-004 layers)


def _remaining_row(o: Dict[str, Any], ol: Dict[str, Any], acted: int) -> Dict[str, Any]:
    cap = q(float(ol.get("qty") or 0))
    price = offer_unit_price(ol)
    return {
        "offer_id": o["id"], "offer_no": o.get("offer_no"), "version": o.get("version", 1),
        "offer_type": o.get("offer_type", "main"), "offer_line_id": ol["id"],
        "activity_name": ol.get("activity_name", ""), "unit": ol.get("unit", "m2"),
        "unit_price": price, "contracted_qty": unq(cap), "acted_qty": unq(acted),
        "remaining_qty": unq(cap - acted), "contracted_value": money(unq(cap), price),
        "acted_value": money(unq(acted), price), "remaining_value": money(unq(cap - acted), price),
        "over_acted": acted > cap, "acting_blocked": None,
    }


async def remaining_for_project(tenant: TenantData, project_id: str) -> Dict[str, Any]:
    """FLOW-004 "остатък по всеки СМР ред" — per line of the ACTIVE version of every
    accepted offer of the project (FG-120, addendum A: versions are one scope).

    One accepted version -> its lines with contracted / acted / remaining. More than one
    accepted version -> only the latest version's lines, ``acting_blocked``
    ``OFFER_VERSION_LINEAGE_UNKNOWN`` and NO remainder (``remaining_*`` = null): what was
    acted on a superseded version cannot be mapped to the current lines (debt D1), and the
    two caps are never added. What was acted on superseded versions is listed apart."""
    offers = await tenant.offers.find({"project_id": project_id, "status": ACCEPTED},
                                      {"_id": 0}).to_list(500)
    seen: set = set()
    active: List[Tuple[Dict, bool]] = []      # (offer, blocked)
    superseded: List[Dict] = []
    for o in sorted(offers, key=lambda x: (str(x.get("offer_no")), int(x.get("version") or 1))):
        if o["id"] in seen:
            continue
        accepted, latest, _ids = await offer_family(tenant, o)
        seen.update(x["id"] for x in accepted)
        latest_full = next((x for x in offers if x["id"] == latest["id"]), o)
        active.append((latest_full, len(accepted) > 1))
        superseded.extend(x for x in offers if x["id"] in {a["id"] for a in accepted}
                          and x["id"] != latest["id"])
    all_lines = [ol["id"] for o in [a for a, _b in active] + superseded
                 for ol in o.get("lines") or [] if ol.get("id")]
    totals = await acted_by_line(tenant, all_lines)
    rows = []
    for o, blocked in active:
        for ol in o.get("lines") or []:
            if not ol.get("id"):
                continue
            row = _remaining_row(o, ol, totals.get(ol["id"], 0))
            if blocked:
                row.update({"acting_blocked": "OFFER_VERSION_LINEAGE_UNKNOWN",
                            "remaining_qty": None, "remaining_value": None})
            rows.append(row)
    old_rows = []
    for o in superseded:
        for ol in o.get("lines") or []:
            if ol.get("id") and totals.get(ol["id"], 0):
                row = _remaining_row(o, ol, totals[ol["id"]])
                old_rows.append({k: row[k] for k in (
                    "offer_id", "offer_no", "version", "offer_line_id", "activity_name", "unit",
                    "unit_price", "acted_qty", "acted_value")})
    return {"project_id": project_id, "actuation_mode": "fixed_price", "lines": rows,
            "acted_on_superseded_versions": old_rows}


def strip_money(view: Dict[str, Any]) -> Dict[str, Any]:
    """FG-122 (R20): the act without prices and sums — quantities, statuses, numbers stay."""
    out = {k: v for k, v in view.items() if k not in ACT_MONEY_KEYS}
    out["lines"] = [{k: v for k, v in ln.items() if k not in LINE_MONEY_KEYS}
                    for ln in view.get("lines") or []]
    out["money_hidden"] = True
    return out


# ═══════════════════════════════════════════════════════════════════ audit
async def _audit(database, *, user: Dict[str, Any], action: str, act: Dict[str, Any],
                 diff: Dict[str, Any], key: KeyedWrite, endpoint: str, session) -> None:
    from app.audit.envelope import RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    event = build_event(
        tenant_id=user["org_id"], actor_type="human", actor_id=user["id"], action=action,
        source_flow="FLOW-004", retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type="client_act", entity_id=act["id"],
        entity_version=str(act.get("revision", 1)), scope_type="project",
        scope_id=act.get("project_id"), structured_diff=diff, tool_or_endpoint=endpoint,
        source_channel="api", idempotency_key=key.key_ref)
    await record_event(database, event, session=session)


def _lines_digest(lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"offer_line_id": ln.get("offer_line_id"), "executed_qty": ln.get("executed_qty"),
             "unit_price": ln.get("unit_price"), "line_total": ln.get("line_total")}
            for ln in lines or []]


def _offer_vat(offer: Dict[str, Any]) -> float:
    """The VAT % of the accepted offer (FLOW-003: the approval binds the version's price,
    ДДС/валута). An offer row without the field gets the offer model's default."""
    value = offer.get("vat_percent")
    return float(VAT_PERCENT if value is None else value)


def _totals(lines: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Net / VAT / gross kept apart (FLOW-006); VAT per line at its offer's rate."""
    subtotal = cents(sum((_dec(ln.get("line_total")) for ln in lines), Decimal(0)))
    vat = cents(sum((_dec(ln.get("line_total")) * _dec(ln.get("vat_percent", VAT_PERCENT)) / 100
                     for ln in lines), Decimal(0)))
    rates = sorted({float(ln.get("vat_percent", VAT_PERCENT)) for ln in lines})
    currencies = sorted({ln.get("currency") or "EUR" for ln in lines})
    if len(currencies) > 1:
        raise _err(422, "ACT_MIXED_CURRENCY",
                   "Редовете на акта са от оферти в различни валути (%s); един акт е в една "
                   "валута" % ", ".join(currencies))
    return {"subtotal": subtotal,
            # one rate -> that rate; no lines -> the default; mixed rates -> None (per line)
            "vat_percent": rates[0] if len(rates) == 1 else (None if rates else float(VAT_PERCENT)),
            "vat_amount": vat, "total": cents(_dec(subtotal) + _dec(vat)),
            "currency": currencies[0] if currencies else None}


# ═══════════════════════════════════════════════════════════════════ transactions
async def _run(database, body):
    """One transaction, at most MAX_TXN_ATTEMPTS times. Retried: a duplicate on the audit
    chain sequence (a concurrent append) and any error the server labels
    TransientTransactionError that escaped the driver's own retry (ACT77-01). The
    transaction collections are created before, outside it. A deployment without
    transactions is refused (503)."""
    await ensure_collections(database)
    last: Optional[BaseException] = None
    for _attempt in range(MAX_TXN_ATTEMPTS):
        try:
            return await run_in_transaction(database, body)
        except TransactionsUnavailable:
            raise _err(503, "TRANSACTIONS_UNAVAILABLE",
                       "Актът не е записан: базата данни не поддържа транзакции")
        except DuplicateKeyError as exc:
            pattern = (getattr(exc, "details", None) or {}).get("keyPattern") or {}
            if set(pattern) == {"tenant_id", "sequence"}:
                last = exc
                continue
            raise
        except PyMongoError as exc:
            if exc.has_error_label("TransientTransactionError"):
                last = exc
                continue
            raise
    raise last  # pragma: no cover — five concurrent audit appends in a row


def _priced(ln: Dict[str, Any], price: float) -> bool:
    return abs(float(ln.get("unit_price") or 0) - price) <= PRICE_TOLERANCE


async def revalue_line(tenant: TenantData, offer_line: Dict[str, Any], session) -> List[str]:
    """FG-131 / audit ACT77-02: after ANY write on an offer line, the values of all its act
    lines add up to exactly round(Σ acted × price) — and so never above round(offer qty ×
    price).

    * Accepted acts keep the value fixed at confirmation (``confirm_act``); in confirmation
      order those values telescope to round(Σ confirmed × price).
    * Every DRAFT line on the offer line is re-valued cumulatively, in a stable order
      (``created_at``, ``id``, line order), starting after the confirmed quantity:
      value = round(cum after × price) − round(cum before × price). Moving a line to
      another offer line, removing it or shrinking it therefore re-tiles the drafts instead
      of leaving a cent behind.
    * A pre-ACT-01 line at a price other than the offer's keeps its value and stays out of
      the sequence (debt D7: it cannot be confirmed either).

    Runs inside the act's transaction. Returns the ids of the OTHER drafts whose values
    moved (recorded in the AuditEvent of the write that caused it)."""
    olid = offer_line["id"]
    price = offer_unit_price(offer_line)
    acts = await tenant.client_acts.find({"lines.offer_line_id": olid}, {"_id": 0},
                                         session=session).to_list(None)
    confirmed_units = sum(q(float(ln.get("executed_qty") or 0))
                          for a in acts if a.get("status") != DRAFT
                          for ln in a.get("lines") or []
                          if ln.get("offer_line_id") == olid and _priced(ln, price))
    total = sum((_dec(ln.get("line_total")) for a in acts if a.get("status") != DRAFT
                 for ln in a.get("lines") or [] if ln.get("offer_line_id") == olid), Decimal(0))
    acc, moved = confirmed_units, []
    drafts = sorted((a for a in acts if a.get("status") == DRAFT),
                    key=lambda a: (str(a.get("created_at") or ""), str(a.get("id") or "")))
    for act in drafts:
        lines, dirty = [], False
        for ln in act.get("lines") or []:
            if ln.get("offer_line_id") == olid and _priced(ln, price):
                nxt = acc + q(float(ln.get("executed_qty") or 0))
                v = value_at(nxt, price) - value_at(acc, price)
                acc = nxt
                total += v
                if _dec(ln.get("line_total")) != v:
                    ln = {**ln, "line_total": float(v)}
                    dirty = True
            elif ln.get("offer_line_id") == olid:
                total += _dec(ln.get("line_total"))
            lines.append(ln)
        if dirty:
            sums = _totals(lines)
            await tenant.client_acts.update_one(
                {"id": act["id"], "status": DRAFT},
                {"$set": {"lines": lines, "subtotal": sums["subtotal"],
                          "vat_amount": sums["vat_amount"], "total": sums["total"]}},
                session=session)
            moved.append(act["id"])
    await tenant.collection(TOTALS).update_one(
        {"_id": _totals_id(tenant.org_id, olid)}, {"$set": {"acted_value": float(total)}},
        session=session)
    return moved


async def _revalue(tenant: TenantData, offer_lines: Dict[str, Dict[str, Any]], session,
                   self_id: str) -> List[str]:
    moved: List[str] = []
    for olid in sorted(offer_lines):
        moved += await revalue_line(tenant, offer_lines[olid], session)
    return sorted({m for m in moved if m != self_id})


async def create_act(database, *, user: Dict[str, Any], project_id: str,
                     raw_lines: List[Dict[str, Any]], header: Dict[str, Any],
                     key: KeyedWrite, endpoint: str, source_offer_id: Optional[str] = None
                     ) -> Dict[str, Any]:
    """The whole create (POST /client-acts and from-offer) in one transaction."""
    tenant = TenantData.for_user(database, user)
    act_id = key.derived_id("act")
    if key.wf is not None and key.wf.resumed:
        done = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0})
        if done is not None:              # a FAILED attempt whose transaction committed
            return await act_view(tenant, done)

    async def body(session):
        await refuse_if_closed(tenant, project_id, "актове", session)               # BOT4-09
        resolved = await resolve_offer_lines(tenant, project_id,
                                             [ln["offer_line_id"] for ln in raw_lines], session)
        check_against_offer(raw_lines, resolved)
        if source_offer_id is not None and any(resolved[ln["offer_line_id"]][0]["id"] != source_offer_id
                                               for ln in raw_lines):
            raise _err(422, "OFFER_LINE_NOT_IN_SOURCE_OFFER",
                       "Редовете трябва да са от посочената оферта (source_offer_id)")
        lines = build_lines(raw_lines, resolved)
        _totals(lines)                                     # mixed currency -> 422 first
        await check_versions_for(tenant, resolved, _deltas(lines), session)
        for olid, delta in sorted(_deltas(lines).items()):
            offer, ol = resolved[olid]
            await reserve(tenant, offer=offer, offer_line=ol, delta=delta, session=session)
        totals = _totals(lines)              # provisional; revalue_line sets the final values
        number = await next_act_number(tenant, session)
        now = _now()
        offer_ids = sorted({ln["offer_id"] for ln in lines})
        act = {
            "_id": act_id, "id": act_id, "org_id": user["org_id"], "project_id": project_id,
            "source_offer_id": source_offer_id or (offer_ids[0] if len(offer_ids) == 1 else None),
            "source_offer_ids": offer_ids, "act_number": number,
            "number_source": NUMBER_SOURCE, "actuation_mode": "fixed_price",
            "act_date": header.get("act_date") or now[:10],
            "period_from": header.get("period_from"), "period_to": header.get("period_to"),
            "lines": lines, **totals,
            "currency": totals["currency"] or header.get("currency") or "EUR",
            "notes": header.get("notes"), "status": DRAFT, "revision": 1,
            "created_at": now, "updated_at": now, "created_by": user["id"],
            **validate_layer_fields(header),                    # RC90 WP-12 (FLOW-004)
        }
        await tenant.client_acts.insert_one(dict(act), session=session)
        moved = await _revalue(tenant, {olid: resolved[olid][1] for olid in _deltas(lines)},
                               session, act_id)                              # FG-131
        act = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0}, session=session)
        await _audit(database, user=user, action="client_act.created", act=act, key=key,
                     endpoint=endpoint, session=session,
                     diff={"act_number": number, "project_id": project_id,
                           "lines": _lines_digest(act["lines"]), "subtotal": act["subtotal"],
                           "revalued_drafts": moved})
        return await act_view(tenant, act, session=session)

    return await _run(database, body)


async def update_act(database, *, user: Dict[str, Any], act_id: str, update: Dict[str, Any],
                     key: KeyedWrite, endpoint: str) -> Dict[str, Any]:
    """PUT on a Draft: header fields, and lines with the reservation moved by the
    difference, in one transaction."""
    tenant = TenantData.for_user(database, user)
    raw_lines = validate_raw_lines(update["lines"]) if "lines" in update else None

    async def body(session):
        act = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0}, session=session)
        if not act:
            raise HTTPException(status_code=404, detail="Act not found")
        if key.key_ref in (act.get("applied_update_keys") or []):
            return await act_view(tenant, act, session=session)      # resumed, already done
        if act.get("status") != DRAFT:
            raise _err(400, "ACT_NOT_DRAFT",
                       "Само чернова може да се редактира. Приет акт се поправя с корекция "
                       "или сторно, не с редакция.")
        new = {k: v for k, v in update.items() if k != "lines"}
        diff: Dict[str, Any] = {"fields": sorted(new)}
        if raw_lines is not None:
            resolved = await resolve_offer_lines(tenant, act["project_id"],
                                                 [ln["offer_line_id"] for ln in raw_lines], session)
            check_against_offer(raw_lines, resolved)
            lines = build_lines(raw_lines, resolved, keep_ids=True)
            totals = _totals(lines)
            old, nxt = _deltas(act.get("lines") or []), _deltas(lines)
            await check_versions_for(tenant, resolved,
                                     {k: nxt.get(k, 0) - old.get(k, 0) for k in nxt}, session)
            touched: Dict[str, Dict[str, Any]] = {}
            for olid in sorted(set(old) | set(nxt)):
                delta = nxt.get(olid, 0) - old.get(olid, 0)
                if olid in resolved:
                    offer, ol = resolved[olid]
                else:   # a line removed from the act: its offer line may be any offer's
                    offer, ol = await _offer_of_line(tenant, olid, session)
                await reserve(tenant, offer=offer, offer_line=ol, delta=delta, session=session)
                touched[olid] = ol
            totals = _totals(lines)          # provisional; revalue_line sets the final values
            new["lines"] = lines
            new.update({k: v for k, v in totals.items() if k != "currency" or v})
            new["source_offer_ids"] = sorted({ln["offer_id"] for ln in lines})
            diff.update({"before": _lines_digest(act.get("lines") or []),
                         "after": _lines_digest(lines), "subtotal_before": act.get("subtotal"),
                         "subtotal_after": new["subtotal"]})
        new["updated_at"] = _now()
        new["updated_by"] = user["id"]
        res = await tenant.client_acts.find_one_and_update(
            {"id": act_id, "status": DRAFT},
            {"$set": new, "$inc": {"revision": 1}, "$addToSet": {"applied_update_keys": key.key_ref}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER, session=session)
        if res is None:
            raise _err(400, "ACT_NOT_DRAFT", "Само чернова може да се редактира")
        if raw_lines is not None:
            # FG-131 / ACT77-02: old AND new offer lines are re-tiled (a line moved away
            # or removed leaves no cent behind on its old offer line)
            diff["revalued_drafts"] = await _revalue(tenant, touched, session, act_id)
            res = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0}, session=session)
            diff["after"] = _lines_digest(res["lines"])
            diff["subtotal_after"] = res.get("subtotal")
        await _audit(database, user=user, action="client_act.updated", act=res, key=key,
                     endpoint=endpoint, session=session, diff=diff)
        return await act_view(tenant, res, session=session)

    return await _run(database, body)


def validate_expected(body: Any) -> Tuple[Decimal, Dict[str, Decimal]]:
    """FG-142 (addendum D, CLAUDE.md §8 "Approval винаги сочи към exact version"): the
    confirmer states the values they saw — ``expected_total`` (the act's gross ``total``)
    and ``expected_line_values`` ({act line id: line_total}). Shape errors -> 422."""
    if not isinstance(body, dict):
        body = {}
    total = body.get("expected_total")
    lines = body.get("expected_line_values")
    if (isinstance(total, bool) or not isinstance(total, (int, float)) or not math.isfinite(total)
            or not isinstance(lines, dict) or not lines
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                   for v in lines.values())):
        raise _err(422, "EXPECTED_VALUES_REQUIRED",
                   "Потвърждението трябва да посочи сумата (expected_total) и стойностите по "
                   "редове (expected_line_values), които потвърждаващият е видял")
    # #69 (SEC-01-C03-H, F-69-04): a money value is in whole cents — never rounded silently
    from app.permissions.money_input import money_value
    money_value(total, "expected_total", allow_zero=True)
    for v in lines.values():
        money_value(v, "expected_line_values", allow_zero=True)
    return _dec(total), {str(k): _dec(v) for k, v in lines.items()}


async def confirm_act(database, *, user: Dict[str, Any], act_id: str, key: KeyedWrite,
                      endpoint: str, expected: Tuple[Decimal, Dict[str, Decimal]]
                      ) -> Dict[str, Any]:
    """FG-119: Draft -> Accepted in ONE transaction: the act is checked again against the
    offer (basis, exact price, active version, cap — FLOW-004), the reservation is verified
    under the cap, the status changes and one canonical AuditEvent is appended."""
    tenant = TenantData.for_user(database, user)

    async def body(session):
        act = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0}, session=session)
        if not act:
            raise HTTPException(status_code=404, detail="Act not found")
        if key.key_ref in (act.get("applied_update_keys") or []):
            return await act_view(tenant, act, session=session)      # resumed, already done
        if act.get("status") != DRAFT:
            raise _err(400, "ACT_NOT_DRAFT", "Само чернова може да се потвърди")
        await refuse_if_closed(tenant, act["project_id"], "приети актове", session)  # BOT4-09
        lines = act.get("lines") or []
        if not lines:
            raise _err(400, "ACT_NO_LINES", "Актът няма редове")
        raw = []
        for ln in lines:
            if not ln.get("offer_line_id"):
                raise _err(422, "OFFER_LINE_REQUIRED",
                           "Актът има ред без връзка с ред от приета оферта (създаден преди "
                           "ACT-01); поправете черновата, преди да я потвърдите")
            raw.append({"offer_line_id": ln["offer_line_id"],
                        "executed_qty": float(ln.get("executed_qty") or 0),
                        "unit_price": float(ln.get("unit_price") or 0)})
        resolved = await resolve_offer_lines(tenant, act["project_id"],
                                             [r["offer_line_id"] for r in raw], session)
        check_against_offer(raw, resolved)
        deltas = _deltas(lines)
        await check_versions_for(tenant, resolved, deltas, session)
        for olid in sorted(deltas):
            offer, ol = resolved[olid]
            await reserve(tenant, offer=offer, offer_line=ol, delta=0, session=session,
                          verify_cap=True)
        # FG-131: the accepted value continues the CONFIRMED sequence of each offer line
        # (a draft value was provisional), so Σ accepted = round(Σ confirmed × price).
        fixed = [dict(ln) for ln in lines]
        for olid in sorted(deltas):
            ol = resolved[olid][1]
            price = offer_unit_price(ol)
            others = await tenant.client_acts.find(
                {"lines.offer_line_id": olid, "status": {"$ne": DRAFT}, "id": {"$ne": act_id}},
                {"_id": 0, "lines": 1}, session=session).to_list(None)
            acc = sum(q(float(x.get("executed_qty") or 0)) for o in others
                      for x in o.get("lines") or []
                      if x.get("offer_line_id") == olid and _priced(x, price))
            for ln in fixed:
                if ln.get("offer_line_id") == olid:
                    nxt = acc + q(float(ln.get("executed_qty") or 0))
                    ln["line_total"] = float(value_at(nxt, price) - value_at(acc, price))
                    acc = nxt
        sums = _totals(fixed)
        # RC90 WP-12 (FLOW-004): the deductions fit the act; the retention is frozen here
        check_layers_fit({**act, "subtotal": sums["subtotal"], "status": DRAFT})
        retention_amount = act_layers({**act, "subtotal": sums["subtotal"], "status": DRAFT})["retention"]
        # FG-142: the approval points to exactly what was seen — a recomputed value that
        # differs refuses the confirmation (nothing is written; the transaction aborts).
        exp_total, exp_lines = expected
        changed = (_dec(sums["total"]) != exp_total
                   or set(exp_lines) != {str(ln.get("id")) for ln in fixed}
                   or any(_dec(ln.get("line_total")) != exp_lines.get(str(ln.get("id")))
                          for ln in fixed))
        if changed:
            raise _err(409, "ACT_VALUE_CHANGED",
                       "Стойността на акта при потвърждаване е %.2f (с ДДС), а потвърдената е "
                       "%.2f. Прегледайте новите стойности и потвърдете отново."
                       % (sums["total"], float(exp_total)),
                       total=sums["total"], subtotal=sums["subtotal"],
                       vat_amount=sums["vat_amount"],
                       line_values={str(ln.get("id")): ln.get("line_total") for ln in fixed},
                       expected_total=float(exp_total))
        now = _now()
        res = await tenant.client_acts.find_one_and_update(
            {"id": act_id, "status": DRAFT},
            {"$set": {"status": ACCEPTED, "accepted_at": now, "accepted_by": user["id"],
                      "retention_amount": retention_amount,      # RC90 WP-12
                      "updated_at": now, "lines": fixed, "subtotal": sums["subtotal"],
                      "vat_amount": sums["vat_amount"], "total": sums["total"]},
             "$inc": {"revision": 1}, "$addToSet": {"applied_update_keys": key.key_ref}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER, session=session)
        if res is None:
            raise _err(400, "ACT_NOT_DRAFT", "Само чернова може да се потвърди")
        moved = await _revalue(tenant, {olid: resolved[olid][1] for olid in deltas}, session,
                               act_id)
        await _audit(database, user=user, action="client_act.confirmed", act=res, key=key,
                     endpoint=endpoint, session=session,
                     diff={"status": [DRAFT, ACCEPTED], "act_number": res.get("act_number"),
                           "confirmed_total_seen": float(expected[0]),
                           "subtotal_draft": act.get("subtotal"), "subtotal": res.get("subtotal"),
                           "total": res.get("total"), "revalued_drafts": moved})
        return await act_view(tenant, res, session=session)

    return await _run(database, body)


async def _offer_of_line(tenant: TenantData, offer_line_id: str, session):
    offer = await tenant.offers.find_one({"lines.id": offer_line_id}, {"_id": 0}, session=session)
    for ol in (offer or {}).get("lines") or []:
        if ol.get("id") == offer_line_id:
            return offer, ol
    # The offer line is gone from every offer of the tenant: release against a zero cap.
    return {"id": None, "project_id": None}, {"id": offer_line_id, "qty": 0}


# ═══════════════════════════════════════════════════════════════════ RC90 WP-12
# FLOW-004 „бруто → аванс → задържане → нето“, „Фактурирай акта“ and the reversal of an
# accepted act („Reversal/correction заменя директното редактиране“, CLAUDE.md §7).
#
# New fields on ``client_acts`` (no new collection):
#   retention_percent, retention_due_date, advance_offset_amount, other_deductions,
#   other_deductions_note       — set on a Draft (POST / PUT header fields);
#   retention_amount            — frozen at confirmation (subtotal × retention_percent);
#   invoice_id, invoiced_at, invoiced_by              — „Фактурирай акта“;
#   kind "reversal", reversal_of_act_id, reversal_reason — the reversal act;
#   reversed_by_act_id, reversed_at, reversed_by, reversal_reason — on the original.
# The invoice (``invoices``) carries ``act_id``.

LAYER_FIELDS = ("retention_percent", "retention_due_date", "advance_offset_amount",
                "other_deductions", "other_deductions_note")
ACTION_INVOICE = "revenue.client_act_invoice.execute"
ACTION_REVERSE = "revenue.client_act_reverse.execute"
KIND_REVERSAL = "reversal"
INVOICE_CLOSED = frozenset({"Cancelled", "Reversed"})


def validate_layer_fields(header: Dict[str, Any]) -> Dict[str, Any]:
    """Shape of the act layer inputs (422). ``None`` = not sent."""
    out: Dict[str, Any] = {}
    for f in ("retention_percent", "advance_offset_amount", "other_deductions"):
        v = header.get(f)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            raise _err(422, "ACT_LAYER_INVALID", "Полето %s трябва да е число ≥ 0" % f, field=f)
        if f == "retention_percent" and v > 100:
            raise _err(422, "ACT_LAYER_INVALID", "Задържането е между 0 и 100 %", field=f)
        if f != "retention_percent":
            from app.permissions.money_input import money_value
            money_value(v, f, allow_zero=True)              # whole cents (#69 F-69-04)
        out[f] = float(v)
    due = header.get("retention_due_date")
    if due is not None:
        import datetime as _dt
        try:
            _dt.date.fromisoformat(str(due))
        except ValueError:
            raise _err(422, "ACT_LAYER_INVALID", "Падежът на задържането е ГГГГ-ММ-ДД",
                       field="retention_due_date")
        out["retention_due_date"] = str(due)
    note = header.get("other_deductions_note")
    if note is not None:
        if not isinstance(note, str) or len(note) > 500:
            raise _err(422, "ACT_LAYER_INVALID", "Бележката е текст до 500 знака",
                       field="other_deductions_note")
        out["other_deductions_note"] = note.strip()
    return out


def act_layers(act: Dict[str, Any]) -> Dict[str, Any]:
    """FLOW-004 §Аванси: gross → advance offset → retention → other deductions → net, all
    without VAT (the VAT follows the invoice, FLOW-006). The planned advance offset is shown
    here; the offset itself is written on the invoice (``advance_offsets``, FIX-INV-01)."""
    gross = _dec(act.get("subtotal"))
    pct = _dec(act.get("retention_percent"))
    if act.get("retention_amount") is not None and act.get("status") != DRAFT:
        retention = _dec(act.get("retention_amount"))
    else:
        retention = (gross * pct / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    advance = _dec(act.get("advance_offset_amount"))
    other = _dec(act.get("other_deductions"))
    net = gross - advance - retention - other
    return {"gross": cents(gross), "advance_offset": cents(advance),
            "retention_percent": float(pct), "retention": cents(retention),
            "retention_due_date": act.get("retention_due_date"),
            "other_deductions": cents(other), "other_deductions_note": act.get("other_deductions_note"),
            "net": cents(net), "valid": net >= 0 or gross < 0,
            "currency": act.get("currency") or "EUR"}


def with_layers(view: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(view)
    out["layers"] = act_layers(view)
    out["reversed"] = bool(view.get("reversed_by_act_id"))
    out["invoiced"] = bool(view.get("invoice_id"))
    return out


LAYER_MONEY_KEYS = frozenset({"layers", "retention_amount", "advance_offset_amount",
                              "other_deductions"})


def strip_layer_money(view: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in view.items() if k not in LAYER_MONEY_KEYS}


def check_layers_fit(act: Dict[str, Any]) -> None:
    """At confirmation: the deductions never exceed the act value (409)."""
    layers = act_layers(act)
    if not layers["valid"]:
        raise _err(409, "ACT_DEDUCTIONS_EXCEED_VALUE",
                   "Аванс + задържане + удръжки (%.2f) са повече от стойността на акта (%.2f)"
                   % (layers["advance_offset"] + layers["retention"] + layers["other_deductions"],
                      layers["gross"]), layers=layers)


async def four_eyes_enabled(tenant: TenantData) -> bool:
    """Р100 / К1 for client acts: the tenant setting ``client_act_four_eyes`` (feature_flags,
    default OFF — the plan asks four eyes for the subcontractor act; Krum may extend it)."""
    flag = await tenant.feature_flags.find_one({"module_code": "client_act_four_eyes"},
                                               {"_id": 0, "enabled": 1})
    return bool(flag and flag.get("enabled") is True)


def _counterparty(project: Dict[str, Any], company: Optional[Dict[str, Any]],
                  person: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    det = project.get("invoice_details") or {}
    if det.get("company_name"):
        return {"counterparty_name": det.get("company_name"), "counterparty_eik": det.get("eik") or None,
                "counterparty_vat_no": det.get("vat_number") or None,
                "counterparty_address": det.get("registered_address") or None,
                "counterparty_mol": det.get("mol") or None}
    if company:
        return {"counterparty_name": company.get("name"), "counterparty_eik": company.get("eik") or None,
                "counterparty_vat_no": company.get("vat_number") or None,
                "counterparty_address": company.get("address") or None,
                "counterparty_mol": company.get("mol") or None}
    if person:
        return {"counterparty_name": ("%s %s" % (person.get("first_name", ""),
                                                 person.get("last_name", ""))).strip() or None}
    return {"counterparty_name": None}


async def invoice_act(database, *, user: Dict[str, Any], act_id: str, key: KeyedWrite,
                      body: Dict[str, Any], endpoint: str) -> Dict[str, Any]:
    """„Фактурирай акта“ (FLOW-004 → FLOW-006): one Draft ISSUED invoice whose lines and sums
    are exactly the accepted act's, linked both ways (``invoices.act_id`` /
    ``client_acts.invoice_id``), in one transaction with the AuditEvent. One invoice per act;
    a cancelled invoice frees the act for a new one."""
    from app.routes.finance import get_next_invoice_no
    tenant = TenantData.for_user(database, user)
    invoice_id = key.derived_id("invoice")
    if key.wf is not None and key.wf.resumed:
        done = await tenant.invoices.find_one({"id": invoice_id}, {"_id": 0})
        if done is not None:
            return done
    act0 = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0})
    if not act0:
        raise HTTPException(status_code=404, detail="Act not found")
    number = (body.get("invoice_no") or "").strip() if isinstance(body.get("invoice_no"), str) else ""
    if not number:
        number = await get_next_invoice_no(tenant, "Issued")
    if not number:
        raise _err(422, "INVOICE_NO_REQUIRED",
                   "Автоматичната номерация на изходящите фактури е изключена — посочете номер")
    if await tenant.invoices.find_one({"direction": "Issued", "invoice_no": number}, {"_id": 1}):
        raise _err(409, "INVOICE_NO_TAKEN", "Фактура с номер %s вече има" % number)
    today = _now()[:10]
    issue_date = body.get("issue_date") or today
    due_date = body.get("due_date") or issue_date

    async def txn(session):
        act = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0}, session=session)
        if act.get("status") != ACCEPTED:
            raise _err(409, "ACT_NOT_ACCEPTED", "Фактурира се само приет (потвърден) акт")
        if act.get("kind") == KIND_REVERSAL or act.get("reversed_by_act_id"):
            raise _err(409, "ACT_REVERSED", "Сторниран акт не се фактурира")
        if act.get("invoice_id"):
            prior = await tenant.invoices.find_one({"id": act["invoice_id"]},
                                                   {"_id": 0, "status": 1, "invoice_no": 1},
                                                   session=session)
            if prior and prior.get("status") not in INVOICE_CLOSED:
                raise _err(409, "ACT_ALREADY_INVOICED",
                           "Актът вече е фактуриран (фактура %s)" % prior.get("invoice_no"),
                           invoice_id=act["invoice_id"])
        if act.get("vat_percent") is None:
            raise _err(422, "ACT_MIXED_VAT", "Редовете на акта са с различен ДДС — "
                       "фактурирайте ги поотделно")
        project = await tenant.projects.find_one({"id": act["project_id"]}, {"_id": 0},
                                                 session=session) or {}
        company = person = None
        if project.get("owner_type") == "company" and project.get("owner_id"):
            company = await tenant.companies.find_one({"id": project["owner_id"]}, {"_id": 0},
                                                      session=session)
        elif project.get("owner_type") == "person" and project.get("owner_id"):
            person = await tenant.persons.find_one({"id": project["owner_id"]}, {"_id": 0},
                                                   session=session)
        now = _now()
        lines = [{"id": str(uuid.uuid5(_NS, "%s|%s" % (invoice_id, ln.get("id")))),
                  "description": ln.get("activity_name") or ln.get("activity_code") or "СМР",
                  "unit": ln.get("unit"), "qty": ln.get("executed_qty"),
                  "unit_price": ln.get("unit_price"), "line_total": ln.get("line_total"),
                  "project_id": act["project_id"], "act_line_id": ln.get("id"), "sort_order": n}
                 for n, ln in enumerate(act.get("lines") or [])]
        layers = act_layers(act)
        notes = "По акт %s" % act.get("act_number")
        if layers["advance_offset"]:
            notes += "; аванс за приспадане %.2f (през „Приспадни аванс“)" % layers["advance_offset"]
        if layers["retention"]:
            notes += "; задържане %.2f до %s" % (layers["retention"], act.get("retention_due_date") or "—")
        if layers["other_deductions"]:
            # BOT4-16 (FLOW-004 §Аванси): the other deductions travel with the invoice too
            notes += "; други удръжки %.2f" % layers["other_deductions"]
            if layers["other_deductions_note"]:
                notes += " (%s)" % layers["other_deductions_note"]
        if layers["advance_offset"] or layers["retention"] or layers["other_deductions"]:
            notes += "; нето за плащане без ДДС %.2f" % layers["net"]
        invoice = {
            "id": invoice_id, "org_id": user["org_id"], "direction": "Issued", "kind": "Invoice",
            "invoice_no": number, "status": "Draft", "project_id": act["project_id"],
            "act_id": act_id, "act_number": act.get("act_number"),
            **_counterparty(project, company, person),
            "issue_date": issue_date, "due_date": due_date, "currency": act.get("currency") or "EUR",
            "vat_percent": act.get("vat_percent"), "lines": lines,
            "subtotal": act.get("subtotal"), "vat_amount": act.get("vat_amount"),
            "total": act.get("total"), "paid_amount": 0, "remaining_amount": act.get("total"),
            "notes": notes, "created_at": now, "updated_at": now, "created_by": user["id"],
            "source": "client_act",
        }
        await tenant.invoices.insert_one(dict(invoice), session=session)
        res = await tenant.client_acts.find_one_and_update(
            {"id": act_id, "status": ACCEPTED, "invoice_id": act.get("invoice_id")},
            {"$set": {"invoice_id": invoice_id, "invoiced_at": now, "invoiced_by": user["id"],
                      "updated_at": now},
             "$push": {"invoice_history": {"invoice_id": invoice_id, "at": now, "by": user["id"]}}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER, session=session)
        if res is None:
            raise _err(409, "ACT_CHANGED", "Актът току-що се промени — опитайте отново")
        await _audit(database, user=user, action="client_act.invoiced", act=res, key=key,
                     endpoint=endpoint, session=session,
                     diff={"invoice_id": invoice_id, "invoice_no": number,
                           "previous_invoice_id": act.get("invoice_id"),
                           "subtotal": act.get("subtotal"), "total": act.get("total")})
        invoice.pop("_id", None)
        return invoice

    await _ensure_invoices(database)
    return await _run(database, txn)


async def _ensure_invoices(database) -> None:
    """ACT77-01: the collection a transaction writes exists before it (no implicit create)."""
    if "invoices" not in set(await database.list_collection_names(filter={"name": "invoices"})):
        try:
            await database.create_collection("invoices")
        except CollectionInvalid:
            pass
        except OperationFailure as exc:
            if exc.code != 48:
                raise


async def reverse_act(database, *, user: Dict[str, Any], act_id: str, key: KeyedWrite,
                      reason: str, endpoint: str) -> Dict[str, Any]:
    """Сторно of an ACCEPTED act: a new act (``kind`` "reversal", status Accepted) with the
    same lines at minus quantity and minus value; the original stays as it was and points to
    it. Σ over the accepted acts of the line is back to what it was before the act, so the
    remainder is free again; every report that sums accepted acts nets to zero. An invoiced
    act is reversed only after its invoice is cancelled (FLOW-006 has its own reversal)."""
    tenant = TenantData.for_user(database, user)
    rev_id = key.derived_id("reversal")
    if key.wf is not None and key.wf.resumed:
        done = await tenant.client_acts.find_one({"id": rev_id}, {"_id": 0})
        if done is not None:
            return with_layers(await act_view(tenant, done))

    async def txn(session):
        act = await tenant.client_acts.find_one({"id": act_id}, {"_id": 0}, session=session)
        if not act:
            raise HTTPException(status_code=404, detail="Act not found")
        if act.get("kind") == KIND_REVERSAL:
            raise _err(409, "ACT_IS_REVERSAL", "Сторно-акт не се сторнира")
        if act.get("status") != ACCEPTED:
            raise _err(409, "ACT_NOT_ACCEPTED",
                       "Сторнира се само приет акт; черновата се поправя с редакция")
        if act.get("reversed_by_act_id"):
            raise _err(409, "ACT_ALREADY_REVERSED", "Актът вече е сторниран",
                       reversal_act_id=act["reversed_by_act_id"])
        if act.get("invoice_id"):
            inv = await tenant.invoices.find_one({"id": act["invoice_id"]},
                                                 {"_id": 0, "status": 1, "invoice_no": 1},
                                                 session=session)
            if inv and inv.get("status") not in INVOICE_CLOSED:
                raise _err(409, "ACT_INVOICED",
                           "Актът е фактуриран (%s) — първо анулирайте/сторнирайте фактурата"
                           % inv.get("invoice_no"), invoice_id=act["invoice_id"])
        now = _now()
        lines = []
        touched: Dict[str, Dict[str, Any]] = {}
        for n, ln in enumerate(act.get("lines") or []):
            olid = ln.get("offer_line_id")
            units = q(float(ln.get("executed_qty") or 0))
            lines.append({**ln, "id": str(uuid.uuid5(_NS, "%s|%s" % (rev_id, ln.get("id")))),
                          "executed_qty": unq(-units),
                          "executed_percent": -float(ln.get("executed_percent") or 0),
                          "line_total": -float(ln.get("line_total") or 0),
                          "reverses_line_id": ln.get("id"), "sort_order": n})
            if olid and units:
                offer, ol = await _offer_of_line(tenant, olid, session)
                await reserve(tenant, offer=offer, offer_line=ol, delta=-units, session=session)
                if offer.get("id"):
                    touched[olid] = ol
        number = await next_act_number(tenant, session)
        layers = act_layers(act)
        reversal = {
            "_id": rev_id, "id": rev_id, "org_id": user["org_id"],
            "project_id": act["project_id"], "source_offer_id": act.get("source_offer_id"),
            "source_offer_ids": act.get("source_offer_ids") or [], "act_number": number,
            "number_source": NUMBER_SOURCE, "actuation_mode": act.get("actuation_mode", "fixed_price"),
            "act_date": now[:10], "period_from": act.get("period_from"),
            "period_to": act.get("period_to"), "lines": lines,
            "subtotal": -float(act.get("subtotal") or 0),
            "vat_percent": act.get("vat_percent"),
            "vat_amount": -float(act.get("vat_amount") or 0),
            "total": -float(act.get("total") or 0), "currency": act.get("currency") or "EUR",
            "notes": "Сторно на %s: %s" % (act.get("act_number"), reason),
            "status": ACCEPTED, "kind": KIND_REVERSAL, "reversal_of_act_id": act_id,
            "reversal_reason": reason, "revision": 1, "created_at": now, "updated_at": now,
            "created_by": user["id"], "accepted_at": now, "accepted_by": user["id"],
            # BOT4-15 (FLOW-004): the layers are reversed with the act — act + сторно = 0 on
            # every layer, not only on the gross
            "retention_percent": layers["retention_percent"],
            "retention_amount": 0.0 - layers["retention"],
            "retention_due_date": layers["retention_due_date"],
            "advance_offset_amount": 0.0 - layers["advance_offset"],
            "other_deductions": 0.0 - layers["other_deductions"],
            "other_deductions_note": layers["other_deductions_note"],
        }
        await tenant.client_acts.insert_one(dict(reversal), session=session)
        res = await tenant.client_acts.find_one_and_update(
            {"id": act_id, "status": ACCEPTED, "reversed_by_act_id": {"$exists": False}},
            {"$set": {"reversed_by_act_id": rev_id, "reversed_at": now, "reversed_by": user["id"],
                      "reversal_reason": reason, "updated_at": now}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER, session=session)
        if res is None:
            raise _err(409, "ACT_ALREADY_REVERSED", "Актът вече е сторниран")
        moved = await _revalue(tenant, touched, session, rev_id)
        await _audit(database, user=user, action="client_act.reversed", act=res, key=key,
                     endpoint=endpoint, session=session,
                     diff={"reversal_act_id": rev_id, "reversal_act_number": number,
                           "reason": reason, "lines": _lines_digest(act.get("lines") or []),
                           "subtotal": act.get("subtotal"), "revalued_drafts": moved})
        reversal.pop("_id", None)
        return with_layers(await act_view(tenant, reversal, session=session))

    return await _run(database, txn)
