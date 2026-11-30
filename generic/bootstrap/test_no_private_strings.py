"""No private string appears in the generic template.

Each instance folder holds a deny-list.txt of the strings that must stay private. The template (generic/, the setup
docs and the example instance) must stay free of all of them, so it can be shared and reused as it is.
"""

import re
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = ["generic", "docs/setup", "instances/example.env", "instances/ci", "tools/ci-drill.sh"]


def patterns(deny_list):
    for line in deny_list.read_text().splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if re.fullmatch(r"[0-9.]+", entry):
            yield entry, re.compile(rf"(?<![0-9a-fA-F]){re.escape(entry)}(?![0-9a-fA-F])")
        else:
            yield entry, re.compile(re.escape(entry), re.I)


def template_files():
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--", *TEMPLATE], capture_output=True,
                         text=True, check=True).stdout
    return [REPO / f for f in out.split("\0") if f]


class TestNoPrivateStrings(unittest.TestCase):
    def test_every_instance_has_a_deny_list(self):
        for folder in sorted(p for p in (REPO / "instances").iterdir() if p.is_dir()):
            self.assertTrue((folder / "deny-list.txt").is_file(), f"{folder.name} has no deny-list.txt")

    def test_template_holds_no_private_string(self):
        rules = [rule for deny in sorted((REPO / "instances").glob("*/deny-list.txt")) for rule in patterns(deny)]
        found = []
        for f in template_files():
            text = f.read_text(errors="replace")
            for entry, rule in rules:
                for m in rule.finditer(text):
                    found.append(f"{f.relative_to(REPO)}:{text.count(chr(10), 0, m.start()) + 1}: {entry}")
        self.assertEqual(found, [], "private strings in the template; use a placeholder such as <host>")


if __name__ == "__main__":
    unittest.main()
