#!/usr/bin/env python3
"""Collects the facts for infra's digest from the read-only AWS tools and the host disk.

Runs as a Hermes cron pre-run script: its stdout goes into the model's prompt, so every
number here is computed by code and the model only words it. Standard library only.
Reads AWS_TOOLS_TOKEN from the environment or the profile's .env ($HERMES_HOME/.env).
"""
import json
import os
import re
import shutil
import sys
import urllib.request

DISK_WARN_PERCENT = 80
MAX_HISTORY_LOOKUPS = 5
ALARM_COUNT = re.compile(r"\b(\d+) ALARM\b")
CLUSTER_HEAD = re.compile(r"^\S+: \d+ services, ")
BUDGET_LINE = re.compile(r"^(\S+): \$([\d.]+) of \$([\d.]+) this month, forecast \$([\d.]+)")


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


def collect(call, disk_usage):
    sections = []

    def section(title, fn):
        try:
            sections.append(f"## {title}\n{fn()}")
        except Exception as e:  # one failed tool must not hide the rest
            sections.append(f"## {title}\nNO DATA: the {title.lower()} tool failed ({type(e).__name__}: {str(e)[:200]})")

    def alarms():
        out = call("list_alarms")
        firing = call("list_alarms", {"state": "ALARM"})
        lines = [out.splitlines()[0]]
        if firing.startswith("No alarms"):
            lines.append("Alarms in ALARM now: 0")
            return "\n".join(lines)
        count = ALARM_COUNT.search(firing.splitlines()[0])  # the tool's total, not a line count
        lines.append(f"Alarms in ALARM now: {count[1] if count else 'NO DATA (unreadable total)'}")
        names = [l.split(" | ")[0] for l in firing.splitlines()[1:] if " | ALARM | " in l]
        for name in names[:MAX_HISTORY_LOOKUPS]:
            try:
                history = call("alarm_history", {"alarm_name": name, "hours": 48}).splitlines()[0]
            except Exception as e:
                history = f"NO DATA: history failed ({type(e).__name__})"
            lines.append(f"- {name}: {history}")
        if len(names) > MAX_HISTORY_LOOKUPS:
            lines.append(f"- history shown for the first {MAX_HISTORY_LOOKUPS} only")
        return "\n".join(lines)

    def ecs():
        heads = [l for l in call("ecs_services").splitlines() if CLUSTER_HEAD.match(l)]
        return "\n".join(heads) or "No ECS services found."

    def disk():
        u = disk_usage("/")
        used = round(100 * u.used / (u.used + u.free))  # as df shows it: reserved blocks are not free
        flag = f" (over {DISK_WARN_PERCENT}%: WARN)" if used > DISK_WARN_PERCENT else ""
        return f"Server disk /: {used}% used, {u.free / 2**30:.1f} GiB free{flag}"

    def budgets():
        lines = []
        for line in call("budget").splitlines():
            lines.append(line)
            m = BUDGET_LINE.match(line)
            if m and float(m[3]) > 0:
                spent, forecast = (round(100 * float(v) / float(m[3])) for v in (m[2], m[4]))
                state = "OVER" if forecast > 100 else "within"
                lines.append(f"  {m[1]}: spent {spent}% of budget, forecast {forecast}% of budget: {state}")
        return "\n".join(lines)

    section("Alarms", alarms)
    section("ECS", ecs)
    section("Budgets", budgets)
    section("Disk", disk)
    return ("FACTS FOR THE DIGEST. Every number below was computed by a script: quote it, do not "
            "recount or estimate. A NO DATA line means unknown, not healthy.\n\n" + "\n\n".join(sections))


def main():
    env = os.environ
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    token = token_from(env, home)
    if not token:
        print("NO DATA: AWS_TOOLS_TOKEN not found; the AWS tools could not be called.")
        return 0
    url = env.get("AWS_TOOLS_URL", f"http://127.0.0.1:{env.get('AWS_TOOLS_PORT', '47321')}/mcp")
    print(collect(mcp_caller(url, token), shutil.disk_usage))
    return 0


if __name__ == "__main__":
    sys.exit(main())
