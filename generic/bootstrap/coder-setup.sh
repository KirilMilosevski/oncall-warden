#!/usr/bin/env bash
# Prepares the coder: the coder-gate and claude-runner users, folders, scripts, units and polkit rule.
# Run as root on the server. Safe to run again: files are replaced and secrets are never touched.
# CODER_SRC is a copy of the repo's generic/ folder. CODER_INSTANCE_ENV (optional) is the instance's .env
# file; its CODER_* lines become /etc/hermes-coder/instance.env. CODER_RULES_SRC (optional) is the instance's
# coder-rules folder (its CLAUDE.md), installed to /usr/local/lib/hermes-coder/rules. CODER_PLUGIN_SRCS (optional)
# is a colon-separated list of Claude Code plugin folders, each installed to /usr/local/lib/hermes-coder/plugins/<name>.
#   coder-setup.sh                       install everything
#   coder-setup.sh --test-mirror <name>  add a local bare mirror <name>.git for tests before the App key exists
set -euo pipefail
gate=coder-gate; runner=claude-runner
etc=/etc/hermes-coder; state=/var/lib/hermes-coder; srv=/srv/hermes-coder; lib=/usr/local/lib/hermes-coder

if [ "${1:-}" = "--test-mirror" ]; then
  name="${2:?mirror name}"
  [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo "bad mirror name" >&2; exit 2; }
  [ -d "$srv/mirrors" ] || { echo "run coder-setup.sh first" >&2; exit 1; }
  mirror="$srv/mirrors/$name.git"
  [ ! -e "$mirror" ] || { echo "$mirror exists, nothing changed"; exit 0; }
  tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
  seed="$tmp/seed"; mkdir -p "$seed/.github/workflows"
  printf '# %s\nA tiny repo for testing the coder gate.\n' "$name" > "$seed/README.md"
  # shellcheck disable=SC2016  # The seed scripts keep their own $ signs.
  printf '#!/bin/sh\necho $(($1 + $2))\n' > "$seed/add.sh"
  # shellcheck disable=SC2016
  printf '#!/bin/sh\ncd "$(dirname "$0")" && [ "$(./add.sh 2 3)" = 5 ] && echo ok\n' > "$seed/test.sh"
  chmod +x "$seed/add.sh" "$seed/test.sh"
  printf 'name: ci\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: ./test.sh\n' \
    > "$seed/.github/workflows/ci.yml"
  git -c init.defaultBranch=main init -q "$seed"
  git -C "$seed" add -A
  git -C "$seed" -c user.name=seed -c user.email=seed@invalid commit -q -m "chore: seed the test repo"
  git clone -q --bare "$seed" "$tmp/mirror.git"
  git -C "$tmp/mirror.git" config core.sharedRepository 0640  # claude-runner may read, never write
  # The gate owns mirrors/, so it copies the repo in itself, in the runner's group so the setgid bits hold. Root
  # writing there would follow a link the gate's user planted.
  tar -C "$tmp/mirror.git" -cf - . | sudo -u "$gate" -g "$runner" sh -c \
    'umask 027; mkdir "$1" && cd "$1" && tar -xf - && chmod -R g+rX,o-rwx . && find . -type d -exec chmod g+s {} +' _ "$mirror"
  echo "test mirror: $mirror. For a test, list <owner>/$name in CODER_REPOS; with no App key the gate does a dry run."
  exit 0
fi

: "${CODER_SRC:?set CODER_SRC to a copy of the repo generic folder}"
# coder-gate holds the Telegram token and later the App key. claude-runner holds only its own Claude login.
id "$gate" >/dev/null 2>&1 || useradd --system --home-dir "$state" --shell /usr/sbin/nologin "$gate"
id "$runner" >/dev/null 2>&1 || useradd --create-home --home-dir "/home/$runner" --shell /usr/sbin/nologin "$runner"
# No login for either user: a job that could log itself in would leave a process outside its unit.
usermod --shell /usr/sbin/nologin "$runner"
printf '# hermes-coder: these users never log in over SSH (docs/setup/15-coder.md).\nDenyUsers %s %s\n' "$gate" "$runner" \
  > /etc/ssh/sshd_config.d/50-hermes-coder.conf
