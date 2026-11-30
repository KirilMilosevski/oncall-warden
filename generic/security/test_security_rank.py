import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import security_rank as sr  # noqa: E402


def dep(pkg="requests", file="requirements.txt", severity="high", epss=0.0, kev=False, exposure="internal", cves=("CVE-2024-0001",), repo="app"):
    return {"repo": repo, "kind": "dependency", "id": pkg[:8], "package": pkg, "version": "1.0", "file": file,
            "severity": severity, "epss": epss, "kev": kev, "kev_cves": list(cves) if kev else [], "exposure": exposure,
            "cves": list(cves), "advisories": 1, "target": "2.0", "rule": "GHSA-x", "line": 0}


def secret(file="config.py"):
    return {"repo": "app", "kind": "secret", "id": "abc12345", "severity": "high", "rule": "aws-key", "file": file,
            "line": 3, "package": "", "version": "", "cves": [], "advisories": 0}


class TierTest(unittest.TestCase):
    def test_known_exploited_is_immediate(self):
        self.assertEqual(sr.tier(dep(kev=True, severity="medium")), "immediate")

    def test_secret_is_immediate(self):
        self.assertEqual(sr.tier(secret()), "immediate")

    def test_likely_exploited_on_an_internet_repo_is_immediate_otherwise_digest(self):
        self.assertEqual(sr.tier(dep(epss=0.6, exposure="internet")), "immediate")
        self.assertEqual(sr.tier(dep(epss=0.6, exposure="internal")), "digest")

    def test_critical_or_epss_threshold_is_digest(self):
        self.assertEqual(sr.tier(dep(severity="critical")), "digest")
        self.assertEqual(sr.tier(dep(severity="medium", epss=0.3)), "digest")

    def test_the_rest_is_vault_only(self):
        self.assertEqual(sr.tier(dep(severity="high", epss=0.01)), "vault")

    def test_a_pin_only_docs_use_never_alerts_even_when_known_exploited(self):
        self.assertEqual(sr.tier(dep(kev=True, file="docs/requirements.txt")), "vault")
        self.assertEqual(sr.tier(dep(kev=True, file="app/examples/pom.xml")), "vault")
        self.assertEqual(sr.tier(dep(kev=True, file="requirements.txt")), "immediate")

    def test_shipped_code_and_deployed_sites_still_alert(self):
        for path in ("vendor/lib/go.mod", "third_party/x/requirements.txt", "node_modules/y/package.json",
                     "apps/docs/package.json", "src/tests_utils/pom.xml"):
            self.assertEqual(sr.tier(dep(kev=True, file=path)), "immediate", path)


