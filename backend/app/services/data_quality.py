"""
RC90 WP-15 — FLOW-033 Data Quality Center on top of ``dq_issues``.

What is computed and what is stored
-----------------------------------
* A problem is COMPUTED from the records it is about, at read time (a read writes
  nothing). Its id is deterministic, so the same problem is always the same row.
* ``dq_issues`` stores only what PEOPLE decided about it: who is responsible, the due
  date, „Игнорирано с причина“, „Решено“. The document is created by the first action.
* ``INVOICE_WITHOUT_ALLOCATION`` rows are opened and resolved by their own source
  (``services/invoice_allocation.py``) through ``status`` open / resolved. This module
  never moves that ``status`` while the source still says open: the workflow lives in
  the separate field ``dq_status`` (FLOW-033 §4 statuses).
* A decision belongs to ONE appearance of the problem (``dq_episode`` = the
  ``opened_at`` it was taken on). A problem that comes back is new again.

„Решено“ is not an opinion: while the source record still has the problem it is refused
(409 ``DQ_SOURCE_STILL_OPEN``) — the correction is made in the source module (FLOW-033
§2). „Игнорирай“ needs a reason (400 ``REASON_REQUIRED``), is temporary (``until``) or
final, changes no source record and lifts no block (FLOW-033 §8).

Rules of this package: ``DOWNTIME_UNCLASSIFIED`` (FLOW-019 p.4), ``SITE_ACCEPT_NO_DOC``
(Р128/Р130), ``DUPLICATE_COUNTERPARTY_EIK`` (FLOW-032/033), and the existing
``INVOICE_WITHOUT_ALLOCATION`` (R46). An issue never carries an amount.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.services.project_lifecycle import audit, keyed_transaction, now_iso, refuse, require_reason
from app.tenancy.data_access import TenantData

COLLECTION = "dq_issues"
SOURCE_FLOW = "FLOW-033"

#: The whole center, assign, ignore, reopen: Owner and Admin. Anyone else reads and resolves
#: only their own problems (:func:`is_mine`); with none → 403.
OFFICE_ROLES = ("Owner", "Admin")

SEVERITY_WARNING, SEVERITY_PROBLEM, SEVERITY_CRITICAL = "warning", "problem", "critical"
#: FLOW-033 §4 „Срокове“.
DEADLINE_DAYS = {SEVERITY_WARNING: 7, SEVERITY_PROBLEM: 3, SEVERITY_CRITICAL: 1}

ST_NEW, ST_WORK, ST_INFO, ST_DECISION = "new", "in_progress", "waiting_info", "waiting_decision"
ST_RESOLVED, ST_IGNORED = "resolved", "ignored"
#: What „Възложи“ may set; resolved / ignored have their own actions.
ASSIGN_STATUSES = (ST_WORK, ST_INFO, ST_DECISION)
STATUSES = (ST_NEW, *ASSIGN_STATUSES, ST_RESOLVED, ST_IGNORED)

DOWNTIME = "DOWNTIME_UNCLASSIFIED"
SITE_NO_DOC = "SITE_ACCEPT_NO_DOC"
INVOICE_NO_ALLOCATION = "INVOICE_WITHOUT_ALLOCATION"
DUPLICATE_EIK = "DUPLICATE_COUNTERPARTY_EIK"

#: group = the FLOW-033 §2 filter; link = where the correction is made.
RULES: Dict[str, Dict[str, Any]] = {
    DOWNTIME: {"group": "people", "severity": SEVERITY_PROBLEM, "module": "labor",
               "title": "Престой без причина и отговорна страна",
               "blocks": "Часовете не се прехвърлят мълчаливо към режийни (FLOW-019)",
               "suggestion": "Отбележете престоя с причина и отговорна страна в „Количества труд“",
               "link": "/labor-quantities"},
    SITE_NO_DOC: {"group": "materials", "severity": SEVERITY_PROBLEM, "module": "deliveries",
                  "title": "Приемане на обекта без документ",
                  "blocks": "Материалът няма цена в обекта, докато няма документ (Р128)",
                  "suggestion": "Закачете ред от фактура, изписване от склада или "
                                "„материал на възложителя“",
                  "link": "/material-matching"},
    INVOICE_NO_ALLOCATION: {"group": "finance", "severity": SEVERITY_PROBLEM, "module": "finance",
                            "title": "Фактура без обект или разпределение",
                            "blocks": "Редът не влиза окончателно в резултата или склада",
                            "suggestion": "Разпределете редовете на фактурата", "link": None},
    DUPLICATE_EIK: {"group": "master_data", "severity": SEVERITY_WARNING, "module": "counterparties",
                    "title": "Един ЕИК при няколко контрагента",
                    "blocks": None,
                    "suggestion": "Прегледайте и слейте дубликатите",
                    "link": "/data/counterparties?duplicates=1"},
}

_DOWNTIME_NAME = re.compile(r"престо[йя]|downtime", re.IGNORECASE)


def is_office(user: Dict[str, Any]) -> bool:
    return user.get("role") in OFFICE_ROLES


def _is_responsible_role(user: Dict[str, Any]) -> bool:
    """A role that a rule names as responsible for its problems (the accountant, for every
    invoice without allocation) has its page also on a day without problems."""
    from app.services.invoice_allocation import DQ_OWNER_ROLE
    return str(user.get("role") or "").casefold() == DQ_OWNER_ROLE


def is_mine(issue: Dict[str, Any], user: Dict[str, Any]) -> bool:
    """Assigned to this person, or — until a person is named — to their role: the source of
    the problem may name a responsible role (``owner_role``, e.g. „accountant“ for an invoice
    without allocation)."""
    if issue.get("assigned_to"):
        return issue["assigned_to"] == user["id"]
    role = str(issue.get("owner_role") or "").casefold()
    return bool(role) and role == str(user.get("role") or "").casefold()


def _aware(value: Any) -> Optional[datetime]:
    """An ISO moment (or a date) as an aware UTC datetime; ``None`` when unreadable."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _issue(issue_id: str, rule: str, *, entity_type: str, entity_id: str, opened_at: Any,
           description: str, project_id: Optional[str] = None, days: Optional[int] = None,
           **extra) -> Dict[str, Any]:
    r = RULES[rule]
    return {"id": issue_id, "type": rule, "title": r["title"], "group": r["group"],
            "severity": r["severity"], "module": r["module"], "entity_type": entity_type,
            "entity_id": entity_id, "project_id": project_id, "opened_at": opened_at,
            "deadline_days": days or DEADLINE_DAYS[r["severity"]], "description": description,
            "blocks": r["blocks"], "suggestion": r["suggestion"], "link": r["link"], **extra}


