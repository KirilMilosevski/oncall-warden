import gzip
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scan_feeds as ff  # noqa: E402

ff.RETRY_PAUSE = 0


def kev_doc(n=150, extra=()):
    entries = [{"cveID": f"CVE-2021-{10000 + i}", "dateAdded": "2022-01-01"} for i in range(n)]
    entries += list(extra)
    return json.dumps({"vulnerabilities": entries}).encode()


def epss_file(n=12000, rows=()):
    lines = ["#model_version:v2025.03.14,score_date:2026-11-22T12:55:00Z", "cve,epss,percentile"]
    lines += [f"CVE-2020-{10000 + i},0.0004,0.1" for i in range(n)]
    lines += list(rows)
    return gzip.compress(("\n".join(lines) + "\n").encode())


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        return self.data if n < 0 else self.data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(kev, epss):
    def opener(request, timeout=0):
        url = request.full_url
        data = kev if url in (ff.KEV_URL, ff.KEV_MIRROR) else epss
        if isinstance(data, Exception):
            raise data
        return FakeResponse(data)
    return opener


class ParseTest(unittest.TestCase):
    def test_kev_keeps_plain_cve_ids_and_dates(self):
        out = ff.parse_kev(kev_doc(extra=[{"cveID": "not a cve", "dateAdded": "2022-01-01"},
                                          {"cveID": "CVE-2021-44228", "dateAdded": "2021-12-10"}]))
        self.assertEqual(out["CVE-2021-44228"], "2021-12-10")
        self.assertNotIn("not a cve", out)

    def test_a_short_kev_list_is_refused(self):
        with self.assertRaises(ValueError):
            ff.parse_kev(kev_doc(5))

    def test_epss_keeps_scores_of_one_percent_or_more_and_the_date(self):
        scores, date = ff.parse_epss(epss_file(rows=["CVE-2021-44228,0.97,0.99", "CVE-2021-1,0.005,0.2", "CVE-2021-12345,bad,1"]))
        self.assertEqual(date, "2026-11-22")
        self.assertEqual(scores["CVE-2021-44228"], 0.97)
        self.assertNotIn("CVE-2020-10000", scores)

    def test_a_short_or_garbled_epss_file_is_refused(self):
        with self.assertRaises(ValueError):
            ff.parse_epss(epss_file(10))


class FetchTest(unittest.TestCase):
    def test_a_good_fetch_writes_both_files_and_load_reads_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            errors = ff.fetch(tmp, opener_for(kev_doc(extra=[{"cveID": "CVE-2021-44228", "dateAdded": "2021-12-10"}]),
                                              epss_file(rows=["CVE-2021-44228,0.97,0.99"])))
            self.assertEqual(errors, [])
            kev, epss, problems = ff.load(tmp)
            self.assertIn("CVE-2021-44228", kev)
            self.assertEqual(epss["CVE-2021-44228"], 0.97)
            self.assertEqual(problems, [])

    def test_a_failed_feed_keeps_the_old_file_and_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            ff.fetch(tmp, opener_for(kev_doc(), epss_file()))
            errors = ff.fetch(tmp, opener_for(OSError("down"), b"junk"))
            self.assertEqual(len(errors), 2)
            kev, _, problems = ff.load(tmp)
            self.assertTrue(kev)  # the last good copy is still there
            self.assertEqual(problems, [])

    def test_a_wrong_file_is_not_stored(self):
        with tempfile.TemporaryDirectory() as tmp:
            errors = ff.fetch(tmp, opener_for(b"<html>captive portal</html>", b"not gzip"))
            self.assertEqual(len(errors), 2)
            self.assertFalse((Path(tmp) / "feeds" / "kev.json").exists())

    def test_a_feed_larger_than_its_limit_is_refused(self):
        with self.assertRaises(OSError):
            ff.download(ff.KEV_URL, 10, opener_for(kev_doc(), b""))

    def test_only_https_is_fetched(self):
        with self.assertRaises(OSError):
            ff.download("http://example.com/x", 10, opener_for(b"", b""))

    def test_load_reports_missing_and_old_feeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, problems = ff.load(tmp)
            self.assertEqual(len(problems), 2)
            ff.fetch(tmp, opener_for(kev_doc(), epss_file()))
            old = time.time() - 5 * 86400
            for name in ("kev.json", "epss.json"):
                os.utime(Path(tmp) / "feeds" / name, (old, old))
            self.assertEqual(len(ff.load(tmp)[2]), 2)


