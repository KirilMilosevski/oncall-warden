#!/usr/bin/env python3
"""Facts for chief's read-only investigation of one alarm, after the owner's Approve. A Hermes cron pre-run script of
the default profile (docs/design/auto-investigate.md).

The owner's tap makes the notes gate write one small file into requests/ (gate-owned, readable here, not writable by
the bots user). Only such a file wakes the model. This script reads those files, picks the oldest one not yet run, checks
the daily cap and the alarm's age, re-validates the alarm name and time, and prints a facts block for the model. It prints
nothing else from the file. Any other tick prints {"wakeAgent": false}, so the model is not woken.
A request is recorded as run before the model starts, so a crash gives silence and never a second run.
State is in $HERMES_HOME/reports/investigate-run.json. --dry-run shows what the next run would print and records nothing.
Standard library only.
"""
import datetime as dt
import json
import os
import re
import sys
import tempfile

REQUESTS = "/srv/hermes-notes/requests"
VAULT = "/srv/hermes-notes/vault"
SILENT = '{"wakeAgent": false}'
STALE = dt.timedelta(hours=6)  # an alarm older than this is not investigated, whenever it was approved
DAILY_CAP = 6
KEEP = dt.timedelta(days=14)
BOT = "chief"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}")
STAMP = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d")


def when(text):
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)


def write_json(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    fd, temp = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def read_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        os.replace(path, path + ".bad")
        return {}


def runbook_name(alarm):
    return f"runbook-{re.sub('[^a-z0-9_-]', '-', alarm.lower())}.md"


def approved_requests(folder):
    """[(approved, alarm, at)] of the gate's records, oldest approval first. A partial, unreadable or odd file is
    skipped without being recorded, so the next tick looks again."""
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return []
    out = []
    for entry in entries:
        if not entry.name.endswith(".json") or not entry.is_file(follow_symlinks=False):
            continue
        try:
            with open(entry.path, encoding="utf-8") as f:
                doc = json.loads(f.read(2000))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(doc, dict) or doc.get("bot") != BOT:
            continue
        alarm, at, approved = doc.get("alarm"), doc.get("at"), doc.get("approved")
        if (isinstance(alarm, str) and NAME.fullmatch(alarm) and isinstance(at, str) and STAMP.fullmatch(at)
                and isinstance(approved, str) and STAMP.fullmatch(approved)):
            try:
                when(at), when(approved)
            except ValueError:
                continue
            out.append((approved, alarm, at))
    return sorted(out)


def facts(alarm, at, approved, now, vault, runbook=None):
    """The facts block. `runbook` is None to look in the vault, or True/False when the caller (the bench replay) knows."""
    age = int((now - when(at)).total_seconds() // 60)
    waited = int((now - when(approved)).total_seconds() // 60)
    if runbook is None:
        runbook = os.path.isfile(os.path.join(vault, "reviewed", runbook_name(alarm)))
    return "\n".join([
        "FACTS (approved investigation)",
        f"Alarm: {alarm}",
        f"Went to ALARM: {at}Z, {age} min ago.",
        f"The owner approved this investigation {waited} min ago.",
        f"Runbook: vault note reviewed/{runbook_name(alarm)}" if runbook
        else f"Runbook: none known (reviewed/{runbook_name(alarm)} not found); say so and propose adding one.",
    ])


def tick(state, requests, now, vault):
    """One run: the facts for the oldest approved request not yet run, or "" when there is nothing to run."""
    today = now.strftime("%Y-%m-%d")
    if state.get("day") != today or not isinstance(state.get("ran"), int):
        state.update(day=today, ran=0)
    if not isinstance(state.get("done"), dict):
        state["done"] = {}
    done = state["done"]
    text = ""
    for approved, alarm, at in requests:
        key = f"{alarm} {at}"
        if key in done:
            continue
        if now - when(at) > STALE:
            done[key] = "stale"
            continue
        if state["ran"] >= DAILY_CAP:
            return ""  # never run over the cap; the request waits and is dropped as stale if the alarm gets too old
        done[key] = "ran"
        state["ran"] += 1
        text = facts(alarm, at, approved, now, vault)
        break
    state["done"] = {k: v for k, v in done.items() if now - when(k.split(" ", 1)[1]) <= KEEP}
    return text


def main(env=os.environ, now=None, dry_run=False):
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    now = now or dt.datetime.now(dt.timezone.utc)
    path = os.path.join(home, "reports", "investigate-run.json")
    state = read_state(path)
    text = tick(state, approved_requests(env.get("REQUESTS", REQUESTS)), now, env.get("VAULT", VAULT))
    if not dry_run:
        write_json(path, state)
    return text


if __name__ == "__main__":
    try:
        text = main(dry_run="--dry-run" in sys.argv[1:])
    except Exception as error:  # a crash must not leave a tool-holding turn to wake: print the quiet line
        print(f"alarm-investigate: {type(error).__name__}", file=sys.stderr)
        text = ""
    print(text or SILENT)
