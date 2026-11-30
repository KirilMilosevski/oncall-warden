"""The guardrails a tool server runs every call through: a policy file that fails closed, a per-day cap on calls and
characters, an append-only audit log, and a check at start-up that the running code is the code the owner pinned.
Root owns the policy, the pinned sums and the audit file's append-only flag; the bots user can only append.
Standard library only. Each tool's setup script installs this file beside the tool.

policy.json: {"tools": {"<tool name>": {"max_chars": <int>}}, "max_calls_per_day": <int>, "max_chars_per_day": <int>}
A missing file, bad JSON, an unknown key or a tool not listed means no.
"""
import datetime as dt
import functools
import hashlib
import json
import os
import re
import threading

POLICY_KEYS = {"tools", "max_calls_per_day", "max_chars_per_day"}
TOOL_KEYS = {"max_chars"}
MAX_LOG_READ = 2_000_000
MAX_DENIALS_LOGGED = 100  # a day's refusals past this are still refused, but no longer written: the log stays small
ARG_CHARS = 120
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")


class Denied(Exception):
    """The call is refused; the message is what the model and the owner see."""


def load_policy(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.loads(f.read(100_000))
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise Denied(f"policy file {path} is missing or unreadable ({type(e).__name__}); every call is refused") from e
    if not isinstance(doc, dict) or set(doc) - POLICY_KEYS or not isinstance(doc.get("tools"), dict):
        raise Denied("policy file has an unknown or missing key; every call is refused")
    for name in ("max_calls_per_day", "max_chars_per_day"):
        if not isinstance(doc.get(name), int) or isinstance(doc.get(name), bool) or doc[name] < 1:
            raise Denied(f"policy {name} must be a positive whole number; every call is refused")
    for tool, rule in doc["tools"].items():
        if not NAME_RE.fullmatch(tool) or not isinstance(rule, dict) or set(rule) - TOOL_KEYS \
                or not isinstance(rule.get("max_chars"), int) or isinstance(rule.get("max_chars"), bool) or rule["max_chars"] < 1:
            raise Denied(f"policy entry for {tool!r} is malformed; every call is refused")
    return doc


def pin_sums(directory, names):
    """sha256 of each named file, as `<sum>  <name>` lines: the format the setup script pins and this checks."""
    lines = []
    for name in sorted(names):
        with open(os.path.join(directory, name), "rb") as f:
            lines.append(f"{hashlib.sha256(f.read()).hexdigest()}  {name}")
    return "\n".join(lines) + "\n"


def check_pinned(directory, pinned_path):
    """SystemExit unless every file in the pinned list is exactly as pinned and nothing else sits in the folder."""
    try:
        with open(pinned_path, encoding="utf-8") as f:
            want = f.read(100_000)
    except OSError as e:
        raise SystemExit(f"no pinned sums at {pinned_path}; refusing to start") from e
    names = [line.split("  ", 1)[1] for line in want.splitlines() if "  " in line]
    present = {n for n in os.listdir(directory) if not n.startswith(".") and n != "venv" and n != "__pycache__"}
    if set(names) != present or pin_sums(directory, names) != want:
        raise SystemExit(f"the code in {directory} does not match {pinned_path}; refusing to start. "
                         "Run the setup script again if the change was meant")


def start_guard(service, code_dir, etc, audit):
    """What a tool server's main() does before it serves: the pinned-code check, a valid policy, a first audit line.
    `etc` holds policy.json and pinned.sha256 (root's); `audit` is the append-only log. SystemExit when any is wrong."""
    guard = Guard(service, os.path.join(etc, "policy.json"), audit)
    check_pinned(code_dir, os.path.join(etc, "pinned.sha256"))
    try:
        load_policy(guard.policy_path)
        guard.audit("start", "ok")
    except Denied as e:
        raise SystemExit(f"refusing to start: {e}") from e
    return guard


class Guard:
    def __init__(self, service, policy_path, audit_path, clock=None):
        self.service, self.policy_path, self.audit_path = service, policy_path, audit_path
        self.clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
        self.lock = threading.Lock()

    def audit(self, tool, outcome, chars=0, args=""):
        """One JSON line, appended. A file the owner made append-only (chattr +a) cannot be rewritten by this user."""
        line = json.dumps({"t": self.clock().strftime("%Y-%m-%dT%H:%M:%SZ"), "service": self.service, "tool": tool,
                           "outcome": outcome, "chars": chars, "args": re.sub(r"\s+", " ", str(args))[:ARG_CHARS]})
        try:
            fd = os.open(self.audit_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
            try:
                os.write(fd, (line + "\n").encode())
            finally:
                os.close(fd)
        except OSError as e:
            raise Denied(f"the audit log {self.audit_path} cannot be written ({type(e).__name__}); a call that cannot be logged is refused") from e

    def used_today(self):
        """(calls, characters, refusals) the audit log holds for today. Counted from the log, so a restart does not reset it."""
        today = self.clock().strftime("%Y-%m-%d")
        calls = chars = denied = 0
        try:
            size = os.path.getsize(self.audit_path)
            with open(self.audit_path, "rb") as f:
                f.seek(max(0, size - MAX_LOG_READ))
                for raw in f.read().decode("utf-8", "replace").splitlines():
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and row.get("service") == self.service and str(row.get("t", "")).startswith(today):
                        if row.get("outcome") in ("ok", "error"):
                            calls += 1
                            chars += row["chars"] if isinstance(row.get("chars"), int) else 0
                        elif row.get("outcome") == "denied":
                            denied += 1
        except OSError:
            pass
        return calls, chars, denied

    def run(self, tool, args, fn):
        """Policy, then caps, then the tool, then the audit line. Raises Denied with the reason when refused."""
        with self.lock:
            try:
                policy = load_policy(self.policy_path)
                if tool not in policy["tools"]:
                    raise Denied(f"{tool} is not allowed by the policy file")
                calls, chars, _ = self.used_today()
                if calls >= policy["max_calls_per_day"] or chars >= policy["max_chars_per_day"]:
                    raise Denied(f"today's {self.service} cap is reached ({calls} calls, {chars} characters); try again tomorrow")
            except Denied as e:
                if self.used_today()[2] < MAX_DENIALS_LOGGED:
                    self.audit(tool, "denied", 0, args)
                raise e
            limit = policy["tools"][tool]["max_chars"]
            try:
                text = fn()
            except Denied:
                raise
            except Exception as e:
                self.audit(tool, "error", 0, f"{args} {type(e).__name__}")
                raise
            if len(text) > limit:
                text = text[:limit] + f"\n[cut at {limit} characters]"
            self.audit(tool, "ok", len(text), args)
            return text

    def tool(self, name):
        """Decorator: the function's result goes through `run`. The signature is kept for the MCP server."""
        def wrap(fn):
            @functools.wraps(fn)
            def inner(*a, **kw):
                return self.run(name, repr((a, kw)), lambda: fn(*a, **kw))
            return inner
        return wrap
