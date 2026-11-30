import datetime as dt
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scan  # noqa: E402
import scan_findings as sf  # noqa: E402

FIX = HERE / "fixtures"
TREE = "/scan/tree"
NOW = dt.datetime(2026, 11, 23, 5, 0, tzinfo=dt.timezone.utc)


def fixture(name):
    return json.loads((FIX / f"{name}.json").read_text())


def all_findings(repo="demo"):
    return (sf.parse_osv(fixture("osv"), repo, TREE) + sf.parse_trivy(fixture("trivy"), repo)
            + sf.parse_gitleaks(fixture("gitleaks"), repo) + sf.parse_semgrep(fixture("semgrep"), repo))


def notes_gate():
    path = HERE.parent / "notes" / "notes_gate.py"
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("notes_gate_for_scan_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ParserTest(unittest.TestCase):
    """The parsers read what the real tools wrote (fixtures/ holds trimmed copies of their output)."""

    def test_osv_gives_one_finding_per_advisory_group_with_the_lowest_fix_above_the_version(self):
        found = [f for f in sf.parse_osv(fixture("osv"), "demo", TREE) if f["package"] == "requests"]
        self.assertEqual(len(found), 5)
        first = next(f for f in found if f["rule"] == "GHSA-x84v-xcm2-53pg")
        self.assertEqual((first["file"], first["version"], first["ecosystem"], first["fixed"], first["severity"]),
                         ("requirements.txt", "2.19.0", "PyPI", "2.20.0", "high"))
        self.assertEqual(max(f["fixed"] for f in found), "2.33.0")

    def test_trivy_gives_the_failed_dockerfile_checks(self):
        found = sf.parse_trivy(fixture("trivy"), "demo")
        self.assertEqual({(f["rule"], f["severity"]) for f in found},
                         {("DS-0002", "high"), ("DS-0005", "low"), ("DS-0026", "low")})
        self.assertTrue(all(f["kind"] == "config" and f["file"] == "Dockerfile" for f in found))

    def test_gitleaks_gives_the_place_and_never_the_value(self):
        (found,) = sf.parse_gitleaks(fixture("gitleaks"), "demo")
        self.assertEqual((found["kind"], found["severity"], found["file"], found["line"]),
                         ("secret", "critical", "src/app.py", 3))
        self.assertNotIn("REDACTED", json.dumps(found))

    def test_semgrep_gives_the_rule_and_the_line(self):
        found = sf.parse_semgrep(fixture("semgrep"), "demo")
        self.assertEqual({(f["rule"], f["severity"], f["file"], f["line"]) for f in found},
                         {("python-shell-true", "high", "src/app.py", 6), ("python-eval", "medium", "src/app.py", 9)})

    def test_nothing_found_and_odd_documents_give_nothing(self):
        for parsed in (sf.parse_osv({}, "r", TREE), sf.parse_osv({"results": [{"packages": [{}]}]}, "r", TREE),
                       sf.parse_trivy({"Results": None}, "r"), sf.parse_gitleaks(None, "r"), sf.parse_semgrep({}, "r")):
            self.assertEqual(parsed, [])

    def test_hostile_text_is_dropped_or_cleaned_on_the_way_in(self):
        token = "sk-ant-oat01-" + "B" * 30
        doc = fixture("osv")
        pkg = doc["results"][0]["packages"][0]
        pkg["vulnerabilities"][0]["summary"] = f"line one\x1b[31m\nline two {token}"
        found = sf.parse_osv(doc, "demo", TREE)
        self.assertTrue(all(token not in json.dumps(f) and "\x1b" not in json.dumps(f) for f in found))
        pkg["package"]["name"] = "requests; rm -rf /"
        self.assertEqual([f for f in sf.parse_osv(doc, "demo", TREE) if f["package"].startswith("requests")], [])
        report = [{"RuleID": "x y", "File": "../../etc/passwd", "StartLine": "7; drop"}]
        (odd,) = sf.parse_gitleaks(report, "demo")
        self.assertEqual((odd["rule"], odd["file"], odd["line"]), ("unknown", "", 0))


def osv_doc(name, version, ecosystem, fixed):
    """A hand-made OSV-Scanner document for an ecosystem the saved real output lacks, in the real shape."""
    vuln = {"id": "GHSA-aaaa-bbbb-cccc", "summary": "x", "aliases": [],
            "affected": [{"package": {"name": name, "ecosystem": ecosystem},
                          "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": fixed}]}]}]}
    return {"results": [{"source": {"path": TREE + "/manifest", "type": "lockfile"}, "packages": [{
        "package": {"name": name, "version": version, "ecosystem": ecosystem}, "vulnerabilities": [vuln],
        "groups": [{"ids": ["GHSA-aaaa-bbbb-cccc"], "max_severity": "9.8"}]}]}]}


