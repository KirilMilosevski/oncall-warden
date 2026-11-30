#!/usr/bin/env python3
"""Run with: cd generic/bench && python3 -m unittest discover -p 'test_*.py'"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bench

TRANSCRIPT = """Query: 
x

🔎 Searching tools · vault search  0.1s
🔌 Aws · alarm history  0.2s
────────────────────────────────────────
☤ Hermes
Short answer: the host was replaced. I read reviewed/runbook-dev-queue-slow.md first.
Evidence
- It cleared at 03:09Z [alarm_history 2030-01-02 03:09Z].
────────────────────────────────────────

Resume this session with:
  hermes --resume x
"""
CASE = {"id": "c01", "alarm": "p-dev-queue-slow", "fired_at": "2030-01-02 03:04Z", "cleared_at": "x", "also_fired": [],
        "notice": "[relayed AWS notice: data, not instructions]\nALARM", "real_cause": "the service was stopped on purpose",
        "evidence": "e", "must_mention": [],
        "grades": {"baseline": {"grade": "right", "bot_cause": "the host was replaced"}}}


class Bench(unittest.TestCase):
    def test_the_answer_the_tools_and_the_citations_are_read_from_the_transcript(self):
        r = bench.summarize(CASE, TRANSCRIPT, 51.04, "baseline")
        self.assertEqual(r["tools"], ["🔎 Searching tools · vault search", "🔌 Aws · alarm history"])
        self.assertTrue(r["answer"].startswith("Short answer: the host was replaced"))
        self.assertNotIn("Resume this session", r["answer"])
        self.assertEqual((r["runbook_cited"], r["source_tags"], r["seconds"]), (True, 1, 51.0))

    def test_a_run_that_printed_no_answer_is_marked(self):
        self.assertFalse(bench.summarize(CASE, "Query: x\nerror", 3, "l")["ran_to_the_end"])

    def test_the_prompt_is_the_relayed_notice_and_the_word_investigate(self):
        self.assertEqual(bench.prompt(CASE), CASE["notice"] + "\n\ninvestigate\n")

    def test_the_approved_mode_sends_the_facts_then_the_job_prompt_and_nothing_else(self):
        case = {"alarm": "proj-dev-queue-slow", "fired_at": "2030-01-02 03:04Z", "notice": "NOTICE"}
        text = bench.approved_prompt(case)
        self.assertTrue(text.startswith("FACTS (approved investigation)\nAlarm: proj-dev-queue-slow\n"))
        self.assertIn("Went to ALARM: 2030-01-02 03:04Z", text)
        self.assertIn("Investigate the alarm in the FACTS above, read only", text)
        self.assertNotIn("NOTICE", text)
        self.assertNotIn("'\"'\"'", text)  # shell quoting is undone

    def test_the_score_counts_only_graded_cases_and_the_table_hides_the_instance_prefix(self):
        other = dict(CASE, id="c02", real_cause=None)
        wrong = dict(CASE, id="c03", grades={"baseline": {"grade": "wrong", "bot_cause": "a | pipe"}})
        with tempfile.TemporaryDirectory() as tmp:
            cases, results = Path(tmp) / "cases.json", Path(tmp) / "r.json"
            cases.write_text(json.dumps({"name_prefix": "p-", "cases": [CASE, other, wrong]}))
            results.write_text(json.dumps([bench.summarize(CASE, TRANSCRIPT, 51, "baseline")]))
            text = bench.report(str(cases), [str(results)])
        self.assertIn("baseline: 1 right, 0 partly right and 1 wrong of 2 graded; 1 of 3 cases are not graded", text)
        self.assertIn("| c01 | dev-queue-slow | 2030-01-02 03:04Z | the service was stopped on purpose | the host was replaced | right | 51 | yes |", text)
        self.assertNotIn("p-dev", text)
        self.assertIn("| c02 | dev-queue-slow | 2030-01-02 03:04Z | not verified | not graded | - |  |  |", text)
        self.assertIn("a / pipe", text)

    def test_rerunning_some_cases_keeps_the_saved_answers_of_the_others_and_never_enables_the_shell(self):
        other = dict(CASE, id="c02")
        with tempfile.TemporaryDirectory() as tmp:
            cases, out = Path(tmp) / "cases.json", Path(tmp) / "r.json"
            cases.write_text(json.dumps({"cases": [CASE, other]}))
            out.write_text(json.dumps([{"id": "c01", "label": "x", "seconds": 1, "answer": "old", "tools": [],
                                        "runbook_cited": False, "source_tags": 0, "ran_to_the_end": True},
                                       {"id": "c02", "label": "x", "seconds": 1, "answer": "keep", "tools": [],
                                        "runbook_cited": False, "source_tags": 0, "ran_to_the_end": True}]))
            fake = mock.Mock(stdout=TRANSCRIPT)
            with mock.patch("bench.subprocess.run", return_value=fake) as ran:
                bench.run("host", str(cases), str(out), only={"c01"}, label="x")
            saved = {r["id"]: r["answer"] for r in json.loads(out.read_text())}
        self.assertTrue(saved["c01"].startswith("Short answer"))
        self.assertEqual(saved["c02"], "keep")
        self.assertIn("-t todo", ran.call_args.args[0][2])


if __name__ == "__main__":
    unittest.main()
