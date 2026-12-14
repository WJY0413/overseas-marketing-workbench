"""Check the two local LinkedIn views against a synthetic SQLite library."""
import json
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app.services.linkedin_connections import confirmed_page, master_library_page
from app.services.linkedin_master_seed import _create_schema


class LinkedInSearchTests(unittest.TestCase):
    def test_source_search_preserves_confirmed_scope_and_pagination(self):
        with tempfile.TemporaryDirectory() as folder:
            library = Path(folder) / "sample.sqlite"
            source = "样本 + Channel & A"
            with closing(sqlite3.connect(library)) as db:
                _create_schema(db)
                for index in range(13):
                    key = f"sample-{index:02}"
                    raw = {"identity": "Test role", "outreach_status": "connected" if index < 12 else ""}
                    if index == 0:
                        raw["source_target"] = source
                    db.execute(
                        "INSERT INTO people(person_id,display_name,normalized_name,canonical_source_record_id,"
                        "source_record_count,source_route_count,canonical_json,created_at,updated_at) "
                        "VALUES (?,?,?,?,1,0,'{}','','')", (key, key, key, key))
                    db.execute(
                        "INSERT INTO person_source_records(source_record_id,person_id,input_path,source_line_no,"
                        "source_target,raw_name,normalized_name,raw_json,record_sha256,created_at) "
                        "VALUES (?,?,'fixture',?,?,?,?,?,'','')",
                        (key, key, index, "Other" if index in (0, 11) else source, key, key, json.dumps(raw)))
                db.commit()

            self.assertEqual(master_library_page(library, query=source)["total"], 12)
            first = confirmed_page(library, query=source.lower())
            second = confirmed_page(library, query=source, page=2)
            self.assertEqual((first["total"], first["page_count"]), (11, 2))
            self.assertEqual([r["source_record_id"] for r in first["records"] + second["records"]],
                             [f"sample-{i:02}" for i in range(11)])
            self.assertEqual(confirmed_page(library, query="Test role")["total"], 12)

    @unittest.skipUnless(shutil.which("chromium") and find_spec("playwright"), "Optional offline Chromium test")
    def test_pending_filters_cannot_confirm_the_previous_batch_after_back(self):
        from jinja2 import Environment, FileSystemLoader
        from playwright.sync_api import sync_playwright

        templates = Path(__file__).resolve().parents[1] / "app/templates"
        template = Environment(loader=FileSystemLoader(templates), autoescape=True).get_template("linkedin_connections.html")
        posts = []

        def respond(route):
            url = urlsplit(route.request.url)
            if url.path == "/linkedin-connections/confirm" and route.request.method == "POST":
                posts.append(parse_qs(route.request.post_data))
                return route.fulfill(status=400, json={"ok": False, "error": "Offline fixture"})
            if url.path != "/linkedin-connections" or route.request.method != "GET":
                return route.abort()
            params = parse_qs(url.query)
            query = params.get("query", [""])[0]
            return route.fulfill(content_type="text/html; charset=utf-8", body=template.render(
                query=query, batch_size=int(params.get("batch_size", ["10"])[0]), metrics={"people": 0},
                linkedin_library={"token": "local"}, candidates=[{"source_record_id": query or "all"}],
                confirmed_page_count=1, confirmed=[],
            ))

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(offline=True, service_workers="block")
            page.route("**/*", respond)
            page.goto("https://fixture.invalid/linkedin-connections?query=First")
            query = page.locator("#candidate-query")
            batch = page.locator("#confirm-batch")
            size = page.locator("select[name=batch_size]")
            query.fill(" first ")
            self.assertTrue(batch.is_enabled())
            size.select_option("20")
            self.assertTrue(batch.is_disabled())
            size.select_option("10")
            query.fill("样本 + B")
            self.assertTrue(batch.is_disabled())
            self.assertTrue(page.locator(".single-confirm").is_enabled())
            page.get_by_role("button", name="刷新列表").click()
            self.assertTrue(batch.is_enabled())
            page.go_back()
            self.assertEqual(query.input_value(), "样本 + B")
            self.assertTrue(batch.is_disabled())
            self.assertTrue(page.locator("#batch-filter-warning").is_visible())
            query.fill("First")
            batch.click()
            page.get_by_text("Offline fixture").wait_for(timeout=3000)
            self.assertEqual(posts, [{"batch_size": ["10"], "source_record_ids": ["First"]}])
            browser.close()
