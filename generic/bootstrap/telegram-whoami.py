# Print the numeric IDs of people who messaged the bot, using the token in the Hermes .env.
# Run on the server as the Hermes user, with the gateway stopped (Telegram gives waiting
# messages to one poller at a time). The token stays inside this process and is never printed.
#   ssh <host> 'sudo -H -u <hermes-user> python3 -' < generic/bootstrap/telegram-whoami.py
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

env = pathlib.Path.home() / ".hermes" / ".env"
tokens = [l.split("=", 1)[1].strip() for l in env.read_text().splitlines()
          if l.startswith("TELEGRAM_BOT_TOKEN=")]
if len(tokens) != 1:
    sys.exit(f"expected 1 TELEGRAM_BOT_TOKEN line, found {len(tokens)}")
# A malformed token would otherwise appear in the error urllib raises for a bad URL.
if not re.fullmatch(r"\d+:[\w-]+", tokens[0]):
    sys.exit("TELEGRAM_BOT_TOKEN does not look like a bot token")


def call(method):
    url = f"https://api.telegram.org/bot{tokens[0]}/{method}"
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            return json.load(response)["result"]
    except urllib.error.HTTPError as err:
        # Only the status: the request URL holds the token.
        sys.exit(f"{method}: Telegram answered HTTP {err.code}")
    except urllib.error.URLError:
        sys.exit(f"{method}: could not reach Telegram")
    except Exception as err:
        sys.exit(f"{method}: {type(err).__name__}")


print("token works, bot username:", call("getMe")["username"])
updates = call("getUpdates")  # no offset, so waiting messages stay queued
senders = {u["message"]["from"]["id"] for u in updates if "message" in u}
print("waiting messages:", len(updates))
print("sender IDs:", *sorted(senders))
