#!/usr/bin/env bash
# Removes Hermes and everything this repo installed for it: the services, the bots' user and its home, the tools,
# the vault and the notes state, the sandbox firewall. The server's own hardening stays: opsadmin, SSH, automatic
# updates, Docker and Podman, Tailscale. Every chat, memory and token on the server goes, so take a data backup
# first (data-backup.sh). Run as the sudo user, with the instance file ahead of it and the server's hostname typed
# as the confirmation:
#   cat <instance-file> generic/bootstrap/uninstall.sh | ssh <host> 'bash -s -- --yes-remove <hostname>'
set -euo pipefail
[ "${1:-}" = --yes-remove ] && [ "${2:-}" = "$(hostname)" ] \
  || { echo "refusing: confirm with --yes-remove $(hostname)" >&2; exit 2; }
user="${HERMES_USER:?}"
[[ "$user" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "bad HERMES_USER" >&2; exit 2; }
sd=/etc/systemd/system

echo "== stop and remove the services"
units=()
for f in "$sd"/hermes-*.service "$sd"/hermes-*.timer "$sd"/notes-gate.service; do
  # An alias stops with its unit; a template (name@.service) is no unit to stop, its instances are.
  [ -e "$f" ] && [ ! -L "$f" ] && [[ "$f" != *@.service ]] && units+=("$(basename "$f")")
done
sudo systemctl stop 'hermes-coder-job@*'
# Stopping hermes-sandbox-firewall runs its ExecStop, which removes its iptables chains.
[ "${#units[@]}" = 0 ] || sudo systemctl disable --now "${units[@]}"
# The scanner user's firewall rules go before the user does: they match its user ID.
[ ! -x /usr/local/sbin/hermes-scanner-egress ] || ! id scanner >/dev/null 2>&1 || sudo /usr/local/sbin/hermes-scanner-egress remove
[ ! -x /usr/local/sbin/hermes-posture-egress ] || ! id posture >/dev/null 2>&1 || sudo /usr/local/sbin/hermes-posture-egress remove
sudo rm -rf "$sd"/hermes-* "$sd"/notes-gate.service "$sd"/docker.service.d/hermes-sandbox-firewall.conf \
  "$sd"/tailscaled.service.d/hermes-socket.conf
sudo systemctl daemon-reload

echo "== remove the users"
if id "$user" >/dev/null 2>&1; then
  sudo loginctl disable-linger "$user" || true
  sudo pkill -KILL -u "$user" || true
  sudo userdel -r "$user" 2>/dev/null || sudo userdel "$user"
  sudo rm -rf "/home/$user"
fi
for u in aws-collector github-collector notes-gate claude-runner coder-gate scanner posture; do
  # userdel -r removes the user and then exits non-zero when its home is root's (the posture user's is), so a user that is gone counts as removed.
  if id "$u" >/dev/null 2>&1; then sudo pkill -KILL -u "$u" || true; sudo userdel -r "$u" 2>/dev/null || sudo userdel "$u" 2>/dev/null || ! id "$u" >/dev/null 2>&1; fi
done

echo "== remove the files"
# The scanner's three pinned tools sit beside the system's own binaries: removed only where it was installed.
[ ! -d /usr/local/lib/hermes-scanner ] || sudo rm -f /usr/local/bin/osv-scanner /usr/local/bin/trivy /usr/local/bin/gitleaks
# The security bot's audit log is append-only: the flag comes off before it can be deleted.
sudo chattr -a /var/log/hermes-security/audit.log 2>/dev/null || true
sudo rm -rf /var/log/hermes-security
# The same for the guardrails' logs on chief's tool servers.
sudo sh -c 'for f in /var/log/hermes-guard/*.log; do chattr -a "$f" 2>/dev/null || true; done'
sudo rm -rf /var/log/hermes-guard
sudo rm -rf /usr/local/lib/hermes-* /usr/local/sbin/hermes-* /etc/hermes-* /etc/logrotate.d/hermes-* \
  /etc/sysctl.d/6?-hermes-*.conf /srv/hermes-notes /var/lib/hermes-notes /etc/apparmor.d/hermes-* \
  /etc/tmpfiles.d/hermes-*.conf /etc/polkit-1/rules.d/50-hermes-coder.rules \
  /srv/hermes-coder /var/lib/hermes-coder /var/lib/hermes-scanner /var/lib/hermes-posture /etc/credstore/claude-token
sudo sysctl -q --system
# The coder's sshd drop-in: removed, then sshd checks its config before it reloads.
if [ -e /etc/ssh/sshd_config.d/50-hermes-coder.conf ]; then
  sudo rm -f /etc/ssh/sshd_config.d/50-hermes-coder.conf
  sudo sshd -t || { echo "sshd rejects its config: fix it before the next reload" >&2; exit 1; }
  sudo systemctl reload ssh
fi

# bootstrap-all.sh's copies of generic/ in the admin user's home, one per tool.
rm -rf "$HOME"/*-tools-src

echo "== what is left"
left="$(sudo find /etc /usr/local /srv /var/lib /home -xdev \( -name 'hermes*' -o -name 'notes-gate*' -o -name 'claude-token' \) -print)"
for d in /var/log/hermes-security /var/log/hermes-guard; do [ ! -e "$d" ] || left="$left"$'\n'"$d"; done
if [ -n "$left" ]; then printf '%s\n' "$left"; echo "uninstall left the files above" >&2; exit 1; fi
echo "nothing: Hermes is removed"
