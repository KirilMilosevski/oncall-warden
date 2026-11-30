import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("watch", Path(__file__).with_name("deploy-watch.py"))
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 11, 10, 10, 5, 20, tzinfo=UTC)  # the tick that sees the new revision
DUE = T0 + dt.timedelta(minutes=30, seconds=10)


def ecs(api="api:57"):
    return ("dev: 2 services, 2 running as desired (0 of them scaled to 0), 0 not\n"
            f"api: ACTIVE, running 1/1, pending 0, taskdef {api}\n"
            "  2026-11-10 10:00Z steady state\n"
            "worker: ACTIVE, running 1/1, pending 0, taskdef worker:9")


class Aws:
    """Fake tools by name; a value that is an Exception is raised. Records every call."""

    def __init__(self, **tools):
        self.tools = {"ecs_services": ecs(), "list_alarms": "No alarms configured.",
                      "log_groups": "2 log groups\napi (1 bytes stored)\nworker (1 bytes stored)",
                      "recent_logs": "No log lines in api for the last 62 minutes.", **tools}
        self.calls = []

    def __call__(self, name, args=None):
        self.calls.append((name, args))
        out = self.tools[name]
        if callable(out):
            out = out(args)
        if isinstance(out, Exception):
            raise out
        return out


def fresh():
    return {"baseline": None, "pending": [], "finished": []}


def deployed():
    """State with api:56 -> api:57 detected at T0."""
    state = fresh()
    watch.tick(Aws(ecs_services=ecs("api:56")), state, T0 - dt.timedelta(minutes=15))
    watch.tick(Aws(), state, T0)
    return state


class DetectTest(unittest.TestCase):
    def test_the_first_run_records_a_baseline_and_prints_nothing(self):
        state = fresh()
        self.assertEqual(watch.tick(Aws(), state, T0), [])
        self.assertEqual(state["baseline"], {"api": "api:57", "worker": "worker:9"})
        self.assertEqual(state["pending"], [])

    def test_an_unchanged_revision_is_not_a_deploy(self):
        state = fresh()
        watch.tick(Aws(), state, T0)
        self.assertEqual(watch.tick(Aws(), state, T0 + dt.timedelta(minutes=15)), [])
        self.assertEqual(state["pending"], [])

    def test_a_changed_revision_is_recorded_at_detection_time_and_stays_silent(self):
        state = deployed()
        self.assertEqual(state["pending"], [{"service": "api", "old": "api:56", "new": "api:57",
                                             "detected": "2026-11-10T10:05:20+00:00"}])
        self.assertEqual(state["baseline"]["api"], "api:57")

    def test_the_deployment_start_is_the_deploy_time_not_the_tick(self):
        state = fresh()
        watch.tick(Aws(ecs_services=ecs("api:56")), state, T0 - dt.timedelta(minutes=15))
        started = ecs().replace("taskdef api:57", "taskdef api:57, deployed 2026-11-10 09:52Z")
        watch.tick(Aws(ecs_services=started), state, T0)
        self.assertEqual(state["pending"][0]["detected"], "2026-11-10T09:52:00+00:00")

    def test_a_start_time_in_the_future_or_over_two_hours_old_falls_back_to_the_tick(self):
        self.assertEqual(watch.deploy_time("2026-11-10 10:30", T0), T0.isoformat(timespec="seconds"))
        self.assertEqual(watch.deploy_time("2026-11-10 08:00", T0), T0.isoformat(timespec="seconds"))
        self.assertEqual(watch.deploy_time("2026-11-10 08:10", T0), "2026-11-10T08:10:00+00:00")

    def test_a_line_cut_by_the_tool_is_not_read_as_a_revision(self):
        state = fresh()
        watch.tick(Aws(), state, T0)
        cut = ("dev: 2 services\napi: ACTIVE, running 1/1, pending 0, taskdef api:57\n"
               "worker: ACTIVE, running 1/1, pending 0, taskdef worker:\n[cut at 12000 characters]")
        self.assertEqual(watch.tick(Aws(ecs_services=cut), state, T0 + dt.timedelta(minutes=15)), [])
        self.assertEqual(state["pending"], [])
        self.assertEqual(state["baseline"]["worker"], "worker:9")

    def test_nothing_is_judged_before_30_minutes(self):
        state, aws = deployed(), Aws()
        self.assertEqual(watch.tick(aws, state, T0 + dt.timedelta(minutes=29)), [])
        self.assertEqual(len(state["pending"]), 1)
        self.assertNotIn("recent_logs", [c[0] for c in aws.calls])


