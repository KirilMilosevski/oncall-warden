import datetime as dt
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import hermes_guard as hg  # noqa: E402

POLICY = {"tools": {"look": {"max_chars": 50}}, "max_calls_per_day": 3, "max_chars_per_day": 1000}


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.policy, self.log = os.path.join(self.dir.name, "policy.json"), os.path.join(self.dir.name, "audit.log")
        self.now = dt.datetime(2026, 11, 24, 10, tzinfo=dt.timezone.utc)
        self.write(POLICY)
        self.guard = hg.Guard("sec", self.policy, self.log, clock=lambda: self.now)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, doc):
        with open(self.policy, "w") as f:
            f.write(doc if isinstance(doc, str) else json.dumps(doc))

    def lines(self):
        with open(self.log) as f:
            return [json.loads(x) for x in f.read().splitlines()]

    def test_an_allowed_call_runs_and_is_logged(self):
        self.assertEqual(self.guard.run("look", "x", lambda: "hello"), "hello")
        self.assertEqual([(r["tool"], r["outcome"], r["chars"]) for r in self.lines()], [("look", "ok", 5)])

    def test_a_tool_not_in_the_policy_is_denied_and_logged(self):
        with self.assertRaises(hg.Denied):
            self.guard.run("write", "x", lambda: "no")
        self.assertEqual(self.lines()[0]["outcome"], "denied")

    def test_a_missing_or_broken_policy_fails_closed(self):
        for bad in ("{not json", "[]", {"tools": {}, "max_calls_per_day": 1}, {**POLICY, "extra": 1},
                    {**POLICY, "max_calls_per_day": 0}, {**POLICY, "max_calls_per_day": True},
                    {**POLICY, "tools": {"look": {"max_chars": 5, "x": 1}}}, {**POLICY, "tools": {"Bad Name": {"max_chars": 5}}}):
            self.write(bad)
            with self.assertRaises(hg.Denied, msg=str(bad)):
                self.guard.run("look", "", lambda: "ran")
        os.remove(self.policy)
        with self.assertRaises(hg.Denied):
            self.guard.run("look", "", lambda: "ran")

    def test_call_cap_holds_for_the_day_and_resets_the_next(self):
        for _ in range(3):
            self.guard.run("look", "", lambda: "a")
        with self.assertRaises(hg.Denied) as c:
            self.guard.run("look", "", lambda: "a")
        self.assertIn("cap", str(c.exception))
        self.now += dt.timedelta(days=1)
        self.assertEqual(self.guard.run("look", "", lambda: "a"), "a")

    def test_character_cap_counts_what_was_returned(self):
        self.write({**POLICY, "max_chars_per_day": 60})
        self.guard.run("look", "", lambda: "x" * 50)
        self.guard.run("look", "", lambda: "x" * 50)
        with self.assertRaises(hg.Denied):
            self.guard.run("look", "", lambda: "x")

    def test_the_cap_survives_a_restart_because_it_is_counted_from_the_log(self):
        for _ in range(3):
            self.guard.run("look", "", lambda: "a")
        again = hg.Guard("sec", self.policy, self.log, clock=lambda: self.now)
        with self.assertRaises(hg.Denied):
            again.run("look", "", lambda: "a")

    def test_results_are_cut_to_the_tools_limit(self):
        self.assertTrue(self.guard.run("look", "", lambda: "y" * 500).endswith("[cut at 50 characters]"))

    def test_a_call_that_cannot_be_logged_is_refused(self):
        guard = hg.Guard("sec", self.policy, os.path.join(self.dir.name, "nodir", "audit.log"), clock=lambda: self.now)
        with self.assertRaises(hg.Denied):
            guard.run("look", "", lambda: "ran")

    def test_an_error_inside_the_tool_is_logged_and_not_counted_as_text(self):
        with self.assertRaises(ValueError):
            self.guard.run("look", "q", lambda: (_ for _ in ()).throw(ValueError("boom")))
        self.assertEqual(self.lines()[0]["outcome"], "error")

    def test_refusals_are_logged_up_to_a_limit_and_still_refused_after(self):
        for _ in range(hg.MAX_DENIALS_LOGGED + 20):
            with self.assertRaises(hg.Denied):
                self.guard.run("write", "x", lambda: "no")
        self.assertEqual(len(self.lines()), hg.MAX_DENIALS_LOGGED)

    def test_the_decorator_keeps_the_function_name(self):
        @self.guard.tool("look")
        def look(repo: str = "") -> str:
            return "seen " + repo
        self.assertEqual(look.__name__, "look")
        self.assertEqual(look("a"), "seen a")


class PinnedTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.code = os.path.join(self.dir.name, "code")
        os.mkdir(self.code)
        for n, t in (("a.py", "print(1)"), ("b.py", "print(2)")):
            with open(os.path.join(self.code, n), "w") as f:
                f.write(t)
        self.pins = os.path.join(self.dir.name, "pins")
        with open(self.pins, "w") as f:
            f.write(hg.pin_sums(self.code, ["a.py", "b.py"]))

    def tearDown(self):
        self.dir.cleanup()

    def test_matching_code_starts(self):
        hg.check_pinned(self.code, self.pins)

    def test_a_changed_file_refuses_to_start(self):
        with open(os.path.join(self.code, "a.py"), "a") as f:
            f.write("\nimport os")
        with self.assertRaises(SystemExit):
            hg.check_pinned(self.code, self.pins)

    def test_an_extra_file_refuses_to_start(self):
        with open(os.path.join(self.code, "evil.py"), "w") as f:
            f.write("x")
        with self.assertRaises(SystemExit):
            hg.check_pinned(self.code, self.pins)

    def test_no_pins_refuses_to_start(self):
        os.remove(self.pins)
        with self.assertRaises(SystemExit):
            hg.check_pinned(self.code, self.pins)


if __name__ == "__main__":
    unittest.main()
