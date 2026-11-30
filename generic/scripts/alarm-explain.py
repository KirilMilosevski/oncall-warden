#!/usr/bin/env python3
"""Facts for chief's plain-words explanation of an alarm (stage 4c.2). A Hermes cron pre-run script of the default profile.

The alarm relay posts its notice the second the alarm fires, with no model, so paging never waits on one. This job is the
second message: within one tick it reads what is already on the server and prints it as facts for the model to word.
- the alarm and when it went to ALARM, and whether it has gone back to OK since (reports/alarms.json),
- the owner's runbook for it (vault reviewed/runbook-<alarm>.md): what it means, the checks, the fix options,
- the PRs merged shortly before it (reports/alarm-links.json, written by alarm-link.py; no titles, only references),
- earlier incidents of the same alarm in the vault, with their notes' paths and what they concluded.
It reads files only: no network, no token. A tick with no new alarm prints {"wakeAgent": false} so the model is not woken.
The first run only marks the alarms it finds as seen; --dry-run prints what the next run would say and changes nothing. State is in $HERMES_HOME/reports/alarm-explain.json.
Standard library only.
"""
import datetime as dt
import json
import os
import re
import sys
import tempfile

VAULT = "/srv/hermes-notes/vault"
SILENT = '{"wakeAgent": false}'
STALE = dt.timedelta(hours=3)  # an explanation of an alarm older than this is no longer news
HOLD = dt.timedelta(minutes=10)  # how long to wait for alarm-link.py's PR leads before saying they are not known
QUIET = dt.timedelta(minutes=90)  # one explanation per alarm in this time, as alarm-link.py sends one message
KEEP = dt.timedelta(days=14)
MAX_ALARMS = 3
MAX_SEEN_BEFORE = 3
MAX_RUNBOOK_CHARS = 1400
MAX_READ = 12000
LINE = 220
RUNBOOK_SKIP = ("Source:", "Type:", "Alarm:")
FIELD = re.compile(r"^(Alarm|Type|Incident|Incident date|Summary|Root cause): *(.*)$", re.M)


def when(text):
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)


def clip(text, n=LINE):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def runbook_name(alarm):
    """The note name the alarm relay prints in its notice (aws_tools.alarm_text), so both name the same file."""
    return f"runbook-{re.sub('[^a-z0-9_-]', '-', alarm.lower())}.md"


def write_json(path, data):
    """Directory 700, file 600, and the file appears whole or not at all."""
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


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else default
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(MAX_READ)
    except (OSError, UnicodeDecodeError):
        return None


def transitions_of(home):
    doc = read_json(os.path.join(home, "reports", "alarms.json"), None)
    if doc is None or not isinstance(doc.get("transitions"), list):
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


def body_of(text):
    """A reviewed note is the gate's header, a line of three dashes, then the note."""
    head, sep, body = text.partition("\n---\n")
    return body if sep else text


def runbook_lines(vault, alarm):
    text = read_text(os.path.join(vault, "reviewed", runbook_name(alarm)))
    if text is None:
        return None
    lines = [l.rstrip() for l in body_of(text).splitlines() if l.strip() and not l.startswith(RUNBOOK_SKIP)]
    out, used = [], 0
    for line in lines:
        used += len(line) + 1
        if used > MAX_RUNBOOK_CHARS:
            out.append("[runbook cut]")
            break
        out.append(line)
    return out


def seen_before(vault, alarm, key):
    """Earlier incidents of this alarm as (date, path, summary, root cause), newest first, one per incident."""
    try:
        entries = sorted(os.scandir(os.path.join(vault, "reviewed")), key=lambda e: e.name)
    except OSError:
        return []
    found = {}
    for entry in entries:
        if not entry.name.endswith(".md") or not entry.is_file(follow_symlinks=False):
            continue
        text = read_text(entry.path)
        if text is None:
            continue
        fields = {}
        for name, value in FIELD.findall(body_of(text)):
            fields.setdefault(name, value.strip())
        if fields.get("Alarm") != alarm or fields.get("Type") not in ("Incident", "Postmortem"):
            continue
        incident = fields.get("Incident")
        if not incident or incident == key:
            continue
        # the postmortem of an incident says more than its opening note, so it replaces it
        if incident not in found or fields["Type"] == "Postmortem":
            found[incident] = (fields.get("Incident date", ""), f"reviewed/{entry.name}",
                               fields.get("Summary", ""), fields.get("Root cause", ""))
    return sorted(found.values(), reverse=True)[:MAX_SEEN_BEFORE]


