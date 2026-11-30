# shellcheck shell=bash
# Sourced by the tool setup scripts (aws, github, vault). install_guard puts one tool server under the guardrails
# of generic/lib/hermes_guard.py: a root-owned policy that fails closed, pinned sums of the code it runs, and an
# append-only audit log. Safe to run again: the policy is the owner's and is kept; the pins follow the code.
#   install_guard <service> <lib dir> <etc dir> <service user> <src>
# Call it last, after every file of the tool is in <lib dir>, so the pins cover them all.
install_guard() {
  local service="$1" lib="$2" etc="$3" user="$4" src="$5"
  local logdir=/var/log/hermes-guard log=/var/log/hermes-guard/$1.log group
  group="$(id -gn "$user")"
  install -m 644 "$src/lib/hermes_guard.py" "$lib/"
  [ -d "$etc" ] || install -d -m 755 "$etc"  # install -d would reset the mode of an existing dir (root:<group> 750)
  [ -e "$etc/policy.json" ] || install -m 644 "$src/policies/$service.json" "$etc/policy.json"
  # The installed policy must list every tool the shipped one does: a tool added in a new version is refused
  # (the policy fails closed) until the owner adds it, and a silent refusal is worse than a failed install.
  python3 - "$lib" "$etc/policy.json" "$src/policies/$service.json" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
import hermes_guard
have = hermes_guard.load_policy(sys.argv[2])["tools"]
want = json.load(open(sys.argv[3]))["tools"]
missing = sorted(set(want) - set(have))
if missing:
    raise SystemExit(f"{sys.argv[2]} does not list {', '.join(missing)}: add them (see {sys.argv[3]}) or the tool is refused")
PY
  python3 - "$lib" "$etc/pinned.sha256" <<'PY'
import os, sys
sys.path.insert(0, sys.argv[1])
import hermes_guard
names = [n for n in os.listdir(sys.argv[1]) if not n.startswith(".") and n not in ("venv", "__pycache__")]
with open(sys.argv[2], "w") as f:
    f.write(hermes_guard.pin_sums(sys.argv[1], names))
os.chmod(sys.argv[2], 0o644)
PY
  # The audit log: the service user can add a line and cannot change or delete one. chattr +a is what makes that so.
  install -d -m 755 "$logdir"
  [ -e "$log" ] || install -m 660 -o root -g "$group" /dev/null "$log"
  chattr +a "$log" 2>/dev/null || echo "warning: this filesystem does not support append-only files; $user can rewrite $log" >&2
  local f
  for f in "$lib" "$lib/hermes_guard.py" "$etc/policy.json" "$etc/pinned.sha256"; do
    if sudo -u "$user" test -w "$f"; then echo "$user can write $f; refusing" >&2; return 1; fi
  done
  sudo -u "$user" sh -c 'printf "" >> "$1"' _ "$log" || { echo "$user cannot append to $log" >&2; return 1; }
}