class VerdictTest(unittest.TestCase):
    def judge(self, **tools):
        state = deployed()
        lines = watch.tick(Aws(**tools), state, DUE)
        return lines, state

    def test_healthy_when_nothing_changed(self):
        lines, state = self.judge(recent_logs="11-10 09:50:00Z {}\n11-10 10:20:00Z {}")
        self.assertEqual(lines, ["✅ Deploy HEALTHY · api api:56→api:57, deployed 10:05Z\n"
                                 "→ Nothing to do\n"
                                 "alarms to ALARM before/after 0/0, error lines 1/1"])
        self.assertEqual(state["pending"], [])
        done = state["finished"][0]
        self.assertEqual((done["service"], done["verdict"], done["detected"], done["evaluated"]),
                         ("api", "healthy", "2026-11-10T10:05:20+00:00", "2026-11-10T10:35:30+00:00"))

    def test_an_alarm_that_went_to_alarm_only_after_the_deploy_is_a_regression(self):
        lines, state = self.judge(
            list_alarms="1 metric alarms: 1 ALARM\ncpu | ALARM | since 2026-11-10 10:20Z | high",
            alarm_history="2 state changes of cpu in the last 2 hours\n"
                          "2026-11-10 10:20Z Alarm updated from OK to ALARM\n"
                          "2026-11-10 09:00Z Alarm updated from ALARM to OK")
        self.assertEqual(lines, ["🟠 Deploy REGRESSED · api api:56→api:57, deployed 10:05Z\n"
                                 "→ Check this deploy and decide whether to roll back\n"
                                 "Why: went to ALARM after it: cpu\n"
                                 "alarms to ALARM before/after 0/1, error lines 0/0; went to ALARM: cpu"])
        self.assertEqual(state["finished"][0]["verdict"], "regressed")

    def test_an_alarm_that_was_already_firing_before_is_not_a_regression(self):
        lines, _ = self.judge(
            list_alarms="1 metric alarms: 1 ALARM\ncpu | ALARM | since 2026-11-10 10:20Z | high",
            alarm_history="3 state changes of cpu in the last 2 hours\n"
                          "2026-11-10 10:20Z Alarm updated from OK to ALARM\n"
                          "2026-11-10 09:50Z Alarm updated from ALARM to OK\n"
                          "2026-11-10 09:40Z Alarm updated from OK to ALARM")
        self.assertIn("HEALTHY", lines[0])
        self.assertIn("alarms to ALARM before/after 1/1", lines[0])

    def test_alarms_unchanged_since_before_the_window_are_not_looked_up(self):
        aws = Aws(list_alarms="1 metric alarms: 1 OK\ncpu | OK | since 2026-11-09 03:00Z | fine")
        watch.tick(aws, deployed(), DUE)
        self.assertNotIn("alarm_history", [c[0] for c in aws.calls])

    def test_history_covers_the_window_start(self):
        aws = Aws(list_alarms="1 metric alarms: 1 ALARM\ncpu | ALARM | since 2026-11-10 10:20Z | high",
                  alarm_history="No state changes for cpu in the last 2 hours.")
        watch.tick(aws, deployed(), DUE)
        self.assertIn(("alarm_history", {"alarm_name": "cpu", "hours": 2}), aws.calls)

    def test_many_error_lines_after_the_deploy_are_a_regression(self):
        logs = "\n".join(["11-10 09:50:00Z e"] * 2 + [f"11-10 10:{m}:00Z e" for m in range(10, 15)])
        lines, _ = self.judge(recent_logs=logs)
        self.assertIn("REGRESSED · api api:56→api:57, deployed 10:05Z", lines[0])
        self.assertIn("Why: error lines rose from 2 to 5", lines[0])
        self.assertIn("alarms to ALARM before/after 0/0, error lines 2/5", lines[0])

    def test_the_error_threshold_is_the_larger_of_3_and_twice_before(self):
        logs = "\n".join(["11-10 09:50:00Z e"] * 2 + ["11-10 10:10:00Z e"] * 4)  # 4 is not more than max(3, 4)
        self.assertIn("HEALTHY", self.judge(recent_logs=logs)[0][0])
        self.assertIn("REGRESSED", self.judge(recent_logs="\n".join(["11-10 10:10:00Z e"] * 4))[0][0])

    def test_lines_outside_both_windows_are_ignored(self):
        logs = "\n".join(["11-10 09:30:00Z e"] * 9 + ["11-10 10:36:00Z e"] * 9 + ["11-09 23:00:00Z e"] * 9)
        self.assertIn("alarms to ALARM before/after 0/0, error lines 0/0", self.judge(recent_logs=logs)[0][0])

    def test_the_filter_pattern_is_sent_exactly_and_logs_are_read_once_for_both_windows(self):
        aws = Aws()
        watch.tick(aws, deployed(), DUE)
        reads = [a for n, a in aws.calls if n == "recent_logs"]
        self.assertEqual(reads, [{"service": "api", "minutes": 62, "pattern": watch.ERROR_PATTERN, "limit": 200}])

    def test_error_pattern_text(self):
        self.assertEqual(watch.ERROR_PATTERN,
                         "%" + "\\x22level\\x22:\\x22error\\x22|\\x22level\\x22:\\x22fatal\\x22|\\sERROR\\x1b" + "%")
        self.assertNotIn('"', watch.ERROR_PATTERN)  # a raw quote would be refused by CloudWatch
        self.assertNotIn("\x1b", watch.ERROR_PATTERN)  # the escape is spelled out, not a control character

    def test_a_service_without_a_log_group_is_judged_on_alarms_only(self):
        lines, _ = self.judge(log_groups="1 log groups\nworker (1 bytes stored)")
        self.assertIn("✅ Deploy HEALTHY", lines[0])
        self.assertIn("alarms to ALARM before/after 0/0, error lines n/a; error lines not compared: no log group", lines[0])

    def test_a_prefixed_service_finds_its_short_log_group(self):
        groups = ["api", "mail-worker", "search", "search-job"]
        self.assertEqual(watch.log_group_for("myapp-dev-api", groups), "api")
        self.assertEqual(watch.log_group_for("myapp-dev-mail-worker", groups), "mail-worker")
        self.assertEqual(watch.log_group_for("myapp-dev-search-job", groups), "search-job")
        self.assertEqual(watch.log_group_for("api", groups), "api")
        self.assertIsNone(watch.log_group_for("myapp-dev-rapi", groups))

    def test_a_cut_log_search_is_not_compared(self):
        lines, _ = self.judge(recent_logs="[older lines cut at 12000 characters]\n" + "\n".join(["11-10 10:10:00Z e"] * 9))
        self.assertIn("HEALTHY", lines[0])
        self.assertIn("error lines not compared: log search cut", lines[0])

    def test_log_times_before_midnight_belong_to_the_day_before(self):
        state = fresh()
        watch.tick(Aws(ecs_services=ecs("api:56")), state, dt.datetime(2026, 11, 10, 0, 5, tzinfo=UTC) - dt.timedelta(minutes=15))
        watch.tick(Aws(), state, dt.datetime(2026, 11, 10, 0, 5, tzinfo=UTC))
        lines = watch.tick(Aws(recent_logs="11-09 23:50:00Z e\n11-10 00:10:00Z e"), state, dt.datetime(2026, 11, 10, 0, 36, tzinfo=UTC))
        self.assertIn("error lines 1/1", lines[0])

    def test_a_leap_day_line_after_now_is_skipped_not_fatal(self):
        start = dt.datetime(2028, 2, 29, 10, 5, tzinfo=UTC)
        state = fresh()
        watch.tick(Aws(ecs_services=ecs("api:56")), state, start - dt.timedelta(minutes=15))
        watch.tick(Aws(), state, start)
        lines = watch.tick(Aws(recent_logs="02-29 10:00:00Z e\n02-29 10:36:30Z e"), state,
                           start + dt.timedelta(minutes=31))
        self.assertIn("error lines 1/0", lines[0])

    def test_log_dates_after_now_belong_to_the_year_before(self):
        start = dt.datetime(2027, 1, 1, 0, 5, tzinfo=UTC)
        state = fresh()
        watch.tick(Aws(ecs_services=ecs("api:56")), state, start - dt.timedelta(minutes=15))
        watch.tick(Aws(), state, start)
        lines = watch.tick(Aws(recent_logs="12-31 23:50:00Z e\n01-01 00:10:00Z e"), state,
                           start + dt.timedelta(minutes=31))
        self.assertIn("error lines 1/1", lines[0])


