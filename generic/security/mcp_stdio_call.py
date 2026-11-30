#!/usr/bin/env python3
"""Talks to a stdio MCP server the way the gateway does, for the rebuild drill and the tests: starts the command,
says hello, lists the tools or calls one, prints the result as JSON, and exits with the server's own exit code when
the server refused to start. Standard library only.
    mcp_stdio_call.py list -- <command> [args...]
    mcp_stdio_call.py call <tool> '<json arguments>' -- <command> [args...]
"""
import json
import subprocess
import sys
import threading

TIMEOUT = 30


def exchange(command, calls):
    """(replies, exit code, stderr). `calls` are (method, params) pairs sent in order after the handshake."""
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    timer = threading.Timer(TIMEOUT, proc.kill)
    timer.start()
    replies = []
    try:
        def send(message):
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        def receive(ident):
            for line in proc.stdout:
                if not line.strip():
                    continue
                message = json.loads(line)
                if message.get("id") == ident:
                    return message
            return None

        try:
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "drill", "version": "0"}}})
            if receive(1) is None:
                raise BrokenPipeError
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            for n, (method, params) in enumerate(calls, 2):
                send({"jsonrpc": "2.0", "id": n, "method": method, "params": params})
                replies.append(receive(n))
        except (BrokenPipeError, ValueError):
            pass  # the server went away, which is the answer when it refused to start
        try:
            proc.stdin.close()
        except OSError:
            pass
        code = proc.wait(timeout=TIMEOUT)
        return replies, code, proc.stderr.read()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.stderr.close()


def main(argv):
    if "--" not in argv:
        raise SystemExit(__doc__)
    head, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    if head[:1] == ["list"]:
        calls = [("tools/list", {})]
    elif head[:1] == ["call"] and len(head) == 3:
        calls = [("tools/call", {"name": head[1], "arguments": json.loads(head[2])})]
    else:
        raise SystemExit(__doc__)
    replies, code, err = exchange(command, calls)
    if not replies or replies[0] is None:
        print(json.dumps({"started": False, "exit": code, "stderr": err[-500:]}))
        return 1
    print(json.dumps({"started": True, "reply": replies[0]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
