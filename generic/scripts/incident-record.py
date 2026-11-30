#!/usr/bin/env python3
"""Keeps one incident record per alarm, open -> ack -> resolved, drafted to chief's notes inbox (gap 3).

Runs as a Hermes --no-agent cron script of the default profile every 5 minutes, so no model is
involved. It reads the changes to ALARM and OK that alarm-watch.py records in reports/alarms.json,
and the PR leads alarm-link.py keeps in reports/alarm-links.json.
- open: a change to ALARM with no incident open for that alarm drafts an Incident record.
- ack: the owner approving that record in the approver bot is the acknowledgement. The time is the
  "received:" line the gate writes into the reviewed note, so a note cannot set its own.
- resolved: once the alarm has been OK for SETTLE with no change back, a Postmortem draft follows,
  with the timeline, time to acknowledge and time to resolve. Changes in between are timeline lines.
Every draft carries an "Incident:" line, so the gate holds it for a tap and an approved one replaces
the earlier record. Bots never write the vault. It prints one line per state change, and nothing
otherwise. The first run only marks the changes it finds as seen.
State is in $HERMES_HOME/reports/incidents.json. Standard library only.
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

VAULT = "/srv/hermes-notes/vault"
STALE = dt.timedelta(hours=24)  # a change found later than this opens no incident
SETTLE = dt.timedelta(minutes=15)  # OK this long, with no change back, resolves the incident
KEEP = dt.timedelta(days=14)
MAX_TIMELINE = 30
MAX_NOTE_BYTES = 3400  # the gate drops notes over 3,500 bytes
SOURCE = "Source: chief's incident record script, from the alarm watch's changes and chief's alarm links"
RECEIVED = re.compile(r"^received: (\d{4}-\d\d-\d\dT\d\d:\d\d)", re.M)
SOURCE_BOT = re.compile(r"^source_bot: (\S+)$", re.M)
LEAD_MINUTES = re.compile(r"\((\d+) min before\)$")
INCIDENT = re.compile(r"^Incident: *(\S.{0,299}?) *$", re.M)


def when(text):
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)


def minutes(a, b):
    return int((when(b) - when(a)).total_seconds() // 60)


def write_json(path, data):
    """Directory 700, file 600, and the file appears whole or not at all."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    fd, temp = tempfile.mkstemp(dir=folder, prefix=".tmp-")  # created 600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def read_json(path, key):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get(key)
    except (OSError, ValueError, AttributeError):
        return None


def read_transitions(home):
    found = read_json(os.path.join(home, "reports", "alarms.json"), "transitions")
    if not isinstance(found, list):
        return None
    out = []
    for t in found:
        if isinstance(t, dict) and isinstance(t.get("alarm"), str) and isinstance(t.get("at"), str):
            try:
                when(t["at"])
            except ValueError:
                continue
            out.append({"alarm": t["alarm"], "at": t["at"], "to": t.get("to", "ALARM")})
    return out


def read_watched(home):
    """When alarm-watch last read every changed alarm's history; unknown means nothing resolves."""
    try:
        return dt.datetime.fromisoformat(read_json(os.path.join(home, "reports", "alarms.json"), "looked"))
    except (TypeError, ValueError):
        return dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def acks(vault, bot):
    """{incident key: approval time} from the gate's header of each reviewed note of this bot."""
    out = {}
    try:
        paths = sorted(os.scandir(os.path.join(vault, "reviewed")), key=lambda e: e.name)
    except OSError:
        return out
    for entry in paths:
        if not (entry.name.startswith(f"{bot}-") and entry.name.endswith(".md")) or not entry.is_file(follow_symlinks=False):
            continue
        try:
            with open(entry.path, encoding="utf-8") as f:
                head, _, body = f.read(8000).partition("\n---\n")
        except (OSError, UnicodeDecodeError):
            continue
        source, got, key = SOURCE_BOT.search(head), RECEIVED.search(head), INCIDENT.search(body)
        if source and source[1] == bot and got and key:
            at = got[1].replace("T", " ")
            out[key[1]] = min(out.get(key[1], at), at)  # the earliest approval is the acknowledgement
    return out


def slug(alarm, at):
    """A file name within the gate's 60 characters (56 with "-resolved"), unique per incident."""
    name = re.sub(r"[^A-Za-z0-9]+", "-", alarm).strip("-")[:18] or "alarm"
    digest = hashlib.sha256(key_of(alarm, at).encode()).hexdigest()[:6]  # names cut to 18 can share a prefix
    return f"incident-{name}-{at[:10].replace('-', '')}{at[11:13]}{at[14:16]}-{digest}"


def alarm_line(alarm):
    return f"Alarm: {alarm}"


