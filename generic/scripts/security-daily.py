#!/usr/bin/env python3
"""The security bot's daily job: decides whether anything deserves the owner's attention and, if so, prints the facts
for the model to word. A Hermes cron pre-run script of the `security` profile.

Rules decide, not a model (security_rank.py): known-exploited and secrets go out the day they are first seen, at most
two messages a day; the rest waits for Monday's digest or stays in the vault note. A day with nothing new prints the
silent-tick line and the model is never woken, so a quiet day costs nothing and sends nothing. Standard library only.
"""
import datetime as dt
import json
import os
import sys
import zoneinfo

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "security_rank.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "security"))
import posture_parse as pp  # noqa: E402
import security_rank as sr  # noqa: E402

ITEMS = os.environ.get("SECURITY_ITEMS", "/var/lib/hermes-scanner/results/security/items.json")
POSTURE = os.environ.get("SECURITY_POSTURE", "/var/lib/hermes-posture/results/posture.json")
STALE_HOURS = 36
MAX_FILE = 5_000_000
SILENT = '{"wakeAgent": false}'


def read_json(path, default):
    try:
        if os.path.getsize(path) > MAX_FILE:
            return default
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else default
    except (OSError, ValueError):
        return default


def write_atomic(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(temp, path)


def run(items_path, state_path, now):
    """(text, state). Text is empty when there is nothing to say. `now` is the owner's local time, so Monday is
    the owner's Monday."""
    state = read_json(state_path, {})
    today = now.strftime("%Y-%m-%d")
    try:
        age = (now.timestamp() - os.stat(items_path).st_mtime) / 3600
    except OSError:
        age = None
    doc = read_json(items_path, None)
    if doc is None or not isinstance(doc.get("items"), list) or age is None:
        problem = "the scan result is missing or unreadable, so no new CVE check could run today."
        return (f"PROBLEM: {problem}" if state.get("noticed") != today else ""), {**state, "noticed": today}
    if age > STALE_HOURS:
        problem = f"the last scan is {age / 24:.1f} days old, so no new CVE check could run. The daily scan did not finish."
        return (f"PROBLEM: {problem}" if state.get("noticed") != today else ""), {**state, "noticed": today}
    pp.merge_file(doc, POSTURE, now)  # the AWS posture items, when that scan is installed; a broken one is a problem line
    items = [i for i in doc["items"] if isinstance(i, dict) and {"repo", "id", "kind", "severity"} <= set(i)]
    digest_day = now.weekday() == 0
    immediate, digest, held, new = sr.plan(items, state, today, digest_day=digest_day)
    # A tool or feed problem is said the day it first appears (a broken feed quietly turns known-exploited alerts
    # into nothing) and again every Monday; the same problem on the days between is not repeated.
    errors = sorted({str(e)[:200] for e in (doc.get("errors") or [])[:10]})
    problems = errors if digest_day else [e for e in errors if e not in state.get("errors", [])]
    new["errors"] = errors
    parts = [sr.facts(immediate, digest, held, problems=problems, mode="immediate")]
    if digest_day:
        parts.append(sr.facts(immediate, digest, held, mode="digest"))
    return "\n".join(p for p in parts if p), new


def owner_now(home):
    """The current time in the timezone the setup script wrote, UTC when there is none or it is unknown."""
    try:
        with open(os.path.join(home, "scripts", "timezone.txt"), encoding="utf-8") as f:
            return dt.datetime.now(zoneinfo.ZoneInfo(f.read(64).strip()))
    except (OSError, ValueError, zoneinfo.ZoneInfoNotFoundError):
        return dt.datetime.now(dt.timezone.utc)


def main(now=None, dry_run=False):
    # Hermes runs a cron script from $HERMES_HOME/scripts/, so the profile's folder is the one above this file; a
    # variable the cron environment may not pass on must not send the state to another profile.
    home = os.path.dirname(_here) if os.path.basename(_here) == "scripts" else os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    text, state = run(ITEMS, os.path.join(home, "security-state.json"), now or owner_now(home))
    if not dry_run:  # a dry run shows what the next real run would say and uses up nothing
        write_atomic(os.path.join(home, "security-state.json"), state)
    return text


if __name__ == "__main__":
    out = main(dry_run="--dry-run" in sys.argv[1:])
    print(out if out else SILENT)
