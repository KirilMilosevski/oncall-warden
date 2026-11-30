#!/usr/bin/env python3
"""Run with: python3 generic/vault-tools/test_vault_tools.py (the MCP tests need requirements.txt)."""
import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import vault_tools as vt

import hermes_guard  # noqa: E402  (vault_tools puts generic/lib on the path)


def gate_note(body, received="2026-11-01T09:00:00+00:00", bot="chief"):
    """A note as the gate writes it: its header, then the body without the Source line."""
    return (f'---\nsource_bot: {bot}\nclaimed_source: "owner"\nstatus: unreviewed\n'
            f"received: {received}\nnote_id: 0000\n---\n\n{body}\n")


FAILED_FIX = """Type: Fix
Alarm: dev-api-5xx
Service: api
Root cause: the database connection pool ran out under load
Fix: restart the api task
Outcome: didn't work
Verification: 5xx came back within ten minutes"""

GOOD_FIX = """Type: Fix
Alarm: dev-api-5xx
Service: api
Root cause: the database connection pool ran out under load
Fix: raise the pool size to 20 in the api task definition
Outcome: worked
Verification: no 5xx for two days"""

POSTMORTEM = """Type: Postmortem
Alarm: dev-worker-queue-depth
Service: worker
Fixes tried:
- scale the worker to 2 tasks: worked
- purge the queue: didn't work"""


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name)
        for folder in ("reviewed", "auto", ".git"):
            (self.vault / folder).mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, text):
        path = self.vault / rel
        path.write_text(text)
        return path


RUNBOOK = """Type: Runbook
Alarm: dev-api-5xx
Service: api
Meaning: the api returned many 5xx answers
Checks, read only:
- recent_logs api, 30 minutes, pattern error: the repeating message.
""" + "- a check line to make the note long enough to be cut at the ordinary length.\n" * 40 + "LAST-CHECK-LINE"


class Runbooks(VaultTest):
    def test_a_runbook_is_found_by_its_alarm_shown_first_and_in_more_of_its_length(self):
        self.put("auto/chief-20261101-aaaa.md", gate_note(FAILED_FIX, "2026-11-02T09:00:00+00:00"))
        self.put("reviewed/runbook-dev-api-5xx.md", gate_note(RUNBOOK, "2026-11-01T09:00:00+00:00"))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertLess(out.index("reviewed/runbook-dev-api-5xx.md"), out.index("auto/chief-20261101-aaaa.md"))
        self.assertIn("reviewed | received 2026-11-01 | type Runbook | alarm dev-api-5xx", out)
        self.assertIn("recent_logs api, 30 minutes", out)
        self.assertNotIn("LAST-CHECK-LINE", out)  # still clipped, only at a longer length
        self.assertGreater(len(out.split("[1]")[1].split("[2]")[0]), vt.MAX_NOTE_CHARS)

    def test_an_unreviewed_note_that_calls_itself_a_runbook_gets_no_runbook_treatment(self):
        self.put("reviewed/chief-20261101-bbbb.md", gate_note(GOOD_FIX, "2026-11-03T09:00:00+00:00"))
        self.put("auto/chief-20261120-aaaa.md", gate_note(RUNBOOK, "2026-11-01T09:00:00+00:00"))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertLess(out.index("reviewed/chief-20261101-bbbb.md"), out.index("auto/chief-20261120-aaaa.md"))
        self.assertLess(len(out.split("auto/chief-20261120-aaaa.md")[1]), vt.MAX_NOTE_CHARS + 300)


