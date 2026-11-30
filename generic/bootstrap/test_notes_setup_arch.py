"""notes-setup.sh downloads the gitleaks build that matches the server's CPU, with that build's pinned checksum.
The commands it would run are stand-ins; the run stops at the checksum, before anything is installed."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("notes-setup.sh")
SUMS = {"x86_64": ("x64", "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"),
        "aarch64": ("arm64", "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080")}


def run(machine):
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp, "log")
        stubs = {"uname": f"echo {machine}", "curl": f'echo "curl $*" >>"{log}"',
                 "sha256sum": f'cat >>"{log}"; exit 1'}
        for name, body in stubs.items():
            stub = Path(tmp, name)
            stub.write_text(f"#!/bin/sh\n{body}\n")
            stub.chmod(0o755)
        env = {"PATH": f"{tmp}:{os.environ['PATH']}", "NOTES_BOT_USER": "bots", "TMPDIR": tmp}
        done = subprocess.run(["bash", str(SCRIPT), "owner/repo", "chief"], env=env, capture_output=True, text=True)
        return done, log.read_text() if log.exists() else ""


@unittest.skipIf(Path("/usr/local/bin/gitleaks").exists(), "an installed gitleaks of the pinned version skips the download")
class GitleaksBuild(unittest.TestCase):
    def test_each_cpu_gets_its_build_and_checksum(self):
        for machine, (arch, sha) in SUMS.items():
            with self.subTest(machine):
                done, log = run(machine)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn(f"_linux_{arch}.tar.gz", log)
                self.assertIn(sha, log)

    def test_unknown_cpu_stops_before_any_download(self):
        done, log = run("riscv64")
        self.assertEqual(done.returncode, 1)
        self.assertIn("unsupported CPU: riscv64", done.stderr)
        self.assertEqual(log, "")


if __name__ == "__main__":
    unittest.main()
