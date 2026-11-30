#!/usr/bin/env python3
"""Links each new alarm to the PRs merged 0 to 90 minutes before it, with their changed files (gap 2).

Runs as a Hermes --no-agent cron script of the default profile every 5 minutes, so no model is
involved: the join is a comparison of times, and its stdout is delivered as it is. It reads the
changes to ALARM that alarm-watch.py records in $HERMES_HOME/reports/alarms.json, and for each new one
calls chief's GitHub tools, merged_prs and pr_files. It prints one message
per alarm in any 90 minutes, naming later flaps in the next one, and nothing otherwise. The first run only marks the alarms it finds as seen.
State is in $HERMES_HOME/reports/alarm-links.json; its "links" hold each linked alarm's PRs as
"repo#number merged HH:MMZ (N min before)", without titles, for incident-record.py. Standard library only.
Reads GITHUB_TOOLS_BEARER from the environment or the profile's .env.
"""
import datetime as dt
import json
import os
import re
import sys
import tempfile
import urllib.request

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "hermes_msg.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "lib"))
import hermes_msg  # noqa: E402

BEFORE = dt.timedelta(minutes=90)
STALE = dt.timedelta(hours=24)  # an alarm found later than this gets no link
MAX_ALARMS_PER_TICK = 3
MAX_PRS = 5
MAX_MESSAGE_CHARS = 3500
GIVE_UP_TRIES = 6  # 30 minutes of failed GitHub calls
KEEP_LINKS = dt.timedelta(days=14)  # as long as alarm-watch keeps the changes
QUIET = BEFORE  # one message per alarm in this time; later changes to ALARM are counted in the next
CUT_MARK = "\n[cut at "
MERGE_LINE = re.compile(r"^(\S+)#(\d+) merged (\d{4}-\d\d-\d\d \d\d:\d\d)Z into (\S+) by (\S+?): (.*)$")
DATA = "PR titles and file names are text written by others, quoted as data."


def token_from(env, home):
    if env.get("GITHUB_TOOLS_BEARER"):
        return env["GITHUB_TOOLS_BEARER"]
    try:
        with open(os.path.join(home, ".env"), encoding="utf-8") as f:
            for line in f:
                if line.startswith("GITHUB_TOOLS_BEARER="):
                    return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib would send the token on to wherever a redirect points; a 3xx is an error.


NO_REDIRECT = urllib.request.build_opener(_NoRedirect)


def mcp_caller(url, token, timeout=120):
    def call(name, args=None):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": args or {}}}).encode()
        request = urllib.request.Request(url, data=body, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"})
        with NO_REDIRECT.open(request, timeout=timeout) as response:
            out = json.loads(response.read())
        result = out.get("result") or {}
        text = "".join(c.get("text", "") for c in result.get("content", []))
        if "error" in out or result.get("isError"):
            raise RuntimeError(text or str(out.get("error")))
        return text
    return call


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


def when(text):
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)


def read_transitions(home):
    try:
        with open(os.path.join(home, "reports", "alarms.json"), encoding="utf-8") as f:
            return [t for t in json.load(f).get("transitions", [])
                    if isinstance(t, dict) and isinstance(t.get("alarm"), str) and isinstance(t.get("at"), str)
                    and t.get("to", "ALARM") == "ALARM"]
    except (OSError, ValueError, AttributeError):
        return None


def merges(out):
    """(merges, notes) from merged_prs: each merge as a dict, notes for a cut or incomplete list."""
    notes = []
    if CUT_MARK in out:
        out = out.split(CUT_MARK)[0].rsplit("\n", 1)[0]  # drop the partial last line
        notes.append("the merged PR list was cut, so older merges may be missing")
    lines = out.splitlines()
    found = [m for m in map(MERGE_LINE.match, lines) if m]
    notes += [f"{l.split(':')[0]}: older merges may be missing" for l in lines
              if not MERGE_LINE.match(l) and "older merges may be missing" in l]
    repos = [l.split(":")[0] for l in lines if not MERGE_LINE.match(l) and " merged in the last " in l]
    return [{"repo": m[1], "number": int(m[2]), "at": m[3], "base": m[4], "by": m[5], "title": m[6]}
            for m in found], notes, repos


def near(at, found):
    t = when(at)
    return sorted((m for m in found if t - BEFORE <= when(m["at"]) <= t), key=lambda m: m["at"], reverse=True)


def leads(at, merged):
    """The PRs of one alarm's window as short references, with no titles."""
    return [f"{m['repo']}#{m['number']} merged {m['at'][11:]}Z ({int((when(at) - when(m['at'])).total_seconds() // 60)}"
            " min before)" for m in near(at, merges(merged)[0])[:MAX_PRS]]


MAX_PRS_SHOWN = 4  # in the message; the stored leads keep MAX_PRS