# ═══════════════════════════════════════════════════════ rules (reads only)
async def _downtime(tenant: TenantData) -> List[Dict[str, Any]]:
    """An APPROVED labor line named „престой“ that nobody classified, or whose
    classification names no responsible party. A line not yet approved is still in the
    approval queue — it is not a second task."""
    from app.services.labor_cost_reader import COST_DOWNTIME
    from app.services.labor_downtime_service import ACTIVE, fingerprint_of
    from app.services.labor_quantity_service import line_status
    rows = await tenant.employee_daily_reports.find(
        {"worker_id": {"$exists": True},
         "$or": [{"smr_type": {"$regex": _DOWNTIME_NAME.pattern, "$options": "i"}},
                 {"side_activity_type": {"$regex": _DOWNTIME_NAME.pattern, "$options": "i"}}]},
        {"_id": 0}).to_list(None)
    rows = [r for r in rows if r.get("id") and line_status(r) == "APPROVED"]
    if not rows:
        return []
    active = {c["line_id"]: c for c in await tenant.labor_line_classifications.find(
        {"line_id": {"$in": [r["id"] for r in rows]}, "status": ACTIVE,
         "cost_type": COST_DOWNTIME}, {"_id": 0}).to_list(None)}
    out = []
    for r in rows:
        cls = active.get(r["id"])
        if cls is not None and cls.get("fingerprint") != fingerprint_of(r):
            cls = None                         # stale: the line changed after it (fail closed)
        if cls is not None and cls.get("responsible_party"):
            continue
        why = "without_party" if cls is not None else "unclassified"
        out.append(_issue(
            "dq-downtime-" + r["id"], DOWNTIME, entity_type="labor_line", entity_id=r["id"],
            project_id=r.get("project_id"),
            opened_at=r.get("approved_at") or r.get("updated_at") or r.get("date"),
            description="%s · %s ч. · %s" % (r.get("date") or "", r.get("hours") or 0,
                                             "няма отговорна страна" if cls else "не е класифициран"),
            why=why, worker_id=r.get("worker_id"), date=r.get("date"), hours=r.get("hours")))
    return out


