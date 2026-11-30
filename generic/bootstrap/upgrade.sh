#!/usr/bin/env bash
# Moves the bots' Claude Code and Hermes on an installed server to the versions pinned in its instance file (CLAUDE_VERSION, HERMES_COMMIT), from the Mac.
#   generic/bootstrap/upgrade.sh <ssh-host> <instance-file>
# Run from the repo root. Change the pins in the instance file first, to versions a drill has passed. Hermes moves
# with `hermes update`, which can only go to the latest stable release, so the script refuses before changing
# anything when HERMES_COMMIT is not that release's commit. A running gateway is stopped for the upgrade (the
# updater's restart can hang, docs/setup/02-hermes-install.md) and started again after. The run ends with
# install-check.sh. `hermes update --backup` keeps a zip of the bots' Hermes folder; take a data backup too
# (data-backup.sh), since a Hermes update cannot be rolled back once the gateway has written its state.
set -euo pipefail
host="${1:?usage: upgrade.sh <ssh-host> <instance-file>}"
env_file="${2:?usage: upgrade.sh <ssh-host> <instance-file>}"
[ -f generic/bootstrap/upgrade.sh ] || { echo "run from the repo root" >&2; exit 2; }
set -a
# shellcheck source=/dev/null
. "$env_file"
set +a
: "${HERMES_USER:?}" "${CLAUDE_VERSION:?pin CLAUDE_VERSION in the instance file}" "${HERMES_COMMIT:?pin HERMES_COMMIT in the instance file}"
home="/home/${HERMES_USER}"
repo=https://github.com/NousResearch/hermes-agent

on() { ssh -o BatchMode=yes -o ConnectTimeout=20 "$host" "$@"; }
with_env() { cat "$env_file"; printf '\n'; cat "$1"; }
as_bots() {
  printf 'cd ~ && %s\n' "$1" | on "sudo -u ${HERMES_USER} -H env XDG_RUNTIME_DIR=/run/user/\$(id -u ${HERMES_USER}) HERMES_DOCKER_BINARY=/usr/bin/podman PATH=${home}/.local/bin:/usr/local/bin:/usr/bin:/bin bash -s"
}

claude_now="$(as_bots 'claude --version' | cut -d' ' -f1)"
hermes_now="$(as_bots 'git -C ~/.hermes/hermes-agent rev-parse HEAD')"
echo "== now: Claude Code ${claude_now}, Hermes ${hermes_now:0:12}; pinned: ${CLAUDE_VERSION}, ${HERMES_COMMIT:0:12}"

if [ "$hermes_now" != "$HERMES_COMMIT" ]; then
  tag="$(curl -fsS --max-time 30 https://api.github.com/repos/NousResearch/hermes-agent/releases/latest | jq -r .tag_name)"
  # An annotated tag lists its own object and then the commit (^{}); the last line is the commit either way.
  stable="$(git ls-remote "$repo" "refs/tags/${tag}" "refs/tags/${tag}^{}" | tail -n 1 | cut -f1)"
  [ -n "$stable" ] || { echo "could not resolve the latest stable release ($tag)" >&2; exit 1; }
  if [ "$stable" != "$HERMES_COMMIT" ]; then
    echo "refusing: hermes update goes to $tag ($stable), not the pin ${HERMES_COMMIT}." >&2
    echo "Drill $tag first, then pin HERMES_COMMIT=$stable." >&2
    exit 2
  fi
fi

unit="$(on "grep -lx 'User=${HERMES_USER}' /etc/systemd/system/hermes-gateway-*.service 2>/dev/null | xargs -r -n1 basename | head -n 1")"
was=stopped
if [ -n "$unit" ] && on "systemctl is-active -q ${unit}"; then was=running; fi
# Every exit starts a gateway that was running, and a failure says so.
finish() {
  local rc=$?
  [ "$was" = stopped ] || { echo "== start the gateway"; on "sudo systemctl start ${unit}" || echo "the gateway did not start: ${unit}" >&2; }
  [ "$rc" = 0 ] || echo "upgrade stopped (exit $rc): rerun it after the fix; it skips what is already at the pin" >&2
}
trap finish EXIT
[ "$was" = stopped ] || { echo "== stop the gateway"; on "sudo systemctl stop ${unit}"; }

if [ "$claude_now" != "$CLAUDE_VERSION" ]; then
  echo "== Claude Code ${claude_now} -> ${CLAUDE_VERSION}"
  as_bots "claude install ${CLAUDE_VERSION}"
fi
if [ "$hermes_now" != "$HERMES_COMMIT" ]; then
  echo "== Hermes ${hermes_now:0:12} -> ${HERMES_COMMIT:0:12}"
  as_bots 'hermes update --plan'
  as_bots 'hermes update --yes --backup'
  # The unit is written again from this release's template, and the bots' CLI needs its alias.
  [ -z "$unit" ] || on "HERMES_USER=${HERMES_USER} bash -s" < generic/bootstrap/gateway-refresh.sh
fi

echo "== checks"
# The checks run after the gateway is back, so the trap starts it first.
trap - EXIT
finish
with_env generic/bootstrap/install-check.sh | on "EXPECT_GATEWAY=${was} bash -s"
