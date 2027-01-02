"""Offline browser checks for the message and signature editors."""
from base64 import b64decode
from importlib.util import find_spec
from pathlib import Path
import os
import shutil
import sys
import unittest

from jinja2 import Environment, FileSystemLoader


@unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
class TemplateEditorTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        app = Path(__file__).resolve().parents[1] / "app"
        template = Environment(loader=FileSystemLoader(app / "templates"), autoescape=True).get_template("templates.html")
        old = {"id": 1, "name": "Stored", "subject": "Example", "body_html": "<p>Old</p>", "body_text": "Manual"}
        playwright = self.enterContext(sync_playwright())
        webkit = os.environ.get("WORKBENCH_TEST_WEBKIT") == "1"
        browser = playwright.webkit.launch() if webkit else playwright.chromium.launch(
            executable_path=shutil.which("chromium"))
        self.addCleanup(browser.close)
        # Playwright's WebKit offline emulation also fails local FileReader
        # reads. Allow only in-memory blob URLs. No browser network requests.
        self.page = page = browser.new_page(offline=not webkit, service_workers="block")
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith("blob:") else route.abort())
        page.set_content(template.render(settings={}, templates=[old], default_signature_template_name="Demo"))
        page.add_style_tag(path=app / "static/styles.css")
        page.locator("details.template-editor > summary").click()
        self.forms = page.locator(".rich-template-form").all()
        self.assertEqual(len(self.forms), 3)

    def test_only_the_image_button_opens_a_file_chooser(self):
        choosers = []
        self.page.on("filechooser", lambda chooser: choosers.append(chooser))
        for form in self.forms:
            editor = form.locator(".rich-editor")
            before = len(choosers)
            editor.click()
            self.assertTrue(editor.evaluate("e => document.activeElement === e"))
            self.assertEqual(len(choosers), before)
            self.page.keyboard.insert_text("编辑")
            self.assertIn("编辑", editor.inner_text())
            with self.page.expect_file_chooser() as chooser:
                form.locator(".insert-image-button").click()
            chooser.value.set_files([])
            self.assertEqual(len(choosers), before + 1)

    def test_large_png_insertion_and_size_guard(self):
        from benchmarks.campaign_dataset import sample
        from hashlib import sha256
        form = self.forms[1]
        image = sample(478).images[0]
        picker = form.locator(".rich-image-input")
        picker.set_input_files(dict(name="large.png", mimeType="image/png", buffer=image))
        form.locator(".rich-editor img").wait_for(state="attached")
        self.assertTrue(form.get_by_text("编码后", exact=False).is_visible())
        html = form.locator(".rich-html-input").input_value()
        data = html.split("data:image/png;base64,", 1)[1].split('"', 1)[0]
        self.assertEqual(sha256(b64decode(data)).digest(), sha256(image).digest())
        alerts = []
        self.page.on("dialog", lambda dialog: (alerts.append(dialog.message), dialog.accept()))
        picker.set_input_files(dict(name="oversized.png", mimeType="image/png", buffer=image * 2))
        self.assertIn("5 MiB", alerts[0])
        self.assertEqual(form.locator(".rich-editor img").count(), 1)

    def test_single_line_text_is_unambiguously_html(self):
        text = "L'été & 中文 <QA> · {{ company }}"
        for form in self.forms:
            editor = form.locator(".rich-editor")
            editor.fill(text)
            # The server treats a string without HTML elements as unescaped plain text.
            self.assertEqual(form.locator(".rich-html-input").input_value(),
                             "<p>L'été &amp; 中文 &lt;QA&gt; · {{ company }}</p>")
            editor.fill("")
            self.assertEqual(form.locator(".rich-html-input").input_value(), editor.inner_html())

    def _choose_slow_image(self, replace=False):
        form = self.forms[0]
        editor = form.locator(".rich-editor")
        editor.fill("右")
        editor.press("Meta+ArrowLeft" if sys.platform == "darwin" else "Control+Home")
        self.page.keyboard.insert_text("左")
        if replace:
            editor.press("Shift+ArrowRight")
        self.page.on("dialog", lambda dialog: dialog.accept())
        form.evaluate("""form => {
            const read = FileReader.prototype.readAsDataURL;
            FileReader.prototype.readAsDataURL = function(file) {
                window.finishRead = (abort = false) => {
                    read.call(this, file);
                    if (abort) this.abort();
                };
            };
            form.addEventListener("submit", event => {
                window.allowed = !event.defaultPrevented;
                event.preventDefault();
            });
        }""")
        with self.page.expect_file_chooser() as chooser:
            form.locator(".insert-image-button").click()
        chooser.value.set_files({"name": "demo.png", "mimeType": "image/png", "buffer": b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQImWNgYGD4DwABBAEAHnOcQAAAAABJRU5ErkJggg==")})
        return form, editor

    def test_image_replacement_undo_and_redo_preserve_text_and_image_style(self):
        form, editor = self._choose_slow_image(replace=True)
        self.page.evaluate("finishRead()")
        self.assertEqual(editor.locator("img").get_attribute("alt"), "demo.png")
        self.assertEqual(editor.text_content(), "左")
        field = form.locator(".rich-html-input")
        inserted = field.input_value()
        self.assertIn("max-width: 100%", inserted)
        self.page.keyboard.press("Meta+z" if sys.platform == "darwin" else "Control+z")
        self.assertEqual(editor.inner_html(), "左右")
        self.assertEqual(field.input_value(), "<p>左右</p>")
        self.page.keyboard.press("Meta+Shift+z" if sys.platform == "darwin" else "Control+y")
        self.assertEqual(editor.inner_html(), inserted)
        self.assertEqual(field.input_value(), inserted)

    def test_pending_image_blocks_save_and_respects_a_new_selection(self):
        form, editor = self._choose_slow_image()
        save = form.locator("button[type=submit]")
        save.click()
        self.assertIs(self.page.evaluate("window.allowed"), False)
        editor.press("Meta+ArrowRight" if sys.platform == "darwin" else "Control+End")
        editor.press("Shift+ArrowLeft")
        self.page.evaluate("finishRead()")
        image = editor.locator("img")
        self.assertEqual(image.evaluate("e => e.previousSibling.textContent"), "左")
        self.assertEqual(editor.text_content(), "左右")
        self.assertEqual(self.page.evaluate("String(getSelection())"), "右")
        save.click()
        self.assertIs(self.page.evaluate("window.allowed"), True)
        self.assertIn("data:image/png", form.locator(".rich-html-input").input_value())

    def test_changed_body_keeps_new_edits_and_focus_after_image_read(self):
        form, editor = self._choose_slow_image()
        editor.fill("改后的正文")
        name = form.locator("input[name=name]")
        name.focus()
        self.page.evaluate("finishRead()")
        form.get_by_text("正文已更改", exact=False).wait_for()
        self.assertTrue(name.evaluate("e => document.activeElement === e"))
        self.assertEqual(editor.inner_html(), "改后的正文")
        form.locator("button[type=submit]").click()
        self.assertIs(self.page.evaluate("window.allowed"), True)

    def test_failed_read_does_not_block_saving_the_original_body(self):
        form, editor = self._choose_slow_image()
        self.page.evaluate("finishRead(true)")
        form.get_by_text("图片读取失败", exact=False).wait_for()
        self.assertEqual(editor.inner_html(), "左右")
        form.locator("button[type=submit]").click()
        self.assertIs(self.page.evaluate("window.allowed"), True)
