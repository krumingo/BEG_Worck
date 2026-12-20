"""Р166 (1) — when two invoices may NOT carry the same number.

Canon: Р53(1) (`docs/architecture/RECOVERY_EXECUTION_PROPOSAL_2026-10-17.md`) and
INV-CN-01 Допълнение C (`docs/architecture/tasks/INV-CN-01_CREDIT_DEBIT_NOTES.md`):

* incoming (``direction == "Received"``): a duplicate only for the SAME supplier + number —
  key (org, supplier, invoice_no). Different suppliers may use the same number.
* outgoing (every other direction, i.e. ``"Issued"``): our own series — key
  (org, direction, invoice_no). An incoming number never blocks it.

The supplier is its ЕИК (Р53(1) "доставчик (ЕИК)", Р55(1) makes it mandatory for an incoming
invoice). Rows without an ЕИК are legacy (Р55: a DQ task, not this package); for them the
supplier is the counterparty record (``supplier_counterparty_id``) and, without one, the
normalised name. The database index covers the ЕИК rows; the create / edit check covers all.

Before Р166 one unique index ``(org_id, invoice_no)`` refused the same number across every
supplier AND across both directions. The new indexes are strictly looser, so data that obeyed
the old index always obeys them: they are created first, and only when both exist is the old
index dropped — by its exact name AND keys.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from pymongo.errors import DuplicateKeyError, OperationFailure

logger = logging.getLogger(__name__)

INCOMING = "Received"

#: our own (outgoing) series: one number per direction in the tenant
OUTGOING_INDEX = (
    [("org_id", 1), ("direction", 1), ("invoice_no", 1)],
    {"name": "r166_outgoing_invoice_no", "unique": True,
     "partialFilterExpression": {"direction": "Issued", "invoice_no": {"$gt": ""}}},
)
#: Р53(1): a supplier invoice is a duplicate only for the same supplier ЕИК + number
INCOMING_INDEX = (
    [("org_id", 1), ("counterparty_eik", 1), ("invoice_no", 1)],
    {"name": "r166_incoming_supplier_invoice_no", "unique": True,
     "partialFilterExpression": {"direction": INCOMING, "counterparty_eik": {"$gt": ""},
                                 "invoice_no": {"$gt": ""}}},
)
NEW_INDEXES = (OUTGOING_INDEX, INCOMING_INDEX)
#: the pre-Р166 index (server.py created it without a name → Mongo's default name)
LEGACY_INDEX_NAME = "org_id_1_invoice_no_1"
LEGACY_INDEX_KEYS = [("org_id", 1), ("invoice_no", 1)]

DUPLICATE_MESSAGE = "Фактура с номер {no} вече съществува"
DUPLICATE_SUPPLIER_MESSAGE = "Фактура с номер {no} от този доставчик вече съществува"


# ─────────────────────────────────────────────────────────────────── supplier identity
def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def supplier_eik(invoice: Dict[str, Any]) -> str:
    return _text(invoice.get("counterparty_eik"))


def _supplier_record(invoice: Dict[str, Any]) -> str:
    return _text(invoice.get("supplier_counterparty_id"))


def _supplier_name(invoice: Dict[str, Any]) -> str:
    return " ".join(_text(invoice.get("counterparty_name")).lower().split())


def same_supplier(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Р53(1): the ЕИК when both have one; else the counterparty record when both have one;
    else (both without an ЕИК — legacy rows) the normalised name."""
    ea, eb = supplier_eik(a), supplier_eik(b)
    if ea and eb:
        return ea == eb
    ca, cb = _supplier_record(a), _supplier_record(b)
    if ca and cb:
        return ca == cb
    if ea or eb:
        return False
    return _supplier_name(a) == _supplier_name(b)


def is_duplicate(candidate: Dict[str, Any], other: Dict[str, Any]) -> bool:
    """Would ``candidate`` and ``other`` break the Р166 rule? (same tenant assumed)"""
    no = _text(candidate.get("invoice_no"))
    if not no or no != _text(other.get("invoice_no")):
        return False
    if candidate.get("direction") != other.get("direction"):
        return False                                   # the two series are separate
    if candidate.get("direction") == INCOMING:
        return same_supplier(candidate, other)
    return True


