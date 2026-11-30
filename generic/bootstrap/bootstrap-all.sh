#!/usr/bin/env bash
# Builds a fresh Ubuntu 24.04 server up to a running chief bot, from the Mac, in the order of docs/setup/ORDER.md.
#   generic/bootstrap/bootstrap-all.sh <ssh-host> <instance-file> [--skip <step>,...] [--accept-subscription-terms]
#   generic/bootstrap/bootstrap-all.sh --list
# Run from the repo root. <ssh-host> is an ~/.ssh/config alias whose User is the admin user (opsadmin); the first
# step logs in as root with the same key. Every step is safe to run again, so after a stop, fix the cause or do the
# manual step it names and rerun the same command. A manual step ("gate") is checked, never done: when it is not
# done yet the script prints what to do and exits 3. --skip passes over steps, for example a gate on a test server.
# CONVERGE=yes in the environment also sets the schedule and prompt of every job that already exists to this
# release's; without it an existing job is left as it is.
# The script never handles a secret: tokens, keys and logins are placed by the owner with the commands it prints.
set -euo pipefail

# id | kind (auto or gate) | where it is explained
STEPS=(
  "admin|auto|01-hardening.md#1-create-opsadmin-as-root"
  "sshd|auto|01-hardening.md#2-turn-off-root-and-password-login-as-opsadmin"
  "updates|auto|01-hardening.md#3-automatic-security-updates-and-nightly-reboot"
  "docker|auto|01-hardening.md#4-docker"
  "installers|gate|02-hermes-install.md#2-download-and-read-the-installers"
  "hermes|auto|04-separate-users.md#3-install-claude-code-hermes-and-the-plugin"
  "firewall|auto|03-telegram-gateway.md#7-keep-sandboxes-off-the-server-and-the-tailnet"
  "telegram-config|auto|03-telegram-gateway.md#5-allow-list-and-silence-for-strangers"
  "gateway|auto|04-separate-users.md#8-gateway-service"
  "notes|auto|05-vault.md"
  "tools|auto|05-vault.md, 06-aws-tools.md, 10-github-tools.md"
  "chief-config|auto|14-chief.md"
  "tailscale|gate|01-hardening.md#5-tailscale-then-remove-public-ssh"
  "tailscale-socket|auto|04-separate-users.md#6-close-tailscales-socket-to-bot-users"
  "claude-login|gate|04-separate-users.md#4-the-owner-logs-in-interactive-not-logged"
  "telegram-token|gate|03-telegram-gateway.md#3-place-the-token"
  "start-gateway|auto|04-separate-users.md#8-gateway-service"
  "jobs|auto|14-chief.md"
  "scanner|auto|23-scanner.md"
  "security|auto|25-security-bot.md"
  "security-token|gate|25-security-bot.md#steps"
  "posture|auto|25-security-bot.md#the-aws-posture-scan"
  "posture-key|gate|25-security-bot.md#the-aws-posture-scan"
  "check|auto|ORDER.md#verify"
)

if [ "${1:-}" = --list ]; then printf '%s\n' "${STEPS[@]}" | column -t -s '|'; exit 0; fi
host="${1:?usage: bootstrap-all.sh <ssh-host> <instance-file> [--skip a,b] [--accept-subscription-terms]}"
env_file="${2:?usage: bootstrap-all.sh <ssh-host> <instance-file>}"
shift 2
skip=","; accept=no
while [ $# -gt 0 ]; do
  case "$1" in
    --skip) skip=",${2:?--skip needs a list},"; shift 2 ;;
    --accept-subscription-terms) accept=yes; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -f generic/bootstrap/bootstrap-all.sh ] || { echo "run from the repo root" >&2; exit 2; }
bash -n "$env_file"
set -a
# shellcheck source=/dev/null
. "$env_file"
set +a
for flag in ENABLE_GITHUB ENABLE_VAULT_SEARCH; do
  [[ "${!flag:-yes}" =~ ^(yes|no)$ ]] || { echo "$flag must be yes or no, not '${!flag:-}'" >&2; exit 2; }
