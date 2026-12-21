"""
RC90 WP-15 — FLOW-040 §9, §11, §12: the READ side of the one audit log ``audit_events``.

There is no second log and nothing here changes an event. A reader gets a permission
FILTERED view; the filter is part of the query (never applied after the page is cut):

  Owner                       the whole firm (L3)
  Admin                       everything except pay and bank events
  Accountant                  finance / pay domain (L2) + own actions
  SiteManager, Technician     operational events of their own projects (L1), no pay, no
                              money, no permission events + own actions
  Warehousekeeper             warehouse / asset / delivery events (L1) + own actions
  everyone else (Worker,      own actions only (L0)
  Driver, Viewer, …)

``personal``: ЕГН, IBAN and phone numbers are masked for EVERY reader, by the name of the
field and by the shape of the text — the audit view is never the place to read them.
Amounts are removed for a reader without the money right (R20).

FLOW-040 §12: a search over the whole firm is itself audited (``audit.search``). It is
written BEFORE the answer, on the first page; if it cannot be written, nothing is shown.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, List, Optional

from app.services.ai.redact import _redact_ibans
from app.services.project_lifecycle import refuse
from app.tenancy.data_access import TenantData

MASK = "•••"
MAX_PAGE = 100
SOURCE_FLOW = "FLOW-040"

# ═══════════════════════════════════════════════════════ masking
_PII_KEY = re.compile(r"(^|_)(egn|lnch|iban|phone|phones|mobile|gsm|bank_account|personal_number|"
                      r"personal_id|id_card|id_number)(_|$)|phone_normalized", re.IGNORECASE)
#: Ids and hashes: digits in them are not a person's data.
_OPAQUE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
                     r"|(?<![0-9A-Za-z])[0-9a-f]{32,}(?![0-9A-Za-z])")
#: 10 digits whose first six are a birth date with the ЕГН month offsets (+20 / +40),
#: checksum valid or not — a mistyped ЕГН is still personal; an invoice number such as
#: 0000000123 is not a date and stays readable.
_EGN = re.compile(r"(?<![0-9A-Za-z])\d{2}(?:[024][1-9]|[135][0-2])(?:0[1-9]|[12]\d|3[01])\d{4}(?![0-9A-Za-z])")
#: „00…“ needs at least 12 digits (00359…): a ten-digit invoice number 0000000123 / 0012345678
#: is not a phone.
_PHONE = re.compile(r"(?:\+\d(?:[ \-/()]{0,2}\d){7,14}|(?<!\d)00[1-9](?:[ \-/()]{0,2}\d){9,13})(?!\d)"
                    r"|(?<![0-9A-Za-z])0[89]\d(?:[ \-/]?\d){7}(?!\d)")
_AMOUNT = re.compile(r"\d[\d\s.,]*\s?(?:€|лв\.?|EUR|BGN)", re.IGNORECASE)


def mask_text(text: str) -> str:
    out, pos = [], 0
    for m in _OPAQUE.finditer(text):
        out += [_mask_plain(text[pos:m.start()]), m.group(0)]
        pos = m.end()
    out.append(_mask_plain(text[pos:]))
    return "".join(out)


def _mask_plain(text: str) -> str:
    text = _redact_ibans(text).replace("[скрито]", MASK)
    return _EGN.sub(MASK, _PHONE.sub(MASK, text))


def mask_personal(value: Any, key: str = "") -> Any:
    """A copy with ЕГН / IBAN / phones hidden, at any depth."""
    if key and _PII_KEY.search(key) and value not in (None, "", [], {}):
        return MASK
    if isinstance(value, dict):
        return {k: mask_personal(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_personal(v) for v in value]
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, int) and not isinstance(value, bool) and value > 99_999_999:
        return mask_text(str(value)) if mask_text(str(value)) != str(value) else value
    return value


# ═══════════════════════════════════════════════════════ who sees what
#: Pay and bank (FLOW-040 §11: „няма автоматичен достъп до payroll, банково съдържание“).
_PAY = (r"^(pay_run|payroll|payslip|hr\.|accountable\.|contract_payment|labor_terms|"
        r"finance\.(employee_dossier|contract_tranche|account)|"
        r"settings\.(payroll_week|workers_see_pay)|.*iban)")
_PAY_FLOW = "FLOW-028"
_FINANCE = (r"^(finance\.|revenue\.|client_act\.|pay_run|payroll|payslip|hr\.|accountable\.|"
            r"contract_payment|overhead\.|pricing\.|procurement\.|offers\.|extra_work\.|"
            r"counterparty\.|material\.|dq\.|subcontractor|labor_quantity\.|labor_terms|"
            r"settings\.(payroll_week|workers_see_pay))")
_NOT_FIELD = (r"^(finance\.|revenue\.|overhead\.|pricing\.|user\.|permission\.|auth\.|settings\.|"
              r"audit\.|master_data\.|counterparty\.|sync\.device)")
_WAREHOUSE = r"^(warehouse|asset|material_request\.|delivery_trip\.|material\.)"

FULL, NO_PAY, FINANCE, PROJECTS, WAREHOUSE, OWN = (
    "full", "all_except_pay", "finance", "projects", "warehouse", "own")
SCOPE_OF = {"Owner": FULL, "Admin": NO_PAY, "Accountant": FINANCE, "SiteManager": PROJECTS,
            "Technician": PROJECTS, "Warehousekeeper": WAREHOUSE}


def scope_of(user: Dict[str, Any]) -> str:
    return SCOPE_OF.get(user.get("role"), OWN)


def _not_pay() -> Dict[str, Any]:
    return {"$nor": [{"source_flow": _PAY_FLOW}, {"action": {"$regex": _PAY}}]}


def project_clause(ids: List[str]) -> Dict[str, Any]:
    """An event of a project: its scope, the project itself, or a diff that names it."""
    return {"$or": [{"scope_id": {"$in": ids}},
                    {"entity_type": "project", "entity_id": {"$in": ids}},
                    {"structured_diff.project_id": {"$in": ids}},
                    {"structured_diff.after.project_id": {"$in": ids}}]}


async def visibility(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The caller's filter; ``None`` = no restriction (Owner)."""
    scope, own = scope_of(user), {"actor_id": user["id"]}
    if scope == FULL:
        return None
    if scope == NO_PAY:
        return {"$or": [_not_pay(), own]}
    if scope == FINANCE:
        return {"$or": [{"action": {"$regex": _FINANCE}}, {"source_flow": _PAY_FLOW}, own]}
    if scope == PROJECTS:
        from app.deps.auth import get_user_project_ids
        ids = await get_user_project_ids(user["id"], user)
        if not ids:
            return own
        return {"$or": [{"$and": [project_clause(ids), _not_pay(),
                                  {"action": {"$not": re.compile(_NOT_FIELD)}}]}, own]}
    if scope == WAREHOUSE:
        return {"$or": [{"action": {"$regex": _WAREHOUSE}}, own]}
    return own


