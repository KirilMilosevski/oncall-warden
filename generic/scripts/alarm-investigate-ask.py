#!/usr/bin/env python3
"""Offers an investigation of a new alarm: drafts one request note for the notes gate, which asks the owner for a tap.

Runs as a Hermes --no-agent cron script of the default profile every 5 minutes, so no model is involved and nothing is
read from AWS or GitHub. It reads the changes to ALARM that alarm-watch.py records in reports/alarms.json. For each new
one it drafts a fixed-text request into chief's notes inbox. The gate holds it and sends a card with Approve and Reject;
only an Approve makes alarm-investigate.py wake the model (docs/design/auto-investigate.md).
- One request per alarm and time. A flap inside QUIET is not offered again.
- At most MAX_PER_TICK requests per run, and at most DAILY_CAP a UTC day; past the cap one plain notice says so.
- Only an alarm name of 1 to 39 plain characters is offered; any other name is skipped and counted, never copied into a note.
A request that cannot be handed over is not marked seen and not counted: it is tried again next run, and the failure
is said once per kind (and again after a recovery), not every run.
The first run only marks the alarms it finds as seen. State is in $HERMES_HOME/reports/investigate-ask.json; the failure
last said is in investigate-ask.failing, kept apart so a broken state file can still be spoken about.
Standard library only.
"""
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "hermes_msg.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "lib"))
import hermes_msg  # noqa: E402
import hermes_note  # noqa: E402

STALE = dt.timedelta(hours=3)  # an alarm older than this is no longer worth a look
QUIET = dt.timedelta(minutes=90)  # one request per alarm in this time
KEEP = dt.timedelta(days=14)
MAX_PER_TICK = 3
DAILY_CAP = 6
# The gate's REQUEST_RE accepts exactly this text and a name of up to 39 characters, so a name longer than that
# would be withheld as an encoded run and get only a Reject button.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}")
# The gate's own "credential word" rule would hold a name with one of these and offer only Reject (REVIEW item 12).
CREDENTIAL_WORD = re.compile(r"(?<![a-z0-9])(passwords?|passwd|tokens?|api[ _-]?keys?|secrets?|credentials?|private[ _-]?keys?)(?![a-z0-9])", re.I)
TEMPLATE = ("Source: chief's investigate script, from the alarm watch\nType: Investigation request\n"
            "Request: {alarm} {at}Z\nAlarm: {alarm}\n")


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
        os.replace(path, path + ".bad")  # keep the broken file for a look, and start from a new baseline
        return {}


def transitions_of(home):
    """Changes of state, oldest first as alarm-watch stores them, so two changes in one minute keep their order."""
    try:
        with open(os.path.join(home, "reports", "alarms.json"), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("transitions"), list):
        return None
    out = []
    for t in doc["transitions"]:
        if isinstance(t, dict) and isinstance(t.get("alarm"), str) and isinstance(t.get("at"), str):
            try:
                when(t["at"])
            except ValueError:
                continue
            out.append({"alarm": t["alarm"], "at": t["at"], "to": t.get("to", "ALARM")})
    return out


def deliver(inbox, name, text):
    """Hands the note to the gate whole (hermes_note.hand_over); a note of the same name still waiting is kept."""
    hermes_note.hand_over(inbox, name, text.encode("utf-8"))


def note_name(alarm, at):
    """A file name within the gate's 60 characters, unique per alarm and time (a hash of the full key)."""
    return "investigate-" + hashlib.sha256(f"{alarm} {at}".encode()).hexdigest()[:16]