async def _site_without_document(tenant: TenantData) -> List[Dict[str, Any]]:
    """Р128/Р130: the SAME open signals the office inbox shows — one source, no copy.
    Quantity only; the candidate invoice lines (prices) are not passed on."""
    from app.services.site_receipt_match import office_inbox
    inbox = await office_inbox(tenant, tenant.org_id)
    return [_issue(
        "dq-site-doc-" + e["movement_id"], SITE_NO_DOC, entity_type="site_receipt",
        entity_id=e["movement_id"], project_id=e.get("project_id"),
        opened_at=e.get("recorded_at"),
        description="%s — %s %s" % (e.get("material_name") or e.get("item_id") or "",
                                    e.get("qty"), e.get("unit") or ""),
        why=e.get("status_label")) for e in inbox["receipts"]]


async def _invoices(tenant: TenantData) -> List[Dict[str, Any]]:
    from app.services.invoice_allocation import DEFAULT_DEADLINE_DAYS
    rows = await tenant.dq_issues.find(
        {"type": INVOICE_NO_ALLOCATION, "status": "open"}, {"_id": 0}).to_list(None)
    return [_issue(
        r["id"], INVOICE_NO_ALLOCATION, entity_type="invoice", entity_id=r.get("entity_id"),
        opened_at=r.get("opened_at"), days=r.get("deadline_days") or DEFAULT_DEADLINE_DAYS,
        description="Фактура %s — %d ред(а) без разпределение" % (
            r.get("invoice_no") or "", len(r.get("pending_lines") or [])),
        owner_role=r.get("owner_role"),
        link="/finance/invoices/%s/lines" % r.get("entity_id"))
        for r in rows]


async def _duplicate_eik(tenant: TenantData) -> List[Dict[str, Any]]:
    from app.master_data.counterparty_merge import duplicate_groups
    out = []
    for g in (await duplicate_groups(tenant))["same_eik"]:
        members = g["members"]
        out.append(_issue(
            "dq-cp-eik-" + g["key"], DUPLICATE_EIK, entity_type="counterparty_eik",
            entity_id=g["key"], opened_at=max(str(m.get("created_at") or "") for m in members) or None,
            description="ЕИК %s: %s" % (g["key"], " / ".join(m.get("name") or "—" for m in members)),
            member_ids=[m["id"] for m in members]))
    return out


COLLECTORS = (_downtime, _site_without_document, _invoices, _duplicate_eik)


async def live_issues(tenant: TenantData) -> Dict[str, Dict[str, Any]]:
    """``{id: issue}`` — every problem the records have now. Writes nothing."""
    out: Dict[str, Dict[str, Any]] = {}
    for collect in COLLECTORS:
        for issue in await collect(tenant):
            out[issue["id"]] = issue
    return out


# ═══════════════════════════════════════════════════════ the view
def _same_episode(stored: Dict[str, Any], opened_at: Any) -> bool:
    return bool(stored.get("dq_status")) and stored.get("dq_episode") == opened_at


def _ignored_now(stored: Dict[str, Any], now: datetime) -> bool:
    ign = stored.get("ignored") or {}
    if stored.get("dq_status") != ST_IGNORED:
        return False
    if not ign.get("until"):
        return True
    until = _aware(ign["until"])
    # „до дата“ includes that day
    return until is not None and now < until + timedelta(days=1)