# ═══════════════════════════════════════════════════════ the read
_PROJECTION = {"_id": 0, "integrity_hash": 0, "previous_hash": 0, "idempotency_key": 0,
               "retention_anchor": 0}


def _day(value: Optional[str], field: str) -> Optional[str]:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise refuse(422, "DATE_INVALID", "Датата е ГГГГ-ММ-ДД", field=field)


async def _record_search(tenant: TenantData, user: Dict[str, Any], filters: Dict[str, Any]) -> None:
    from app.audit.envelope import ACTOR_HUMAN, RETENTION_R3_SECURITY_ACCESS, build_event
    from app.audit.store import record_event
    await record_event(tenant._db, build_event(                      # noqa: SLF001
        tenant_id=tenant.org_id, actor_type=ACTOR_HUMAN, actor_id=user["id"],
        action="audit.search", source_flow=SOURCE_FLOW,
        retention_class=RETENTION_R3_SECURITY_ACCESS, entity_type="audit_log",
        scope_type="company", scope_id=tenant.org_id, source_channel="api",
        effective_role_assignments=[user.get("role") or ""],
        tool_or_endpoint="GET /audit/events",
        structured_diff={"filters": mask_personal({k: v for k, v in filters.items() if v})}))


async def events(tenant: TenantData, user: Dict[str, Any], *, money: bool,
                 entity_type: Optional[str] = None, entity_id: Optional[str] = None,
                 project_id: Optional[str] = None, actor_id: Optional[str] = None,
                 action: Optional[str] = None, flow: Optional[str] = None,
                 result: Optional[str] = None, date_from: Optional[str] = None,
                 date_to: Optional[str] = None, before: Optional[int] = None,
                 limit: int = 50) -> Dict[str, Any]:
    """One page, newest first. ``before`` = the ``next_before`` of the previous page."""
    from app.permissions.finance_read import strip_money
    limit = max(1, min(int(limit), MAX_PAGE))
    date_from, date_to = _day(date_from, "date_from"), _day(date_to, "date_to")
    clauses: List[Dict[str, Any]] = []
    for field, value in (("entity_type", entity_type), ("entity_id", entity_id),
                         ("actor_id", actor_id), ("source_flow", flow), ("result", result)):
        if value:
            clauses.append({field: value})
    if action:
        clauses.append({"action": {"$regex": "^" + re.escape(action)}})
    if project_id:
        from app.deps.auth import can_read_project
        if not await can_read_project(user, project_id):
            raise refuse(404, "PROJECT_NOT_FOUND", "Обектът не е намерен")
        clauses.append(project_clause([project_id]))
    if date_from:
        clauses.append({"occurred_at": {"$gte": date_from}})
    if date_to:
        clauses.append({"occurred_at": {"$lte": date_to + "T23:59:59.999999+99:99"}})
    allowed = await visibility(user)
    if allowed is not None:
        clauses.append(allowed)
    if before:
        clauses.append({"sequence": {"$lt": int(before)}})
    if allowed is None and not (entity_id or project_id) and not before:
        await _record_search(tenant, user, {
            "entity_type": entity_type, "actor_id": actor_id, "action": action, "flow": flow,
            "result": result, "date_from": date_from, "date_to": date_to})
    rows = await tenant._db["audit_events"].find(                    # noqa: SLF001 — tenant_id-keyed
        {"tenant_id": tenant.org_id, "$and": clauses or [{}]},
        _PROJECTION).sort("sequence", -1).limit(limit + 1).to_list(limit + 1)
    more, rows = len(rows) > limit, rows[:limit]

    users = await tenant.users.get_many({r.get("actor_id") for r in rows},
                                        {"_id": 0, "id": 1, "first_name": 1, "last_name": 1})
    pids = {_project_of(r) for r in rows} - {None}
    projects = await tenant.projects.get_many(pids, {"_id": 0, "id": 1, "name": 1})
    items = []
    for r in rows:
        u, pid = users.get(r.get("actor_id")) or {}, _project_of(r)
        diff, reason = mask_personal(r.get("structured_diff")), mask_personal(r.get("reason"))
        if not money:
            diff = _no_amount_text(strip_money(diff)) if diff else diff
            reason = _no_amount_text(reason)
        items.append({
            "event_id": r.get("event_id"), "sequence": r.get("sequence"),
            "occurred_at": r.get("occurred_at"), "action": r.get("action"),
            "result": r.get("result"), "error_code": r.get("error_code"),
            "source_flow": r.get("source_flow"), "source_channel": r.get("source_channel"),
            "actor_type": r.get("actor_type"), "actor_id": r.get("actor_id"),
            "actor_name": " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or None,
            "model_and_version": r.get("model_and_version"),
            "confirmed_by": r.get("confirmed_by"),
            "entity_type": r.get("entity_type"), "entity_id": mask_personal(r.get("entity_id")),
            "project_id": pid, "project_name": (projects.get(pid) or {}).get("name"),
            "reason": reason, "diff": diff, "file_ids": r.get("related_file_ids") or [],
            "correlation_id": r.get("correlation_id")})
    return {"items": items, "next_before": rows[-1]["sequence"] if more else None,
            "scope": scope_of(user), "money": bool(money)}


def _project_of(event: Dict[str, Any]) -> Optional[str]:
    if event.get("scope_type") == "project":
        return event.get("scope_id")
    if event.get("entity_type") == "project":
        return event.get("entity_id")
    diff = event.get("structured_diff") or {}
    after = diff.get("after")
    pid = diff.get("project_id") or (after.get("project_id") if isinstance(after, dict) else None)
    return pid if isinstance(pid, str) else None


def _no_amount_text(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _no_amount_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_no_amount_text(v) for v in value]
    return _AMOUNT.sub(MASK, value) if isinstance(value, str) else value