done
# The scanner reads the coder's mirrors, so it is off until the owner asks for it.
[[ "${MASK_IDENTIFIERS:-no}" =~ ^(yes|no)$ ]] || { echo "MASK_IDENTIFIERS must be yes or no, not '${MASK_IDENTIFIERS:-}'" >&2; exit 2; }
[[ "${INVESTIGATE_ON_TAP:-no}" =~ ^(yes|no)$ ]] || { echo "INVESTIGATE_ON_TAP must be yes or no, not '${INVESTIGATE_ON_TAP:-}'" >&2; exit 2; }
[[ "${ENABLE_SCANNER:-no}" =~ ^(yes|no)$ ]] || { echo "ENABLE_SCANNER must be yes or no, not '${ENABLE_SCANNER:-}'" >&2; exit 2; }
# The security bot reads the scanner's daily results, so it needs the scanner.
[[ "${ENABLE_SECURITY:-no}" =~ ^(yes|no)$ ]] || { echo "ENABLE_SECURITY must be yes or no, not '${ENABLE_SECURITY:-}'" >&2; exit 2; }
[[ "${SECURITY_INTERNET_REPOS:-}" =~ ^[A-Za-z0-9_.,-]*$ ]] || { echo "SECURITY_INTERNET_REPOS takes repo names separated by commas" >&2; exit 2; }
[ "${ENABLE_SECURITY:-no}" = no ] || [ "${ENABLE_SCANNER:-no}" = yes ] || { echo "ENABLE_SECURITY=yes needs ENABLE_SCANNER=yes" >&2; exit 2; }
# The AWS posture scan (Prowler) is part of the security bot and needs the read-only role from the AWS module.
[[ "${SECURITY_POSTURE:-no}" =~ ^(yes|no)$ ]] || { echo "SECURITY_POSTURE must be yes or no, not '${SECURITY_POSTURE:-}'" >&2; exit 2; }
[ "${SECURITY_POSTURE:-no}" = no ] || [ "${ENABLE_SECURITY:-no}" = yes ] || { echo "SECURITY_POSTURE=yes needs ENABLE_SECURITY=yes" >&2; exit 2; }
[ "${SECURITY_POSTURE:-no}" = no ] || [[ "${POSTURE_ROLE_ARN:-}" =~ ^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$ ]] || { echo "SECURITY_POSTURE=yes needs POSTURE_ROLE_ARN (the AWS module's posture_role_arn output)" >&2; exit 2; }
[[ "${POSTURE_REGIONS:-}" =~ ^([a-z]{2}-[a-z]+-[0-9](,[a-z]{2}-[a-z]+-[0-9])*)?$ ]] || { echo "POSTURE_REGIONS takes region names separated by commas" >&2; exit 2; }
: "${HERMES_USER:?}" "${TELEGRAM_ALLOWED_USERS:?set the owner Telegram ID}" "${NOTES_REPO:?set owner/name of the vault backup repo}"
home="/home/${HERMES_USER}"
hermes="${home}/.local/bin/hermes"

on() { ssh -o BatchMode=yes -o ConnectTimeout=20 "$host" "$@"; }
# The instance file goes ahead of the script, so the script reads its values (docs/README.md, conventions).
# printf '\n' keeps an instance file without a final newline from joining the script's first line.
with_env() { cat "$env_file"; printf '\n'; cat "$1"; }
on_with_env() { with_env "$1" | on "${2:-bash -s}"; }
as_bots() {  # as_bots <command>: run on the server as the bots' user, which has no login shell; the command goes on stdin
  printf 'cd ~ && %s\n' "$1" | on "sudo -u ${HERMES_USER} -H env XDG_RUNTIME_DIR=/run/user/\$(id -u ${HERMES_USER}) HERMES_DOCKER_BINARY=/usr/bin/podman PATH=${home}/.local/bin:/usr/local/bin:/usr/bin:/bin bash -s"
}
waiting() { printf '\nWAITING (manual step): %s\n' "$*"; exit 3; }
gateway_unit() { on "grep -lx 'User=${HERMES_USER}' /etc/systemd/system/hermes-gateway-*.service 2>/dev/null | xargs -r -n1 basename | head -n 1"; }

step_admin() {
  if on 'sudo -n true' 2>/dev/null; then echo "admin user and sudo already work"; return; fi
  ssh -o BatchMode=yes -o User=root "$host" 'set -e
    admin=opsadmin
    id "$admin" >/dev/null 2>&1 || useradd -m -s /bin/bash -G sudo "$admin"
    install -d -m 700 -o "$admin" -g "$admin" "/home/$admin/.ssh"
    install -m 600 -o "$admin" -g "$admin" /root/.ssh/authorized_keys "/home/$admin/.ssh/authorized_keys"
    tmp="$(mktemp)"; echo "$admin ALL=(ALL) NOPASSWD:ALL" > "$tmp"
    visudo -cf "$tmp" >/dev/null && install -m 440 -o root -g root "$tmp" "/etc/sudoers.d/90-$admin"; rm -f "$tmp"'
  on 'sudo -n true'
}

