#!/usr/bin/env python3
"""Records when the AWS alarms go to ALARM and back to OK, for the alarm link and incident record.

Runs as a Hermes --no-agent cron script of the default profile every 5 minutes, so no model is involved. Each tick
reads list_alarms; for an alarm whose state changed since the last tick it reads alarm_history and
records every change to ALARM or OK after the one it knew, as {"alarm", "at", "to"}. "looked" is
the last tick that read every changed alarm's history, so a reader knows how far the record is whole. A record with no
"to" was written before OK was recorded and means ALARM. The first run only records what it sees. It
prints nothing, except one line when list_alarms has failed for an hour. State is in
$HERMES_HOME/reports/alarms.json; alarm-link.py and incident-record.py read it. Standard library only.
Reads AWS_TOOLS_TOKEN from the environment or the profile's .env.
"""
import datetime as dt
import json
import math
import os
import re
import tempfile
import sys
import urllib.request

_here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _here)
if not os.path.exists(os.path.join(_here, "hermes_msg.py")):
    sys.path.append(os.path.join(os.path.dirname(_here), "lib"))
import hermes_msg  # noqa: E402

KEEP = dt.timedelta(days=14)
MAX_LOOKUPS = 10
DOWN_TICKS = 12  # an hour of failed list_alarms calls
BEHIND = dt.timedelta(hours=1)  # "looked" this far behind means some alarm's history keeps failing
CUT_MARK = "\n[cut at "
ALARM_LINE = re.compile(r"^(.+?) \| (\w+) \| since (\d{4}-\d\d-\d\d \d\d:\d\d)Z \|")
HISTORY_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d)Z (.*)")
TO_STATE = re.compile(r"\bto (ALARM|OK)\b")


def token_from(env, home):
    if env.get("AWS_TOOLS_TOKEN"):
        return env["AWS_TOOLS_TOKEN"]
    try:
        with open(os.path.join(home, ".env"), encoding="utf-8") as f:
            for line in f:
                if line.startswith("AWS_TOOLS_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib would send the token on to wherever a redirect points; a 3xx is an error.


NO_REDIRECT = urllib.request.build_opener(_NoRedirect)


def mcp_caller(url, token, timeout=60):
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


def tick(call, state, now):
    """One run: records new changes to ALARM or OK. Returns the lines to print (normally none)."""
    try:
        out = call("list_alarms")
        state["fails"] = 0
    except Exception as e:
        state["fails"] = state.get("fails", 0) + 1
        if state["fails"] == DOWN_TICKS:
            return [hermes_msg.compose("warn", "Alarm watch NO DATA", "list_alarms failed for an hour",
                                       "Check the AWS tool server",
                                       details=[f"{type(e).__name__}: {str(e)[:100]}"]).plain()]
        return []
    rows = out.split(CUT_MARK)[0].splitlines()
    if CUT_MARK in out and rows:  # the line before the cut may be partial
        rows = rows[:-1]
    current = {m[1]: (m[2], m[3]) for m in map(ALARM_LINE.match, rows) if m}
    known = state.get("since")
    transitions = state.setdefault("transitions", [])
    whole = True
    if known is not None:
        changed = [name for name, (_, since) in current.items() if known.get(name) != since]
        whole = len(changed) <= MAX_LOOKUPS
        checked = dt.datetime.fromisoformat(state["checked"])
        seen = {(t["alarm"], t["at"], t.get("to", "ALARM")) for t in transitions}
        for name in changed[:MAX_LOOKUPS]:  # the rest stay changed and are read on the next tick
            after = when(known[name]) if name in known else checked.replace(second=0, microsecond=0)
            hours = max(1, min(24, math.ceil((now - after).total_seconds() / 3600) + 1))
            try:
                history = call("alarm_history", {"alarm_name": name, "hours": hours}).splitlines()
            except Exception:
                current.pop(name)  # keep the old since, so the next tick reads it again
                whole = False
                continue
            for m in map(HISTORY_LINE.match, reversed(history[1:])):  # newest first; same-minute order matters
                to = m and TO_STATE.search(m[2])
                if to and when(m[1]) > after and (name, m[1], to[1]) not in seen:
                    transitions.append({"alarm": name, "at": m[1], "to": to[1]})
                    seen.add((name, m[1], to[1]))
        for name in changed[MAX_LOOKUPS:]:
            current.pop(name, None)
    state["since"] = {**(known or {}), **{name: since for name, (_, since) in current.items()}}
    state["transitions"] = sorted((t for t in transitions if when(t["at"]) >= now - KEEP), key=lambda t: t["at"])
    state["checked"] = now.isoformat(timespec="seconds")
    if whole:
        state["looked"] = state["checked"]
        state.pop("behind_said", None)
    elif now - dt.datetime.fromisoformat(state.get("looked", state["checked"])) >= BEHIND \
            and not state.get("behind_said"):
        state["behind_said"] = True
        return [hermes_msg.compose(
            "warn", "Alarm watch is behind", "some alarm histories unread for an hour",
            "Check the AWS tool server",
            why="incidents cannot resolve until they are read",
            details=["alarm_history failing, or more than 10 alarms changing at once"]).plain()]
    return []


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"since": None, "transitions": []}
    except ValueError:  # keep the broken file for a look, and start again
        os.replace(path, path + ".bad")
        return {"since": None, "transitions": []}


def main():
    env = os.environ
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    token = token_from(env, home)
    if not token:
        print(hermes_msg.compose("warn", "Alarm watch cannot run", "AWS_TOOLS_TOKEN not found",
                                 "Place the token in the profile's .env",
                                 why="the AWS tools could not be called").plain())
        return 0
    url = env.get("AWS_TOOLS_URL", f"http://127.0.0.1:{env.get('AWS_TOOLS_PORT', '47321')}/mcp")
    path = os.path.join(home, "reports", "alarms.json")
    state = load(path)
    lines = tick(mcp_caller(url, token), state, dt.datetime.now(dt.timezone.utc))
    write_json(path, state)
    if lines:
        print("\n\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