def key_of(alarm, at):
    return f"{alarm} {at}Z"


def lead_lines(links, alarm, at, final=False):
    found = links.get(f"{alarm} {at}") if isinstance(links, dict) else None
    if found is None and final:  # alarm-link sends one message per alarm in 90 minutes, or gave up
        return ["PR leads: none recorded when this was drafted; see the alarm link messages in chief's chat"]
    if found is None:
        return ["PR leads: not known yet; the alarm link message names them if one is sent"]
    if not found:
        return ["PR leads: no PR merged in the 90 minutes before it"]
    return ["PR leads, merges before the alarm (a lead, not a cause):"] + [f"- {lead}" for lead in found]


def open_note(inc, links):
    alarm, at = inc["alarm"], inc["opened"]
    lines = [SOURCE, "Type: Incident", f"Incident: {key_of(alarm, at)}", "State: open", alarm_line(alarm),
             f"Incident date: {at[:10]}", f"Opened: {at[11:]} UTC, when the alarm went to ALARM",
             "Approving this record acknowledges the incident."]
    return "\n".join(lines + lead_lines(links, alarm, at)) + "\n"


def resolved_note(inc, changes, links):
    alarm, at, end, ack = inc["alarm"], inc["opened"], inc["resolved"], inc.get("acked")
    events = [(c["at"], f"to {c['to']}") for c in changes]
    for lead in (links.get(f"{alarm} {at}") or []) if isinstance(links, dict) else []:
        before = LEAD_MINUTES.search(lead)
        merged = when(at) - dt.timedelta(minutes=int(before[1])) if before else when(at)
        events.append((f"{merged:%Y-%m-%d %H:%M}", f"lead: {lead}"))
    if ack:
        events.append((ack, "acknowledged by the owner's tap on the open record"))  # "owner approved" trips a gate rule
    events.sort(key=lambda e: e[0])
    shown = [f"- {t[11:] if t[:10] == at[:10] else t} {what}" for t, what in events[:MAX_TIMELINE]]
    if len(events) > MAX_TIMELINE:
        shown.append(f"- and {len(events) - MAX_TIMELINE} more changes, not shown")
    alarms = sum(c["to"] == "ALARM" for c in changes)
    took = minutes(at, end)
    acked = (f"acknowledged after {minutes(at, ack)} min" if ack and ack <= end
             else f"acknowledged after it was back to OK, {minutes(at, ack)} min after the alarm" if ack
             else "not acknowledged")
    lines = [SOURCE, "Type: Postmortem", f"Incident: {key_of(alarm, at)}", "State: resolved", alarm_line(alarm),
             f"Incident date: {at[:10]}",
             f"Summary: {alarm} went to ALARM at {at[11:]} UTC and was back to OK at {end[11:]} UTC, {took} min later;"
             f" {acked}; it went to ALARM {alarms} time{'s' if alarms != 1 else ''}.",
             "Timeline (UTC):", *shown,
             *([] if (links.get(f"{alarm} {at}") if isinstance(links, dict) else None)
               else lead_lines(links, alarm, at, final=True)),
             f"Time to acknowledge: {minutes(at, ack)} min" if ack else "Time to acknowledge: none",
             f"Time to resolve: {took} min",
             "Root cause: unknown",
             "Findings: none yet. infra's cited findings are added when the owner asks chief for the postmortem.",
             "Fixes tried:"]
    return "\n".join(lines) + "\n"


def deliver(inbox, name, text):
    """Hands the note to the gate whole (hermes_note.hand_over). A note of the same name still waiting there is
    this one from an earlier run, so it is kept."""
    data = text.encode("utf-8")
    if len(data) > MAX_NOTE_BYTES:
        data = data[:MAX_NOTE_BYTES].rsplit(b"\n", 1)[0] + b"\n"
    hermes_note.hand_over(inbox, name, data)


