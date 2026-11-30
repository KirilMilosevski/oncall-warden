import datetime as dt
import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("state", Path(__file__).with_name("infra-state.py"))
state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(state)

NOW = dt.datetime(2026, 3, 10, 6, 50, tzinfo=dt.timezone.utc)


def fake(outputs):
    def call(name, args=None):
        out = outputs[(name, tuple(sorted((args or {}).items())))]
        if isinstance(out, Exception):
            raise out
        return out
    return call


BASE = {
    ("list_alarms", ()): "7 metric alarms: 5 OK, 2 ALARM\ncpu | ALARM | since x | high\nmem | ALARM | since x | multi\nline",
    ("list_alarms", (("state", "ALARM"),)): "2 metric alarms: 2 ALARM\ncpu | ALARM | since x | high\nmem | ALARM | since x | multi\nline",
    ("budget", ()): "dev-budget: $31.00 of $50.00 this month, forecast $60.00\nguard: $0.10 of $5.00 this month",
}


class CollectTest(unittest.TestCase):
    def test_snapshot_has_the_facts(self):
        snap = state.collect(fake(BASE), NOW)
        self.assertEqual(snap, {
            "time": "2026-03-10T06:50:00+00:00", "alarms_total": 7, "alarms_in_alarm": 2,
            "alarm_names_in_alarm": ["cpu", "mem"],
            "budgets": [{"name": "dev-budget", "spent": 31.0, "limit": 50.0, "forecast": 60.00},
                        {"name": "guard", "spent": 0.1, "limit": 5.0, "forecast": None}]})

    def test_no_alarms_in_alarm(self):
        out = {**BASE, ("list_alarms", (("state", "ALARM"),)): "No alarms in state ALARM."}
        snap = state.collect(fake(out), NOW)
        self.assertEqual((snap["alarms_in_alarm"], snap["alarm_names_in_alarm"]), (0, []))

    def test_a_failed_tool_leaves_an_error_field_and_the_other_section(self):
        snap = state.collect(fake({**BASE, ("budget", ()): RuntimeError("cap reached")}), NOW)
        self.assertEqual(snap["budgets_error"], "RuntimeError: cap reached")
        self.assertNotIn("budgets", snap)
        self.assertEqual(snap["alarms_total"], 7)
        self.assertNotIn("alarms_error", snap)

    def test_unreadable_output_is_an_error_not_a_zero(self):
        snap = state.collect(fake({**BASE, ("list_alarms", ()): "something odd"}), NOW)
        self.assertIn("alarms_error", snap)
        self.assertNotIn("alarms_total", snap)
        snap = state.collect(fake({**BASE, ("budget", ()): "dev-budget: odd"}), NOW)
        self.assertIn("budgets_error", snap)


class SaveTest(unittest.TestCase):
    def test_files_are_private_and_old_snapshots_are_pruned(self):
        with tempfile.TemporaryDirectory() as home:
            reports = os.path.join(home, "reports")
            for day in range(1, 46):
                state.save({"n": day}, reports, dt.datetime(2026, 9, 1, tzinfo=dt.timezone.utc) + dt.timedelta(days=day))
            names = sorted(os.listdir(reports))
            self.assertEqual(len(names), 40)
            self.assertEqual(names[0], "state-2026-09-07.json")  # the 5 oldest are gone
            self.assertEqual(stat.S_IMODE(os.stat(reports).st_mode), 0o700)
            newest = os.path.join(reports, names[-1])
            self.assertEqual(stat.S_IMODE(os.stat(newest).st_mode), 0o600)
            self.assertEqual(json.loads(Path(newest).read_text()), {"n": 45})

    def test_a_failed_write_keeps_the_old_file(self):
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "reports", "x.json")
            state.write_json(path, {"ok": 1})
            with self.assertRaises(TypeError):
                state.write_json(path, {"bad": object()})
            self.assertEqual(json.loads(Path(path).read_text()), {"ok": 1})
            self.assertEqual(os.listdir(os.path.dirname(path)), ["x.json"])  # no temp file left


class MainTest(unittest.TestCase):
    def run_main(self, outputs, token="tok"):
        import contextlib
        import io
        from unittest import mock
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(
                os.environ, {"HERMES_HOME": home, "AWS_TOOLS_TOKEN": token}), \
                mock.patch.object(state, "mcp_caller", lambda url, tok: fake(outputs)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(state.main(), 0)
            return out.getvalue(), os.listdir(os.path.join(home, "reports")) if os.path.isdir(os.path.join(home, "reports")) else []

    def test_a_clean_run_is_silent_and_writes_the_snapshot(self):
        out, files = self.run_main(BASE)
        self.assertEqual(out, "")
        self.assertEqual(len(files), 1)

    def test_a_failed_tool_prints_one_line_and_still_saves(self):
        out, files = self.run_main({**BASE, ("budget", ()): RuntimeError("cap reached")})
        self.assertEqual(out, "🟠 Infra snapshot saved with gaps · budgets\n→ Check the AWS tool server\n"
                                   "budgets: RuntimeError: cap reached\n")
        self.assertEqual(len(files), 1)

    def test_a_missing_token_is_reported(self):
        out, files = self.run_main(BASE, token="")
        self.assertIn("AWS_TOOLS_TOKEN not found", out)


if __name__ == "__main__":
    unittest.main()
