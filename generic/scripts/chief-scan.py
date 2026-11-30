#!/usr/bin/env python3
"""Posts the weekly security scan's summary to the chief's chat. A Hermes --no-agent cron script of the default
profile: no model reads or words it. The scanner wrote the text, already cleaned and masked; this only checks that
it is fresh and short enough, and prints it. Reads the summary through an ACL the scanner setup gave this user.
Standard library only.
"""
import os
import sys
import time

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "hermes_msg.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "lib"))
import hermes_msg  # noqa: E402

DIR = os.environ.get("SCAN_RESULTS", "/var/lib/hermes-scanner/results/chief")
MAX_CHARS = 3600  # Telegram's limit is 4,096
STALE_DAYS = 9  # the scan runs weekly; a summary older than this means it did not run


def read(name):
    with open(os.path.join(DIR, name), encoding="utf-8") as f:
        return f.read(MAX_CHARS + 1)


def main(now=None):
    now = now or time.time()
    try:
        text = read("summary.txt")
        age = (now - os.stat(os.path.join(DIR, "summary.txt")).st_mtime) / 86400
    except (OSError, UnicodeDecodeError):
        return hermes_msg.compose("warn", "Security scan has no summary to read", "weekly scan",
                                  "Check the scanner's last run on the server",
                                  why="it has not run, or its results are not readable").plain()
    if age > STALE_DAYS:
        head = hermes_msg.compose("warn", f"Security scan is {int(age)} days old", "weekly scan",
                                  "Check the scanner's last run on the server",
                                  why="the weekly scan did not run; the summary below is the old one").plain()
        return head + "\n\n" + text[:MAX_CHARS - len(head) - 2]
    return text[:MAX_CHARS]


if __name__ == "__main__":
    sys.stdout.write(main() + "\n")
