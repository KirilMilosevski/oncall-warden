"""The note hand-over across real mounts, as in the gateway's unit (ProtectSystem=strict with the bot's home and the
notes inbox as separate ReadWritePaths). Mounting needs Linux and root or passwordless sudo, as on CI; elsewhere
these tests skip, and the portable tests in test_alarm_investigate.py and lib/test_hermes_note.py still run."""
import datetime as dt
import errno
import importlib.util
import json
import os
import platform
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ask = load("ask_mounts", "alarm-investigate-ask.py")
record = load("record_mounts", "incident-record.py")


def mount_tmpfs(path):
    """Mounts a tmpfs at path, or returns False when this machine cannot."""
    if platform.system() != "Linux" or not shutil.which("mount"):
        return False
    prefix = [] if os.geteuid() == 0 else ["sudo", "-n"]
    done = subprocess.run([*prefix, "mount", "-t", "tmpfs", "-o", "mode=1777,size=4m", "tmpfs", path], capture_output=True)
    return done.returncode == 0


class SeparateMountsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.home, self.inbox = os.path.join(self.dir, "home"), os.path.join(self.dir, "inbox")
        os.mkdir(self.home)
        os.mkdir(self.inbox)
        self.mounted = []
        for folder in (self.home, self.inbox):
            if not mount_tmpfs(folder):
                self.cleanup()
                if os.environ.get("GITHUB_ACTIONS"):
                    self.fail("CI must be able to mount a tmpfs: these tests would otherwise skip silently there")
                self.skipTest("cannot mount a tmpfs here (needs Linux and root or passwordless sudo)")
            self.mounted.append(folder)
        self.addCleanup(self.cleanup)
        os.makedirs(os.path.join(self.home, "reports"))

    def cleanup(self):
        prefix = [] if os.geteuid() == 0 else ["sudo", "-n"]
        for folder in self.mounted:
            subprocess.run([*prefix, "umount", folder], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_the_old_way_cannot_rename_across_these_mounts(self):
        """The premise: a file made in the bot's home cannot be renamed into the inbox."""
        source = os.path.join(self.home, "reports", "note")
        open(source, "w").close()
        with self.assertRaises(OSError) as raised:
            os.replace(source, os.path.join(self.inbox, "note.md"))
        self.assertEqual(raised.exception.errno, errno.EXDEV)

    def test_the_investigation_request_gets_through(self):
        alarm, at = "acme-dev-queue-slow", "2026-11-24 13:00"
        now = dt.datetime(2026, 11, 24, 13, 6, tzinfo=dt.timezone.utc)

        def watch(*rows):
            with open(os.path.join(self.home, "reports", "alarms.json"), "w") as f:
                json.dump({"transitions": [{"alarm": a, "at": t, "to": "ALARM"} for a, t in rows]}, f)

        env = {"HERMES_HOME": self.home, "NOTES_INBOX": self.inbox}
        watch()
        ask.main(env, now)
        watch((alarm, at))
        self.assertEqual(ask.main(env, now), [])
        (name,) = os.listdir(self.inbox)
        info = os.stat(os.path.join(self.inbox, name))
        self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink), (0o644, 1))
        self.assertIn(f"Alarm: {alarm}", open(os.path.join(self.inbox, name)).read())

    def test_the_incident_record_gets_through(self):
        record.deliver(self.inbox, "incident-x-open", "Source: a\nbody\n")
        info = os.stat(os.path.join(self.inbox, "incident-x-open.md"))
        self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink), (0o644, 1))
        self.assertEqual(os.listdir(self.inbox), ["incident-x-open.md"])


if __name__ == "__main__":
    unittest.main()
