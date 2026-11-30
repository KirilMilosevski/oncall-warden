#!/usr/bin/env bash
# Prompts on the Mac for the approver bot's token and stores it for the note gate on the server.
# Run it in a real terminal, never through tools/live.sh. The value travels over stdin, so it stays
# out of the shell history, process lists and logs. The owner's Telegram ID comes from the phase 3
# allow-list on the server, and is not printed.
#   bash generic/bootstrap/set-gate-token.sh <ssh-host> <hermes-user>
set -euo pipefail
host="${1:?ssh host}"; user="${2:?hermes user}"
read -rsp "Approver bot token (hidden): " value
echo
[ -n "$value" ] || { echo "empty value, nothing changed" >&2; exit 1; }
case "$value" in
  *[!A-Za-z0-9:_-]*) echo "that does not look like a bot token, nothing changed" >&2; exit 1 ;;
esac
remote='set -eu; umask 027; IFS= read -r value;
owner=$(sudo grep -m1 "^TELEGRAM_ALLOWED_USERS=" "/home/$1/.hermes/.env" | cut -d= -f2);
case "$owner" in ""|*[!0-9]*) echo "no single numeric owner ID found, nothing changed" >&2; exit 1;; esac;
tmp=$(sudo mktemp /etc/hermes-notes/gate.env.XXXXXX);
printf "NOTES_GATE_TELEGRAM_TOKEN=%s\nNOTES_GATE_OWNER_ID=%s\n" "$value" "$owner" | sudo tee "$tmp" >/dev/null;
sudo chown root:notes-gate "$tmp"; sudo chmod 640 "$tmp"; sudo mv "$tmp" /etc/hermes-notes/gate.env;
echo "stored: $(sudo grep -c = /etc/hermes-notes/gate.env) lines, mode $(sudo stat -c %a /etc/hermes-notes/gate.env)"'
printf '%s\n' "$value" | ssh "$host" "bash -c $(printf %q "$remote") _ $user"
