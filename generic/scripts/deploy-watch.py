#!/usr/bin/env python3
"""Watches the ECS services for new task definition revisions and judges each deploy.

Runs as a Hermes --no-agent cron script every 15 minutes, so no model is involved. A changed
revision is a deploy, timed by its PRIMARY deployment's start (the tick's time when the tool gives
none), not by the tick that noticed it, which can be 15 minutes later. Thirty minutes later the script compares the
30 minutes before with the 30 minutes after: alarms that went to ALARM and error lines in the
service's log. It prints one line per deploy it has judged and nothing otherwise (a silent tick).
State is in $HERMES_HOME/reports/deploys.json; the morning and weekly reports read it. Standard library only.
Reads AWS_TOOLS_TOKEN from the environment or the profile's .env.
"""
import datetime as dt
import json
import math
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

WINDOW = dt.timedelta(minutes=30)
GIVE_UP = dt.timedelta(hours=2)
MAX_PER_TICK = 5
MAX_ALARM_LOOKUPS = 10
KEEP_FINISHED = 200
ECS_DOWN_TICKS = 8  # 2 hours of failed ecs_services calls
LOG_LIMIT = 200  # recent_logs maximum
# CloudWatch regex filter pattern, sent as typed: \x22 is a double quote and \x1b the escape character
# in front of coloured output, both written as the filter's own escapes, because raw quotes are not
# allowed in a regex pattern.
ERROR_PATTERN = r'%\x22level\x22:\x22error\x22|\x22level\x22:\x22fatal\x22|\sERROR\x1b%'
SERVICE_LINE = re.compile(r"^(\S+): \w+, running \d+/\d+, pending \d+, taskdef ([^\s,]+)"
                          r"(?:, deployed (\d{4}-\d\d-\d\d \d\d:\d\d)Z)?$")
CUT_MARK = "\n[cut at "
ALARM_LINE = re.compile(r"^(.+?) \| (\w+) \| since (\d{4}-\d\d-\d\d \d\d:\d\d)Z \|")
HISTORY_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d)Z (.*)")
LOG_LINE = re.compile(r"^(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)Z ")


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


def memoized(call):
    """One tick asks list_alarms and log_groups once, however many deploys it judges."""
    seen = {}

    def cached(name, args=None):
        key = (name, json.dumps(args or {}, sort_keys=True))
        if key not in seen:
            seen[key] = call(name, args)
        return seen[key]
    return cached


def when(text):
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)


def log_group_for(service, groups):
    """log_groups prints short names ('api') and ECS services carry the prefix ('myapp-dev-api')."""
    found = [g for g in groups if service == g or service.endswith("-" + g)]
    return max(found, key=len) if found else None


def evaluate(call, deploy, now):
    """The comparison for one deploy: counts before and after, the verdict, and what was not compared."""
    detected = dt.datetime.fromisoformat(deploy["detected"])
    mid = detected.replace(second=0, microsecond=0)  # alarm history times are whole minutes
    start, end = mid - WINDOW, mid + WINDOW
    notes, regressed = [], []
    before = after = 0
    # Alarms: every one in ALARM now or changed state since the window began, with its history.
    hours = max(1, math.ceil((now - start).total_seconds() / 3600))
    rows = [ALARM_LINE.match(l) for l in call("list_alarms").splitlines()]
    names = [m[1] for m in rows if m and (m[2] == "ALARM" or when(m[3]) >= start)]
    if len(names) > MAX_ALARM_LOOKUPS:
        notes.append(f"alarm history read for {MAX_ALARM_LOOKUPS} of {len(names)} alarms")
    for name in names[:MAX_ALARM_LOOKUPS]:
        history = call("alarm_history", {"alarm_name": name, "hours": hours}).splitlines()
        if "older ones exist" in history[0]:
            notes.append(f"alarm {name} not compared: history cut")
            continue
        times = [when(m[1]) for m in map(HISTORY_LINE.match, history[1:]) if m and re.search(r"\bto ALARM\b", m[2])]
        b = sum(start <= t < mid for t in times)
        a = sum(mid <= t <= end for t in times)
        before, after = before + b, after + a
        if a and not b:
            regressed.append(name)
    # Error lines in the service's own log group, when it has one.
    errors_before = errors_after = None
    group = log_group_for(deploy["service"], [l.split(" ")[0] for l in call("log_groups").splitlines()[1:]])
    if group is None:
        notes.append("error lines not compared: no log group")
    else:
        minutes = min(1440, math.ceil((now - start).total_seconds() / 60) + 1)
        out = call("recent_logs", {"service": group, "minutes": minutes,
                                   "pattern": ERROR_PATTERN, "limit": LOG_LIMIT})
        stamps = []
        for line in out.splitlines():
            m = LOG_LINE.match(line)
            if m:  # lines carry month and day but no year: the latest such time not after now
                try:  # 02-29 may not exist this year or the year before
                    t = now.replace(month=int(m[1]), day=int(m[2]), hour=int(m[3]), minute=int(m[4]),
                                    second=int(m[5]), microsecond=0)
                    stamps.append(t.replace(year=t.year - 1) if t > now else t)
                except ValueError:
                    continue
        if out.startswith("[") or len(stamps) >= LOG_LIMIT:  # the oldest lines, the before window, were cut
            notes.append("error lines not compared: log search cut")
        else:
            errors_before = sum(start <= t < mid for t in stamps)
            errors_after = sum(mid <= t <= end for t in stamps)
    error_regress = errors_after is not None and errors_after > max(3, 2 * errors_before)
    return {"verdict": "regressed" if regressed or error_regress else "healthy",
            "alarms_before": before, "alarms_after": after,
            "errors_before": errors_before, "errors_after": errors_after,
            "new_alarms": regressed, "error_regress": error_regress, "notes": notes}


