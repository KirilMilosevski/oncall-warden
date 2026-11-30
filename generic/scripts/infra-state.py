#!/usr/bin/env python3
"""Writes the daily snapshot of the AWS state: alarms and budgets, as JSON.

Runs as a Hermes --no-agent cron script, so no model is involved. It prints nothing when the
snapshot is saved cleanly (a silent tick) and one short line when a tool or the write failed, which
the job delivers to the owner. The morning and weekly facts read these files.
Standard library only. Reads AWS_TOOLS_TOKEN from the environment or the profile's .env.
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

KEEP = 40
ALARM_COUNT = re.compile(r"\b(\d+) ALARM\b")
ALARM_TOTAL = re.compile(r"^(\d+) metric alarms:")
BUDGET_LINE = re.compile(r"^(\S+): \$([\d.]+) of \$([\d.]+) this \w+(?:, forecast \$([\d.]+))?$")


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


def collect(call, now):
    snap = {"time": now.isoformat(timespec="seconds")}

    def alarms():
        head = call("list_alarms").splitlines()[0]
        total = ALARM_TOTAL.match(head)
        if not total and not head.startswith("No alarms"):
            raise ValueError("unreadable alarm total")
        snap["alarms_total"] = int(total[1]) if total else 0
        firing = call("list_alarms", {"state": "ALARM"}).splitlines()
        count = ALARM_COUNT.search(firing[0])  # the tool's total, not a line count
        if not firing[0].startswith("No alarms") and not count:
            raise ValueError("unreadable ALARM total")
        snap["alarms_in_alarm"] = int(count[1]) if count else 0
        snap["alarm_names_in_alarm"] = [l.split(" | ")[0] for l in firing[1:] if " | ALARM | " in l]

    def budgets():
        found, lines = [], [l for l in call("budget").splitlines() if l.strip()]
        for line in lines:
            m = BUDGET_LINE.match(line)
            if m:
                found.append({"name": m[1], "spent": float(m[2]), "limit": float(m[3]),
                              "forecast": float(m[4]) if m[4] else None})
        if lines != ["No budgets."] and len(found) != len(lines):
            raise ValueError("unreadable budget line")
        snap["budgets"] = found

    for key, fn in (("alarms", alarms), ("budgets", budgets)):
        try:
            fn()
        except Exception as e:  # one failed tool must not hide the other
            snap[f"{key}_error"] = f"{type(e).__name__}: {str(e)[:120]}".replace("\n", " ")
    return snap


def save(snap, reports, now):
    write_json(os.path.join(reports, f"state-{now:%Y-%m-%d}.json"), snap)
    for old in sorted(f for f in os.listdir(reports) if re.fullmatch(r"state-\d{4}-\d\d-\d\d\.json", f))[:-KEEP]:
        os.unlink(os.path.join(reports, old))


def main():
    env = os.environ
    home = env.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    token = token_from(env, home)
    if not token:
        print(hermes_msg.compose("warn", "Infra snapshot not written", "AWS_TOOLS_TOKEN not found",
                                 "Place the token in the profile's .env").plain())
        return 0
    url = env.get("AWS_TOOLS_URL", f"http://127.0.0.1:{env.get('AWS_TOOLS_PORT', '47321')}/mcp")
    now = dt.datetime.now(dt.timezone.utc)
    snap = collect(mcp_caller(url, token), now)
    try:
        save(snap, os.path.join(home, "reports"), now)
    except OSError as e:
        print(hermes_msg.compose("warn", "Infra snapshot not written", f"disk error ({type(e).__name__})",
                                 "Check the disk and the reports folder").plain())
        return 0
    errors = [f"{k[:-6]}: {v}" for k, v in snap.items() if k.endswith("_error")]
    if errors:
        print(hermes_msg.compose("warn", "Infra snapshot saved with gaps", ", ".join(k[:-6] for k in snap if k.endswith("_error")),
                                 "Check the AWS tool server", details=errors).plain())
    return 0


if __name__ == "__main__":
    sys.exit(main())
