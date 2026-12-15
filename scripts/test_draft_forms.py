"""Offline checks for workbench form submissions and signature previews."""
from datetime import datetime
from html.parser import HTMLParser
from importlib.util import find_spec
from pathlib import Path
import shutil
import subprocess
import unittest
from urllib.parse import parse_qs, urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape


TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "app/templates"),
    autoescape=select_autoescape(),
)


def render_index(**context):
    defaults = dict(
        settings={}, stats={}, server_now=datetime.now(), crm_filters={}, crm_page_count=1,
        company_by_id={}, contact_by_id={}, queue_state={"status": "idle"},
        sender_by_id={sender["id"]: sender for sender in context.get("senders", [])},
        attachment_paths_text=lambda paths: paths, display_dt=lambda stamp: "",
    )
    return TEMPLATES.get_template("index.html").render(defaults, **context)


def render_rows():
    return render_index(
        approved_drafts=[{"id": 1, "subject": 'Hello "A" & B', "cc_emails": "cc@example.org",
                          "attachment_paths": "C:\\demo\\catalog.pdf\n/tmp/price.pdf"},
                         {"id": 2, "subject": "Next"}],
        exception_drafts=[{"id": 3}, {"id": 4}],
        senders=[{"id": 5, "is_active": True}], active_templates=[{"id": 6, "name": "Example"}],
    )


class DraftForms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.actions = {}
        self.controls = []
        self.delete_targets = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            if self.current is not None:
                raise ValueError("nested form")
            self.current = values.get("action", "")
            if values.get("id"):
                self.actions[values["id"]] = self.current
        elif tag == "button" and values.get("formaction") == "/drafts/bulk-delete":
            self.delete_targets.append(self.current)
        elif tag in {"input", "textarea"} and "name" in values:
            owner = self.actions[values["form"]] if "form" in values else self.current
            self.controls.append((values["name"], values.get("value"), owner))

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