class EcosystemTest(unittest.TestCase):
    CASES = (("org.apache.logging.log4j:log4j-core", "2.14.1", "Maven", "2.17.1"),
             ("golang.org/x/net", "0.1.0", "Go", "0.17.0"), ("socket.io-parser", "4.2.0", "npm", "4.2.3"),
             ("Newtonsoft.Json", "4.5.0.0", "NuGet", "13.0.1"), ("@nestjs/core", "9.0.0", "npm", "9.0.5"))

    def test_every_ecosystem_gives_a_finding_and_the_cards_checker_accepts_it(self):
        sys.path.insert(0, str(HERE.parent / "coder"))
        import scan_cards
        for name, version, eco, fixed in self.CASES:
            with self.subTest(name):
                (found,) = sf.parse_osv(osv_doc(name, version, eco, fixed), "demo", TREE)
                self.assertEqual((found["package"], found["ecosystem"]), (name, eco))
                self.assertEqual(scan_cards.PACKAGE_RE.fullmatch(name) is not None, True)

    def test_a_note_never_quotes_a_name_the_note_gate_would_hold_back(self):
        gate = notes_gate()
        for name, version, eco, fixed in self.CASES:
            with self.subTest(name):
                entries = sf.items(sf.parse_osv(osv_doc(name, version, eco, fixed), "demo", TREE))
                self.assertEqual(gate.flag_reasons(sf.note("2026-11-23", ["demo"], entries, 0)), [])

    def test_what_cannot_be_read_is_counted_not_dropped_quietly(self):
        dropped = []
        found = sf.parse_osv(osv_doc("bad name;rm", "1.0.0", "PyPI", "2.0.0"), "demo", TREE, dropped)
        self.assertEqual((found, dropped), ([], ["PyPI package not readable"]))

    def test_an_at_sign_opens_a_name_only_as_one_scope_and_one_name(self):
        sys.path.insert(0, str(HERE.parent / "coder"))
        import scan_cards
        longest = "@" + "a" * 49 + "/" + "b" * 49
        refused = ("@owner", "@/core", "@a b/core", "@@a/core", "@-a/b", "@a/", "@a/-x", "@a/b/", "@a/b/c", "@a/b/@c/d",
                   "@a/@b/c", "@a/../b", "@a:b/c", "@a@b/c", "@a/b@c", "@a/b:c", "@a/b c", longest + "b", longest.replace("/", "a/"))
        for pattern in (sf.PACKAGE_RE, scan_cards.PACKAGE_RE):
            self.assertTrue(pattern.fullmatch(longest))
            for name in refused:
                with self.subTest(name):
                    self.assertIsNone(pattern.fullmatch(name))


class RankingTest(unittest.TestCase):
    def test_most_severe_first_secrets_before_dependencies_at_the_same_level(self):
        ranked = sf.unify(all_findings())
        levels = [sf.SEVERITIES.index(f["severity"]) for f in ranked]
        self.assertEqual(levels, sorted(levels, reverse=True))
        top = [f for f in ranked if f["severity"] == "critical"]
        self.assertEqual(top[0]["kind"], "secret")

    def test_the_same_finding_twice_is_one(self):
        found = all_findings()
        self.assertEqual(len(sf.unify(found + found)), len(sf.unify(found)))

    def test_keys_are_stable_between_scans_and_differ_between_findings(self):
        again = all_findings()
        self.assertEqual([f["key"] for f in all_findings()], [f["key"] for f in again])
        self.assertEqual(len({f["key"] for f in all_findings()}), len(all_findings()))

    def test_a_dependency_is_one_item_with_the_one_version_that_clears_it(self):
        entries = sf.items(sf.unify(all_findings()))
        (requests,) = [e for e in entries if e.get("package") == "requests"]
        self.assertEqual((requests["advisories"], requests["target"], requests["severity"]), (5, "2.33.0", "high"))
        self.assertIn("requests 2.19.0 in requirements.txt, 5 advisories, upgrade to 2.33.0", sf.item_line(requests))