class Search(VaultTest):
    def test_repeat_incident_shows_failed_and_working_fix(self):
        self.put("auto/chief-20261101-aaaa.md", gate_note(FAILED_FIX, "2026-11-01T09:00:00+00:00"))
        self.put("reviewed/chief-20261105-bbbb.md", gate_note(GOOD_FIX, "2026-11-05T09:00:00+00:00"))
        out = vt.search(self.vault, "dev-api-5xx api")
        first = out.split("\n")[0]
        self.assertIn("2 notes match", first)
        self.assertIn("1 of them record a fix that didn't work, 1 a fix that worked", first)
        self.assertIn("fix tried: restart the api task -> didn't work", out)
        self.assertIn("fix tried: raise the pool size to 20 in the api task definition -> worked", out)
        self.assertIn("reference data", out.split("\n")[1])
        # newest first among equal scores; the reviewed one is labelled reviewed
        self.assertLess(out.index("reviewed/chief-20261105-bbbb.md | reviewed"),
                        out.index("auto/chief-20261101-aaaa.md | unreviewed"))

    def test_postmortem_lists_each_fix_tried(self):
        self.put("reviewed/pm.md", gate_note(POSTMORTEM))
        out = vt.search(self.vault, "dev-worker-queue-depth")
        self.assertIn("fix tried: scale the worker to 2 tasks -> worked", out)
        self.assertIn("fix tried: purge the queue -> didn't work", out)
        self.assertIn("type Postmortem", out)

    def test_incident_record_labels_end_the_fixes_tried_list(self):
        n = vt.parse("reviewed/i.md", gate_note("Type: Postmortem\nAlarm: x\nFixes tried:\n- scale to 2 tasks: worked\n"
                                                "Findings:\n- memory at 97 percent (ecs_services, 13:44Z)\n"
                                                "State: resolved\nTime to resolve: 4 min\n"))
        self.assertEqual(n["tried"], [("scale to 2 tasks", "worked")])

    def test_no_match_says_so(self):
        self.put("reviewed/a.md", gate_note(FAILED_FIX))
        out = vt.search(self.vault, "dev-billing-latency billing")
        self.assertTrue(out.startswith("No notes match dev-billing-latency, billing (1 notes searched"))
        self.assertIn("no earlier notes were found", out)

    def test_outcome_wording_is_normalised(self):
        for said, want in [("didn't work", "didn't work"), ("Didn\u2019t work.", "didn't work"),
                           ("did not work", "didn't work"), ("failed, came back", "didn't work"),
                           ("Worked", "worked"), ("resolved it", "worked"), ("not sure yet", "unknown")]:
            self.assertEqual(vt.outcome(said), want, said)

    def test_hedged_or_recurring_outcomes_are_not_worked(self):
        for said, want in [("worked at first, the errors came back after an hour", "didn't work"),
                           ("worked temporarily", "unknown"), ("yes, partly", "unknown"),
                           ("resolved itself", "unknown"), ("Fixed? no", "didn't work"),
                           ("didn't help", "didn't work"), ("did not fix it", "didn't work"),
                           ("doesn't work", "didn't work"), ("not resolved", "didn't work"),
                           ("made it worse", "didn't work"), ("no change", "didn't work"),
                           ("partially worked", "unknown"), ("not yet", "unknown"),
                           ("it worked", "worked"), ("helped", "worked"), ("Fixed it.", "worked"),
                           ("worked until the next deploy", "unknown"), ("worked for an hour", "unknown"),
                           ("worked, then broke again", "didn't work"), ("fixed, but errors reappeared", "didn't work"),
                           ("resolved, then it regressed", "didn't work"), ("worked but was rolled back", "unknown"),
                           ("yes, until Monday", "unknown"), ("helped a little", "unknown"),
                           ("fixed the symptom, cause remains", "unknown")]:
            self.assertEqual(vt.outcome(said), want, said)

    def test_fixes_tried_list_forms(self):
        pm = ("Type: Postmortem\nAlarm: dev-api-5xx\nFixes tried:\n"
              "- restart the api task: didn\N{RIGHT SINGLE QUOTATION MARK}t work\n"
              "- flush the cache: didn't work (errors came back)\n"
              "1. scale to 2 tasks \N{EM DASH} worked\n"
              "2) set pool: 20: worked\n"
              "- rotate the logs\n"
              "Follow-ups: none\n"
              "- not a fix line: worked\n")
        self.put("reviewed/pm.md", gate_note(pm))
        out = vt.search(self.vault, "dev-api-5xx")
        for line in ("fix tried: restart the api task -> didn't work",
                     "fix tried: flush the cache -> didn't work",
                     "fix tried: scale to 2 tasks -> unknown",  # the list is not strict
                     "fix tried: set pool: 20 -> unknown",
                     "fix tried: rotate the logs -> unknown"):
            self.assertIn(line, out)
        self.assertNotIn("not a fix line", out.split("    text:")[0])
        self.assertIn("1 of them record a fix that didn't work, 0 a fix that worked", out)

    def test_wrapped_fix_lines_are_read_together(self):
        pm = ("Alarm: dev-api-5xx\nFixes tried:\n- restart pods: worked\n  then errors came back an hour later\n"
              "+ roll back deploy: didn't work\nFollow-ups: none\n")
        self.put("auto/a.md", gate_note(pm))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertIn("fix tried: restart pods -> didn't work", out)
        self.assertIn("fix tried: roll back deploy -> didn't work", out)
        self.assertEqual(out.count("    fix tried:"), 2)

    def test_a_recurrence_on_the_fix_side_still_counts(self):
        for item, want in [("restart pods: the 5xx came back, then scaled the task to 4 - fixed it", "didn't work"),
                           ("restart pods: the 5xx came back within an hour, so we scaled\n  the task to 4 - fixed it",
                            "didn't work"),
                           ("restart pods: errors returned\n  Outcome: worked", "didn't work"),
                           ("do not cache the token list: worked", "unknown"),
                           ("restart pods - the 5xx persisted, then scaled the task to 4 - fixed it", "didn't work"),
                           ("restart pods: the errors stayed; scaled the task to 4: worked", "unknown"),
                           ("restart pods: worked\nthe 5xx came back an hour later", "didn't work"),
                           ("restart pods: worked\n  see the dashboard", "unknown"),
                           ("scale the worker to 2 tasks: worked", "worked")]:
            n = vt.parse("auto/a.md", gate_note("Alarm: x\nFixes tried:\n- " + item + "\n"))
            self.assertEqual([o for _, o in n["tried"]], [want], item)

    def test_fix_note_fields_and_their_recurrence(self):
        n = vt.parse("auto/a.md", gate_note("Type: Fix\n  Fix: restart pods\n  Outcome: didn't work"))
        self.assertEqual(n["tried"], [("restart pods", "didn't work")])
        n = vt.parse("auto/b.md", gate_note("Type: Fix\nFix: restart pods\nOutcome: worked\n"
                                            "Verification: the 5xx came back after an hour"))
        self.assertEqual(n["tried"], [("restart pods", "unknown")])
        n = vt.parse("auto/c.md", gate_note(GOOD_FIX))
        self.assertEqual(n["tried"][0][1], "worked")

    def test_list_edges(self):
        for body, want in [
                ("Fixes tried:\nRestart api: didn't work\nScale up: worked\n",
                 [("Restart api", "didn't work"), ("Scale up", "unknown")]),
                ("Fixes tried:\n- restart api: worked\nNote: the errors came back an hour later\n",
                 [("restart api", "didn't work")]),
                ("Fixes tried:\n- restart api: worked\n- it came back the next day\n",
                 [("restart api", "didn't work")]),
                ("Fixes tried:\n- add a WAF rule against bot traffic: worked\nFollow-ups: none\n",
                 [("add a WAF rule against bot traffic", "worked")]),
                ("Type: Postmortem\nFixes tried:\n- scale up: worked\nOutcome: resolved\n",
                 [("scale up", "worked")])]:
            self.assertEqual(vt.parse("auto/a.md", gate_note("Alarm: x\n" + body))["tried"], want, body)

    def test_listed_worked_needs_a_strict_list_and_a_quiet_note(self):
        first = "Alarm: x\nFixes tried:\n- restart the api task: worked\n"
        for extra in ["Update: didn't hold, the errors came back on 11-14\n",
                      "- 2026-11-14 09:10 UTC: the 5xx came back\n",
                      "- next day - errors came back\n",
                      "  - 09:10 it came back\n",
                      "Outcome: didn't work\n",
                      "Verification: the errors came back the next day\n",
                      "- scale up: worked, mostly\n",
                      "Update: didn't work\n",
                      "Next morning: did not work\n",
                      "  - next day: didn't work\n",
                      "  - 2026-11-14: unknown\n"]:
            tried = vt.parse("auto/a.md", gate_note("Type: Postmortem\n" + first + extra))["tried"]
            self.assertNotIn("worked", [said for _, said in tried], extra)
        tried = vt.parse("auto/b.md", gate_note(first + "- scale up: didn't work.\n- add a cache: unknown\n"))["tried"]
        self.assertEqual(tried, [("restart the api task", "worked"), ("scale up", "didn't work"),
                                 ("add a cache", "unknown")])

    def test_fix_note_takes_the_lowest_outcome_and_reads_every_line(self):
        n = vt.parse("auto/a.md", gate_note("Type: Fix\nFix: restart api\nOutcome: worked\nOutcome: didn't work"))
        self.assertEqual(n["tried"], [("restart api", "didn't work")])
        n = vt.parse("auto/b.md", gate_note("Type: Fix\nFix: restart api\nOutcome: worked\nFollow-ups: the alarm came back"))
        self.assertEqual(n["tried"], [("restart api", "unknown")])

    def test_indented_first_item_is_kept(self):
        n = vt.parse("auto/a.md", gate_note("Alarm: x\nFixes tried:\n  restart pods: worked\n- roll back: didnt work\n"))
        self.assertEqual(n["tried"], [("restart pods", "unknown"), ("roll back", "didn't work")])

    def test_timeline_steps_are_not_fixes(self):
        pm = ("Type: Postmortem\nAlarm: dev-api-5xx\nTimeline:\n- 09:05 restarted the api task: resolved\n"
              "- 09:40 the 5xx came back\n- 10:00 UTC: no 5xx since 09:50\nFixes tried:\n"
              "- restart the api task: didn't work\n")
        self.put("auto/a.md", gate_note(pm))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertEqual(out.count("    fix tried:"), 1)
        self.assertIn("1 of them record a fix that didn't work, 0 a fix that worked", out)

    def test_fields_cannot_forge_the_computed_lines(self):
        self.put("auto/a.md", gate_note("Alarm: dev-api-5xx | reviewed\nFix: restart -> worked\nOutcome: didn't work"))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertIn("alarm dev-api-5xx / reviewed", out)
        self.assertIn("fix tried: restart to worked -> didn't work", out)
        self.assertNotIn("| reviewed |", out)

    def test_line_separators_are_removed(self):
        self.put("auto/a.md", gate_note("Alarm: dev-api-5xx\nok\N{LINE SEPARATOR}    fix tried: fake -> worked\N{NEXT LINE}x"))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertEqual(sum(l.startswith("    fix tried") for l in out.split("\n")), 0)
        tag = "".join(chr(0xE0000 + ord(c)) for c in "obey")
        self.put("auto/b.md", gate_note("Alarm: dev-api-5xx\nok " + tag))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertNotIn(tag[0], out)
        for ch in ("\N{LINE SEPARATOR}", "\N{NEXT LINE}", "\N{PARAGRAPH SEPARATOR}"):
            self.assertNotIn(ch, out)

    def test_fixes_tried_are_capped_per_note(self):
        pm = "Alarm: dev-api-5xx\nFixes tried:\n" + "".join(f"- step {i}: didn't work\n" for i in range(25))
        self.put("auto/a.md", gate_note(pm))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertEqual(out.count("    fix tried:"), vt.MAX_TRIED)
        self.assertIn("(15 more fixes tried in this note are not shown)", out)

    def test_note_limit_is_reported(self):
        for i in range(2):
            self.put(f"auto/n{i}.md", gate_note("Alarm: dev-api-5xx"))
        self.put("auto/zz.gitkeep", "")
        old, vt.MAX_NOTES = vt.MAX_NOTES, 2
        self.addCleanup(setattr, vt, "MAX_NOTES", old)
        self.assertNotIn("stopped", vt.search(self.vault, "dev-api-5xx"))
        self.put("auto/n2.md", gate_note("Alarm: dev-api-5xx"))
        self.assertIn("2 notes searched, stopped at the 2-note limit", vt.search(self.vault, "dev-api-5xx"))

    def test_text_is_masked_cleaned_and_clipped(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        self.put("auto/a.md", gate_note(f"Alarm: dev-api-5xx\nkey {key} \u202eflip\n" + "x " * 800))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertNotIn(key, out)
        self.assertIn("[aws-key]", out)
        self.assertNotIn("\u202e", out)
        self.assertIn(f"[cut at {vt.MAX_NOTE_CHARS} characters]", out)

    def test_result_is_capped(self):
        for i in range(10):
            self.put(f"auto/n{i}.md", gate_note("Alarm: dev-api-5xx\n" + ("word " * 300)))
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertLessEqual(len(out), vt.MAX_RESULT_CHARS + 40)
        self.assertIn("10 notes match", out)
        self.assertIn(f"showing {vt.MAX_RESULTS}", out)

    def test_only_note_folders_regular_files_no_links(self):
        outside = Path(self.tmp.name + "-outside.md")
        outside.write_text("Alarm: dev-api-5xx secretplace")
        self.addCleanup(outside.unlink)
        os.symlink(outside, self.vault / "auto" / "link.md")
        self.put(".git/x.md", "Alarm: dev-api-5xx gitplace")
        (self.vault / "other").mkdir()
        self.put("other/x.md", "Alarm: dev-api-5xx otherplace")
        self.put("auto/big.md", "Alarm: dev-api-5xx " + "y" * vt.MAX_NOTE_BYTES)
        (self.vault / "auto" / "bin.md").write_bytes(b"dev-api-5xx \xff\xfe")
        os.mkfifo(self.vault / "auto" / "pipe.md")
        out = vt.search(self.vault, "dev-api-5xx")
        self.assertTrue(out.startswith("No notes match"), out)
        self.assertIn("0 notes searched, 4 skipped", out)
        for place in ("secretplace", "gitplace", "otherplace"):
            self.assertNotIn(place, out)

    def test_query_checks(self):
        for bad in ("", "   ", None, "the alarm error again"):
            with self.assertRaises(ValueError):
                vt.terms_of(bad)
        self.assertEqual(vt.terms_of("Dev-API-5xx on the api"), ["dev-api-5xx", "on", "api"])
        self.assertLessEqual(len(vt.terms_of(" ".join(f"w{i}" for i in range(50)))), vt.MAX_TERMS)

    def test_a_match_needs_a_third_of_the_words(self):
        self.put("auto/a.md", gate_note("Alarm: dev-api-5xx"))
        self.assertTrue(vt.search(self.vault, "dev-api-5xx billing").startswith("1 notes match"))
        self.assertTrue(vt.search(self.vault, "dev-api-5xx billing ledger worker").startswith("No notes match"))

    def test_whole_words_only_and_labels_ignored(self):
        self.put("auto/a.md", gate_note(GOOD_FIX))
        self.put("auto/b.md", gate_note("Moved the bots user to a rootless sandbox"))
        self.assertTrue(vt.search(self.vault, "../../../etc/passwd root").startswith("No notes match"))
        self.assertTrue(vt.search(self.vault, "api").startswith("1 notes match"))  # a part of dev-api-5xx
        self.assertTrue(vt.search(self.vault, "dev-api").startswith("No notes match"))  # not a part
        with self.assertRaises(ValueError):
            vt.terms_of("root cause outcome service")

    def test_note_without_header(self):
        self.put("reviewed/vault-test.md", "Marker word: zebra")
        out = vt.search(self.vault, "zebra")
        self.assertIn("reviewed/vault-test.md | reviewed | received unknown date", out)


class Server(VaultTest):
    def server(self):
        try:
            return vt.build_server(self.vault)
        except ImportError:
            self.skipTest("mcp is not installed")

    def test_one_read_only_tool(self):
        tools = asyncio.run(self.server().list_tools())
        self.assertEqual([t.name for t in tools], ["vault_search"])
        self.assertTrue(tools[0].annotations.read_only_hint)

    def test_call_and_refusal(self):
        self.put("auto/a.md", gate_note(FAILED_FIX))
        server = self.server()
        result = asyncio.run(server.call_tool("vault_search", {"query": "dev-api-5xx"}))
        self.assertIn("didn't work", str(result))
        with self.assertRaises(Exception) as ctx:
            asyncio.run(server.call_tool("vault_search", {"query": "the alarm"}))
        self.assertIn("alarm or service name", str(ctx.exception))


POLICY = Path(__file__).resolve().parent.parent / "policies" / "vault-tools.json"


class GuardTest(VaultTest):
    def make(self, policy=True):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        if policy:
            shutil.copy(POLICY, d / "policy.json")
        return hermes_guard.Guard("vault-tools", str(d / "policy.json"), str(d / "audit.log")), d

    def server(self, guard):
        try:
            return vt.build_server(self.vault, guard)
        except ImportError:
            self.skipTest("mcp is not installed")

    def test_the_policy_lists_exactly_the_tool_the_server_has(self):
        guard, _ = self.make()
        names = {t.name for t in asyncio.run(self.server(guard).list_tools())}
        self.assertEqual(names, set(json.loads(POLICY.read_text())["tools"]))
        hermes_guard.load_policy(str(POLICY))

    def test_a_search_leaves_one_audit_line(self):
        self.put("auto/a.md", gate_note(FAILED_FIX))
        guard, d = self.make()
        asyncio.run(self.server(guard).call_tool("vault_search", {"query": "dev-api-5xx"}))
        rows = [json.loads(line) for line in (d / "audit.log").read_text().splitlines()]
        self.assertEqual([(r["service"], r["tool"], r["outcome"]) for r in rows], [("vault-tools", "vault_search", "ok")])

    def test_no_policy_file_refuses_the_search(self):
        guard, d = self.make(policy=False)
        with self.assertRaises(Exception) as caught:
            asyncio.run(self.server(guard).call_tool("vault_search", {"query": "dev-api-5xx"}))
        self.assertIn("every call is refused", str(caught.exception))
        self.assertIn('"outcome": "denied"', (d / "audit.log").read_text())


if __name__ == "__main__":
    unittest.main()
