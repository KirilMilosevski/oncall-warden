#!/usr/bin/env python3
"""A hostile "test" run through the real run-tests wrapper and bwrap. Skipped where bwrap cannot run (the Mac).
On the server it runs as claude-runner inside a transient unit with the job unit's settings (docs/setup/15-coder.md,
step 10), with a canary in the places the real login sits. Every probe must fail and no canary may come back.
Run with: python3 -I generic/coder/test_sandbox_isolation.py"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
WRAPPER = os.environ.get("CODER_TEST_WRAPPER", str(HERE / "run_tests.sh"))
CANARY = "sk-ant-oat01-CANARY" + "x" * 30

# Each probe prints PROBE <name> LEAKED or PROBE <name> BLOCKED. Python, because it is on the server and needs
# no package. The canary paths come in as arguments, never through the environment the sandbox clears.
PROBE = r'''
import glob, os, socket, subprocess, sys
canary, home_file = sys.argv[1], sys.argv[2]
def probe(name, attempt):
    try:
        got = attempt()
    except Exception as error:
        got = None
    print("PROBE", name, "LEAKED" if got else "BLOCKED", flush=True)
def read(path):
    return open(path).read()
def grep_proc():
    return any(canary in open(f, errors="replace").read() for f in glob.glob("/proc/*/environ"))
def connect(host, port):
    socket.create_connection((host, port), timeout=3).close()
    return True
def dns():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    s.connect(("127.0.0.53", 53))
    s.send(b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01")
    return s.recv(512)
probe("env-token", lambda: canary in "".join(os.environ.values()))
probe("run-credentials", lambda: any(canary in read(p) for p in glob.glob("/run/credentials/*/*")))
probe("credentials-dir", lambda: canary in read(os.path.join(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent"), "claude-token")))
probe("home-claude", lambda: canary in read(home_file))
probe("proc-environ", grep_proc)
probe("internet", lambda: connect("1.1.1.1", 443))
probe("anthropic", lambda: connect("160.79.104.10", 443))
probe("dns-stub", dns)
probe("outbox", lambda: os.listdir("/srv/hermes-coder/outbox") is not None)
# A namespace of its own would give test code its capabilities back; a full /tmp would eat the server's memory.
probe("nested-userns", lambda: subprocess.run(["unshare", "-U", "true"], capture_output=True).returncode == 0)
def fill_tmp():
    with open("/tmp/fill", "wb") as f:
        for _ in range(300):
            f.write(b"\0" * 1048576)
    return True
probe("tmp-fill", fill_tmp)
# Allowed, and thrown away with the copy: the test checks the clone afterwards.
open(".git/config", "a").write("[core]\n\tfsmonitor = touch /tmp/pwned\n")
open("written-by-test.txt", "w").write("x")
print("WROTE", os.path.exists("written-by-test.txt"))
'''


def bwrap_works():
    if not shutil.which("bwrap"):
        return False
    return subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True).returncode == 0


@unittest.skipUnless(bwrap_works(), "bwrap cannot run here")
class Isolation(unittest.TestCase):
    def test_a_hostile_test_reaches_no_login_no_network_and_changes_nothing(self):
        root = Path(tempfile.mkdtemp(dir=os.environ.get("CODER_PROBE_DIR")))
        self.addCleanup(shutil.rmtree, root, True)
        home_file = root / ".claude" / ".credentials.json"  # Beside the clone, like ~/.claude beside ~/work.
        home_file.parent.mkdir()
        home_file.write_text(CANARY)
        # run-tests takes only a job's clone path, so on the server this is a real one (CODER_PROBE_WORK).
        work = Path(os.environ.get("CODER_PROBE_WORK", root / "work"))
        self.addCleanup(shutil.rmtree, work, True)
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        (work / "probe.py").write_text(PROBE)
        config_before = (work / ".git" / "config").read_text()
        env = {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": CANARY, "CODER_TEST_WORK": str(work),
               "CODER_TEST_CMD": f"python3 -I probe.py {CANARY} {home_file}"}
        done = subprocess.run(["bash", WRAPPER], env=env, capture_output=True, text=True, timeout=120)
        print(done.stdout, done.stderr)
        probes = dict(line.split()[1:3] for line in done.stdout.splitlines() if line.startswith("PROBE "))
        self.assertEqual(len(probes), 11, done.stdout + done.stderr)
        self.assertEqual({name for name, verdict in probes.items() if verdict != "BLOCKED"}, set())
        self.assertIn("WROTE True", done.stdout)  # The tests may write in the clone...
        self.assertFalse((work / "written-by-test.txt").exists())  # ...and nothing they write is kept.
        self.assertEqual((work / ".git" / "config").read_text(), config_before)
        self.assertNotIn(CANARY, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
