"""Immutable mail versions. One implementation for ordinary forms and the full UI."""

from html import escape, unescape
import re
from urllib.parse import quote

from sqlmodel import Session, select
from starlette.responses import RedirectResponse

from app.models import EmailTemplate, FollowUpRule
from app.services.render_validation import (
    TemplateFieldResolutionError,
    validate_template_source,
)
from app.services.rotation import ensure_rotation_policy
from app.services.signatures import (
    SIGNATURE_TEMPLATE_TYPE,
    is_signature_template,
    mail_template_filter,
)
from app.services.template_targeting import normalize_tag_text
from app.time_utils import utc_now


def _redirect_to(path: str, message: str) -> RedirectResponse:
    separator = "&" if "?" in path else "?"
    return RedirectResponse(
        f"{path}{separator}message={quote(message, safe=':/(),;')}", status_code=303
    )


def _normalize_template_body(body_html: str, *, text_file: bool = False) -> str:
    body = body_html.strip()
    if not body:
        return ""
    # Angle addresses in text files are content, not HTML tags. Keep the
    # original body for rendering even when it contains actual markup.
    markup = body
    if text_file:
        markup = re.sub(
            r"<(?:https?://[^\s<>]+|[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+)>",
            "",
            body,
            flags=re.I,
        )
    if re.search(r"<[a-zA-Z][\s\S]*>", markup):
        return body
    paragraphs = [
        f"<p>{escape(paragraph).replace(chr(10), '<br>')}</p>"
        for paragraph in re.split(r"\n\s*\n", body)
        if paragraph.strip()
    ]
    return "\n".join(paragraphs) or f"<p>{escape(body)}</p>"


def _html_to_text(html: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>", "\n", html)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _editor_body_text(html: str) -> str:
    # Enter creates divs in the rich editor. Adjacent blocks share one line break.
    text = re.sub(r"(?i)</div>[ \t\r\n]*<div(?:\s[^>]*)?>", "\n", html)
    text = re.sub(r"(?i)</?div(?:\s[^>]*)?>", "\n", text)
    # Decode once after stripping markup so literal angle brackets survive.
    return unescape(_html_to_text(text))


def _deactivate_same_name_templates(
    session: Session, template_id: int | None, name: str
) -> int | None:
    """Return the unique active first-touch predecessor for rotation policy inheritance."""
    duplicates = session.exec(
        select(EmailTemplate).where(
            mail_template_filter(), EmailTemplate.name == name.strip()
        )
    ).all()
    first_touch_ids = []
    for duplicate in duplicates:
        if duplicate.id != template_id:
            if duplicate.is_active and duplicate.template_type == "first_touch":
                first_touch_ids.append(duplicate.id)
            duplicate.is_active = False
            duplicate.updated_at = utc_now()
            session.add(duplicate)
    return first_touch_ids[0] if len(first_touch_ids) == 1 else None


def _create_mail_template_version(
    session: Session,
    *,
    name: str,
    template_type: str,
    subject: str,
    body_html: str,
    body_text: str | None,
    cc_enabled: bool,
    cc_emails: str | None,
    target_countries: str = "通用",
    target_types: str = "通用",
    product_tags: str = "通用",
    is_active: bool = True,
    replaces_template_id: int | None = None,
) -> EmailTemplate:
    if template_type == SIGNATURE_TEMPLATE_TYPE:
        raise TemplateFieldResolutionError(
            "signature 是签名专用类型，请在“签名模板”区域保存或导入。"
        )
    validate_template_source(
        subject=subject.strip(),
        body_html=body_html,
        body_text=body_text,
    )
    template = EmailTemplate(
        name=name.strip(),
        template_type=template_type,
        subject=subject.strip(),
        body_html=body_html,
        body_text=body_text or None,
        cc_enabled=cc_enabled,
        cc_emails=cc_emails.strip() if cc_emails and cc_emails.strip() else None,
        target_countries=normalize_tag_text(target_countries),
        target_types=normalize_tag_text(target_types),
        product_tags=normalize_tag_text(product_tags),
        is_active=is_active,
    )
    session.add(template)
    session.flush()
    previous_first_touch = _deactivate_same_name_templates(
        session, template.id, template.name
    )
    if template.template_type == "first_touch":
        policy_source = (
            replaces_template_id
            if replaces_template_id is not None
            else previous_first_touch
        )
        ensure_rotation_policy(session, template, replaces_template_id=policy_source)
    if replaces_template_id is not None:
        previous = session.get(EmailTemplate, replaces_template_id)
        if previous is not None:
            previous.is_active = False
            session.add(previous)
    if replaces_template_id is not None and is_active:
        rules = session.exec(
            select(FollowUpRule).where(FollowUpRule.template_id == replaces_template_id)
        ).all()
        for rule in rules:
            rule.template_id = template.id
            rule.updated_at = utc_now()
            session.add(rule)
    return template


def _editable_mail_template(
    session: Session, template_id: int, source_created_at: str | None
) -> EmailTemplate | None:
    template = session.get(EmailTemplate, template_id, populate_existing=True)
    if template is None or not template.is_active or is_signature_template(template):
        return None
    # An unused template may be deleted and its numeric ID reused while a form is open.
    if source_created_at is not None:
        created_at = (
            template.created_at.isoformat() if template.created_at else "unknown"
        )
        if source_created_at != created_at:
            return None
    return template


def save_form(
    session: Session,
    *,
    name: str,
    subject: str,
    body_html: str,
    template_type: str = "first_touch",
    body_text: str = "",
    cc_enabled: bool = False,
    cc_emails: str = "",
    target_countries: str = "通用",
    target_types: str = "通用",
    product_tags: str = "通用",
    template_id: int | None = None,
    source_created_at: str | None = None,
    is_active: bool = True,
):
    if (
        template_id is not None
        and _editable_mail_template(session, template_id, source_created_at) is None
    ):
        return _redirect_to(
            "/templates",
            "Template changed or unavailable. Refresh the template list and try again.",
        )
    body_html = _normalize_template_body(body_html)
    try:
        version = _create_mail_template_version(
            session,
            name=name,
            template_type=template_type,
            subject=subject,
            body_html=body_html,
            body_text=body_text or _editor_body_text(body_html),
            cc_enabled=cc_enabled,
            cc_emails=cc_emails,
            target_countries=target_countries,
            target_types=target_types,
            product_tags=product_tags,
            is_active=is_active,
            replaces_template_id=template_id,
        )
    except TemplateFieldResolutionError as exc:
        return _redirect_to("/templates", str(exc))
    version_id = version.id
    session.commit()
    message = (
        "Template version saved with a new immutable ID."
        if template_id is None
        else f"Template version saved. Previous ID={template_id}; new ID={version_id}."
    )
    return _redirect_to("/templates", message)
