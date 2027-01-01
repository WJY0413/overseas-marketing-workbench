"""One resolution rule for displayed and durable template rotation policies."""

from __future__ import annotations

from typing import TYPE_CHECKING
from app.services.render_validation import template_references_field

if TYPE_CHECKING:
    from sqlmodel import Session
    from app.models import EmailTemplate, TemplateRotationPolicy


SCOPE_GENERAL = "general"
SCOPE_SPORTS_LINE_MARKING = "sports_line_marking"
SCOPE_MANUAL_ONLY = "manual_only"
VALID_SCOPES = {SCOPE_GENERAL, SCOPE_SPORTS_LINE_MARKING, SCOPE_MANUAL_ONLY}
SPECIALIST_DEFAULT_KEYWORDS = (
    "sports,line marking,linemarking,pitch marking,stadium,football,golf,turf"
)


def _normal(value: object) -> str:
    return " ".join(str(value or "").casefold().split())


def _initial_policy(template: EmailTemplate) -> tuple[str, str | None, bool]:
    name = _normal(template.name)
    if "robotics portfolio" in name:
        return SCOPE_MANUAL_ONLY, None, False
    if "paintmaster" in name and ("tour" in name or "dealer" in name):
        return SCOPE_SPORTS_LINE_MARKING, SPECIALIST_DEFAULT_KEYWORDS, True
    return SCOPE_GENERAL, None, True


def policy_values(template, source=None):
    """The planner can preview a pending backfill without writing on GET."""
    if template_references_field(template, "region"):
        scope, keywords, enabled = SCOPE_MANUAL_ONLY, None, False
    elif source is not None:
        scope, keywords, enabled = (
            source.scope,
            source.match_keywords,
            source.is_enabled,
        )
    else:
        scope, keywords, enabled = _initial_policy(template)
    return dict(
        scope=scope,
        match_keywords=keywords,
        is_enabled=enabled,
        priority=source.priority if source is not None else template.id or 100,
    )


def ensure_rotation_policy(
    session: Session,
    template: EmailTemplate,
    *,
    replaces_template_id: int | None = None,
) -> TemplateRotationPolicy:
    from sqlmodel import select
    from app.models import TemplateRotationPolicy

    def lookup(key):
        return session.exec(
            select(TemplateRotationPolicy).where(
                TemplateRotationPolicy.template_id == key
            )
        ).first()

    existing = lookup(template.id)
    previous = existing or (
        lookup(replaces_template_id) if replaces_template_id else None
    )
    fields = policy_values(template, previous)
    if existing:
        for name, value in fields.items():
            if getattr(existing, name) != value:
                setattr(existing, name, value)
        return existing
    policy = TemplateRotationPolicy(template_id=template.id, **fields)
    session.add(policy)
    return policy


def ensure_rotation_policies(
    session: Session, *, editor_name: str | None = None, edit_id: int | None = None
) -> None:
    """Dispatch migrates all policies. An edit needs only the possible predecessors."""
    from sqlmodel import select
    from app.models import EmailTemplate

    statement = select(EmailTemplate).where(
        EmailTemplate.template_type == "first_touch"
    )
    if editor_name is not None:
        previous = EmailTemplate.name == editor_name.strip()
        if edit_id is not None:
            previous = previous | (EmailTemplate.id == edit_id)
        statement = statement.where(previous)
    for template in session.exec(statement).all():
        ensure_rotation_policy(session, template)
