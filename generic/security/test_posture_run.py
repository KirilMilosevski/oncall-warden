import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import posture_parse as pp  # noqa: E402
import posture_run as pr  # noqa: E402
import security_rank as sr  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
SUNDAY = dt.datetime(2026, 11, 22, 4, tzinfo=dt.timezone.utc)
MONDAY = dt.datetime(2026, 11, 23, 4, tzinfo=dt.timezone.utc)


class RunTest(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state)
        self.env = {"POSTURE_ACCOUNT_ID": "123456789012"}

    def replay(self, name, mode, now):
        doc = pr.scan(["--mode", mode, "--from-file", str(FIX / name), "--state", self.state], self.env, now)
        pr.write_atomic(f"{self.state}/results/posture.json", doc)
        return doc

    def test_mode_is_full_on_sunday_and_daily_otherwise(self):
        self.assertEqual(pr.choose_mode("auto", SUNDAY), "full")
        self.assertEqual(pr.choose_mode("auto", MONDAY), "daily")
        self.assertEqual(pr.choose_mode("daily", SUNDAY), "daily")

    def test_the_first_full_scan_is_a_baseline_then_only_a_new_open_door_interrupts(self):
        first = self.replay("prowler-ocsf-1.json", "full", SUNDAY)
        self.assertTrue(first["full_seen"])
        self.assertTrue(all(i["baseline"] for i in first["items"]))
        self.assertEqual({sr.tier(i) for i in first["items"]}, {"digest", "vault"})
        second = self.replay("prowler-ocsf-2.json", "daily", MONDAY)
        loud = [i["check"] for i in second["items"] if sr.tier(i) == "immediate"]
        self.assertEqual(loud, ["ec2_securitygroup_allow_ingress_from_internet_to_tcp_port_3389"])
        ids = [i["id"] for i in second["items"]]
        self.assertEqual(len(ids), len(set(ids)))  # no item twice
        self.assertIn("ec2_instance_public_ip", {i["check"] for i in second["items"]})  # kept from the full scan

    def test_a_daily_scan_before_any_full_scan_is_still_a_baseline(self):
        doc = self.replay("prowler-ocsf-1.json", "daily", MONDAY)
        self.assertFalse(doc["full_seen"])
        self.assertTrue(all(i["baseline"] for i in doc["items"]))

    def test_auto_mode_runs_a_full_scan_every_night_until_one_has_finished(self):
        doc = pr.scan(["--from-file", str(FIX / "prowler-ocsf-1.json"), "--state", self.state], self.env, MONDAY)
        self.assertEqual((doc["mode"], doc["full_seen"]), ("full", True))
        pr.write_atomic(f"{self.state}/results/posture.json", doc)
        again = pr.scan(["--from-file", str(FIX / "prowler-ocsf-2.json"), "--state", self.state], self.env, MONDAY)
        self.assertEqual(again["mode"], "daily")

    def test_an_old_baseline_item_missing_from_one_run_comes_back_still_baseline(self):
        self.replay("prowler-ocsf-1.json", "full", SUNDAY)
        door = "ec2_securitygroup_allow_ingress_from_internet_to_tcp_port_22"
        doc = json.loads(Path(f"{self.state}/results/posture.json").read_text())
        gone = [i for i in doc["items"] if i["check"] != door]  # a daily run that missed the door (an API error)
        pr.write_atomic(f"{self.state}/results/posture.json", {**doc, "items": gone})
        back = self.replay("prowler-ocsf-2.json", "daily", MONDAY)
        self.assertTrue(all(i["baseline"] for i in back["items"] if i["check"] == door))
        self.assertNotIn(door, [i["check"] for i in back["items"] if sr.tier(i) == "immediate"])

    def test_error_text_never_carries_an_arn_or_an_account_number(self):
        out = pr.mask("AccessDenied for arn:aws:iam::123456789012:role/x in account 123456789012")
        self.assertNotIn("123456789012", out)
        self.assertNotIn("arn:aws", out)

    def test_a_full_scan_drops_what_was_fixed(self):
        self.replay("prowler-ocsf-2.json", "full", SUNDAY)
        doc = self.replay("prowler-ocsf-1.json", "full", dt.datetime(2026, 11, 29, 4, tzinfo=dt.timezone.utc))
        self.assertNotIn("3389", json.dumps(doc["items"]))

    def test_a_failed_scan_keeps_the_last_good_items_and_says_why(self):
        self.replay("prowler-ocsf-1.json", "full", SUNDAY)
        before = json.loads(Path(f"{self.state}/results/posture.json").read_text())

        def broken(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, stderr="AccessDenied: sts:AssumeRole on arn:aws:iam::123456789012:role/x")
        doc = pr.scan(["--mode", "daily", "--state", self.state], self.env, MONDAY, runner=broken)
        self.assertEqual(doc["items"], before["items"])
        self.assertEqual(doc["scanned"], before["scanned"])
        self.assertTrue(doc["errors"] and "failed" in doc["errors"][0])

    def test_a_first_scan_that_fails_leaves_no_items_and_an_unknown_age(self):
        def broken(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 2, stderr="boom")
        doc = pr.scan(["--mode", "full", "--state", self.state], self.env, SUNDAY, runner=broken)
        self.assertEqual((doc["items"], doc["scanned"]), ([], ""))
        merged = pp.merge_into({"items": [], "repos": []}, doc, SUNDAY)
        self.assertTrue(any("no valid time" in e for e in merged["errors"]))

    def test_prowler_killed_by_a_signal_is_a_failure_even_with_a_partial_file(self):
        self.replay("prowler-ocsf-1.json", "full", SUNDAY)
        before = json.loads(Path(f"{self.state}/results/posture.json").read_text())

        def killed(cmd, **kw):
            out = cmd[cmd.index("-o") + 1]
            shutil.copy(FIX / "prowler-ocsf-2.json", f"{out}/scan.ocsf.json")
            return subprocess.CompletedProcess(cmd, -9, stderr="")
        doc = pr.scan(["--mode", "daily", "--state", self.state], self.env, MONDAY, runner=killed)
        self.assertEqual((doc["items"], doc["scanned"]), (before["items"], before["scanned"]))
        self.assertIn("killed by signal 9", doc["errors"][0])

    def test_a_unit_the_kernel_killed_is_recorded_as_failed_and_keeps_the_last_items(self):
        self.replay("prowler-ocsf-1.json", "full", SUNDAY)
        before = json.loads(Path(f"{self.state}/results/posture.json").read_text())
        self.assertIsNone(pr.record_failure(self.state, "success", MONDAY))
        self.assertIsNone(pr.record_failure(self.state, "exit-code", MONDAY))
        self.assertEqual(json.loads(Path(f"{self.state}/results/posture.json").read_text()), before)
        pr.record_failure(self.state, "oom-kill", MONDAY)
        pr.record_failure(self.state, "oom-kill", MONDAY)  # twice: one line, not two
        after = json.loads(Path(f"{self.state}/results/posture.json").read_text())
        self.assertEqual((after["items"], after["scanned"]), (before["items"], before["scanned"]))
        self.assertEqual(len(after["errors"]), 1)
        self.assertIn("ran out of memory", after["errors"][0])
        merged = pp.merge_into({"items": [], "repos": []}, after, MONDAY)
        self.assertTrue(any("ran out of memory" in e for e in merged["errors"]))  # the daily job says PROBLEM, not all clear

    def test_a_kill_before_any_scan_leaves_no_items_and_a_problem(self):
        pr.record_failure(self.state, "oom-kill", SUNDAY)
        doc = json.loads(Path(f"{self.state}/results/posture.json").read_text())
        self.assertEqual((doc["items"], doc["scanned"]), ([], ""))
        self.assertTrue(doc["errors"])

    def test_a_timeout_is_reported_and_keeps_the_old_scan(self):
        def slow(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)
        doc = pr.scan(["--mode", "full", "--state", self.state], self.env, SUNDAY, runner=slow)
        self.assertIn("did not finish", doc["errors"][0])

    def test_the_real_command_path_reads_prowlers_output_file(self):
        def prowler(cmd, **kw):
            out = cmd[cmd.index("-o") + 1]
            shutil.copy(FIX / "prowler-ocsf-1.json", f"{out}/scan.ocsf.json")
            return subprocess.CompletedProcess(cmd, 3, stderr="")
        doc = pr.scan(["--mode", "full", "--state", self.state], self.env, SUNDAY, runner=prowler)
        self.assertEqual((len(doc["items"]), doc["errors"]), (4, []))

    def test_another_account_is_discarded(self):
        self.env["POSTURE_ACCOUNT_ID"] = "999999999999"
        doc = pr.scan(["--mode", "full", "--from-file", str(FIX / "prowler-ocsf-1.json"), "--state", self.state], self.env, SUNDAY)
        self.assertEqual(doc["items"], [])
        self.assertIn("other than the configured one", doc["errors"][0])

    def test_the_command_line_is_read_only_and_scoped(self):
        daily = pr.command("/x/prowler", "daily", "/out")
        self.assertEqual(daily[:3], ["/x/prowler", "aws", "--profile"])
        self.assertIn("-z", daily)
        self.assertEqual(daily[daily.index("-c") + 1:], sorted(pp.HIGH_RISK))
        full = pr.command("/x/prowler", "full", "/out", ["eu-central-1"])
        self.assertIn("medium", full)
        self.assertEqual(full[-2:], ["-f", "eu-central-1"])
        self.assertNotIn("--security-hub", daily + full)  # nothing is sent anywhere

    def test_the_scan_environment_holds_paths_and_no_keys(self):
        env = pr.environment("/s", "/c")
        self.assertEqual(env["AWS_SHARED_CREDENTIALS_FILE"], "/c/credentials")
        self.assertFalse([k for k in env if "KEY" in k or "TOKEN" in k or "SECRET" in k])


