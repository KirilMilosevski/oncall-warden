#!/usr/bin/env bash
# Prompts on the Mac for the app bot's token and stores it for the coder gate on the server.
# Run it in a real terminal, never through tools/live.sh. The value travels over stdin, so it stays
# out of the shell history, process lists and logs. The owner's ID comes from instance.env.
#   bash generic/bootstrap/set-coder-token.sh <ssh-host>
set -euo pipefail
host="${1:?ssh host}"
read -rsp "app bot token (hidden): " value
echo
[ -n "$value" ] || { echo "empty value, nothing changed" >&2; exit 1; }
case "$value" in
  *[!A-Za-z0-9:_-]*) echo "that does not look like a bot token, nothing changed" >&2; exit 1 ;;
esac
remote='set -eu; umask 027; IFS= read -r value;
tmp=$(sudo mktemp /etc/hermes-coder/gate.env.XXXXXX);
printf "CODER_TELEGRAM_TOKEN=%s\n" "$value" | sudo tee "$tmp" >/dev/null;
sudo chown root:coder-gate "$tmp"; sudo chmod 640 "$tmp"; sudo mv "$tmp" /etc/hermes-coder/gate.env;
echo "stored: $(sudo grep -c = /etc/hermes-coder/gate.env) line, mode $(sudo stat -c %a /etc/hermes-coder/gate.env), group $(sudo stat -c %G /etc/hermes-coder/gate.env)"'
printf '%s\n' "$value" | ssh "$host" "bash -c $(printf %q "$remote")"
