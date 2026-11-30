#!/usr/bin/env python3
"""Does the vault search answer where the gateway runs it? Sent by verify.sh as
`ssh <host> 'python3 -I -B -' < generic/vault-tools/probe_live.py`, so it runs on the server as the sudo user.

The vault search is a child of the bots' gateway: a stdio MCP server started as the bots user inside the gateway
unit's sandbox. A unit being active says nothing about it. On 2026-11-23 the gateway ran for 87 minutes with a
read-only /var/log/hermes-guard (the drop-in lists it as `-/var/log/hermes-guard`, which systemd binds only if the
folder exists when the unit starts), so every vault search failed while every unit check passed.

So this starts the same server, as the same user, inside the running gateway's mount namespace (`nsenter --mount`),
and speaks MCP to it over stdio: initialize, tools/list, and one vault_search. A namespace made when the gateway
started is the point: a fresh unit started now would see the folder and pass. It needs `sudo -n` for nsenter and
nothing else. No model is called, no Telegram message is sent and no note is written. The search itself only reads;
the tool's own audit log gets two lines (a start and a search), which is what proves the log can be written.
The security bot's tool server (generic/security/security_tools.py) logs under /var/log/hermes-security, which the
same drop-in lists the same way, and runs in the same gateway: where it is installed it is probed the same way
(`security_status`, which reads the last scan's result).
Standard library only.
"""
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time

# The command, user and folder chief-config.sh gives the gateway (a test compares them).
SERVER = ("/usr/local/lib/hermes-vault-tools/venv/bin/python", "-I", "/usr/local/lib/hermes-vault-tools/vault_tools.py")
VAULT_DIR = "/srv/hermes-notes/vault"
# The security profile's mcp_servers entry (generic/profiles/security/config.append.yaml; a test compares them).
SECURITY_SERVER = ("/usr/local/lib/hermes-security-tools/venv/bin/python", "-I",
                   "/usr/local/lib/hermes-security-tools/security_tools.py")
USER = "bots"
QUERY = "verify probe"
TIMEOUT = 30
ANSWER = re.compile(r"(?:No notes match|\d+ notes match) .*?\((\d+) notes searched")
SECURITY_NOTE = "Reference data from the security scanner"
NO_SCAN = "no scan result to read"
NO_SCAN_UP = "up and logging; there is no scan result yet"
SCAN_FILE = "/var/lib/hermes-scanner/results/security/items.json"  # security_tools.ITEMS
PROTOCOL = "2025-06-18"


class Failed(Exception):
    pass


def judge_vault(text, is_error):
    """The first line of a good answer. An unreadable or wrong vault folder is skipped silently by the tool and
    answers "no match", so a search over 0 notes is a failure."""
    if is_error:
        raise Failed(f"vault_search returned an error: {text[:300]}")
    found = ANSWER.match(text)
    if not found:
        raise Failed(f"vault_search answered with something that is not a search result: {text[:120]!r}")
    if int(found.group(1)) == 0:
        raise Failed("vault_search searched 0 notes: the vault folder is empty, unreadable to the bots user or wrong")
    return text.splitlines()[0][:160]


def judge_security(text, is_error):
    """security_status. A scan that has not run yet is an error the tool raises after it has written its audit
    line, so it proves the tool starts, passes its policy and can log; only the answer is missing. The tool gives
    the same words for a result it cannot read, so the caller must confirm the file is absent (settle)."""
    if is_error:
        if re.sub(r"^Error executing tool \w+: ", "", text).startswith(NO_SCAN):  # the MCP server prefixes its own words
            return NO_SCAN_UP
        raise Failed(f"security_status returned an error: {text[:300]}")
    if not text.startswith(SECURITY_NOTE):
        raise Failed(f"security_status answered with something that is not a status: {text[:120]!r}")
    return (text.splitlines() + [""])[1][:160] or "answered"


def settle(first, scan_exists):
    """`scan_exists` is a function that asks, as root inside the gateway's sandbox, whether the scan file is there.
    "No scan yet" passes only when it is not; a file that exists but cannot be read is the bot's blind spot."""
    if first == NO_SCAN_UP and scan_exists():
        raise Failed(f"security_status says there is no scan result, but {SCAN_FILE} exists: "
                     "the bots user cannot read it from inside the sandbox")
    return first


# What to start, in which folder it is installed, which tools it must offer, and the one read-only call to make.
TARGETS = {
    "vault search": {"installed": "/usr/local/lib/hermes-vault-tools", "command": SERVER,
                     "env": (f"VAULT_TOOLS_DIR={VAULT_DIR}", "HERMES_MASK_IDENTIFIERS=0"),
                     "tools": ["vault_search"], "call": ("vault_search", {"query": QUERY}), "judge": judge_vault},
    "security tools": {"installed": "/usr/local/lib/hermes-security-tools", "command": SECURITY_SERVER, "env": (),
                       "tools": ["security_explain", "security_findings", "security_status"],
                       "call": ("security_status", {}), "judge": judge_security},
}
VAULT = TARGETS["vault search"]