def rec(check, n, severity="High"):
    """One failed Prowler finding of `check` on resource number `n`."""
    return {"status_code": "FAIL", "severity": severity, "metadata": {"event_code": check},
            "cloud": {"account": {"uid": "123456789012"}}, "finding_info": {"title": check},
            "resources": [{"uid": f"arn:aws:x:eu-central-1:123456789012:thing/r{n:05d}", "group": {"name": "x"}, "region": "eu-central-1"}]}


class CapTest(unittest.TestCase):
    """A big account: more findings than the old cap of 300, mostly of one repeated check."""

    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state)
        self.env = {"POSTURE_ACCOUNT_ID": "123456789012"}
        self.raw = Path(self.state) / "raw.json"

    def replay(self, records, mode, now, write=True):
        self.raw.write_text(json.dumps(records))
        doc = pr.scan(["--mode", mode, "--from-file", str(self.raw), "--state", self.state], self.env, now)
        if write:
            pr.write_atomic(f"{self.state}/results/posture.json", doc)
        return doc

    def big(self, n=400):
        return [rec("a_repeated_check", i) for i in range(n)] + [rec("m_other_check", 1, "Medium")]

    def test_a_repeated_check_cannot_crowd_out_other_findings(self):
        doc = self.replay(self.big() + [rec("z_late_check", 1)], "full", SUNDAY)
        self.assertIn("z_late_check", {i["check"] for i in doc["items"]})
        self.assertIn("m_other_check", {i["check"] for i in doc["items"]})

    def test_a_new_high_finding_late_in_the_alphabet_is_seen_and_is_new(self):
        self.replay(self.big(), "full", SUNDAY)
        doc = self.replay(self.big() + [rec("zz_new_check", 1)], "full", MONDAY)
        new = [i for i in doc["items"] if i["check"] == "zz_new_check"]
        self.assertEqual([i["baseline"] for i in new], [False])

    def test_fixing_one_finding_does_not_make_an_old_one_look_new(self):
        self.replay(self.big(), "full", SUNDAY)
        doc = self.replay(self.big()[1:], "full", MONDAY)
        self.assertEqual([i["id"] for i in doc["items"] if not i["baseline"]], [])

    def test_the_baseline_names_every_scanned_finding(self):
        doc = self.replay(self.big(), "full", SUNDAY)
        self.assertEqual(len(doc["baseline_ids"]), 401)

    def test_every_critical_is_kept(self):
        doc = self.replay(self.big(2600) + [rec("c_critical", i, "Critical") for i in range(40)], "full", SUNDAY)
        self.assertEqual(sum(i["severity"] == "critical" for i in doc["items"]), 40)

    def test_what_was_left_out_is_counted_and_said_never_a_clear(self):
        doc = self.replay(self.big(2600) + [rec("z_late_check", 1)], "full", SUNDAY)
        self.assertGreater(doc["omitted"], 0)
        self.assertEqual(len(doc["items"]) + doc["omitted"], 2602)
        merged = pp.merge_into({"items": [], "repos": []}, doc, SUNDAY)
        self.assertTrue(any(str(doc["omitted"]) in e and "not listed" in e for e in merged["errors"]))
        self.assertIn("z_late_check", {i["check"] for i in doc["items"]})  # the cut is fair across checks

    def test_a_cut_that_the_old_version_made_is_said_even_before_the_next_scan(self):
        cut = pp.carry_forward(pp.parse(json.dumps(self.big()))[0][:300], None, "2026-11-24")
        merged = pp.merge_into({"items": [], "repos": []}, {"scanned": "2026-11-25T04:30:00Z", "items": cut}, MONDAY)
        self.assertTrue(any("cut at 300" in e for e in merged["errors"]))

    def test_the_first_run_after_the_old_cut_neither_floods_nor_hides(self):
        # A cut state as the old code wrote it: 300 items, 300 baseline ids, full_seen, cut by (severity, id).
        recs = self.big(400)[:-1] + [rec("b_high_check", i) for i in range(5)]
        cut = pp.parse(json.dumps(recs))[0][:300]
        legacy = {"scanned": "2026-11-24T04:30:00Z", "ran": "2026-11-24T04:30:00Z", "mode": "full", "full_seen": True, "errors": [],
                  "items": [{**i, "baseline": True, "first_seen": "2026-11-24"} for i in cut], "baseline_ids": sorted(i["id"] for i in cut)}
        pr.write_atomic(f"{self.state}/results/posture.json", legacy)
        # Tonight: the same account plus one really new finding that sorts inside the old cut and one after it.
        inside = next(r for r in (rec("a_repeated_check", n) for n in range(90000, 91000)) if pp.parse(json.dumps([r]))[0][0]["id"] < cut[-1]["id"])
        doc = self.replay(recs + [inside, rec("zz_after_cut", 1)], "full", MONDAY)
        fresh = {(i["check"], i["id"]) for i in doc["items"] if not i["baseline"]}
        self.assertEqual({c for c, _ in fresh}, {"a_repeated_check"})  # the 100 old ones past the cut are baseline, the real one is new
        self.assertEqual(len(fresh), 1)
        self.assertEqual(next(iter(fresh))[1], pp.parse(json.dumps([inside]))[0][0]["id"])
        self.assertNotIn("legacy_cut", doc)  # a full scan ends the migration
        self.assertEqual(len(doc["baseline_ids"]), 406)  # the 405 old findings and the one after the cut; the new one is not baseline

    def test_a_daily_run_first_keeps_the_migration_open_until_a_full_scan(self):
        recs = self.big(400)[:-1]
        cut = pp.parse(json.dumps(recs))[0][:300]
        legacy = {"scanned": "2026-11-24T04:30:00Z", "mode": "full", "full_seen": True, "errors": [],
                  "items": [{**i, "baseline": True, "first_seen": "2026-11-24"} for i in cut], "baseline_ids": sorted(i["id"] for i in cut)}
        pr.write_atomic(f"{self.state}/results/posture.json", legacy)
        daily = self.replay(recs, "daily", MONDAY)
        self.assertIn("legacy_cut", daily)
        merged = pp.merge_into({"items": [], "repos": []}, daily, MONDAY)
        self.assertTrue(any("cut at 300" in e for e in merged["errors"]))
        full = self.replay(recs, "full", dt.datetime(2026, 11, 29, 4, tzinfo=dt.timezone.utc))
        self.assertNotIn("legacy_cut", full)
        self.assertEqual([i for i in full["items"] if not i["baseline"]], [])
        merged = pp.merge_into({"items": [], "repos": []}, full, MONDAY)
        self.assertFalse(any("cut at 300" in e for e in merged["errors"]))

    def test_a_new_open_door_after_the_first_run_is_new_even_before_the_full_scan(self):
        recs = self.big(400)[:-1]
        cut = pp.parse(json.dumps(recs))[0][:300]
        legacy = {"scanned": "2026-11-24T04:30:00Z", "mode": "full", "full_seen": True, "errors": [],
                  "items": [{**i, "baseline": True, "first_seen": "2026-11-24"} for i in cut], "baseline_ids": sorted(i["id"] for i in cut)}
        pr.write_atomic(f"{self.state}/results/posture.json", legacy)
        self.replay(recs, "daily", MONDAY)
        door = rec("s3_bucket_public_access", 1)  # sorts after the old cut's last item
        doc = self.replay(recs + [door], "daily", dt.datetime(2026, 11, 24, 4, tzinfo=dt.timezone.utc))
        new = [i for i in doc["items"] if i["check"] == "s3_bucket_public_access"]
        self.assertEqual([(i["baseline"], sr.tier(i)) for i in new], [(False, "immediate")])

    def test_the_largest_possible_file_fits_what_the_readers_accept(self):
        item = {"repo": "aws", "kind": "posture", "id": "x" * 140, "check": "c" * 101, "severity": "high", "title": "t" * 120, "service": "s" * 30,
                "region": "r" * 30, "resource": "n" * 60, "high_risk": True, "baseline": True, "file": "", "first_seen": "2026-11-24"}
        doc = {"items": [item] * pp.MAX_ITEMS, "baseline_ids": ["y" * 140] * pp.MAX_BASELINE_IDS}
        self.assertLess(len(json.dumps(doc)), pp.MAX_RESULT)


if __name__ == "__main__":
    unittest.main()
