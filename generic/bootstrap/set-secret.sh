#!/usr/bin/env bash
# Prompt for a secret on the Mac and store it in the Hermes user's .env on the server.
# Run it in a real terminal, never through tools/live.sh. The value is read silently and
# travels over stdin, so it stays out of the shell history, process lists and logs.
#   bash generic/bootstrap/set-secret.sh <ssh-host> <hermes-user> <KEY> [profile]
# Without a profile it writes the default profile's ~/.hermes/.env.
set -euo pipefail

host="${1:?ssh host}"
user="${2:?hermes user}"
key="${3:?key name}"
profile="${4:-}"
[[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || { echo "bad key name: $key" >&2; exit 2; }
[[ -z "$profile" || "$profile" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || { echo "bad profile name: $profile" >&2; exit 2; }

read -rsp "Value for $key (hidden): " value
echo
[ -n "$value" ] || { echo "empty value, nothing changed" >&2; exit 1; }
# Hermes parses .env like a dotenv file, so these would be read differently from what was typed.
case "$value" in
  *[[:space:]\#\'\"\\\$]*) echo "value holds a space, #, quote, backslash or \$; nothing changed" >&2; exit 1 ;;
esac

# printf is a shell builtin, so the value never appears in a process's arguments.
# grep exits 1 when no other line remains, which is fine, and 2 when it cannot read .env.
# Stopping on 2 keeps a failed read from replacing .env with a file holding only this key.
remote='set -eu; umask 077; key=$1; env=$HOME/.hermes${2:+/profiles/$2}/.env; [ -f "$env" ] || { echo "no $env" >&2; exit 1; }; IFS= read -r value;
tmp=$(mktemp "$env.XXXXXX"); trap "rm -f \"\$tmp\"" EXIT;
rc=0; grep -v "^$key=" "$env" > "$tmp" || rc=$?;
[ "$rc" -le 1 ] || { echo "cannot read $env, nothing changed" >&2; exit "$rc"; };
printf "%s=%s\n" "$key" "$value" >> "$tmp"; mv "$tmp" "$env";
echo "stored $key: $(grep -c "^$key=" "$env") line, mode $(stat -c %a "$env"), owner $(stat -c %U "$env")"'

printf '%s\n' "$value" | ssh "$host" "sudo -H -u $user bash -c $(printf %q "$remote") _ $key $profile"
