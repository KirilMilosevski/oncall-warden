#!/usr/bin/env python3
"""Run with: python3 generic/bootstrap/test_bot_owned_paths.py. The real setup scripts run on a pretend server
(fake_server.py). No step may run a bot user's program, or change anything in a bot user's folder, as root."""
import subprocess
import unittest

from fake_server import FakeServer

BOOT = "generic/bootstrap"


class OnAFakeServer(unittest.TestCase):
    git_is_real = False
    maxDiff = None

    def setUp(self):
        self.server = FakeServer(git_is_real=self.git_is_real)
        self.addCleanup(self.server.close)

    def ran(self, tool, actor):
        return [c for c in self.server.commands() if c["tool"] == tool and c["actor"] == actor]

    def assert_ok(self, done):
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-3000:])

    def assert_separated(self):
        self.assertEqual(self.server.violations(), [])


class TheCheckItself(OnAFakeServer):
    def test_it_reports_root_running_a_bots_program_and_writing_into_a_bots_folder(self):
        hermes = self.server.root / "home/bots/.local/bin/hermes"
        bad = f"sudo env HOME=x {hermes} gateway install; sudo install -m 600 /dev/null {self.server.root}/home/bots/.hermes/x"
        self.assert_ok(self.server.run("bash", "-c", bad))
        found = self.server.violations()
        self.assertEqual(len(found), 2, found)
        self.assertIn("root ran a bot user's program", found[0])
        self.assertIn("root used install inside a bot user's folder", found[1])

    def test_it_reports_root_edits_recursive_changes_and_whole_archive_unpacking(self):
        root = self.server.root
        self.server.write("home/bots/f", "a\n")
        self.server.write("src/home/bots/planted", "x\n")
        subprocess.run(["tar", "-C", root / "src", "-cf", root / "a.tar", "home"], check=True)
        for bad in (f"sudo sed -i.bak s/a/b/ {root}/home/bots/f", f"sudo chmod -R u+rw {root}/home/bots",
                    f"sudo cp {root}/src/home/bots/planted {root}/home/bots", f"sudo tar -C {root} -xf {root}/a.tar"):
            with self.subTest(bad):
                self.server.log.unlink(missing_ok=True)
                self.assert_ok(self.server.run("bash", "-c", bad))
                self.assertEqual(len(self.server.violations()), 1, self.server.commands())

    def test_it_accepts_the_owner_doing_both(self):
        hermes = self.server.root / "home/bots/.local/bin/hermes"
        good = f"sudo -u bots {hermes} cron list; sudo -u bots install -m 600 /dev/null {self.server.root}/home/bots/.hermes/x"
        self.assert_ok(self.server.run("bash", "-c", good))
        self.assert_separated()


class FullBuildAndUpgrade(OnAFakeServer):
    def build(self):
        env = self.server.instance()
        return self.server.run("bash", f"{BOOT}/bootstrap-all.sh", "box", env, "--skip", "tailscale",
                               "--accept-subscription-terms")

    def test_every_step_of_a_full_build_keeps_root_out_of_the_bots_programs_and_folders(self):
        done = self.build()
        steps = subprocess.run(["bash", f"{BOOT}/bootstrap-all.sh", "--list"], cwd=self.server.repo,
                               capture_output=True, text=True).stdout.split("\n")
        for step in [line.split()[0] for line in steps if line.strip()]:
            self.assertIn(f"== {step}", done.stdout, f"{step} did not run\n{done.stdout[-3000:]}\n{done.stderr[-3000:]}")
        # The last step is the server check, which a pretend server cannot pass; every step before it must have.
        self.assertIn("== check (auto", done.stdout)
        self.assertTrue(self.ran("bot-program", "bots"), "the stand-in programs ran, so the check could see them")
        self.assert_separated()

    def test_a_rerun_and_an_upgrade_over_a_built_server_keep_it_too(self):
        self.build()
        self.server.log.unlink()
        done = self.build()
        self.assertIn("== check (auto", done.stdout, done.stderr[-3000:])
        self.assert_separated()
        self.server.log.unlink()
        env = self.server.instance(CLAUDE_VERSION="9.9.9", HERMES_COMMIT="b" * 40)
        done = self.server.run("bash", f"{BOOT}/upgrade.sh", "box", env)
        self.assertIn("== Hermes aaaaaaaaaaaa -> bbbbbbbbbbbb", done.stdout, done.stderr[-3000:])
        self.assertIn("hermes-gateway.service -> hermes-gateway-", done.stdout, done.stderr[-3000:])
        self.assert_separated()


