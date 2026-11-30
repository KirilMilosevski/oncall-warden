#!/usr/bin/env python3
"""Property test: a note the gate stores reads back the same through the vault tools. Needs
requirements-dev.txt (Hypothesis). Run with: .venv/bin/python generic/notes/test_notes_gate_properties.py"""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path

from hypothesis import given, settings, strategies as st

import notes_gate as ng

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vault-tools"))
import vault_tools as vt  # noqa: E402

# The same examples every run, so a failure is a bug, never a flake. HYPOTHESIS_PROFILE=explore searches afresh.
settings.register_profile("verify", derandomize=True, database=None, deadline=None, max_examples=300)
settings.register_profile("explore", deadline=None, max_examples=5000)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "verify"))

WHEN = dt.datetime(2026, 11, 16, 15, 18, 5, tzinfo=dt.timezone.utc)
# Any line a note file can hold: a held note the owner approves may carry \r, a --- line or hidden characters.
LINE = st.text(st.characters(exclude_categories=("Cs",), exclude_characters="\n"), max_size=80)


class RoundTripProperties(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "vault").mkdir()
        self.gate = ng.Gate(self.root, self.root / "state", lambda *a: None, scan=lambda t: False, now=lambda: WHEN)
        self.gate.git = lambda *args: None  # The commit is not part of the file the vault tools read.

    def tearDown(self):
        self.tmp.cleanup()

    @given(st.one_of(st.just("Source: the disk usage report"), LINE),
           st.lists(st.one_of(LINE, st.just("---"), st.just("Outcome: worked"), st.just("")), max_size=12),
           st.sampled_from([("auto", "unreviewed"), ("reviewed", "reviewed")]))
    def test_the_body_and_date_the_vault_tools_read_are_the_ones_the_gate_stored(self, first, lines, place):
        folder, status = place
        text = first + "\n" + "\n".join(lines)
        note_id = self.gate.publish("chief", text, folder, status)
        notes, skipped, _ = vt.read_notes(self.root / "vault")
        for path in (self.root / "vault" / folder).glob("*.md"):
            path.unlink()
        self.assertEqual(skipped, 0)
        [note] = notes
        sourced = ng.SOURCE_RE.match(first.strip())
        expected = ("\n".join(lines) if sourced else text).strip().replace("’", "'")
        self.assertTrue(note["path"].endswith(f"-{note_id}.md"))
        self.assertEqual(note["status"], status)
        self.assertEqual(note["body"], expected)
        self.assertEqual(note["received"], "2026-11-16")


if __name__ == "__main__":
    unittest.main()
