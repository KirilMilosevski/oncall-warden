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

spec = importlib.util.spec_from_file_location("link", Path(__file__).with_name("alarm-link.py"))
link = importlib.util.module_from_spec(spec)
spec.loader.exec_module(link)

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 11, 15, 14, 30, tzinfo=UTC)
MERGES = ("app: 3 merged in the last 1 day\ninfra: 0 merged in the last 1 day\n"
          "app#142 merged 2026-11-15 13:58Z into main by alexm: switch Redis client to cluster mode\n"
          "app#141 merged 2026-11-15 12:40Z into main by alexm: too early, 104 min before\n"
          "app#143 merged 2026-11-15 14:25Z into main by octo-owner: after the alarm")
FILES = {142: "app#142: 2 files changed\nmodified src/cache/redis.ts\nadded src/config.ts"}


class Github:
    def __init__(self, merged=MERGES, files=None, fail=()):
        self.merged, self.files, self.fail, self.calls = merged, FILES if files is None else files, fail, []

    def __call__(self, name, args=None):
        self.calls.append((name, args))
        if name in self.fail:
            raise RuntimeError("down")
        return self.merged if name == "merged_prs" else self.files[args["number"]]


def alarm(at="2026-11-15 14:24", name="api-5xx"):
    return {"alarm": name, "at": at}


def ready(*transitions):
    state = {}
    link.tick(Github(), state, list(transitions), NOW)
    return state


