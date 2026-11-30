#!/usr/bin/env bash
# The data only: what a rebuild cannot make again. The bots' Hermes folder (sessions, memories, skills, SOUL.md,
# the state database), the vault working copy with its history, and the notes state. Code, tools, logs and every place
# Hermes documents a secret are left out: a rebuild installs the code, and the owner places the tokens and logins again.
#   generic/bootstrap/data-backup.sh <ssh-host> <instance-file> backup <folder>   # writes <folder>/<host>-<time>.tar.gz
#   generic/bootstrap/data-backup.sh <ssh-host> <instance-file> restore <file>    # onto a server built with bootstrap-all.sh
# Run from the Mac. The archive holds chats and notes: it is written with mode 600, and belongs on an encrypted disk.
# A running gateway is stopped while the files are read or written, so the database is not copied mid-write.
set -euo pipefail
host="${1:?usage: data-backup.sh <ssh-host> <instance-file> backup <folder> | restore <file>}"
env_file="${2:?instance file}"; mode="${3:?backup or restore}"; target="${4:?folder or file}"
set -a
# shellcheck source=/dev/null
. "$env_file"
set +a
user="${HERMES_USER:?}"
[[ "$user" =~ ^[a-z][a-z0-9_-]*$ ]] || { echo "bad HERMES_USER" >&2; exit 2; }
on() { ssh -o BatchMode=yes -o ConnectTimeout=20 "$host" "$@"; }

paths=("home/$user/.hermes" srv/hermes-notes var/lib/hermes-notes etc/hermes-scanner/ignore.txt)
h="home/$user/.hermes"
# Left out: what an install makes again (code, environments, tools, plugins, logs, running state) and every
# place Hermes documents a secret, at any depth, in each profile too: .env and its .env.bak-* copies,
# auth.json and its copies, .op.env, mcp-tokens/, pairing/, the update snapshots and backups, and a
# profile's own home/ (where gh, git and npm keep their logins), and the package-manager caches (pnpm and uv
# filled 160 MB in a drill after one upgrade; the rest of cache/ is what the bots received, so it stays).
# The vault's deploy key goes too.
# A pattern without a slash matches a name at any depth (GNU tar).
excludes=(--exclude="$h/hermes-agent" --exclude="$h/installs" --exclude="$h/tools" --exclude="$h/plugins"
  --exclude="$h/runtime" --exclude="$h/telemetry" --exclude="$h/source-checks" --exclude='logs' --exclude='*.sock'
  --exclude='.env*' --exclude='.op.env' --exclude='auth.json*' --exclude='mcp-tokens' --exclude='pairing'
  --exclude='state-snapshots' --exclude="$h/backups" --exclude="$h/profiles/*/backups" --exclude="$h/home"
  --exclude="$h/profiles/*/home" --exclude="$h/cache/pnpm" --exclude="$h/cache/uv"
  --exclude="$h/profiles/*/cache/pnpm" --exclude="$h/profiles/*/cache/uv" --exclude='var/lib/hermes-notes/.ssh')

if [ "$mode" = restore ]; then
  [ -f "$target" ] || { echo "no file: $target" >&2; exit 2; }
  # A whole, readable archive before anything stops: a cut-off file would be half restored.
  list="$(tar -tzf "$target")" || { echo "unreadable archive: $target" >&2; exit 2; }
fi

# The gateway and the note gate write these files; both are stopped while they are read or written.
pause=()
unit="$(on "grep -lx 'User=${user}' /etc/systemd/system/hermes-gateway-*.service 2>/dev/null | xargs -r -n1 basename | head -n 1")"
for u in ${unit:+"$unit"} notes-gate.service; do on "systemctl is-active -q $u" && pause+=("$u"); done
[ "${#pause[@]}" = 0 ] || { echo "== stop ${pause[*]}"; on "sudo systemctl stop ${pause[*]}"; }
restart() { [ "${#pause[@]}" = 0 ] || { echo "== start ${pause[*]}"; on "sudo systemctl start ${pause[*]}"; }; }
trap restart EXIT

case "$mode" in
  backup)
    umask 077
    mkdir -p "$target"
    out="$target/${host}-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
    on "cd / && sudo tar -czf - ${excludes[*]@Q} --ignore-failed-read ${paths[*]}" >"$out.part"
    mv "$out.part" "$out"
    echo "backup: $out ($(du -h "$out" | cut -f1), $(tar -tzf "$out" | wc -l | tr -d ' ') entries)"
    ;;
  restore)
    on "id ${user} >/dev/null && sudo test -d /home/${user}/.hermes" || { echo "run bootstrap-all.sh on the server first" >&2; exit 1; }
    # Each tree is unpacked by the user that owns it, and only the trees a backup holds. Root unpacking into them
    # would follow a link their owner planted, and the archive's content is the bots' own.
    restore_as() {  # restore_as <user> <path>...: the paths the archive holds, as that user
      local owner="$1" p held=(); shift
      for p in "$@"; do ! grep -qE "^${p//./\\.}(/|$)" <<<"$list" || held+=("$p"); done
      [ "${#held[@]}" = 0 ] || on "sudo -u $owner sh -c 'umask 002; exec tar -C / --no-same-permissions -xzf - ${held[*]}'" <"$target"
    }
    restore_as "$user" "home/$user/.hermes"
    restore_as notes-gate srv/hermes-notes var/lib/hermes-notes
    ignore=etc/hermes-scanner/ignore.txt
    if grep -qx "$ignore" <<<"$list"; then
      if on 'getent group scanner >/dev/null'; then
        tar -xzOf "$target" "$ignore" | on "sudo install -D -m 640 -o root -g scanner /dev/stdin /$ignore"
      else
        echo "left out /$ignore: no scanner on this server (ENABLE_SCANNER=yes, then restore again)"
      fi
    fi
    echo "restored the bots' data from $(wc -l <<<"$list" | tr -d ' ') entries onto $host"
    ;;
  *) echo "mode is backup or restore" >&2; exit 2 ;;
esac
