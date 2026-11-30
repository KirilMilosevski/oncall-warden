import datetime as dt
import importlib.util
import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("record", HERE / "incident-record.py")
record = importlib.util.module_from_spec(spec)
spec.loader.exec_module(record)
sys.path[:0] = [str(HERE.parent / "notes"), str(HERE.parent / "vault-tools")]
import notes_gate  # noqa: E402  the drafts must pass the gate's own checks
import vault_tools  # noqa: E402  and read as the gap 1 format

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 1, 6, 8, 50, tzinfo=UTC)
KEY = "dev-worker-latency 2026-01-06 08:45Z"
LINKS = {"dev-worker-latency 2026-01-06 08:45": ["myapp#999 merged 08:12Z (33 min before)"]}


def change(at, to="ALARM", alarm="dev-worker-latency"):
    return {"alarm": alarm, "at": f"2026-01-06 {at}", "to": to}


class Run:
    """Ticks with a fake inbox; each tick's notes are kept by name."""
    def __init__(self, *baseline):
        self.state, self.notes, self.names, self.fail = {}, {}, [], False
        self.tick(list(baseline), T0)

    def send(self, name, text):
        if self.fail:
            raise PermissionError("inbox")
        self.names.append(name)
        self.notes[re.sub(r"-[0-9a-f]{6}-(open|resolved)$", r"-\1", name)] = text  # tests name notes without the hash

    def tick(self, transitions, now, links=LINKS, acked=None, watched=None):
        return record.tick(self.state, transitions, links, acked or {}, now, self.send, watched)


