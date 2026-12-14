"""Exercise the integrated planner's browser-only preview with local responses."""
from importlib.util import find_spec
from pathlib import Path
import shutil
import unittest

from jinja2 import Environment, FileSystemLoader


@unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
class PlannerPreviewTests(unittest.TestCase):
    def test_exclusions_and_library_changes(self):
        from playwright.sync_api import sync_playwright

        templates = Path(__file__).resolve().parents[1] / "app/templates"
        template = Environment(loader=FileSystemLoader(templates)).get_template("planner.html")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(offline=True)
            page.set_content(template.render(settings={}, template_rows=[]))
            page.evaluate("""() => {
                window.replies = [];
                window.fetch = (_, {body}) => new Promise((resolve, reject) => {
                    const customer_library = body.get("customer_library");
                    replies.push(data => data
                        ? resolve({ok: true, json: () => ({ok: true, customer_library, ...data})})
                        : reject(new Error("test error")));
                });
            }""")
            run = page.locator("#run-planner")
            library = page.locator("#planner-library")
            result = page.locator("#planner-result")
            rows = page.locator("#planner-preview tbody tr")
            summary = dict(already_arranged=0, newly_queueable=21, excluded=9,
                           no_compatible_unused_template=1, company_48h_cooldown=2,
                           recipient_7d_cooldown=3, source_success_locked=1)
            plan = dict(summary=summary, planned=[{"company": "Sample"}] * 21)
            run.click()
            page.evaluate("data => replies[0](data)", plan)
            for text in ("公司 48 小时冷却 2 家", "主收件人 7 天冷却 3 家", "来源锁定 1 家",
                         "其他排除 2 家", "预览前 20 家"):
                self.assertIn(text, result.inner_text())
            self.assertEqual(rows.count(), 20)

            library.select_option("dealer")
            self.assertTrue(result.is_hidden())
            self.assertEqual(rows.count(), 0)
            run.click()
            library.select_option("terminal")
            run.click(timeout=2000)
            page.evaluate("data => replies[1](data)", plan)
            self.assertTrue(run.is_disabled())
            self.assertEqual(rows.count(), 0)
            library.select_option("dealer")
            run.click(timeout=2000)
            empty = dict(summary=dict.fromkeys(summary, 0), planned=[])
            page.evaluate("data => replies[3](data)", empty)
            page.evaluate("() => replies[2](null)")
            self.assertIn("代理库", result.inner_text())
            self.assertIn("新可入队 0 家", result.inner_text())
            self.assertNotIn("预览前", result.inner_text())
            self.assertEqual(rows.count(), 0)
            self.assertTrue(run.is_enabled())
            run.click()
            page.evaluate("() => replies[4](null)")
            self.assertIn("计划器失败：test error", result.inner_text())
            self.assertTrue(run.is_enabled())
            browser.close()