chmod 644 /etc/ssh/sshd_config.d/50-hermes-coder.conf
sshd -t || { rm -f /etc/ssh/sshd_config.d/50-hermes-coder.conf; echo "sshd rejected the drop-in, removed it" >&2; exit 1; }
systemctl reload ssh

install -d -m 700 -o "$gate" -g "$gate" "$state"
install -d -m 700 -o "$runner" -g "$runner" "/home/$runner"
# By the runner itself: it owns its home and could put a link where root would follow it.
sudo -u "$runner" install -d -m 700 "/home/$runner/work"
# Others may pass through $srv but not list it, and every folder below is closed to them.
install -d -m 711 -o root -g root "$srv"
# install -d may drop the setgid bit, so it is set again. Setgid keeps new files in the shared group.
install -d -o "$gate" -g "$runner" "$srv/mirrors" "$srv/jobs"
install -d -o "$runner" -g "$gate" "$srv/outbox"
chmod 2750 "$srv/mirrors" "$srv/jobs" "$srv/outbox"
install -d -m 750 -o root -g "$gate" "$etc"
# Created empty and never overwritten: the owner puts CODER_TELEGRAM_TOKEN here.
[ -e "$etc/gate.env" ] || install -m 640 -o root -g "$gate" /dev/null "$etc/gate.env"
if [ -n "${CODER_INSTANCE_ENV:-}" ]; then
  inst="$(mktemp)"; grep '^CODER_' "$CODER_INSTANCE_ENV" > "$inst"
  install -m 640 -o root -g "$gate" "$inst" "$etc/instance.env"; rm -f "$inst"
fi
[ -e "$etc/instance.env" ] || { echo "no $etc/instance.env: set CODER_INSTANCE_ENV and run again" >&2; exit 1; }

install -d -m 755 "$lib"
# gate.py is the program; the other modules and the shared lib files sit beside it, where it imports them.
install -m 644 "$CODER_SRC/coder/gate.py" "$CODER_SRC/coder/bundle.py" "$CODER_SRC/coder/ci_text.py" \
  "$CODER_SRC/coder/common.py" "$CODER_SRC/coder/github.py" "$CODER_SRC/coder/scan_cards.py" "$CODER_SRC/lib/hermes_gate.py" \
  "$CODER_SRC/lib/hermes_mask.py" "$CODER_SRC/lib/hermes_msg.py" "$lib/"
install -m 755 "$CODER_SRC/coder/run_job.sh" "$lib/run_job.sh"
install -m 755 "$CODER_SRC/coder/reset_home.sh" "$lib/reset_home.sh"
install -m 755 "$CODER_SRC/coder/job_guard.sh" "$lib/job_guard.sh"
# The sandbox for the repo's tests. Root-owned on the job's PATH, so a job cannot change what run-tests runs.
command -v bwrap >/dev/null || { echo "bubblewrap is missing; install it first (apt-get install bubblewrap)" >&2; exit 1; }
install -d -m 755 "$lib/bin"
install -m 755 "$CODER_SRC/coder/run_tests.sh" "$lib/bin/run-tests"
if [ -d /etc/apparmor.d ]; then
  install -m 644 "$CODER_SRC/services/hermes-coder-bwrap.apparmor" /etc/apparmor.d/hermes-coder-bwrap
  apparmor_parser -r /etc/apparmor.d/hermes-coder-bwrap
fi
# Rules and plugins are replaced whole, so a file removed at the source goes too. Root-owned: a job reads them
# and cannot change them. Executable files stay executable (a plugin's hooks run its scripts).
copy_tree() {  # copy_tree <source> <target>
  [ -z "$(find "$1" -type l -print -quit)" ] || { echo "symlinks in $1" >&2; exit 1; }
  install -d -m 755 -o root -g root "$2"
  # A loop, not find -exec, so a failed install stops the script before the half-copied tree replaces the old.
  (cd "$1" && find . -mindepth 1 -type d -print0 | while IFS= read -r -d '' d; do install -d -m 755 -o root -g root "$2/$d" || exit 1; done \
    && find . -type f -print0 | while IFS= read -r -d '' f; do
      if [ -x "$f" ]; then m=755; else m=644; fi
      install -m "$m" -o root -g root "$f" "$2/$f" || exit 1
    done)
}
if [ -n "${CODER_RULES_SRC:-}" ]; then
  [ -f "$CODER_RULES_SRC/CLAUDE.md" ] || { echo "no CLAUDE.md in $CODER_RULES_SRC" >&2; exit 1; }
  rm -rf "$lib/rules.new"; copy_tree "$CODER_RULES_SRC" "$lib/rules.new"
  rm -rf "$lib/rules" && mv "$lib/rules.new" "$lib/rules"