def server_argv(target=VAULT):
    """The tool server as the bots user, with the environment the gateway's config gives it and nothing else."""
    return ["runuser", "-u", USER, "--", "env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin", f"HOME=/home/{USER}",
            *target["env"], *target["command"]]


def enter_argv(pid, target=VAULT):
    """The server's command, run inside the mount namespace of process `pid`."""
    # `timeout` runs as root inside the chain: opsadmin cannot signal a root process, so the limit cannot be left to it.
    return ["sudo", "-n", "nsenter", "--target", str(int(pid)), "--mount", "--",
            "timeout", "-k", "5", str(TIMEOUT + 10), *server_argv(target)]


def probe(argv, target=VAULT, timeout=TIMEOUT):
    """Start `argv` as an MCP stdio server and make the target's one read-only call. Returns the first line of its answer.
    Raises Failed with the reason: the server exiting, silence, text on stdout that is not protocol, a refusal."""
    errors = tempfile.TemporaryFile()
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True)
    lines = queue.Queue()

    def read():
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout

    def tail():
        errors.seek(0)
        text = errors.read().decode("utf-8", "replace").strip()
        return (" Its error output ended: " + " / ".join(text.splitlines()[-3:])[-300:]) if text else ""

    def send(message):
        try:
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            proc.stdin.flush()
        except OSError:
            pass  # the server is gone; the wait below says why

    def answer(want):
        while True:
            try:
                line = lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise Failed(f"no answer within {timeout} s.{tail()}") from None
            if line is None:
                proc.wait(timeout=5)
                raise Failed(f"the server exited (code {proc.returncode}) before it answered.{tail()}")
            try:
                message = json.loads(line)
            except ValueError:
                raise Failed(f"the server wrote text that is not protocol on stdout: {line.strip()[:80]!r}") from None
            if isinstance(message, dict) and message.get("id") == want:
                if "error" in message:
                    raise Failed(f"request {want} was refused: {str(message['error'])[:200]}")
                return message.get("result") or {}

    try:
        send({"id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                                                           "clientInfo": {"name": "verify-probe", "version": "1"}}})
        answer(1)
        send({"method": "notifications/initialized"})
        send({"id": 2, "method": "tools/list"})
        names = sorted(t.get("name") for t in answer(2).get("tools", []) if isinstance(t, dict))
        if names != sorted(target["tools"]):
            raise Failed(f"the tools are {names}, expected exactly {sorted(target['tools'])}")
        tool, arguments = target["call"]
        send({"id": 3, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        result = answer(3)
        text = "".join(c.get("text", "") for c in result.get("content", []) if isinstance(c, dict))
        return target["judge"](text, bool(result.get("isError")))
    finally:
        try:
            proc.stdin.close()  # EOF is how a stdio server is told to stop
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:  # a root process: this user may not signal it; `timeout` in the chain ends it
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        reader.join(timeout=5)
        proc.stdout.close()
        errors.close()


def gateway_pids():
    """{unit: MainPID} of every bots gateway unit; 0 when the unit is not running."""
    listing = subprocess.run(["systemctl", "list-units", "--all", "--plain", "--no-legend", "--type=service",
                              "hermes-gateway-*"], capture_output=True, text=True).stdout
    pids = {}
    for unit in (line.split()[0] for line in listing.splitlines() if line.strip()):
        owner = subprocess.run(["systemctl", "show", "-p", "User", "--value", unit], capture_output=True, text=True)
        if owner.stdout.strip() != USER:
            continue  # gateway-refresh.sh keeps only units run as the bots user, so only those are tested
        shown = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", unit], capture_output=True, text=True)
        pids[unit] = int(shown.stdout.strip() or 0)
    return pids


def main():
    pids = gateway_pids()
    if not pids:
        print("FAIL  tool servers: no hermes-gateway unit found")
        return 1
    ok = True
    for name, target in TARGETS.items():
        if not os.path.isdir(target["installed"]):
            print(f"SKIP  {name}: not installed here ({target['installed']} is absent)")
            continue
        for unit, pid in pids.items():
            if not pid:
                print(f"FAIL  {name}: {unit} is not running, so there is no sandbox to test in")
                ok = False
                continue
            started = time.monotonic()
            try:
                first = probe(enter_argv(pid, target), target)
                if name == "security tools":
                    first = settle(first, lambda pid=pid: subprocess.run(
                        ["sudo", "-n", "nsenter", "--target", str(int(pid)), "--mount", "--", "test", "-e", SCAN_FILE]).returncode == 0)
                print(f"PASS  {name} answers in {unit}'s sandbox ({time.monotonic() - started:.1f} s): {first}")
            except Exception as e:  # any other error is a failed check, not a traceback that skips the rest
                print(f"FAIL  {name} does not work in {unit}'s sandbox: {e if isinstance(e, Failed) else repr(e)}")
                ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
