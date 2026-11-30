import datetime as dt
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "security"))
from test_security_rank import dep, secret  # noqa: E402

spec = importlib.util.spec_from_file_location("security_daily", os.path.join(HERE, "security-daily.py"))
daily = importlib.util.module_from_spec(spec)
spec.loader.exec_module(daily)

TUESDAY = dt.datetime(2026, 11, 24, 9, tzinfo=dt.timezone.utc)
MONDAY = dt.datetime(2026, 11, 30, 9, tzinfo=dt.timezone.utc)


class DailyTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.items = os.path.join(self.dir.name, "items.json")
        self.state = os.path.join(self.dir.name, "state.json")

    def tearDown(self):
        self.dir.cleanup()

    def scan(self, items, errors=(), when=TUESDAY, age_hours=2):
        with open(self.items, "w") as f:
            json.dump({"scanned": "x", "repos": ["app"], "errors": list(errors), "ignored": 0, "items": items}, f)
        stamp = when.timestamp() - age_hours * 3600
        os.utime(self.items, (stamp, stamp))

    def go(self, when=TUESDAY):
        text, state = daily.run(self.items, self.state, when)
        daily.write_atomic(self.state, state)
        return text

    def test_a_quiet_day_prints_nothing_so_the_model_is_not_woken(self):
        self.scan([dep(severity="medium")])
        self.assertEqual(self.go(), "")

    def test_a_known_exploited_pin_is_announced_once(self):
        self.scan([dep("log4j-core", kev=True, cves=("CVE-2021-44228",))])
        first = self.go()
        self.assertIn("NOW 1:", first)
        self.assertIn("log4j-core", first)
        self.assertEqual(self.go(TUESDAY + dt.timedelta(days=1)), "")

    def test_a_docs_only_pin_never_alerts(self):
        self.scan([dep("log4j-core", file="docs/pom.xml", kev=True)])
        self.assertEqual(self.go(), "")

    def test_monday_adds_the_digest_and_tool_problems(self):
        self.scan([dep(severity="critical")], errors=["app: osv failed"], when=MONDAY)
        text = self.go(MONDAY)
        self.assertIn("DIGEST 1:", text)
        self.assertIn("PROBLEM: app: osv failed", text)

    def test_a_tool_problem_is_said_the_day_it_appears_then_only_on_mondays(self):
        self.scan([], errors=["app: osv failed"])
        self.assertIn("PROBLEM: app: osv failed", self.go())
        self.assertEqual(self.go(TUESDAY + dt.timedelta(days=1)), "")
        self.scan([], errors=["app: osv failed", "the KEV list was not updated"], when=TUESDAY + dt.timedelta(days=2))
        text = self.go(TUESDAY + dt.timedelta(days=2))
        self.assertIn("the KEV list was not updated", text)
        self.assertNotIn("osv failed", text)
        self.scan([], errors=["app: osv failed"], when=MONDAY)
        self.assertIn("osv failed", self.go(MONDAY))

    def test_a_dry_run_uses_nothing_up(self):
        self.scan([dep(kev=True)])
        home = os.path.join(self.dir.name, "profile")
        os.makedirs(os.path.join(home, "scripts"))
        daily.ITEMS = self.items
        daily._here = os.path.join(home, "scripts")
        first = daily.main(now=TUESDAY, dry_run=True)
        self.assertIn("NOW 1:", first)
        self.assertFalse(os.path.exists(os.path.join(home, "security-state.json")))
        self.assertIn("NOW 1:", daily.main(now=TUESDAY))
        self.assertEqual(daily.main(now=TUESDAY), "")

    def test_monday_is_the_owners_monday(self):
        home = os.path.join(self.dir.name, "profile")
        os.makedirs(os.path.join(home, "scripts"))
        with open(os.path.join(home, "scripts", "timezone.txt"), "w") as f:
            f.write("Australia/Sydney\n")
        local = daily.owner_now(home)
        self.assertEqual(local.utcoffset() is not None and local.tzinfo.key, "Australia/Sydney")
        with open(os.path.join(home, "scripts", "timezone.txt"), "w") as f:
            f.write("Not/AZone\n")
        self.assertEqual(daily.owner_now(home).utcoffset(), dt.timedelta(0))

    def test_a_missing_result_is_said_once_a_day(self):
        self.assertIn("missing or unreadable", self.go())
        self.assertEqual(self.go(), "")
        self.assertIn("missing or unreadable", self.go(TUESDAY + dt.timedelta(days=1)))

    def test_a_stale_scan_is_a_problem_not_silence(self):
        self.scan([dep(kev=True)], age_hours=100)
        text = self.go()
        self.assertIn("did not finish", text)
        self.assertNotIn("NOW", text)

    def test_at_most_two_messages_a_day(self):
        self.scan([dep(f"p{n}", kev=True, cves=(f"CVE-2024-{n:04d}",)) for n in range(5)])
        self.assertEqual(self.go().count("NOW "), 2)
        self.assertEqual(self.go().count("NOW "), 0)  # same day: the cap is used up
        self.assertEqual(self.go(TUESDAY + dt.timedelta(days=1)).count("NOW "), 2)

    def test_junk_items_are_skipped(self):
        self.scan([{"nonsense": True}, "x", dep(kev=True)])
        self.assertIn("NOW 1:", self.go())

    def test_a_secret_is_immediate(self):
        self.scan([secret()])
        self.assertIn("secret app", self.go())


if __name__ == "__main__":
    unittest.main()
