import errno
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "notes"))
import hermes_note  # noqa: E402


class HandOverTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.inbox = self.dir.name

    def tearDown(self):
        self.dir.cleanup()

    def test_a_note_arrives_whole_readable_with_one_link_and_nothing_else_is_left(self):
        self.assertTrue(hermes_note.hand_over(self.inbox, "n1", b"Source: a\nbody\n"))
        path = os.path.join(self.inbox, "n1.md")
        self.assertEqual(open(path, "rb").read(), b"Source: a\nbody\n")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        self.assertEqual(os.stat(path).st_nlink, 1)
        self.assertEqual(os.listdir(self.inbox), ["n1.md"])

    def test_a_note_of_the_same_name_still_waiting_is_kept(self):
        hermes_note.hand_over(self.inbox, "n1", b"first\n")
        self.assertFalse(hermes_note.hand_over(self.inbox, "n1", b"second\n"))
        self.assertEqual(open(os.path.join(self.inbox, "n1.md"), "rb").read(), b"first\n")

    def test_the_gate_never_sees_a_half_written_note(self):
        """While the note is being written the inbox holds a folder, which the gate ignores, and no file."""
        seen = []
        real = os.replace

        def spy(src, dst):
            seen.append(sorted(os.listdir(self.inbox)))
            return real(src, dst)

        with mock.patch("os.replace", spy):
            hermes_note.hand_over(self.inbox, "n1", b"x\n")
        self.assertEqual(len(seen[0]), 1)
        self.assertTrue(seen[0][0].startswith(hermes_note.STAGE_PREFIX))

    def test_the_gate_ignores_the_staging_folder_and_takes_the_note(self):
        import notes_gate
        root = Path(self.inbox, "root")
        for sub in ("inbox/chief", "vault", "state"):
            (root / sub).mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(root / "vault")], check=True)
        box = root / "inbox" / "chief"
        half = box / (hermes_note.STAGE_PREFIX + "abc")
        half.mkdir()
        (half / "half").write_bytes(b"half a note")
        hermes_note.hand_over(str(box), "n1", b"Source: a\nType: Note\nbody\n")
        gate = notes_gate.Gate(root, root / "state", lambda t, b=None: None, scan=lambda t: False)
        gate.drain(box)
        self.assertEqual(sorted(p.name for p in box.iterdir()), [half.name])  # the note was taken, the folder left alone
        self.assertEqual((half / "half").read_bytes(), b"half a note")

    def test_a_failed_rename_leaves_nothing_in_the_inbox(self):
        with mock.patch("os.replace", side_effect=OSError(errno.EXDEV, "cross-device")):
            with self.assertRaises(OSError):
                hermes_note.hand_over(self.inbox, "n1", b"x\n")
        self.assertEqual(os.listdir(self.inbox), [])

    def test_a_folder_left_by_a_killed_run_is_cleared_once_old_and_not_before(self):
        old, fresh = (os.path.join(self.inbox, hermes_note.STAGE_PREFIX + n) for n in ("old", "fresh"))
        for folder in (old, fresh):
            os.mkdir(folder)
            open(os.path.join(folder, "half"), "w").close()
        past = time.time() - hermes_note.STALE_SECONDS - 60
        os.utime(old, (past, past))
        hermes_note.hand_over(self.inbox, "n1", b"x\n")
        self.assertEqual(sorted(os.listdir(self.inbox)), [os.path.basename(fresh), "n1.md"])

    def test_a_missing_inbox_raises(self):
        with self.assertRaises(OSError):
            hermes_note.hand_over(os.path.join(self.inbox, "none"), "n1", b"x\n")

    def test_the_failure_kind_names_the_errno(self):
        self.assertEqual(hermes_note.failure_kind(OSError(errno.EXDEV, "x")), "OSError EXDEV")
        self.assertEqual(hermes_note.failure_kind(PermissionError(errno.EACCES, "x")), "PermissionError EACCES")
        self.assertEqual(hermes_note.failure_kind(KeyError("secret path")), "KeyError")
        self.assertEqual(hermes_note.failure_kind(OSError("no code")), "OSError")


if __name__ == "__main__":
    unittest.main()