class AlarmLinkTest(unittest.TestCase):
    def test_the_first_run_marks_what_it_finds_as_seen_and_says_nothing(self):
        gh = Github()
        state = {}
        self.assertEqual(link.tick(gh, state, [alarm()], NOW), [])
        self.assertEqual(gh.calls, [])
        self.assertEqual(link.tick(gh, state, [alarm()], NOW), [])

    def test_a_new_alarm_names_the_prs_merged_in_the_90_minutes_before_and_their_files(self):
        state = ready()
        out = link.tick(Github(), state, [alarm()], NOW)
        self.assertEqual(out[0].splitlines(), [
            "🔵 api-5xx: 1 PR merged before it fired · ALARM at 2026-11-15 14:24Z",
            "→ Check the newest PR first. It is a lead, not a cause.",
            "- app#142 merged 13:58Z (26 min before) by alexm: switch Redis client to cluster mode",
            "  2 files changed: src/cache/redis.ts, src/config.ts",
            link.DATA])
        self.assertEqual(link.tick(Github(), state, [alarm()], NOW), [])  # said once

    def test_the_window_edges_are_inclusive(self):
        merged = ("app: 2 merged in the last 1 day\n"
                  "app#1 merged 2026-11-15 12:54Z into main by a: exactly 90 min before\n"
                  "app#2 merged 2026-11-15 14:24Z into main by a: same minute")
        out = link.tick(Github(merged, {1: "app#1: 0 files changed", 2: "app#2: 0 files changed"}),
                        ready(), [alarm()], NOW)[0]
        self.assertIn("2 PRs merged before it fired", out)
        self.assertIn("app#2 merged 14:24Z (0 min before)", out)

    def test_no_merge_in_the_window_says_so_with_the_repos_read(self):
        out = link.tick(Github(merged="app: 0 merged in the last 1 day\ninfra: 0 merged in the last 1 day"),
                        ready(), [alarm()], NOW)
        self.assertEqual(out, ["🔵 api-5xx: no PR merged in the 90 minutes before it in app, infra · ALARM at 2026-11-15 14:24Z\n"
                               "→ Nothing to do"])

    def test_a_warning_that_the_list_is_incomplete_survives_a_long_message(self):
        prs = "\n".join(["app: 3 merged in the last 1 day (stopped after 3 pages; older merges may be missing)"] +
                         [f"app#{n} merged 2026-11-15 13:{50 + n}Z into main by a: change {n}" for n in range(1, 4)])
        out = link.tick(Github(prs, {n: f"app#{n}: 0 files changed" for n in range(1, 4)}),
                        ready(), [alarm()], NOW)[0]
        self.assertIn("Note: app: older merges may be missing.", out)
        self.assertTrue(out.splitlines()[-1] == link.DATA)

    def test_an_incomplete_merge_list_is_named(self):
        merged = "app: 0 merged in the last 1 day (stopped after 3 pages; older merges may be missing)"
        out = link.tick(Github(merged=merged), ready(), [alarm()], NOW)[0]
        self.assertIn("Note: app: older merges may be missing.", out)

    def test_failed_github_calls_retry_then_say_unknown(self):
        state = ready()
        outs = [link.tick(Github(fail=("merged_prs",)), state, [alarm()], NOW) for _ in range(link.GIVE_UP_TRIES)]
        self.assertEqual(outs[:-1], [[]] * (link.GIVE_UP_TRIES - 1))
        self.assertIn("PR leads UNKNOWN, the GitHub tools failed", outs[-1][0])
        self.assertTrue(outs[-1][0].startswith("🟠 "))
        self.assertEqual(link.tick(Github(), state, [alarm()], NOW), [])

    def test_a_failed_merged_prs_read_is_not_repeated_in_the_same_tick(self):
        gh = Github(fail=("merged_prs",))
        self.assertEqual(link.tick(gh, ready(), [alarm(name="a"), alarm(name="b")], NOW), [])
        self.assertEqual([c[0] for c in gh.calls], ["merged_prs"])

    def test_a_failed_file_list_still_names_the_pr(self):
        out = link.tick(Github(files={}), ready(), [alarm()], NOW)[0]
        self.assertIn("app#142 merged", out)
        self.assertIn("files not read (KeyError)", out)

    def test_an_alarm_found_after_24_hours_gets_no_link(self):
        gh = Github()
        self.assertEqual(link.tick(gh, ready(), [alarm("2026-11-14 10:00")], NOW), [])
        self.assertEqual(gh.calls, [])

    def test_at_most_three_alarms_per_tick_oldest_first(self):
        state = ready()
        many = [alarm(f"2026-11-15 14:2{i}", f"a{i}") for i in range(5)]
        first = link.tick(Github(merged="app: 0 merged in the last 1 day"), state, many, NOW)
        self.assertEqual([o.split()[1] for o in first], ["a0:", "a1:", "a2:"])
        self.assertEqual(len(link.tick(Github(merged="app: 0 merged in the last 1 day"), state, many, NOW)), 2)

    def test_the_message_is_capped(self):
        long = "app: 1 merged in the last 1 day\napp#142 merged 2026-11-15 13:58Z into main by alexm: t"
        files = {142: "app#142: 30 files changed\n" + "\n".join(f"modified {'d/' * 60}{i}" for i in range(30))}
        out = link.tick(Github(long, files), ready(), [alarm()], NOW)[0]
        self.assertLessEqual(len(out), link.MAX_MESSAGE_CHARS + len(" [cut]"))

    def test_a_flapping_alarm_gets_one_message_and_one_github_read_per_tick(self):
        state, gh = ready(), Github()
        flaps = [alarm("2026-11-15 14:10"), alarm("2026-11-15 14:12"), alarm("2026-11-15 14:14")]
        self.assertEqual(len(link.tick(gh, state, flaps, NOW)), 1)
        self.assertEqual([c[0] for c in gh.calls].count("merged_prs"), 1)
        self.assertEqual(link.tick(gh, state, flaps, NOW), [])  # the later two are counted, not sent
        later = flaps + [alarm("2026-11-15 15:45")]
        out = link.tick(gh, state, later, NOW + dt.timedelta(hours=1, minutes=20))
        self.assertIn("Seen before: also went to ALARM 2 more times since the last message about it", out[0])

    def test_each_alarm_counts_its_own_failed_tries(self):
        state = ready()
        two = [alarm(name="a"), alarm(name="b")]
        link.tick(Github(fail=("merged_prs",)), state, two, NOW)
        self.assertEqual(state["tries"], {"a 2026-11-15 14:24": 1, "b 2026-11-15 14:24": 1})

    def test_the_links_keep_each_alarms_prs_without_titles(self):
        state = ready()
        link.tick(Github(), state, [alarm(), alarm(name="quiet", at="2026-11-15 11:00")], NOW)
        self.assertEqual(state["links"], {"api-5xx 2026-11-15 14:24": ["app#142 merged 13:58Z (26 min before)"],
                                          "quiet 2026-11-15 11:00": []})
        state["links"]["old 2026-10-01 10:00"] = []
        link.tick(Github(), state, [], NOW)
        self.assertNotIn("old 2026-10-01 10:00", state["links"])

    def test_changes_to_ok_get_no_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "reports"))
            back = {**alarm("2026-11-15 14:28"), "to": "OK"}
            Path(tmp, "reports", "alarms.json").write_text(json.dumps(
                {"transitions": [alarm(), {**alarm("2026-11-15 14:26"), "to": "ALARM"}, back]}))
            self.assertEqual(link.read_transitions(tmp), [alarm(), {**alarm("2026-11-15 14:26"), "to": "ALARM"}])

    def test_two_alarms_in_one_tick_share_one_merged_prs_read(self):
        gh = Github()
        out = link.tick(gh, ready(), [alarm(name="a"), alarm(name="b")], NOW)
        self.assertEqual(len(out), 2)
        self.assertEqual([c[0] for c in gh.calls].count("merged_prs"), 1)

    def test_bad_entries_in_the_alarm_watch_file_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "reports"))
            path = os.path.join(tmp, "reports", "alarms.json")
            Path(path).write_text(json.dumps({"transitions": [alarm(), {"alarm": 1}, "x", {"at": "y"}]}))
            self.assertEqual(link.read_transitions(tmp), [alarm()])
            Path(path).write_text("{broken")
            self.assertIsNone(link.read_transitions(tmp))
            self.assertIsNone(link.read_transitions(os.path.join(tmp, "missing")))

    def test_main_reads_alarms_from_its_own_hermes_home(self):
        def run(home):
            with mock.patch.dict(os.environ, {"HERMES_HOME": home}, clear=True), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(link.main(), 0)
            return out.getvalue()

        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(run(home), "")  # no alarms.json yet: alarm-watch has not run
            os.makedirs(os.path.join(home, "reports"))
            Path(home, "reports", "alarms.json").write_text(json.dumps({"transitions": [alarm()]}))
            self.assertIn("GITHUB_TOOLS_BEARER not found", run(home))


if __name__ == "__main__":
    unittest.main()
