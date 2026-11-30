#!/usr/bin/env python3
"""Every runbook in instances/*/runbooks passes the gate's rules, so the owner's tap is the only step between the
file and the vault. Run with: cd generic/notes && python3 -m unittest test_runbooks"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import notes_gate as ng

REPO = Path(__file__).resolve().parents[2]
RUNBOOKS = sorted((REPO / "instances").glob("*/runbooks/runbook-*.md"))


@unittest.skipUnless(RUNBOOKS, "no instance with runbooks in this checkout")
class Runbooks(unittest.TestCase):
    def test_each_one_is_clean_small_and_named_after_its_alarm(self):
        for path in RUNBOOKS:
            text = path.read_text()
            self.assertEqual(ng.flag_reasons(text), [], path.name)
            self.assertLessEqual(len(text.encode()), ng.MAX_BYTES, path.name)
            self.assertEqual(ng.runbook_file(text), path.name)  # the file is named as the gate will name the note
            for label in ("Meaning:", "Checks, read only:", "Fix options, for the owner to decide:", "Escalate when:"):
                self.assertIn(label, text, path.name)

    def test_no_alarm_has_two_runbooks(self):
        names = [ng.runbook_file(p.read_text()) for p in RUNBOOKS]
        self.assertEqual(len(names), len(set(names)))

    def test_checks_name_only_the_bots_read_tools(self):
        # A runbook the bot cannot follow with its own tools is a trap: it cites a check it cannot run.
        allowed = {"alarm_history", "ecs_services", "asg_activity", "recent_logs", "metric", "list_metrics", "list_alarms",
                   "vault_search", "dashboard"}
        for path in RUNBOOKS:
            for line in path.read_text().partition("Checks, read only:")[2].partition("Fix options")[0].splitlines():
                first = line.removeprefix("- ").split(" ")[0].rstrip(":,")
                if "_" in first:
                    self.assertIn(first, allowed, f"{path.name}: {line}")


@unittest.skipUnless(RUNBOOKS, "no instance with runbooks in this checkout")
@unittest.skipUnless(subprocess.run(["mv", "--version"], capture_output=True, check=False).returncode == 0,
                     "needs GNU mv, as on the server")
class Push(unittest.TestCase):
    def test_a_link_planted_in_the_inbox_is_replaced_and_never_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "bin").mkdir()
            (tmp / "bin" / "ssh").write_text('#!/bin/sh\nshift\nexec sh -c "$*"\n')  # runs the remote command here
            (tmp / "bin" / "sudo").write_text('#!/bin/sh\nshift 2\nexec "$@"\n')  # drops "-u bots"
            for name in ("ssh", "sudo"):
                (tmp / "bin" / name).chmod(0o755)
            inbox, decoy = tmp / "inbox", tmp / "bots-home-file"
            inbox.mkdir()
            decoy.write_text("keep me")
            first = RUNBOOKS[0]
            (inbox / first.name).symlink_to(decoy)
            env = {**os.environ, "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "RUNBOOK_INBOX": str(inbox)}
            done = subprocess.run([str(REPO / "tools" / "runbooks.sh"), "host", first.parent.parent.name, "push"],
                                  cwd=REPO, env=env, capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(decoy.read_text(), "keep me")
            self.assertFalse((inbox / first.name).is_symlink())
            self.assertEqual((inbox / first.name).read_text(), first.read_text())
            self.assertEqual(len(list(inbox.iterdir())), len(RUNBOOKS))  # no temp file is left behind


if __name__ == "__main__":
    unittest.main()
