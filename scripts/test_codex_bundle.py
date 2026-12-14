"""Use disposable user profiles and no real Codex settings."""
import os
import sqlite3
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing

import codex_tools
import workbench_mcp


class CodexTools(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.backup = self.home / "backup"

    def test_bundled_skills_update_and_backup(self):
        self.assertEqual(len(codex_tools.skills()), 10)
        codex_tools.install_skills(self.home, self.backup)
        self.assertFalse(list(codex_tools.differences(self.home)))
        file = self.home / "skills/workbench-send-mail/SKILL.md"
        file.write_text("custom")
        codex_tools.install_skills(self.home, self.backup)
        self.assertEqual((self.backup / "workbench-send-mail/SKILL.md").read_text(), "custom")
        self.assertFalse(list(codex_tools.differences(self.home)))

    def test_mcp_config_preserved(self):
        file = self.home / "config.toml"
        old = b'# existing\n[mcp_servers.other]\ncommand = "other"\n'
        file.write_bytes(old)
        codex_tools.register_mcp(self.home, self.backup)
        result = file.read_bytes()
        codex_tools.register_mcp(self.home, self.backup)
        self.assertEqual(result, file.read_bytes())
        self.assertEqual((self.backup / "config.toml").read_bytes(), old)
        self.assertEqual(len(tomllib.loads(result.decode())["mcp_servers"]), 2)
        file.write_text('[mcp_servers.workbench-local]\ncommand = "custom"')
        with self.assertRaises(ValueError):
            codex_tools.register_mcp(self.home, self.backup)
        self.assertIn("custom", file.read_text())

    def test_mcp_aggregates_only(self):
        from app.config import Settings
        folder = self.home / "Workbench"
        folder.mkdir()
        db = folder / "sample.sqlite"
        with closing(sqlite3.connect(db)) as conn:
            conn.executescript("""CREATE TABLE activity_records(source_system,smtp_status,subject);
            INSERT INTO activity_records VALUES('bd_email_workbench','sent','private');
            CREATE TABLE email_drafts(status); INSERT INTO email_drafts VALUES('queued');""")
        raw = db.read_bytes()
        self.addCleanup(os.chdir, os.getcwd())
        with patch.dict(os.environ, LOCALAPPDATA=str(self.home)), patch("app.config.get_settings",return_value=Settings(database_url="sqlite:///sample.sqlite")):
            self.assertEqual(workbench_mcp.counts("workbench_history"), {"sent":1})
            self.assertEqual(workbench_mcp.counts("workbench_queue"), {"queued":1})
        self.assertEqual(raw, db.read_bytes())
        self.assertIn("error",workbench_mcp.dispatch({"method":"tools/call","params":{"name":"send"}}))
