#!/usr/bin/env bash
# Runs as claude-runner before and after every coding job (the unit's ExecStartPre and ExecStopPost).
# A job can write anything in this home, including files Claude Code or git read at start (settings,
# hooks, CLAUDE.md, ~/.gitconfig, a binary early on PATH). So the home is cut back to the login: the
# credentials file (none once root holds the token) and a short list of plain keys in ~/.claude.json. It runs as claude-runner, not root,
# so a symlink a job planted can only lead to files claude-runner could change anyway.
set -euo pipefail
home="${CODER_HOME:-$HOME}"
cd "$home"
shopt -s dotglob nullglob
# A job may have closed folders, even one inside another, so the cleanup fails. chmod -R opens each folder
# before it goes in, and follows no symlink it meets on the way.
chmod -R u+rwX -- . 2>/dev/null || true
for entry in *; do
  case "$entry" in .claude|.claude.json) ;; *) rm -rf -- "$entry" ;; esac
done
if [ -L .claude ] || [ ! -d .claude ]; then rm -rf -- .claude; mkdir -m 700 .claude; fi
# With a root-held token from the unit, the home keeps no login at all.
token=""; [ -n "${CREDENTIALS_DIRECTORY:-}" ] && [ -r "$CREDENTIALS_DIRECTORY/claude-token" ] && token=yes
for entry in .claude/*; do
  [ -z "$token" ] && [ "$entry" = .claude/.credentials.json ] && [ -f "$entry" ] && [ ! -L "$entry" ] && continue
  rm -rf -- "$entry"
done
python3 -I - "$home/.claude.json" <<'PY'
import json, os, shutil, stat, sys
path = sys.argv[1]
# Account and install facts only. Caches are rebuilt; anything else, such as MCP servers or per-project
# settings, is dropped.
KEEP = {"oauthAccount", "userID", "machineID", "firstStartTime", "firstStartVersion", "installMethod",
        "migrationVersion", "opusProMigrationComplete", "sonnet1m45MigrationComplete", "claudeCodeFirstTokenDate",
        "hasResetAutoModeOptInForDefaultOffer", "groveChoiceSeenAt", "seenNotifications",
        "additionalModelOptionsAnsweredAt"}
try:
    info = os.lstat(path)
except FileNotFoundError:
    sys.exit(0)
if stat.S_ISDIR(info.st_mode):
    shutil.rmtree(path)
    sys.exit(0)
try:
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
        raise ValueError
    data = json.load(open(path))
    if not isinstance(data, dict):
        raise ValueError
except ValueError:
    os.remove(path)
    sys.exit(0)
temp = path + ".reset"
with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as handle:
    json.dump({k: v for k, v in data.items() if k in KEEP}, handle)
os.replace(temp, path)
PY
# A job may have opened these to other users. The guard closes the home itself.
chmod 700 .claude
[ ! -f .claude/.credentials.json ] || chmod 600 .claude/.credentials.json
[ ! -f .claude.json ] || chmod 600 .claude.json
