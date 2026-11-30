#!/usr/bin/env bash
# Installs the chief bot's GitHub tools and their user. Safe to run again. Run as root on the server
# with GITHUB_TOOLS_SRC set to a copy of the repo's generic/ folder in the sudo user's own 700 folder.
# It creates no secrets: github-tools-key.sh writes /etc/hermes-github-tools/token, and
# aws-tools-token.sh with kind github adds the bearer token to tools.env.
set -euo pipefail
src="${GITHUB_TOOLS_SRC:?set GITHUB_TOOLS_SRC to a copy of the repo generic/ folder}"
[[ "${MASK_IDENTIFIERS:-no}" =~ ^(yes|no)$ ]] || { echo "MASK_IDENTIFIERS must be yes or no" >&2; exit 2; }
: "${GITHUB_TOOLS_PORT:?}" "${GITHUB_TOOLS_AUTHORS:?}" "${GITHUB_TOOLS_REPOS:?}"
lib=/usr/local/lib/hermes-github-tools; etc=/etc/hermes-github-tools

# Root installs code from $src, so a folder another user could write to (such as one under /tmp
# that a bot pre-created) would let that user run code as root.
bad="$(find "$src" ! -type l \( \( ! -user 0 ! -user "${SUDO_UID:-0}" \) -o -perm /022 \) -print -quit)"
[ -z "$bad" ] || { echo "refusing: $bad is not owned by root or the sudo user, or others can write to it" >&2; exit 1; }
[ "$(stat -c %a "$src")" = 700 ] || { echo "refusing: $src must be mode 700" >&2; exit 1; }

id github-collector >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin github-collector
apt-get install -y -q python3-venv >/dev/null

install -d -m 755 "$lib"
# hermes_mask.py and hermes_mcp.py are the code the tools share; github_tools.py imports them from its own folder.
install -m 644 "$src/github-tools/github_tools.py" "$src/lib/hermes_mask.py" "$src/lib/hermes_mcp.py" \
  "$src/github-tools/requirements.txt" "$lib/"
[ -x "$lib/venv/bin/python" ] || python3 -m venv "$lib/venv"
# --require-hashes refuses any package whose hash is not in the lock file.
"$lib/venv/bin/pip" install -q --no-deps --require-hashes -r "$lib/requirements.txt"

install -d -m 750 -o root -g github-collector "$etc"
for f in token tools.env; do
  [ -e "$etc/$f" ] || install -m 640 -o root -g github-collector /dev/null "$etc/$f"
done
set_line() { grep -v "^$1=" "$etc/tools.env" > "$etc/tools.env.new" || true
  printf '%s=%s\n' "$1" "$2" >> "$etc/tools.env.new"; chown root:github-collector "$etc/tools.env.new"
  chmod 640 "$etc/tools.env.new"; mv "$etc/tools.env.new" "$etc/tools.env"; }
set_line GITHUB_TOOLS_PORT "$GITHUB_TOOLS_PORT"
set_line GITHUB_TOOLS_AUTHORS "$GITHUB_TOOLS_AUTHORS"
set_line GITHUB_TOOLS_REPOS "$GITHUB_TOOLS_REPOS"
set_line HERMES_MASK_IDENTIFIERS "$([ "${MASK_IDENTIFIERS:-no}" = yes ] && echo 1 || echo 0)"

# The port sits in the ephemeral range, where the bot user's firewall rule allows loopback.
# Reserving it keeps the kernel from handing it out as an outgoing connection's source port.
# ip_local_reserved_ports is one list, and when two sysctl.d files set a key the later file name wins,
# so this file (61, after the AWS tools' 60) lists the AWS tools' ports too. It is rebuilt from that
# file on every run. aws-tools-setup.sh applies this file after its own, so its rerun keeps both ports too.
aws_ports="$(sed -n 's/^net.ipv4.ip_local_reserved_ports *= *//p' /etc/sysctl.d/60-hermes-aws-tools.conf 2>/dev/null || true)"
echo "net.ipv4.ip_local_reserved_ports = ${aws_ports:+$aws_ports,}$GITHUB_TOOLS_PORT" > /etc/sysctl.d/61-hermes-github-tools.conf
sysctl -q -p /etc/sysctl.d/61-hermes-github-tools.conf

# Policy, pinned code and the append-only audit log of every tool call (see guard-lib.sh).
# shellcheck source=generic/bootstrap/guard-lib.sh
. "$src/bootstrap/guard-lib.sh"
install_guard github-tools "$lib" "$etc" github-collector "$src"

install -m 644 "$src/services/hermes-github-tools.service" /etc/systemd/system/
install -m 644 "$src/services/hermes-github-tools.logrotate" /etc/logrotate.d/hermes-github-tools
systemctl daemon-reload
echo "installed; start with: systemctl enable --now hermes-github-tools (after the token and bearer exist)"
