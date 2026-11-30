#!/usr/bin/env python3
"""The live vault probe, tried on the real vault server (generic/vault-tools/vault_tools.py) off the live gateway.
The broken cases are the 2026-11-23 outage: the tool cannot append to its audit log. Needs the MCP package."""
import json
import os
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import probe_live as pl

HERE = Path(__file__).resolve().parent
POLICY = {"tools": {"vault_search": {"max_chars": 7000}}, "max_calls_per_day": 500, "max_chars_per_day": 1500000}

HARNESS = textwrap.dedent("""
    import sys
    sys.path[:0] = [{here!r}, {lib!r}]
    import hermes_guard
    import vault_tools
    guard = hermes_guard.Guard("vault-tools", {policy!r}, {audit!r})
    {start}
    vault_tools.build_server({vault!r}, guard).run("stdio")
""")


class ProbeOnTheRealServer(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "vault" / "reviewed").mkdir(parents=True)
        (self.dir / "vault" / "auto").mkdir()
        (self.dir / "vault" / "reviewed" / "fix-1.md").write_text(
            "---\nsource_bot: chief\nstatus: reviewed\nreceived: 2026-11-01T09:00:00+00:00\n---\n\nType: Fix\nAlarm: x\n")
        self.policy = self.dir / "policy.json"
        self.policy.write_text(json.dumps(POLICY))
        self.audit = self.dir / "vault-tools.log"

    def server(self, audit=None, policy=None, start=""):
        script = self.dir / "harness.py"
        script.write_text(HARNESS.format(here=str(HERE), lib=str(HERE.parent / "lib"), policy=str(policy or self.policy),
                                         audit=str(audit or self.audit), vault=str(self.dir / "vault"), start=start))
        return [sys.executable, "-I", str(script)]

    def test_a_working_server_answers_and_logs_the_search(self):
        first = pl.probe(self.server())
        self.assertRegex(first, r"^No notes match verify, probe \(1 notes searched")
        outcomes = [json.loads(line)["outcome"] for line in self.audit.read_text().splitlines()]
        self.assertEqual(outcomes, ["ok"])  # the call's own line: the log was written

    def test_the_outage_an_audit_log_that_cannot_be_written_fails_the_probe(self):
        # A read-only /var/log/hermes-guard makes os.open fail; a folder in the log's place fails the same way.
        self.audit.mkdir()
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.server())
        self.assertIn("vault_search returned an error", str(caught.exception))
        self.assertIn("audit log", str(caught.exception))

    def test_the_outage_at_start_up_fails_the_probe_with_the_servers_reason(self):
        # What main() does: start_guard writes its first audit line and the process exits when it cannot.
        self.audit.mkdir()
        start = f"hermes_guard.start_guard('vault-tools', {str(HERE)!r}, {str(self.dir)!r}, {str(self.audit)!r})"
        (self.dir / "pinned.sha256").write_text(hermes_guard_sums(HERE))
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.server(start=start))
        self.assertIn("exited", str(caught.exception))

    def test_a_vault_the_tool_cannot_read_fails_instead_of_answering_no_match(self):
        shutil.rmtree(self.dir / "vault" / "reviewed")
        (self.dir / "vault" / "reviewed").mkdir()  # empty: what an unreadable folder looks like to the search
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.server())
        self.assertIn("searched 0 notes", str(caught.exception))

    def test_a_missing_policy_fails_closed(self):
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.server(policy=self.dir / "nope.json"))
        self.assertIn("policy file", str(caught.exception))


def hermes_guard_sums(folder):
    sys.path.insert(0, str(HERE.parent / "lib"))
    import hermes_guard
    names = [n for n in os.listdir(folder) if not n.startswith(".") and n not in ("__pycache__", "venv")]
    return hermes_guard.pin_sums(str(folder), names)


