"""tools/check_links.py finds a relative Markdown link with no target or no such heading, and this repo has none."""

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


class TestCheckLinks(unittest.TestCase):
    def test_finds_missing_targets_and_skips_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs/a.md").write_text(
                "[ok](b.md) [gone](missing.md#x) [web](https://example.com/x) [top](#here) ![img](pic.png)\n"
                "```\n[in code](nope.md)\n```\n## Here\n")
            (root / "docs/b.md").write_text("fine\n")
            done = run("python3", str(REPO / "tools/check_links.py"), tmp)
            self.assertEqual(done.returncode, 3)
            self.assertEqual(sorted(done.stdout.splitlines()), ["docs/a.md:1: missing.md#x", "docs/a.md:1: pic.png"])

    def test_finds_anchors_that_match_no_heading(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.md").write_text(
                "# Top\n## The `gate`: one [step](b.md) (v2.0)\n## Twice\n## Twice\n<a id=\"by-hand\"></a>\n"
                "[1](#top) [2](#the-gate-one-step-v20) [3](#twice-1) [4](#by-hand) [5](b.md#real_name--x) [6](run.sh#L3)\n"
                "[7](#gone) [8](b.md#in-code) [9](#twice-2) [10](b.md#in-tildes)\n")
            (root / "b.md").write_text("## Real_name & x\n```\n## In code\n```\n~~~\n## In tildes\n~~~\n")
            (root / "run.sh").write_text("true\n")
            done = run("python3", str(REPO / "tools/check_links.py"), tmp)
            self.assertEqual(done.returncode, 3)
            self.assertEqual(sorted(done.stdout.splitlines()),
                             ["a.md:7: #gone", "a.md:7: #twice-2", "a.md:7: b.md#in-code",
                              "a.md:7: b.md#in-tildes"])

    def test_this_repo_has_no_broken_relative_links(self):
        done = run("python3", str(REPO / "tools/check_links.py"), str(REPO))
        self.assertEqual(done.returncode, 0, done.stdout)


if __name__ == "__main__":
    unittest.main()
