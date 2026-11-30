#!/usr/bin/env bash
# Run a command and mirror it, with its output and exit code, into the live log
# that the owner watches in one Terminal tab (tail -f). Claude's workflow helper.
#   tools/live.sh '<command line>'
set -uo pipefail
umask 077 # the log keeps every command's output, so only the owner may read it

log="${HERMES_LIVE_LOG:-$HOME/Library/Logs/hermes-ops/live.log}"
mkdir -p "$(dirname "$log")"

{
  printf '\n\033[1;36m[%s] $ %s\033[0m\n' "$(date +%H:%M:%S)" "$1"
  zsh -c "$1"
  status=$?
  printf '\033[2m[exit %s]\033[0m\n' "$status"
  exit "$status"
} 2>&1 | tee -a "$log"
