"""Shared CRM display rules for the native SQLite reader and the ORM."""

from __future__ import annotations
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from app.models import Company, Contact, ContactRoute

NO_GO_STATUSES = {
    "blacklist",
    "blacklisted",
    "blocked",
    "no-go",
    "no_go",
    "nogo",
    "paused",
    "replied",
    "suppressed",
    "unsubscribed",
}
CUSTOMER_LIBRARIES = {
    "terminal": "终端库",
    "dealer": "Dealer 库",
}


def _customer_library(value: str | None) -> str:
    normalized = (value or "").strip().lower()
    return "terminal" if normalized == "terminal" else "dealer"


def email_match_key(value: str | None) -> str:
    # Match the validator's lowercase local part without folding distinct mailboxes (ß and ss).
    import unicodedata

    raw = (value or "").strip()
    normalized = unicodedata.normalize("NFC", raw).lower()
    domain = normalized.rpartition("@")[2]
    if not domain.isascii() or "xn--" in domain:
        from app.services.email_quality import validate_contact_email

        return (
            validate_contact_email(raw, check_deliverability=False).normalized_email
            or normalized
        )
    return normalized


def primary_contact_rank(contact: Contact) -> tuple[int, int, int, int]:
    email = (contact.email or "").strip().casefold()
    generic = email.startswith(("info@", "sales@", "contact@", "hello@", "enquiries@", "office@"))
    try:
        priority_rank = int(contact.priority_contact_rank)
    except (TypeError, ValueError):
        priority_rank = 999999
    return (
        0 if contact.is_primary else 1,
        priority_rank,
        1 if generic else 0,
        contact.id or 0,
    )


def _primary_email_route(
    routes: Sequence[ContactRoute], email: str
) -> ContactRoute | None:
    exact = next((route for route in routes if route.route_value == email), None)
    if exact is not None:
        return exact
    key = email_match_key(email)
    return next(
        (route for route in routes if email_match_key(route.route_value) == key), None
    )


def _route_sort_key(route: ContactRoute) -> tuple[int, str]:
    priority = {"email": 0, "linkedin": 1, "whatsapp": 2, "phone": 3}
    if route.is_primary:
        return (-1, route.route_value.lower())
    return (priority.get(route.route_type, 9), route.route_value.lower())


def _primary_route(routes: list[ContactRoute], contact: Contact) -> ContactRoute | None:
    if routes:
        preferred = min(routes, key=_route_sort_key)
        if (
            preferred.route_type != "email"
            or contact.status != "active"
            or not contact.email
            or any(route.is_primary and route.route_type != "email" for route in routes)
        ):
            return preferred
        # Older imports could mark several email routes primary. Use the actual
        # draft recipient without changing historical rows during a CRM read.
        primary = _primary_email_route(
            [r for r in routes if r.route_type == "email"], contact.email
        )
        if primary is not None:
            return primary
    if contact.email:
        return SimpleNamespace(
            contact_id=contact.id or 0,
            route_type="email",
            route_value=contact.email,
            source="contact",
            raw_cell=contact.email,
            is_primary=True,
        )
    return None


def _crm_company_rows(
    companies: list[Company],
    contacts: list[Contact],
    routes_by_contact: dict[int, list[ContactRoute]],
) -> list[dict]:
    contacts_by_company: dict[int, list[Contact]] = {}
    for contact in contacts:
        contacts_by_company.setdefault(contact.company_id, []).append(contact)

    rows: list[dict] = []
    for company in companies:
        company_contacts = sorted(
            contacts_by_company.get(company.id or 0, []),
            key=lambda item: (
                not item.is_primary,
                (item.full_name or "").lower(),
                item.id or 0,
            ),
        )
        contact_rows = []
        route_counts: dict[str, int] = {}
        for contact in company_contacts:
            routes = sorted(routes_by_contact.get(contact.id, []), key=_route_sort_key)
            primary_route = _primary_route(routes, contact)
            for route in routes:
                route_counts[route.route_type] = (
                    route_counts.get(route.route_type, 0) + 1
                )
            contact_rows.append(
                {
                    "contact": contact,
                    "routes": routes,
                    "primary_route": primary_route,
                    "route_count": len(routes) or int(primary_route is not None),
                }
            )
        rows.append(
            {
                "company": company,
                "contacts": contact_rows,
                "contact_count": len(contact_rows),
                "route_count": sum(route_counts.values()),
                "route_counts": route_counts,
            }
        )
    return rows


def is_no_go_company(company: Company) -> bool:
    return company.is_blacklisted or (company.status or "").strip().lower() in NO_GO_STATUSES
