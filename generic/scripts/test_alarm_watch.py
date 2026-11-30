import datetime as dt
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("watch", Path(__file__).with_name("alarm-watch.py"))
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 11, 15, 10, 0, 20, tzinfo=UTC)


def alarms(*rows):
    return f"{len(rows)} metric alarms\n" + "\n".join(f"{n} | {s} | since {t}Z | reason" for n, s, t in rows)


class Aws:
    def __init__(self, list_alarms="0 metric alarms", history=None, fail=()):
        self.list_alarms, self.history, self.fail, self.calls = list_alarms, history or {}, fail, []

    def __call__(self, name, args=None):
        self.calls.append((name, args))
        if name in self.fail:
            raise RuntimeError("down")
        if name == "list_alarms":
            return self.list_alarms
        lines = self.history.get(args["alarm_name"], [])
        return f"{len(lines)} state changes of {args['alarm_name']}\n" + "\n".join(lines)


def baselined(*rows):
    state = {"since": None, "transitions": []}
    watch.tick(Aws(alarms(*rows)), state, T0)
    return state


class AlarmWatchTest(unittest.TestCase):
    def test_the_first_run_records_a_baseline_only(self):
        aws = Aws(alarms(("api-5xx", "ALARM", "2026-11-15 09:00")),
                  {"api-5xx": ["2026-11-15 09:00Z Alarm updated from OK to ALARM"]})
        state = {"since": None, "transitions": []}
        self.assertEqual(watch.tick(aws, state, T0), [])
        self.assertEqual(state["transitions"], [])
        self.assertEqual(state["since"], {"api-5xx": "2026-11-15 09:00"})
        self.assertEqual([c[0] for c in aws.calls], ["list_alarms"])

    def test_a_change_to_alarm_is_recorded_with_its_own_time(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"), ("cpu", "OK", "2026-11-14 08:00"))
        aws = Aws(alarms(("api-5xx", "ALARM", "2026-11-15 10:02"), ("cpu", "OK", "2026-11-14 08:00")),
                  {"api-5xx": ["2026-11-15 10:02Z Alarm updated from OK to ALARM",
                               "2026-11-15 08:00Z Alarm updated from ALARM to OK"]})
        self.assertEqual(watch.tick(aws, state, T0 + dt.timedelta(minutes=5)), [])
        self.assertEqual(state["transitions"], [{"alarm": "api-5xx", "at": "2026-11-15 10:02", "to": "ALARM"}])
        self.assertEqual([c[1]["alarm_name"] for c in aws.calls if c[0] == "alarm_history"], ["api-5xx"])

    def test_a_flap_between_ticks_records_each_change_to_alarm_and_ok_once(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        history = {"api-5xx": ["2026-11-15 10:04Z Alarm updated from ALARM to OK",
                               "2026-11-15 10:03Z Alarm updated from OK to ALARM",
                               "2026-11-15 10:02Z Alarm updated from ALARM to OK",
                               "2026-11-15 10:01Z Alarm updated from OK to ALARM"]}
        watch.tick(Aws(alarms(("api-5xx", "OK", "2026-11-15 10:04")), history), state, T0 + dt.timedelta(minutes=5))
        watch.tick(Aws(alarms(("api-5xx", "OK", "2026-11-15 10:05")), history), state, T0 + dt.timedelta(minutes=10))
        self.assertEqual([(t["at"][11:], t["to"]) for t in state["transitions"]],
                         [("10:01", "ALARM"), ("10:02", "OK"), ("10:03", "ALARM"), ("10:04", "OK")])

    def test_a_record_written_before_ok_was_recorded_counts_as_alarm(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        state["transitions"] = [{"alarm": "api-5xx", "at": "2026-11-15 10:01"}]
        history = {"api-5xx": ["2026-11-15 10:02Z Alarm updated from ALARM to OK",
                               "2026-11-15 10:01Z Alarm updated from OK to ALARM"]}
        watch.tick(Aws(alarms(("api-5xx", "OK", "2026-11-15 10:02")), history), state, T0 + dt.timedelta(minutes=5))
        self.assertEqual(state["transitions"], [{"alarm": "api-5xx", "at": "2026-11-15 10:01"},
                                                {"alarm": "api-5xx", "at": "2026-11-15 10:02", "to": "OK"}])

    def test_two_changes_in_one_minute_keep_their_order(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        history = {"api-5xx": ["2026-11-15 10:02Z Alarm updated from ALARM to OK",
                               "2026-11-15 10:02Z Alarm updated from OK to ALARM"]}
        watch.tick(Aws(alarms(("api-5xx", "OK", "2026-11-15 10:02")), history), state, T0 + dt.timedelta(minutes=5))
        self.assertEqual([t["to"] for t in state["transitions"]], ["ALARM", "OK"])

    def test_looked_moves_only_when_every_changed_history_was_read(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        self.assertEqual(state["looked"], T0.isoformat(timespec="seconds"))
        changed = alarms(("api-5xx", "ALARM", "2026-11-15 10:02"))
        watch.tick(Aws(changed, fail=("alarm_history",)), state, T0 + dt.timedelta(minutes=5))
        self.assertEqual(state["looked"], T0.isoformat(timespec="seconds"))
        watch.tick(Aws(changed, {"api-5xx": ["2026-11-15 10:02Z Alarm updated from OK to ALARM"]}),
                   state, T0 + dt.timedelta(minutes=10))
        self.assertEqual(state["looked"], (T0 + dt.timedelta(minutes=10)).isoformat(timespec="seconds"))

    def test_an_hour_behind_is_said_once(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        changed = alarms(("api-5xx", "ALARM", "2026-11-15 10:02"))
        outs = [watch.tick(Aws(changed, fail=("alarm_history",)), state, T0 + dt.timedelta(minutes=5 * i))
                for i in range(1, 15)]
        said = [o for o in outs if o]
        self.assertEqual(len(said), 1)
        self.assertIn("histories unread for an hour", said[0][0])
        self.assertIn("incidents cannot resolve until they are read", said[0][0])

    def test_insufficient_data_is_not_recorded(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        history = {"api-5xx": ["2026-11-15 10:02Z Alarm updated from OK to INSUFFICIENT_DATA"]}
        watch.tick(Aws(alarms(("api-5xx", "INSUFFICIENT_DATA", "2026-11-15 10:02")), history), state,
                   T0 + dt.timedelta(minutes=5))
        self.assertEqual(state["transitions"], [])

    def test_a_new_alarm_counts_changes_since_the_last_tick_only(self):
        state = baselined()
        aws = Aws(alarms(("new", "ALARM", "2026-11-15 10:03")),
                  {"new": ["2026-11-15 10:03Z Alarm updated from OK to ALARM",
                           "2026-11-15 09:00Z Alarm updated from OK to ALARM"]})
        watch.tick(aws, state, T0 + dt.timedelta(minutes=5))
        self.assertEqual(state["transitions"], [{"alarm": "new", "at": "2026-11-15 10:03", "to": "ALARM"}])

    def test_a_failed_history_read_is_tried_again_next_tick(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        changed = alarms(("api-5xx", "ALARM", "2026-11-15 10:02"))
        watch.tick(Aws(changed, fail=("alarm_history",)), state, T0 + dt.timedelta(minutes=5))
        self.assertEqual(state["transitions"], [])
        self.assertEqual(state["since"]["api-5xx"], "2026-11-15 08:00")
        watch.tick(Aws(changed, {"api-5xx": ["2026-11-15 10:02Z Alarm updated from OK to ALARM"]}),
                   state, T0 + dt.timedelta(minutes=10))
        self.assertEqual(state["transitions"], [{"alarm": "api-5xx", "at": "2026-11-15 10:02", "to": "ALARM"}])

    def test_lookups_are_capped_per_tick_and_the_rest_wait(self):
        rows = [(f"a{i}", "OK", "2026-11-15 08:00") for i in range(12)]
        state = baselined(*rows)
        moved = alarms(*[(n, "ALARM", "2026-11-15 10:02") for n, _, _ in rows])
        history = {n: ["2026-11-15 10:02Z Alarm updated from OK to ALARM"] for n, _, _ in rows}
        aws = Aws(moved, history)
        watch.tick(aws, state, T0 + dt.timedelta(minutes=5))
        self.assertEqual(len(state["transitions"]), watch.MAX_LOOKUPS)
        watch.tick(Aws(moved, history), state, T0 + dt.timedelta(minutes=10))
        self.assertEqual(len(state["transitions"]), 12)

    def test_a_cut_list_drops_its_partial_last_line(self):
        state = baselined(("api-5xx", "OK", "2026-11-15 08:00"))
        cut = alarms(("api-5xx", "OK", "2026-11-15 08:00"), ("cpu", "OK", "2026-11-15 0")) + "\n[cut at 12000 characters]"
        watch.tick(Aws(cut), state, T0 + dt.timedelta(minutes=5))
        self.assertNotIn("cpu", state["since"])

    def test_old_transitions_are_dropped_after_14_days(self):
        state = baselined()
        state["transitions"] = [{"alarm": "x", "at": "2026-10-01 10:00"}, {"alarm": "x", "at": "2026-11-14 10:00"}]
        watch.tick(Aws(), state, T0 + dt.timedelta(minutes=5))
        self.assertEqual(state["transitions"], [{"alarm": "x", "at": "2026-11-14 10:00"}])

    def test_an_hour_of_failures_prints_one_line(self):
        state = baselined()
        out = [watch.tick(Aws(fail=("list_alarms",)), state, T0 + dt.timedelta(minutes=5 * i)) for i in range(1, 14)]
        self.assertEqual(sum(bool(o) for o in out), 1)
        self.assertIn("NO DATA", out[watch.DOWN_TICKS - 1][0])

    def test_state_file_is_written_600_and_a_broken_one_set_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "reports", "alarms.json")
            watch.write_json(path, {"since": {}, "transitions": []})
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            Path(path).write_text("{broken")
            self.assertEqual(watch.load(path), {"since": None, "transitions": []})
            self.assertTrue(os.path.exists(path + ".bad"))


if __name__ == "__main__":
    unittest.main()