def overlay(issue: Dict[str, Any], stored: Optional[Dict[str, Any]],
            now: Optional[datetime] = None) -> Dict[str, Any]:
    """The live problem with what people decided about it."""
    now = now or datetime.now(timezone.utc)
    out = dict(issue, status=ST_NEW, assigned_to=None, due_at=None, ignored=None,
               note=None, ignore_expired=False)
    if stored and _same_episode(stored, issue["opened_at"]):
        out.update(assigned_to=stored.get("assigned_to"), due_at=stored.get("due_at"),
                   note=stored.get("dq_note"), assigned_at=stored.get("assigned_at"))
        st = stored["dq_status"]
        if st == ST_IGNORED:
            if _ignored_now(stored, now):
                out.update(status=ST_IGNORED, ignored=stored.get("ignored"))
            else:                                   # the temporary ignore ran out
                out.update(status=ST_WORK if out["assigned_to"] else ST_NEW, ignore_expired=True)
        elif st != ST_RESOLVED:                     # the source has it again → not resolved
            out["status"] = st
    opened = _aware(issue["opened_at"])
    due = _aware(out["due_at"])
    if due is None and opened is not None:
        due = opened + timedelta(days=issue["deadline_days"])
        out["due_at"] = due.date().isoformat()
    out["overdue"] = bool(due and out["status"] != ST_IGNORED
                          and now.date() > due.date())
    return out


def _closed_view(stored: Dict[str, Any]) -> Dict[str, Any]:
    """A stored problem its source no longer has — history, shown on demand."""
    r = RULES.get(stored.get("type")) or {}
    return {"id": stored["id"], "type": stored.get("type"), "title": stored.get("title") or r.get("title"),
            "group": r.get("group"), "severity": r.get("severity"), "module": r.get("module"),
            "entity_type": stored.get("entity_type"), "entity_id": stored.get("entity_id"),
            "project_id": stored.get("project_id"), "opened_at": stored.get("opened_at"),
            "owner_role": stored.get("owner_role"),
            "description": stored.get("description") or stored.get("title"), "status": ST_RESOLVED,
            "assigned_to": stored.get("assigned_to"), "due_at": stored.get("due_at"),
            "note": stored.get("dq_note"), "ignored": stored.get("ignored"),
            "resolved_at": stored.get("resolved_at"), "resolved_by": stored.get("resolved_by"),
            "source_fixed": True, "overdue": False,
            # nobody pressed „Решено“ yet, but the record no longer has the problem
            "confirmed": stored.get("status") == "resolved"}


async def _names(tenant: TenantData, issues: List[Dict[str, Any]]) -> None:
    projects = await tenant.projects.get_many(
        [i.get("project_id") for i in issues], {"_id": 0, "id": 1, "name": 1, "code": 1})
    ids = {i.get("assigned_to") for i in issues} | {i.get("worker_id") for i in issues}
    users = await tenant.users.get_many(ids, {"_id": 0, "id": 1, "first_name": 1, "last_name": 1})

    def name(uid):
        u = users.get(uid) or {}
        return " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or None
    for i in issues:
        p = projects.get(i.get("project_id")) or {}
        i["project_name"] = p.get("name") or None
        i["assigned_to_name"] = name(i.get("assigned_to")) if i.get("assigned_to") else None
        if i.get("worker_id"):
            i["worker_name"] = name(i["worker_id"])


async def listing(tenant: TenantData, user: Dict[str, Any], *,
                  include_closed: bool = False) -> Dict[str, Any]:
    """The Data Quality Center of the caller: Owner and Admin — everything; anyone else —
    only the problems that are theirs; a person who has none → 403."""
    live = await live_issues(tenant)
    stored = {d["id"]: d for d in await tenant.dq_issues.find({}, {"_id": 0}).to_list(None)}
    now = datetime.now(timezone.utc)
    items = [overlay(i, stored.get(iid), now) for iid, i in live.items()]
    if include_closed:
        items += [_closed_view(d) for iid, d in stored.items() if iid not in live]
    if not is_office(user):
        items = [i for i in items if is_mine(i, user)]
        if not (items or _is_responsible_role(user)
                or any(is_mine(d, user) for d in stored.values())):
            raise refuse(403, "DQ_NOT_ASSIGNED", "Нямате възложени проблеми с данни")
    await _names(tenant, items)
    rank = {SEVERITY_CRITICAL: 0, SEVERITY_PROBLEM: 1, SEVERITY_WARNING: 2}
    items.sort(key=lambda i: (i["status"] in (ST_RESOLVED, ST_IGNORED), not i["overdue"],
                              rank.get(i.get("severity"), 3), str(i.get("opened_at") or ""), i["id"]))
    open_ = [i for i in items if i["status"] not in (ST_RESOLVED, ST_IGNORED)]
    counts = {"open": len(open_), "critical": sum(i["severity"] == SEVERITY_CRITICAL for i in open_),
              "overdue": sum(i["overdue"] for i in open_),
              "unassigned": sum(not i["assigned_to"] for i in open_),
              "ignored": sum(i["status"] == ST_IGNORED for i in items),
              "by_type": {}}
    for i in open_:
        counts["by_type"][i["type"]] = counts["by_type"].get(i["type"], 0) + 1
    return {"issues": items, "counts": counts, "can_manage": is_office(user),
            "rules": {k: {"title": v["title"], "group": v["group"], "severity": v["severity"]}
                      for k, v in RULES.items()},
            "checked_at": now_iso()}


