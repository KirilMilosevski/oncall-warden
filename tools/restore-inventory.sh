#!/usr/bin/env bash
# Print what a restore must bring back: users, unit files, vault repos, bot memory, secret files.
# Run against the live server and against a restored disk, then diff the two outputs.
#   ssh <host> 'sudo bash -s' < tools/restore-inventory.sh
#   ssh root@<rescue-ip> 'ROOT=/mnt bash -s' < tools/restore-inventory.sh
# Secret files are listed by path and size only. Their contents are never read.
# No `set -e`: a folder missing from a damaged restore must show up as missing lines in the diff,
# not end the list early.
set -u
cd "${ROOT:-/}" || exit 1

echo "## users"
awk -F: '$3 >= 1000 && $3 < 65534 || $7 !~ /nologin|false|sync/ || $1 ~ /collector|hermes|coder|notes/ {print $1, $3, $6}' etc/passwd | sort

echo "## system unit files"
find etc/systemd/system -maxdepth 1 -type f \( -name '*.service' -o -name '*.timer' -o -name '*.path' -o -name '*.socket' \) -printf '%f\n' | sort

echo "## enabled project units"
find etc/systemd/system -mindepth 2 -maxdepth 2 -path '*.wants/*' -printf '%P\n' | grep -E 'hermes|notes|tailscale|ufw|docker|podman|unattended' | sort

echo "## user units"
find home -path '*/.config/systemd/user/*' \( -type f -o -type l \) -printf '%p\n' 2>/dev/null | sort

echo "## lingering users"
find var/lib/systemd/linger -mindepth 1 -printf '%f\n' 2>/dev/null | sort

echo "## git repos (vault and clones)"
find home srv opt -maxdepth 6 -type d -name .git 2>/dev/null | sort | while read -r g; do
  printf '%s %s\n' "$g" "$(git -c safe.directory='*' --git-dir="$g" log -1 --format='%h %ct' 2>&1 | tail -1)"
done

echo "## bot memory"
find home -maxdepth 7 \( -name MEMORY.md -o -name USER.md -o -name SOUL.md -o -name state.db \) -printf '%p %s\n' 2>/dev/null | sort

echo "## secret files (size only)"
{
  find home -maxdepth 6 -type f \( -name '.env' -o -name '*.env' -o -name '*.pem' -o -name '.credentials.json' \) -printf '%p %s\n'
  find etc/credstore etc/hermes-* -type f -printf '%p %s\n'
  find var/lib/tailscale -maxdepth 1 -type f -name tailscaled.state -printf '%p %s\n'
  find var/lib/hermes-notes/.ssh -type f -not -name '*.pub' -not -name known_hosts -printf '%p %s\n'
} 2>/dev/null | sort

echo "## disk"
du -sh home var/lib
