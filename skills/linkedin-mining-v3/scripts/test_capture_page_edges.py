"""Exercise adjacent page checks with offline, synthetic cards."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("append_linkedin_raw_capture_page.py")


class PageEdgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "task_manifest.json").write_text('{"source_target":"demo","network_scope":["F"]}')
        (self.root / "workflow_state.json").write_text("{}")
        self.links = self.root / "source_profile_links.jsonl"

    def append(self, page, slugs, names, *, repeated=False):
        cards = [
            dict(name=name, identity="Demo", page_intro="Synthetic", relationship_degree="1st",
                 linkedin_profile="https://www.linkedin.com/in/" + slug)
            for slug, name in zip(slugs, names, strict=True)
        ]
        payload = dict(page=page, cards=cards, source_url="https://example.test/search", next_visible=True)
        result = subprocess.run([sys.executable, "-B", SCRIPT, self.root], input=json.dumps(payload),
                                text=True, capture_output=True)
        if repeated:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("repeated first/last signature", result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_edges_include_cards_already_in_the_master(self):
        self.append(1, ["a", "b"], ["First", "Last"])
        self.append(2, ["b", "c"], ["First", "Last"])
        self.assertEqual(len(self.links.read_bytes().splitlines()), 4)
        self.assertEqual(len((self.root / "contacts_master.jsonl").read_bytes().splitlines()), 3)
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.append(3, ["B/?ref=1", "d", "C/#bio"], ["Renamed", "Middle", "Changed"], repeated=True)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)
        self.append(3, ["c", "b"], ["First", "Last"])

    def test_incomplete_or_misplaced_evidence_keeps_name_check(self):
        self.append(1, ["a", "b", "c"], ["First", "Middle", "Last"])
        first, middle, last = map(json.loads, self.links.read_bytes().splitlines())
        for rows in ([first, last], [first, dict(middle, linkedin_profile=""), last],
                     [first, middle, last, dict(middle, source_page="2")]):
            with self.subTest(rows=rows):
                self.links.write_text("".join(json.dumps(row) + "\n" for row in rows))
                self.append(2, ["x", "y"], ["First", "Last"], repeated=True)
        self.links.unlink()
        self.append(2, ["x", "y"], ["First", "Last"], repeated=True)


if __name__ == "__main__":
    unittest.main()
