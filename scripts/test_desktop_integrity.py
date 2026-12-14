"""Check launch files without opening a window or touching user data."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import desktop
import desktop_updates
from test_desktop_updates import core


class FileChecks(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.home / "program"
        self.root.mkdir()
        for name, data in {"VERSION": "6.0", "requirements.txt": "demo==1\n",
                           "app/main.py": "pass", "desktop_updates.py": "pass",
                           "app/templates/index.html": "demo", "app/static/styles.css": "",
                           "templates/demo.html": "hello", ".env.example": "DRY_RUN_EMAIL=true"}.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.encode())
        hashes = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(self.root).as_posix()}\n"
                         for p in desktop.program_files(self.root))
        (self.root / desktop.MANIFEST).write_text(hashes, encoding="utf-8")

    def test_normal_workspace_changes_do_not_block_launch(self):
        for name in (".env", "data/workbench.db", "data/.secret_key", "desktop.log", "backups/demo"):
            p = self.root / name
            p.parent.mkdir(exist_ok=True)
            p.write_text("example")
        desktop.verify_program(self.root)

    def test_edits_and_deletions_report_the_file(self):
        for file in list(desktop.program_files(self.root)):
            data = file.read_bytes()
            with self.subTest(name=file.name):
                file.write_bytes(data + b"edited")
                with self.assertRaisesRegex(desktop.ProgramChanged, file.name):
                    desktop.verify_program(self.root)
                file.unlink()
                with self.assertRaisesRegex(desktop.ProgramChanged, file.name):
                    desktop.verify_program(self.root)
                file.write_bytes(data)
        desktop.verify_program(self.root)

    def test_added_code_is_detected(self):
        (self.root / "app/additional.py").write_text("pass")
        with self.assertRaisesRegex(desktop.ProgramChanged, "additional.py"):
            desktop.verify_program(self.root)

    def test_pending_and_active_changes_are_detected_before_import(self):
        archive = core()
        release = desktop_updates.Release("6.1", hashlib.sha256(archive).hexdigest())
        with patch.object(desktop_updates, "_fetch", return_value=archive):
            candidate = desktop_updates.stage(release, self.home / "versions", self.root)
        with patch.object(desktop, "BUNDLED", self.root):
            desktop.write_marker(self.home / "pending", "6.1")
            self.assertEqual(desktop.select_core(self.home), (candidate, True))
            (candidate / "app/main.py").write_text("pass")
            for marker in ("pending", "active"):
                desktop.write_marker(self.home / marker, "6.1")
                with self.assertRaisesRegex(desktop.ProgramChanged, "main.py"):
                    desktop.select_core(self.home)
