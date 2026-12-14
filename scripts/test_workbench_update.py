"""Offline Windows package preflight and upgrade checks using synthetic trees."""
from contextlib import closing
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "skills/workbench-first-run-check/scripts/preflight_check.py"
SHELL = shutil.which("pwsh") or shutil.which("powershell")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class WorkbenchUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.package = self.root / "package"
        self.target = self.root / "installed"
        self.skills = self.root / "installed-skills"
        for name in ("VERSION", "requirements.txt", "start.cmd", "app/main.py", "app/services/delivery_guard.py"):
            write(self.package / name, "5.05" if name == "VERSION" else "synthetic")
        for marker in (ROOT / "skills").glob("*/SKILL.md"):
            write(self.package / "skills" / marker.parent.name / "SKILL.md", "synthetic")
        self.tool = Path("linkedin-mining-v3/scripts/sync_linkedin_capture_to_staging.py")
        write(self.package / "skills" / self.tool, "new")
        shutil.copytree(self.package, self.target)
        shutil.copytree(self.package / "skills", self.skills)
        write(self.target / ".env", "DRY_RUN_EMAIL=true")
        write(self.target / ".venv/marker", "operator")
        write(self.target / "data/.secret_key", "operator")
        db = sqlite3.connect(self.target / "data/workbench.db")
        try:
            db.executescript("""
                CREATE TABLE sender_accounts(email, smtp_host, smtp_username, password_env, smtp_password_encrypted, is_active);
                INSERT INTO sender_accounts VALUES ('sender@example.test','smtp.invalid','synthetic','','fake',1);
                CREATE TABLE app_settings(key, value);
                INSERT INTO app_settings VALUES ('email_signature_config',
                  '{"sender_name":"Test","company_name":"Synthetic","default_email":"sender@example.test"}');
            """)
        finally:
            db.close()

    def check(self, package=None, *, db_env=None, extra_args=()):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        for key in ("DATABASE_URL", "WORKBENCH_DATA_DIR"):
            env.pop(key, None)
        env.update(db_env or {})
        result = subprocess.run(
            [sys.executable, CHECK, "--no-default-locations", "--installation", self.target,
             "--package-dir", package or self.package, "--skills-root", self.skills, "--json", *extra_args],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8",
            env=env,
        )
        self.assertIn(result.returncode, (0, 2, 3), result.stderr)
        return json.loads(result.stdout)

    def test_relocated_database_and_special_characters(self):
        configured = self.target / "运营 #3 %20" / "workbench.db"
        configured.parent.mkdir()
        original = self.target / "data/workbench.db"
        original.rename(configured)
        write(self.target / ".env", 'WORKBENCH_DATA_DIR="./运营 #3 %20"')
        before = configured.read_bytes()
        self.assertEqual(self.check()["workbench_setup"], "READY")
        self.assertEqual(configured.read_bytes(), before)
        configured.rename(original)
        self.assertEqual(self.check()["workbench_setup"], "NEEDS_SETUP")
        self.assertFalse(configured.exists())

    def test_path_comments_do_not_change_the_selected_installation(self):
        for line in ("DATABASE_URL=sqlite:///data/workbench.db # test migrated",
                     'workbench_data_dir="./data" # test archive'):
            with self.subTest(line=line):
                write(self.target / ".env", line)
                result = self.check()
                self.assertEqual(result["install_mode"], "current")
                self.assertEqual(result["workbench_setup"], "READY")

    def test_database_url_precedes_data_directory_without_fallback(self):
        write(self.target / ".env", "DATABASE_URL=sqlite:///./missing.db\nWORKBENCH_DATA_DIR=./data")
        result = self.check()
        self.assertEqual(result["sender"]["status"], "FAIL")
        self.assertEqual(result["signature"]["status"], "FAIL")
        self.assertFalse((self.target / "missing.db").exists())
        original = self.target / "data/workbench.db"
        override = {"DATABASE_URL": f"sqlite:///{original.as_posix()}", "WORKBENCH_DATA_DIR": "./other"}
        self.assertEqual(self.check(db_env=override)["workbench_setup"], "READY")
        write(self.target / ".env", "WORKBENCH_DATA_DIR=./data")
        self.assertEqual(self.check(db_env={"WORKBENCH_DATA_DIR": "./other"})["workbench_setup"], "NEEDS_SETUP")

    def test_unconfigured_database_is_not_inferred_from_other_files(self):
        original = self.target / "data/workbench.db"
        original.rename(original.with_name("workbench_prod.db"))
        self.assertEqual(self.check()["workbench_setup"], "NEEDS_SETUP")

    def test_batch_planner_opens_the_selected_database_read_only(self):
        script = ROOT / "skills/workbench-batch-planner/scripts/plan_batch.py"
        connect_ro = runpy.run_path(str(script))["connect_ro"]
        selected = self.target / "data/workbench.db#2.sqlite"
        with closing(sqlite3.connect(selected)) as db:
            db.execute("PRAGMA user_version=2")
        with closing(connect_ro(selected)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                db.execute("PRAGMA user_version=3")

    def test_installation_discovery_does_not_hide_latest_or_contest(self):
        second = self.root / "other"
        shutil.copytree(self.target, second)
        for folder in ("latest", "Contest"):
            with self.subTest(folder=folder):
                (self.target / folder).mkdir()
                shutil.copyfile(self.target / "data/workbench.db", self.target / folder / "workbench.db")
                write(self.target / ".env", f"DATABASE_URL=sqlite:///./{folder}/workbench.db")
                self.assertEqual(self.check()["install_mode"], "current")
                multiple = self.check(extra_args=("--installation", second))
                self.assertEqual(multiple["install_mode"], "blocked")
                self.assertEqual(len(multiple["active_installations"]), 2)

    def test_test_workspace_filter_uses_the_configured_database(self):
        (self.target / "testing").mkdir()
        shutil.copyfile(self.target / "data/workbench.db", self.target / "testing/workbench.db")
        write(self.target / ".env", "WORKBENCH_DATA_DIR=./testing")
        self.assertEqual(self.check()["active_installations"], [])
        included = self.check(extra_args=("--include-test",))
        self.assertEqual(included["active_installations"][0]["role"], "test")
        self.assertEqual(included["workbench_setup"], "READY")
        explicit = self.check(db_env={"DATABASE_URL": "sqlite:///./data/workbench.db"})
        self.assertEqual(explicit["install_mode"], "current")
        for name in ("data/workbench_test.db", "testing/workbench.db", r"test\workbench.db"):
            with self.subTest(name=name):
                write(self.target / ".env", f"DATABASE_URL=sqlite:///./{name}")
                self.assertEqual(self.check()["active_installations"], [])

    def edit_fixture(self, sql):
        db = sqlite3.connect(self.target / "data/workbench.db")
        try:
            db.executescript(sql)
        finally:
            db.close()

    def test_disabled_signature_overrides_personalized_settings_and_template(self):
        self.edit_fixture("""
            UPDATE app_settings SET value='{"enabled":false,"sender_name":"Team",
                "company_name":"Synthetic","default_email":"team@example.test"}';
            CREATE TABLE email_templates(template_type, is_active, body_html, body_text, updated_at);
            INSERT INTO email_templates VALUES ('signature', 1, '<p>Team, Synthetic</p>', 'Team', 1);
        """)
        result = self.check()
        self.assertEqual(result["workbench_setup"], "NEEDS_SETUP")
        self.assertEqual(result["signature"]["status"], "FAIL")

    def test_latest_active_static_signature_overrides_placeholder_defaults(self):
        self.edit_fixture("""
            UPDATE app_settings SET value='{"enabled":true,"sender_name":"Your Name"}';
            CREATE TABLE email_templates(template_type, is_active, body_html, body_text, updated_at);
            INSERT INTO email_templates VALUES
                ('signature', 1, '<p>Your Name</p>', NULL, 1),
                ('signature', 1, '<p>Team, Synthetic</p>', 'Team', 3),
                ('signature', 0, '<p>Your Company</p>', NULL, 4),
                ('first_touch', 1, '<p>Your Name</p>', NULL, 5);
        """)
        self.assertEqual(self.check()["workbench_setup"], "READY")
        self.edit_fixture("""
            UPDATE app_settings SET value='{"sender_name":"Team","company_name":"Synthetic",
                "default_email":"team@example.test"}';
            UPDATE email_templates SET body_html='<p>Another team</p>' WHERE updated_at=1;
            UPDATE email_templates SET body_html='<p>YOUR&nbsp;<b>NAME</b></p>' WHERE updated_at=3;
        """)
        self.assertEqual(self.check()["signature"]["status"], "FAIL")
        self.edit_fixture("UPDATE email_templates SET body_html='<p><br></p>' WHERE updated_at=3")
        self.assertEqual(self.check()["signature"]["status"], "FAIL")
        self.edit_fixture("UPDATE email_templates SET body_html='Team', body_text='sender@example.com' WHERE updated_at=3")
        self.assertEqual(self.check()["signature"]["status"], "FAIL")
        self.edit_fixture("""
            UPDATE email_templates SET body_html='<a href="mailto:sender@example.com">Team</a>',
                body_text='Team' WHERE updated_at=3;
        """)
        self.assertEqual(self.check()["signature"]["status"], "FAIL")

    def test_legacy_signature_tables_and_dynamic_template_require_valid_settings(self):
        self.edit_fixture("""
            ALTER TABLE app_settings RENAME TO appsetting;
            CREATE TABLE emailtemplate(template_type, is_active, body_html);
            INSERT INTO emailtemplate VALUES ('signature', 1, '<p>{{ sender_name }}</p>');
        """)
        self.assertEqual(self.check()["signature"]["status"], "PASS")
        self.edit_fixture("DELETE FROM appsetting")
        self.assertEqual(self.check()["signature"]["status"], "FAIL")
        self.edit_fixture("UPDATE emailtemplate SET body_html='<p>Synthetic team</p>'")
        self.assertEqual(self.check()["signature"]["status"], "PASS")
        self.edit_fixture("UPDATE emailtemplate SET is_active=0")
        self.assertEqual(self.check()["signature"]["status"], "FAIL")

    def test_matching_version_distinguishes_local_edits_and_missing_program(self):
        self.assertEqual(self.check()["workbench_setup"], "READY")
        write(self.target / "app/main.py", "local edit")
        changed = self.check()
        self.assertEqual(changed["install_mode"], "blocked")
        self.assertEqual(changed["app_files"]["different"], ["main.py"])
        (self.target / "app/services/delivery_guard.py").unlink()
        incomplete = self.check()
        self.assertEqual(incomplete["install_mode"], "upgrade")
        self.assertEqual(incomplete["workbench_setup"], "NEEDS_SETUP")
        self.assertIn("services/delivery_guard.py", incomplete["app_files"]["missing"])
        self.assertEqual((self.target / "app/main.py").read_text(), "local edit")

    def test_unrelated_skills_are_not_treated_as_a_workbench_bundle(self):
        write(self.root / "skills/private-tool/SKILL.md", "not bundled")
        result = self.check(self.root)
        self.assertEqual(result["workbench_setup"], "NEEDS_SETUP")
        self.assertIn("--package-dir", result["next_action"])
        self.assertEqual(result["skills"]["missing"], [])
        self.assertFalse(result["app_files"]["compared"])
        self.assertFalse(self.check(self.target)["app_files"]["compared"])

    def test_check_uses_bundled_skill_names_and_files(self):
        self.assertEqual(self.check()["skills"]["status"], "PASS")
        write(self.skills / self.tool, "stale")
        self.assertEqual(self.check()["skills"]["different"], [self.tool.as_posix()])
        (self.skills / self.tool).unlink()
        self.assertEqual(self.check()["skills"]["missing"], [self.tool.as_posix()])
        write(self.skills / "workbench-batch-planner copy/SKILL.md", "duplicate")
        self.assertEqual(self.check()["install_mode"], "blocked")

    @unittest.skipUnless(SHELL, "PowerShell required for installer integration")
    def test_preview_then_install_preserves_operator_data(self):
        def run(script, source, target, *switches):
            subprocess.run(
                [SHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                 ROOT / "scripts" / script, "-SourceRoot", source, "-TargetRoot", target, *switches],
                cwd=self.root, check=True, capture_output=True,
                env={**os.environ, "POWERSHELL_TELEMETRY_OPTOUT": "1", "POWERSHELL_UPDATECHECK": "Off"},
            )

        (self.target / "app/services/delivery_guard.py").unlink()
        write(self.skills / self.tool, "previous")
        write(self.package / ".env", "different")
        write(self.package / "data/workbench.db", "different")
        protected = [self.target / name for name in (".env", ".venv/marker", "data/.secret_key", "data/workbench.db")]
        before = [path.read_bytes() for path in protected]
        update = ("update_existing_workbench.ps1", self.package, self.target)
        install = ("install_workbench_skills.ps1", self.package / "skills", self.skills)
        run(*update)
        run(*install)
        self.assertFalse((self.target / "code_backups").exists())
        self.assertFalse((self.target / "app/services/delivery_guard.py").exists())
        self.assertEqual((self.skills / self.tool).read_text(), "previous")
        run(*install, "-Apply", "-Yes")
        self.assertEqual(self.check()["install_mode"], "upgrade")
        run(*update, "-Apply", "-Yes")
        updated = self.check()
        self.assertEqual(updated["workbench_setup"], "READY")
        self.assertEqual(updated["app_files"], {"compared": True, "missing": [], "different": []})
        self.assertEqual([path.read_bytes() for path in protected], before)


if __name__ == "__main__":
    unittest.main()
