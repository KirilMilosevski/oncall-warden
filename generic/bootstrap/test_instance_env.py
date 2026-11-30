"""instances/example.env names every value the bootstrap scripts and service templates read, and nothing else.

A stranger rebuilds the server from a copy of example.env, so a ${VAR} a script reads that the example lacks is a
step they cannot finish, and a key nothing reads is a value they fill in for nothing.
"""

import re
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "instances" / "example.env"
SCANNED = [REPO / "generic" / "bootstrap", REPO / "generic" / "services"]

# Names a script reads that are not instance values, each with the reason.
NOT_INSTANCE = {
    # Where the repo copy sits on the server for this one run: the docs pass them on the command line.
    "AWS_TOOLS_SRC": "per-run path",
    "GITHUB_TOOLS_SRC": "per-run path",
    "VAULT_TOOLS_SRC": "per-run path",
    "CODER_SRC": "per-run path",
    "CONVERGE": "per-run choice: set to yes on the command line to bring existing cron jobs to this release",
    "LOG_ROOT": "a test seam of gateway-logdirs.sh; on a server it is /var/log",
    "CODER_INSTANCE_ENV": "per-run path",
    "EXPECT_GATEWAY": "set by the caller of install-check.sh: stopped before the logins, running after",
    "CODER_RULES_SRC": "per-run path",
    "CODER_PLUGIN_SRCS": "per-run path",
    "NOTES_SRC": "per-run path",
    "SCANNER_SRC": "per-run path",
    "SECURITY_SRC": "per-run path",
    "POSTURE_SRC": "per-run path",
    "POSTURE_ACCOUNT_ID": "passed on from AWS_ACCOUNT_ID by bootstrap-all.sh",
    # A consent the owner gives on the command line for each install, never kept in a file.
    "ACCEPT_SUBSCRIPTION_TERMS": "per-run consent",
    # Overrides the tests use; the defaults are the server's paths.
    "UNIT_DIR": "test override",
    # Set by the login, by sudo and by /etc/os-release.
    "HOME": "set by the login",
    "MAINPID": "set by systemd for the unit's reload command",
    "SUDO_UID": "set by sudo",
    "UBUNTU_CODENAME": "set by /etc/os-release",
    "VERSION_CODENAME": "set by /etc/os-release",
}
# Families of keys named after a repo (CODER_TEST_<NAME>); the example shows them as comments.
PATTERN_PREFIXES = ("CODER_TEST_", "CODER_CI_PATHS_")


def keys(env_file):
    return {m.group(1) for m in re.finditer(r"^([A-Z_][A-Z0-9_]*)=", env_file.read_text(), re.M)}


def scanned_files():
    return [f for d in SCANNED for f in sorted(d.iterdir())
            if f.is_file() and not f.name.startswith("test_") and f.name != "fake_server.py"]  # a test helper


def read_vars():
    """Every $VAR and ${VAR} in the scanned files, minus names the same file assigns itself.

    The skip assumes the file's own assignment comes before its reads, as for HERMES_BOT_USERS, which
    sandbox-firewall.sh sets empty and then loads from the server's env file, not from the instance.
    """
    found = set()
    for f in scanned_files():
        text = f.read_text()
        assigned = set(re.findall(r"^\s*(?:local |export |readonly )?([A-Z_][A-Z0-9_]*)=", text, re.M))
        found |= set(re.findall(r"\$\{?([A-Z_][A-Z0-9_]*)", text)) - assigned
    return found


class TestExampleEnv(unittest.TestCase):
    def test_every_read_value_is_in_the_example(self):
        missing = read_vars() - keys(EXAMPLE) - NOT_INSTANCE.keys()
        self.assertEqual(missing, set(), "add these to instances/example.env, or to NOT_INSTANCE with a reason")

    def test_every_exception_is_still_read(self):
        self.assertEqual(NOT_INSTANCE.keys() - read_vars(), set(), "stale NOT_INSTANCE entries")

    def test_every_example_key_is_read_somewhere(self):
        tracked = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "generic", "docs/setup"], capture_output=True,
                                 text=True, check=True).stdout.split("\0")
        # The setup docs count: some steps source the instance file and pass a value on as an argument.
        code = "\n".join((REPO / f).read_text() for f in tracked
                          if f and not Path(f).name.startswith("test_"))
        unread = {k for k in keys(EXAMPLE) if not re.search(rf"\b{k}\b", code)}
        self.assertEqual(unread, set(), "keys in example.env that nothing in generic/ or docs/setup/ reads")

    def test_instances_use_only_example_keys(self):
        example = keys(EXAMPLE)
        for env in sorted((REPO / "instances").glob("*/*.env")):
            extra = {k for k in keys(env) - example if not k.startswith(PATTERN_PREFIXES)}
            self.assertEqual(extra, set(), f"{env.name} has keys example.env lacks")

    def test_every_instance_file_is_valid_shell(self):
        # The docs send the file ahead of a script into `bash -s`, so a syntax error stops every install step.
        for env in [EXAMPLE, *sorted((REPO / "instances").glob("*/*.env"))]:
            run = subprocess.run(["bash", "-n", str(env)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, f"{env.name}: {run.stderr}")

    def test_sourcing_keeps_values_with_parentheses(self):
        line = 'CODER_ALLOWED_TOOLS="Read,Bash(git diff --staged),Agent"\n'
        run = subprocess.run(["bash", "-c", 'eval "$1"; printf %s "$CODER_ALLOWED_TOOLS"', "_", line],
                             capture_output=True, text=True, check=True)
        self.assertEqual(run.stdout, "Read,Bash(git diff --staged),Agent")


if __name__ == "__main__":
    unittest.main()
