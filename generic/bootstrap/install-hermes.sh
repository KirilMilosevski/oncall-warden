#!/usr/bin/env bash
# Install Hermes Agent for the bots' user (docs/setup/04-separate-users.md): a user with no login shell, no sudo
# and no docker group, its rootless Podman sandbox, Claude Code CLI, Hermes and the claude-subscription-directsdk
# plugin. Values come from the instance file, sent ahead of the script on stdin.
# Run as the admin user, in passes, so no downloaded installer runs unread:
#   1. cat instances/<name>/<name>.env generic/bootstrap/install-hermes.sh | ssh <host> 'bash -s'
#      Creates the user, downloads both installers into its home, prints their SHA-256 and stops.
#   2. Read them (ssh <host> 'sudo less /home/<user>/claude-install.sh', same for hermes-install.sh),
#      then pass the sums inside the remote command (ssh does not forward the Mac's variables):
#      cat <env> generic/bootstrap/install-hermes.sh | ssh <host> 'CLAUDE_INSTALL_SHA256=<sum> HERMES_INSTALL_SHA256=<sum> bash -s'
#      Installs both and sets the sandbox config, then stops before the plugin.
#   3. After reading docs/decisions.md (Bots and models), the same with the plugin gate open:
#      cat <env> generic/bootstrap/install-hermes.sh | ssh <host> 'ACCEPT_SUBSCRIPTION_TERMS=yes bash -s'
#      Installs the plugin and sets the models.
# Every value comes from the instance file: its plain assignments run first, so an environment
# variable of the same name is overridden. Reruns after a finished install skip passes 1 and 2.
# The owner's Claude login is a manual, interactive step afterwards (printed at the end).
set -euo pipefail

: "${HERMES_USER:?set in the instance file}"
: "${CLAUDE_BOTS_DIR:?set in the instance file}"
: "${HERMES_PROVIDER:?set in the instance file}"
: "${HERMES_CHAT_MODEL:?set in the instance file}"
: "${HERMES_CRON_MODEL:?set in the instance file}"
: "${CONTAINER_MEMORY_MB:?set in the instance file}"
: "${CONTAINER_DISK_MB:?set in the instance file}"
provider="${HERMES_PROVIDER}"
home="/home/${HERMES_USER}"
hermes="${home}/.local/bin/hermes"
image=docker.io/nousresearch/hermes-sandbox:desktop

echo "== rootless Podman, and libatomic1 (Hermes' Node.js needs it, and ${HERMES_USER} cannot sudo)"
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
  podman uidmap slirp4netns crun catatonit libatomic1 </dev/null >/dev/null

echo "== user ${HERMES_USER}: no login shell, no password, no sudo, no docker group; lingers"
id "${HERMES_USER}" >/dev/null 2>&1 || sudo useradd --create-home --shell /usr/sbin/nologin --user-group "${HERMES_USER}"
sudo loginctl enable-linger "${HERMES_USER}"
uid="$(id -u "${HERMES_USER}")"
for _ in $(seq 30); do [ -d "/run/user/${uid}" ] && break; sleep 1; done
id "${HERMES_USER}"
sudo passwd -S "${HERMES_USER}"
grep "^${HERMES_USER}:" /etc/subuid
# </dev/null everywhere: the script itself arrives on stdin, and a child that reads stdin would eat the rest of it.
# The user has no login shell, so commands run through env with its runtime folder and Podman as the backend.
as_user() {
  sudo -u "${HERMES_USER}" -H env XDG_RUNTIME_DIR="/run/user/${uid}" HERMES_DOCKER_BINARY=/usr/bin/podman \
    PATH="${home}/.local/bin:/usr/local/bin:/usr/bin:/bin" bash -c "cd ~ && $1" </dev/null
}

if ! sudo test -x "${hermes}"; then
  # Fetched on every install, so a rebuild with the sums already in the instance file checks fresh copies.
  echo "== download installers"
  sudo -u "${HERMES_USER}" curl -fsSL -o "${home}/claude-install.sh" https://claude.ai/install.sh
  sudo -u "${HERMES_USER}" curl -fsSL -o "${home}/hermes-install.sh" https://hermes-agent.nousresearch.com/install.sh
  if [ -z "${CLAUDE_INSTALL_SHA256:-}" ] || [ -z "${HERMES_INSTALL_SHA256:-}" ]; then
    sudo sha256sum "${home}/claude-install.sh" "${home}/hermes-install.sh"
    echo "== not run: read both files, then rerun with CLAUDE_INSTALL_SHA256 and HERMES_INSTALL_SHA256 set"
    exit 0
  fi
  echo "== installers unchanged since review"
  echo "${CLAUDE_INSTALL_SHA256}  ${home}/claude-install.sh" | sudo sha256sum -c -
  echo "${HERMES_INSTALL_SHA256}  ${home}/hermes-install.sh" | sudo sha256sum -c -

  echo "== Claude Code CLI (native installer, into ~/.local/bin)"
  as_user "bash ${home}/claude-install.sh ${CLAUDE_VERSION:-}"

  echo "== Hermes Agent: no browser, no computer use, no setup wizard"
  as_user "bash ${home}/hermes-install.sh --skip-browser --skip-computer-use --skip-setup ${HERMES_COMMIT:+--commit ${HERMES_COMMIT}}"