async def find_duplicate(tenant, candidate: Dict[str, Any],
                         exclude_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The invoice that already holds ``candidate``'s number under the Р166 rule, or None.
    ``candidate`` is the invoice as it will be stored (create) or as it will be after the
    edit (``{**current, **update}``). The same rule on create and on edit."""
    no = _text(candidate.get("invoice_no"))
    if not no:
        return None
    flt: Dict[str, Any] = {"direction": candidate.get("direction"), "invoice_no": no}
    if exclude_id:
        flt["id"] = {"$ne": exclude_id}
    rows = await tenant.invoices.find(
        flt, {"_id": 0, "id": 1, "direction": 1, "invoice_no": 1, "counterparty_eik": 1,
              "supplier_counterparty_id": 1, "counterparty_name": 1}).to_list(None)
    for row in rows:
        if is_duplicate(candidate, row):
            return row
    return None


def duplicate_message(candidate: Dict[str, Any]) -> str:
    template = DUPLICATE_SUPPLIER_MESSAGE if candidate.get("direction") == INCOMING else DUPLICATE_MESSAGE
    return template.format(no=_text(candidate.get("invoice_no")))


def is_duplicate_key_error(exc: BaseException) -> bool:
    """A unique-index refusal (also when it comes out of a transaction)."""
    if isinstance(exc, DuplicateKeyError):
        return True
    return isinstance(exc, OperationFailure) and getattr(exc, "code", None) in (11000, 11001)


# ──────────────────────────────────────────────────────────────────────── indexes
def index_keys(spec) -> List[tuple]:
    return [(str(k), int(v)) for k, v in spec]


async def ensure_invoice_number_indexes(database, database_name: str = "?") -> Dict[str, Any]:
    """Idempotent, at startup, for one database. Creates the two Р166 indexes; drops the old
    ``(org_id, invoice_no)`` index only when both new ones exist and the old one is exactly
    that index (name, keys, unique). A failure is logged (ALARM) and never stops the start —
    the create / edit check still applies the rule."""
    report: Dict[str, Any] = {"database": database_name, "created": [], "failed": [],
                              "legacy_dropped": False}
    for keys, opts in NEW_INDEXES:
        try:
            await database.invoices.create_index(keys, **opts)
            report["created"].append(opts["name"])
        except OperationFailure as exc:                 # DuplicateKeyError is one too
            report["failed"].append(opts["name"])
            logger.critical("ALARM Р166: index %s on %s.invoices NOT created (%s); the old "
                            "index is kept", opts["name"], database_name, exc)
    if report["failed"]:
        return report
    info = await database.invoices.index_information()
    present = {opts["name"] for _, opts in NEW_INDEXES}
    if not present <= set(info):
        report["failed"].extend(sorted(present - set(info)))
        return report
    legacy = info.get(LEGACY_INDEX_NAME)
    if legacy and index_keys(legacy.get("key", [])) == LEGACY_INDEX_KEYS and legacy.get("unique"):
        await database.invoices.drop_index(LEGACY_INDEX_NAME)
        report["legacy_dropped"] = True
        logger.warning("Р166: dropped the old unique index %s on %s.invoices",
                       LEGACY_INDEX_NAME, database_name)
    return report


async def installation_database_names(op_db, system_db) -> List[str]:
    """The operational database and every database the Tenant Registry names (the same
    enumeration as OH-01 / PWA-02)."""
    names = [op_db.name]
    records = await system_db["tenant_registry"].find(
        {}, {"_id": 0, "database_name": 1}).to_list(None)
    for r in records:
        name = r.get("database_name")
        if name and name not in names:
            names.append(name)
    return names


async def ensure_invoice_number_indexes_for_installation(op_db, system_db) -> List[Dict[str, Any]]:
    out = []
    for name in await installation_database_names(op_db, system_db):
        out.append(await ensure_invoice_number_indexes(
            op_db if name == op_db.name else op_db.client[name], name))
    return out