# ═══════════════════════════════════════════════════════ actions
def require_office(user: Dict[str, Any]) -> None:
    if not is_office(user):
        raise refuse(403, "DQ_OFFICE_ONLY", "Това действие е за Собственика и Администратора")


async def _load(tenant: TenantData, user: Dict[str, Any], issue_id: str):
    """(live issue or None, stored document or None); 404 when neither exists or when the
    caller is neither Owner / Admin nor the one it is assigned to."""
    live = (await live_issues(tenant)).get(issue_id)
    stored = await tenant.dq_issues.find_one({"id": issue_id}, {"_id": 0})
    if live is None and stored is None:
        raise refuse(404, "DQ_ISSUE_NOT_FOUND", "Проблемът не е намерен")
    if not is_office(user):
        if not is_mine(overlay(live, stored) if live else stored, user):
            raise refuse(404, "DQ_ISSUE_NOT_FOUND", "Проблемът не е намерен")
    return live, stored


async def _store(tenant: TenantData, live: Optional[Dict[str, Any]], stored: Optional[Dict[str, Any]],
                 change: Dict[str, Any], session) -> None:
    """Write one decision. A new document takes its identity from the live problem;
    an existing one keeps its ``status`` (the source of ``invoice_allocation`` owns it)."""
    issue_id = (live or stored)["id"]
    now = now_iso()
    fields = dict(change, updated_at=now)
    if live is not None:
        fields["dq_episode"] = live["opened_at"]
        if stored is None or stored.get("status") != "open":
            fields.update({k: live.get(k) for k in (
                "type", "title", "entity_type", "entity_id", "project_id", "description",
                "opened_at", "deadline_days", "severity", "group")}, status="open",
                resolved_at=None, resolved_by=None)
        if stored is not None and not _same_episode(stored, live["opened_at"]):
            # a new appearance: nothing of the old decision may leak into it
            for k in ("assigned_to", "assigned_at", "assigned_by", "due_at", "ignored", "dq_note"):
                fields.setdefault(k, None)
    kw = {} if session is None else {"session": session}
    if stored is None:
        await tenant.dq_issues.insert_one({"id": issue_id, "org_id": tenant.org_id,
                                           "created_at": now, **fields}, **kw)
    else:
        await tenant.dq_issues.update_one({"id": issue_id}, {"$set": fields}, **kw)


async def _act(tenant: TenantData, user: Dict[str, Any], issue_id: str, key: str, *, name: str,
               body: Dict[str, Any], decide) -> Dict[str, Any]:
    """One decision under its Idempotency-Key, with its AuditEvent in the same
    transaction (``project_lifecycle.keyed_transaction``)."""
    async def work(session):
        live, stored = await _load(tenant, user, issue_id)
        change, reason, extra = await decide(live, stored)
        before = overlay(live, stored)["status"] if live else ST_RESOLVED
        await _store(tenant, live, stored, change, session)
        await audit(session, user, action="dq.issue." + name, entity_type="dq_issue",
                    entity_id=issue_id, reason=reason, key=key, source_flow=SOURCE_FLOW,
                    diff={"type": (live or stored).get("type"),
                          "source": {"entity_type": (live or stored).get("entity_type"),
                                     "entity_id": (live or stored).get("entity_id")},
                          "status": {"before": before, "after": change["dq_status"]}, **extra})
        if name == "assigned" and extra.get("assigned_to"):
            from app.services.site_receipt_match import notify
            await notify(tenant, [extra["assigned_to"]], ntype="dq_issue_assigned",
                         subject="%s:%s" % (issue_id, key[:60]), title="Възложен проблем с данни",
                         message=(live or stored).get("title") or "",
                         data={"issue_id": issue_id, "link": "/data-quality"}, session=session)
        return {"id": issue_id, "status": change["dq_status"]}
    return await keyed_transaction(user, key, "dq.issue.%s.execute" % name,
                                   {"id": issue_id, **body}, work)


