"""Offline tests for the desktop core updater, with synthetic release metadata."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import BadZipFile, ZipFile, ZipInfo

import desktop_updates as updates


def published(version, **fields):
    asset = dict(name=f"Workbench-Core-{version}.zip", state="uploaded",
                 digest="sha256:" + "a" * 64, browser_download_url=updates.Release(version, "").url)
    return dict(tag_name="v" + version, draft=False, prerelease=False, assets=[asset]) | fields


def core(changes=None):
    files = {"VERSION": "6.1", "requirements.txt": "demo==1\n",
             "app/version.py": 'APP_VERSION = "6.1"\n', "app/main.py": 'raise AssertionError("never execute")',
             "app/__init__.py": "", "app/services/__init__.py": "", "app/templates/_nav.html": "",
             "app/config.py": "", "app/templates/index.html": "demo", "app/static/styles.css": "",
             "templates/follow_up.html": "demo"}
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for name, content in (files | (changes or {})).items():
            if content is not None:
                archive.writestr(name, content)
    # ZipFile normalizes backslashes on Windows. Preserve the malformed input on disk.
    data = buf.getvalue()
    if changes and "app\\demo.py" in changes:
        data = data.replace(b"app/demo.py", b"app\\demo.py")
    return data


class DesktopUpdates(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.bundled = root / "bundled"
        self.bundled.mkdir()
        (self.bundled / "VERSION").write_bytes(b"6.0\n")
        (self.bundled / "requirements.txt").write_bytes(b"demo==1\n")
        self.versions = root / "versions"
        self.versions.mkdir()
        self.fetch = self.enterContext(patch.object(updates, "_fetch"))

    def stage(self, payload, version="6.1"):
        self.fetch.return_value = payload
        release = updates.Release(version, hashlib.sha256(payload).hexdigest())
        return updates.stage(release, self.versions, self.bundled)

    def test_latest_numeric_stable_same_major_desktop_release(self):
        self.fetch.return_value = json.dumps([
            published("6.11", prerelease=True), published("6.12", draft=True), published("6.10-linux-dot.1"),
            published("7.0"), published("6.13", assets=[]), published("6.10.1"),
            published("6.10"), published("6.2"), published("6.0.1"),
        ])
        self.assertEqual(updates.check("6.0"), updates.Release("6.10.1", "a" * 64))
        self.assertIsNone(updates.check("6.10.1"))
        self.fetch.return_value = json.dumps([published("6.0.0")])
        self.assertIsNone(updates.check("6.0"))

    def test_reject_missing_digest_or_foreign_asset(self):
        for change in [{"digest": None}, {"digest": "sha256:bad"}, {"browser_download_url": "https://example.org"}]:
            release = published("6.1")
            release["assets"][0].update(change)
            self.fetch.return_value = json.dumps([release])
            with self.subTest(change=change), self.assertRaises(ValueError):
                updates.check("6.0")

    def test_atomic_install_never_overwrites_cache(self):
        path = self.stage(core())
        self.assertEqual(path, self.versions / "6.1")
        self.assertEqual((path / "VERSION").read_text(), "6.1")
        self.assertEqual((self.bundled / "VERSION").read_bytes(), b"6.0\n")
        (path / "VERSION").write_bytes(b"cached")
        with self.assertRaises(FileExistsError):
            self.stage(core())
        self.assertEqual((path / "VERSION").read_bytes(), b"cached")

    def test_bad_archive_is_not_activated(self):
        link = ZipInfo("app/link.py")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for changes in [
            {"../test": ""}, {"/app/test.py": ""}, {"app\\demo.py": ""}, {"app/CON.py": ""},
            {"app/Test.py": "", "app/test.py": ""}, {link: "../app/main.py"},
            {".env": "demo"}, {"data/workbench.db": "demo"}, {"desktop.py": ""}, {"app/x.py": "def"},
            {"requirements.txt": "demo==2"}, {"VERSION": "6.2"}, {"app/version.py": "APP_VERSION='6.2'"},
            {"app/config.py": None}, {"app/__init__.py": None},
        ]:
            with self.subTest(files=list(changes)), self.assertRaises((ValueError, SyntaxError)):
                self.stage(core(changes))
            self.assertEqual(list(self.versions.iterdir()), [])
        with self.assertRaises(BadZipFile):
            self.stage(b"not a zip")
        self.assertEqual(list(self.versions.iterdir()), [])

    def test_download_failure_or_mismatched_digest(self):
        release = updates.Release("6.1", "b" * 64)
        self.fetch.return_value = core()
        with self.assertRaises(ValueError):
            updates.stage(release, self.versions, self.bundled)
        self.fetch.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            updates.stage(release, self.versions, self.bundled)
        self.assertEqual(list(self.versions.iterdir()), [])

    def test_wrong_version_rejected_before_download(self):
        for version in ["5.9", "6.0.0", "7.0", "6.1/../data"]:
            with self.subTest(version=version), self.assertRaises(ValueError):
                self.stage(core(), version)
        self.fetch.assert_not_called()

    def test_redirect_must_stay_on_github_https(self):
        for url in ("https://github.com.invalid/file", "http://github.com/file"):
            with self.assertRaises(ValueError):
                updates._GitHubRedirects().redirect_request(None, None, 302, "", {}, url)


if __name__ == "__main__":
    unittest.main()