fi
as_user "${home}/.local/bin/claude --version && ${hermes} --version | head -n 1"

echo "== sandbox: the docker backend run by rootless Podman, resource caps, no borrowed logins"
# Podman refuses a short image name rather than guess a registry.
as_user "podman image exists ${image} || podman pull -q ${image}"
as_user "${hermes} config set terminal.backend docker \
  && ${hermes} config set terminal.docker_image ${image} \
  && ${hermes} config set terminal.container_memory ${CONTAINER_MEMORY_MB} \
  && ${hermes} config set terminal.container_disk ${CONTAINER_DISK_MB} \
  && ${hermes} config set auth.adopt_external_logins false"

# The login folder and its settings come first: Claude Code is installed on both model paths.
as_user "install -d -m 700 '${CLAUDE_BOTS_DIR}'"
# A pinned Claude Code must not update itself: every claude run with this login folder reads its settings.json.
if [ -n "${CLAUDE_VERSION:-}" ]; then
  as_user "f='${CLAUDE_BOTS_DIR}/settings.json'; [ -f \"\$f\" ] || printf '%s\n' '{\"env\":{\"DISABLE_AUTOUPDATER\":\"1\"}}' >\"\$f\"; \
    grep -q '\"DISABLE_AUTOUPDATER\": *\"1\"' \"\$f\" || { echo \"\$f exists without DISABLE_AUTOUPDATER: add it to its env\" >&2; exit 1; }"
fi

if [ "$provider" = anthropic ]; then
  # Hermes' built-in Anthropic API provider: pay per token, no plugin. It reads
  # ANTHROPIC_API_KEY from the profile's .env, which the owner places with set-secret.sh.
  echo "== Anthropic API (built in), models"
  # The API takes model ids, not the plugin's short names: a bare sonnet would install fine and fail every chat.
  [[ "$HERMES_CHAT_MODEL" == claude-* && "$HERMES_CRON_MODEL" == claude-* ]] \
    || { echo "with HERMES_PROVIDER=anthropic, HERMES_CHAT_MODEL and HERMES_CRON_MODEL are API ids (claude-...)" >&2; exit 2; }
  as_user "${hermes} config set model.provider anthropic \
    && ${hermes} config set model.default ${HERMES_CHAT_MODEL} \
    && ${hermes} config set cron.model_provider anthropic \
    && ${hermes} config set cron.model ${HERMES_CRON_MODEL}"
  sudo -u "${HERMES_USER}" rm -f "${home}/claude-install.sh" "${home}/hermes-install.sh"
  echo "== next: the owner places the key: bash generic/bootstrap/set-secret.sh <host> ${HERMES_USER} ANTHROPIC_API_KEY"
  exit 0
fi

if [ "${ACCEPT_SUBSCRIPTION_TERMS:-}" != yes ]; then
  echo "== stopping before the plugin: rerun with ACCEPT_SUBSCRIPTION_TERMS=yes once you have checked that your model provider's terms allow this use"
  exit 0
fi

echo "== plugin (pinned by the Hermes catalog), login folder, models"
# plugins list also shows bundled plugins that are not enabled, so test the install folder instead.
as_user "test -d ${home}/.hermes/plugins/${provider} || ${hermes} plugins install claude-subscription-directsdk"
as_user "${hermes} plugins list | grep -i claude"
as_user "${hermes} config set plugins.entries.${provider}.settings.claude_config_dir '${CLAUDE_BOTS_DIR}' \
  && ${hermes} config set model.provider ${provider} \
  && ${hermes} config set model.default ${HERMES_CHAT_MODEL} \
  && ${hermes} config set cron.model_provider ${provider} \
  && ${hermes} config set cron.model ${HERMES_CRON_MODEL} \
  && ${hermes} config set providers.${provider}.stale_timeout_seconds 900 \
  && ${hermes} config set model.context_length 400000"
sudo -u "${HERMES_USER}" rm -f "${home}/claude-install.sh" "${home}/hermes-install.sh"

echo "== next: the owner logs in, in an interactive terminal (not logged):"
echo "   ssh -t <host> 'cd / && sudo -u ${HERMES_USER} -H env PATH=${home}/.local/bin:/usr/bin:/bin CLAUDE_CONFIG_DIR=${CLAUDE_BOTS_DIR} claude auth login'"
