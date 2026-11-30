#!/usr/bin/env python3
"""Run with: python3 generic/bootstrap/test_cron_job.py. A stub hermes_as stands in for the server's hermes."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HELPER = Path(__file__).with_name("cron-job.sh")
SETUPS = ("chief-setup.sh", "infra-digest-setup.sh", "security-setup.sh", "scanner-setup.sh")

# hermes_as logs each call; "cron list" prints the jobs named in $EXISTING.
DRIVER = r"""
set -euo pipefail
chat=42; tz=Pacific/Auckland
hermes_as() {
  printf '%s\n' "$*" >> "$LOG"
  if [ "$*" = "hermes cron list" ] || [ "$*" = "hermes -p security cron list" ]; then printf '%s\n' "${EXISTING:-}"; fi
}
. "$HELPER"
@BODY@
"""


def run(body, existing="", converge="no"):
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "log"
        log.write_text("")
        env = {**os.environ, "LOG": str(log), "HELPER": str(HELPER), "EXISTING": existing}
        script = DRIVER.replace("@BODY@", f"converge={converge}\n{body}")
        result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
        return result, log.read_text().splitlines()


class EnsureJob(unittest.TestCase):
    def test_a_missing_job_is_created_with_its_prompt_and_delivery(self):
        r, log = run('ensure_job digest "0 9 * * *" "say it" --script d.py')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log[-1], 'hermes cron create 0 9 * * * say it --script d.py --name digest --deliver telegram:42 --timezone Pacific/Auckland')

    def test_a_missing_job_without_a_prompt_is_created_without_one(self):
        r, log = run('ensure_job watch "*/5 * * * *" --no-agent --script w.py')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log[-1], 'hermes cron create */5 * * * * --no-agent --script w.py --name watch --deliver telegram:42 --timezone Pacific/Auckland')

    def test_an_existing_job_is_left_alone_by_default(self):
        r, log = run('ensure_job digest "0 9 * * *" "new prompt" --script d.py', existing="digest  0 9 * * *")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log, ["hermes cron list"])
        self.assertIn("left unchanged", r.stdout)

    def test_converge_sets_the_schedule_and_prompt_of_an_existing_job(self):
        r, log = run('ensure_job digest "0 9 * * *" "new prompt" --script d.py', existing="digest", converge="yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log, ["hermes cron list", "hermes cron edit digest --schedule 0 9 * * * --prompt new prompt"])
        self.assertIn("schedule and prompt", r.stdout)

    def test_converge_on_a_script_only_job_sets_only_the_schedule(self):
        r, log = run('ensure_job watch "*/5 * * * *" --no-agent --script w.py', existing="watch", converge="yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log[-1], "hermes cron edit watch --schedule */5 * * * *")
        self.assertNotIn("prompt", r.stdout)

    def test_converge_still_creates_a_missing_job(self):
        r, log = run('ensure_job digest "0 9 * * *" "p" --script d.py', existing="other", converge="yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(log[-1].startswith("hermes cron create "))

    def test_a_different_hermes_command_prefix_is_used_throughout(self):
        r, log = run('hermes_cli=(hermes -p security)\nensure_job sec "15 9 * * *" "p" --script s.py', existing="sec", converge="yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log[0], "hermes -p security cron list")
        self.assertTrue(log[1].startswith("hermes -p security cron edit sec "))


class Callers(unittest.TestCase):
    def test_every_setup_script_that_makes_jobs_sources_the_helper_and_takes_converge(self):
        here = HELPER.parent
        for name in SETUPS:
            text = (here / name).read_text()
            self.assertIn("cron-job.sh", text, name)
            self.assertIn("converge", text, name)
            self.assertNotIn("cron create", text, f"{name} should create jobs through ensure_job")

    def test_no_bootstrap_script_creates_a_cron_job_on_its_own(self):
        for script in HELPER.parent.glob("*.sh"):
            if script.name != HELPER.name:
                self.assertNotIn("cron create", script.read_text(), script.name)

    def test_the_tarballs_of_the_two_root_scripts_carry_the_helper(self):
        text = (HELPER.parent / "bootstrap-all.sh").read_text()
        for setup in ("security-setup.sh", "scanner-setup.sh"):
            self.assertIn(f"bootstrap/{setup} bootstrap/cron-job.sh", text)

    def test_a_job_name_inside_another_name_is_not_a_match(self):
        r, log = run('ensure_job watch "*/5 * * * *" --no-agent --script w.py', existing="alarm-watch  */5 * * * *", converge="yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(log[-1].startswith("hermes cron create "), log)


if __name__ == "__main__":
    unittest.main()