step_sshd() {
  on 'set -e
    printf "PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n" | sudo tee /etc/ssh/sshd_config.d/10-hardening.conf >/dev/null
    sudo sshd -t
    sudo sshd -T | grep -Ei "^(permitrootlogin|passwordauthentication|kbdinteractiveauthentication) "
    sudo systemctl reload ssh'
}

step_updates() {
  on 'set -e
    sudo apt-get update -q >/dev/null
    sudo DEBIAN_FRONTEND=noninteractive apt-get -y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold full-upgrade </dev/null >/dev/null
    printf "Unattended-Upgrade::Automatic-Reboot \"true\";\nUnattended-Upgrade::Automatic-Reboot-Time \"04:00\";\n" | sudo tee /etc/apt/apt.conf.d/52-auto-reboot >/dev/null
    apt-config dump | grep -i "Automatic-Reboot"
    [ ! -e /var/run/reboot-required ] || echo "a reboot is pending; the nightly 04:00 UTC reboot takes it"'
}

step_docker() { on 'bash -s' < generic/bootstrap/install-docker.sh; }

step_installers() {
  if on "sudo test -x ${hermes}"; then echo "Hermes is installed"; return; fi
  if [ -z "${CLAUDE_INSTALL_SHA256:-}" ] || [ -z "${HERMES_INSTALL_SHA256:-}" ]; then
    on_with_env generic/bootstrap/install-hermes.sh
    waiting "read both installers (ssh $host 'sudo less ${home}/claude-install.sh', same for hermes-install.sh), then put their sums in $env_file as CLAUDE_INSTALL_SHA256 and HERMES_INSTALL_SHA256 and rerun."
  fi
}

step_hermes() {
  on_with_env generic/bootstrap/install-hermes.sh "ACCEPT_SUBSCRIPTION_TERMS=$accept bash -s"
  [ "${HERMES_PROVIDER}" = anthropic ] && return 0  # the API provider is built in: no plugin, no terms
  on "sudo test -d ${home}/.hermes/plugins/${HERMES_PROVIDER}" \
    || waiting "check that your model provider's terms allow this use, then rerun with --accept-subscription-terms."
}

step_firewall() {
  on 'sudo install -m 755 /dev/stdin /usr/local/sbin/hermes-sandbox-firewall' < generic/bootstrap/sandbox-firewall.sh
  on 'sudo install -m 644 /dev/stdin /etc/systemd/system/hermes-sandbox-firewall.service' < generic/services/hermes-sandbox-firewall.service
  on 'sudo install -D -m 644 /dev/stdin /etc/systemd/system/docker.service.d/hermes-sandbox-firewall.conf' < generic/services/hermes-sandbox-firewall-docker.conf
  on "set -e
    echo 'HERMES_BOT_USERS=\"${HERMES_USER}\"' | sudo tee /etc/hermes-sandbox-firewall.env >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl enable -q hermes-sandbox-firewall
    sudo systemctl restart hermes-sandbox-firewall docker
    sudo iptables -t mangle -S PREROUTING | grep -c HERMES-SANDBOX"
}

step_telegram_config() {
  as_bots "hermes config set TELEGRAM_ALLOWED_USERS ${TELEGRAM_ALLOWED_USERS} >/dev/null \
    && hermes config set unauthorized_dm_behavior ignore >/dev/null \
    && hermes config set gateway.auto_multiplex_migration false >/dev/null"
}

