"""What the AWS and GitHub tool servers share: the bearer-token guard in front of the MCP app, the hourly call
cap and the result clip. Each tool's setup script installs this file beside the tool."""
import collections
import hmac
import threading
import time

MAX_RESULT_CHARS = 12000
MIN_TOKEN_CHARS = 32  # aws-tools-token.sh writes 64 hex characters


class CapReached(Exception):
    pass


class CallCap:
    """At most `limit` calls in any `window` seconds. A subclass sets `service`, which the refusal names."""

    service = None

    def __init__(self, limit, window=3600, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self.calls = collections.deque()
        self.lock = threading.Lock()

    def take(self):
        with self.lock:
            now = self.clock()
            while self.calls and now - self.calls[0] >= self.window:
                self.calls.popleft()
            if len(self.calls) >= self.limit:
                raise CapReached(f"hourly {self.service} call cap of {self.limit} reached; try again later")
            self.calls.append(now)


def clip(text, limit=MAX_RESULT_CHARS):
    return text if len(text) <= limit else text[:limit] + f"\n[cut at {limit} characters]"


def check_token(name, token):
    if len(token) < MIN_TOKEN_CHARS:  # an empty or truncated token would make the door easy to open
        raise SystemExit(f"{name} is shorter than {MIN_TOKEN_CHARS} characters; refusing to start")


def require_token(app, token, name):
    """`app` behind a check of the `Authorization: Bearer` header. `name` is the variable the token came from."""
    check_token(name, token)
    expected = f"Bearer {token}".encode()

    async def guarded(scope, receive, send):
        if scope["type"] == "lifespan":  # The server's own start and stop: no request, so no token to check.
            return await app(scope, receive, send)
        if scope["type"] == "websocket":  # The tools speak HTTP only; closing before accept answers 403.
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            raise RuntimeError(f"refused a {scope['type']} connection: only http is checked for the token")
        got = dict(scope.get("headers", [])).get(b"authorization", b"")
        if not hmac.compare_digest(got, expected):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"unauthorized"})
            return
        await app(scope, receive, send)

    return guarded