SEC_HARNESS = textwrap.dedent("""
    import sys
    sys.path[:0] = [{here!r}, {lib!r}]
    import hermes_guard
    import security_tools
    guard = hermes_guard.Guard("security", {policy!r}, {audit!r})
    security_tools.build_server(guard, {items!r}, "").run("stdio")
""")
SEC_POLICY = {"tools": {"security_status": {"max_chars": 2000}, "security_findings": {"max_chars": 4000},
                        "security_explain": {"max_chars": 2000}}, "max_calls_per_day": 50, "max_chars_per_day": 50000}


class ProbeOnTheSecurityServer(unittest.TestCase):
    """The security bot's tool server, real, with a temporary scan result, policy and audit log."""
    SEC = HERE.parent / "security"

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.policy, self.audit, self.items = (self.dir / n for n in ("policy.json", "audit.log", "items.json"))
        self.policy.write_text(json.dumps(SEC_POLICY))
        self.target = pl.TARGETS["security tools"]

    def server(self):
        script = self.dir / "harness.py"
        script.write_text(SEC_HARNESS.format(here=str(self.SEC), lib=str(HERE.parent / "lib"), policy=str(self.policy),
                                             audit=str(self.audit), items=str(self.items)))
        return [sys.executable, "-I", str(script)]

    def test_a_working_server_with_a_scan_answers_and_logs(self):
        self.items.write_text(json.dumps({"scanned": "2026-11-24T05:00:00Z", "repos": ["app"], "items": [], "errors": []}))
        first = pl.probe(self.server(), self.target)
        self.assertRegex(first, r"^scan age ")
        self.assertEqual([json.loads(line)["outcome"] for line in self.audit.read_text().splitlines()], ["ok"])

    def test_no_scan_yet_still_proves_the_tool_starts_and_logs(self):
        first = pl.probe(self.server(), self.target)
        self.assertIn("no scan result yet", first)
        self.assertEqual([json.loads(line)["outcome"] for line in self.audit.read_text().splitlines()], ["error"])

    def test_the_outage_an_audit_log_that_cannot_be_written_fails_the_probe_even_with_no_scan(self):
        self.audit.mkdir()
        for scan in (False, True):  # the error path and the success path both refuse a call that cannot be logged
            if scan:
                self.items.write_text(json.dumps({"items": []}))
            with self.assertRaises(pl.Failed) as caught:
                pl.probe(self.server(), self.target)
            self.assertIn("audit log", str(caught.exception))

    def test_no_scan_yet_passes_only_when_the_scan_file_is_really_absent(self):
        self.assertEqual(pl.settle(pl.NO_SCAN_UP, lambda: False), pl.NO_SCAN_UP)
        with self.assertRaises(pl.Failed) as caught:  # the tool says the same words for a file it cannot read
            pl.settle(pl.NO_SCAN_UP, lambda: True)
        self.assertIn("cannot read it", str(caught.exception))
        self.assertEqual(pl.settle("scan age 2.0 hours", lambda: True), "scan age 2.0 hours")

    def test_it_runs_the_command_the_security_profile_gives_the_gateway(self):
        config = (HERE.parent / "profiles" / "security" / "config.append.yaml").read_text()
        self.assertIn(f"command: {pl.SECURITY_SERVER[0]}", config)
        self.assertIn(f'args: ["-I", "{pl.SECURITY_SERVER[2]}"]', config)
        self.assertEqual(sorted(self.target["tools"]), sorted(re.search(r"include: \[(.*?)\]", config).group(1).split(", ")))

    def test_a_server_with_the_wrong_tools_fails(self):
        with self.assertRaises(pl.Failed) as caught:
            pl.probe([sys.executable, "-I", "-c", ProbeOnStubs.OTHER_TOOLS], self.target)
        self.assertIn("expected exactly ['security_explain', 'security_findings', 'security_status']", str(caught.exception))