class EnrichTest(unittest.TestCase):
    def test_a_kev_cve_and_the_highest_score_are_attached_and_exposure_follows_the_repo(self):
        items = [{"repo": "web", "cves": ["CVE-2021-44228", "CVE-2021-45046"]},
                 {"repo": "tools", "cves": ["CVE-2000-0001"]}, {"repo": "web", "cves": []}]
        ff.enrich_items(items, {"CVE-2021-44228": "2021-12-10"}, {"CVE-2021-44228": 0.97, "CVE-2021-45046": 0.5}, ["web"])
        self.assertEqual((items[0]["kev"], items[0]["epss"], items[0]["exposure"]), (True, 0.97, "internet"))
        self.assertEqual((items[1]["kev"], items[1]["epss"], items[1]["exposure"]), (False, None, "internal"))
        self.assertEqual(items[2]["cves"], [])

    def test_a_feed_that_fails_once_is_tried_again(self):
        import urllib.error
        good, calls = opener_for(kev_doc(), epss_file()), []

        def flaky(request, timeout=0):
            calls.append(request.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)
            return good(request, timeout)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ff.fetch(tmp, flaky), [])
        self.assertEqual(len(calls), 3)

    def test_the_github_copy_is_used_when_cisa_refuses(self):
        import urllib.error
        good, calls = opener_for(kev_doc(), epss_file()), []

        def refuse_cisa(request, timeout=0):
            calls.append(request.full_url)
            if "www.cisa.gov" in request.full_url:
                raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)
            return good(request, timeout)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ff.fetch(tmp, refuse_cisa), [])
        self.assertTrue(any("cisagov/kev-data" in c for c in calls))

    def test_a_list_shorter_than_the_last_copy_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ff.fetch(tmp, opener_for(kev_doc(150), epss_file())), [])
            errors = ff.fetch(tmp, opener_for(kev_doc(120), epss_file()))
            self.assertEqual(len(errors), 1)
            self.assertIn("fewer than the last copy", errors[0])
            self.assertEqual(len(json.loads((Path(tmp) / "feeds" / "kev.json").read_text())["cves"]), 150)

    def test_the_source_of_the_list_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            ff.fetch(tmp, opener_for(kev_doc(), epss_file()))
            self.assertEqual(json.loads((Path(tmp) / "feeds" / "kev.json").read_text())["source"], "cisa.gov")

    def test_a_redirect_between_two_allowed_hosts_is_refused(self):
        handler = ff._SameHostRedirect()
        req = urllib.request.Request(ff.KEV_URL)
        with self.assertRaises(OSError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://raw.githubusercontent.com/someone/else.json")

    def test_a_redirect_to_another_host_or_to_http_is_an_error(self):
        import urllib.request
        handler, request = ff._SameHostRedirect(), urllib.request.Request(ff.EPSS_URL)
        for target in ("https://evil.example/x.gz", "http://epss.empiricalsecurity.com/x.gz"):
            with self.assertRaises(OSError):
                handler.redirect_request(request, None, 302, "Found", {}, target)

    def test_epss_redirect_to_todays_file_on_its_own_host_is_followed(self):
        import urllib.request
        handler, request = ff._SameHostRedirect(), urllib.request.Request(ff.EPSS_URL)
        follow = handler.redirect_request(request, None, 302, "Found", {}, "https://epss.empiricalsecurity.com/epss_scores-2026-11-22.csv.gz")
        self.assertEqual(follow.full_url, "https://epss.empiricalsecurity.com/epss_scores-2026-11-22.csv.gz")

    def test_a_list_that_is_not_an_object_is_a_problem_and_epss_still_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            errors = ff.fetch(tmp, opener_for(b"[1, 2]", epss_file()))
            self.assertEqual(len(errors), 1)
            self.assertTrue((Path(tmp) / "feeds" / "epss.json").exists())

    def test_a_scores_file_that_expands_too_far_is_refused(self):
        import gzip
        bomb = gzip.compress(b"x" * 2_000_000)
        old = ff.MAX_EPSS_TEXT
        ff.MAX_EPSS_TEXT = 1_000_000
        try:
            with self.assertRaises(ValueError):
                ff.parse_epss(bomb)
        finally:
            ff.MAX_EPSS_TEXT = old


if __name__ == "__main__":
    unittest.main()
