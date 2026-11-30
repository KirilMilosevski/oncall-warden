#!/usr/bin/env bash
# Sets the bot's tools on the default profile: the AWS MCP server, plus GitHub and vault search unless
# ENABLE_GITHUB or ENABLE_VAULT_SEARCH is no, the toolsets it may
# use, and a sandbox with no network. Safe to run again: every key is set to the same value. Run as the
# sudo user on the server, with the instance file's HERMES_USER, AWS_TOOLS_PORT and GITHUB_TOOLS_PORT:
#   ssh <host> 'HERMES_USER=<user> AWS_TOOLS_PORT=<port> GITHUB_TOOLS_PORT=<port> bash -s' < generic/bootstrap/chief-config.sh
# The bearer tokens stay literal ${...} references that Hermes resolves from the profile's .env.
set -euo pipefail
github="${ENABLE_GITHUB:-yes}"; vault="${ENABLE_VAULT_SEARCH:-yes}"
[[ "$github" =~ ^(yes|no)$ && "$vault" =~ ^(yes|no)$ ]] || { echo "ENABLE_GITHUB and ENABLE_VAULT_SEARCH take yes or no" >&2; exit 2; }
[[ "${MASK_IDENTIFIERS:-no}" =~ ^(yes|no)$ ]] || { echo "MASK_IDENTIFIERS must be yes or no" >&2; exit 2; }
mask_ids=0; [ "${MASK_IDENTIFIERS:-no}" = yes ] && mask_ids=1
user="${HERMES_USER:?}"; aws_port="${AWS_TOOLS_PORT:?}"; gh_port="${GITHUB_TOOLS_PORT:-47322}"
[[ "$user" =~ ^[a-z][a-z0-9_-]*$ && "$aws_port" =~ ^[0-9]+$ && "$gh_port" =~ ^[0-9]+$ ]] \
  || { echo "bad user or port" >&2; exit 2; }
home="$(getent passwd "$user" | cut -d: -f6)"
sudo test -f "$home/.hermes/config.yaml" || { echo "no default profile for $user" >&2; exit 1; }

hermes_as() { sudo -u "$user" -H env PATH="$home/.local/bin:/usr/local/bin:/usr/bin:/bin" \
  bash -c 'cd ~ && "$@"' _ "$@" </dev/null; }
# config set parses each value as YAML, so lists and the MCP entries go in as one flow or JSON value.
set_key() { hermes_as hermes config set "$1" "$2" >/dev/null; }

# Alarms, logs and PR text are written by others, so the bot keeps only the toolsets its job needs:
# a sandboxed terminal and file tools for the vault and its inbox, and nothing that reaches the internet
# or schedules work. A platform without a platform_toolsets row (cron, the API server) would otherwise
# get its defaults, so every other toolset is disabled too. Check with: hermes tools list --platform <p>
tools='[terminal, file, todo, clarify, memory, session_search]'
set_key platform_toolsets.telegram "$tools"
set_key platform_toolsets.cli "$tools"
set_key platform_toolsets.cron '[todo]'
set_key agent.disabled_toolsets '[web, search, browser, code_execution, delegation, vision, video, image_gen, video_gen, x_search, tts, stt, skills, kanban, context_engine, connections, cronjob, yuanbao, computer_use, a2a]'
# Bot Mode would add message_agent to Bot Chat sessions whatever the toolsets say.
set_key agent.bot_mode_protocol false
# --network=none: a command the model runs cannot send what the tools returned anywhere.
set_key terminal.docker_network false

mcp() { printf '{"url":"http://127.0.0.1:%s/mcp","headers":{"Authorization":"Bearer ${%s}"},"timeout":60,"connect_timeout":15,"tools":{"resources":false,"prompts":false}}' "$1" "$2"; }
[ "$github" = yes ] && set_key mcp_servers.github "$(mcp "$gh_port" GITHUB_TOOLS_BEARER)"
set_key mcp_servers.aws "$(mcp "$aws_port" AWS_TOOLS_TOKEN)"
# The vault search runs as this user over stdio; the bot has no other view of the vault's reviewed notes.
[ "$vault" = yes ] && set_key mcp_servers.vault '{"command":"/usr/local/lib/hermes-vault-tools/venv/bin/python","args":["-I","/usr/local/lib/hermes-vault-tools/vault_tools.py"],"env":{"VAULT_TOOLS_DIR":"/srv/hermes-notes/vault","HERMES_MASK_IDENTIFIERS":"'"$mask_ids"'"},"timeout":30,"connect_timeout":30,"tools":{"include":["vault_search"],"resources":false,"prompts":false}}'
# Guardrails that do not depend on the model behaving: a stranger's message gets silence (the default replies with a
# pairing code, which tells a stranger the bot exists), and one conversation stops after 25 model turns.
set_key unauthorized_dm_behavior ignore
set_key agent.max_turns 25
# Group chats: answer only an @mention, a reply or /command@bot.
set_key telegram.require_mention true
set_key telegram.exclusive_bot_mentions true
# Telegram fetches a preview of any URL in a reply, with no click: a reply could carry tool output
# to a host in a link. With previews off, a link is only text the owner sees.
set_key platforms.telegram.extra.disable_link_previews true

bearers=(AWS_TOOLS_TOKEN); [ "$github" = yes ] && bearers+=(GITHUB_TOOLS_BEARER)
for key in "${bearers[@]}"; do
  sudo grep -qF "Bearer \${$key}" "$home/.hermes/config.yaml" \
    || { echo "the $key bearer did not stay a literal reference; check $home/.hermes/config.yaml" >&2; exit 1; }
done
hermes_as hermes tools list --platform telegram | grep -E '^  ✓|^  [a-z]+ +(all tools|\[include)'
