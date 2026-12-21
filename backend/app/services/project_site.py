"""
RC90 WP-12 — the site of a project (Р184, FLOW-001 P-03).

Р184 (Крум, 13.12.2026): the technician and the manager see on the project screen the owner,
the phone with a "Обади се" button, the address, a description of how to reach the site and a
"Навигация до обекта" button (a map by coordinates). The worker sees the address, the
description and "Навигация" but WITHOUT the owner and the phone ("Да, без телефон").

New fields on ``projects`` (no new collection):

* ``site_location``      ``{"lat": float, "lng": float}`` — WGS84 coordinates;
* ``site_access_notes``  free text: how to reach the site / where to park / the key;
* ``site_contact_name``  the person on site (may differ from the paying client);
* ``site_contact_phone`` their phone.

Who sees the contact: deny by default — only the roles in ``SITE_CONTACT_ROLES``. A worker
(``Worker``, the role WP-01 adds), a driver, a viewer, a warehousekeeper and any unknown role
get the card without the contact (``contact_hidden: true``) and the project without the
contact fields.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import HTTPException

SITE_FIELDS = ("site_location", "site_access_notes", "site_contact_name", "site_contact_phone")
#: Р184: the roles that see the owner / the phone (technician and manager; the office).
SITE_CONTACT_ROLES = frozenset({"Owner", "Admin", "SiteManager", "Technician", "Accountant"})
#: The project keys that carry the contact — removed for everyone else. BOT4-11: the invoice
#: details of the project repeat the owner's name / phone / address.
CONTACT_KEYS = ("site_contact_name", "site_contact_phone", "contacts", "invoice_details")
#: BOT5-19: whatever a later change writes into the project about its owner / client
#: (``owner_phone``, ``client_name`` …) is hidden by its prefix, not only the known keys.
CONTACT_PREFIXES = ("owner_", "client_", "contact_", "site_contact_")
MAX_NOTES = 2000
MAX_NAME = 200
_PHONE = re.compile(r"^[0-9+()\-./ ]{3,40}$")


def _err(code: str, message: str, field: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"error_code": code, "message": message,
                                                  "field": field})


def sees_site_contact(user: Dict[str, Any]) -> bool:
    return (user or {}).get("role") in SITE_CONTACT_ROLES


def validate_site_fields(update: Dict[str, Any]) -> Dict[str, Any]:
    """Normalise the Р184 fields of a create / update body in place (422 on a bad value).
    ``None`` = not sent (the caller drops it); an empty string / ``{}`` clears the field."""
    if "site_location" in update and update["site_location"] is not None:
        loc = update["site_location"]
        if loc in ({}, ""):
            update["site_location"] = None
        else:
            if not isinstance(loc, dict):
                raise _err("SITE_LOCATION_INVALID", "Координатите са {lat, lng}", "site_location")
            try:
                lat, lng = loc.get("lat"), loc.get("lng")
                if isinstance(lat, bool) or isinstance(lng, bool):
                    raise TypeError
                lat, lng = float(lat), float(lng)
            except (TypeError, ValueError):
                raise _err("SITE_LOCATION_INVALID", "Координатите трябва да са числа",
                           "site_location")
            if not (math.isfinite(lat) and math.isfinite(lng)
                    and -90 <= lat <= 90 and -180 <= lng <= 180):
                raise _err("SITE_LOCATION_INVALID",
                           "Ширина между −90 и 90, дължина между −180 и 180", "site_location")
            update["site_location"] = {"lat": round(lat, 7), "lng": round(lng, 7)}
    for field, limit in (("site_access_notes", MAX_NOTES), ("site_contact_name", MAX_NAME)):
        if field in update and update[field] is not None:
            if not isinstance(update[field], str):
                raise _err("SITE_FIELD_INVALID", "Полето трябва да е текст", field)
            update[field] = update[field].strip()
            if len(update[field]) > limit:
                raise _err("SITE_FIELD_TOO_LONG", "Най-много %d знака" % limit, field)
    if "site_contact_phone" in update and update["site_contact_phone"] is not None:
        phone = update["site_contact_phone"]
        if not isinstance(phone, str):
            raise _err("SITE_PHONE_INVALID", "Телефонът трябва да е текст", "site_contact_phone")
        phone = phone.strip()
        if phone and not _PHONE.match(phone):
            raise _err("SITE_PHONE_INVALID", "Телефонът съдържа само цифри, +, интервал, -, ()",
                       "site_contact_phone")
        update["site_contact_phone"] = phone
    return update


def is_contact_key(key: Any) -> bool:
    return key in CONTACT_KEYS or (isinstance(key, str) and key.startswith(CONTACT_PREFIXES))


def strip_contact(project: Optional[Dict[str, Any]], user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Р184: the project without the owner / phone for a role that does not see them."""
    if project is None or sees_site_contact(user):
        return project
    out = {k: v for k, v in project.items() if not is_contact_key(k)}
    out["contact_hidden"] = True
    return out