class CveAndExpiryTest(unittest.TestCase):
    def test_a_dependency_item_carries_the_cve_ids_of_its_advisories(self):
        doc = json.loads((HERE / "fixtures" / "osv.json").read_text())
        found = sf.parse_osv(doc, "demo", "/work")
        deps = [f for f in found if f["kind"] == "dependency"]
        self.assertTrue(any(f["cves"] for f in deps))
        for f in deps:
            self.assertTrue(all(sf.CVE_RE.fullmatch(c) for c in f["cves"]))
        item = sf.items(deps)[0]
        self.assertEqual(item["cves"], sorted(set(item["cves"])))

    def test_an_ignore_line_with_a_past_date_is_a_problem_and_the_finding_is_back(self):
        key = "a" * 12
        text = (f"demo {key} until=2026-01-01 old decision\n" f"demo {'b' * 12} until=2027-01-01 still valid\n"
                f"demo {'c' * 12} no date, as before\n")
        entries, problems = sf.parse_ignore(text, today="2026-11-23")
        self.assertNotIn(("demo", key), entries)
        self.assertEqual(entries[("demo", "b" * 12)], "still valid")
        self.assertIn(("demo", "c" * 12), entries)
        self.assertEqual(len(problems), 1)
        self.assertIn("expired on 2026-01-01", problems[0])

    def test_without_a_date_to_compare_nothing_expires(self):
        entries, problems = sf.parse_ignore(f"demo {'a' * 12} until=2020-01-01 old\n")
        self.assertEqual((len(entries), problems), (1, []))


class IgnoreTest(unittest.TestCase):
    def test_an_accepted_finding_is_not_raised_again_and_an_old_entry_is_reported(self):
        found = sf.unify(all_findings())
        secret = next(f for f in found if f["kind"] == "secret")
        text = f"# accepted\ndemo {secret['key']} test fixture, not a real key\ndemo {'0' * 12} gone since\n"
        entries, problems = sf.parse_ignore(text)
        kept, ignored, unused = sf.apply_ignore(found, entries)
        self.assertEqual((problems, ignored, unused), ([], 1, [("demo", "0" * 12)]))
        self.assertNotIn(secret["key"], {f["key"] for f in kept})
        # The next scan finds the same thing and ignores it again.
        again, _, _ = sf.apply_ignore(sf.unify(all_findings()), entries)
        self.assertEqual([f["key"] for f in again], [f["key"] for f in kept])

    def test_an_entry_without_a_reason_or_with_a_bad_id_is_a_problem_and_ignores_nothing(self):
        found = sf.unify(all_findings())
        entries, problems = sf.parse_ignore(f"demo {found[0]['key']}\ndemo short reason here\n")
        self.assertEqual((entries, len(problems)), ({}, 2))
        self.assertEqual(sf.apply_ignore(found, entries)[1], 0)

    def test_an_entry_for_another_repo_ignores_nothing_here(self):
        found = sf.unify(all_findings())
        entries, _ = sf.parse_ignore(f"other {found[0]['key']} reason\n")
        self.assertEqual(sf.apply_ignore(found, entries)[1], 0)


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.entries = sf.items(sf.unify(all_findings()))

    def test_the_summary_ranks_counts_and_stays_in_one_telegram_message(self):
        text = sf.summary("2026-11-23", ["demo"], self.entries, 0, [], [], [])
        self.assertTrue(text.splitlines()[0].startswith("🔴 Security scan 2026-11-23: 10 items (2 critical, 4 high, 2 medium, 2 low)"))
        self.assertIn(" · 1 repos, 0 ignored", text.splitlines()[0])
        self.assertEqual(text.splitlines()[1], "→ Work down the list, worst first")
        self.assertTrue(text.splitlines()[2].startswith("1. CRITICAL secret demo: src/app.py:3"))
        self.assertIn("send /scan <repo> to the coder bot", text)
        self.assertTrue(text.splitlines()[-1].endswith("Scanned by script, no model."))
        many = [{**self.entries[0], "id": f"{n:08x}"} for n in range(500)]
        self.assertLessEqual(len(sf.summary("2026-11-23", ["demo"], many, 0, [], [], [])), 3500)
        self.assertIn("more, in the scanner's results", sf.summary("2026-11-23", ["demo"], many, 0, [], [], []))

    def test_a_failed_tool_is_shown_as_a_problem_not_as_a_clean_repo(self):
        text = sf.summary("2026-11-23", ["demo"], [], 0, [], [], ["demo: osv-scanner failed (exit 2)"])
        self.assertIn("PROBLEM: demo: osv-scanner failed (exit 2)", text)
        self.assertEqual(text.splitlines()[:2], ["🟠 Security scan 2026-11-23: 0 items (none) · 1 repos, 0 ignored",
                                                "→ Look at the problem below"])

    def test_a_clean_scan_is_green_and_asks_for_nothing(self):
        text = sf.summary("2026-11-23", ["demo"], [], 0, [], [], [])
        self.assertEqual(text.splitlines()[:2], ["✅ Security scan 2026-11-23: 0 items (none) · 1 repos, 0 ignored",
                                                "→ Nothing to do"])

    def test_the_note_passes_the_note_gates_rules_without_a_tap(self):
        text = sf.note("2026-11-23", ["demo"], self.entries, 0)
        self.assertLessEqual(len(text.encode()), 3500)
        self.assertEqual(notes_gate().flag_reasons(text), [])
        self.assertTrue(text.startswith("Source: scanner\n"))
        self.assertNotRegex(text, r"(?i)secret|password|token|credential|\.py|http")

    def test_a_big_note_is_cut_at_a_line_and_still_passes(self):
        many = [{**self.entries[1], "package": f"pkg{n}"} for n in range(400)]
        text = sf.note("2026-11-23", ["demo"], many, 0)
        self.assertLessEqual(len(text.encode()), 3000)
        self.assertEqual(notes_gate().flag_reasons(text), [])

    def test_the_card_task_names_only_checked_fields(self):
        (requests,) = [e for e in self.entries if e.get("package") == "requests"]
        self.assertIn("Upgrade the PyPI package requests from 2.19.0 to 2.33.0 in requirements.txt.", sf.card_task(requests))


