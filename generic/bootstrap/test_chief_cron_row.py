"""chief-setup.sh keeps the scheduled turns on `todo` only, however config.yaml spells that list."""
import os
import re
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
with open(os.path.join(HERE, "chief-setup.sh"), encoding="utf-8") as f:
    SETUP = f.read()
CHECK = re.search(r'^cfg="\$home/\.hermes/config\.yaml"\n(.*?)^# shellcheck source=cron-job\.sh$', SETUP, re.S | re.M).group(1)


def check(cron):
    """Run the script's cron-row check on a config.yaml whose platform_toolsets holds `cron`."""
    config = "platform_toolsets:\n  cli: [terminal, todo]\n" + cron + "  # a comment\n  slack: [hermes-slack]\ncron:\n  model: haiku\n"
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
        f.write(config)
        f.flush()
        sudo = 'sudo() { if [ "$1" = -u ]; then shift 2; fi; "$@"; }'
        script = "set -euo pipefail\n" + sudo + '\nuser=bots; cfg="$1"\n' + CHECK + 'cat "$cfg"\n'
        done = subprocess.run(["bash", "-c", script, "_", f.name], capture_output=True, text=True)
        if os.path.exists(f.name + ".bak-p12cron"):
            os.remove(f.name + ".bak-p12cron")
        return done


class CronRowTest(unittest.TestCase):
    def test_todo_alone_passes_in_every_spelling(self):
        # `hermes config set` writes the block form; a hand edit or this script's insert, the flow form.
        for row in ("  cron: [todo]\n", "  cron:\n    - todo\n", "  cron:\n  - todo\n"):
            done = check(row)
            self.assertEqual(done.returncode, 0, row + done.stderr)
            self.assertIn("left unchanged", done.stdout)

    def test_any_other_toolset_stops_the_setup(self):
        for row in ("  cron: [todo, terminal]\n", "  cron:\n    - todo\n    - terminal\n",
                    "  cron:\n    - todo\n    # note\n    - terminal\n", "  cron:\n    - terminal\n", "  cron:\n", "  cron: []\n",
                    # an item on the line after its dash, and a scalar that runs on to the next line
                    "  cron:\n    - todo\n    -\n      terminal\n", "  cron:\n  - todo\n  -\n    terminal\n",
                    "  cron:\n    - todo\n      terminal\n", "  cron:\n    - todo\n\n      terminal\n",
                    "  cron: [todo]\n    terminal\n", "  cron: - todo\n", "  cron:\n    -\ttodo\n",
                    # another platform's key, and spellings of the key that YAML reads as cron
                    "  telegram:\n    cron: [todo]\n", '  "cron": [terminal]\n', "  'cron': [terminal]\n",
                    "  cron : [terminal]\n", "  cron: [todo]\n  cron: [terminal]\n"):
            done = check(row)
            self.assertEqual(done.returncode, 1, row + done.stdout)
            self.assertIn("another cron row", done.stderr)

    @unittest.skipUnless("GNU" in subprocess.run(["sed", "--version"], capture_output=True, text=True).stdout, "GNU sed -i")
    def test_a_missing_row_is_added(self):
        done = check("")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("platform_toolsets:\n  cron: [todo]\n  cli:", done.stdout)


if __name__ == "__main__":
    unittest.main()
