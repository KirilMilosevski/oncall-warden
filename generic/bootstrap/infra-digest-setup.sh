#!/usr/bin/env bash
# Installs the infra digest: the fact-collecting script and the default profile's Hermes cron job that hands its
# output to the cron model (cron.model in the profile) and sends the result to Telegram.
# Run as the sudo user on the server after copying generic/ to ~/aws-tools-src. Safe to run again:
# the script is updated, and an existing job of the same name is left as it is unless the fifth argument is
# `converge`, which sets its schedule and prompt to this release's.
#   ssh <host> "bash -s <telegram-chat-id> '[schedule]' [timezone] [bot-user] [converge]" < generic/bootstrap/infra-digest-setup.sh
# Quote the schedule inside the remote command, or it splits into five arguments.
# shellcheck disable=SC2034  # converge and hermes_cli are read by ensure_job in cron-job.sh
set -euo pipefail
chat="${1:?telegram chat id}"; schedule="${2:-0 9 */2 * *}"; tz="${3:-UTC}"
user="${4:-bots}"; name=infra-digest; converge=no
[ "${5:-}" = converge ] && converge=yes
[[ "$chat" =~ ^-?[0-9]+$ && "$user" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "bad chat id or user" >&2; exit 2; }
[[ "$schedule" =~ ^[0-9*/,\ -]+$ && "$tz" =~ ^[A-Za-z0-9_/+-]+$ ]] || { echo "bad schedule or timezone" >&2; exit 2; }
home="$(getent passwd "$user" | cut -d: -f6)"
sudo test -d "$home/.hermes" || { echo "no default profile for $user" >&2; exit 1; }

# shellcheck source=owner-put.sh
. "$HOME/aws-tools-src/bootstrap/owner-put.sh"
sudo -u "$user" install -d -m 700 "$home/.hermes/scripts"
put_as "$user" 600 "$home/.hermes/scripts/infra-digest.py" <"$HOME/aws-tools-src/scripts/infra-digest.py"

prompt='Write the dev AWS digest for the owner from the FACTS above, and nothing else; do not call tools.
Quote every number exactly as given. Never count, add up or estimate.
Line 1 is the headline the morning summary quotes: say "All fine", or what needs attention, as what happened.
Line 2 says what to check first, or "Nothing to do". In place of the labelled lines, give one line each for alarms,
ECS, budgets and disk. Call out anything that needs action: an alarm in ALARM, a service not running as desired,
a forecast above its budget, a disk WARN, and every NO DATA line, which means unknown, not healthy.
Keep it under 3,500 characters.
LAYOUT: plain text only, no markdown, no tables, at most 8 lines per message, or per alarm or finding block.
Never drop a PROBLEM or NO DATA line to fit: it says something could not be checked.
Line 1: one status icon (🔴 act now, 🟠 needs a look, ✅ fine or resolved, 🔵 report), what happened, then " · " and where.
Line 2: "→ " and what the owner should do, or "→ Nothing to do".
Then only the labelled lines that apply, in this order, one short sentence each: Why:, Impact:, Seen before:.
Links go last. No ARNs, JSON or log text: say it in plain words.'

hermes_as() { sudo -u "$user" -H bash -lc "cd ~ && $(printf '%q ' "$@") </dev/null"; }
# shellcheck source=cron-job.sh
. "$HOME/aws-tools-src/bootstrap/cron-job.sh"
ensure_job "$name" "$schedule" "$prompt" --script infra-digest.py
hermes_as hermes cron list