def navigation_url(project: Dict[str, Any]) -> Optional[str]:
    """The "📍 Навигация" link: by coordinates when there are any, else by the address."""
    loc = project.get("site_location") or {}
    if isinstance(loc, dict) and loc.get("lat") is not None and loc.get("lng") is not None:
        return "https://www.google.com/maps/dir/?api=1&destination=%s,%s" % (loc["lat"], loc["lng"])
    address = (project.get("address_text") or "").strip()
    if address:
        return "https://www.google.com/maps/dir/?api=1&destination=" + quote(address)
    return None


async def _owner_contact(tenant, project: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The paying client as the fallback contact (``owner_type`` / ``owner_id``)."""
    otype, oid = project.get("owner_type"), project.get("owner_id")
    if not oid:
        return {"name": None, "phone": None}
    if otype == "person":
        p = await tenant.persons.find_one({"id": oid}, {"_id": 0, "first_name": 1,
                                                        "last_name": 1, "phone": 1})
        if p:
            return {"name": ("%s %s" % (p.get("first_name", ""), p.get("last_name", ""))).strip()
                    or None, "phone": p.get("phone") or None}
    elif otype == "company":
        c = await tenant.companies.find_one({"id": oid}, {"_id": 0, "name": 1, "mol": 1,
                                                          "phone": 1})
        if c:
            return {"name": c.get("mol") or c.get("name") or None, "phone": c.get("phone") or None}
    return {"name": None, "phone": None}


async def site_card(tenant, project: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """The Р184 card of one project for the session user."""
    card = {
        "project_id": project["id"], "code": project.get("code"), "name": project.get("name"),
        "status": project.get("status"),
        "address_text": project.get("address_text") or "",
        # the older access fields of the info panel stay valid: no second place to type it
        "access_notes": (project.get("site_access_notes")
                         or (project.get("object_details") or {}).get("access_notes")
                         or (project.get("structured_address") or {}).get("notes") or ""),
        "location": project.get("site_location") or None,
        "navigation_url": navigation_url(project),
        "contact": None, "contact_hidden": not sees_site_contact(user),
    }
    if card["contact_hidden"]:
        return card
    name, phone = project.get("site_contact_name"), project.get("site_contact_phone")
    source = "site"
    if not name and not phone:
        resp = (project.get("contacts") or {}).get("responsible") or {}
        name, phone, source = resp.get("name"), resp.get("phone"), "responsible"
    if not name and not phone:
        fallback = await _owner_contact(tenant, project)
        name, phone, source = fallback["name"], fallback["phone"], "owner"
    if name or phone:
        card["contact"] = {"name": name or "", "phone": phone or "",
                           "tel_url": ("tel:" + re.sub(r"[^0-9+]", "", phone)) if phone else None,
                           "source": source}
    return card