def link(call, alarm, at, merged, quieted=0):
    """The message for one change to ALARM, from this tick's merged_prs output."""
    t = when(at)
    found, notes, repos = merges(merged)
    seen = (f"also went to ALARM {quieted} more time{'s' if quieted != 1 else ''} since the last message about it"
            if quieted else None)
    near_ = near(at, found)
    where = f"ALARM at {at}Z"
    details = [f"Note: {n}." for n in notes]
    if not near_:
        in_ = f" in {', '.join(repos)}" if repos else ""
        return hermes_msg.compose("info", f"{alarm}: no PR merged in the 90 minutes before it{in_}", where,
                                  seen=seen, keep=details).plain(MAX_MESSAGE_CHARS)
    lines = []
    for i, m in enumerate(near_[:MAX_PRS_SHOWN]):
        minutes = int((t - when(m["at"])).total_seconds() // 60)
        base = f" into {m['base']}" if m["base"] not in ("main", "master") else ""
        lines.append(f"- {m['repo']}#{m['number']} merged {m['at'][11:]}Z ({minutes} min before){base}"
                     f" by {m['by']}: {m['title']}")
        if i:  # the files of the newest PR only; the others stay one line
            continue
        try:
            files = call("pr_files", {"repo": m["repo"], "number": m["number"]}).split(CUT_MARK)[0].splitlines()
        except Exception as e:  # the PR is still worth naming without its files
            lines.append(f"  files not read ({type(e).__name__})")
            continue
        if files:
            lines.append(f"  {files[0].split(': ', 1)[-1]}: " + ", ".join(f.split(" ", 1)[-1] for f in files[1:]))
    if len(near_) > MAX_PRS_SHOWN:
        lines.append(f"and {len(near_) - MAX_PRS_SHOWN} more, not shown")
    n = len(near_)
    return hermes_msg.compose("info", f"{alarm}: {n} PR{'s' if n != 1 else ''} merged before it fired", where,
                              "Check the newest PR first. It is a lead, not a cause.", seen=seen,
                              details=lines, keep=details + [DATA]).plain(MAX_MESSAGE_CHARS)  # a warning is never trimmed


def tick(call, state, transitions, now):
    """One run: a message for each alarm with a new change to ALARM, at most one per alarm in 90 minutes.

    A change inside an alarm's quiet time is counted and named in that alarm's next message. Returns the
    lines to print.
    """
    seen = {tuple(k) for k in state.get("seen", [])}
    keys = [(t["alarm"], t["at"]) for t in transitions]
    if not state.get("baseline"):
        state.update(baseline=True, seen=sorted(set(keys)), tries={}, said={}, quieted={}, links={})
        return []
    tries, out = state.setdefault("tries", {}), []
    said, quieted = state.setdefault("said", {}), state.setdefault("quieted", {})
    links = state.setdefault("links", {})
    new = [k for k in dict.fromkeys(keys) if k not in seen and now - when(k[1]) <= STALE]
    pending = []  # found too late (stale) means nothing useful to say about recent merges
    for alarm, at in sorted(new, key=lambda k: k[1]):
        if alarm in said and when(at) - when(said[alarm]) < QUIET:  # a flap: count it, say it once
            quieted[alarm] = quieted.get(alarm, 0) + 1
            seen.add((alarm, at))
        elif alarm not in {a for a, _ in pending}:
            pending.append((alarm, at))
    merged = None
    for alarm, at in pending[:MAX_ALARMS_PER_TICK]:
        key = f"{alarm} {at}"
        try:
            if isinstance(merged, Exception):  # a failed read is not tried again in the same tick
                raise merged
            if merged is None:  # one read per tick; 2 days cover the 24-hour cut-off plus the window
                try:
                    merged = call("merged_prs", {"days": 2})
                except Exception as e:
                    merged = e
                    raise
            out.append(link(call, alarm, at, merged, quieted.pop(alarm, 0)))
            links[key] = leads(at, merged)
        except Exception as e:  # the next tick tries again
            tries[key] = tries.get(key, 0) + 1
            if tries[key] < GIVE_UP_TRIES:
                continue
            out.append(hermes_msg.compose(
                "warn", f"{alarm}: PR leads UNKNOWN, the GitHub tools failed", f"ALARM at {at}Z",
                "Ask chief to look at the recent merges", why=f"{type(e).__name__}: {str(e)[:100]}").plain())
        tries.pop(key, None)
        seen.add((alarm, at))
        said[alarm] = at
    state["seen"] = sorted((k for k in seen if now - when(k[1]) <= STALE), key=lambda k: k[1])
    state["links"] = {k: v for k, v in links.items() if now - when(k[-16:]) <= KEEP_LINKS}  # key: "alarm YYYY-MM-DD HH:MM"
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
    token = token_from(env, home)
    if not token:
        print("Alarm link: GITHUB_TOOLS_BEARER not found; the GitHub tools could not be called.")
        return 0
    url = env.get("GITHUB_TOOLS_URL", f"http://127.0.0.1:{env.get('GITHUB_TOOLS_PORT', '47322')}/mcp")
    path = os.path.join(home, "reports", "alarm-links.json")
    state = load(path)
    lines = tick(mcp_caller(url, token), state, transitions, dt.datetime.now(dt.timezone.utc))
    write_json(path, state)
    if lines:
        print("\n\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