def tick(state, transitions, links, acked, now, send_note, watched=None):
    """One run: moves each incident on and drafts its records. Returns the lines to print.

    watched is when alarm-watch last read every changed alarm's history; an OK resolves only once it has
    looked for SETTLE after it, so a stopped or failing watcher cannot resolve an incident on old data.
    A change to ALARM SETTLE or more after an OK ends the incident at that OK and opens a new one, even
    when this job ran late.
    """
    looked = min(now, watched) if watched else now
    keys = [(t["alarm"], t["at"], t["to"]) for t in transitions]
    if not state.get("baseline"):
        state.update(baseline=True, seen=sorted(map(list, set(keys))), incidents={}, failed={})
        return []
    seen = {tuple(k) for k in state.get("seen", [])}
    incidents, failed, out = state.setdefault("incidents", {}), state.setdefault("failed", {}), []
    live = {inc["alarm"]: key for key, inc in incidents.items() if inc["state"] != "resolved"}

    for alarm, at, to in sorted((k for k in dict.fromkeys(keys) if k not in seen), key=lambda k: k[1]):
        seen.add((alarm, at, to))
        if to == "ALARM" and alarm in live:
            inc = incidents[live[alarm]]
            before = [t for t in transitions if t["alarm"] == alarm and inc["opened"] <= t["at"] < at]
            if before and before[-1]["to"] == "OK" and when(at) - when(before[-1]["at"]) >= SETTLE:
                inc.update(state="resolved", resolved=before[-1]["at"])
                del live[alarm]
        if to == "ALARM" and alarm not in live and now - when(at) <= STALE:
            key = key_of(alarm, at)
            incidents[key] = {"alarm": alarm, "opened": at, "state": "open", "drafted": []}
            live[alarm] = key

    for key, inc in sorted(incidents.items(), key=lambda kv: kv[1]["opened"]):
        alarm = inc["alarm"]
        changes = [t for t in transitions if t["alarm"] == alarm and t["at"] >= inc["opened"]]
        last = changes[-1] if changes else None
        if inc["state"] != "resolved" and last and last["to"] == "OK" and looked - when(last["at"]) >= SETTLE:
            inc.update(state="resolved", resolved=last["at"])
        if not inc.get("acked") and key in acked:
            inc["acked"] = acked[key]
            if inc["state"] == "open":
                inc["state"] = "ack"
                out.append(hermes_msg.compose("ok", f"Incident acknowledged: {alarm}", f"at {acked[key][11:]}Z",
                                              details=[f"Your tap on its record. {key}"]).plain())
        for step in ("open", "resolved"):
            if step in inc["drafted"] or (step == "resolved" and inc["state"] != "resolved"):
                continue
            if step == "resolved":
                changes = [c for c in changes if c["at"] <= inc["resolved"]]
                text = resolved_note(inc, changes, links)
            else:
                text = open_note(inc, links)
            try:
                send_note(f"{slug(alarm, inc['opened'])}-{step}", text)
            except OSError as e:
                failed[key] = failed.get(key, 0) + 1
                if failed[key] == 1:
                    out.append(hermes_msg.compose(
                        "warn", f"Incident record not written: {alarm}", f"the {step} record, inbox",
                        "Nothing yet. It is tried again every 5 minutes.", why=hermes_note.failure_kind(e),
                        details=[key]).plain())
                break
            failed.pop(key, None)
            inc["drafted"].append(step)
            if step == "open":
                out.append(hermes_msg.compose(
                    "act", f"Incident opened: {alarm}", f"ALARM at {inc['opened']}Z",
                    "Tap Approve on its record in the vault bot. That acknowledges the incident.",
                    details=[key]).plain())
            else:
                out.append(hermes_msg.compose(
                    "ok", f"Incident resolved: {alarm}",
                    f"OK since {inc['resolved'][11:]}Z, after {minutes(inc['opened'], inc['resolved'])} min",
                    "Review its postmortem draft in the vault bot, or ask chief for the postmortem with AWS findings.",
                    details=[key]).plain())

    state["incidents"] = {k: v for k, v in incidents.items()
                          if v["state"] != "resolved" or now - when(v["resolved"]) <= KEEP}
    state["seen"] = sorted((list(k) for k in seen if now - when(k[1]) <= KEEP), key=lambda k: k[1])
    state["checked"] = now.isoformat(timespec="seconds")
    return out


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:  # keep the broken file for a look, and start again from a new baseline
        os.replace(path, path + ".bad")
        return {}


def main():
    env = os.environ
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    transitions = read_transitions(home)
    if transitions is None:
        return 0  # alarm-watch has not written yet; its own job reports when it cannot run
    bot = env.get("NOTES_BOT", "chief")  # chief's inbox folder, which the gate names as the note's bot
    inbox = env.get("NOTES_INBOX", f"/srv/hermes-notes/inbox/{bot}")
    if not os.path.isdir(inbox):
        print(hermes_msg.compose("warn", "Incident records are off", "the notes inbox is missing",
                                 "Check the notes gate on the server", why=f"{inbox} does not exist").plain())
        return 0
    reports = os.path.join(home, "reports")
    links = read_json(os.path.join(reports, "alarm-links.json"), "links") or {}
    path = os.path.join(reports, "incidents.json")
    state = load(path)
    watched = read_watched(home)
    lines = tick(state, transitions, links, acks(env.get("VAULT", VAULT), bot), dt.datetime.now(dt.timezone.utc),
                 lambda name, text: deliver(inbox, name, text), watched)
    write_json(path, state)
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