class FailureTest(unittest.TestCase):
    def test_a_failed_tool_keeps_the_deploy_pending_and_silent_then_it_is_judged(self):
        state = deployed()
        self.assertEqual(watch.tick(Aws(log_groups=RuntimeError("cap reached")), state, DUE), [])
        self.assertEqual(len(state["pending"]), 1)
        self.assertEqual(state["finished"], [])
        lines = watch.tick(Aws(), state, DUE + dt.timedelta(minutes=15))
        self.assertIn("HEALTHY", lines[0])
        self.assertEqual(state["pending"], [])

    def test_after_two_hours_it_finishes_as_unknown(self):
        state = deployed()
        late = T0 + dt.timedelta(hours=2, minutes=1)
        lines = watch.tick(Aws(list_alarms=RuntimeError("cap reached")), state, late)
        self.assertEqual(lines, ["🟠 Deploy UNKNOWN · api api:56→api:57, deployed 10:05Z\n"
                                 "→ Check this deploy by hand\n"
                                 "Why: the tools failed for 2 hours\n"
                                 "tool failed: RuntimeError: cap reached"])
        self.assertEqual(state["pending"], [])
        self.assertEqual(state["finished"][0]["verdict"], "unknown")

    def test_at_most_five_deploys_are_judged_per_tick(self):
        state = fresh()
        state["pending"] = [{"service": "api", "old": f"api:{n}", "new": f"api:{n + 1}",
                             "detected": "2026-11-10T10:05:20+00:00"} for n in range(7)]
        state["baseline"] = {"api": "api:57", "worker": "worker:9"}
        self.assertEqual(len(watch.tick(Aws(), state, DUE)), 5)
        self.assertEqual(len(state["pending"]), 2)
        self.assertEqual(len(watch.tick(Aws(), state, DUE + dt.timedelta(minutes=15))), 2)

    def test_pending_deploys_are_judged_even_when_ecs_services_fails(self):
        state = deployed()
        lines = watch.tick(Aws(ecs_services=RuntimeError("boom")), state, DUE)
        self.assertIn("HEALTHY", lines[0])
        self.assertEqual(state["ecs_fails"], 1)

    def test_two_hours_of_failed_ecs_calls_are_reported_once(self):
        state, said = deployed(), []
        for n in range(10):
            said += watch.tick(Aws(ecs_services=RuntimeError("boom")), state, T0 + dt.timedelta(minutes=15 * n))
        self.assertEqual(len([l for l in said if "ecs_services failed for 2 hours" in l]), 1)

    def test_only_the_last_200_finished_deploys_are_kept(self):
        state = deployed()
        state["finished"] = [{"n": n} for n in range(250)]
        watch.tick(Aws(), state, DUE)
        self.assertEqual(len(state["finished"]), 200)
        self.assertEqual(state["finished"][-1]["service"], "api")


class MainTest(unittest.TestCase):
    def run_main(self, home, tools, token="tok"):
        with mock.patch.dict(os.environ, {"HERMES_HOME": home, "AWS_TOOLS_TOKEN": token}), \
                mock.patch.object(watch, "mcp_caller", lambda url, tok: tools):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(watch.main(), 0)
            return out.getvalue()

    def test_a_silent_tick_prints_nothing_and_writes_private_state(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(self.run_main(home, Aws()), "")
            path = Path(home, "reports", "deploys.json")
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
            self.assertEqual(json.loads(path.read_text())["baseline"]["api"], "api:57")

    def test_an_unreadable_state_file_is_set_aside_and_reported(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "reports").mkdir()
            Path(home, "reports", "deploys.json").write_text("{not json")
            out = self.run_main(home, Aws())
            self.assertIn("deploys.json was unreadable", out)
            self.assertTrue(Path(home, "reports", "deploys.json.bad").exists())

    def test_a_missing_token_is_reported(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertIn("AWS_TOOLS_TOKEN not found", self.run_main(home, Aws(), token=""))


if __name__ == "__main__":
    unittest.main()