def _need_live(live):
    if live is None:
        raise refuse(409, "DQ_ALREADY_FIXED", "Проблемът вече го няма в изходния запис")


async def assign(tenant, user, issue_id: str, key: str, *, assigned_to: str,
                 due_at: Optional[str], status: Optional[str], note: Optional[str]) -> Dict[str, Any]:
    require_office(user)
    status = status or ST_WORK
    if status not in ASSIGN_STATUSES:
        raise refuse(422, "DQ_STATUS_INVALID", "Невалиден статус")
    if due_at and (_aware(due_at) is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_at)):
        raise refuse(422, "DUE_AT_INVALID", "Срокът е дата ГГГГ-ММ-ДД")
    if note:
        note = require_reason(note)                 # the same length / character rule
    who = await tenant.users.get(assigned_to, {"_id": 0, "id": 1, "is_active": 1})
    if not who or who.get("is_active") is False:
        raise refuse(422, "ASSIGNEE_INVALID", "Човекът не е активен потребител на фирмата")

    async def decide(live, _stored):
        _need_live(live)
        return ({"dq_status": status, "assigned_to": assigned_to, "assigned_by": user["id"],
                 "assigned_at": now_iso(), "due_at": due_at, "dq_note": note, "ignored": None},
                note, {"assigned_to": assigned_to, "due_at": due_at})
    return await _act(tenant, user, issue_id, key, name="assigned", decide=decide,
                      body={"assigned_to": assigned_to, "due_at": due_at, "status": status,
                            "note": note})


async def ignore(tenant, user, issue_id: str, key: str, *, reason: Any,
                 until: Optional[str]) -> Dict[str, Any]:
    require_office(user)
    reason = require_reason(reason)
    if until:
        d = _aware(until)
        if d is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", until):
            raise refuse(422, "UNTIL_INVALID", "„До дата“ е ГГГГ-ММ-ДД")
        if d.date() < datetime.now(timezone.utc).date():
            raise refuse(422, "UNTIL_INVALID", "„До дата“ е минала")

    async def decide(live, _stored):
        _need_live(live)
        ign = {"by": user["id"], "at": now_iso(), "reason": reason, "until": until,
               "permanent": not until}
        return {"dq_status": ST_IGNORED, "ignored": ign}, reason, {"until": until}
    return await _act(tenant, user, issue_id, key, name="ignored", decide=decide,
                      body={"reason": reason, "until": until})


async def resolve(tenant, user, issue_id: str, key: str, *, note: Optional[str]) -> Dict[str, Any]:
    if note:
        note = require_reason(note)

    async def decide(live, stored):
        if live is None and stored.get("dq_status") == ST_RESOLVED:
            raise refuse(409, "DQ_ALREADY_RESOLVED", "Проблемът вече е отбелязан като решен")
        if live is not None:
            raise refuse(409, "DQ_SOURCE_STILL_OPEN",
                         "Проблемът още е в изходния запис — поправете го там",
                         link=live.get("link"), suggestion=live.get("suggestion"))
        now = now_iso()
        return ({"dq_status": ST_RESOLVED, "status": "resolved", "resolved_at": now,
                 "resolved_by": user["id"], "dq_note": note}, note, {})
    return await _act(tenant, user, issue_id, key, name="resolved", decide=decide,
                      body={"note": note})


async def reopen(tenant, user, issue_id: str, key: str, *, reason: Any) -> Dict[str, Any]:
    """Undo an „Игнорирано“ (the ignore stays in the audit history)."""
    require_office(user)
    reason = require_reason(reason)

    async def decide(live, stored):
        _need_live(live)
        if not stored or stored.get("dq_status") != ST_IGNORED or not _same_episode(
                stored, live["opened_at"]):
            raise refuse(409, "DQ_NOT_IGNORED", "Проблемът не е игнориран")
        return ({"dq_status": ST_WORK if stored.get("assigned_to") else ST_NEW, "ignored": None},
                reason, {})
    return await _act(tenant, user, issue_id, key, name="reopened", decide=decide,
                      body={"reason": reason})