FAKE = '''#!{python}
import json, os, sys
log = {log!r}
name = os.path.basename(sys.argv[0])
tree = [a for a in sys.argv[1:] if os.path.isdir(a)]
links = sum(os.path.islink(os.path.join(d, f)) for t in tree for d, _, fs in os.walk(t) for f in fs + [x for x in os.listdir(d)])
open(log, "a").write(json.dumps({{"tool": name, "argv": sys.argv[1:], "links": links, "env": sorted(os.environ)}}) + "\\n")
if os.path.exists({dir!r} + "/fail-" + name):
    sys.exit(2)
text = open({dir!r} + "/" + name + ".json").read()
sys.stdout.write(text.replace("/scan/tree", tree[0] if tree else "/scan/tree").replace('"path": "src/app.py"', '"path": "' + (tree[0] if tree else "") + '/src/app.py"'))
'''


class RunTest(unittest.TestCase):
    """scan.py end to end: a real git mirror, fake tools that replay the real outputs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.bin, self.state, self.mirrors = root / "bin", root / "state", root / "mirrors"
        self.fake_dir, self.log = root / "fake", root / "tools.log"
        self.inbox, self.ignore = root / "inbox", root / "ignore.txt"
        for folder in (self.bin, self.state, self.mirrors, self.fake_dir, self.inbox):
            folder.mkdir()
        for tool, source in (("osv-scanner", "osv"), ("trivy", "trivy"), ("gitleaks", "gitleaks"), ("semgrep", "semgrep")):
            (self.bin / tool).write_text(FAKE.format(python=sys.executable, log=str(self.log), dir=str(self.fake_dir)))
            (self.bin / tool).chmod(0o755)
            (self.fake_dir / f"{tool}.json").write_text((FIX / f"{source}.json").read_text())
        self.make_mirror("demo")
        self.db = self.state / "cache" / "osv-scalibr" / "PyPI" / "all.zip"
        self.db.parent.mkdir(parents=True)
        self.db.write_text("")
        os.utime(self.db, (NOW.timestamp() - 3600, NOW.timestamp() - 3600))
        self.env = {"SCAN_REPOS": "demo", "SCAN_MIRRORS": str(self.mirrors), "SCAN_STATE": str(self.state),
                    "SCAN_IGNORE": str(self.ignore), "SCAN_NOTES_INBOX": str(self.inbox), "SCAN_BIN": str(self.bin),
                    "SCAN_SEMGREP": str(self.bin / "semgrep"), "SCAN_RULES": "rules.yml",
                    "ANTHROPIC_API_KEY": "must-not-reach-tools"}

    def make_mirror(self, name):
        work = Path(self.tmp.name) / f"work-{name}"
        git = lambda *a, cwd=work: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: E731
        work.mkdir()
        git("init", "-q", "-b", "main")
        (work / "requirements.txt").write_text("requests==2.19.0\n")
        os.symlink("/etc/passwd", work / "link")
        git("add", ".")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")
        git("clone", "-q", "--bare", str(work), str(self.mirrors / f"{name}.git"), cwd=self.tmp.name)
        self.fetched(name, minutes_ago=10)

    def fetched(self, name, minutes_ago, failed=False):
        """The coder gate's record in the mirror: when it last fetched main, and whether its last try failed."""
        (self.mirrors / f"{name}.git" / "hermes-main.json").write_text(json.dumps(
            {"fetched": int(NOW.timestamp()) - 60 * minutes_ago, "failed": failed}))

    def run_scan(self, *argv, now=NOW):
        with tempfile.TemporaryFile("w+") as out:
            real, sys.stdout = sys.stdout, out
            try:
                code = scan.main(list(argv) or ["run"], self.env, now)
            finally:
                sys.stdout = real
        return code

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_a_run_writes_ranked_results_for_the_chief_the_gate_and_the_vault(self):
        self.assertEqual(self.run_scan(), 0)
        summary = (self.state / "results" / "chief" / "summary.txt").read_text()
        self.assertIn("Security scan 2026-11-23: 10 items", summary)
        self.assertIn("1. CRITICAL secret demo: src/app.py:3", summary)
        gate = json.loads((self.state / "results" / "gate" / "demo.json").read_text())
        self.assertEqual((gate["scanned"], len(gate["head"]), len(gate["findings"])), ("2026-11-23T05:00:00Z", 40, 26))
        self.assertTrue(any(f["package"] == "requests" and f["file"] == "requirements.txt" for f in gate["findings"]))
        (note,) = list(self.inbox.iterdir())
        self.assertEqual(note.name, "scan-2026-11-23.md")
        self.assertEqual(notes_gate().flag_reasons(note.read_text()), [])

    def test_the_scan_is_offline_and_the_tools_get_no_secrets_and_no_links(self):
        self.run_scan()
        osv = next(c for c in self.calls() if c["tool"] == "osv-scanner")
        self.assertIn("--offline", osv["argv"])
        # A repo cannot switch the scanners off with its own config or comments.
        self.assertEqual(osv["argv"][osv["argv"].index("--config") + 1], str(self.state / "empty.toml"))
        self.assertEqual((self.state / "empty.toml").read_text(), "")
        self.assertIn("--ignore-gitleaks-allow", next(c for c in self.calls() if c["tool"] == "gitleaks")["argv"])
        self.assertIn("--disable-nosem", next(c for c in self.calls() if c["tool"] == "semgrep")["argv"])
        self.assertNotIn("--download-offline-databases", osv["argv"])
        self.assertTrue(all("ANTHROPIC_API_KEY" not in c["env"] and "HOME" in c["env"] for c in self.calls()))
        self.assertEqual(osv["links"], 0)
        gitleaks = next(c for c in self.calls() if c["tool"] == "gitleaks")
        self.assertIn("--redact", gitleaks["argv"])
        self.assertEqual({c["tool"] for c in self.calls()}, {"osv-scanner", "trivy", "gitleaks", "semgrep"})

    def test_refresh_is_the_only_run_that_downloads(self):
        self.assertEqual(self.run_scan("refresh"), 0)
        (call,) = self.calls()
        self.assertIn("--download-offline-databases", call["argv"])

    def test_a_tool_that_fails_is_reported_and_the_exit_code_says_so(self):
        (self.fake_dir / "fail-trivy").write_text("")
        self.assertEqual(self.run_scan(), 1)
        summary = (self.state / "results" / "chief" / "summary.txt").read_text()
        self.assertIn("PROBLEM: demo: trivy failed (exit 2)", summary)
        self.assertIn("2 critical", summary)

    def test_a_repo_with_no_mirror_is_a_problem_not_a_clean_scan(self):
        self.env["SCAN_REPOS"] = "demo,missing"
        self.assertEqual(self.run_scan(), 1)
        self.assertIn("PROBLEM: missing: could not read the mirror", (self.state / "results" / "chief" / "summary.txt").read_text())

    # The copy of main: the coder gate fetches it every hour and leaves a record in the mirror

    def problems(self):
        """The problem lines of the last run, as the chief's chat, the coder gate and the security bot each get them."""
        summary = (self.state / "results" / "chief" / "summary.txt").read_text()
        return ([line.removeprefix("PROBLEM: ") for line in summary.splitlines() if line.startswith("PROBLEM: ")],
                json.loads((self.state / "results" / "gate" / "demo.json").read_text())["errors"],
                json.loads((self.state / "results" / "security" / "items.json").read_text())["errors"])

    def test_a_copy_of_main_fetched_in_the_last_three_hours_is_no_problem(self):
        self.fetched("demo", minutes_ago=179)
        self.assertEqual(self.run_scan(), 0)

    def test_a_failed_fetch_is_a_problem_in_every_result_and_the_scan_still_runs(self):
        self.env.update({"SCAN_FEEDS": "yes"})
        self.feed_files()
        self.fetched("demo", minutes_ago=50 * 60, failed=True)
        self.assertEqual(self.run_scan(), 1)
        line = "demo: main could not be fetched from GitHub; this scan read the copy from 2026-11-21"
        self.assertEqual(self.problems(), ([line], [line], [line]))
        self.assertIn("1. CRITICAL secret demo: src/app.py:3", (self.state / "results" / "chief" / "summary.txt").read_text())

    def test_the_problem_text_stays_the_same_on_later_runs_so_the_security_bot_does_not_repeat_it(self):
        self.env.update({"SCAN_FEEDS": "yes"})
        self.feed_files()
        for failed in (True, False):
            self.fetched("demo", minutes_ago=50 * 60, failed=failed)
            self.run_scan()
            first = self.problems()
            self.run_scan(now=NOW + dt.timedelta(hours=7))
            self.assertEqual(self.problems(), first)
            self.assertEqual(len(first[2]), 1)

    def test_a_copy_older_than_three_hours_is_a_problem_that_names_its_date(self):
        self.env.update({"SCAN_FEEDS": "yes"})
        self.feed_files()
        self.fetched("demo", minutes_ago=181)
        self.assertEqual(self.run_scan(), 1)
        line = "demo: main was last fetched from GitHub on 2026-11-23, over 3 hours before this scan"
        self.assertEqual(self.problems(), ([line], [line], [line]))

    def test_a_missing_or_broken_record_is_a_problem_never_an_all_clear_and_never_a_crash(self):
        self.env.update({"SCAN_FEEDS": "yes"})
        self.feed_files()
        record = self.mirrors / "demo.git" / "hermes-main.json"
        soon = int(NOW.timestamp()) + 3600
        line = "demo: no readable record of when main was last fetched from GitHub, so this may be an old copy"
        for text in (None, "", "{not json", "[]", "null", '"x"', '{"failed": false}', '{"fetched": 1795410000}',
                     '{"fetched": null, "failed": false}', '{"fetched": "2026-11-23", "failed": false}',
                     '{"fetched": true, "failed": false}', '{"fetched": 1e400, "failed": false}',
                     '{"fetched": 1795410000, "failed": "no"}', '{"fetched": %d, "failed": false}' % soon,
                     '{"fetched": 10000000000000000000000, "failed": true}', '{"fetched": 1795410000, "failed": false}' + " " * 70000):
            with self.subTest(record=(text or "")[:60] if text is not None else "no file"):
                record.unlink(missing_ok=True)
                if text is not None:
                    record.write_text(text)
                self.assertEqual(self.run_scan(), 1)
                self.assertEqual(self.problems(), ([line], [line], [line]))
        record.unlink()
        record.mkdir()
        self.assertEqual(self.run_scan(), 1)
        self.assertEqual(self.problems(), ([line], [line], [line]))

    def test_a_fetch_that_never_worked_says_the_copy_has_no_known_date(self):
        self.env.update({"SCAN_FEEDS": "yes"})
        self.feed_files()
        (self.mirrors / "demo.git" / "hermes-main.json").write_text('{"fetched": null, "failed": true}')
        self.assertEqual(self.run_scan(), 1)
        line = "demo: main could not be fetched from GitHub; this scan read a copy of unknown date"
        self.assertEqual(self.problems(), ([line], [line], [line]))

    def test_each_repo_gets_its_own_line_and_the_security_bot_and_the_scan_reply_keep_it_whole(self):
        self.make_mirror("other-repo")
        self.env["SCAN_REPOS"] = "demo,other-repo"
        self.fetched("other-repo", minutes_ago=300)
        self.assertEqual(self.run_scan(), 1)
        other = json.loads((self.state / "results" / "gate" / "other-repo.json").read_text())["errors"]
        self.assertEqual(len(other), 1)
        self.assertTrue(other[0].startswith("other-repo: main was last fetched"))
        self.assertEqual(json.loads((self.state / "results" / "gate" / "demo.json").read_text())["errors"], [])
        # security-daily.py keeps 200 characters of a problem and the gate's /scan reply 120.
        self.assertLessEqual(len(other[0]), 120)

    def test_ignoring_by_id_hides_it_on_the_next_run_and_a_reason_is_required(self):
        self.run_scan()
        summary = (self.state / "results" / "chief" / "summary.txt").read_text()
        ident = re.search(r"CRITICAL secret demo: src/app.py:3 generic-api-key \[([0-9a-f]{8})\]", summary).group(1)
        with self.assertRaises(SystemExit):
            self.run_scan("ignore", "demo", ident, " ")
        self.run_scan("ignore", "demo", ident, "a", "test", "fixture")
        self.assertRegex(self.ignore.read_text(), r"^demo [0-9a-f]{12} until=\d{4}-\d{2}-\d{2} a test fixture\n$")
        self.run_scan()
        again = (self.state / "results" / "chief" / "summary.txt").read_text()
        self.assertIn("1 ignored", again)
        self.assertNotIn("generic-api-key", again)
        self.assertEqual(len(list(self.inbox.iterdir())), 1)

    def test_a_planted_key_in_the_last_scan_never_reaches_the_ignore_file(self):
        # last.json is written by the scanner user and read by `hermes-scanner-ignore`, which root runs.
        self.run_scan()
        last = self.state / "last.json"
        found = json.loads(last.read_text())
        found[0]["key"] = found[0]["key"][:8] + "\ndemo 000000000000 planted"
        last.write_text(json.dumps(found))
        before = self.ignore.read_text() if self.ignore.exists() else ""
        with self.assertRaises(SystemExit):
            self.run_scan("ignore", found[0]["repo"], found[0]["key"][:8], "a test fixture")
        self.assertEqual(self.ignore.read_text() if self.ignore.exists() else "", before)

    def test_ignoring_a_package_covers_its_advisories_of_today_only(self):
        self.run_scan()
        summary = (self.state / "results" / "chief" / "summary.txt").read_text()
        ident = re.search(r"requests 2\.19\.0 .*\[([0-9a-f]{8})\]", summary).group(1)
        self.run_scan("ignore", "demo", ident, "pinned for a legacy host")
        self.assertEqual(len(self.ignore.read_text().splitlines()), 5)
        self.run_scan()
        self.assertNotIn("requests 2.19.0", (self.state / "results" / "chief" / "summary.txt").read_text())

    def test_results_are_group_readable_not_world_readable(self):
        old = os.umask(0o027)
        self.addCleanup(os.umask, old)
        self.run_scan()
        mode = stat.S_IMODE((self.state / "results" / "gate" / "demo.json").stat().st_mode)
        self.assertEqual(mode, 0o640)

    def test_old_or_missing_databases_are_a_problem_because_a_scan_with_them_looks_clean(self):
        os.utime(self.db, (NOW.timestamp() - 5 * 86400, NOW.timestamp() - 5 * 86400))
        self.assertEqual(self.run_scan(), 1)
        self.assertIn("PROBLEM: the vulnerability databases are 5 days old", (self.state / "results" / "chief" / "summary.txt").read_text())
        self.db.unlink()
        self.assertEqual(self.run_scan(), 1)
        self.assertIn("databases are missing", (self.state / "results" / "chief" / "summary.txt").read_text())

    def test_the_oldest_database_decides_so_one_failing_ecosystem_cannot_hide(self):
        npm = self.state / "cache" / "osv-scalibr" / "npm" / "all.zip"
        npm.parent.mkdir(parents=True)
        npm.write_text("")
        os.utime(npm, (NOW.timestamp() - 6 * 86400, NOW.timestamp() - 6 * 86400))
        self.assertEqual(self.run_scan(), 1)
        gate = json.loads((self.state / "results" / "gate" / "demo.json").read_text())
        self.assertTrue(any("6 days old" in e for e in gate["errors"]))

    def feed_files(self, kev_cves=(), score=None, age_days=0):
        feeds = self.state / "feeds"
        feeds.mkdir(parents=True, exist_ok=True)
        (feeds / "kev.json").write_text(json.dumps({"fetched": "x", "cves": {c: "2022-01-01" for c in kev_cves}}))
        (feeds / "epss.json").write_text(json.dumps({"fetched": "x", "date": "2026-11-22",
                                                     "scores": {"CVE-2018-18074": score} if score else {}}))
        for name in ("kev.json", "epss.json"):
            stamp = NOW.timestamp() - age_days * 86400
            os.utime(feeds / name, (stamp, stamp))

    def test_with_the_feeds_on_the_run_writes_enriched_items_for_the_security_bot(self):
        self.env.update({"SCAN_FEEDS": "yes", "SCAN_INTERNET_REPOS": "demo"})
        self.feed_files(kev_cves=["CVE-2018-18074"], score=0.62)
        self.assertEqual(self.run_scan(), 0)
        doc = json.loads((self.state / "results" / "security" / "items.json").read_text())
        dep = next(i for i in doc["items"] if i["kind"] == "dependency" and i["package"] == "requests")
        self.assertEqual((dep["kev"], dep["epss"], dep["exposure"]), (True, 0.62, "internet"))
        self.assertIn("CVE-2018-18074", dep["cves"])
        self.assertEqual(doc["errors"], [])
        other = next(i for i in doc["items"] if i["kind"] != "dependency")
        self.assertFalse(other["kev"])

    def test_old_feeds_are_a_reported_problem_not_a_quiet_gap(self):
        self.env.update({"SCAN_FEEDS": "yes"})
        self.feed_files(age_days=6)
        self.assertEqual(self.run_scan(), 1)
        doc = json.loads((self.state / "results" / "security" / "items.json").read_text())
        self.assertEqual(sum("days old" in e for e in doc["errors"]), 2)

    def test_without_the_feeds_flag_no_security_file_is_written(self):
        self.run_scan()
        self.assertFalse((self.state / "results" / "security").exists())

    def test_a_daily_scan_files_its_note_on_mondays_only(self):
        self.env["SCAN_DAILY"] = "yes"
        self.run_scan()  # NOW is the day of the other tests; see below for its weekday
        monday = NOW.weekday() == 0
        self.assertEqual(any(self.inbox.iterdir()), monday)

    def test_a_dependency_finding_that_cannot_be_read_is_a_problem(self):
        (self.fake_dir / "osv-scanner.json").write_text(json.dumps(osv_doc("bad name;rm", "1.0.0", "PyPI", "2.0.0")))
        self.assertEqual(self.run_scan(), 1)
        self.assertIn("could not be read (PyPI package not readable)", (self.state / "results" / "chief" / "summary.txt").read_text())

    def test_a_note_dropped_twice_in_a_day_replaces_the_first(self):
        self.run_scan()
        self.run_scan()
        self.assertEqual([p.name for p in self.inbox.iterdir()], ["scan-2026-11-23.md"])

    def test_no_inbox_means_no_note(self):
        self.env["SCAN_NOTES_INBOX"] = ""
        self.run_scan()
        self.assertEqual(list(self.inbox.iterdir()), [])