fi
if [ -n "${CODER_PLUGIN_SRCS:-}" ]; then
  rm -rf "$lib/plugins.new"; install -d -m 755 -o root -g root "$lib/plugins.new"
  IFS=: read -r -a plugin_srcs <<< "$CODER_PLUGIN_SRCS"
  for src in "${plugin_srcs[@]}"; do
    [ -f "$src/.claude-plugin/plugin.json" ] || { echo "no .claude-plugin/plugin.json in $src" >&2; exit 1; }
    copy_tree "$src" "$lib/plugins.new/$(basename "$src")"
  done
  rm -rf "$lib/plugins" && mv "$lib/plugins.new" "$lib/plugins"
fi
install -m 644 "$CODER_SRC/services/hermes-coder-gate.service" "$CODER_SRC/services/hermes-coder-job@.service" /etc/systemd/system/
command -v pkaction >/dev/null || { echo "polkit is not installed; install it first" >&2; exit 1; }
install -d -m 755 /etc/polkit-1/rules.d
install -m 644 "$CODER_SRC/services/50-hermes-coder.rules" /etc/polkit-1/rules.d/50-hermes-coder.rules
install -m 644 "$CODER_SRC/services/hermes-coder.tmpfiles" /etc/tmpfiles.d/hermes-coder.conf
command -v setfacl >/dev/null || { echo "setfacl is missing; install the acl package first" >&2; exit 1; }
# Root's store for the job's login token (`claude setup-token`); the job unit imports it.
install -d -m 700 -o root -g root /etc/credstore
systemctl daemon-reload
# The gate's old single file, removed only once the unit runs gate.py, so a run that stops early leaves it.
rm -f "$lib/coder_gate.py"

# The two users must not share a group, and the bots user must read none of this.
for pair in "$gate:$runner" "$runner:$gate"; do
  ! id -nG "${pair%%:*}" | tr ' ' '\n' | grep -qx "${pair##*:}" || { echo "${pair%%:*} is in the group of ${pair##*:}" >&2; exit 1; }
done
if id bots >/dev/null 2>&1; then
  for path in "$etc" "$state" "$srv/mirrors" "$srv/jobs" "$srv/outbox" "/home/$runner"; do
    ! runuser -u bots -- test -r "$path" || { echo "bots can read $path" >&2; exit 1; }
  done
  echo "bots cannot read any coder folder"
fi
if [ -x "$lib/bin/claude" ]; then echo "claude: $("$lib/bin/claude" --version 2>/dev/null | head -1) at $lib/bin/claude"
else echo "claude: not installed. Run coder-claude.sh as root, then '$lib/bin/claude auth login' as $runner."; fi
if [ -e /etc/credstore/claude-token ]; then echo "job login: root-held token"
else echo "job login: claude-runner's own (no /etc/credstore/claude-token)"; fi
if [ -f "$lib/rules/CLAUDE.md" ]; then echo "rules: $lib/rules/CLAUDE.md"; else echo "rules: none (set CODER_RULES_SRC)"; fi
echo "plugins: $(find "$lib/plugins" -mindepth 1 -maxdepth 1 -type d -printf '%f ' 2>/dev/null || true)" 
if [ -e "$etc/app-key.pem" ]; then echo "App key: present"; else echo "App key: absent, so jobs end in a dry run"; fi
if grep -q '^CODER_TELEGRAM_TOKEN=.' "$etc/gate.env"; then echo "token: set"; else echo "token: not set in $etc/gate.env"; fi
