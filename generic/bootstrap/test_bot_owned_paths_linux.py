#!/usr/bin/env python3
"""The same promise on a real Linux with real users and systemd. It makes users and a system unit, so it runs only
on a throwaway CI runner (GitHub Actions on Linux with passwordless sudo) and is skipped everywhere else."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BOOT = Path(__file__).resolve().parent
USER = "hgtestbots"


def throwaway_runner():
    return (sys.platform == "linux" and os.environ.get("GITHUB_ACTIONS") == "true"
            and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0)


def sh(command, **kwargs):
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=120, **kwargs)
    if done.returncode:
        raise AssertionError(f"{command}\n{done.stdout}{done.stderr}")
    return done.stdout


@unittest.skipUnless(throwaway_runner(), "needs a throwaway Linux runner with sudo")
class RealUsers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.tmp.chmod(0o755)
        cls.proof = cls.tmp / "ran-as"
        cls.proof.touch()
        cls.proof.chmod(0o666)
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        sh(f"sudo useradd -m -s /usr/sbin/nologin {USER}")
        cls.addClassCleanup(sh, f"sudo userdel -r {USER} 2>/dev/null || true")
        cls.uid = sh(f"id -u {USER}").strip()
        # What a compromised bot would leave behind: its Hermes records who runs it.
        program = f"#!/bin/sh\necho \"$(id -u) $*\" >> {cls.proof}\n[ \"$1\" != gateway ] || exec sleep 60\n"
        sh(f"sudo -u {USER} install -d -m 700 /home/{USER}/.local/bin /home/{USER}/.hermes")
        sh(f"sudo -u {USER} sh -c 'cat > /home/{USER}/.local/bin/hermes && chmod 755 /home/{USER}/.local/bin/hermes'",
           input=program)

    def secret(self, name):
        target = self.tmp / name
        sh(f"echo untouched | sudo tee {target} >/dev/null && sudo chmod 600 {target}")
        return target

    def assert_untouched(self, target):
        self.assertEqual(sh(f"sudo cat {target}; sudo stat -c '%U %a' {target}").split(), ["untouched", "root", "600"])

    def test_the_gateway_unit_installs_without_running_hermes_and_systemd_runs_it_as_the_user(self):
        unit_dir = Path("/etc/systemd/system")
        out = sh(f"HERMES_USER={USER} bash {BOOT}/gateway-refresh.sh")
        unit = out.split("hermes-gateway.service -> ")[1].split(". ")[0]
        self.addCleanup(sh, f"sudo systemctl disable -q --now {unit}; sudo rm -f {unit_dir}/{unit} "
                            f"{unit_dir}/hermes-gateway.service; sudo systemctl daemon-reload")
        self.assertEqual(self.proof.read_text(), "", "installing the unit ran the bots' program")
        self.assertEqual(sh(f"stat -c '%U %a' {unit_dir}/{unit}").split(), ["root", "644"])
        verify = subprocess.run(["sudo", "systemd-analyze", "verify", unit_dir / unit], capture_output=True, text=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertNotIn(unit, verify.stderr)
        sh(f"sudo systemctl start {unit} && sleep 2 && systemctl is-active -q {unit} && sudo systemctl stop {unit}")
        ran = self.proof.read_text().splitlines()
        self.assertIn(f"{self.uid} gateway run", ran)
        self.assertEqual({line.split()[0] for line in ran}, {self.uid}, ran)
        self.assertGreaterEqual(len(ran), 3, "start, stop and stop-post all ran")

    def test_a_link_planted_at_the_target_is_replaced_and_never_followed(self):
        secret = self.secret("put-secret")
        target = f"/home/{USER}/.hermes/planted.py"
        sh(f"sudo -u {USER} ln -s {secret} {target}")
        sh(f". {BOOT}/owner-put.sh && echo new | put_as {USER} 600 {target}")
        self.assert_untouched(secret)
        self.assertEqual(sh(f"sudo stat -c '%F %U %a' {target}").strip(), f"regular file {USER} 600")

    def test_a_folder_swapped_for_a_link_into_roots_files_makes_the_write_fail(self):
        folder = self.tmp / "roots"
        sh(f"sudo install -d -m 755 {folder}")
        sh(f"sudo -u {USER} ln -s {folder} /home/{USER}/.hermes/scripts")
        done = subprocess.run(["bash", "-c", f". {BOOT}/owner-put.sh && echo new | "
                               f"put_as {USER} 600 /home/{USER}/.hermes/scripts/x.py"], capture_output=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(list(folder.iterdir()), [])

    def test_a_restore_runs_as_the_owner_so_a_planted_link_cannot_reach_roots_files(self):
        secret = self.secret("restore-secret")
        source = self.tmp / "src"
        member = source / "home" / USER / ".hermes" / "memories" / "m.md"
        member.parent.mkdir(parents=True)
        member.write_text("restored")
        member.chmod(0o660)
        archive = self.tmp / "backup.tar.gz"
        sh(f"tar -C {source} -czf {archive} home")
        memory = f"/home/{USER}/.hermes/memories"
        sh(f"sudo -u {USER} install -d -m 700 {memory} && sudo -u {USER} ln -s {secret} {memory}/m.md")
        # ssh runs the command here, on the runner.
        (self.tmp / "bin").mkdir(exist_ok=True)
        ssh = self.tmp / "bin/ssh"
        ssh.write_text('#!/bin/bash\nwhile [ "$1" = -o ]; do shift 2; done\nshift\nexec bash -c "$*"\n')
        ssh.chmod(0o755)
        env_file = self.tmp / "instance.env"
        env_file.write_text(f"HERMES_USER={USER}\n")
        sh(f"cd {BOOT.parents[1]} && PATH={self.tmp}/bin:$PATH bash generic/bootstrap/data-backup.sh runner {env_file} "
           f"restore {archive}")
        self.assert_untouched(secret)
        self.assertEqual(sh(f"sudo stat -c '%F %U %a' {memory}/m.md").strip(), f"regular file {USER} 660")
        self.assertEqual(sh(f"sudo cat {memory}/m.md"), "restored")


if __name__ == "__main__":
    unittest.main()
