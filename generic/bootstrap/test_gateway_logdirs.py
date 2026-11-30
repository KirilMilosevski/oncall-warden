#!/usr/bin/env python3
"""Run with: python3 generic/bootstrap/test_gateway_logdirs.py. A fake systemctl and nsenter stand in for the server.

The fake gateway does what systemd does with `ReadWritePaths=-<dir>`: the folders that exist when it starts are
writable in its sandbox, and a folder made later stays read-only to it until it is restarted."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HELPER = HERE / "gateway-logdirs.sh"
CHECK = HERE / "install-check.sh"
BOOTSTRAP = HERE / "bootstrap-all.sh"

SYSTEMCTL = """#!/usr/bin/env bash
# systemctl show -p MainPID|Id --value hermes-gateway.service
case "$3" in
  MainPID) cat "$FAKE/pid" 2>/dev/null || echo 0 ;;
  Id) echo hermes-gateway-abc123.service ;;
esac
"""
# nsenter --target PID --mount -- test -w DIR: true when DIR was there when the gateway started.
NSENTER = """#!/usr/bin/env bash
[ "$2" = "$(cat "$FAKE/pid")" ] || { echo "no such process" >&2; exit 1; }
dir="${@: -1}"
grep -qxF "$dir" "$FAKE/sandbox"
"""
SUDO = '#!/usr/bin/env bash\nexec "$@"\n'


class Server(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.logs = self.root / "var-log"
        self.logs.mkdir()
        self.fake = self.root / "fake"
        self.fake.mkdir()
        (self.fake / "sandbox").write_text("")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("nsenter", NSENTER), ("sudo", SUDO)):
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE": str(self.fake),
                    "LOG_ROOT": str(self.logs)}

    def guard(self):
        return self.logs / "hermes-guard"

    def security(self):
        return self.logs / "hermes-security"

    def start_gateway(self, pid=4242):
        """systemd's `-` paths: only the folders there right now are writable in this gateway's sandbox."""
        present = [str(d) for d in (self.guard(), self.security()) if d.is_dir()]
        (self.fake / "sandbox").write_text("\n".join(present) + ("\n" if present else ""))
        (self.fake / "pid").write_text(str(pid))

    def logdirs(self, security=False):
        env = {**self.env, "ENABLE_SECURITY": "yes" if security else "no"}
        return subprocess.run(["bash", str(HELPER)], env=env, capture_output=True, text=True)

    def install_check(self):
        """The sandbox-paths block of install-check.sh, with /var/log pointed at the test folder."""
        text = CHECK.read_text()
        block = text.split("# sandbox-paths:begin\n")[1].split("# sandbox-paths:end")[0]
        block = block.replace("/var/log/", f"{self.logs}/")
        script = ('fail=0\ncheck() { if "${@:2}" >/dev/null 2>&1; then echo "PASS  $1"; else echo "FAIL  $1"; fail=1; fi; }\n'
                  "EXPECT_GATEWAY=running\n" + block + "\nexit $fail\n")
        return subprocess.run(["bash", "-c", script], env=self.env, capture_output=True, text=True)


class FreshBuild(Server):
    def test_the_folders_exist_before_the_gateway_starts_so_its_sandbox_can_write_them(self):
        out = self.logdirs(security=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("RESTART NEEDED", out.stdout)  # no gateway runs yet, so there is nothing to restart
        self.assertTrue(self.guard().is_dir() and self.security().is_dir())
        self.assertEqual(oct(self.guard().stat().st_mode & 0o777), "0o755")
        self.start_gateway()  # the start-gateway step, after the gateway step
        checked = self.install_check()
        self.assertEqual(checked.returncode, 0, checked.stdout)
        self.assertEqual(checked.stdout.count("PASS"), 2)

    def test_the_security_folder_is_made_only_where_the_security_bot_is_enabled(self):
        self.assertEqual(self.logdirs(security=False).returncode, 0)
        self.assertTrue(self.guard().is_dir())
        self.assertFalse(self.security().exists())

    def test_the_gateway_step_runs_the_helper_before_it_installs_or_refreshes_the_unit(self):
        text = BOOTSTRAP.read_text()
        step = text.split("step_gateway() {")[1].split("\n}\n")[0]
        self.assertIn("gateway-logdirs.sh", step)
        self.assertLess(step.index("gateway-logdirs.sh"), step.index("gateway-refresh.sh"))
        steps = re.findall(r'^  "(\w[\w-]*)\|', text, re.M)
        self.assertLess(steps.index("gateway"), steps.index("start-gateway"))


class UpdateOfARunningGateway(Server):
    def test_a_gateway_started_before_the_folders_is_reported_and_the_check_fails_until_it_is_restarted(self):
        self.start_gateway()  # the 2026-11-23 case: running, folders made afterwards
        out = self.logdirs(security=True)
        self.assertEqual(out.returncode, 0, out.stderr)  # the helper reports; it restarts nothing
        self.assertIn("RESTART NEEDED", out.stdout)
        self.assertIn("hermes-guard", out.stdout)
        self.assertIn("hermes-security", out.stdout)
        self.assertIn("sudo systemctl restart hermes-gateway-abc123.service", out.stdout)
        self.assertEqual((self.fake / "pid").read_text(), "4242")  # still the same process
        checked = self.install_check()
        self.assertEqual(checked.returncode, 1)
        self.assertEqual(checked.stdout.count("FAIL"), 2)
        self.assertIn("restart the gateway", checked.stdout)
        self.start_gateway(pid=5151)  # the owner's restart
        checked = self.install_check()
        self.assertEqual(checked.returncode, 0, checked.stdout)

    def test_a_running_gateway_that_has_the_folders_is_left_alone(self):
        self.logdirs(security=True)
        self.start_gateway()
        out = self.logdirs(security=True)
        self.assertNotIn("RESTART NEEDED", out.stdout)

    def test_one_stale_folder_is_named_and_the_other_is_not(self):
        self.guard().mkdir()
        self.start_gateway()  # hermes-security made later, as security-setup.sh did after the gateway restart in tools
        out = self.logdirs(security=True)
        self.assertRegex(out.stdout, r"RESTART NEEDED.*hermes-security")
        self.assertNotRegex(out.stdout, r"RESTART NEEDED[^\n]*hermes-guard")


class Rerun(Server):
    def test_running_it_again_changes_nothing_and_keeps_what_is_in_the_folder(self):
        self.assertEqual(self.logdirs(security=True).returncode, 0)
        log = self.guard() / "vault-tools.log"
        log.write_text('{"outcome": "ok"}\n')
        self.start_gateway()
        before = {p: (p.stat().st_mode, p.stat().st_mtime_ns) for p in (self.guard(), self.security(), log)}
        again = self.logdirs(security=True)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertNotIn("RESTART NEEDED", again.stdout)
        self.assertEqual(log.read_text(), '{"outcome": "ok"}\n')
        self.assertEqual(before[log], (log.stat().st_mode, log.stat().st_mtime_ns))
        self.assertEqual(before[self.guard()][0], self.guard().stat().st_mode)

    def test_a_folder_with_another_mode_is_set_back_to_755(self):
        self.guard().mkdir()
        self.guard().chmod(0o700)
        self.logdirs()
        self.assertEqual(oct(self.guard().stat().st_mode & 0o777), "0o755")


class Stopped(Server):
    def test_the_check_skips_the_sandbox_when_the_gateway_is_expected_to_be_stopped(self):
        text = CHECK.read_text().split("# sandbox-paths:begin\n")[1].split("# sandbox-paths:end")[0]
        self.assertIn('EXPECT_GATEWAY:-stopped}" = running', text)


if __name__ == "__main__":
    unittest.main()
