#!/usr/bin/env bash
# Generates the bearer token a gateway uses to call a host-side tool service, on the server,
# and writes it to tools.env (root:<collector> 640) and the bot's .env (bots 600), the default profile's
# ~/.hermes/.env. kind aws (default): AWS_TOOLS_TOKEN. kind github: GITHUB_TOOLS_BEARER.
# It is never printed. Run as the sudo user on the server. Safe to run again: it keeps an
# existing token and copies it to the bot when that copy is missing or differs.
#   ssh <host> 'bash -s -- [bot-user] [kind]' < generic/bootstrap/aws-tools-token.sh
set -euo pipefail
user="${1:-bots}"; kind="${2:-aws}"
case "$kind" in
  aws) etc=/etc/hermes-aws-tools; group=aws-collector; key=AWS_TOOLS_TOKEN ;;
  github) etc=/etc/hermes-github-tools; group=github-collector; key=GITHUB_TOOLS_BEARER ;;
  *) echo "kind must be aws or github" >&2; exit 2 ;;
esac
[[ "$user" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "bad user name" >&2; exit 2; }
home="$(getent passwd "$user" | cut -d: -f6)"; penv="$home/.hermes/.env"
sudo test -f "$penv" || { echo "no $penv; create the profile first" >&2; exit 1; }
line() { sudo grep "^$key=" "$1" || true; }

if [ -z "$(line "$etc/tools.env")" ]; then
  # tools.env: written through a temp file in its 750 folder, then moved into place.
  printf '%s=%s\n' "$key" "$(openssl rand -hex 32)" | sudo bash -c "set -eu; umask 027
    t=\$(mktemp $etc/tools.env.XXXXXX); trap 'rm -f \"\$t\"' EXIT
    cat $etc/tools.env - > \"\$t\"; chown root:$group \"\$t\"; chmod 640 \"\$t\"; mv \"\$t\" $etc/tools.env"
fi

if [ "$(line "$etc/tools.env" | sha256sum)" != "$(line "$penv" | sha256sum)" ]; then
  # The bot's .env: keep every other line; grep exit 2 (cannot read) stops before the move.
  line "$etc/tools.env" | sudo -u "$user" bash -c "set -eu; umask 077; env='$penv'
    t=\$(mktemp \"\$env.XXXXXX\"); trap 'rm -f \"\$t\"' EXIT
    rc=0; grep -v '^$key=' \"\$env\" > \"\$t\" || rc=\$?
    [ \"\$rc\" -le 1 ] || { echo \"cannot read \$env, nothing changed\" >&2; exit \"\$rc\"; }
    cat >> \"\$t\"; mv \"\$t\" \"\$env\""
  echo "copied the token to $penv"
fi

[ "$(line "$etc/tools.env" | sha256sum)" = "$(line "$penv" | sha256sum)" ] && [ -n "$(line "$penv")" ] \
  && echo "tools.env and $penv hold the same token" || { echo "copies differ or are empty" >&2; exit 1; }