step_gateway() {
  local unit uid range
  # The tool servers' log folders first: the gateway's sandbox lists them as writable only if they exist when it starts.
  # On a gateway that already runs, this reports that a restart is needed (and never restarts it).
  with_env generic/bootstrap/gateway-logdirs.sh | on 'sudo bash -s'
  # The unit comes from the script's own template: nothing in the bots' home runs as root (they can rewrite it).
  on "HERMES_USER=${HERMES_USER} bash -s" < generic/bootstrap/gateway-refresh.sh
  unit="$(gateway_unit)"; unit="${unit%.service}"
  [ -n "$unit" ] || { echo "no hermes-gateway-* unit after the install" >&2; exit 1; }
  # The server is the source of truth for the IDs; an instance file that disagrees is out of date.
  uid="$(on "id -u ${HERMES_USER}")"
  range="$(on "awk -F: '\$1==\"${HERMES_USER}\" {print \$2\"-\"\$2+\$3-1}' /etc/subuid")"
  if [ -n "${HERMES_UID:-}" ] && { [ "$HERMES_UID" != "$uid" ] || [ "${HERMES_SUBUID_RANGE:-}" != "$range" ]; }; then
    echo "note: the server has HERMES_UID=$uid HERMES_SUBUID_RANGE=$range; update $env_file"
  fi
  HERMES_USER="$HERMES_USER" HERMES_UID="$uid" HERMES_SUBUID_RANGE="$range" envsubst "\${HERMES_USER} \${HERMES_UID} \${HERMES_SUBUID_RANGE}" \
    < generic/services/hermes-bot-user.conf.template | on "sudo install -D -m 644 /dev/stdin /etc/systemd/system/${unit}.service.d/bot-user.conf"
  HERMES_UID="$uid" envsubst "\${HERMES_UID}" < generic/services/hermes-gateway-hardening.conf.template \
    | on "sudo install -D -m 644 /dev/stdin /etc/systemd/system/${unit}.service.d/hardening.conf"
  printf '[Service]\nMemoryMax=1400M\n' | on "sudo install -D -m 644 /dev/stdin /etc/systemd/system/${unit}.service.d/memory.conf"
  on 'sudo systemctl daemon-reload'
}

step_notes() {
  COPYFILE_DISABLE=1 tar -C generic -cf - lib notes services bootstrap/notes-setup.sh \
    | on "d=\$(mktemp -d) && tar -C \"\$d\" -xf - && sudo NOTES_SRC=\"\$d\" NOTES_BOT_USER=${HERMES_USER} bash \"\$d/bootstrap/notes-setup.sh\" ${NOTES_REPO} chief; rc=\$?; rm -r \"\$d\"; exit \$rc"
  as_bots "hermes config set terminal.docker_volumes '[\"/srv/hermes-notes/vault:/vault:ro\",\"/srv/hermes-notes/inbox/chief:/inbox\"]' >/dev/null \
    && hermes config set terminal.docker_forward_env '[\"OBSIDIAN_VAULT_PATH\"]' >/dev/null \
    && hermes config set memory.write_approval true >/dev/null \
    && touch ~/.hermes/.env && chmod 600 ~/.hermes/.env \
    && { grep -qx OBSIDIAN_VAULT_PATH=/vault ~/.hermes/.env || echo OBSIDIAN_VAULT_PATH=/vault >> ~/.hermes/.env; }"
}

step_tools() {
  local kind kinds=(aws)
  [ "${ENABLE_GITHUB:-yes}" = yes ] && kinds+=(github)
  [ "${ENABLE_VAULT_SEARCH:-yes}" = yes ] && kinds+=(vault)
  for kind in "${kinds[@]}"; do
    rsync -a --delete --delete-excluded --exclude __pycache__ --exclude /terraform/ generic/ "$host:$kind-tools-src/"
    on "chmod -R go= ~/$kind-tools-src"
  done
  on "sudo AWS_TOOLS_SRC=\$HOME/aws-tools-src AWS_ACCOUNT_ID=${AWS_ACCOUNT_ID:?} AWS_TOOLS_NAME_PREFIX=${AWS_TOOLS_NAME_PREFIX:?} AWS_TOOLS_PORT=${AWS_TOOLS_PORT:?} AWS_TOOLS_BUDGETS=${AWS_TOOLS_BUDGETS:-} AWS_TOOLS_QUEUE_URL=${AWS_TOOLS_QUEUE_URL:-} MASK_IDENTIFIERS=${MASK_IDENTIFIERS:-no} bash \$HOME/aws-tools-src/bootstrap/aws-tools-setup.sh"
  [[ " ${kinds[*]} " == *" github "* ]] && on "sudo GITHUB_TOOLS_SRC=\$HOME/github-tools-src GITHUB_TOOLS_PORT=${GITHUB_TOOLS_PORT:?} GITHUB_TOOLS_AUTHORS='${GITHUB_TOOLS_AUTHORS:?}' GITHUB_TOOLS_REPOS=${GITHUB_TOOLS_REPOS:?} MASK_IDENTIFIERS=${MASK_IDENTIFIERS:-no} bash \$HOME/github-tools-src/bootstrap/github-tools-setup.sh"
  [[ " ${kinds[*]} " == *" vault "* ]] && on "sudo VAULT_TOOLS_SRC=\$HOME/vault-tools-src bash \$HOME/vault-tools-src/bootstrap/vault-tools-setup.sh"
  # The tool servers keep the code they started with, and the gateway lists their tools once, at its own start:
  # a new tool stays invisible to the bots until both restart. try-restart leaves a service that is not running alone.
  local units=(hermes-aws-tools) pairs=("hermes-aws-tools:${AWS_TOOLS_PORT:?}")
  [[ " ${kinds[*]} " == *" github "* ]] && { units+=(hermes-github-tools); pairs+=("hermes-github-tools:${GITHUB_TOOLS_PORT:?}"); }
  on "sudo systemctl try-restart ${units[*]}"
  # The gateway reads the servers' tool lists as it starts, so wait until every restarted server listens (up to 30 s each).
  on "for pair in ${pairs[*]}; do unit=\${pair%:*}; port=\${pair#*:}; systemctl is-active -q \$unit || continue; for _ in \$(seq 30); do ss -ltn \"sport = :\$port\" | grep -q LISTEN && continue 2; sleep 1; done; echo \"warning: nothing listens on port \$port after 30 s; the gateway may start without those tools\" >&2; done; if systemctl cat hermes-gateway.service >/dev/null 2>&1; then sudo systemctl try-restart hermes-gateway.service; fi"
  return 0
}