class IncidentRecordTest(unittest.TestCase):
    def test_the_first_run_marks_what_it_finds_as_seen_and_drafts_nothing(self):
        run = Run(change("08:45"))
        self.assertEqual(run.notes, {})
        self.assertEqual(run.tick([change("08:45")], T0), [])

    def test_a_change_to_alarm_opens_an_incident_and_drafts_its_record(self):
        run = Run()
        out = run.tick([change("08:45")], T0)
        self.assertEqual(out, ["🔴 Incident opened: dev-worker-latency · ALARM at 2026-01-06 08:45Z\n"
                               "→ Tap Approve on its record in the vault bot. That acknowledges the incident.\n"
                               f"{KEY}"])
        note = run.notes["incident-dev-worker-latency-202601060845-open"]
        self.assertIn(f"Incident: {KEY}\nState: open\nAlarm: dev-worker-latency\nIncident date: 2026-01-06\n", note)
        self.assertIn("- myapp#999 merged 08:12Z (33 min before)", note)
        self.assertEqual(run.state["incidents"][KEY]["state"], "open")

    def test_the_drafts_pass_the_gates_rules_and_are_held_as_incident_records(self):
        run = Run()
        run.tick([change("08:45"), change("08:46", "OK")], T0)
        run.tick([change("08:45"), change("08:46", "OK")], T0 + dt.timedelta(minutes=20),
                 acked={KEY: "2026-01-06 08:48"})
        self.assertEqual(len(run.notes), 2)
        for name, text in zip(run.names, run.notes.values()):
            with self.subTest(name=name):
                self.assertRegex(name + ".md", notes_gate.NAME_RE)
                self.assertEqual(notes_gate.flag_reasons(text), [])
                self.assertEqual(notes_gate.incident_of(text)[0], KEY)
        self.assertEqual(notes_gate.incident_of(run.notes["incident-dev-worker-latency-202601060845-resolved"])[1], 2)

    def test_real_alarm_names_pass_the_gates_rules(self):
        for alarm in ("example-app-dev-background-queue-delays", "prod-api-service-5xx-errors-high", "x"):
            with self.subTest(alarm=alarm):
                run, at = Run(), "2026-01-06 08:45"
                seen = [change("08:45", alarm=alarm), change("08:46", "OK", alarm=alarm)]
                run.tick(seen, T0, links={})
                run.tick(seen, T0 + dt.timedelta(minutes=20), acked={record.key_of(alarm, at): "2026-01-06 08:48"})
                for name, text in zip(run.names, run.notes.values()):
                    self.assertRegex(name + ".md", notes_gate.NAME_RE)
                    self.assertEqual(notes_gate.flag_reasons(text), [])
                    self.assertEqual(notes_gate.incident_of(text)[0], record.key_of(alarm, at))
                    self.assertEqual(vault_tools.parse("reviewed/x.md", text)["fields"]["alarm"], alarm)

    def test_alarms_sharing_a_long_prefix_get_their_own_files(self):
        a, b = "my-prod-backend-service-cpu-high", "my-prod-backend-service-memory-high"
        self.assertNotEqual(record.slug(a, "2026-01-06 08:45"), record.slug(b, "2026-01-06 08:45"))

    def test_a_refire_after_the_wait_opens_a_new_incident_even_when_this_job_ran_late(self):
        run = Run()
        run.tick([change("08:45")], T0)
        late = [change("08:45"), change("08:46", "OK"), change("09:10"), change("09:11", "OK")]
        out = run.tick(late, T0 + dt.timedelta(minutes=50))
        self.assertEqual(run.state["incidents"][KEY]["resolved"], "2026-01-06 08:46")
        self.assertIn("dev-worker-latency 2026-01-06 09:10Z", run.state["incidents"])
        self.assertIn("- 08:46 to OK\n", run.notes["incident-dev-worker-latency-202601060845-resolved"])
        self.assertNotIn("09:10", run.notes["incident-dev-worker-latency-202601060845-resolved"])
        self.assertTrue(any(line.startswith("🔴 Incident opened: dev-worker-latency · ALARM at 2026-01-06 09:10Z") for line in out))

    def test_a_stopped_watcher_resolves_nothing(self):
        run = Run()
        seen = [change("08:45"), change("08:46", "OK")]
        run.tick(seen, T0)
        self.assertEqual(run.tick(seen, T0 + dt.timedelta(hours=1), watched=T0), [])
        self.assertEqual(run.state["incidents"][KEY]["state"], "open")
        self.assertIn("Incident resolved", run.tick(seen, T0 + dt.timedelta(hours=1),
                                                    watched=T0 + dt.timedelta(minutes=12))[0])

    def test_approving_the_open_record_acknowledges_it(self):
        run = Run()
        run.tick([change("08:45")], T0)
        out = run.tick([change("08:45")], T0 + dt.timedelta(minutes=5), acked={KEY: "2026-01-06 08:48"})
        self.assertEqual(out, ["✅ Incident acknowledged: dev-worker-latency · at 08:48Z\n→ Nothing to do\n"
                               f"Your tap on its record. {KEY}"])
        self.assertEqual(run.state["incidents"][KEY]["state"], "ack")
        self.assertEqual(run.tick([change("08:45")], T0 + dt.timedelta(minutes=10), acked={KEY: "2026-01-06 08:48"}), [])

    def test_it_resolves_only_after_the_alarm_stays_ok_and_drafts_the_postmortem(self):
        run = Run()
        seen = [change("08:45"), change("08:46", "OK")]
        run.tick(seen, T0)
        run.tick(seen, T0 + dt.timedelta(minutes=5), acked={KEY: "2026-01-06 08:48"})
        self.assertEqual(run.tick(seen, dt.datetime(2026, 1, 6, 8, 59, tzinfo=UTC)), [])
        out = run.tick(seen, dt.datetime(2026, 1, 6, 9, 1, tzinfo=UTC))
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("✅ Incident resolved: dev-worker-latency · OK since 08:46Z, after 1 min\n→ Review its postmortem draft"))
        self.assertIn("ask chief for the postmortem with AWS findings.", out[0])
        self.assertNotIn("Bot Chat", out[0])
        note = run.notes["incident-dev-worker-latency-202601060845-resolved"]
        self.assertIn("Type: Postmortem\n", note)
        self.assertIn("Timeline (UTC):\n- 08:12 lead: myapp#999 merged 08:12Z (33 min before)\n"
                      "- 08:45 to ALARM\n- 08:46 to OK\n- 08:48 acknowledged by the owner's tap on the open record\nTime to", note)
        self.assertIn("acknowledged after it was back to OK, 3 min after the alarm", note)
        self.assertTrue(note.endswith("Fixes tried:\n"))
        self.assertEqual(run.state["incidents"][KEY]["state"], "resolved")

    def test_the_postmortem_reads_as_the_gap_1_format(self):
        run = Run()
        seen = [change("08:45"), change("08:46", "OK")]
        run.tick(seen, T0, acked={})
        run.tick(seen, T0 + dt.timedelta(minutes=20))
        note = run.notes["incident-dev-worker-latency-202601060845-resolved"]
        parsed = vault_tools.parse("reviewed/x.md", "---\nreceived: 2026-01-06\n---\n" + note)
        self.assertEqual(parsed["fields"]["type"], "Postmortem")
        self.assertEqual(parsed["fields"]["alarm"], "dev-worker-latency")
        self.assertEqual(parsed["tried"], [])
        revised = note + "- scaled the service to 2 tasks: worked\nFindings:\n- memory at 97 percent (ecs_services, 08:44Z)\n"
        self.assertEqual(vault_tools.parse("reviewed/x.md", revised)["tried"], [("scaled the service to 2 tasks", "worked")])

    def test_a_flap_stays_one_incident_and_shows_in_the_timeline(self):
        run = Run()
        flap = [change("08:45"), change("08:46", "OK"), change("08:52"), change("08:53", "OK")]
        run.tick(flap[:2], T0)
        run.tick(flap, T0 + dt.timedelta(minutes=5))
        self.assertEqual(len(run.state["incidents"]), 1)
        run.tick(flap, dt.datetime(2026, 1, 6, 9, 9, tzinfo=UTC))
        note = run.notes["incident-dev-worker-latency-202601060845-resolved"]
        self.assertIn("- 08:52 to ALARM\n- 08:53 to OK\n", note)
        self.assertIn("it went to ALARM 2 times", note)
        self.assertIn("OK at 08:53 UTC, 8 min later", note)

    def test_an_alarm_after_its_incident_resolved_opens_a_new_one(self):
        run = Run()
        seen = [change("08:45"), change("08:46", "OK")]
        run.tick(seen, T0)
        run.tick(seen, T0 + dt.timedelta(minutes=20))
        out = run.tick(seen + [change("09:30")], T0 + dt.timedelta(minutes=45))
        self.assertEqual(out[0].split("\n")[0], "🔴 Incident opened: dev-worker-latency · ALARM at 2026-01-06 09:30Z")
        self.assertEqual(len(run.state["incidents"]), 2)

    def test_a_change_found_after_24_hours_opens_nothing_and_ok_alone_opens_nothing(self):
        run = Run()
        self.assertEqual(run.tick([change("08:46", "OK")], T0), [])
        self.assertEqual(run.tick([{**change("08:45"), "at": "2026-01-04 08:45"}], T0), [])
        self.assertEqual(run.state["incidents"], {})

    def test_a_failed_inbox_write_is_said_once_and_tried_again(self):
        run = Run()
        run.fail = True
        first = run.tick([change("08:45")], T0)
        self.assertIn("Incident record not written", first[0])
        self.assertIn("Why: PermissionError", first[0])
        self.assertEqual(run.tick([change("08:45")], T0 + dt.timedelta(minutes=5)), [])
        run.fail = False
        self.assertTrue(run.tick([change("08:45")], T0 + dt.timedelta(minutes=10))[0].startswith("🔴 Incident opened"))

    def test_missing_leads_say_so(self):
        run = Run()
        seen = [change("08:45"), change("08:46", "OK")]
        run.tick(seen, T0, links={"dev-worker-latency 2026-01-06 08:45": []})
        run.tick(seen, T0 + dt.timedelta(minutes=20), links={"dev-worker-latency 2026-01-06 08:45": []})
        self.assertIn("- 08:46 to OK\nPR leads: no PR merged in the 90 minutes before it\nTime to",
                      run.notes["incident-dev-worker-latency-202601060845-resolved"])
        run = Run()
        run.tick([change("08:45")], T0, links={})
        self.assertIn("PR leads: not known yet", run.notes["incident-dev-worker-latency-202601060845-open"])
        run.tick([change("08:45"), change("08:46", "OK")], T0 + dt.timedelta(minutes=20), links={})
        self.assertIn("PR leads: none recorded when this was drafted",
                      run.notes["incident-dev-worker-latency-202601060845-resolved"])
        run.tick([change("09:00", alarm="b")], T0 + dt.timedelta(minutes=15), links={"b 2026-01-06 09:00": []})
        self.assertIn("PR leads: no PR merged", run.notes["incident-b-202601060900-open"])

    def test_a_long_timeline_is_cut_and_the_note_stays_under_the_gates_limit(self):
        run = Run()
        flaps = [change(f"{8 + m // 60:02d}:{m % 60:02d}", "ALARM" if m % 2 else "OK") for m in range(1, 81)]
        run.tick(flaps[:1], T0.replace(hour=8, minute=1))
        run.tick(flaps, T0.replace(hour=10))
        note = run.notes["incident-dev-worker-latency-202601060801-resolved"]
        self.assertIn("more changes, not shown", note)
        self.assertLessEqual(len(note.encode()), notes_gate.MAX_BYTES)

    def test_acks_come_only_from_this_bots_reviewed_notes_and_the_gates_header(self):
        with tempfile.TemporaryDirectory() as vault:
            for folder, bot, received in (("reviewed", "chief", "2026-01-06T08:48:10+00:00"),
                                          ("reviewed", "other", "2026-01-06T08:47:00+00:00"),
                                          ("auto", "chief", "2026-01-06T08:46:00+00:00")):
                os.makedirs(os.path.join(vault, folder), exist_ok=True)
                Path(vault, folder, f"{bot}-20260106-abcd1234.md").write_text(
                    f"---\nsource_bot: {bot}\nreceived: {received}\n---\n\nType: Incident\nIncident: {KEY}\n"
                    "received: 2026-01-06T08:40:00\n")
            self.assertEqual(record.acks(vault, "chief"), {KEY: "2026-01-06 08:48"})
            self.assertEqual(record.acks(os.path.join(vault, "missing"), "chief"), {})

    def test_deliver_moves_a_whole_readable_note_in_and_keeps_one_already_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox")
            os.mkdir(inbox)
            record.deliver(inbox, "incident-x-open", "Source: a\nbody\n")
            path = os.path.join(inbox, "incident-x-open.md")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            self.assertEqual(os.stat(path).st_nlink, 1)
            record.deliver(inbox, "incident-x-open", "Source: b\nother\n")
            self.assertEqual(Path(path).read_text(), "Source: a\nbody\n")
            self.assertEqual(os.listdir(inbox), ["incident-x-open.md"])

    def test_the_watch_time_is_read_from_what_alarm_watch_writes(self):
        spec = importlib.util.spec_from_file_location("watch", HERE / "alarm-watch.py")
        watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(watch)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(record.read_watched(tmp).year, 1)  # no file: nothing resolves
            state = {"since": None, "transitions": []}
            watch.tick(lambda name, args=None: "0 metric alarms", state, T0)
            watch.write_json(os.path.join(tmp, "reports", "alarms.json"), state)
            self.assertEqual(record.read_watched(tmp), T0)

    def test_bad_entries_in_the_alarm_watch_file_are_ignored_and_old_ones_mean_alarm(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "reports"))
            Path(tmp, "reports", "alarms.json").write_text(json.dumps({"transitions": [
                {"alarm": "a", "at": "2026-01-06 08:45"}, {"alarm": "a", "at": "bad"}, {"alarm": 1}, "x",
                change("08:46", "OK")]}))
            self.assertEqual(record.read_transitions(tmp), [change("08:45", alarm="a"), change("08:46", "OK")])
            self.assertIsNone(record.read_transitions(os.path.join(tmp, "missing")))

    def test_main_reads_alarms_from_its_own_hermes_home(self):
        def run(home):
            env = {"HERMES_HOME": home, "NOTES_INBOX": os.path.join(home, "no-inbox")}
            with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(record.main(), 0)
            return out.getvalue()

        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(run(home), "")  # no alarms.json yet: alarm-watch has not run
            os.makedirs(os.path.join(home, "reports"))
            Path(home, "reports", "alarms.json").write_text(json.dumps({"transitions": [change("08:45")]}))
            self.assertIn("the notes inbox is missing", run(home))


if __name__ == "__main__":
    unittest.main()
