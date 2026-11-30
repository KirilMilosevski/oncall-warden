import collections
import importlib.util
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("digest", Path(__file__).with_name("infra-digest.py"))
digest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(digest)

Usage = collections.namedtuple("Usage", "total used free")
DISK = lambda path: Usage(110 * 2**30, 42 * 2**30, 58 * 2**30)  # 10 GiB reserved


def fake(outputs, calls=None):
    def call(name, args=None):
        if calls is not None:
            calls.append((name, args))
        out = outputs[(name, tuple(sorted((args or {}).items())))]
        if isinstance(out, Exception):
            raise out
        return out
    return call


BASE = {
    ("list_alarms", ()): "7 metric alarms: 6 OK, 1 ALARM\ncpu | ALARM | since x | high",
    ("list_alarms", (("state", "ALARM"),)): "1 metric alarms: 1 ALARM\ncpu | ALARM | since x | high",
    ("alarm_history", (("alarm_name", "cpu"), ("hours", 48))): "3 state changes of cpu in the last 48 hours\n...",
    ("ecs_services", ()): "dev: 7 services, 6 running as desired (0 of them scaled to 0), 1 not: api\napi: ACTIVE, running 0/1",
    ("budget", ()): "dev-budget: $31.00 of $50.00 this month, forecast $60.00\nguard: $0.10 of $5.00 this month, forecast $0.10",
}


class DigestTest(unittest.TestCase):
    def test_facts_carry_the_tool_totals(self):
        out = digest.collect(fake(BASE), DISK)
        self.assertIn("7 metric alarms: 6 OK, 1 ALARM", out)
        self.assertIn("Alarms in ALARM now: 1\n- cpu: 3 state changes", out)
        self.assertIn("dev: 7 services, 6 running as desired", out)
        self.assertNotIn("api: ACTIVE", out)  # per-service lines stay out; the head has the totals
        self.assertIn("Server disk /: 42% used, 58.0 GiB free", out)

    def test_a_failed_tool_is_no_data_and_the_rest_still_runs(self):
        outputs = {**BASE, ("ecs_services", ()): RuntimeError("cap reached")}
        out = digest.collect(fake(outputs), DISK)
        self.assertIn("NO DATA: the ecs tool failed (RuntimeError: cap reached)", out)
        self.assertIn("dev-budget", out)

    def test_no_firing_alarms_skips_history(self):
        calls = []
        outputs = {**BASE, ("list_alarms", (("state", "ALARM"),)): "No alarms in state ALARM."}
        out = digest.collect(fake(outputs, calls), DISK)
        self.assertIn("Alarms in ALARM now: 0", out)
        self.assertNotIn("alarm_history", [c[0] for c in calls])

    def test_budgets_get_computed_percentages(self):
        out = digest.collect(fake(BASE), DISK)
        self.assertIn("dev-budget: spent 62% of budget, forecast 120% of budget: OVER", out)
        self.assertIn("guard: spent 2% of budget, forecast 2% of budget: within", out)

    def test_alarm_count_comes_from_the_tool_and_a_failed_history_keeps_it(self):
        outputs = {**BASE,
                   ("list_alarms", (("state", "ALARM"),)): "2 metric alarms: 2 ALARM\ncpu | ALARM | since x | multi\nline reason\n[cut at 12000 chars]",
                   ("alarm_history", (("alarm_name", "cpu"), ("hours", 48))): RuntimeError("cap")}
        out = digest.collect(fake(outputs), DISK)
        self.assertIn("Alarms in ALARM now: 2\n- cpu: NO DATA: history failed (RuntimeError)", out)
        self.assertNotIn("line reason:", out)
        self.assertNotIn("[cut", out.split("## ECS")[0])

    def test_full_disk_is_flagged(self):
        out = digest.collect(fake(BASE), lambda p: Usage(110, 85, 15))
        self.assertIn("(over 80%: WARN)", out)

    def test_token_comes_from_the_profile_env_file(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, ".env").write_text("OTHER=1\nAWS_TOOLS_TOKEN='abc'\n")
            self.assertEqual(digest.token_from({}, home), "abc")
            self.assertEqual(digest.token_from({"AWS_TOOLS_TOKEN": "env"}, home), "env")
            self.assertEqual(digest.token_from({}, home + "/missing"), "")


if __name__ == "__main__":
    unittest.main()
