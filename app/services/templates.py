import json
from html import unescape

from jinja2 import Environment, StrictUndefined
from sqlmodel import Session

from app.config import get_settings
from app.models import Company, Contact, EmailTemplate, SenderAccount
from app.services.render_validation import (
    compiled,
    contains_cjk_characters,
    validate_rendered_message,
    validate_template_context,
)
from app.services.signatures import SignatureSource, append_signature, get_signature_config, signature_context, signature_source

env = Environment(undefined=StrictUndefined, autoescape=True)
text_env = env.overlay(autoescape=False)


def context_for(
    company: Company,
    contact: Contact,
    sender: SenderAccount | None = None,
    session: Session | None = None,
    *,
    signature_config: dict | None = None,
) -> dict[str, str | None]:
    if signature_config is None:
        signature_config = get_signature_config(session)
    signature = signature_context(signature_config, company=company, contact=contact, sender=sender)
    first_name = (contact.first_name or "").strip()
    if not first_name or contains_cjk_characters(first_name):
        first_name = "Team"
    return {
        "first_name": first_name,
        "contact_name": contact.full_name,
        "position": contact.position,
        "email": contact.email,
        "company": company.name,
        "company_name": company.name,
        "country": company.country,
        "region": company.region,
        "company_type": company.company_type,
        "priority": company.priority,
        "source": company.source,
        "sender_name": get_settings().default_sender_name,
        "sender_email": sender.email if sender else signature["sender_email"],
        "signature_region": signature["region"],
        "signature_phone": signature["phone"],
    }


def render_template(
    template: EmailTemplate,
    company: Company,
    contact: Contact,
    session: Session | None = None,
    sender: SenderAccount | None = None,
    *,
    source: SignatureSource | None = None,
) -> tuple[str, str, str | None, str]:
    source = source or signature_source(session)
    context = context_for(company, contact, sender=sender, signature_config=source.config)
    validate_template_context(template, context, environment=env)
    subject = unescape(compiled(env, template.subject).render(**context))
    body_html = compiled(env, template.body_html).render(**context)
    body_text = compiled(text_env, template.body_text).render(**context) if template.body_text else None
    body_html, body_text, rendered_signature = append_signature(
        session,
        body_html,
        body_text,
        company=company,
        contact=contact,
        sender=sender,
        source=source,
    )
    validate_rendered_message(
        subject=subject,
        body_html=body_html,
        body_text=body_text,
        recipient_email=contact.email,
        cc_emails=template.cc_emails if template.cc_enabled else None,
    )
    snapshot = json.dumps(
        {
            "template_id": template.id,
            "template_name": template.name,
            "signature_template_id": source.template.id if source.template else None,
        },
        ensure_ascii=False,
    )
    if session is not None:
        from app.services.inline_images import compact
        body_html = compact(session, body_html)
    return subject, body_html, body_text, snapshot
