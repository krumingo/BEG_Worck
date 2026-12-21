"""WP-05 shared helpers: errors, Idempotency-Key, AuditEvent history, numbers."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException

from app.services.deliveries.constants import SOURCE_FLOW

MAX_KEY_LENGTH = 200
_NS = uuid.UUID("5c0a7e11-0d0e-4a55-9c05-0000000000a5")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"error_code": code, "message": message,
                                                     **extra})


def num(value: Any, field: str, *, allow_zero: bool = False) -> float:
    """A finite JSON number (> 0, or >= 0 with ``allow_zero``), else 422."""
    import math
    try:
        ok = not isinstance(value, bool) and isinstance(value, (int, float)) \
            and math.isfinite(value)
    except OverflowError:                         # an integer too large for a number
        ok = False
    if not ok:
        raise err(422, "QTY_INVALID", "Полето %s трябва да е число" % field, field=field)
    if value < 0 or (value == 0 and not allow_zero):
        raise err(422, "QTY_INVALID", "Количеството (%s) трябва да е по-голямо от 0" % field,
                  field=field)
    return round(float(value), 4)


def r4(value: float) -> float:
    return round(float(value or 0), 4)


# The body fields of requests and deliveries, by JSON shape (BOT2-12).
_TEXT_FIELDS = frozenset((
    "project_id", "request_id", "line_id", "claim_id", "driver_id", "vehicle_unit_id",
    "warehouse_id", "supplier_id", "supplier_name", "type", "delivery_mode", "decision",
    "status", "date", "needed_when", "needed_date", "stage_name", "notes", "note", "reason",
    "source_channel", "source_offer_id", "source_offer_type", "item_id", "material_name",
    "unit", "category", "linked_offer_line_id", "pause_reason"))
_TEXT_LISTS = frozenset(("line_ids", "file_ids"))


def check_body(data: Any, where: str = "") -> None:
    """A malformed body answers 422 with the field, never 500: ``null`` counts as absent;
    unknown fields are ignored, as before."""
    def bad(field, kind):
        return err(422, "BODY_INVALID", "Полето %s трябва да е %s" % (where + field, kind),
                   field=where + field)
    for field, value in data.items():
        if value is None:
            continue
        if field in _TEXT_FIELDS and not isinstance(value, str):
            raise bad(field, "текст")
        if field in _TEXT_LISTS and not (
                isinstance(value, list) and all(isinstance(x, str) for x in value)):
            raise bad(field, "списък от текстове")
        if field == "lines":
            if not (isinstance(value, list) and all(isinstance(x, dict) for x in value)):
                raise bad(field, "списък от редове")
            for i, line in enumerate(value):
                check_body(line, "%slines[%d]." % (where, i))
        if field == "source":
            if not isinstance(value, dict):
                raise bad(field, "обект")
            check_body(value, where + "source.")
        if field == "items" and not (isinstance(value, dict) and all(
                x is None or isinstance(x, str) for x in value.values())):
            raise bad(field, "ред → артикул")


async def check_files(tenant, file_ids: List[str]) -> List[str]:
    """BOT2-08 — a photo is a file of THIS company in the register (FLOW-016), not archived;
    any other id → 422, before anything is written. Returns the ids without repeats."""
    from app.services.media.taxonomy import STATUS_ARCHIVED
    ids = list(dict.fromkeys(file_ids))
    if not ids:
        return ids
    rows = await tenant.media_files.find(
        {"id": {"$in": ids}, "status": {"$ne": STATUS_ARCHIVED}},
        {"_id": 0, "id": 1}).to_list(len(ids))
    missing = [f for f in ids if f not in {r["id"] for r in rows}]
    if missing:
        raise err(422, "FILE_NOT_FOUND", "Снимката не е намерена — снимай я отново",
                  file_ids=missing)
    return ids


# ═══════════════════════════════════════════════════════════════════ idempotency
def require_key(raw: Optional[str]) -> str:
    key = (raw or "").strip()
    if len(key) > MAX_KEY_LENGTH:
        raise err(422, "IDEMPOTENCY_KEY_INVALID",
                  "Idempotency-Key е по-дълъг от %d знака" % MAX_KEY_LENGTH)
    if not key:
        raise err(428, "IDEMPOTENCY_KEY_REQUIRED",
                  "Записът изисква заглавие Idempotency-Key")
    return key


class KeyedOp:
    """One WP-05 write under its Idempotency-Key (the W0-04 registry,
    ``audit_idempotency`` of the tenant). The same key with the same body returns
    the stored answer; with another body → 409 IDEMPOTENCY_CONFLICT. A failure
    marks the key FAILED, so the SAME request may be repeated: every step below
    is idempotent (canonical movements carry deterministic keys)."""

    _PAYLOAD = "json:"

    def __init__(self, tenant, user: Dict[str, Any], action: str, raw_key: Optional[str]):
        self.tenant = tenant
        self.user = user
        self.action = action
        self.key = "%s:%s" % (user["id"], require_key(raw_key))
        self.wf = None

    def ref(self) -> str:
        """A hash of the scoped key (never the raw key) for the record and the audit."""
        return hashlib.sha256(("%s\x1f%s" % (self.action, self.key)).encode()).hexdigest()[:32]

    def derived_id(self, name: str) -> str:
        return str(uuid.uuid5(_NS, "%s\x1f%s\x1f%s\x1f%s" % (
            self.user["org_id"], self.action, self.key, name)))

    async def run(self, fingerprint_payload: Any, write: Callable[[], Awaitable[Any]]) -> Any:
        from app.audit.idempotency import (IDEMPOTENCY_DUPLICATE, IDEMPOTENCY_STARTED,
                                           request_fingerprint)
        from app.permissions.workflow import RecoverableWrite
        self.wf = await RecoverableWrite(
            self.tenant._db, tenant_id=self.user["org_id"], action=self.action,   # noqa: SLF001
            key=self.key, fingerprint=request_fingerprint(fingerprint_payload)).begin()
        if self.wf.already_completed:
            ref = self.wf.completed_reference or ""
            if ref.startswith(self._PAYLOAD):
                return json.loads(ref[len(self._PAYLOAD):])
        state = self.wf.state
        if (state.get("status") == IDEMPOTENCY_DUPLICATE
                and state.get("prior_status") == IDEMPOTENCY_STARTED):
            raise err(409, "IDEMPOTENCY_IN_PROGRESS",
                      "Същата заявка още се изпълнява; опитайте отново след малко")
        try:
            result = await write()
            await self.wf.complete(self._PAYLOAD + json.dumps(
                result, default=str, ensure_ascii=False, sort_keys=True))
        except BaseException as exc:
            code = "WP05_WRITE_FAILED"
            if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
                code = exc.detail.get("error_code") or code
            try:
                await self.wf.fail(code)
            except Exception:                       # noqa: BLE001 — keep the real error
                pass
            raise
        return result


async def in_tx(tenant, body: Callable[[Any], Awaitable[Any]]) -> Any:
    """``body(session)`` — a request and a trip that change together, or not at all."""
    from app.services import auth_tx
    try:
        return await auth_tx.run_in_transaction(tenant._db, body)          # noqa: SLF001
    except auth_tx.TransactionsUnavailable as exc:
        raise err(503, "TRANSACTIONS_UNAVAILABLE", "Записът изисква транзакция, а базата "
                  "не я поддържа — нищо не е записано") from exc


# ═══════════════════════════════════════════════════════════════════ history
async def audit(tenant, *, user: Dict[str, Any], action: str, entity_type: str,
                entity_id: str, project_id: Optional[str], diff: Dict[str, Any],
                text: str, op: Optional[KeyedOp] = None, endpoint: str = "",
                file_ids: Optional[List[str]] = None, reason: Optional[str] = None,
                correlation_id: Optional[str] = None) -> Dict[str, Any]:
    """The history of a request / trip is the AuditEvent chain (FLOW-040).
    ``text`` is the human line shown in "История" (Р186: every request has a history)."""
    from app.audit.envelope import RETENTION_R1_CRITICAL_BUSINESS, build_event
    from app.audit.store import record_event
    event = build_event(
        tenant_id=user["org_id"], actor_type="human", actor_id=user["id"], action=action,
        source_flow=SOURCE_FLOW, retention_class=RETENTION_R1_CRITICAL_BUSINESS,
        entity_type=entity_type, entity_id=entity_id,
        scope_type="project" if project_id else None, scope_id=project_id,
        structured_diff=dict(diff, text=text, actor_role=user.get("role"),
                             actor_name=user_name(user)),
        reason=reason, tool_or_endpoint=endpoint, source_channel="api",
        idempotency_key=op.ref() if op else None, related_file_ids=file_ids or [],
        correlation_id=correlation_id)
    return await record_event(tenant._db, event)                 # noqa: SLF001


async def history(tenant, entity_ids: List[str]) -> List[Dict[str, Any]]:
    """Readable history of a request (and of the trips that carried its lines)."""
    rows = await tenant._db["audit_events"].find(                 # noqa: SLF001
        {"tenant_id": tenant.org_id, "entity_id": {"$in": list(entity_ids)},
         "source_flow": SOURCE_FLOW},
        {"_id": 0, "event_id": 1, "occurred_at": 1, "action": 1, "actor_id": 1,
         "entity_type": 1, "entity_id": 1, "structured_diff": 1, "reason": 1,
         "related_file_ids": 1},
    ).sort("sequence", 1).to_list(1000)
    out = []
    for r in rows:
        d = r.get("structured_diff") or {}
        out.append({"at": r.get("occurred_at"), "action": r.get("action"),
                    "by": r.get("actor_id"), "by_name": d.get("actor_name"),
                    "by_role": d.get("actor_role"), "text": d.get("text"),
                    "entity_type": r.get("entity_type"), "entity_id": r.get("entity_id"),
                    "reason": r.get("reason"), "file_ids": r.get("related_file_ids") or [],
                    "event_id": r.get("event_id")})
    return out


def user_name(user: Dict[str, Any]) -> str:
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)
    return name or user.get("name") or user.get("id") or ""


async def load_user(tenant, user_id: str) -> Optional[Dict[str, Any]]:
    if not user_id:
        return None
    return await tenant.users.find_one({"id": user_id},
                                       {"_id": 0, "password_hash": 0, "password": 0})


async def next_trip_number(tenant) -> str:
    last = await tenant.deliveries.find_one(
        {"kind": "trip", "trip_number": {"$exists": True}},
        {"_id": 0, "trip_number": 1}, sort=[("created_at", -1)])
    n = 1
    if last and last.get("trip_number"):
        try:
            n = int(str(last["trip_number"]).split("-")[1]) + 1
        except (IndexError, ValueError):
            n = 1
    return "TR-%04d" % n