class StepsTheOwnerRunsByHand(OnAFakeServer):
    def test_the_alarm_relay_and_a_tool_token_write_the_bots_env_as_bots(self):
        s = self.server
        s.write("etc/hermes-aws-tools/tools.env")
        self.assert_ok(s.run("bash", f"{BOOT}/aws-tools-token.sh", "bots", "aws"))
        self.assert_ok(s.run("bash", f"{BOOT}/alarm-relay-setup.sh",
                             "https://sqs.eu-central-1.amazonaws.com/123456789012/q", "1"))
        env = (s.root / "home/bots/.hermes/.env").read_text()
        self.assertIn("AWS_TOOLS_TOKEN=", env)
        self.assertIn("WEBHOOK_SECRET=", env)
        self.assert_separated()


class CoderSetup(OnAFakeServer):
    git_is_real = True

    def test_install_and_the_test_mirror_leave_the_coders_folders_to_their_owners(self):
        s = self.server
        instance = s.write("home/opsadmin/coder.env", "CODER_REPOS=o/r\n")
        self.assert_ok(s.run("bash", f"{BOOT}/coder-setup.sh", actor="root", CODER_SRC=str(s.repo / "generic"),
                             CODER_INSTANCE_ENV=str(instance)))
        self.assertTrue((s.root / "home/claude-runner/work").is_dir())
        self.assert_ok(s.run("bash", f"{BOOT}/coder-setup.sh", "--test-mirror", "tiny", actor="root"))
        mirror = s.root / "srv/hermes-coder/mirrors/tiny.git"
        shown = subprocess.run(["git", "--git-dir", mirror, "show", "main:README.md"], capture_output=True, text=True)
        self.assertIn("A tiny repo", shown.stdout, shown.stderr)
        self.assertEqual(mirror.stat().st_mode & 0o007, 0, "others must not read the mirror")
        self.assert_separated()


class Restore(OnAFakeServer):
    def test_each_tree_comes_back_as_its_owner_and_nothing_else_in_the_archive_is_unpacked(self):
        s = self.server
        source = s.root / "archive-source"
        members = {"home/bots/.hermes/memories/m.md": "memory", "srv/hermes-notes/vault/reviewed/n.md": "note",
                   "var/lib/hermes-notes/state.json": "{}", "etc/hermes-scanner/ignore.txt": "r id reason\n",
                   "etc/planted": "not part of a backup"}
        for rel, text in members.items():
            s.write(f"archive-source/{rel}", text)
        archive = s.root / "backup.tar.gz"
        subprocess.run(["tar", "-C", source, "-czf", archive, "home", "srv", "var", "etc"], check=True)
        done = s.run("bash", f"{BOOT}/data-backup.sh", "box", s.instance(), "restore", archive)
        self.assert_ok(done)
        for rel in members:
            self.assertEqual((s.root / rel).exists(), rel != "etc/planted", rel)
        extracted = {(c["actor"], a) for c in s.commands() if c["tool"] == "tar" for a in c["args"]}
        self.assertIn(("bots", "home/bots/.hermes"), extracted)
        self.assertIn(("notes-gate", "srv/hermes-notes"), extracted)
        self.assert_separated()


if __name__ == "__main__":
    unittest.main()
