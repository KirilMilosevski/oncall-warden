import datetime as dt
import importlib.util
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("weekly", Path(__file__).with_name("chief-weekly.py"))
weekly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weekly)

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 9, 7, 0, tzinfo=UTC)  # a Monday, 07:00 UTC
MERGES = ("alpha: 2 merged in the last 7 days\nbeta: 0 merged in the last 7 days\n"
          "alpha#5 merged 2026-11-08 09:30Z into main by owner: use a thing\n"
          "alpha#4 merged 2026-11-05 15:00Z into main by owner: another")


def calls(merges=MERGES):
    asked = []

    def call(name, args=None):
        asked.append((name, args))
        if isinstance(merges, Exception):
            raise merges
        return merges
    call.asked = asked
    return call


def snap(in_alarm=(), budgets=((("dev", 10.0, 20.0, 30.0)),)):
    return {"time": "x", "alarms_total": 10, "alarms_in_alarm": len(in_alarm), "alarm_names_in_alarm": list(in_alarm),
            "budgets": [{"name": n, "spent": s, "limit": l, "forecast": f} for n, s, l, f in budgets]}


class WeeklyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = self.tmp.name
        Path(self.home, "reports").mkdir()

    def put(self, day, data):
        Path(self.home, "reports", f"state-{day}.json").write_text(json.dumps(data))

    def facts(self, call=None, now=NOW):
        return weekly.facts(call or calls(), now, self.home)

    def section(self, title, out=None):
        return (out or self.facts()).split(f"## {title}\n", 1)[1].split("\n\n## ", 1)[0]

    def test_merges_are_the_tools_text_for_7_days(self):
        call = calls()
        out = self.facts(call)
        self.assertEqual(call.asked, [("merged_prs", {"days": 7})])
        self.assertEqual(self.section("Merges", out), MERGES)

    def test_alarms_summarise_the_last_8_days_and_say_how_many_are_missing(self):
        self.put("2026-11-09", snap(["cpu"]))
        self.put("2026-11-08", snap(["cpu", "mem"]))
        self.put("2026-11-06", snap())
        self.put("2026-11-02", snap(["disk"]))  # 7 days ago
        self.put("2026-11-01", snap(["old"]))  # outside the 8 days
        text = self.section("Alarms")
        self.assertEqual(text.splitlines(), [
            "4 of 8 daily snapshots found; 4 missing (2026-11-07, 2026-11-05, 2026-11-04, 2026-11-03)",
            "Days with at least one alarm in ALARM: 3 of 4",
            "Distinct alarms seen in ALARM: 3 (cpu, disk, mem)",
            "Today: 1 in ALARM (cpu) on 2026-11-09",
            "7 days ago: 1 in ALARM (disk) on 2026-11-02"])

    def test_a_missing_day_to_compare_is_no_data_not_zero(self):
        self.put("2026-11-08", snap())
        text = self.section("Alarms")
        self.assertIn("Today: NO DATA (no snapshot for 2026-11-09)", text)
        self.assertIn("7 days ago: NO DATA (no snapshot for 2026-11-02)", text)

    def test_a_snapshot_whose_alarm_tool_failed_is_not_counted_as_calm(self):
        self.put("2026-11-09", {"time": "x", "alarms_error": "RuntimeError: cap", "budgets": []})
        self.put("2026-11-08", snap())
        text = self.section("Alarms")
        self.assertIn("1 of them have no alarm data", text)
        self.assertIn("Days with at least one alarm in ALARM: 0 of 1", text)
        self.assertIn("Today: NO DATA (alarms failed in the snapshot of 2026-11-09)", text)

    def test_no_snapshots_at_all_is_no_data_and_other_sections_still_run(self):
        out = self.facts()
        self.assertIn("NO DATA: the alarms could not be read (FileNotFoundError", out)
        self.assertIn("NO DATA: the cost could not be read", out)
        self.assertEqual(self.section("Merges", out), MERGES)

    def test_cost_is_this_weeks_spend_and_the_forecast_change(self):
        self.put("2026-11-09", snap(budgets=[("dev", 14.5, 20.0, 33.0), ("guard", 0.04, 1.0, None)]))
        self.put("2026-11-02", snap(budgets=[("dev", 6.0, 20.0, 30.0), ("guard", 0.01, 1.0, 0.02)]))
        self.assertEqual(self.section("Cost").splitlines(), [
            "Compared: snapshot of 2026-11-09 with the snapshot of 2026-11-02",
            "dev: spent $8.50 this week (month to date $14.50, was $6.00); forecast now $33.00 vs $30.00 a week ago: +$3.00 (+10%)",
            "guard: spent $0.03 this week (month to date $0.04, was $0.01); forecast change NO DATA"])

    def test_a_falling_forecast_is_shown_as_a_negative_delta(self):
        self.put("2026-11-09", snap(budgets=[("dev", 14.5, 20.0, 27.0)]))
        self.put("2026-11-02", snap(budgets=[("dev", 6.0, 20.0, 30.0)]))
        self.assertIn("forecast now $27.00 vs $30.00 a week ago: -$3.00 (-10%)", self.section("Cost"))

    def test_month_rollover_is_not_compared(self):
        now = dt.datetime(2026, 12, 2, 7, 0, tzinfo=UTC)
        self.put("2026-12-02", snap(budgets=[("dev", 1.5, 20.0, 25.0)]))
        self.put("2026-11-25", snap(budgets=[("dev", 18.0, 20.0, 31.0)]))
        text = self.section("Cost", self.facts(now=now))
        self.assertIn("dev: month rolled over; this-week spend not comparable. On 2026-11-25 spent $18.00, forecast $31.00; "
                      "on 2026-12-02 spent $1.50, forecast $25.00", text)
        self.assertNotIn("this week (", text)

    def test_cost_without_the_snapshot_from_a_week_earlier_says_so(self):
        self.put("2026-11-09", snap(budgets=[("dev", 14.5, 20.0, 33.0)]))
        text = self.section("Cost")
        self.assertIn("2026-11-02 (missing)", text)
        self.assertIn("dev: NO DATA for 2026-11-02; on 2026-11-09 spent $14.50, forecast $33.00", text)

    def test_deploys_are_counted_by_verdict_and_joined_to_a_merge_within_90_minutes(self):
        deploy = lambda day, verdict, new: {"service": "api", "old": "api:1", "new": new, "verdict": verdict,
                                           "detected": f"{day}+00:00", "detail": "d"}
        Path(self.home, "reports", "deploys.json").write_text(json.dumps({"pending": [
            {"service": "api", "old": "api:4", "new": "api:5", "detected": "2026-11-09T05:00:00+00:00"}],
            "finished": [
                deploy("2026-11-08T10:05:20", "healthy", "api:2"),    # 35 min after alpha#5
                deploy("2026-11-05T17:00:00", "regressed", "api:3"),  # 2 h after alpha#4: too late
                deploy("2026-11-04T01:00:00", "unknown", "api:4"),    # no merge near it
                deploy("2026-10-20T01:00:00", "healthy", "api:0")]}))  # older than a week
        self.assertEqual(self.section("Deploys").splitlines(), [
            "3 deploys judged: 1 healthy, 1 regressed, 1 unknown; 1 still waiting for their check",
            "api api:1→api:2 deployed 2026-11-08 10:05Z: HEALTHY (d); likely PR alpha#5",
            "api api:1→api:3 deployed 2026-11-05 17:00Z: REGRESSED (d); no merge matched",
            "api api:1→api:4 deployed 2026-11-04 01:00Z: UNKNOWN (d); no merge matched"])

    def test_a_deploy_before_the_merge_is_not_matched(self):
        Path(self.home, "reports", "deploys.json").write_text(json.dumps({"pending": [], "finished": [
            {"service": "api", "old": "a:1", "new": "a:2", "verdict": "healthy", "detected": "2026-11-08T09:00:00+00:00", "detail": "d"}]}))
        self.assertIn("no merge matched", self.section("Deploys"))

    def test_deploys_without_the_merge_list_are_shown_unjoined(self):
        Path(self.home, "reports", "deploys.json").write_text(json.dumps({"pending": [], "finished": [
            {"service": "api", "old": "a:1", "new": "a:2", "verdict": "healthy", "detected": "2026-11-08T10:05:00+00:00", "detail": "d"}]}))
        text = self.section("Deploys", self.facts(calls(RuntimeError("cap reached"))))
        self.assertIn("NO DATA: merged PRs could not be read", text)
        self.assertIn("HEALTHY (d)", text)
        self.assertNotIn("no merge matched", text)

    def test_no_watcher_state_is_no_data(self):
        self.assertIn("NO DATA: the deploys could not be read", self.facts())

    def test_a_missing_token_is_no_data(self):
        self.assertIn("GITHUB_TOOLS_BEARER not found", weekly.facts(None, NOW, self.home))

    def test_token_comes_from_the_profile_env_file(self):
        Path(self.home, ".env").write_text("OTHER=1\nGITHUB_TOOLS_BEARER='abc'\n")
        self.assertEqual(weekly.token_from({}, self.home), "abc")
        self.assertEqual(weekly.token_from({}, self.home + "/missing"), "")

    def test_main_reads_the_reports_from_its_own_hermes_home(self):
        self.put(f"{dt.datetime.now(UTC):%Y-%m-%d}", snap(["cpu"]))
        Path(self.home, "reports", "deploys.json").write_text(json.dumps({"pending": [], "finished": []}))
        with mock.patch.dict(os.environ, {"HERMES_HOME": self.home}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(weekly.main(), 0)
        self.assertIn("cpu", self.section("Alarms", out.getvalue()))
        self.assertNotIn("NO DATA: the deploys", out.getvalue())


if __name__ == "__main__":
    unittest.main()