def tick(state, transitions, now, send_note):
    """One run: drafts a request for each new change to ALARM. Returns the lines to print, usually none."""
    keys = [(t["alarm"], t["at"]) for t in transitions if t["to"] == "ALARM"]
    if not state.get("baseline"):
        state.update(baseline=True, seen=sorted(set(keys)), said={}, day="", offered=0, capped=False)
        return []
    state["failure"] = None  # set only by a run that tried a hand-over: "" it went through, a name it did not
    today = now.strftime("%Y-%m-%d")
    if state.get("day") != today:
        state.update(day=today, offered=0, capped=False)
    said = state.setdefault("said", {})
    seen = {tuple(k) for k in state.get("seen", [])}
    new = sorted((k for k in dict.fromkeys(keys) if k not in seen), key=lambda k: k[1])
    lines, sent, odd = [], 0, 0
    lost = set(state.setdefault("undelivered", []))
    for alarm, at in new:
        if now - when(at) > STALE:
            seen.add((alarm, at))
            if f"{alarm}|{at}" in lost:
                lines.append(hermes_msg.compose(
                    "warn", "An investigation request was never handed over", "it is too old to offer now",
                    "Reply investigate to ask chief by hand", why="the notes gate could not take it for 3 hours").plain())
            continue
        if not NAME.fullmatch(alarm) or CREDENTIAL_WORD.search(alarm):
            odd += 1
            seen.add((alarm, at))
            continue
        if alarm in said and when(at) - when(said[alarm]) < QUIET:
            seen.add((alarm, at))
            continue
        if state["offered"] >= DAILY_CAP:
            seen.add((alarm, at))
            if not state["capped"]:
                state["capped"] = True
                lines.append(hermes_msg.compose(
                    "info", f"Daily investigation limit ({DAILY_CAP}) reached", "no more request cards today",
                    "Reply investigate to ask chief by hand", why="the limit resets at midnight UTC").plain())
            continue
        if sent >= MAX_PER_TICK:
            continue  # not marked seen: offered on a later run, while it is still fresh
        try:
            send_note(note_name(alarm, at), TEMPLATE.format(alarm=alarm, at=at))
        except OSError as error:
            # Not seen, not counted: it is offered again next run. Requests handed over earlier in this run stay marked.
            state["failure"] = hermes_note.failure_kind(error)
            lost.add(f"{alarm}|{at}")
            break
        lost.discard(f"{alarm}|{at}")
        state["failure"] = ""
        said[alarm] = at
        seen.add((alarm, at))
        state["offered"] += 1
        sent += 1
    state["seen"] = sorted(k for k in seen if now - when(k[1]) <= KEEP)
    state["said"] = {a: t for a, t in said.items() if now - when(t) <= KEEP}
    state["undelivered"] = sorted(k for k in lost if now - when(k.split("|", 1)[1]) <= KEEP)
    if odd:
        lines.append(hermes_msg.compose(
            "info", f"{odd} alarm(s) not offered for investigation", "the alarm name is too long, has odd characters or holds a credential word",
            "Reply investigate for each by hand").plain())
    return lines


def speak(home, kind, scope="hand-over"):
    """The line to print for the failure now (kind, or "" when it is over), once per kind and scope: what was last
    said is kept in a file of its own. "run" failures come from anywhere in the run, "hand-over" ones from a request
    the gate did not take; a clean run without a hand-over only ends a "run" failure. If the file cannot be read or
    written, the failure is said again each run."""
    path = os.path.join(home, "reports", "investigate-ask.failing")
    try:
        with open(path, encoding="utf-8") as f:
            last = f.read().strip()
    except (OSError, ValueError):
        last = ""
    if scope == "run" and not kind and not last.startswith("run "):
        return []  # only a run failure ends on a run that handed nothing over
    now = f"{scope} {kind}" if kind else ""
    if now == last:
        return []
    try:
        if kind:
            with open(path, "w", encoding="utf-8") as f:
                f.write(now + "\n")
        else:
            os.unlink(path)
    except OSError:
        pass
    if not kind:
        return [hermes_msg.compose("ok", "Investigation requests work again", "the last failure is over").plain()]
    return [hermes_msg.compose("warn", "Investigation requests failed", kind,
                               "Check the alarm-investigate-ask job on the server. It is tried again every 5 minutes; "
                               "this is said once", why="a request could not be handed to the notes gate"
                               if scope == "hand-over" else "the job stopped before it finished").plain()]


def main(env=os.environ, now=None, dry_run=False):
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    now = now or dt.datetime.now(dt.timezone.utc)
    transitions = transitions_of(home)
    if transitions is None:
        return []  # alarm-watch has not written yet; its own job says when it cannot run
    inbox = env.get("NOTES_INBOX", "/srv/hermes-notes/inbox/chief")
    if not os.path.isdir(inbox):
        return [hermes_msg.compose("warn", "Investigation requests are off", "the notes inbox is missing",
                                   "Check the notes gate on the server", why=f"{inbox} does not exist").plain()]
    path = os.path.join(home, "reports", "investigate-ask.json")
    state = read_state(path)
    lines = tick(state, transitions, now, (lambda name, text: None) if dry_run else
                 (lambda name, text: deliver(inbox, name, text)))
    if dry_run:
        return lines
    write_json(path, state)
    failure = state.get("failure")  # None: no hand-over was tried this run, "": one went through, else the kind that failed
    return lines + (speak(home, failure) if failure is not None else speak(home, "", "run"))


def cli(dry_run=False, env=os.environ):
    """The lines to print. A failure of any kind is said, never read as a quiet day, and once per kind."""
    try:
        return main(env, dry_run=dry_run)
    except Exception as error:  # no model here to protect
        kind = hermes_note.failure_kind(error)
        if dry_run:
            return [hermes_msg.compose("warn", "Investigation requests failed", kind,
                                       "Check the alarm-investigate-ask job on the server").plain()]
        return speak(env.get("HERMES_HOME", os.path.expanduser("~/.hermes")), kind, "run")


if __name__ == "__main__":
    out = cli("--dry-run" in sys.argv[1:])
    if out:
        print("\n".join(out))