step_chief_config() {
  on "HERMES_USER=${HERMES_USER} AWS_TOOLS_PORT=${AWS_TOOLS_PORT} GITHUB_TOOLS_PORT=${GITHUB_TOOLS_PORT} ENABLE_GITHUB=${ENABLE_GITHUB:-yes} ENABLE_VAULT_SEARCH=${ENABLE_VAULT_SEARCH:-yes} MASK_IDENTIFIERS=${MASK_IDENTIFIERS:-no} bash -s" < generic/bootstrap/chief-config.sh
}

step_tailscale() {
  local addr
  addr="$(ssh -G "$host" | awk '$1=="hostname" {print $2}')"
  # Done means: on the tailnet, key expiry off (else a lockout once port 22 is closed), and the alias on a 100.64.0.0/10 address.
  if on 'bash -s' < generic/bootstrap/tailscale-key-expiry.sh 2>/dev/null | grep -q '^self .*KeyExpiry: none (disabled)' \
    && awk -F. -v a="$addr" 'BEGIN { split(a, o, "."); exit !(o[1] == 100 && o[2] >= 64 && o[2] <= 127) }'; then
    echo "the server is on the tailnet, its key does not expire, and $host points at $addr"; return
  fi
  waiting "in a real terminal: ssh -o ServerAliveInterval=15 $host 'TS_HOSTNAME=${TS_HOSTNAME:-<name>} bash -s' < generic/bootstrap/install-tailscale.sh, open the login link, then follow docs/setup/01-hardening.md step 5 (plain SSH over the tailnet, not Tailscale SSH: disable key expiry, point the alias at the tailnet address, close port 22) and rerun."
}

step_tailscale_socket() {
  on 'sudo install -D -m 644 /dev/stdin /etc/systemd/system/tailscaled.service.d/hermes-socket.conf' < generic/services/tailscaled-socket.conf
  on "set -e
    getent group tailscale-local >/dev/null || sudo groupadd --system tailscale-local
    sudo usermod -aG tailscale-local \$(id -un)
    sudo systemctl daemon-reload
    sudo chgrp tailscale-local /run/tailscale && sudo chmod 0750 /run/tailscale
    stat -c '%a %G' /run/tailscale"
}

step_claude_login() {  # the model's credentials: the subscription login, or an API key
  if [ "${HERMES_PROVIDER}" = anthropic ]; then
    on "sudo grep -q '^ANTHROPIC_API_KEY=.' ${home}/.hermes/.env" && { echo "the Anthropic API key is placed"; return; }
    waiting "in a real terminal: bash generic/bootstrap/set-secret.sh $host ${HERMES_USER} ANTHROPIC_API_KEY, then rerun."
  fi
  on "sudo test -s ${CLAUDE_BOTS_DIR}/.credentials.json" && { echo "the bots' Claude login is there"; return; }
  waiting "in a real terminal (not logged): ssh -t $host 'cd / && sudo -u ${HERMES_USER} -H env PATH=${home}/.local/bin:/usr/bin:/bin CLAUDE_CONFIG_DIR=${CLAUDE_BOTS_DIR} claude auth login', then rerun."
}

