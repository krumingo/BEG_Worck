"""
RC90 WP-16 — the vocabulary and the built-in rules of the alarms (FLOW-026).

* five levels (Информация, Внимание, Проблем, Критично, Блокиращо). The three old codes keep
  their meaning, so an old event is read without a migration;
* the built-in rules live in the code with a deterministic id per company. A row in
  ``alarm_rules`` appears only when somebody changes one — reading never writes;
* who gets an alarm: the roles of the rule. Owner, Admin and Accountant answer for the whole
  company; every other role only for the objects they are on.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

LEVELS = ("info", "warning", "problem", "critical", "blocking")
RANK = {code: i for i, code in enumerate(LEVELS)}

ACTIVE, ACKNOWLEDGED, RESOLVED, IGNORED = "active", "acknowledged", "resolved", "ignored"
OPEN_STATUSES = (ACTIVE, ACKNOWLEDGED)
STATUSES = (ACTIVE, ACKNOWLEDGED, RESOLVED, IGNORED)

OLD_TYPES = ("budget", "attendance", "procurement", "pricing", "deadline", "overhead", "overtime", "custom")
REPORT_PENDING, DELIVERY, OIL = "report_pending", "delivery_unaccepted", "oil"
TOOL_OVERDUE, OVER_8, FIELD_PROBLEM = "tool_overdue", "over_8", "field_problem"
CASH = "cash_negative"
BUILTIN_TYPES = (DELIVERY, REPORT_PENDING, OVER_8, TOOL_OVERDUE, OIL, CASH, FIELD_PROBLEM)
VALID_TYPES = OLD_TYPES + BUILTIN_TYPES

#: the whole company; everybody else sees and gets only what is on their own objects
COMPANY_ROLES = ("Owner", "Admin", "Accountant")
FINANCE_ROLES = ("Owner", "Admin", "Accountant")
#: opens the office screens (App.js AdminRoute); the others get an address in the portal
OFFICE_SCREEN_ROLES = ("Owner", "Admin", "SiteManager", "Accountant")
NOTIFY_ROLES = ("Owner", "Admin", "Accountant", "SiteManager", "Technician", "Warehousekeeper",
                "Driver", "Worker")
MANAGERS = ["Owner", "Admin", "SiteManager"]

#: who may be named in a rule as the answerable one; SiteManager = the manager of the object,
#: and the Owner when the object has none (FLOW-026 „отговорник“)
ASSIGN_ROLES = ("SiteManager", "Owner", "Admin")
#: the term by level, in hours, when the rule has no term of its own (FLOW-026 „срок“)
DUE_HOURS = {"info": 168, "warning": 72, "problem": 24, "critical": 8, "blocking": 4}
MAX_DUE_HOURS = 24 * 90

DEFAULTS: Dict[str, Dict[str, Any]] = {
    DELIVERY: {"name": "Доставка неприета", "severity": "problem", "notify_roles": MANAGERS,
               "condition": {"metric": "hours_since_unload", "operator": ">", "threshold": 24}},
    REPORT_PENDING: {"name": "Отчет чака проверка", "severity": "warning", "notify_roles": MANAGERS,
                     "condition": {"metric": "hours_waiting", "operator": ">", "threshold": 24}},
    OVER_8: {"name": "Над 8 часа на ден", "severity": "warning", "notify_roles": ["Owner", "Admin"],
             "condition": {"metric": "day_hours", "operator": ">", "threshold": 8}},
    TOOL_OVERDUE: {"name": "Просрочено връщане на инструмент", "severity": "warning",
                   "assign_to": "Owner", "notify_roles": ["Owner", "Admin"],
                   "condition": {"metric": "days_overdue", "operator": ">", "threshold": 0}},
    # Р193(3): „под 1000 км — предупреждение и известие до Крум“
    OIL: {"name": "Смяна на масло", "severity": "warning", "assign_to": "Owner", "notify_roles": ["Owner", "Admin"],
          "condition": {"metric": "km_to_oil", "operator": "<", "threshold": 1000}},
    # Р206: the payment is recorded, the alarm stays until the cash is zero or more. No pause:
    # „решена“ by hand on a cash that is still below zero comes back at the next check
    CASH: {"name": "Каса на минус", "severity": "problem", "assign_to": "Owner", "cooldown_hours": 0,
           "notify_roles": ["Owner", "Admin", "Accountant"], "condition": {}},
    FIELD_PROBLEM: {"name": "Проблем от обекта", "severity": "problem", "notify_roles": MANAGERS,
                    "condition": {}},
}

#: (lowest, highest) threshold of a built-in rule; ``None`` = the rule has no threshold.
#: Oil: ``vehicles.oil_due`` answers only below 1000 km, a higher number would silently do nothing.
LIMITS: Dict[str, Optional[tuple]] = {
    DELIVERY: (0, 24 * 60), REPORT_PENDING: (0, 24 * 60), OVER_8: (8, 24),
    TOOL_OVERDUE: (0, 365), OIL: (0, 1000), CASH: None, FIELD_PROBLEM: None}


def level(value: Any) -> str:
    return value if value in RANK else "info"


def rank(value: Any) -> int:
    return RANK[level(value)]


def assign_to(rule: Dict[str, Any]) -> str:
    """The role that answers for the alarms of a rule. A rule stored before fix-16 has none."""
    from app.permissions.finance_read import MONEY_ALARM_TYPES
    role = rule.get("assign_to") or DEFAULTS.get(rule.get("type"), {}).get("assign_to") or "SiteManager"
    if role not in ASSIGN_ROLES or (role == "SiteManager" and rule.get("type") in MONEY_ALARM_TYPES):
        return "Owner"                     # money: a finance role only (Р20)
    return role


def due_hours(rule: Dict[str, Any], severity: Any) -> int:
    own = rule.get("due_hours")
    if isinstance(own, int) and not isinstance(own, bool) and own > 0:
        return own
    return DUE_HOURS[level(severity)]


def full(rule: Dict[str, Any]) -> Dict[str, Any]:
    """A rule as the screen shows it: the two settings are always there (``due_hours`` None = by level)."""
    return {**rule, "assign_to": assign_to(rule), "due_hours": rule.get("due_hours") or None}


def default_rule_id(org_id: str, rtype: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "rc90-wp16:rule:%s:%s" % (org_id, rtype)))


def default_rule(org_id: str, rtype: str) -> Dict[str, Any]:
    d = DEFAULTS[rtype]
    return {"id": default_rule_id(org_id, rtype), "org_id": org_id, "type": rtype, "name": d["name"],
            "condition": dict(d["condition"]), "severity": d["severity"], "is_active": True,
            "notify_roles": list(d["notify_roles"]), "cooldown_hours": d.get("cooldown_hours", 24),
            "auto_resolve": True, "assign_to": d.get("assign_to", "SiteManager"), "due_hours": None,
            "is_default": True, "created_at": None, "updated_at": None}


def default_by_id(org_id: str, rule_id: str) -> Optional[Dict[str, Any]]:
    return next((default_rule(org_id, t) for t in BUILTIN_TYPES
                 if default_rule_id(org_id, t) == rule_id), None)


async def list_rules(tenant, org_id: str) -> List[Dict[str, Any]]:
    """The stored rules, then the built-in ones nobody has changed. Writes nothing."""
    rows = await tenant.alarm_rules.find({"org_id": org_id}, {"_id": 0}).to_list(None)
    have = {r["id"] for r in rows}
    return rows + [default_rule(org_id, t) for t in BUILTIN_TYPES
                   if default_rule_id(org_id, t) not in have]


async def rule_of_type(tenant, org_id: str, rtype: str) -> Dict[str, Any]:
    """The built-in rule as it is now (changed or not)."""
    rid = default_rule_id(org_id, rtype)
    return await tenant.alarm_rules.find_one({"id": rid}, {"_id": 0}) or default_rule(org_id, rtype)
