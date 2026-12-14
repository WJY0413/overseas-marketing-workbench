"""Exercise template maintenance on a synthetic, in-memory database."""
import asyncio
from base64 import b64decode
from datetime import datetime
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
from unittest.mock import AsyncMock
from urllib.parse import unquote

from docx import Document
from sqlmodel import select

from app.models import Company, Contact, EmailTemplate, TemplateRotationPolicy
from scripts.workbench_case import WorkbenchCase


class TemplateVersionTests(WorkbenchCase):
    def mail(self, name, subject="Test", template_type="first_touch"):
        self.main.create_template(
            name=name, template_type=template_type, subject=subject, body_html="<p>Local</p>",
            body_text="", cc_enabled=False, cc_emails="", target_countries="通用", target_types="通用",
            product_tags="通用", session=self.session,
        )
        return self.session.exec(select(EmailTemplate).where(
            EmailTemplate.template_type == template_type, EmailTemplate.name == name, EmailTemplate.is_active == True,
        )).one()

    def test_same_name_mail_and_signature_replace_only_their_own_versions(self):
        self.main.save_signature_template("Shared", "<p>Signature one</p>", "Signature one", self.session)
        signature = self.main.get_signature_template(self.session)
        previous = self.mail("Shared")
        latest = self.mail("Shared", "Revision")
        self.assertFalse(previous.is_active)
        self.assertTrue(signature.is_active)
        self.assertIn("Signature one", self.main.signature_preview(session=self.session)["html"])
        self.main.save_signature_template("Shared", "<p>Signature two</p>", "Signature two", self.session)
        self.assertFalse(signature.is_active)
        self.assertTrue(latest.is_active)
        self.assertIn("Signature two", self.main.signature_preview(session=self.session)["html"])

    def test_same_name_imports_preserve_disabled_rotation_and_reject_invalid_versions(self):
        self.main.save_signature_template("Shared", "<p>Signature</p>", "Signature", self.session)
        first = self.mail("Shared")
        self.main.save_planner_policy(first.id, "manual_only", "fixture", 9, False, self.session)

        def upload(filename, payload):
            file = AsyncMock(filename=filename)
            file.read.return_value = payload
            fields = dict(file=file, name=" Shared ", template_type="first_touch", subject="Test",
                          target_countries="通用", target_types="通用", product_tags="通用", session=self.session)
            if filename.endswith(".docx"):
                return asyncio.run(self.main.import_docx_template_file(**fields))
            return asyncio.run(self.main.import_template_file(**fields, body_text=""))

        rejected = upload("invalid.html", b"<p>{{ missing }}</p>")
        self.assertIn("missing", unquote(rejected.headers["location"]))
        self.assertTrue(first.is_active)
        document = Document()
        document.add_paragraph("Subject: Revised")
        document.add_paragraph("Dear {{ contact_name }}")
        document.add_table(rows=1, cols=1).cell(0, 0).text = " \u00a0 "
        payload = BytesIO()
        document.save(payload)
        upload("a.docx", payload.getvalue())
        upload("b.html", b"<p>Updated</p>")
        upload("c.txt", b"Next")
        self.mail("Shared", "Latest")
        self.assertTrue(self.main.get_signature_template(self.session).is_active)
        policies = self.session.exec(select(TemplateRotationPolicy)).all()
        self.assertEqual([(p.scope, p.match_keywords, p.priority, p.is_enabled) for p in policies],
                         [("manual_only", "fixture", 9, False)] * 5)
        plan = self.main.build_batch_plan(self.session, customer_library="dealer")
        self.assertEqual(plan["summary"]["enabled_rotation_templates"], 0)

    def test_file_import_preserves_literal_text_and_block_breaks(self):
        markup = "<div>R&amp;D &amp;amp; O&#39;Brien</div><div>Été</div><div><br></div><div>中文</div>"
        plain = "R&D &amp; O'Brien\nÉté\n\n中文"
        for name, body, manual in (("note.txt", plain, ""), ("note.html", markup, ""),
                                   ("manual.html", markup, "Custom &amp; text")):
            with self.subTest(name=name):
                file = AsyncMock(filename=name)
                file.read.return_value = body.encode("utf-8")
                asyncio.run(self.main.import_template_file(
                    file, name=name, template_type="first_touch", subject="Local", body_text=manual,
                    target_countries="通用", target_types="通用", product_tags="通用", session=self.session,
                ))
                template = self.session.exec(select(EmailTemplate).where(EmailTemplate.name == name)).one()
                self.assertEqual(template.body_text, manual or plain)
                if name.endswith(".html"):
                    self.assertEqual(template.body_html, markup)

    def test_text_upload_keeps_angle_addresses_visible_without_reclassifying_html(self):
        note = "R&D <office+qa@example.invalid>\n<https://example.invalid/qa?a=1&b=2>\n<{{ email }}>"
        markup = '<div>R&amp;D</div><div><a href="https://example.invalid">Site</a></div>'
        for name, body in (("note.TXT", note), ("note.md", note), ("note.markdown", note),
                           ("inline.txt", markup), ("inline.html", markup)):
            with self.subTest(name=name):
                file = AsyncMock(filename=name)
                file.read.return_value = body.encode("utf-8")
                asyncio.run(self.main.import_template_file(
                    file, name=name, template_type="first_touch", subject="Local", body_text="",
                    target_countries="通用", target_types="通用", product_tags="通用", session=self.session,
                ))
                template = self.session.exec(select(EmailTemplate).where(EmailTemplate.name == name)).one()
                if body == markup:
                    self.assertEqual(template.body_html, markup)
                    self.assertEqual(template.body_text, "R&D\nSite")
                else:
                    self.assertEqual(template.body_text, note)
                    self.assertIn("R&amp;D &lt;office+qa@example.invalid&gt;<br>", template.body_html)
                    self.assertIn("&lt;https://example.invalid/qa?a=1&amp;b=2&gt;", template.body_html)
                    self.assertIn("&lt;{{ email }}&gt;", template.body_html)

    def test_both_word_signature_imports_decode_only_generated_markup(self):
        for route, fields in ((self.main.import_signature_template_file, {"name": "Local"}),
                              (self.main.import_signature_docx, {})):
            with self.subTest(route=route.__name__):
                document = Document()
                text = "R&D &amp; O'Brien <QA>\nÉté 中文"
                document.add_paragraph(text)
                payload = BytesIO()
                document.save(payload)
                file = AsyncMock(filename="Local.docx")
                file.read.return_value = payload.getvalue()
                asyncio.run(route(file, **fields, session=self.session))
                template = self.main.get_signature_template(self.session)
                self.assertEqual(template.body_text, text)
                self.assertIn("R&amp;D &amp;amp; O&#x27;Brien &lt;QA&gt;", template.body_html)

    def test_docx_table_content_cannot_silently_replace_mail_or_signature(self):
        previous = self.mail("Shared")
        self.main.save_signature_template("Local", "<p>Previous</p>", "Previous", self.session)
        original = self.main.get_signature_template(self.session)
        self.main.save_signature_config(self.session, {"enabled": False})
        document = Document()
        document.add_paragraph("Subject: Revised")
        document.add_paragraph("Dear {{ first_name }}")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).merge(table.cell(0, 1)).text = "Terms for {{ region }}"
        document.add_paragraph("Regards")
        payload = BytesIO()
        document.save(payload)
        file = AsyncMock(filename="Shared.docx")
        file.read.return_value = payload.getvalue()
        responses = [
            asyncio.run(self.main.import_docx_template_file(
                file, name="", template_type="first_touch", subject="", target_countries="通用",
                target_types="通用", product_tags="通用", session=self.session,
            )),
            asyncio.run(self.main.import_signature_template_file(file, name="Local", session=self.session)),
            asyncio.run(self.main.import_signature_docx(file, session=self.session)),
        ]
        for response in responses:
            self.assertIn("普通段落", unquote(response.headers["location"]))
        self.assertTrue(previous.is_active)
        self.assertEqual(self.main.get_signature_template(self.session).id, original.id)
        self.assertFalse(self.main.get_signature_config(self.session)["enabled"])

    def test_docx_table_image_does_not_change_the_image_only_signature_mode(self):
        image = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a/mQAAAAASUVORK5CYII=")
        document = Document()
        document.add_picture(BytesIO(image))
        cell = document.add_table(rows=1, cols=1).cell(0, 0)
        cell.paragraphs[0].add_run().add_picture(BytesIO(image))
        payload = BytesIO()
        document.save(payload)
        self.assertEqual(self.main.parse_docx_signature_html(payload.getvalue()).count("<img "), 1)
        with self.assertRaisesRegex(ValueError, "普通段落"):
            self.main.parse_docx_signature_html(payload.getvalue(), include_text=True)

    def test_invalid_signature_cannot_replace_a_disabled_one(self):
        self.main.save_signature_template("Local", "<p>Previous</p>", "Previous", self.session)
        self.main.save_signature_config(self.session, {"enabled": False})
        original = self.main.get_signature_template(self.session)
        document = Document()
        document.add_paragraph("{{ sender_name }")
        payload = BytesIO()
        document.save(payload)
        file = AsyncMock(filename="Local.docx")
        file.read.return_value = payload.getvalue()
        responses = [
            self.main.save_signature_template("Local", "<p>{{ company }}</p>", "Local", self.session),
            self.main.save_signature_template("Local", "<p>Local</p>", "{{ missing }}", self.session),
            asyncio.run(self.main.import_signature_template_file(file, name="Local", session=self.session)),
            asyncio.run(self.main.import_signature_docx(file, session=self.session)),
        ]
        for response in responses:
            self.assertIn("签名模板", unquote(response.headers["location"]))
        self.assertFalse(self.main.get_signature_config(self.session)["enabled"])
        self.assertEqual(self.session.exec(select(EmailTemplate)).one().id, original.id)

    def test_signature_accepts_empty_recipient_fields_and_default_filters(self):
        html = '<p>{{ recipient_country }} {{ missing|default("Team") }}</p>'
        self.main.save_signature_template("Local", html, "{{ recipient_email }}", self.session)
        preview = self.main.signature_preview(session=self.session)
        self.assertIn("Team", preview["html"])
        self.assertEqual(preview["context"]["recipient_email"], "")

    def test_policy_source_prefers_explicit_edit_and_keeps_region_restrictions(self):
        source = self.mail("Original")
        self.main.save_planner_policy(source.id, "sports_line_marking", "stadium", 7, True, self.session)
        self.mail("Shared")
        self.edit(source.id, "Renamed")
        self.mail("Shared", "For {{ region }}")
        policies = self.session.exec(select(TemplateRotationPolicy).order_by(TemplateRotationPolicy.template_id)).all()
        self.assertEqual([(p.scope, p.match_keywords, p.priority, p.is_enabled) for p in policies[2:]], [
            ("sports_line_marking", "stadium", 7, True), ("manual_only", None, 7, False),
        ])

    def test_return_to_first_touch_does_not_restore_an_archived_policy(self):
        first = self.mail("Shared")
        self.main.save_planner_policy(first.id, "manual_only", "", 9, False, self.session)
        self.mail("Shared", template_type="follow_up")
        self.assertFalse(first.is_active)
        latest = self.mail("Shared")
        policy = self.session.exec(select(TemplateRotationPolicy).where(
            TemplateRotationPolicy.template_id == latest.id,
        )).one()
        self.assertEqual((policy.scope, policy.is_enabled), ("general", True))

    def test_delete_keeps_rotation_policy_with_its_original_template(self):
        previous_id = self.mail("Ordinary").id
        self.main.delete_template(previous_id, self.session)
        replacement = self.mail("Robotics Portfolio")
        self.assertNotEqual(replacement.id, previous_id)
        self.assertFalse(self.session.get(EmailTemplate, previous_id).is_active)
        policies = self.session.exec(select(TemplateRotationPolicy).order_by(TemplateRotationPolicy.template_id)).all()
        self.assertEqual([(p.template_id, p.scope, p.is_enabled) for p in policies], [
            (previous_id, "general", True), (replacement.id, "manual_only", False),
        ])

    def test_delete_keeps_handoff_history_but_removes_unused_follow_up(self):
        for number in (1, 2):
            self.session.add(EmailTemplate(
                id=number, name=f"Follow up {number}", template_type="follow_up",
                subject="Local", body_html="<p>Review</p>",
            ))
        self.session.commit()
        # Read-only history fixture, with no queue intake or task creation.
        self.session.connection().exec_driver_sql(
            "CREATE TEMP VIEW queue_handoff_runs AS "
            "SELECT 'history' AS handoff_id, 1 AS template_id, 'completed' AS status"
        )
        self.main.delete_template(2, self.session)
        self.assertIsNone(self.session.get(EmailTemplate, 2))
        self.main.delete_template(1, self.session)
        retained = self.session.get(EmailTemplate, 1)
        self.assertIsNotNone(retained)
        self.assertFalse(retained.is_active)

    def edit(self, template_id, subject, active=True, **fields):
        return self.main.update_template(
            template_id, name="Shared", template_type="first_touch", subject=subject, body_html="<p>Local</p>",
            body_text="", cc_enabled=False, cc_emails="", target_countries="通用", target_types="通用",
            product_tags="通用", is_active=active, session=self.session, **fields,
        )

    def template_page(self):
        request = self.main.Request({"type": "http", "method": "GET", "path": "/templates", "headers": []})
        return self.main.templates_page(request, session=self.session).body.decode()

    def test_template_page_examples_pass_the_save_validator(self):
        examples = next(line for line in self.template_page().splitlines() if "常用变量" in line)
        self.main.validate_template_source(subject="Examples", body_html=examples)
        self.assertIn("{{ contact_name }}", examples)

    def test_plain_text_message_and_signature_interpolate_without_html_escaping(self):
        self.main.save_signature_config(self.session, {"enabled": True, "sender_name": "D'Arc & Co"})
        self.main.save_signature_template("Local", "<p>{{ sender_name }}</p>", "{{ sender_name }}", self.session)
        company = Company(id="A", name="R&D")
        contact = Contact(company_id="A", email="local@example.org", full_name="Ada O'Neil <QA>")
        template = EmailTemplate(
            name="Local", subject="Hello", body_html="<p>{{ contact_name }} at {{ company }}</p>",
            body_text="{{ contact_name }} at {{ company }}. Literal &amp; and filtered {{ company|e }}",
        )
        _, html, text, _ = self.main.render_template(template, company, contact, session=self.session)
        message = EmailMessage()
        message.set_content(text)
        message.add_alternative(html, subtype="html")
        parsed = BytesParser(policy=default).parsebytes(message.as_bytes())
        plain = parsed.get_body(preferencelist=("plain",)).get_content()
        rich = parsed.get_body(preferencelist=("html",)).get_content()
        self.assertIn("Ada O'Neil <QA> at R&D. Literal &amp; and filtered R&amp;D", plain)
        self.assertIn("D'Arc & Co", plain)
        self.assertIn("Ada O&#39;Neil &lt;QA&gt; at R&amp;D", rich)
        self.assertIn("D&#39;Arc &amp; Co", rich)

    def test_stale_edit_cannot_replace_a_later_revision(self):
        first_id = self.mail("Shared").id
        self.edit(first_id, "Second")
        current = self.session.exec(select(EmailTemplate).where(EmailTemplate.is_active == True)).one()
        self.assertEqual(current.subject, "Second")
        stale = self.edit(first_id, "Replay")
        self.assertIn("Refresh", stale.headers["location"])
        self.assertEqual(self.session.exec(select(EmailTemplate.subject).order_by(EmailTemplate.id)).all(),
                         ["Test", "Second"])
        self.edit(current.id, "Disabled", active=False, source_created_at=current.created_at.isoformat())
        self.assertFalse(self.session.exec(select(EmailTemplate).where(EmailTemplate.is_active == True)).all())

    def test_old_mail_forms_cannot_change_a_signature(self):
        self.main.save_signature_template("Shared", "<p>Local</p>", "Local", self.session)
        signature_id = self.main.get_signature_template(self.session).id
        self.assertIn("Refresh", self.edit(signature_id, "Replay").headers["location"])
        self.assertIn("Refresh", self.main.delete_template(signature_id, self.session).headers["location"])
        self.assertEqual(self.main.get_signature_template(self.session).id, signature_id)

    def test_mail_forms_cannot_install_the_reserved_signature_type(self):
        self.main.save_signature_template("Local", "<p>Previous</p>", "Previous", self.session)
        signature_id = self.main.get_signature_template(self.session).id
        previous = self.mail("Shared")
        fields = dict(name="Shared", template_type="signature", subject="Mail", target_countries="通用",
                      target_types="通用", product_tags="通用", session=self.session)
        body = dict(body_html="<p>{{ company }}</p>", body_text="", cc_enabled=False, cc_emails="")
        responses = [
            self.main.create_template(**fields, **body),
            self.main.update_template(previous.id, is_active=True, **fields, **body),
        ]
        for extension in ("html", "txt"):
            file = AsyncMock(filename=f"mail.{extension}")
            file.read.return_value = b"{{ company }}"
            responses.append(asyncio.run(self.main.import_template_file(file, **fields, body_text="")))
        document = Document()
        document.add_paragraph("{{ company }}")
        payload = BytesIO()
        document.save(payload)
        file = AsyncMock(filename="mail.docx")
        file.read.return_value = payload.getvalue()
        responses.append(asyncio.run(self.main.import_docx_template_file(file, **fields)))
        for response in responses:
            self.assertIn("签名模板", unquote(response.headers["location"]))
        self.assertTrue(previous.is_active)
        self.assertEqual(len(self.session.exec(select(EmailTemplate)).all()), 2)
        self.assertTrue(self.mail("Shared", template_type="custom_signature").is_active)
        self.assertEqual(self.main.get_signature_template(self.session).id, signature_id)

    def test_stale_forms_cannot_change_a_different_template_reusing_the_id(self):
        def follow_up(version):
            template = EmailTemplate(
                name="Follow up", template_type="follow_up", subject=f"Revision {version}",
                body_html="<p>Local</p>", created_at=datetime(2020, 1, 1, microsecond=version),
            )
            self.session.add(template)
            self.session.commit()
            return template

        original = follow_up(1)
        old_id = original.id
        stamp = original.created_at.isoformat()
        self.assertEqual(self.template_page().count(f'name="source_created_at" value="{stamp}"'), 2)
        self.main.delete_template(old_id, self.session, source_created_at=stamp)
        self.assertIsNone(self.session.get(EmailTemplate, old_id))
        self.assertEqual(follow_up(2).id, old_id)
        self.assertIn("Refresh", self.edit(old_id, "Replay", source_created_at=stamp).headers["location"])
        response = self.main.delete_template(old_id, self.session, source_created_at=stamp)
        self.assertIn("Refresh", response.headers["location"])
        self.assertTrue(self.session.get(EmailTemplate, old_id).is_active)

    def test_unified_template_with_null_creation_time_still_renders_and_submits(self):
        template_id = self.mail("Legacy").id
        # The unified schema permits NULL creation times, unlike the ORM's default schema.
        connection = self.session.connection()
        connection.exec_driver_sql("CREATE TEMP TABLE email_templates AS SELECT * FROM main.email_templates")
        connection.exec_driver_sql("UPDATE email_templates SET created_at = NULL")
        self.session.expire_all()
        self.assertEqual(self.template_page().count('name="source_created_at" value="unknown"'), 2)
        self.main.delete_template(template_id, self.session, source_created_at="unknown")
        self.assertFalse(self.session.get(EmailTemplate, template_id).is_active)

    def test_planner_rejects_a_replaced_template_without_changing_either_policy(self):
        initial = self.mail("Shared")
        current = self.mail("Shared", "Revision")

        def disable(template_id):
            response = self.main.save_planner_policy(template_id, "manual_only", "", 9, False, self.session)
            return unquote(response.headers["location"])

        self.assertIn("已停用", disable(initial.id))
        policies = self.session.exec(select(TemplateRotationPolicy).order_by(TemplateRotationPolicy.template_id)).all()
        self.assertEqual([(p.template_id, p.scope, p.is_enabled) for p in policies], [
            (initial.id, "general", True), (current.id, "general", True),
        ])
        self.assertIn("已保存", disable(current.id))
        self.assertTrue(policies[0].is_enabled)
        self.assertFalse(policies[1].is_enabled)

    def test_rich_editors_generate_plain_text_only_when_empty(self):
        html = "O'Neil &amp; 中文<div>&lt;QA&gt;</div><div>Café<br>{{ sender_name }}</div>\u3000<div>中</div>Tail &amp;amp;"
        expected = "O'Neil & 中文\n<QA>\nCafé\n{{ sender_name }}\n\u3000\n中\nTail &amp;"
        fields = dict(name="Local", template_type="first_touch", subject="Sample", body_html=html,
                      cc_enabled=False, cc_emails="", target_countries="通用", target_types="通用",
                      product_tags="通用", session=self.session)
        self.main.create_template(**fields, body_text="")
        first = self.session.exec(select(EmailTemplate)).one()
        self.assertEqual(first.body_text, expected)
        self.main.update_template(first.id, **fields, body_text="", is_active=True)
        current = self.session.exec(select(EmailTemplate).where(EmailTemplate.is_active == True)).one()
        self.assertNotEqual(current.id, first.id)
        self.assertEqual(current.body_text, expected)
        self.main.save_signature_template("Local", html, "", self.session)
        self.assertEqual(self.main.get_signature_template(self.session).body_text, expected)
        manual = "Use &amp; literally\n{{ sender_name }}"
        self.main.save_signature_template("Local", html, manual, self.session)
        self.assertEqual(self.main.get_signature_template(self.session).body_text, manual)
