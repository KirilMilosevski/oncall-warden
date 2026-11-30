"""What the coder gate and the note gate share: the Telegram Bot API calls both make, the atomic file write,
the error log line and the retry delay. Each gate's setup script installs this file beside the gate."""
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request


class TelegramError(Exception):
    def __init__(self, code, description):
        super().__init__(f"{code} {description[:120]}")
        self.code = code


class Telegram:
    """The calls both gates make. A subclass sets `allowed_updates` and adds its own sends."""

    allowed_updates = None

    def __init__(self, token, owner):
        self.base, self.owner = f"https://api.telegram.org/bot{token}", owner

    def _call(self, method, socket_timeout=35, **params):
        data = urllib.parse.urlencode(params).encode()
        try:
            with urllib.request.urlopen(f"{self.base}/{method}", data, timeout=socket_timeout) as reply:
                return json.load(reply)["result"]
        except urllib.error.HTTPError as error:
            # Telegram's own description. The exception itself holds the URL, and so the token.
            raise TelegramError(error.code, json.load(error).get("description", "")) from None

    def updates(self, offset):
        # A short poll limits how long a hung one can hide a press.
        return self._call("getUpdates", socket_timeout=15, offset=offset, timeout=10,
                          allowed_updates=self.allowed_updates)

    def answer(self, press, text):
        self._call("answerCallbackQuery", socket_timeout=5, callback_query_id=press["id"], text=text)


def write_atomic(path, text):
    """A disk-full failure leaves the old file or none, never a partial one a later read chokes on."""
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        temp.write_text(text)
        os.replace(temp, path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def log_error(prefix, error, safe=(TelegramError,)):
    """One journal line. An error of a type in `safe` shows its text; any other error's text could include a
    URL or a path, and so the token, so only its type name is shown."""
    detail = error if isinstance(error, safe) else type(error).__name__
    print(f"{prefix}: {detail}", flush=True)


def retry_delay(error):
    """A hung poll is routine, and polling again at once delivers presses already waiting."""
    return 0 if isinstance(error, TimeoutError) else 30
