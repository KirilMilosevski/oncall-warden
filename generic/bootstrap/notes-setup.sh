#!/usr/bin/env bash
# Prepares the vault, inboxes and note gate. Usage: notes-setup.sh <github-owner/repo> <bot> [<bot>...]
# Safe to run again. NOTES_SRC is a copy of the repo's generic/ folder; NOTES_BOT_USER (required) is the
# Linux user the bots run as.
set -euo pipefail
GITLEAKS_VERSION=8.30.1
repo="$1"; shift
: "${NOTES_BOT_USER:?set NOTES_BOT_USER to the Linux user the bots run as}"
root=/srv/hermes-notes; state=/var/lib/hermes-notes

if ! /usr/local/bin/gitleaks version 2>/dev/null | grep -qx "$GITLEAKS_VERSION"; then
  case "$(uname -m)" in
    x86_64) arch=x64; sha=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
    aarch64) arch=arm64; sha=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080 ;;
    *) echo "unsupported CPU: $(uname -m)" >&2; exit 1 ;;
  esac
  tmp="$(mktemp -d)"
  curl -fsSL -o "$tmp/g.tgz" "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${arch}.tar.gz"
  echo "$sha  $tmp/g.tgz" | sha256sum -c --quiet
  tar -xzf "$tmp/g.tgz" -C "$tmp" gitleaks
  install -m 755 "$tmp/gitleaks" /usr/local/bin/gitleaks
  rm -r "$tmp"
fi
echo "gitleaks: $(/usr/local/bin/gitleaks version)"

id notes-gate >/dev/null 2>&1 || useradd --system --home-dir "$state" --shell /usr/sbin/nologin notes-gate
# Root makes only the two top folders, inside root's own /var/lib and /srv. notes-gate owns them and could swap any
# entry below for a link, which root would follow, so notes-gate makes the rest.
as_gate() { sudo -u notes-gate -H "$@"; }
install -d -m 700 -o notes-gate -g notes-gate "$state"
install -d -m 755 -o notes-gate -g notes-gate "$root"
as_gate install -d -m 700 "$state/.ssh"
as_gate install -d -m 755 "$root/vault" "$root/inbox"
# The gate creates these on its first note; the vault tools check that bots can read them before that.
as_gate install -d -m 755 "$root/vault/reviewed" "$root/vault/auto"
for bot in "$@"; do as_gate install -d -m 755 "$root/inbox/$bot"; done
# The gate writes one small record here for each investigation the owner approves (docs/setup/28-investigate-on-tap.md).
# The bots user can read it and cannot write it, and it is outside the vault, so vault_search never sees it.
as_gate install -d -m 755 "$root/requests"
# A rootless sandbox writes as its Linux user (NOTES_BOT_USER, for example bots); the gate stays owner.
# install -d resets the ACL mask, so the entry is set again on every run.
for bot in "$@"; do as_gate setfacl -m "u:$NOTES_BOT_USER:rwx" "$root/inbox/$bot"; done
install -d -m 755 /usr/local/lib/hermes-notes
install -d -m 750 -o root -g notes-gate /etc/hermes-notes
install -m 644 "$NOTES_SRC/notes/notes_gate.py" "$NOTES_SRC/lib/hermes_gate.py" "$NOTES_SRC/lib/hermes_msg.py" /usr/local/lib/hermes-notes/
install -m 644 "$NOTES_SRC/services/notes-gate.service" /etc/systemd/system/notes-gate.service
systemctl daemon-reload
# A running gate keeps the code it started with; restart it, or a rule change in notes_gate.py never takes effect.
systemctl try-restart notes-gate

key="$state/.ssh/backup_key"
[ -f "$key" ] || as_gate ssh-keygen -q -t ed25519 -N '' -C "notes-gate backup" -f "$key"
# GitHub's host keys, from its API over verified TLS, so the first push cannot be misdirected.
hosts="$(curl -fsSL https://api.github.com/meta | python3 -c 'import json,sys; [print("github.com", k) for k in json.load(sys.stdin)["ssh_keys"]]')"
printf '%s\n' "$hosts" | as_gate tee "$state/.ssh/known_hosts" >/dev/null
vault="$root/vault"
as_gate git -C "$vault" rev-parse --git-dir >/dev/null 2>&1 || as_gate git -C "$vault" init -q -b main
as_gate git -C "$vault" config core.sshCommand "ssh -i $key -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3"
as_gate git -C "$vault" remote get-url origin >/dev/null 2>&1 || as_gate git -C "$vault" remote add origin "git@github.com:$repo.git"
echo "public key: $(cat "$key.pub")"