def facts_for(alarm, at, transitions, links, vault, now, quieted=0):
    """The facts block for one alarm, or None while its PR leads are still being looked up."""
    key = f"{alarm} {at}Z"
    link_key = f"{alarm} {at}"
    age = int((now - when(at)).total_seconds() // 60)
    mine = [t for t in transitions if t["alarm"] == alarm]  # oldest first, so two changes in one minute keep their order
    here = next((i for i, t in enumerate(mine) if t["at"] == at and t["to"] == "ALARM"), len(mine))
    later = mine[here + 1:]
    state = f"back to OK at {later[0]['at'][11:]}Z" if later and later[0]["to"] == "OK" else "still in ALARM as far as the watch has seen"
    lines = ["FACTS (alarm explanation)", f"Alarm: {alarm}", f"Went to ALARM: {at}Z, {age} min ago; {state}."]
    if quieted:
        lines.append(f"It also went to ALARM {quieted} more time{'s' if quieted != 1 else ''} since the last explanation of it.")
    runbook = runbook_lines(vault, alarm)
    if runbook is None:
        lines.append(f"Runbook: none in the vault (reviewed/{runbook_name(alarm)} does not exist).")
    else:
        lines.append(f"Runbook: vault note reviewed/{runbook_name(alarm)}")
        lines += [f"  {l}" for l in runbook]
    found = links.get(link_key) if isinstance(links, dict) else None
    if found is None:
        if links is None:  # alarm-link has never run (no GitHub tools), so there is nothing to wait for
            lines.append("PR leads: not available (the GitHub link is not set up).")
        elif now - when(at) < HOLD:
            return None
        else:
            lines.append("PR leads: not known (the GitHub link did not report for this alarm).")
    elif not found:
        lines.append("PR leads: no PR merged in the 90 minutes before it.")
    else:
        lines.append("PR leads, merges before the alarm (a lead, not a cause):")
        lines += [f"- {clip(l)}" for l in found[:5] if isinstance(l, str)]
    earlier = seen_before(vault, alarm, key)
    if not earlier:
        lines.append("Seen before: no earlier incident of this alarm in the vault.")
    else:
        lines.append("Seen before (vault notes of earlier incidents of this alarm):")
        for date, path, summary, cause in earlier:
            lines.append(f"- {path} ({date or 'date not given'}): {clip(summary) or 'no summary'};"
                         f" root cause: {clip(cause, 120) or 'not given'}")
    return "\n".join(lines)


def tick(state, transitions, links, vault, now):
    """One run: the facts for each new change to ALARM. Returns the text to print, empty when there is nothing new."""
    keys = [(t["alarm"], t["at"]) for t in transitions if t["to"] == "ALARM"]
    if not state.get("baseline"):
        state.update(baseline=True, seen=sorted(set(keys)), said={}, quieted={})
        return ""
    said, quieted = state.setdefault("said", {}), state.setdefault("quieted", {})
    seen = {tuple(k) for k in state.get("seen", [])}
    new = sorted((k for k in dict.fromkeys(keys) if k not in seen), key=lambda k: k[1])
    blocks, skipped = [], []
    for alarm, at in new:
        if now - when(at) > STALE:
            seen.add((alarm, at))  # too old to be news
            continue
        if alarm in said and when(at) - when(said[alarm]) < QUIET:  # a flap: count it, say it once
            quieted[alarm] = quieted.get(alarm, 0) + 1
            seen.add((alarm, at))
            continue
        if len(blocks) >= MAX_ALARMS:
            skipped.append(alarm)
            seen.add((alarm, at))
            continue
        block = facts_for(alarm, at, transitions, links, vault, now, quieted.get(alarm, 0))
        if block is None:
            continue  # tried again next tick
        blocks.append(block)
        quieted.pop(alarm, None)
        said[alarm] = at
        seen.add((alarm, at))
    state["seen"] = sorted(k for k in seen if now - when(k[1]) <= KEEP)
    state["said"] = {a: t for a, t in said.items() if now - when(t) <= KEEP}
    if skipped:
        blocks.append(f"{len(skipped)} more alarm(s) also went to ALARM and are not explained here: {', '.join(sorted(set(skipped)))}."
                      " Ask chief to investigate them.")
    return "\n\n".join(blocks)


def main(env=os.environ, now=None, dry_run=False):
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    vault = env.get("VAULT", VAULT)
    now = now or dt.datetime.now(dt.timezone.utc)
    transitions = transitions_of(home)
    if transitions is None:
        return ""  # alarm-watch has not written yet; its own job says when it cannot run
    path = os.path.join(home, "reports", "alarm-explain.json")
    state = read_json(path, {})
    links_doc = read_json(os.path.join(home, "reports", "alarm-links.json"), None)
    links = links_doc.get("links", {}) if links_doc is not None else None
    text = tick(state, transitions, links, vault, now)
    if not dry_run:  # a dry run shows what the next real run would say and uses up nothing
        write_json(path, state)
    return text


if __name__ == "__main__":
    print(main(dry_run="--dry-run" in sys.argv[1:]) or SILENT)
