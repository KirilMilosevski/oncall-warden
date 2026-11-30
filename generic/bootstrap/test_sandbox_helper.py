"""Podman's helper process: the gateway drop-in replaces it outside the unit's sandbox, and install-check.sh
fails when the running one cannot start containers."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

GENERIC = Path(__file__).resolve().parents[1]
CHECK = GENERIC / "bootstrap" / "install-check.sh"
TEMPLATE = GENERIC / "services" / "hermes-bot-user.conf.template"
BOOTSTRAP = GENERIC / "bootstrap" / "bootstrap-all.sh"

HOST = "40 30 0:26 / /sys/fs/cgroup rw,nosuid,nodev - cgroup2 cgroup2 rw\n"
READ_ONLY_CGROUPS = "40 30 0:26 / /sys/fs/cgroup ro,nosuid,nodev - cgroup2 cgroup2 rw\n"
DELETED_TMP = HOST + "41 30 8:1 /tmp/systemd-private-x/tmp//deleted /tmp rw,relatime - ext4 /dev/sda1 rw\n"
LIVE_TMP = HOST + "41 30 8:1 /tmp/systemd-private-x/tmp /tmp rw,relatime - ext4 /dev/sda1 rw\n"


class Check(unittest.TestCase):
    def run_check(self, mountinfo, expect="running"):
        """The sandbox-helper block of install-check.sh, with /run and /proc pointed at a test folder."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if mountinfo is not None:
                pid_file = root / "run/user" / str(os.getuid()) / "libpod/tmp/pause.pid"
                pid_file.parent.mkdir(parents=True)
                pid_file.write_text("4242")
                (root / "proc/4242").mkdir(parents=True)
                (root / "proc/4242/mountinfo").write_text(mountinfo)
            block = CHECK.read_text().split("# sandbox-helper:begin\n")[1].split("# sandbox-helper:end")[0]
            block = block.replace("/run/user/", f"{root}/run/user/").replace("/proc/", f"{root}/proc/")
            script = ('fail=0\ncheck() { if "${@:2}" >/dev/null 2>&1; then echo "PASS  $1"; '
                      'else echo "FAIL  $1"; fail=1; fi; }\n'
                      'sudo() { "$@"; }\n'
                      f'u="$(id -un)"\nEXPECT_GATEWAY={expect}\n' + block + "\nexit $fail\n")
            return subprocess.run(["bash", "-c", script], capture_output=True, text=True)

    def test_a_helper_with_the_host_view_passes(self):
        for view in (HOST, LIVE_TMP):
            out = self.run_check(view)
            self.assertEqual((out.returncode, out.stdout[:4]), (0, "PASS"), out.stdout + out.stderr)

    def test_a_helper_that_cannot_start_containers_fails(self):
        for view in (READ_ONLY_CGROUPS, DELETED_TMP, None):
            out = self.run_check(view)
            self.assertEqual((out.returncode, out.stdout[:4]), (1, "FAIL"), out.stdout + out.stderr)

    def test_a_stopped_gateway_is_not_checked(self):
        out = self.run_check(None, expect="stopped")
        self.assertEqual((out.returncode, out.stdout), (0, ""), out.stderr)


class DropIn(unittest.TestCase):
    def test_podman_never_runs_as_root_and_runs_outside_the_units_sandbox(self):
        lines = [l for l in TEMPLATE.read_text().splitlines() if "/usr/bin/podman " in l]
        self.assertEqual([l.split()[-2:] for l in lines], [["system", "migrate"], ["unshare", "/bin/true"]])
        for line in lines:
            self.assertTrue(line.startswith("ExecStartPre=-+/usr/sbin/runuser -u ${HERMES_USER} -- "), line)

    def test_the_bootstrap_render_leaves_no_placeholder(self):
        step = BOOTSTRAP.read_text().split("step_gateway() {")[1].split("\n}\n")[0]
        render = next(l for l in step.splitlines() if "envsubst" in l and "HERMES_SUBUID_RANGE" in l)
        directives = "\n".join(l for l in TEMPLATE.read_text().splitlines() if not l.startswith("#"))
        for name in ("HERMES_USER", "HERMES_UID", "HERMES_SUBUID_RANGE"):
            self.assertIn("\\${" + name + "}", render)
            directives = directives.replace("${" + name + "}", "x")
        self.assertNotIn("${", directives)


if __name__ == "__main__":
    unittest.main()
