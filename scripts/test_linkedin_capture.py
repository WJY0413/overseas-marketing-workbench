"""Exercise the bundled LinkedIn entry points on synthetic databases without a browser."""
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "skills" / "linkedin-mining-v3" / "scripts"


class BundledCaptureTests(unittest.TestCase):
    def test_greeting_updates_use_the_selected_draft_library(self):
        script = ROOT / "skills/linkedin-greeting-workflow/scripts/sync_greeting_drafts_to_master.py"
        create_master = runpy.run_path(str(ROOT / "app/services/linkedin_master_seed.py"))["_create_schema"]
        with tempfile.TemporaryDirectory() as tmp:
            master = Path(tmp) / "master.sqlite"
            with closing(sqlite3.connect(master)) as db:
                create_master(db)
            # Each import updates the same subject. Both special names have an existing neighbor.
            for filename, label in (("ready drafts.sqlite", "neighbor"), ("ready%20drafts.sqlite", "literal"),
                                    ("ready drafts.sqlite#2.sqlite", "hash")):
                with self.subTest(filename=filename):
                    source = Path(tmp) / filename
                    with closing(sqlite3.connect(source)) as db:
                        db.execute("CREATE TABLE linkedin_greeting_draft(subject_id, linkedin_profile, person_name, "
                                   "role_text, company_name, greeting_draft, greeting_status)")
                        db.execute("INSERT INTO linkedin_greeting_draft VALUES ('one', ?, ?, 'Role', 'Synthetic', "
                                   "'Synthetic greeting for offline testing', 'draft_ready')",
                                   ("https://www.linkedin.com/in/synthetic-fixture", label))
                        db.commit()
                    before = source.read_bytes()
                    subprocess.run([sys.executable, script, "--draft-library", source, "--master", master],
                                   check=True, capture_output=True)
                    self.assertEqual(source.read_bytes(), before)
                    with closing(sqlite3.connect(master)) as db:
                        rows = db.execute("SELECT display_name, raw_name FROM people "
                                          "JOIN person_source_records USING (person_id)").fetchall()
                    self.assertEqual(rows, [(label, label)])

    def test_validator_reads_the_selected_staging_database(self):
        initialize = runpy.run_path(str(TOOLS / "sync_linkedin_capture_to_staging.py"))["initialize_database"]
        with tempfile.TemporaryDirectory() as tmp:
            selected = Path(tmp) / "stage%20copy.sqlite"
            neighbor = Path(tmp) / "stage copy.sqlite"
            for path in (selected, neighbor):
                with closing(sqlite3.connect(path)) as db:
                    initialize(db)
                    if path == selected:
                        db.execute("INSERT INTO capture_run VALUES ('r','task','test','source','[]',"
                                   "'complete','done','2026-01-01','2026-01-01')")
                    db.commit()
            before = [path.read_bytes() for path in (selected, neighbor)]
            result = subprocess.run([sys.executable, TOOLS / "validate_linkedin_mining_staging.py", selected],
                                    capture_output=True, text=True, encoding="utf-8", check=True)
            self.assertEqual(json.loads(result.stdout)["runs"], 1)
            self.assertEqual([path.read_bytes() for path in (selected, neighbor)], before)

    def test_page_variants_preserve_source_rows_and_stage_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "capture"
            (task / "raw_pages").mkdir(parents=True)
            source = "https://example.test/search"
            manifest = dict(source_target="Test", source_url=source, network_scope=["F"])
            (task / "task_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (task / "workflow_state.json").write_text("{}", encoding="utf-8")
            database = Path(tmp) / "stage.sqlite"

            def run(filename, *args, data=None):
                result = subprocess.run([sys.executable, TOOLS / filename, task, *args],
                                        input=data, text=True, encoding="utf-8", capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            for page, names in enumerate([["one", "two"], ["two/#intro", "three"]], 1):
                cards = [dict(name=name.split("/")[0], identity="Example", relationship_degree="1st",
                              page_intro="Test\u2028card\u2029detail", location="London, United Kingdom",
                              linkedin_profile="https://www.linkedin.com/in/" + name) for name in names]
                payload = dict(page=page, cards=cards, source_url=source, next_visible=True)
                run("append_linkedin_raw_capture_page.py", data=json.dumps(payload))

            for _ in range(2):
                summary = json.loads(run("sync_linkedin_capture_to_staging.py", "--db", database))
                self.assertEqual((summary["candidates"], summary["direct_links"], summary["duplicate_reviews"]),
                                 (3, 4, 1))
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM candidate").fetchone()[0], 3)
                self.assertEqual(db.execute("SELECT count(*) FROM profile_ledger").fetchone()[0], 4)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            raw = (task / "raw_pages" / "page_002.txt").read_text(encoding="utf-8")
            self.assertIn("https://www.linkedin.com/in/two/#intro", raw)
