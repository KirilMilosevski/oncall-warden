#!/usr/bin/env bash
# Keeps the vault's runbooks in step with the alarms. Run from the repo root.
#   tools/runbooks.sh <ssh-host> <instance> check   every alarm on the server has a runbook, and every runbook an alarm
#   tools/runbooks.sh <ssh-host> <instance> push    copies the instance's runbooks to chief's inbox
# check only reads: it asks the AWS tool server on the host for the alarm list. push writes nothing to the vault:
# the notes gate holds each runbook for the owner's Approve tap, then files it as reviewed/runbook-<alarm>.md,
# replacing the earlier one. Notices from event rules (no alarm name) have a runbook too, so check reports them apart.
set -euo pipefail
host="${1:?ssh host}"; instance="${2:?instance folder under instances/}"; mode="${3:?check or push}"
dir="instances/$instance/runbooks"
inbox="${RUNBOOK_INBOX:-/srv/hermes-notes/inbox/chief}"
[ -d "$dir" ] || { echo "no $dir" >&2; exit 2; }
shopt -s nullglob
files=("$dir"/runbook-*.md)
[ "${#files[@]}" -gt 0 ] || { echo "no runbooks in $dir" >&2; exit 2; }

case "$mode" in
check)
  alarms="$(ssh "$host" "sudo -u bots -H python3 -" <<'PY'
import json, os, urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib would send the token on to wherever a redirect points; a 3xx is an error.
token = next(l.split("=", 1)[1].strip().strip("'\"") for l in open(os.path.expanduser("~/.hermes/.env")) if l.startswith("AWS_TOOLS_TOKEN="))
body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_alarms", "arguments": {}}}).encode()
request = urllib.request.Request("http://127.0.0.1:47321/mcp", data=body, headers={
    "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
raw = urllib.request.build_opener(NoRedirect).open(request, timeout=60).read().decode()
raw = next((l[5:] for l in raw.splitlines() if l.startswith("data:")), raw)
for line in json.loads(raw)["result"]["content"][0]["text"].splitlines()[1:]:
    print(line.split(" | ")[0])
PY
)"
  missing=0
  while read -r alarm; do
    [ -n "$alarm" ] || continue
    grep -qxF "Alarm: $alarm" "${files[@]}" 2>/dev/null || { echo "no runbook: $alarm"; missing=1; }
  done <<<"$alarms"
  for f in "${files[@]}"; do
    name="$(sed -n 's/^Alarm: //p' "$f")"
    grep -qxF "$name" <<<"$alarms" || echo "runbook for a notice, not a metric alarm: $name"
  done
  [ "$missing" -eq 0 ] && echo "every alarm has a runbook (${#files[@]} runbooks)" ;;
push)
  # The inbox is writable by the bot's sandbox, so a name in it may be a link planted there. The file is created
  # (noclobber) under a 64-bit random name the sandbox cannot guess, then renamed over the target:
  # rename replaces a link and never follows it. There is no chmod, so there is no later step to redirect.
  # shellcheck disable=SC2016  # the script is for the server's shell, so nothing expands here
  remote='set -eu; umask 022; set -C; d='"$inbox"'; t="$d/$(od -An -N8 -tx1 /dev/urandom | tr -d " \n")"; cat > "$t"; mv -fT "$t" "$d/$1"'
  for f in "${files[@]}"; do
    # shellcheck disable=SC2029,SC2094  # $remote is meant to expand here; the file is read, never written
    ssh "$host" "sudo -u bots bash -c '$remote' _ $(basename "$f")" <"$f"
    echo "sent $(basename "$f")"
  done
  echo "the gate holds each one; approve them on Telegram" ;;
*) echo "mode is check or push" >&2; exit 2 ;;
esac
