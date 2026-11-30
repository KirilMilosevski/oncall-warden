# shellcheck shell=bash
# One "<value>  <path>" line per file the install writes, sorted, so two runs can be compared: bootstrap-all.sh
# prints what a run changed, and a second run before the owner's logins must change nothing. The value is the
# content's sha256 on one line and mode:owner:group on another, so a chmod, chown or ACL-free ownership change
# shows too. Sent with the instance file ahead of it, run as root:
#   cat <instance-file> generic/bootstrap/state-fingerprint.sh | ssh <host> 'sudo bash -s'
# Prints hashes, modes and paths only, never a file's content (the bots' .env holds tokens).
set -u
home="/home/${HERMES_USER:-bots}"
paths=(/etc/systemd/system /etc/sudoers.d /etc/ssh/sshd_config.d /etc/apt/apt.conf.d /etc/apt/sources.list.d
  /etc/apt/keyrings /etc/sysctl.d /etc/logrotate.d /usr/local/lib /usr/local/sbin /usr/local/bin
  /srv/hermes-notes /var/lib/hermes-notes "$home/.hermes" "$home/.config/containers" "$home/.local/bin")
for p in /etc/hermes-*; do [ -e "$p" ] && paths+=("$p"); done
existing=()
for p in "${paths[@]}"; do [ -e "$p" ] && existing+=("$p"); done
[ "${#existing[@]}" -gt 0 ] || exit 0
# The bot's own runtime state changes whenever it works, so it is not install state.
# Hermes writes some of its own as it runs: Python caches for code it has not imported yet (new after an upgrade),
# config snapshots, the update check and its install record.
skip=(! -path '*/.git/*' ! -name '*.pyc' ! -name __pycache__ ! -path '*/logs/*' ! -path '*/sessions/*' ! -path '*/cache/*'
  ! -name 'state.db*' ! -path '/srv/hermes-notes/inbox/*' ! -path "$home/.hermes/backups/*"
  ! -path "$home/.hermes/source-checks/*" ! -path "$home/.hermes/installs/*")
# Directories too: their mode and owner are this install's access controls.
find "${existing[@]}" -xdev "${skip[@]}" -printf '%m:%u:%g  %p\n'
# The login folder's own mode only: its content changes with every login.
d="${CLAUDE_BOTS_DIR:-$home/.claude-bots}"
[ -d "$d" ] && stat -c '%a:%U:%G  %n' "$d"
find "${existing[@]}" -xdev -type l "${skip[@]}" -printf '%l  %p (link)\n'
find "${existing[@]}" -xdev -type f "${skip[@]}" -print0 | xargs -0 -r sha256sum
# The sandbox firewall's chains, as text: the mangle table is that firewall's alone.
for fw in iptables ip6tables; do
  command -v "$fw" >/dev/null && printf '%s  %s\n' "$("$fw" -w -t mangle -S | sha256sum | cut -d' ' -f1)" "[$fw mangle]"
done
