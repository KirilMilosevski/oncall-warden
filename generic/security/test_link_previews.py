"""Run with: python3 generic/security/test_link_previews.py. Telegram fetches a link in a bot's message unless the
bot's own profile switches previews off; a profile inherits nothing from chief's."""
import re
import unittest
from pathlib import Path

BOOTSTRAP = Path(__file__).resolve().parents[1] / "bootstrap"
KEY = "disable_link_previews"


class LinkPreviews(unittest.TestCase):
    def test_every_security_setup_run_switches_previews_off(self):
        # Not indented: it runs also when the profile's config.yaml is already there and is left as it is.
        setup = (BOOTSTRAP / "security-setup.sh").read_text()
        self.assertRegex(setup, re.compile(rf"^hermes_as hermes -p security config set platforms\.telegram\.extra\.{KEY} true", re.M))

    def test_the_install_check_fails_without_it(self):
        check = (BOOTSTRAP / "install-check.sh").read_text()
        self.assertRegex(check, rf"check \"the security bot sends no link previews\" sudo grep .*{KEY}: true.*\$prof/config\.yaml")


if __name__ == "__main__":
    unittest.main()