class ProbeOnStubs(unittest.TestCase):
    OTHER_TOOLS = textwrap.dedent("""
        import json, sys
        for line in sys.stdin:
            m = json.loads(line)
            if m.get("method") == "initialize":
                print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {}}), flush=True)
            elif m.get("method") == "tools/list":
                print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "other"}]}}), flush=True)
    """)

    def stub(self, code):
        return [sys.executable, "-I", "-c", textwrap.dedent(code)]

    def test_a_server_that_dies_at_start_reports_its_error_output(self):
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.stub("import sys; print('refusing to start: no policy', file=sys.stderr); sys.exit(1)"))
        self.assertRegex(str(caught.exception), r"exited \(code 1\).*refusing to start: no policy")

    def test_a_server_that_never_answers_fails_after_the_timeout(self):
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.stub("import time; time.sleep(30)"), timeout=1)
        self.assertIn("no answer within 1 s", str(caught.exception))

    def test_text_on_stdout_that_is_not_protocol_fails(self):
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.stub("print('hello', flush=True); import sys; sys.stdin.read()"))
        self.assertIn("not protocol", str(caught.exception))

    def test_a_server_with_other_tools_fails(self):
        code = """
            import json, sys
            for line in sys.stdin:
                m = json.loads(line)
                if m.get("method") == "initialize":
                    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {}}), flush=True)
                elif m.get("method") == "tools/list":
                    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "other"}]}}), flush=True)
        """
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.stub(code))
        self.assertIn("expected exactly ['vault_search']", str(caught.exception))

    def test_an_answer_that_is_not_a_search_result_fails(self):
        code = """
            import json, sys
            for line in sys.stdin:
                m = json.loads(line)
                out = {"initialize": {}, "tools/list": {"tools": [{"name": "vault_search"}]},
                       "tools/call": {"content": [{"type": "text", "text": "ok"}]}}.get(m.get("method"))
                if out is not None:
                    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": out}), flush=True)
        """
        with self.assertRaises(pl.Failed) as caught:
            pl.probe(self.stub(code))
        self.assertIn("not a search result", str(caught.exception))


class WhatTheProbeRuns(unittest.TestCase):
    def test_it_runs_the_command_user_and_folder_chief_config_gives_the_gateway(self):
        config = (HERE.parent / "bootstrap" / "chief-config.sh").read_text()
        for part in (*pl.SERVER, f"VAULT_TOOLS_DIR={pl.VAULT_DIR}"):
            self.assertIn(part.replace("VAULT_TOOLS_DIR=", '"VAULT_TOOLS_DIR":"'), config.replace("\\", ""))
        setup = (HERE.parent / "bootstrap" / "vault-tools-setup.sh").read_text()
        self.assertIn(f"sudo -u {pl.USER} ", setup)

    def test_it_enters_the_gateways_mount_namespace_before_it_drops_to_the_bots_user(self):
        argv = pl.enter_argv(4242)
        self.assertEqual(argv[:7], ["sudo", "-n", "nsenter", "--target", "4242", "--mount", "--"])
        self.assertEqual(argv[7:11], ["timeout", "-k", "5", str(pl.TIMEOUT + 10)])  # the limit runs as root, inside
        self.assertLess(argv.index("timeout"), argv.index("runuser"))
        self.assertEqual(argv[argv.index("runuser") + 1:argv.index("runuser") + 4], ["-u", "bots", "--"])

    def test_the_pid_must_be_a_number(self):
        with self.assertRaises(ValueError):
            pl.enter_argv("1; rm -rf /")

    def test_the_probe_query_is_a_search_the_tool_accepts(self):
        sys.path.insert(0, str(HERE))
        import vault_tools
        self.assertTrue(vault_tools.terms_of(pl.QUERY))
        self.assertEqual(re.match(pl.ANSWER, "No notes match verify, probe (7 notes searched; a match needs 1").group(1), "7")
        self.assertEqual(re.match(pl.ANSWER, "2 notes match a, b (9 notes searched, 1 skipped); showing 2").group(1), "9")


if __name__ == "__main__":
    unittest.main()
