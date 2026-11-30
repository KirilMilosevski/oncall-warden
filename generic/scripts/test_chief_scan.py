import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("chief_scan", Path(__file__).with_name("chief-scan.py"))
chief_scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chief_scan)

NOW = 1_800_000_000.0


class ChiefScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.summary = Path(self.tmp.name) / "summary.txt"
        chief_scan.DIR = self.tmp.name

    def write(self, text, age_days):
        self.summary.write_text(text)
        os.utime(self.summary, (NOW - age_days * 86400, NOW - age_days * 86400))

    def test_a_fresh_summary_is_posted_as_it_is(self):
        self.write("Security scan 2026-11-23: 1 repos, 0 items (none)\n", 1)
        self.assertEqual(chief_scan.main(NOW), "Security scan 2026-11-23: 1 repos, 0 items (none)\n")

    def test_an_old_summary_says_the_scan_did_not_run(self):
        self.write("old text", 12)
        out = chief_scan.main(NOW)
        self.assertTrue(out.startswith("🟠 Security scan is 12 days old · weekly scan\n→ Check the scanner's last run"))
        self.assertIn("Why: the weekly scan did not run", out)
        self.assertIn("old text", out)

    def test_no_summary_is_said_plainly(self):
        self.assertIn("no summary to read", chief_scan.main(NOW))

    def test_a_summary_is_cut_to_one_telegram_message(self):
        self.write("x" * 9000, 0)
        self.assertEqual(len(chief_scan.main(NOW)), chief_scan.MAX_CHARS)

    def test_a_file_that_is_not_text_is_the_same_as_no_summary(self):
        self.summary.write_bytes(b"\xff\xfe\x00bad")
        self.assertIn("no summary to read", chief_scan.main(NOW))


if __name__ == "__main__":
    unittest.main()