class PlanTest(unittest.TestCase):
    def run_plan(self, items, state=None, day="2026-11-24", **kw):
        return sr.plan(items, state or {}, day, **kw)

    def test_announced_once(self):
        items = [dep(kev=True)]
        imm, _, _, state = self.run_plan(items)
        self.assertEqual(len(imm), 1)
        imm, _, _, _ = self.run_plan(items, state, day="2026-11-25")
        self.assertEqual(imm, [])

    def test_a_raised_tier_is_announced_again(self):
        _, dig, _, state = self.run_plan([dep(severity="critical")], digest_day=True)
        self.assertEqual(len(dig), 1)
        now_known = dep(severity="critical", kev=True)
        imm, _, _, _ = self.run_plan([now_known], {"seen": {sr.item_id(now_known): state["seen"][sr.item_id(dep(severity="critical"))]}, "sent": {}}, day="2026-11-25")
        self.assertEqual(len(imm), 1)

    def test_cap_holds_extra_immediates_and_the_next_digest_carries_them(self):
        items = [dep(pkg=f"pkg{n}", kev=True, cves=(f"CVE-2024-{n:04d}",)) for n in range(1, 5)]
        imm, dig, held, state = self.run_plan(items)
        self.assertEqual((len(imm), len(held)), (2, 0))  # not a digest day: the rest wait
        self.assertEqual(state["sent"], {"2026-11-24": 2})
        imm, dig, held, state = self.run_plan(items, state, day="2026-11-25", digest_day=True)
        self.assertEqual(len(imm), 2)  # a new day, a new cap
        imm, dig, held, state = self.run_plan(items, state, day="2026-11-25", digest_day=True)
        self.assertEqual((imm, held), ([], []))  # the cap is used up and nothing is left to hold
        self.assertEqual(sum(1 for e in state["seen"].values() if e["announced"] == "immediate"), 4)

    def test_over_cap_on_a_digest_day_goes_to_the_digest_section_once(self):
        items = [dep(pkg=f"pkg{n}", kev=True, cves=(f"CVE-2024-{n:04d}",)) for n in range(1, 5)]
        imm, dig, held, state = self.run_plan(items, digest_day=True)
        self.assertEqual((len(imm), len(held)), (2, 2))
        self.assertEqual(self.run_plan(items, state, day="2026-11-25", digest_day=True)[:3], ([], [], []))

    def test_digest_items_wait_for_a_digest_day(self):
        items = [dep(severity="critical")]
        imm, dig, _, state = self.run_plan(items)
        self.assertEqual((imm, dig), ([], []))
        _, dig, _, _ = self.run_plan(items, state, day="2026-11-25", digest_day=True)
        self.assertEqual(len(dig), 1)

    def test_an_item_missing_from_one_scan_is_not_announced_again_when_it_returns(self):
        item = dep(kev=True)
        _, _, _, state = self.run_plan([item])
        _, _, _, state = self.run_plan([], state, day="2026-11-25")  # the repo's scan failed that day
        imm, _, _, state = self.run_plan([item], state, day="2026-11-26")
        self.assertEqual(imm, [])

    def test_fixed_items_leave_the_state_after_two_weeks(self):
        _, _, _, state = self.run_plan([dep(kev=True)])
        _, _, _, state = self.run_plan([], state, day="2026-12-01")
        self.assertEqual(len(state["seen"]), 1)
        _, _, _, state = self.run_plan([], state, day="2026-12-09")
        self.assertEqual(state["seen"], {})

    def test_facts_are_cut_to_what_one_message_carries(self):
        many = [dep(pkg="p" * 60 + str(n), severity="critical", cves=(f"CVE-2024-{n:04d}",)) for n in range(12)]
        text = sr.facts([], many, many, mode="digest")
        self.assertLessEqual(len(text), sr.MAX_FACTS_CHARS + 80)

    def test_facts_are_empty_when_nothing_is_new(self):
        self.assertEqual(sr.facts([], [], []), "")

    def test_facts_name_only_what_the_rules_produced(self):
        text = sr.facts([dep(kev=True)], [], [])
        self.assertIn("KNOWN EXPLOITED (CVE-2024-0001)", text)
        self.assertIn("fix: upgrade to 2.0", text)

    def test_digest_lines_are_capped_with_a_pointer(self):
        many = [dep(pkg=f"p{n}", severity="critical", cves=(f"CVE-2024-{n:04d}",)) for n in range(20)]
        text = sr.facts([], many, [], mode="digest")
        self.assertEqual(text.count("DIGEST "), sr.MAX_LINES)
        self.assertIn("8 more digest lines", text)


    def test_one_failing_check_on_many_resources_takes_one_digest_line(self):
        buckets = [{"repo": "aws", "kind": "posture", "id": f"bucket_versioning:{n}", "check": "bucket_versioning", "severity": "high", "service": "s3",
                "region": "eu-central-1", "resource": f"bucket-{n}", "title": "bucket has no versioning", "baseline": True}
               for n in range(250)]
        other = {"repo": "aws", "kind": "posture", "id": "password:1", "check": "password_policy", "severity": "critical", "service": "iam",
                 "region": "eu-central-1", "resource": "password-policy", "title": "password policy is weak", "baseline": True}
        text = sr.facts([], buckets + [other], [], mode="digest")
        self.assertEqual(text.count("DIGEST "), 2)
        self.assertIn("250 findings of one check", text)
        self.assertIn("for example bucket-0, bucket-1, bucket-10 and 247 more", text)
        self.assertIn("password policy is weak", text)

    def test_a_check_failing_on_one_resource_keeps_its_own_line(self):
        one = {"repo": "aws", "kind": "posture", "id": "x:1", "check": "x", "severity": "high", "service": "ec2",
               "region": "eu-central-1", "resource": "r1", "title": "t", "baseline": True}
        self.assertEqual(sr.grouped([one]), [sr.line(one)])

    def test_the_same_check_at_two_severities_stays_two_lines(self):
        a = {"repo": "aws", "kind": "posture", "id": "x:1", "check": "x", "severity": "high", "resource": "r1"}
        b = dict(a, id="x:2", severity="critical", resource="r2")
        c = dict(a, id="x:3", resource="r3")
        self.assertEqual(len(sr.grouped([a, b, c])), 2)


if __name__ == "__main__":
    unittest.main()