class DropNoteTest(unittest.TestCase):
    def test_the_staged_write_delivers_the_whole_note_and_leaves_nothing(self):
        # What the scan unit's sandbox falls back to when the unnamed-file link fails with EXDEV.
        with tempfile.TemporaryDirectory() as tmp:
            scan.stage_write(tmp, "scan-2026-11-23.md", "the note\n")
            note = Path(tmp) / "scan-2026-11-23.md"
            self.assertEqual(note.read_text(), "the note\n")
            self.assertEqual(os.listdir(tmp), ["scan-2026-11-23.md"])
            self.assertEqual(stat.S_IMODE(note.stat().st_mode), 0o644)

    def test_a_failed_staged_write_raises_and_leaves_no_half_note(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(scan.os, "replace", side_effect=OSError("no")):
                with self.assertRaises(OSError):
                    scan.drop_note(tmp, "scan-x.md", "x\n")
            self.assertEqual([p for p in Path(tmp).rglob("*") if p.is_file()], [])

    def test_a_leftover_in_the_staging_folder_does_not_duplicate_or_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".stage").mkdir()
            (Path(tmp) / ".stage" / "old.md").write_text("left by a killed run\n")
            scan.stage_write(tmp, "scan-y.md", "y\n")
            self.assertEqual((Path(tmp) / "scan-y.md").read_text(), "y\n")
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), [".stage", "scan-y.md"])

    def test_a_note_of_the_same_day_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan.drop_note(tmp, "scan-x.md", "old\n")
            scan.drop_note(tmp, "scan-x.md", "new\n")
            self.assertEqual((Path(tmp) / "scan-x.md").read_text(), "new\n")
            self.assertEqual(os.listdir(tmp), ["scan-x.md"])


class SettingsTest(unittest.TestCase):
    def test_repos_must_be_plain_short_names(self):
        for bad in ("", "a/b", "../x", "a b;c"):
            with self.assertRaises(SystemExit):
                scan.settings({"SCAN_REPOS": bad})
        self.assertEqual(scan.settings({"SCAN_REPOS": "a,b-infra"})["repos"], ["a", "b-infra"])


if __name__ == "__main__":
    unittest.main()
