#!/usr/bin/env python3
"""Property tests for the gate's Telegram caps, and the shared mask's contract run against the gate's own mask.
Needs requirements-dev.txt (Hypothesis).
Run with: .venv/bin/python generic/coder/test_coder_gate_properties.py"""
import unittest

from hypothesis import given, strategies as st

import ci_text as ci_text_mod  # also puts generic/lib on the path
import common as common_mod
import hermes_mask
from mask_contract import LOGISH, gate_contract


class MaskProperties(gate_contract(hermes_mask.mask)):
    pass


class TelegramCapProperties(unittest.TestCase):
    @given(st.text(), st.integers(0, 5000))
    def test_a_cap_fits_in_utf16_units_and_keeps_the_start(self, text, limit):
        # Any text, lone surrogates from a JSON payload included, once cleaned as every card's parts are.
        cleaned = common_mod.clean(text, 10**6, lines=True)
        capped = common_mod.utf16_cap(cleaned, limit)
        self.assertLessEqual(len(capped.encode("utf-16-le")) // 2, limit)
        self.assertTrue(cleaned.startswith(capped))

    @given(st.lists(LOGISH | st.text(min_size=1000, max_size=4000), max_size=5))
    def test_ci_text_stays_within_its_share_of_a_card(self, parts):
        self.assertLessEqual(len(ci_text_mod.ci_text(parts).encode("utf-16-le")) // 2, ci_text_mod.CI_CAP)

    @given(st.text(max_size=6000))
    def test_the_what_failed_lines_stay_within_their_cap(self, text):
        self.assertLessEqual(len(ci_text_mod.ci_summary(text).encode("utf-16-le")) // 2, ci_text_mod.CI_SUMMARY_CAP)


if __name__ == "__main__":
    unittest.main()