step_telegram_token() {
  on "sudo grep -q '^TELEGRAM_BOT_TOKEN=.' ${home}/.hermes/.env" && { echo "the bot's Telegram token is placed"; return; }
  waiting "create the bot in BotFather (docs/setup/03-telegram-gateway.md steps 1 and 2), then in a real terminal: bash generic/bootstrap/set-secret.sh $host ${HERMES_USER} TELEGRAM_BOT_TOKEN, and rerun."
}

# hermes-gateway.service is an alias for the real hermes-gateway-<hash> unit, and systemd refuses to enable an alias.
# shellcheck disable=SC2016  # the $ expands on the server
step_start_gateway() { on 'unit=$(systemctl show -p Id --value hermes-gateway.service) && sudo systemctl enable -q --now "$unit" && systemctl is-active "$unit"'; }

step_jobs() {
  local chat="${TELEGRAM_ALLOWED_USERS%%,*}"  # reports go to the first allowed user
  local converge=no; [ "${CONVERGE:-no}" = yes ] && converge=converge
  on "bash -s ${chat} '${DIGEST_SCHEDULE:?}' ${DIGEST_TIMEZONE:?} ${HERMES_USER} ${converge}" < generic/bootstrap/infra-digest-setup.sh
  on "bash -s ${chat} ${DIGEST_TIMEZONE} ${HERMES_USER} ${ENABLE_GITHUB:-yes} ${converge} ${INVESTIGATE_ON_TAP:-no}" < generic/bootstrap/chief-setup.sh
}

step_scanner() {
  if [ "${ENABLE_SCANNER:-no}" != yes ]; then echo "ENABLE_SCANNER=no: the scanner is not installed"; return 0; fi
  local chat="${TELEGRAM_ALLOWED_USERS%%,*}" repo repos=()
  on 'test -d /srv/hermes-coder/mirrors' || waiting "the scanner reads the coder's mirrors: set up the coder first (docs/setup/15-coder.md), then rerun."
  IFS=, read -r -a entries <<<"${CODER_REPOS:?set CODER_REPOS, the repos the scanner scans}"
  for repo in "${entries[@]}"; do repos+=("${repo##*/}"); done
  COPYFILE_DISABLE=1 tar -C generic -cf - lib scanner scripts/chief-scan.py services bootstrap/scanner-setup.sh bootstrap/cron-job.sh bootstrap/owner-put.sh \
    | on "d=\$(mktemp -d) && tar -C \"\$d\" -xf - && sudo CONVERGE=${CONVERGE:-no} SCANNER_SRC=\"\$d\" NOTES_BOT_USER=${HERMES_USER} bash \"\$d/bootstrap/scanner-setup.sh\" ${chat} ${DIGEST_TIMEZONE} ${repos[*]}; rc=\$?; rm -r \"\$d\"; exit \$rc"
}

step_security() {
  if [ "${ENABLE_SECURITY:-no}" != yes ]; then echo "ENABLE_SECURITY=no: the security bot is not installed"; return 0; fi
  local chat="${TELEGRAM_ALLOWED_USERS%%,*}"
  COPYFILE_DISABLE=1 tar -C generic -cf - lib security scripts/security-daily.py profiles/security vault-tools/requirements.txt bootstrap/security-setup.sh bootstrap/cron-job.sh \
    | on "d=\$(mktemp -d) && tar -C \"\$d\" -xf - && chmod -R go-w \"\$d\" && sudo CONVERGE=${CONVERGE:-no} SECURITY_SRC=\"\$d\" NOTES_BOT_USER=${HERMES_USER} CLAUDE_BOTS_DIR=${CLAUDE_BOTS_DIR} HERMES_PROVIDER=${HERMES_PROVIDER} bash \"\$d/bootstrap/security-setup.sh\" ${chat} ${DIGEST_TIMEZONE} '${SECURITY_INTERNET_REPOS:-}'; rc=\$?; rm -r \"\$d\"; exit \$rc"
}