def detail(r):
    errors = "n/a" if r["errors_before"] is None else f"{r['errors_before']}/{r['errors_after']}"
    text = f"alarms to ALARM before/after {r['alarms_before']}/{r['alarms_after']}, error lines {errors}"
    if r.get("new_alarms"):
        text += f"; went to ALARM: {', '.join(r['new_alarms'])}"
    return text + "".join(f"; {n}" for n in r["notes"])


def label(d):
    return f"{d['service']} {d['old']}→{d['new']}"


def deployed_at(d):
    return f"deployed {d['detected'][11:16]}Z"


def notice(kind, what, where, todo=None, why=None, details=()):
    return hermes_msg.compose(kind, what, where, todo, why=why, details=details).plain()


def verdict_message(deploy, result):
    """One Telegram message for a judged deploy (docs/design/message-format.md)."""
    where = f"{label(deploy)}, {deployed_at(deploy)}"
    if result["verdict"] == "healthy":
        return notice("ok", "Deploy HEALTHY", where, details=[detail(result)])
    why = []
    if result.get("new_alarms"):
        why.append(f"went to ALARM after it: {', '.join(result['new_alarms'])}")
    if result.get("error_regress"):
        why.append(f"error lines rose from {result['errors_before']} to {result['errors_after']}")
    return notice("warn", "Deploy REGRESSED", where, "Check this deploy and decide whether to roll back",
                  why="; ".join(why) or None, details=[detail(result)])


def deploy_time(started, now):
    """The deployment's start when the tool gives one within GIVE_UP, else the tick's own time. An older
    start (found after a long outage) would put the before window out of the log search's reach."""
    if started:
        t = when(started)
        if now - GIVE_UP <= t <= now:
            return t.isoformat(timespec="seconds")
    return now.isoformat(timespec="seconds")


def tick(call, state, now):
    """One run: sees new revisions, judges the deploys that are 30 minutes old. Returns the lines to print."""
    lines, call = [], memoized(call)
    try:
        out = call("ecs_services")
        rows = out.split(CUT_MARK)[0].splitlines()
        if CUT_MARK in out and rows:  # the line before the cut may be partial, e.g. "taskdef api:4"
            rows = rows[:-1]
        found = [m for m in map(SERVICE_LINE.match, rows) if m]
        current = {m[1]: m[2] for m in found}
        started = {m[1]: m[3] for m in found if m[3]}
        state["ecs_fails"] = 0
    except Exception as e:  # judging pending deploys does not need it
        current = None
        state["ecs_fails"] = state.get("ecs_fails", 0) + 1
        if state["ecs_fails"] == ECS_DOWN_TICKS:
            lines.append(notice("warn", "Deploy watch NO DATA", "ecs_services failed for 2 hours",
                                "Check the AWS tool server", details=[f"{type(e).__name__}: {str(e)[:100]}"]))
    if current is not None:
        baseline = state.setdefault("baseline", None)
        if baseline is not None:  # the first run only records what is running
            for service, new in current.items():
                if service in baseline and baseline[service] != new:
                    state["pending"].append({"service": service, "old": baseline[service], "new": new,
                                             "detected": deploy_time(started.get(service), now)})
        state["baseline"] = {**(baseline or {}), **current}
    finished = state.setdefault("finished", [])
    due = [d for d in state["pending"] if now >= dt.datetime.fromisoformat(d["detected"]) + WINDOW]
    for deploy in due[:MAX_PER_TICK]:
        try:
            result = evaluate(call, deploy, now)
            lines.append(verdict_message(deploy, result))
        except Exception as e:  # keep it pending; the next tick tries again
            if now < dt.datetime.fromisoformat(deploy["detected"]) + GIVE_UP:
                continue
            reason = f"tool failed: {type(e).__name__}: {str(e)[:100]}"
            result = {"verdict": "unknown", "alarms_before": 0, "alarms_after": 0, "errors_before": None,
                      "errors_after": None, "notes": [reason]}
            lines.append(notice("warn", "Deploy UNKNOWN", f"{label(deploy)}, {deployed_at(deploy)}",
                                "Check this deploy by hand", why="the tools failed for 2 hours", details=[reason]))
        finished.append({**{k: deploy[k] for k in ("service", "old", "new", "detected")},
                         "evaluated": now.isoformat(timespec="seconds"), "verdict": result["verdict"],
                         "detail": detail(result)})
        state["pending"].remove(deploy)
    state["finished"] = finished[-KEEP_FINISHED:]
    state["checked"] = now.isoformat(timespec="seconds")
    return lines


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        state.setdefault("pending", [])
        return state, ""
    except FileNotFoundError:
        return {"baseline": None, "pending": [], "finished": []}, ""
    except ValueError:  # keep the broken file for a look, and start again from a new baseline
        os.replace(path, path + ".bad")
        return {"baseline": None, "pending": [], "finished": []}, \
            notice("info", "Deploy watch reset", "deploys.json was unreadable", why="set aside as deploys.json.bad; baselining again")


def main():
    env = os.environ
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    token = token_from(env, home)
    if not token:
        print(notice("warn", "Deploy watch cannot run", "AWS_TOOLS_TOKEN not found",
                     "Place the token in the profile's .env", why="the AWS tools could not be called"))
        return 0
    url = env.get("AWS_TOOLS_URL", f"http://127.0.0.1:{env.get('AWS_TOOLS_PORT', '47321')}/mcp")
    path = os.path.join(home, "reports", "deploys.json")
    state, problem = load(path)
    lines = ([problem] if problem else []) + tick(mcp_caller(url, token), state, dt.datetime.now(dt.timezone.utc))
    write_json(path, state)
    if lines:
        print("\n\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