class TestDraftForms(unittest.TestCase):
    @unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
    def test_sender_filter_cancel_and_mode_switch(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as engine:
            browser = engine.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(offline=True, viewport={"width": 740, "height": 540})
            page.set_content(render_index(senders=[
                {"id": n, "email": f"team{n}@example.invalid", "daily_limit": 20, "is_active": True}
                for n in range(12)
            ]))
            def selection():
                return page.eval_on_selector("#send-batch-form", "f => new FormData(f).getAll('sender_ids')")
            page.select_option('[name="send_mode"]', "rotate")
            page.click("#choose-senders")
            page.locator("#sender-list input").first.check()
            page.fill("#sender-search", "team11@")
            page.check("#sender-list label:visible input")
            page.click("#apply-senders")
            self.assertEqual(selection(), ["0", "11"])
            page.click("#choose-senders")
            page.locator("#sender-list input").first.uncheck()
            page.click("#cancel-senders")
            self.assertEqual(selection(), ["0", "11"])
            page.select_option('[name="send_mode"]', "single")
            self.assertEqual(selection(), [])
            browser.close()

    @unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
    def test_read_only_preview_preserves_batch(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(offline=True)
            page.set_content('<base href="https://sample.invalid/">' + render_rows())
            page.set_default_timeout(3000)
            self.assertEqual(page.locator("#mail-body iframe").count(), 0)
            self.assertEqual(page.locator("#mail-preview input, #mail-preview textarea").count(), 0)
            selected = page.locator(".approved-draft-checkbox").last
            selected.check()
            page.select_option('[name="send_template_id"]', "6")
            self.assertTrue(page.locator(".template-warning").is_visible())
            page.locator(".mail-table .read-mail").first.click()
            self.assertEqual(page.locator("#mail-subject").text_content(), 'Hello "A" & B')
            self.assertEqual(page.locator("#mail-files").text_content(), "catalog.pdf\nprice.pdf")
            self.assertEqual(page.locator("#mail-cc").text_content(), "cc@example.org")
            self.assertTrue(page.locator("#previous-mail").is_disabled())
            page.locator("#next-mail").click()
            self.assertEqual(page.locator("#mail-body iframe").get_attribute("src"), "/drafts/2/preview")
            self.assertEqual(page.locator("#mail-body iframe").get_attribute("sandbox"), "")
            self.assertTrue(page.locator("#mail-files").is_hidden())
            self.assertTrue(page.locator("#mail-cc").is_hidden())
            self.assertTrue(page.locator("#next-mail").is_disabled())
            page.locator("#previous-mail").click()
            self.assertEqual(page.locator("#mail-body iframe").get_attribute("src"), "/drafts/1/preview")
            page.keyboard.press("Escape")
            page.locator("#mail-body iframe").wait_for(state="detached")
            self.assertTrue(selected.is_checked())
            self.assertEqual(page.locator(".approved-draft-checkbox:checked").count(), 1)
            browser.close()

    @unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
    def test_checkboxes_do_not_activate_default_submitter(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
            for status, action in (("idle", "/send/start"), ("paused", "/queue/resume")):
                page = browser.new_page(offline=True)
                page.set_content(render_index(
                    queue_state={"status": status, "action_url": action}, approved_drafts=[{"id": 1}],
                    exception_drafts=[{"id": 3}, {"id": 4}],
                    queue_drafts=[{"id": 2, "status": "queued"}] if status == "paused" else [],
                    senders=[{"id": 5, "is_active": True}],
                ))
                page.evaluate("""() => {
                    window.actions = [];
                    document.addEventListener('submit', event => {
                        event.preventDefault();
                        actions.push(event.submitter.getAttribute('formaction') || event.target.getAttribute('action'));
                    });
                }""")
                page.click("#choose-senders")
                page.check("#sender-list input")
                page.click("#apply-senders")
                self.assertEqual(page.eval_on_selector("#send-batch-form", "f => new FormData(f).getAll('sender_ids')"), ["5"])
                boxes = page.locator('.approved-draft-checkbox, #select-all-approved, [name="force_recent_send"], '
                                     '.queued-draft-checkbox, #select-all-queued:enabled, '
                                     '.exception-draft-checkbox, #select-all-exceptions')
                self.assertEqual(page.locator('#select-all-queued').is_disabled(), status == 'idle')
                self.assertTrue(page.locator('.approved-draft-checkbox').is_visible())
                for box in boxes.all():
                    checked = box.is_checked()
                    box.press("Space")
                    box.press("Enter")
                    self.assertNotEqual(box.is_checked(), checked)
                    self.assertEqual(page.evaluate("actions"), [])
                master = page.locator("#select-all-exceptions")
                master.check()
                page.locator(".exception-draft-checkbox").first.uncheck()
                self.assertTrue(master.evaluate("box => box.indeterminate && !box.checked"))
                self.assertEqual(page.locator("#approve-batch-form [data-selection-count]").inner_text(), "已选 1 / 2")
                master.press("Space")
                self.assertEqual(page.locator(".exception-draft-checkbox:checked").count(), 2)
                page.locator("#approve-batch-form button").first.press("Enter")
                page.locator(".approved-draft-checkbox").check()
                page.locator(".start-button").press("Enter")
                page.locator("#send-batch-form button[formaction]").press("Space")
                page.locator('form[action="/queue/cancel"] button[type="submit"]').press("Enter")
                self.assertEqual(page.evaluate("actions"), ["/drafts/bulk-approve", action, "/drafts/bulk-delete", "/queue/cancel"])
                page.close()
            browser.close()

    @unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
    def test_crm_library_change_and_history_restore(self):
        from playwright.sync_api import sync_playwright

        def respond(route):
            url = urlsplit(route.request.url)
            if url.path != "/" or route.request.method != "GET":
                return route.abort()
            library = parse_qs(url.query)["crm_library"][0]
            contact_id = 1 if library == "terminal" else 2
            route.fulfill(content_type="text/html; charset=utf-8", body=render_index(
                crm_filters={"library": library}, crm_page=1, crm_candidate_total=1,
                crm_candidate_contacts=[{"id": contact_id, "company_id": "A"}],
                company_by_id={"A": {"name": "Sample"}},
            ))

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(offline=True)
            page.route("**/*", respond)
            page.goto("https://crm.invalid/?crm_library=terminal")
            toggle = page.locator("summary", has_text="从 CRM 选择客户")
            toggle.click()
            library = page.locator("select[name=crm_library]")
            form = page.locator('form[action="/draft-prep/add-from-crm"]')
            add = form.locator("button[type=submit]")
            selected = form.locator(".crm-candidate-checkbox")
            selected.check()
            library.select_option("dealer")
            self.assertTrue(add.is_disabled())
            page.get_by_role("button", name="筛选 CRM 客户").click()
            self.assertEqual(selected.input_value(), "2")
            page.go_back()
            if not library.is_visible():
                toggle.click()
            self.assertEqual(library.input_value(), "dealer")
            self.assertTrue(add.is_disabled())
            self.assertIn("终端库", form.inner_text())
            self.assertIn("请重新筛选", form.inner_text())
            form.evaluate("""form => form.addEventListener('submit', event => {
                if (!event.defaultPrevented) window.selection = Object.fromEntries(new FormData(form));
                event.preventDefault();
            })""")
            form.evaluate("form => form.requestSubmit()")
            self.assertIsNone(page.evaluate("window.selection"))
            library.select_option("terminal")
            self.assertTrue(add.is_enabled())
            self.assertTrue(selected.is_checked())
            add.click()
            self.assertEqual(page.evaluate("selection"), {"crm_library": "terminal", "contact_ids": "1"})
            browser.close()

    @unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
    def test_crm_unapplied_filters_are_informational(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(offline=True)
            page.set_content(render_index(
                crm_filters={"library": "terminal", "country": "Pérou", "followup": "contacted"},
            ))
            page.locator("summary", has_text="从 CRM 选择客户").click()
            warning = page.locator("#crm-library-warning")
            add = page.get_by_role("button", name="加入准备区", exact=True)
            country = page.locator("input[name=crm_country]")
            self.assertEqual(page.get_by_label("截止日期（含当天）").get_attribute("name"), "crm_last_before")
            self.assertEqual(page.get_by_label("起始日期（含当天）").get_attribute("name"), "crm_last_after")
            country.fill("PÉROU ")
            self.assertTrue(warning.is_hidden())
            country.fill("中国")
            self.assertIn("上次筛选", warning.inner_text())
            self.assertTrue(warning.is_visible())
            self.assertTrue(add.is_enabled())
            country.fill("Pérou")
            self.assertTrue(warning.is_hidden())
            page.evaluate("""() => {
                document.querySelector("select[name=crm_followup]").value = "never";
                window.dispatchEvent(new Event("pageshow"));
            }""")
            self.assertTrue(warning.is_visible())
            self.assertTrue(add.is_enabled())
            browser.close()

    @unittest.skipUnless(shutil.which("node"), "Node.js is optional for the preview script check")
    def test_signature_preview_tracks_current_selection(self):
        script = Path(__file__).with_name("test_signature_preview.cjs")
        subprocess.run(["node", str(script)], check=True, timeout=10)

    def test_independent_submission_targets(self):
        parser = DraftForms()
        html = render_rows()
        parser.feed(html)
        self.assertNotIn('name="attachment_paths"', html)
        self.assertCountEqual(parser.delete_targets, ["/send/start", "/drafts/bulk-approve"])
        for i in range(1, 5):
            action = "/send/start" if i <= 2 else "/drafts/bulk-approve"
            self.assertIn(("draft_ids", str(i), action), parser.controls)
            self.assertIn(f'data-preview-url="/drafts/{i}/preview"', html)
            self.assertNotIn(f'/drafts/{i}/attachments', html)
            self.assertNotIn(f'/drafts/{i}/approve', html)


if __name__ == "__main__":
    unittest.main()