step_security_token() {  # the bot's own Telegram bot, made in BotFather: a second token, kept in its profile
  if [ "${ENABLE_SECURITY:-no}" != yes ]; then echo "ENABLE_SECURITY=no: no token needed"; return 0; fi
  on "sudo grep -q '^TELEGRAM_BOT_TOKEN=.' ${home}/.hermes/profiles/security/.env" && { echo "the security bot's Telegram token is placed"; return; }
  waiting "create a second bot in BotFather (docs/setup/25-security-bot.md step 2), then in a real terminal: bash generic/bootstrap/set-secret.sh $host ${HERMES_USER} TELEGRAM_BOT_TOKEN security, and rerun."
}

step_posture() {
  if [ "${SECURITY_POSTURE:-no}" != yes ]; then echo "SECURITY_POSTURE=no: the AWS posture scan is not installed"; return 0; fi
  COPYFILE_DISABLE=1 tar -C generic -cf - security/posture_run.py security/posture_parse.py security/posture-requirements.txt services/hermes-posture-egress.service services/hermes-posture-scan.service services/hermes-posture.timer bootstrap/posture-setup.sh bootstrap/posture-egress.sh \
    | on "d=\$(mktemp -d) && tar -C \"\$d\" -xf - && chmod -R go-w \"\$d\" && sudo POSTURE_SRC=\"\$d\" NOTES_BOT_USER=${HERMES_USER} POSTURE_ACCOUNT_ID=${AWS_ACCOUNT_ID:?} POSTURE_ROLE_ARN=${POSTURE_ROLE_ARN} POSTURE_REGIONS=${POSTURE_REGIONS:-eu-central-1} bash \"\$d/bootstrap/posture-setup.sh\"; rc=\$?; rm -r \"\$d\"; exit \$rc"
}

step_posture_key() {  # the runner's access key: made by the owner in a real terminal, so no secret passes through here
  if [ "${SECURITY_POSTURE:-no}" != yes ]; then echo "SECURITY_POSTURE=no: no key needed"; return 0; fi
  on "sudo grep -q '^aws_access_key_id=.' /etc/hermes-posture/credentials" && { echo "the posture runner's key is placed"; return; }
  waiting "apply the AWS module with enable_security_posture=true (plan first, docs/setup/20-aws-terraform.md), then in a real terminal: bash generic/bootstrap/posture-key.sh $host <aws-profile> <posture_user output>, and rerun."
}

step_check() { with_env generic/bootstrap/install-check.sh | on 'EXPECT_GATEWAY=running bash -s'; }

# What this run changed on the server, printed however it ends: a rerun on a finished server must print "none".
fingerprint() { with_env generic/bootstrap/state-fingerprint.sh | on 'sudo -n bash -s' 2>/dev/null | sort -k2 || true; }
before="$(mktemp)"; after="$(mktemp)"
fingerprint >"$before"
report() {
  local rc=$? changed
  fingerprint >"$after"
  # diff exits 1 when the files differ; under set -e and pipefail that would end the trap early.
  # Every value is one word (a hash, maybe with sha256sum's leading backslash, mode:owner:group, or a link target).
  changed="$(diff "$before" "$after" | sed -n 's/^[<>] [^ ]*  //p' | sed 's/ (link)$//' | sort -u || true)"
  if [ ! -s "$after" ]; then echo; echo "== changes on the server: unknown (could not read the server)"
  elif [ ! -s "$before" ]; then echo; echo "== changes on the server: a first run (nothing to compare with)"
  elif [ -z "$changed" ]; then echo; echo "== changes on the server: none"
  else echo; echo "== changes on the server: $(wc -l <<<"$changed" | tr -d ' ') files"; head -n 30 <<<"$changed"; fi
  rm -f "$before" "$after"
  exit "$rc"
}
trap report EXIT

for row in "${STEPS[@]}"; do
  IFS='|' read -r id kind doc <<<"$row"
  if [[ "$skip" == *",$id,"* ]]; then printf '\n== %s: skipped\n' "$id"; continue; fi
  printf '\n== %s (%s, docs/setup/%s)\n' "$id" "$kind" "$doc"
  "step_${id//-/_}"
done
cat <<EOF

DONE: chief runs. The rest needs the owner's accounts; docs/setup/ORDER.md lists it in order:
the approver bot, the vault backup key, the AWS IAM user and its key, the GitHub token (when ENABLE_GITHUB=yes), the alarm queue and relay,
SOUL.md, the coder (optional) and the server's backups.
EOF
