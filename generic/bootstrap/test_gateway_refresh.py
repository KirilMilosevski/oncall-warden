#!/usr/bin/env python3
"""Run with: python3 generic/bootstrap/test_gateway_refresh.py. Stub sudo and systemctl stand in for the server."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("gateway-refresh.sh")
# The unit name Hermes gives the gateway of /home/bots/.hermes, as it stands on the server built from this repo.
NEW_UNIT = "hermes-gateway-e1c65c88.service"
OLD_UNIT = "hermes-gateway-0a1b2c3d.service"

# systemctl show -p Id --value <name> prints the unit an alias points to, as systemd does.
SYSTEMCTL = """#!/usr/bin/env bash
echo "$*" >> "$SYSTEMCTL_LOG"
if [ "$1" = show ]; then
  if [ -n "${SHOW_ID:-}" ]; then echo "$SHOW_ID"; exit 0; fi
  name="${@: -1}"; f="$UNIT_DIR/$name"
  if [ -L "$f" ]; then basename "$(readlink "$f")"; else echo "$name"; fi
fi
exit 0
"""
# As another user, the script only asks whether Hermes is installed; as root it runs what it is given.
SUDO = """#!/usr/bin/env bash
echo "$*" >> "$SUDO_LOG"
if [ "$1" = -u ]; then
  [ "$3 $4" = "test -x" ] || { echo "unexpected command as $2: $*" >&2; exit 99; }
  [ -z "${NO_HERMES:-}" ]; exit
fi
exec "$@"
"""


def unit(user):
    return f"[Service]\nUser={user}\nExecStart=/old/python -m hermes_cli.main gateway run\n"


class GatewayRefresh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.units = root / "system"
        self.units.mkdir()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("sudo", SUDO)):
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        self.systemctl_log = root / "systemctl.log"
        self.sudo_log = root / "sudo.log"
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "UNIT_DIR": str(self.units),
                    "SYSTEMCTL_LOG": str(self.systemctl_log), "SUDO_LOG": str(self.sudo_log)}
        self.env.pop("HERMES_USER", None)

    def run_script(self, **env):
        return subprocess.run(["bash", str(SCRIPT)], env={**self.env, **env}, capture_output=True, text=True)

    def alias(self):
        return self.units / "hermes-gateway.service"

    def put(self, name, user="bots"):
        (self.units / name).write_text(unit(user))

    def names(self):
        return sorted(f.name for f in self.units.iterdir())

    def settings(self, name):
        lines = (self.units / name).read_text().splitlines()
        return [line for line in lines if "=" in line]

    def test_a_first_install_writes_the_unit_under_the_name_hermes_uses_and_enables_it(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.names(), [NEW_UNIT, "hermes-gateway.service"], "no temporary file is left")
        self.assertEqual(os.readlink(self.alias()), NEW_UNIT)
        self.assertEqual((self.units / NEW_UNIT).stat().st_mode & 0o777, 0o644)
        log = self.systemctl_log.read_text().splitlines()
        self.assertLess(log.index("daemon-reload"), log.index(f"enable -q {NEW_UNIT}"))
        self.assertFalse([line for line in log if line.startswith(("start", "restart"))], "the owner restarts it")

    def test_the_unit_runs_everything_of_the_bots_as_the_bots_user(self):
        self.run_script()
        settings = self.settings(NEW_UNIT)
        for line in ("User=bots", "Group=bots", "ExecStart=/home/bots/.local/bin/hermes gateway run",
                     'Environment="HERMES_HOME=/home/bots/.hermes"', "ExecReload=/bin/kill -USR1 $MAINPID",
                     "RestartForceExitStatus=75", "RestartPreventExitStatus=78", "KillMode=mixed",
                     "WantedBy=multi-user.target"):
            self.assertIn(line, settings)
        for line in settings:
            if line.startswith("Exec"):
                # A + or ! prefix would make systemd run the command as root in spite of User=.
                self.assertNotRegex(line.split("=", 1)[1], r"^-?[+!:@]", line)
        self.assertFalse([line for line in settings if line.startswith(("EnvironmentFile=", "PermissionsStartOnly="))])

    def test_no_command_asks_sudo_to_run_the_bots_program_as_root(self):
        self.run_script()
        for line in self.sudo_log.read_text().splitlines():
            self.assertTrue(line.startswith("-u bots test -x ") or "/home/bots" not in line, line)

    def test_an_existing_unit_keeps_its_name_and_drop_ins_and_gets_the_templates_definition(self):
        self.put(OLD_UNIT)
        drop_in = self.units / f"{OLD_UNIT}.d" / "hardening.conf"
        drop_in.parent.mkdir()
        drop_in.write_text("[Service]\nNoNewPrivileges=yes\n")
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(os.readlink(self.alias()), OLD_UNIT)
        self.assertIn(f"hermes-gateway.service -> {OLD_UNIT}", done.stdout)
        self.assertNotIn("/old/python", (self.units / OLD_UNIT).read_text())
        self.assertEqual(drop_in.read_text(), "[Service]\nNoNewPrivileges=yes\n")
        self.assertNotIn(NEW_UNIT, self.names())

    def test_a_second_run_changes_nothing(self):
        self.run_script()
        first = (self.units / NEW_UNIT).read_text()
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.units / NEW_UNIT).read_text(), first)
        self.assertEqual(self.names(), [NEW_UNIT, "hermes-gateway.service"])

    def test_another_bots_user_gets_its_own_paths(self):
        done = self.run_script(HERMES_USER="chiefbots")
        self.assertEqual(done.returncode, 0, done.stderr)
        target = os.readlink(self.alias())
        self.assertNotEqual(target, NEW_UNIT)
        self.assertIn("ExecStart=/home/chiefbots/.local/bin/hermes gateway run", self.settings(target))

    def test_refuses_a_user_name_that_could_change_the_unit_text(self):
        done = self.run_script(HERMES_USER="bots\nUser=root")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(self.names(), [])

    def test_refuses_before_hermes_is_installed(self):
        done = self.run_script(NO_HERMES="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("install Hermes first", done.stderr)
        self.assertEqual(self.names(), [])

    def test_fails_when_systemd_resolves_the_alias_elsewhere(self):
        self.put(OLD_UNIT)
        done = self.run_script(SHOW_ID="hermes-gateway-0ld0ld00.service")
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"not {OLD_UNIT}", done.stderr)

    def test_leaves_a_real_unit_file_of_the_bare_name_alone(self):
        self.put(OLD_UNIT)
        self.alias().write_text(unit("bots"))
        done = self.run_script()
        self.assertEqual(done.returncode, 1)
        self.assertIn("not an alias", done.stderr)
        self.assertEqual(self.alias().read_text(), unit("bots"))
        self.assertEqual((self.units / OLD_UNIT).read_text(), unit("bots"))

    def test_ignores_a_gateway_unit_of_another_user(self):
        self.put("hermes-gateway-0ld0ld00.service", user="hermes")
        self.put(OLD_UNIT)
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(os.readlink(self.alias()), OLD_UNIT)
        self.assertEqual((self.units / "hermes-gateway-0ld0ld00.service").read_text(), unit("hermes"))

    def test_refuses_two_units_that_run_as_bots(self):
        self.put("hermes-gateway-aaaaaaaa.service")
        self.put("hermes-gateway-bbbbbbbb.service")
        done = self.run_script()
        self.assertEqual(done.returncode, 1)
        self.assertIn("found 2", done.stderr)
        self.assertFalse(self.alias().is_symlink())


if __name__ == "__main__":
    unittest.main()
