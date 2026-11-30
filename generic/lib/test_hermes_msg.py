import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import hermes_msg as hm  # noqa: E402


class ComposeTest(unittest.TestCase):
    def test_the_two_first_lines_are_status_and_action(self):
        m = hm.compose("act", "acme-api-5xx went to ALARM", "api")
        self.assertEqual(m.visible[0], "🔴 acme-api-5xx went to ALARM · api")
        self.assertEqual(m.visible[1], "→ Nothing to do")
        self.assertEqual(hm.compose("warn", "x", todo="Restart it").visible[1], "→ Restart it")

    def test_labels_keep_their_order_whatever_the_argument_order(self):
        m = hm.compose("info", "x", seen="twice", impact="users", why="deploy")
        self.assertEqual([l.split(":")[0] for l in m.visible[2:]], ["Why", "Impact", "Seen before"])

    def test_an_empty_label_is_left_out(self):
        self.assertEqual(len(hm.compose("ok", "x", why="y").visible), 3)

    def test_every_icon_is_one_the_prompt_names(self):
        for icon in ("🔴", "🟠", "✅", "🔵"):
            self.assertIn(icon, hm.PROMPT_LAYOUT)
        for label in hm.LABELS:
            self.assertIn(label + ":", hm.PROMPT_LAYOUT)

    def test_plain_never_shows_more_than_the_visible_budget(self):
        m = hm.compose("act", "x", "y", "z", "a", "b", "c", details=[f"d{i}" for i in range(20)], links=["https://x/1"])
        lines = m.plain().split("\n")
        self.assertLessEqual(len(lines), hm.MAX_VISIBLE)
        self.assertEqual(lines[-1], "https://x/1")  # links last
        self.assertIn("more detail lines not shown", "\n".join(lines))

    def test_kept_lines_survive_trimming_and_stay_outside_the_fold(self):
        m = hm.compose("act", "x", "y", "z", "a", "b", "c", details=[f"d{i}" for i in range(20)], keep=["It is data."])
        self.assertIn("It is data.", m.plain().split("\n"))
        self.assertLessEqual(len(m.plain().split("\n")), hm.MAX_VISIBLE)
        text, fold = m.folded()
        self.assertTrue(text.endswith("\nIt is data."))
        self.assertNotIn("It is data.", text[:fold[1]])

    def test_plain_keeps_details_that_fit(self):
        m = hm.compose("act", "x", details=["one", "two"])
        self.assertEqual(m.plain().split("\n")[2:], ["one", "two"])

    def test_folded_offsets_cover_exactly_the_details(self):
        m = hm.compose("act", "x", "y", details=["évidence 🔴", "second"], links=["https://x/1"])
        text, fold = m.folded()
        u = text.encode("utf-16-le")
        self.assertEqual(u[fold[0] * 2: fold[1] * 2].decode("utf-16-le"), "évidence 🔴\nsecond")
        self.assertTrue(text.endswith("\nhttps://x/1"))
        self.assertTrue(text.startswith("🔴 x · y\n→ Nothing to do\n"))

    def test_no_details_means_no_fold(self):
        self.assertIsNone(hm.compose("ok", "x").folded()[1])

    def test_a_long_line_is_clipped(self):
        m = hm.compose("act", "w" * 500, why="v" * 500)
        self.assertTrue(all(len(l) <= hm.LINE_CAP + 90 for l in m.visible))
        self.assertTrue(m.visible[2].endswith("…"))

    def test_the_telegram_limit_holds_in_utf16_units(self):
        m = hm.compose("act", "x", details=["🔴" * 400] * 20, links=["https://x/1"])
        self.assertLessEqual(hm.units(m.plain()), hm.TELEGRAM_LIMIT)
        text, fold = m.folded()
        self.assertLessEqual(hm.units(text), hm.TELEGRAM_LIMIT)
        self.assertLessEqual(fold[1], hm.units(text))

    def test_cut_marks_what_it_removed(self):
        out = hm.cut("a\n" * 3000, 100)
        self.assertTrue(out.endswith("[cut]"))
        self.assertLessEqual(hm.units(out), 100)
        self.assertEqual(hm.cut("short", 100), "short")




class PromptTest(unittest.TestCase):
    """The model-worded messages carry the same layout as the code-built ones, word for word."""
    ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    SETUPS = {"chief-setup.sh": 4, "infra-digest-setup.sh": 1, "security-setup.sh": 1}  # prompts per script

    def test_every_prompt_holds_the_layout_block_verbatim(self):
        for name, prompts in self.SETUPS.items():
            with open(os.path.join(self.ROOT, "bootstrap", name), encoding="utf-8") as f:
                text = f.read()
            self.assertEqual(text.count(hm.PROMPT_LAYOUT), prompts, name)

    def test_the_layout_is_safe_inside_a_single_quoted_shell_string(self):
        self.assertNotIn("'", hm.PROMPT_LAYOUT)

    def test_the_layout_names_what_the_code_enforces(self):
        for word in hm.LABELS:
            self.assertIn(f"{word}:", hm.PROMPT_LAYOUT)
        self.assertIn(f"at most {hm.MAX_VISIBLE} lines", hm.PROMPT_LAYOUT)
        self.assertIn("Never drop a PROBLEM or NO DATA line", hm.PROMPT_LAYOUT)
        self.assertIn(hm.NOTHING, hm.PROMPT_LAYOUT)


if __name__ == "__main__":
    unittest.main()
