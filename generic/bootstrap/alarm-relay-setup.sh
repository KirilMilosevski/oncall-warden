#!/usr/bin/env bash
# Connects the alarm relay in hermes-aws-tools to the bot's chat. Run as the sudo user on the
# server after the alarm queue exists. Safe to run again.
#   ssh <host> 'bash -s' < generic/bootstrap/alarm-relay-setup.sh <queue-url> <telegram-chat-id> [bot-user]
# It generates the webhook secret on the server and writes it to tools.env (HERMES_WEBHOOK_SECRET,
# root:aws-collector 640) and the default profile's .env (WEBHOOK_SECRET, bots 600). It never
# prints the secret. The webhook listens on loopback only; its route posts the relay's text to
# the bot's Telegram chat without a model turn and mirrors it into that chat's session, so a
# reply of "investigate" has the alarm as context.
set -euo pipefail
queue="${1:?queue url}"; chat="${2:?telegram chat id}"; user="${3:-bots}"
port=8644; route=alarms
[[ "$queue" =~ ^https://sqs\.[a-z0-9-]+\.amazonaws\.com/[0-9]{12}/[A-Za-z0-9_-]+$ ]] || { echo "bad queue url" >&2; exit 2; }
[[ "$chat" =~ ^-?[0-9]+$ && "$user" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "bad chat id or user" >&2; exit 2; }
etc=/etc/hermes-aws-tools; home="$(getent passwd "$user" | cut -d: -f6)"; denv="$home/.hermes/.env"
sudo test -d "$home/.hermes" || { echo "no default profile for $user" >&2; exit 1; }
value() { sudo grep "^$2=" "$1" | cut -d= -f2- || true; }

# tools.env: set KEY=VALUE through a temp file in its 750 folder, keeping every other line.
set_tools() {
  printf '%s=%s\n' "$1" "$2" | sudo bash -c "set -eu; umask 027
    t=\$(mktemp $etc/tools.env.XXXXXX); trap 'rm -f \"\$t\"' EXIT
    rc=0; grep -v '^$1=' $etc/tools.env > \"\$t\" || rc=\$?; [ \"\$rc\" -le 1 ] || exit \"\$rc\"
    cat >> \"\$t\"; chown root:aws-collector \"\$t\"; chmod 640 \"\$t\"; mv \"\$t\" $etc/tools.env"
}

[ -n "$(value "$etc/tools.env" HERMES_WEBHOOK_SECRET)" ] || set_tools HERMES_WEBHOOK_SECRET "$(openssl rand -hex 32)"
set_tools AWS_TOOLS_QUEUE_URL "$queue"
set_tools HERMES_WEBHOOK_URL "http://127.0.0.1:$port/webhooks/$route"

if [ "$(value "$etc/tools.env" HERMES_WEBHOOK_SECRET | sha256sum)" != "$(value "$denv" WEBHOOK_SECRET | sha256sum)" ]; then
  value "$etc/tools.env" HERMES_WEBHOOK_SECRET | sudo -u "$user" bash -c "set -eu; umask 077; env='$denv'
    t=\$(mktemp \"\$env.XXXXXX\"); trap 'rm -f \"\$t\"' EXIT
    rc=0; grep -v '^WEBHOOK_SECRET=' \"\$env\" > \"\$t\" || rc=\$?
    [ \"\$rc\" -le 1 ] || { echo \"cannot read \$env, nothing changed\" >&2; exit \"\$rc\"; }
    printf 'WEBHOOK_SECRET=%s\n' \"\$(cat)\" >> \"\$t\"; mv \"\$t\" \"\$env\""
  echo "copied the webhook secret to $denv"
fi
[ "$(value "$etc/tools.env" HERMES_WEBHOOK_SECRET | sha256sum)" = "$(value "$denv" WEBHOOK_SECRET | sha256sum)" ] \
  || { echo "webhook secret copies differ" >&2; exit 1; }

# The webhook platform and its route belong to the default profile; a route with no profile key is
# served at /webhooks/<route>. Without host it binds every interface. config set parses values as YAML, so the route
# is written as one JSON value: the chat id stays a string and the prompt stays "{text}". enabled
# is set last, so a failed step never leaves a listener without its loopback host.
route_json="{\"deliver\":\"telegram\",\"deliver_extra\":{\"chat_id\":\"$chat\"},\"deliver_only\":true,\"mirror_to_session\":true,\"prompt\":\"{text}\"}"
sudo -u "$user" -H env PATH="$home/.local/bin:/usr/local/bin:/usr/bin:/bin" bash -c "cd ~ && set -e
  hermes -p default config set platforms.webhook.extra.host 127.0.0.1
  hermes -p default config set platforms.webhook.extra.port $port
  hermes -p default config set platforms.webhook.extra.routes.$route '$route_json'
  hermes -p default config set platforms.webhook.enabled true
" </dev/null >/dev/null
# Read back what YAML made of the values: the host, a quoted chat id and the literal prompt.
# ruamel may quote the chat id with either quote style.
sudo grep -A30 '^  webhook:' "$home/.hermes/config.yaml" \
  | grep -qzE "host: 127\.0\.0\.1.*chat_id: [\"']${chat}[\"'].*prompt: '\{text\}'" \
  || { echo "webhook config did not read back as expected; check $home/.hermes/config.yaml" >&2; exit 1; }
echo "webhook route $route on 127.0.0.1:$port; restart the gateway and hermes-aws-tools"
